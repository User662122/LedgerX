"""Accurate detail ledger, adapted from Codddd's reconstructed ledger query.

See AccLink/Forms/Reports_Ledger_FinalAccounts/FrmLdrPrnTree_Query.frm:
AccMst + EFF + INF, fiscal date range, UID join, voucher-type 51 exclusion,
chronological ordering and opening balance. The original is reconstructed and
some of its VB6 control flow is not reliably recoverable; reconciliation with
an actual Accurate report is still required.
"""
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
import shutil
import tempfile
from .reader import load_rows
from .trial_balance import as_date


def money(value):
    return Decimal(str(value or 0))


def _text(value):
    return str(value if value is not None else '').strip()


def _key(row):
    return tuple(_text(row.get(k)) for k in ('UId', 'BT', 'VchNo', 'Tran_Type'))


def build_ledger(account, entries, headers, company, accounts=()):
    if not company:
        raise ValueError('Company financial year is missing.')
    start = as_date(company.get('fin_year_from'))
    end = as_date(company.get('fin_year_upto'))
    if not start or not end or start > end:
        raise ValueError('Company financial year is invalid.')
    by_key = defaultdict(list)
    for header in headers:
        by_key[_key(header)].append(header)
    names = {_text(r.get('Acc_code')): _text(r.get('Name')) for r in accounts}
    code = _text(account.get('Acc_code'))
    opening = money(account.get('Op_bal'))
    side = _text(account.get('Op_dbcr')).upper()
    if side not in ('D', 'C') and opening:
        raise ValueError('Unknown opening balance direction.')
    balance = opening if side != 'C' else -opening
    rows, unmatched = [], 0
    for entry in entries:
        if _text(entry.get('Acc_Code')) != code or _text(entry.get('Tran_Type')) == '51':
            continue
        when = as_date(entry.get('VchDate'))
        if not when:
            unmatched += 1
            continue
        if not start.date() <= when.date() <= end.date():
            continue
        matches = by_key[_key(entry)]
        if len(matches) != 1:
            unmatched += 1
            continue
        header = matches[0]
        drcr = _text(entry.get('DbCr')).upper()
        if drcr not in ('D', 'C'):
            raise ValueError('A voucher line has an unknown debit/credit direction.')
        amount = money(entry.get('Tran_amt'))
        counterpart = _text(entry.get('Acc_Code2'))
        rows.append({'date': when.strftime('%Y-%m-%d'), 'voucher': _text(entry.get('VchNo')),
                     'book': _text(entry.get('BT')), 'type': _text(entry.get('Tran_Type')),
                     'line': entry.get('Line_no') or 0, 'reference': _text(header.get('RefNo')),
                     'particulars': names.get(counterpart, counterpart),
                     'narration': _text(entry.get('Naration') or header.get('Naration')),
                     'debit': amount if drcr == 'D' else Decimal(0),
                     'credit': amount if drcr == 'C' else Decimal(0)})
    rows.sort(key=lambda r: (r['date'], r['voucher'], r['book'], str(r['line'])))
    debit = credit = Decimal(0)
    for row in rows:
        debit += row['debit']; credit += row['credit']
        balance += row['debit'] - row['credit']
        row['balance'] = float(abs(balance))
        row['balance_side'] = 'Dr' if balance >= 0 else 'Cr'
        row['debit'], row['credit'] = float(row['debit']), float(row['credit'])
    master_debit, master_credit = money(account.get('Db_amt')), money(account.get('Cr_amt'))
    return {'name': _text(account.get('Name')), 'code': code, 'start': start.strftime('%Y-%m-%d'),
            'end': end.strftime('%Y-%m-%d'), 'opening': float(opening), 'opening_side': side,
            'closing': float(abs(balance)), 'closing_side': 'Dr' if balance >= 0 else 'Cr',
            'entries': rows, 'debit': float(debit), 'credit': float(credit),
            'master_debit': float(master_debit), 'master_credit': float(master_credit),
            'unmatched': unmatched,
            'reconciled': not unmatched and abs(debit-master_debit) < Decimal('.01') and abs(credit-master_credit) < Decimal('.01')}


def read_ledger(path, code):
    from access_parser import AccessParser
    source = Path(path)
    before = source.stat()
    with tempfile.TemporaryDirectory(prefix='ledgerx-') as tmp:
        snapshot = Path(tmp) / 'source.mdb'
        shutil.copyfile(source, snapshot)
        after = source.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise RuntimeError('The source database changed while being copied. Please retry.')
        parser = AccessParser(str(snapshot))
        accounts = load_rows(parser, 'AccMst')
        entries = load_rows(parser, 'EFF')
        headers = load_rows(parser, 'INF')
        company = load_rows(parser, 'Company')
    account = next ( (r for r in accounts if _text(r.get('Acc_code')) == code), None)
    if not account or _text(account.get('Grp_flag')).upper() == 'Y':
        raise ValueError('Ledger account not found.')
    return build_ledger(account, entries, headers, company[0] if company else None, accounts)
