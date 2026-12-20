import unittest
from direction_resolver import normalize_side,infer_analysis_side,resolve_side

class DirectionTests(unittest.TestCase):
    def test_bull(self):
        a={'sufficient':True,'scenario':{'state':'RUPTURA ALCISTA (2 CIERRES)'}}
        self.assertEqual(resolve_side('AUTO',a),'LONG')
        self.assertEqual(resolve_side('SHORT',a),'SHORT')
    def test_bear(self):
        a={'sufficient':True,'scenario':{'state':'RUPTURA BAJISTA (2 CIERRES)'}}
        self.assertEqual(resolve_side('AUTO',a),'SHORT')
        self.assertEqual(resolve_side('LONG',a),'LONG')
    def test_unconfirmed(self):
        for a in ({'sufficient':True,'scenario':{'state':'DIRECCIÓN NO CONFIRMADA'}},{'sufficient':False,'scenario':{'state':'RUPTURA BAJISTA (2 CIERRES)'}},{}):
            self.assertIsNone(resolve_side('AUTO',a))
    def test_scanner(self):
        self.assertEqual(normalize_side(' short '),'SHORT')
        self.assertIsNone(normalize_side('NEUTRAL'))

if __name__=='__main__':unittest.main()
