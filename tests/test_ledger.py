import unittest
from app.ledger import build_ledger

class LedgerTests(unittest.TestCase):
    def test_uid_composite_date_filter_and_balance(self):
        account = {'Acc_code':'A','Name':'Party','Op_bal':100,'Op_dbcr':'D','Db_amt':30,'Cr_amt':50}
        company = {'fin_year_from':'2025-04-01','fin_year_upto':'2026-03-31'}
        headers = [{'UId':1,'BT':'JV','VchNo':'1','Tran_Type':'01','Naration':'correct'},
                   {'UId':1,'BT':'RE','VchNo':'2','Tran_Type':'02','Naration':'wrong'}]
        entries = [
          {'Acc_Code':'A','UId':1,'BT':'JV','VchNo':'1','Tran_Type':'01','VchDate':'2025-04-02','DbCr':'D','Tran_amt':30},
          {'Acc_Code':'A','UId':1,'BT':'RE','VchNo':'2','Tran_Type':'02','VchDate':'2025-04-03','DbCr':'C','Tran_amt':50},
          {'Acc_Code':'A','UId':2,'BT':'JV','VchNo':'3','Tran_Type':'51','VchDate':'2025-04-03','DbCr':'D','Tran_amt':999},
          {'Acc_Code':'A','UId':3,'BT':'JV','VchNo':'4','Tran_Type':'01','VchDate':'2027-04-03','DbCr':'D','Tran_amt':999},
        ]
        result = build_ledger(account,entries,headers,company)
        self.assertEqual([r['narration'] for r in result['entries']], ['correct','wrong'])
        self.assertEqual(result['closing'],80)
        self.assertTrue(result['reconciled'])

    def test_missing_header_warns(self):
        account = {'Acc_code':'A','Op_bal':0,'Db_amt':5,'Cr_amt':0}
        company = {'fin_year_from':'2025-04-01','fin_year_upto':'2026-03-31'}
        entries = [{'Acc_Code':'A','UId':1,'BT':'JV','VchNo':'1','Tran_Type':'01','VchDate':'2025-04-02','DbCr':'D','Tran_amt':5}]
        result = build_ledger(account,entries,[],company)
        self.assertFalse(result['reconciled'])
        self.assertEqual(result['unmatched'],1)

if __name__ == '__main__': unittest.main()
