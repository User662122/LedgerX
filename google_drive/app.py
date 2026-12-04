#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Accurate.Mdb — Live Ledger & Rent Recovery dashboard
=====================================================
Single-file live connection to an Accurate ERP export/database (Microsoft Access .Mdb).

HOW TO RUN
----------
    1.  Edit DB_PATH below to point at your Accurate.Mdb file.
    2.  pip install access-parser        (pure-Python .Mdb reader; needs no Access install)
    3.  python app.py                    (then open http://localhost:8080)

NOTHING IS EMBEDDED OR HARD-CODED
---------------------------------
Every number, list, month, party, balance, voucher and tree row served by this app is
read from the database at request time. Change the database (new vouchers, new FY,
different company) and the dashboard simply shows the new truth — no code edits needed.
To use a different file without editing this one:  python app.py --db "D:\\path\\to\\Accurate.Mdb"
"""
import argparse
import json
import os
import sys
import threading
from collections import OrderedDict
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------------------------------------------------------------------------
# ▼▼▼  EDIT THIS LINE — path to your database  ▼▼▼
DB_PATH = r"/home/user/google_drive/Copy of Accurate.Mdb"
# ▲▲▲-------------------------------------------▲▲▲

HOST = "0.0.0.0"
PORT = 8080
HERE = os.path.dirname(os.path.abspath(__file__))
LEDGER_HTML = os.path.join(HERE, "ledgerlive.html")      # the drive design, wired to live data
MONTH_CARDS_HTML = os.path.join(HERE, "month-cards.html")
ALIAS_STORE = os.environ.get("LEDGERLIVE_ALIAS_STORE") or os.path.join(HERE, "ledgerlive_aliases.json")   # shared store for ledger aliases/groups

try:
    from access_parser import AccessParser
except ImportError:
    sys.exit("access-parser is not installed. Run:  pip install access-parser")


# ----------------------------------------------------------------------------
# Small in-process cache, keyed on the database file's (mtime, size). The file
# is re-read automatically whenever it changes on disk — the dashboard is live.
# ----------------------------------------------------------------------------
_cache_lock = threading.Lock()
_cache = {"key": None, "payload": None, "built_at": None}


def db_key():
    st = os.stat(DB_PATH)
    return (os.path.abspath(DB_PATH), st.st_mtime, st.st_size)


def load_rows(ap, table):
    """Table -> list[dict], values stripped of trailing spaces; empty -> None."""
    raw = ap.parse_table(table)
    cols = list(raw.keys())
    n = len(raw[cols[0]]) if cols else 0
    out = []
    for i in range(n):
        row = {}
        for c in cols:
            v = raw[c][i]
            if isinstance(v, str):
                v = v.strip()
                if v == "":
                    v = None
            row[c] = v
        out.append(row)
    return out


def as_float(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def as_date(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%m/%d/%y %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None



def vno_key(v):
    v = str(v or "").strip()
    return (0, int(v)) if v.isdigit() else (1, v)

def month_label(dt):
    return dt.strftime("%b %Y")          # e.g. "Apr 2026"


def fmt_date(dt):
    return dt.strftime("%d %b %Y")       # e.g. "01 Apr 2026"


def parse_narration_month(text):
    """Extract e.g. 'APRIL-2026' from captions like '... FOR THE MONTH OF APRIL-2026.'"""
    if not text:
        return None
    import re
    m = re.search(r"([A-Za-z]{3,9})[\s\-](\d{4})", str(text).upper())
    if not m:
        return None
    name, year = m.group(1), int(m.group(2))
    for fmt in ("%B", "%b"):
        try:
            d = datetime.strptime(name, fmt)
            return datetime(year, d.month, 1)
        except ValueError:
            continue
    return None


# ----------------------------------------------------------------------------
# Trial balance — the real AccBom group tree (group -> sub-group -> parent ->
# ledger), every figure computed bottom-up from ledger accounts. AccMst group
# rows store unreliable aggregates, so nothing here trusts them.
# ----------------------------------------------------------------------------
def build_trial_balance(acm, bom):
    SUPER = "A000000000"   # Accurate's synthetic super-root above the four roots
    accounts = {}
    for r in acm:
        code = r.get("Acc_code")
        if not code:
            continue
        op, cl = as_float(r.get("Op_bal")), as_float(r.get("Cl_bal"))
        node = {
            "id": code, "code": code, "name": (r.get("Name") or "").strip(),
            "type": "Group" if str(r.get("Grp_flag") or "").strip().upper() == "Y" else "Ledger",
            "final_grp": (r.get("Final_Grp") or None),
            "own_op_dr": op if str(r.get("Op_dbcr") or "D").upper() == "D" else 0.0,
            "own_op_cr": 0.0 if str(r.get("Op_dbcr") or "D").upper() == "D" else op,
            "own_per_dr": as_float(r.get("Db_amt")),
            "own_per_cr": as_float(r.get("Cr_amt")),
            "own_cl_dr": cl if str(r.get("Cl_dbcr") or "D").upper() == "D" else 0.0,
            "own_cl_cr": 0.0 if str(r.get("Cl_dbcr") or "D").upper() == "D" else cl,
        }
        accounts[code] = node

    children_of = {}
    for r in bom:
        p_, c_ = r.get("parent_code"), r.get("compon_code")
        if p_ == SUPER and c_ in accounts:   # synthetic super-root edge keeps BFS depth honest
            children_of.setdefault(SUPER, [])
            if c_ not in children_of[SUPER]:
                children_of[SUPER].append(c_)
            continue
        if p_ and c_ and p_ in accounts and c_ in accounts:
            children_of.setdefault(p_, [])
            if c_ not in children_of[p_]:
                children_of[p_].append(c_)

    # depth/parent from the super-root (BFS); 3 unreached AccMst rows are attached
    # under their Final_Grp root (they have zero balance, this is only for display)
    from collections import deque
    depth = {SUPER: -1}
    parent = {}
    q = deque([SUPER])
    while q:
        u = q.popleft()
        for v in children_of.get(u, []):
            if v not in depth:
                depth[v] = depth[u] + 1
                parent[v] = u
                q.append(v)
    for code, node in accounts.items():
        if code not in depth:
            fg = node["final_grp"]
            if fg in depth:
                depth[code] = depth[fg] + 1
                parent[code] = fg
            else:
                depth[code] = 0
                parent[code] = None

    # bottom-up subtree sums; leaves (no children) use their stored own amounts
    keys = ("op_dr", "op_cr", "per_dr", "per_cr", "cl_dr", "cl_cr")
    sums = {}
    active = {}
    def visit(u, seen):
        """returns dict of subtree sums"""
        if u in sums:
            return sums[u]
        node = accounts[u]
        kids = children_of.get(u, [])
        # groups store stale aggregates — ignore them entirely; only leaves contribute
        tot = ({k: node["own_" + k] for k in keys} if not kids
               else {k: 0.0 for k in keys})
        if u in seen:           # cycle guard: treat as leaf
            sums[u] = tot
            return tot
        seen = seen | {u}
        for v in kids:
            child = visit(v, seen)
            for k in keys:
                tot[k] += child[k]
        sums[u] = tot
        return tot

    def subtree_active(u, seen):
        node = accounts[u]
        kids = children_of.get(u, [])
        moving = sum(abs(node["own_" + k]) for k in keys) if not kids else 0.0
        any_child_active = False
        for v in kids:
            if v in seen:
                continue
            c_seen = seen | {u}
            if subtree_active(v, c_seen):
                any_child_active = True
        act = moving > 0 or any_child_active
        active[u] = act
        return act

    real_roots = [c for c in accounts if parent.get(c) == SUPER] or \
                 [c for c in accounts if depth.get(c, 99) == 0 and c in accounts]
    for root in real_roots:
        visit(root, frozenset())
        subtree_active(root, frozenset())
    # orphan subtrees terminated at depth 0 fallback
    for code in accounts:
        if code not in sums:
            visit(code, frozenset())
            active[code] = active.get(code, False) or subtree_active(code, frozenset())

    # DFS pre-order emission from the real roots (drive deck renders rows in order)
    rows = []
    totals = {k: 0.0 for k in keys}

    def emit(u, parent_p):
        node = accounts[u]
        if not active.get(u):
            return
        d = depth[u] if depth[u] >= 0 else 0
        p = node["id"] if parent_p is None else parent_p + "/" + node["id"]
        child_list = children_of.get(u, [])
        kept_kids = [v for v in child_list if active.get(v)]
        tot = sums[u]
        row = {
            "id": node["id"], "code": node["code"], "name": node["name"],
            "parent": parent[u] if parent[u] in accounts else None,
            "level": d + 1, "type": node["type"],
            "path": p, "p": p, "pid": (parent.get(u) if parent.get(u) in accounts else ""),
            "d": d,
            "grp": node["type"] == "Group",
            "k": bool(kept_kids),
            "is_bill": False,
            "op_dr": round(tot["op_dr"], 2), "op_cr": round(tot["op_cr"], 2),
            "per_dr": round(tot["per_dr"], 2), "per_cr": round(tot["per_cr"], 2),
            "cl_dr": round(tot["cl_dr"], 2), "cl_cr": round(tot["cl_cr"], 2),
            "odb": round(tot["op_dr"], 2), "ocr": round(tot["op_cr"], 2),
            "db": round(tot["per_dr"], 2), "cr": round(tot["per_cr"], 2),
            "cdb": round(tot["cl_dr"], 2), "ccr": round(tot["cl_cr"], 2),
        }
        row["net"] = round(row["cl_dr"] - row["cl_cr"], 2)
        rows.append(row)
        for v in child_list:
            emit(v, p)

    for root in sorted(real_roots, key=lambda c: accounts[c]["id"]):
        emit(root, None)

    roots_out = [r for r in rows if r["d"] == 0]
    for r in roots_out:
        for k in totals:
            totals[k] += r[k]
    for k in totals:
        totals[k] = round(totals[k], 2)
    totals["variance"] = round(
        abs(totals["op_dr"] - totals["op_cr"]) +
        abs(totals["per_dr"] - totals["per_cr"]) +
        abs(totals["cl_dr"] - totals["cl_cr"]), 2)
    totals["groups"] = sum(1 for r in rows if r["type"] == "Group")
    totals["ledgers"] = sum(1 for r in rows if r["type"] == "Ledger")
    totals["accounts"] = len(rows)
    return rows, roots_out, totals


# ----------------------------------------------------------------------------
# Rent & recovery — party-wise month cards for the current financial year.
# ----------------------------------------------------------------------------
def build_rent_dashboard(company, acm, inf, eff, tran_types):
    fin_from = as_date(company[0].get("fin_year_from"))
    fin_upto = as_date(company[0].get("fin_year_upto"))

    # --- rent series discovered from the voucher-type table (not hard-coded) ---
    rent_types = set()
    elec_account = None
    tds_like = set()
    for r in tran_types:
        bt, tt = str(r.get("BT") or "").strip(), str(r.get("Tran_type") or "").strip()
        name = str(r.get("Name") or "").upper()
        if bt == "SL" and "RENT" in name:
            rent_types.add(tt)
        if bt == "PU" and "ELECTRIC" in name and r.get("Acc_Code"):
            elec_account = str(r["Acc_Code"]).strip()
    name_by_code = {str(r.get("Acc_code") or "").strip(): str(r.get("Name") or "").upper()
                    for r in acm}
    for code, name in name_by_code.items():
        if "TDS" in name and (("DED" in name) or ("REC" in name)):
            tds_like.add(code)

    acc_master = {str(r.get("Acc_code") or "").strip(): r for r in acm}

    # --- index INF (one row per voucher: the primary/party leg) ---
    inf_by_id = {}          # ID_NO -> (inf row, date)  (used to read narrations)
    sl_rows, re_rows, jv_rows = [], [], []
    for r in inf:
        d = as_date(r.get("VchDate"))
        if not d:
            continue
        bt = str(r.get("BT") or "").strip()
        inf_by_id[str(r.get("ID_NO") or "").strip()] = (r, d)
        if bt == "SL" and str(r.get("Tran_Type") or "").strip() in rent_types:
            sl_rows.append((r, d))
        elif bt == "RE":
            re_rows.append((r, d))
        elif bt == "JV":
            jv_rows.append((r, d))

    all_dated = [d for _, d in sl_rows + re_rows + jv_rows]
    if not all_dated:
        months, latest = [], None
    else:
        latest = min(max(all_dated), fin_upto) if fin_upto else max(all_dated)
        months, cur, guard = [], fin_from.replace(day=1), 0
        while cur <= latest.replace(day=1) and guard < 36:
            months.append(month_label(cur))
            cur = datetime(cur.year + (cur.month == 12), (cur.month % 12) + 1, 1)
            guard += 1
    months_set = months
    month_idx = {m: i for i, m in enumerate(months_set)}

    def in_months(d):
        return month_label(d) in month_idx

    sl_fy = [(r, d) for r, d in sl_rows if in_months(d)]
    re_fy = [(r, d) for r, d in re_rows if in_months(d)]
    jv_fy = [(r, d) for r, d in jv_rows if in_months(d)]

    parties = sorted({str(r.get("Acc_Code") or "").strip() for r, _ in sl_fy})

    # --- classify JV vouchers into ELEC / TDS by their EFF double-entry lines ---
    eff_by_voucher = {}
    for r in eff:
        bt = str(r.get("BT") or "").strip()
        if bt == "JV":
            eff_by_voucher.setdefault(str(r.get("ID_NO") or "").strip(), []).append(r)

    elec_vouchers, tds_vouchers = {}, {}   # id_no -> list of eff lines
    for vid, lines in eff_by_voucher.items():
        accs = [str(l.get("Acc_Code") or "").strip() for l in lines]
        if elec_account and elec_account in accs:
            elec_vouchers[vid] = lines
            continue
        if tds_like and any(a in tds_like for a in accs):
            tds_vouchers[vid] = lines

    # INF rows per voucher are joined per-party further below.
    party_set = set(parties)

    def doc_month(d, narration):
        return parse_narration_month(narration) or d.replace(day=1)

    # --- collect party-leg vouchers for parties, grouped by party + month ---
    rent_docs, elec_docs, tds_docs = {}, {}, {}   # (party, month) -> list of inf rows+meta
    for (r, d) in sl_fy:
        acc = str(r.get("Acc_Code") or "").strip()
        if acc in party_set:
            rent_docs.setdefault((acc, month_label(d)), []).append((r, d))

    for vid, lines in elec_vouchers.items():
        # party = non-elec, rent-party leg on the debit side
        party_legs, when, narration = [], None, ""
        for l in lines:
            acc = str(l.get("Acc_Code") or "").strip()
            if acc in party_set and str(l.get("DbCr") or "").upper() == "D":
                party_legs.append(l)
        if not party_legs:
            continue
        for l in lines:
            when = as_date(l.get("VchDate")) or when
        narration = next((str(l.get("Naration") or "") for l in lines if l.get("Naration")), "")
        if not narration and vid in inf_by_id:
            narration = str(inf_by_id[vid][0].get("Naration") or "")
        m = month_label(doc_month(when, narration)) if when else None
        acc = str(party_legs[0].get("Acc_Code") or "").strip()
        elec_docs.setdefault((acc, m), []).append((vid, party_legs, when, narration))

    for vid, lines in tds_vouchers.items():
        party_legs, when, narration = [], None, ""
        for l in lines:
            acc = str(l.get("Acc_Code") or "").strip()
            if acc in party_set and str(l.get("DbCr") or "").upper() == "C":
                party_legs.append(l)
        if not party_legs:
            continue
        for l in lines:
            when = as_date(l.get("VchDate")) or when
        narration = next((str(l.get("Naration") or "") for l in lines if l.get("Naration")), "")
        if not narration and vid in inf_by_id:
            narration = str(inf_by_id[vid][0].get("Naration") or "")
        m = month_label(doc_month(when, narration)) if when else None
        acc = str(party_legs[0].get("Acc_Code") or "").strip()
        tds_docs.setdefault((acc, m), []).append((vid, party_legs, when, narration))

    # --- receipts credited to each party (RE vouchers, EFF party lines) ---
    receipts_by_party = {}
    for r in eff:
        if str(r.get("BT") or "").strip() != "RE":
            continue
        if str(r.get("DbCr") or "").upper() != "C":
            continue
        acc = str(r.get("Acc_Code") or "").strip()
        if acc not in party_set:
            continue
        d = as_date(r.get("VchDate"))
        if not d or not in_months(d):
            continue
        receipts_by_party.setdefault(acc, []).append((d, as_float(r.get("Tran_amt"))))

    def doc_row(r, d, amount, narration):
        acct = str(r.get("Acc_Code") or "").strip()
        return {
            "code": acct,
            "name": (acc_master.get(acct, {}) or {}).get("Name", acct) or acct,
            "vno": str(r.get("VchNo") or "").strip(),
            "id": str(r.get("ID_NO") or "").strip(),
            "date": fmt_date(d),
            "month": month_label(d),
            "amount": round(amount, 2),
            "narration": (narration or "").strip(),
            "drcr": str(r.get("DbCr") or "").strip().upper(),
        }

    def eff_leg_row(l, when):
        acc = str(l.get("Acc_Code") or "").strip()
        return {
            "code": acc,
            "name": (acc_master.get(acc, {}) or {}).get("Name", acc) or acc,
            "vno": str(l.get("VchNo") or "").strip(),
            "id": str(l.get("ID_NO") or "").strip(),
            "date": fmt_date(when),
            "month": month_label(when),
            "amount": round(as_float(l.get("Tran_amt")), 2),
            "narration": (str(l.get("Naration") or "")).strip(),
            "drcr": str(l.get("DbCr") or "").strip().upper(),
        }

    # --- assemble parties with FIFO allocation of receipts across bills ---
    out_parties = []
    total_rent = total_tds = total_elec = 0.0
    for acc in parties:
        master = acc_master.get(acc, {})
        name = (master.get("Name") or acc).strip()
        cl_bal = as_float(master.get("Cl_bal"))
        cl_dbcr = str(master.get("Cl_dbcr") or "D").strip().upper()
        ledger_balance = cl_bal if cl_dbcr == "D" else -cl_bal

        # bills in date order: opening balance first (it is the oldest obligation)
        bills = []
        op_bal = as_float(master.get("Op_bal"))
        op_dbcr = str(master.get("Op_dbcr") or "D").strip().upper()
        if op_bal > 0 and op_dbcr == "D":
            bills.append({"key": ("op", acc), "date": fin_from, "amount": op_bal, "kind": "opening"})

        for (party, m), items in rent_docs.items():
            if party != acc:
                continue
            gross = sum(as_float(r.get("tran_amt")) for r, _ in items)
            d0 = min(d for _, d in items)
            bills.append({"key": ("rent", m, party), "date": d0, "amount": gross, "kind": "rent", "month": m})

        for (party, m), items in elec_docs.items():
            if party != acc:
                continue
            amt = sum(as_float(l.get("Tran_amt")) for _, legs, _, _ in items for l in legs)
            d0 = min(w for _, _, w, _ in items)
            bills.append({"key": ("elec", m, party), "date": d0, "amount": amt, "kind": "elec", "month": m})

        tds_by_month = {}
        for (party, m), items in tds_docs.items():
            if party == acc and m:
                tds_by_month[m] = sum(as_float(l.get("Tran_amt"))
                                      for _, legs, _, _ in items for l in legs)

        bills.sort(key=lambda b: (b["date"], {"opening": 0, "rent": 1, "elec": 2}[b["kind"]]))

        pool = sum(a for _, a in receipts_by_party.get(acc, []))
        if op_bal > 0 and op_dbcr == "C":
            pool += op_bal   # advance received in the past, consumed FY bills first

        paid_map = {}
        for bill in bills:
            due = bill["amount"]
            if bill["kind"] == "rent":
                due = max(0.0, due - tds_by_month.get(bill["month"], 0.0))
            alloc = min(pool, due)
            pool = max(0.0, pool - alloc)
            paid_map[bill["key"]] = alloc

        # months in which this party has any document
        party_months = [m for m in months_set
                        if (acc, m) in rent_docs or (acc, m) in elec_docs or (acc, m) in tds_docs]

        cards = []
        billed = collected = tds_sum = 0.0
        for m in party_months:
            card = {"month": m, "rent": None, "tds": None, "elec": None,
                    "paid_by_receipt": False, "settled": False}

            r_items = rent_docs.get((acc, m))
            if r_items:
                gross = sum(as_float(r.get("tran_amt")) for r, _ in r_items)
                tds_m = tds_by_month.get(m, 0.0)
                net = round(gross - tds_m, 2)
                rows_ = [doc_row(r, d, as_float(r.get("tran_amt")), None)
                         for r, d in sorted(r_items, key=lambda x: (x[1], vno_key(x[0].get("VchNo"))))]
                d0 = min(d for _, d in r_items)
                alloc = paid_map.get(("rent", m, acc), 0.0)
                due_date_idx = month_idx[m]
                status = "Paid" if alloc >= max(0.0, gross - tds_m) - 1.0 else (
                    "Pending" if due_date_idx == len(months_set) - 1 else "Overdue")
                card["rent"] = {
                    "no": "SL/" + "/".join(x["vno"] for x in rows_),
                    "type": "rent", "month": m, "date": fmt_date(d0),
                    "gross": round(gross, 2), "tds": round(tds_m, 2), "net": net,
                    "status": status, "rows": rows_,
                }
                billed += gross
                if status == "Paid":
                    collected += net
                card["paid_by_receipt"] = card["paid_by_receipt"] or alloc > 0.01
                total_rent += gross

            e_items = elec_docs.get((acc, m))
            if e_items:
                amt = sum(as_float(l.get("Tran_amt")) for _, legs, _, _ in e_items for l in legs)
                d0 = min(w for _, _, w, _ in e_items)
                vnos = sorted({str(l.get("VchNo") or "").strip() for _, legs, _, _ in e_items for l in legs},
                              key=vno_key)
                rows_ = [eff_leg_row(l, w) for _, legs, w, _ in sorted(e_items, key=lambda x: (x[2], vno_key(x[0]))) for l in legs]
                alloc = paid_map.get(("elec", m, acc), 0.0)
                status = "Paid" if alloc >= amt - 1.0 else (
                    "Pending" if month_idx[m] == len(months_set) - 1 else "Overdue")
                narration = next((n for _, _, _, n in e_items if n), "")
                card["elec"] = {
                    "no": "ELECJV/" + "/".join(vnos),
                    "type": "elec", "month": m, "date": fmt_date(d0),
                    "amt": round(amt, 2), "status": status, "units": None,
                    "meter": None, "rows": rows_, "narration": narration,
                }
                billed += amt
                if status == "Paid":
                    collected += amt
                card["paid_by_receipt"] = card["paid_by_receipt"] or alloc > 0.01
                total_elec += amt

            t_items = tds_docs.get((acc, m))
            if t_items:
                amt = sum(as_float(l.get("Tran_amt")) for _, legs, _, _ in t_items for l in legs)
                d0 = min(w for _, _, w, _ in t_items)
                vnos = sorted({str(l.get("VchNo") or "").strip() for _, legs, _, _ in t_items for l in legs},
                              key=vno_key)
                rows_ = [eff_leg_row(l, w) for _, legs, w, _ in sorted(t_items, key=lambda x: (x[2], vno_key(x[0]))) for l in legs]
                card["tds"] = {
                    "no": "TDSJV/" + "/".join(vnos),
                    "type": "tds", "month": m, "date": fmt_date(d0),
                    "tds": round(amt, 2), "status": "Booked",
                    "rows": rows_,
                    "narration": next((n for _, _, _, n in t_items if n), ""),
                }
                tds_sum += amt
                total_tds += amt

            card["settled"] = all(x is None or x["status"] == "Paid"
                                  for x in (card["rent"], card["elec"]))
            cards.append(card)

        docs = []
        for c in cards:
            for key in ("rent", "tds", "elec"):
                if c[key]:
                    docs.append(c[key])

        months_billed = len([c for c in cards if c["rent"]]) or 1
        rent_avg = round(sum(c["rent"]["gross"] for c in cards if c["rent"]) / months_billed, 2) if months_billed else 0.0

        out_parties.append({
            "id": acc,
            "name": name,
            "flat": None,
            "pan": None,
            "rent": rent_avg,
            "ledger_balance": round(ledger_balance, 2),
            "cards": cards,
            "docs": docs,
        })

    # enrich with addresses / PAN from Addr table is done by caller (kept separate)
    tds_party_vouchers = {vid for items in tds_docs.values() for (vid, _, _, _) in items}
    elec_party_vouchers = {vid for items in elec_docs.values() for (vid, _, _, _) in items}
    stats = {
        "parties": len(out_parties),
        "months": len(months_set),
        "rent_vouchers": len(sl_fy),
        "tds_vouchers": len(tds_party_vouchers),
        "power_vouchers": len(elec_party_vouchers),
        "receipts": len(re_fy),
        "latest": months_set[-1] if months_set else None,
    }
    totals = {
        "rent_billed": round(total_rent, 2),
        "electricity_billed": round(total_elec, 2),
        "tds_booked": round(total_tds, 2),
    }
    return {"months": months_set, "parties": out_parties, "stats": stats, "totals": totals}


def build_payload():
    ap = AccessParser(DB_PATH)
    company = load_rows(ap, "Company")
    acm = load_rows(ap, "AccMst")
    tran_types = load_rows(ap, "TranType")
    inf = load_rows(ap, "INF")
    eff = load_rows(ap, "EFF")
    bom = load_rows(ap, "AccBom")
    try:
        addr = {str(r.get("Acc_code") or "").strip(): r for r in load_rows(ap, "Addr")}
    except Exception:
        addr = {}

    tb_rows, tb_roots, tb_totals = build_trial_balance(acm, bom)
    rent = build_rent_dashboard(company, acm, inf, eff, tran_types)

    # address / PAN enrichment for rent parties
    for p in rent["parties"]:
        a = addr.get(p["id"], {})
        lines = [(a.get(k) or "") for k in ("Address_1", "Address_2", "Address_3")]
        city, state, pin = (a.get("City") or ""), (a.get("State") or ""), (a.get("Pin") or "")
        addr_text = ", ".join(x for x in (*lines, city, state) if x)
        if pin:
            addr_text = ", ".join(x for x in (addr_text, str(pin)) if x)
        p["flat"] = addr_text or f"Account {p['id']}"
        p["pan"] = (a.get("PAN_NO") or "—") or "—"
        p["gstin"] = (a.get("SST_NO") or "—") or "—"

    payload = OrderedDict()
    payload["company"] = (company[0].get("comp_name") or "") if company else ""
    payload["source"] = os.path.basename(DB_PATH)
    payload["fin_year"] = {
        "from": str(as_date(company[0].get("fin_year_from")).date()) if company else None,
        "upto": str(as_date(company[0].get("fin_year_upto")).date()) if company else None,
    }
    payload["generated_at"] = datetime.now().strftime("%d %b %Y, %H:%M:%S")
    payload["months"] = rent["months"]
    payload["stats"] = rent["stats"]
    payload["rent_totals"] = rent["totals"]
    payload["parties"] = rent["parties"]
    payload["trial_balance"] = {"rows": tb_rows, "roots": [r["id"] for r in tb_roots], "totals": tb_totals}
    return payload


def get_payload():
    key = db_key()
    with _cache_lock:
        if _cache["key"] == key and _cache["payload"] is not None:
            return _cache["payload"]
        payload = build_payload()
        _cache.update(key=key, payload=payload, built_at=datetime.now().isoformat(timespec="seconds"))
        return payload


# ----------------------------------------------------------------------------
# Minimal HTTP server: serves the drive design at / (live-wired) and the
# month-cards page at /month-cards.html; live JSON at /api/data
# ----------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "AccurateLive/1.0"

    def _send(self, code, body, ctype):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path in ("/", "/index.html", "/ledgerlive.html", "/deck"):
            try:
                with open(LEDGER_HTML, "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except OSError:
                self._send(500, "ledgerlive.html not found next to app.py", "text/plain; charset=utf-8")
        elif path == "/month-cards.html":
            try:
                with open(MONTH_CARDS_HTML, "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except OSError:
                self._send(500, "month-cards.html not found next to app.py", "text/plain; charset=utf-8")
        elif path == "/api/data":
            try:
                payload = get_payload()
                self._send(200, json.dumps(payload, default=str),
                           "application/json; charset=utf-8")
            except FileNotFoundError:
                self._send(500, json.dumps({"error": f"database not found: {DB_PATH}"}),
                           "application/json; charset=utf-8")
            except Exception as e:  # keep the dashboard alive, surface the reason
                self._send(500, json.dumps({"error": str(e)}),
                           "application/json; charset=utf-8")
        elif path == "/api/aliases":
            try:
                with open(ALIAS_STORE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    data = {}
                self._send(200, json.dumps({"aliases": data}),
                           "application/json; charset=utf-8")
            except (OSError, json.JSONDecodeError):
                self._send(200, json.dumps({"aliases": {}}),
                           "application/json; charset=utf-8")
        elif path == "/api/refresh":
            with _cache_lock:
                _cache.update(key=None, payload=None)
            self._send(200, json.dumps({"ok": True}), "application/json; charset=utf-8")
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        else:
            self._send(404, "Not found", "text/plain; charset=utf-8")

    def do_POST(self):
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/api/aliases":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > 2_000_000:
                    self._send(400, json.dumps({"error": "bad content length"}),
                               "application/json; charset=utf-8")
                    return
                body = self.rfile.read(length)
                data = json.loads(body.decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"error": "invalid JSON body"}),
                           "application/json; charset=utf-8")
                return
            aliases = data.get("aliases") if isinstance(data, dict) else None
            if not isinstance(aliases, dict) or len(aliases) > 5000:
                self._send(400, json.dumps({"error": "expected {'aliases': {...}} with at most 5000 entries"}),
                           "application/json; charset=utf-8")
                return
            clean = {}
            for k, v in aliases.items():
                if not isinstance(k, str) or len(k) > 40:
                    continue
                if not isinstance(v, dict):
                    continue
                alias = str(v.get("alias") or "")[:120].strip()
                group = str(v.get("group") or "")[:120].strip()
                if not alias and not group:
                    continue
                clean[k] = {"alias": alias, "group": group}
            tmp = ALIAS_STORE + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(clean, f, ensure_ascii=False)
                os.replace(tmp, ALIAS_STORE)
            except OSError as e:
                self._send(500, json.dumps({"error": f"could not write alias store: {e}"}),
                           "application/json; charset=utf-8")
                return
            self._send(200, json.dumps({"ok": True, "count": len(clean)}),
                       "application/json; charset=utf-8")
        else:
            self._send(404, "Not found", "text/plain; charset=utf-8")

    def log_message(self, fmt, *args):
        pass  # quiet


def main():
    global DB_PATH, PORT, HOST
    ap = argparse.ArgumentParser(description="Accurate.Mdb live dashboard")
    ap.add_argument("--db", help="path to Accurate.Mdb (overrides DB_PATH in this file)")
    ap.add_argument("--port", type=int, default=PORT, help=f"port (default {PORT})")
    ap.add_argument("--host", default=HOST, help=f"bind address (default {HOST})")
    args = ap.parse_args()
    if args.db:
        DB_PATH = args.db
    PORT, HOST = args.port, args.host

    if not os.path.isfile(DB_PATH):
        sys.exit(f"Database not found: {DB_PATH}\nEdit DB_PATH at the top of app.py or pass --db.")

    # warm the cache so the first page load is fast
    try:
        get_payload()
        print(f"Loaded {DB_PATH}")
    except Exception as e:
        print(f"Warning: initial load failed ({e}); will retry on request.")

    print(f"Serving on http://localhost:{PORT}  (Ctrl+C to stop)")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
