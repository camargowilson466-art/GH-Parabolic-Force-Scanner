import unittest

from paper_market import PaperMarket, Settings


class PaperMarketTests(unittest.TestCase):
    def setUp(self):
        self.market = PaperMarket()
        self.market.settings = Settings(300000,100,.0005,.005)
        self.stream = object()

    def quote(self, stamp, bid, ask, signal=None):
        self.market.on_quote(self.stream,'ZECUSDT','WS',stamp,bid,ask,
                             {300000:signal} if signal else {})

    def test_short_takes_profit_when_the_exit_ask_reaches_target(self):
        self.quote(1000,724,724.1,(1000,724.,723.17))
        self.quote(1500,723.16,723.25)
        self.assertIsNotNone(self.market.position)
        self.quote(2000,723.10,723.16)
        result = self.market.closed[-1]
        self.assertEqual(result['exit'],723.16)
        self.assertEqual(result['reason'],'Objetivo')
        self.assertAlmostEqual(result['net'],(724-723.16-(724+723.16)*.0005)*100/724)
        self.quote(2400,724,724.1,(1000,724.,723.17))
        self.assertIsNone(self.market.position)

    def test_long_stop_uses_observed_bid(self):
        self.quote(1000,100.,100.1,(1000,100.,101.))
        self.quote(2000,99.4,99.5)
        self.assertEqual(self.market.closed[-1]['reason'],'Stop')
        self.assertEqual(self.market.closed[-1]['exit'],99.4)
        self.assertLess(self.market.closed[-1]['net'],0)

    def test_gap_never_assumes_a_fill(self):
        self.quote(1000,724,724.1,(1000,724.,723.17))
        self.quote(4000,723.0,723.1)
        self.assertIsNone(self.market.closed[-1]['net'])
        self.assertIn('Sin evaluación',self.market.closed[-1]['reason'])
