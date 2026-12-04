import unittest
from app.trial_balance import build_trial_balance

class TrialBalanceTests(unittest.TestCase):
    def test_aggregates_leaf_amounts_not_group_values(self):
        acm = [
            {'Acc_code':'A000000001','Name':'Assets','Grp_flag':'Y','Cl_bal':9999},
            {'Acc_code':'cash','Name':'Cash','Grp_flag':'N','Op_bal':10,'Op_dbcr':'D','Db_amt':5,'Cr_amt':2,'Cl_bal':13,'Cl_dbcr':'D'},
            {'Acc_code':'A000000002','Name':'Liabilities','Grp_flag':'Y'},
            {'Acc_code':'credit','Name':'Credit','Grp_flag':'N','Op_bal':10,'Op_dbcr':'C','Db_amt':2,'Cr_amt':5,'Cl_bal':13,'Cl_dbcr':'C'},
        ]
        bom = [{'parent_code':'A000000000','compon_code':'A000000001'},
               {'parent_code':'A000000001','compon_code':'cash'},
               {'parent_code':'A000000000','compon_code':'A000000002'},
               {'parent_code':'A000000002','compon_code':'credit'}]
        rows, roots, totals = build_trial_balance(acm, bom)
        self.assertEqual([r['id'] for r in rows], ['A000000001','cash','A000000002','credit'])
        self.assertEqual((totals['cl_dr'], totals['cl_cr'], totals['variance']), (13,13,0))
        self.assertEqual(rows[1]['p'], 'A000000001/cash')

if __name__ == '__main__': unittest.main()
