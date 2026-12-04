"""Load the Accurate trial balance using the supplied app's calculations."""
from pathlib import Path
from .trial_balance import build_trial_balance


def load_rows(parser, table):
    raw = parser.parse_table(table)
    cols = list(raw)
    count = len(raw[cols[0]]) if cols else 0
    result = []
    for i in range(count):
        row = {}
        for c in cols:
            v = raw[c][i]
            row[c] = (v.strip() or None) if isinstance(v, str) else v
        result.append(row)
    return result


def calculate(path):
    from access_parser import AccessParser
    # Parse a read-only snapshot, not the live database: access-parser opens the
    # file itself and can read an inconsistent file if it changes during parsing.
    import tempfile
    import shutil
    source = Path(path)
    before = source.stat()
    with tempfile.TemporaryDirectory(prefix='ledgerx-') as tmp:
        snapshot = Path(tmp) / 'source.mdb'
        shutil.copyfile(source, snapshot)
        after = source.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise RuntimeError('The source database changed while being copied. Please retry.')
        parser = AccessParser(str(snapshot))
        company = load_rows(parser, 'Company')
        acm = load_rows(parser, 'AccMst')
        bom = load_rows(parser, 'AccBom')
    if not acm:
        raise ValueError('AccMst is empty; no trial balance can be calculated.')
    # Refuse cyclic hierarchies: the original recursive emitter would loop.
    graph = {}
    codes = {r.get('Acc_code') for r in acm}
    for r in bom:
        parent, child = r.get('parent_code'), r.get('compon_code')
        if parent in codes and child in codes:
            graph.setdefault(parent, []).append(child)
    visiting, done = set(), set()
    def check(node):
        if node in visiting:
            raise ValueError('AccBom contains a cycle; cannot calculate a reliable trial balance.')
        if node in done:
            return
        visiting.add(node)
        for child in graph.get(node, []):
            check(child)
        visiting.remove(node)
        done.add(node)
    for code in codes:
        check(code)
    rows, _, totals = build_trial_balance(acm, bom)
    name = str(company[0].get('comp_name') or source.name) if company else source.name
    return rows, totals, name
