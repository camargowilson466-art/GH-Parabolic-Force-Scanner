# -*- coding: utf-8 -*-
import io,sys,zipfile,csv,unittest
from datetime import datetime,timezone
from pathlib import Path
from coin_research import normalize_bars,study_flow,study_moves,study_clusters,load_local_bars,render_svg,aggregate_bars

class LaboratoryTests(unittest.TestCase):
    def setUp(self):
        t=1794441600000
        self.bars=normalize_bars([[t+i*60000,1.,1.012,0.997,1.+i*.0001,10000,0,10000,50,0,7800 if i==125 else 6000] for i in range(260)])

    def test_buy_event_and_no_present_candle_future(self):
        e=study_flow(self.bars,min_usdt=7000,multiple=1,share=.7)
        self.assertEqual(len(e),1)
        self.assertEqual(e[0]['side'],'COMPRA')
        self.assertEqual(e[0]['t'],self.bars[125]['t'])
        self.assertAlmostEqual(e[0]['up5'],(1.012/self.bars[125]['c']-1)*100,places=3)
        self.assertTrue('outcome' in e[0])

    def test_moves_both_directions(self):
        b=normalize_bars([[1794441600000+i*60000,1.,1.02,.98,1+(.001*i if i<170 else .17-.004*(i-170)),1,0,1000,20,0,650] for i in range(260)])
        m=study_moves(b)
        self.assertTrue(any(x['pct']>0 for x in m));self.assertTrue(any(x['pct']<0 for x in m))

    def test_aggregation_and_svg(self):
        a=aggregate_bars(self.bars,'5m')
        self.assertEqual(len(a),52)
        self.assertAlmostEqual(a[0]['q'],50000)
        self.assertIn('<svg',render_svg(self.bars,[]))

    def test_zip_local_filters_other_symbol(self):
        r=[[1794441600000,1,1,1,1,10,0,10,1,0,8,0]]
        c=io.StringIO();w=csv.writer(c);w.writerows(r)
        buffer=io.BytesIO()
        with zipfile.ZipFile(buffer,'w') as z:z.writestr('DODOXUSDT-1m-2026-11-12.csv',c.getvalue())
        import tempfile
        with tempfile.NamedTemporaryFile(suffix='.zip') as f:
            f.write(buffer.getvalue());f.flush()
            self.assertEqual(len(load_local_bars(f.name,'DODOXUSDT')),1)
            self.assertEqual(len(load_local_bars(f.name,'ERAUSDT')),0)

if __name__=='__main__':unittest.main()
