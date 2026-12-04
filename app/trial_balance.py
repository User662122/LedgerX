"""Accurate trial balance logic adapted from the supplied app.py."""
from datetime import datetime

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

