# -*- coding: utf-8 -*-
import unittest
import math
from tp_sl_research import build_plan, historical_barriers
from technical_patterns import analyze,technical_svg


def series(n=700):
    b=[];p=1.0;t=1794441600000
    for i in range(n):
        nxt=p*(1+.0012*math.sin(i*.3)+.00022*math.cos(i*.13))
        b.append(dict(t=t+60000*i,o=p,c=nxt,h=max(p,nxt)*1.001,l=min(p,nxt)*.999,q=10000,b=6200,s=3800,n=99))
        p=nxt
    return b

class TPTests(unittest.TestCase):
    def setUp(self):
        self.bars=series()
        self.analysis=analyze(self.bars,'1m')
    def test_three_tps_each_direction_and_stop(self):
        for side in ('LONG','SHORT'):
            with self.subTest(side=side):
                p=build_plan(self.bars,self.analysis,'1m',side,0.30,12)
                self.assertEqual(len(p['targets']),3)
                self.assertGreater(p['entry'],0)
                targets=[v['price'] for v in p['targets']]
                if side=='LONG':
                    self.assertTrue(all(v>p['entry'] for v in targets))
                    self.assertLess(p['sl']['price'],p['entry'])
                    self.assertEqual(targets,sorted(targets))
                else:
                    self.assertTrue(all(v<p['entry'] for v in targets))
                    self.assertGreater(p['sl']['price'],p['entry'])
                    self.assertEqual(targets,sorted(targets,reverse=True))
                for v in p['targets']:
                    self.assertAlmostEqual(v['net_gain_pct'],v['gross_gain_pct']-.30)
                    self.assertAlmostEqual(v['rr_net'],v['net_gain_pct']/p['sl']['net_loss_pct'])
    def test_insufficient_stats_are_not_probabilities(self):
        small=self.bars[:80]
        p=build_plan(small,analyze(small,'1m'),'1m','LONG',.3,12)
        self.assertTrue(all(x['stats']['status']=='NO CALIBRABLE' for x in p['targets']))
        self.assertTrue(all(x['stats']['observed_fraction'] is None for x in p['targets']))
    def test_no_future_after_cutoff(self):
        original=self.bars[:500]
        changed=list(original)+[dict(x,c=x['c']*15,h=x['h']*15,l=x['l']*15) for x in self.bars[500:]]
        a=build_plan(original,analyze(original,'1m'),'1m','LONG',.3,12)
        b=build_plan(changed[:500],analyze(changed[:500],'1m'),'1m','LONG',.3,12)
        self.assertEqual(a,b)
    def test_invalid_cost_or_horizon(self):
        with self.assertRaises(ValueError):build_plan(self.bars,self.analysis,'1m','LONG',-1,12)
        with self.assertRaises(ValueError):build_plan(self.bars,self.analysis,'1m','LONG',.3,0)
    def test_histogram_and_svg_overlay(self):
        p=build_plan(self.bars,self.analysis,'1m','LONG',.3,12)
        html=technical_svg(self.bars,'1m',[],tp_plan=p)
        self.assertIn('<svg',html)
        self.assertIn('ENTRADA',html)
        self.assertTrue(p['targets'])
    def test_hist_results_not_same_bar_order(self):
        bars=self.bars[:90]
        # Altos y bajos extremos en velas futuras, tocarían ambos lados.
        for i in range(30,len(bars)):
            bars[i]['h']=bars[i]['c']*3
            bars[i]['l']=bars[i]['c']/3
        h=historical_barriers(bars,'LONG',.01,.01,horizon=3,min_sample=1)
        self.assertEqual(h['wins'],0)
        self.assertEqual(h['losses'],0)
        self.assertGreater(h['ambiguous'],0)
        self.assertIsNone(h['observed_fraction'])

if __name__=='__main__':unittest.main(verbosity=2)
