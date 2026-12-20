import importlib.machinery, importlib.util, unittest
from unittest.mock import patch
from pathlib import Path
p=Path(__file__).with_name('GH_Parabolico_V10_FER.pyw')
loader=importlib.machinery.SourceFileLoader('scanner',str(p)); spec=importlib.util.spec_from_loader(loader.name,loader)
scanner=importlib.util.module_from_spec(spec);loader.exec_module(scanner)
class Tests(unittest.TestCase):
    def test_columns(self):
        r=dict(symbol='ABCUSDT',tf='1h',phase='ACTIVA',side='LONG',score=52.5,fer=70.2,fer_phase='RÁPIDA',velocity=.12345,acceleration=.04567,efficiency=.8,taker_imbalance=.3,rvol=2.2,move=1.2,z=1.4,expansion=1.5,volume=3000000,price=.25,observed_utc='2026-11-05T00:00:00+00:00',jenkins_force=2.1,origin='FER + JENKINS')
        vals=scanner.display_values(r)
        self.assertEqual(len(vals),len(scanner.App.COLS))
        self.assertEqual(vals[scanner.App.COLS.index('fer')],'70.2')
        self.assertEqual(vals[scanner.App.COLS.index('velocity')],'+0.12345')
        self.assertEqual(vals[scanner.App.COLS.index('rvol')],'2.20')
        self.assertEqual(vals[scanner.App.COLS.index('jenkins_force')],'2.10')
    def test_jenkins_live_formula(self):
        bars=[[i*3600000,'1','2','1','1.2','100']+[0]*6 for i in range(10)]
        bars[-1][5]='200';bars[-1][4]='1.3';bars[-3][4]='1.2'
        with patch.object(scanner,'request',return_value=bars):
            j=scanner.jenkins_one('ABCUSDT')
        self.assertAlmostEqual(j['jenkins_force'],2)
        self.assertEqual(j['jenkins_side'],'LONG')
    def test_universe_union(self):
        symbols=[{'symbol':f'COIN{i}USDT','contractType':'PERPETUAL','quoteAsset':'USDT','status':'TRADING'} for i in range(4)]
        ticks=[{'symbol':f'COIN{i}USDT','quoteVolume':str(4000000-i*1500000)} for i in range(4)]
        def fake(path,params=None):return {'symbols':symbols} if 'exchangeInfo' in path else ticks
        with patch.object(scanner,'request',side_effect=fake):
            base=scanner.get_universe(2,2000000)
            extended=scanner.get_universe(2,2000000,True)
        self.assertEqual(len(base),2)
        self.assertEqual(len(extended),4)
if __name__=='__main__':unittest.main()
