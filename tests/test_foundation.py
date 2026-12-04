import tempfile
import unittest
from pathlib import Path

from app.db import Store
from app.discovery import scan_root


class FoundationTests(unittest.TestCase):
    def test_discovery_keeps_all_mdbs_and_root_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            year = root / 'Company' / '2526'
            year.mkdir(parents=True)
            for p in (root / 'loose.MDB', year / 'Accurate.Mdb', year / 'backup.mdb'):
                p.write_bytes(b'not opened')
            (year / 'ignored.txt').write_text('x')
            result = scan_root(root)
            self.assertEqual(len(result['entries']), 3)
            self.assertEqual(result['errors'], [])
            items = {e['name']: e for e in result['entries']}
            self.assertEqual((items['Accurate.Mdb']['company'], items['Accurate.Mdb']['year']), ('Company', '2526'))
            self.assertEqual(items['loose.MDB']['company'], '(root)')

    def test_aliases_persist_in_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'ledgerx.db'
            store = Store(path)
            store.save_aliases({'abc': {'alias': 'Cash', 'group': 'Assets'}})
            store.close()
            store = Store(path)
            self.assertEqual(store.get_aliases()['abc'], {'alias': 'Cash', 'group': 'Assets'})
            store.close()


if __name__ == '__main__':
    unittest.main()
