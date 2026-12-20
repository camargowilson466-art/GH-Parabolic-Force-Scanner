import unittest

from market_confirmation import (
    CONFIRMED, DIVERGENT, PENDING, UNAVAILABLE, Snapshot, breakout, sample,
)
from paper_market import PaperMarket, Settings


class ConfirmationTests(unittest.TestCase):
    def test_requires_movement_and_aggressors_in_both_markets(self):
        self.assertEqual(Snapshot(3,3,.3,futures_delta=.2).decide(1).state,CONFIRMED)
        self.assertEqual(Snapshot(.1,3,.3,futures_delta=.2).decide(1).state,PENDING)
        self.assertEqual(Snapshot(3,3,.3,futures_delta=-.2).decide(1).state,DIVERGENT)
        self.assertEqual(Snapshot(3,3,.3).decide(1).state,UNAVAILABLE)
        self.assertEqual(Snapshot(-3,-3,-.3,futures_delta=-.2).decide(-1).state,CONFIRMED)

    def test_missing_or_old_quotes_do_not_confirm(self):
        self.assertIsNone(sample([(1.,100.),(2.,101.)],10.))
        self.assertIsNone(sample([(9.,100.),(10.,101.)],10.))
        self.assertAlmostEqual(sample([(4.,100.),(9.8,100.02)],9.8),2.)

    def test_each_market_uses_its_own_resistance(self):
        latest = 4_800_000
        boundary = (latest-180_000)//300_000*300_000
        def candles(start,interval,count,level):
            return [(t,level,level+2,level-2,level,0,t+interval-1)
                    for t in range(start,start+count*interval,interval)]
        for reference in (100,110):
            base = candles(boundary-3_600_000,300_000,12,reference)
            moves = candles(latest-180_000,60_000,3,reference+1)
            self.assertEqual(breakout((moves,base),latest),(0,None,None))
            moves[-1] = tuple(reference+3 if i==4 else v for i,v in enumerate(moves[-1]))
            self.assertEqual(breakout((moves,base),latest),(1,reference+2,latest))

    def test_simulator_waits_then_uses_current_quote_and_original_deadline(self):
        filtered,baseline = PaperMarket(True),PaperMarket()
        stream = object()
        for market in (filtered,baseline):
            market.settings = Settings(30_000,100,.001,.01)
            signal = {30_000:(5_000,100.,110.)}
            market.on_quote(stream,'BTCUSDT','WS',5_000,99.9,100.1,signal,Snapshot())
        self.assertIsNone(filtered.position)
        self.assertEqual(baseline.position['opened_at'],5_000)
        filtered.on_quote(stream,'BTCUSDT','WS',7_000,101.,101.2,signal,
                          Snapshot(3,3,.3,futures_delta=.3))
        self.assertEqual(filtered.position['entry'],101.2)
        self.assertEqual(filtered.position['opened_at'],7_000)
        self.assertEqual(filtered.position['end'],35_000)

    def test_late_confirmation_cannot_open_an_expired_signal(self):
        market = PaperMarket(True)
        market.settings = Settings(5_000,100,.001,.01)
        market.on_quote(object(),'BTCUSDT','WS',10_000,100.,100.2,{5000:(5000,100.,110.)},
                        Snapshot(3,3,.3,futures_delta=.3))
        self.assertIsNone(market.position)
