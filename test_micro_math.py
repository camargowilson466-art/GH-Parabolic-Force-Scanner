from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch

import micro_forecast as micro


class ForecastMath(TestCase):
    def test_early_target_crossing_uses_real_price_and_preserves_terminal_statistics(self):
        for sign in (-1,1):
            with self.subTest(sign=sign):
                model = micro.Forecast(horizon=180000,early_exit=True)
                model.weights[0] = sign
                features = (1.,)+(0.,)*(len(micro.FEATURES)-1)
                model.start(1000,100.,features)
                target = model.pending['forecast']
                self.assertIsNone(model.hit_target(100+sign*2,1000))
                self.assertIsNone(model.hit_target(100+sign*.5,2000))
                self.assertIsNone(model.hit_target(100+sign*2,181000))
                result = model.hit_target(100+sign*1.2,3000)
                self.assertEqual(result['forecast'],target)
                self.assertAlmostEqual(result['error'],abs(target-result['actual'])/result['actual']*100)
                self.assertEqual(result['elapsed_ms'],2000)
                self.assertIn('Objetivo alcanzado',result['action'])
                self.assertIsNone(model.pending)
                self.assertEqual(model.n,0)
                self.assertEqual(model.weights[0],sign)

    def test_rest_starts_next_cycle_on_the_same_snapshot_as_the_early_crossing(self):
        model = micro.Forecast('REST',300000,early_exit=True)
        model.weights[0] = 1.
        depth = ([(Decimal('99'),1.)],[(Decimal('101'),1.)])
        token = Mock(wait=Mock(side_effect=[False,True]),is_set=Mock(return_value=False))
        output = []
        published = Mock()
        with patch.object(micro,'rest_levels',return_value=(depth,101.2,2000)), \
             patch.object(micro.time,'monotonic',side_effect=[10.,11.,11.]):
            micro.rest_monitor('LTCUSDT',Mock(),token,[model],published,output.append,
                               (depth,100.,1000),[],'',10.,lambda: 2000)
        self.assertEqual(output[0]['action'],'Objetivo alcanzado antes del plazo')
        self.assertEqual(output[0]['elapsed_ms'],1000)
        self.assertEqual(published.call_args.args[2]['pending']['t'],2000)

    def test_consumed_ask_contributes_even_after_level_disappears(self):
        book = ([(Decimal('99'),10.)],[(Decimal('101'),10.)])
        trade = (1000,Decimal('100.5'),4.,1)
        zones = ((100.5,),(99.,),(100.5,))
        no_trade = micro.level_strategy(book,[],100.,zones)
        consumed = micro.level_strategy(book,[trade],100.,zones)
        self.assertTrue(all(after > before for before,after in zip(no_trade,consumed)))

    def test_profile_excludes_future_trades(self):
        trades = [(1000,Decimal('99'),1.,0),(2000,Decimal('101'),5.,1)]
        future = (4000,Decimal('500'),1000.,1)
        self.assertEqual(micro.liquidity_context(trades,3000),
                         micro.liquidity_context(trades+[future],3000))
        self.assertTrue(micro.liquidity_context(trades,3000)[0])

    def test_depth_counts_removed_and_new_levels_inside_common_band(self):
        bid = [(Decimal('100'),4.),(Decimal('98'),2.),(Decimal('97'),1.)]
        ask = [(Decimal('101'),8.),(Decimal('102'),3.)]
        old = ({Decimal('100'):4.,Decimal('99'):5.,Decimal('98'):2.},
               {Decimal('102'):3.,Decimal('103'):10.})
        feature = micro.market_features((bid,ask),old,[],100.,100.)[5]
        self.assertAlmostEqual(feature,(-5-8)/18)

    def test_huber_bounds_the_update_when_raw_prediction_is_oversaturated(self):
        model = micro.Forecast()
        x = (1.,)+(0.,)*(len(micro.FEATURES)-1)
        model.weights[0] = 10
        model.start(0,100.,x)
        before = model.score(100.)
        self.assertEqual(before['forecast'],102.)
        model.start(5000,100.,x)
        self.assertEqual(model.pending['forecast'],102.)
        self.assertAlmostEqual(model.weights[0],9.825)
        self.assertEqual(model.version,1)

    def test_huber_learns_from_actual_return_beyond_prediction_cap(self):
        for direction in (-1,1):
            with self.subTest(direction=direction):
                model = micro.Forecast(horizon=180000)
                model.learned = micro.TRAIN_UPDATES
                model.weights[0] = direction*2.
                x = (1.,)+(0.,)*(len(micro.FEATURES)-1)
                model.start(0,100.,x)
                row = model.score(100.+direction*3.)
                self.assertGreater(row['error'],micro.GOAL)
                self.assertAlmostEqual(model.weights[0],direction*2.175)
                self.assertGreater(model.history_limit,0)
                self.assertFalse(model.confirmed)

    def test_exact_threshold_does_not_expand_context(self):
        model = micro.Forecast()
        model.weights[0] = .5
        model.start(0,100.,(1.,)+(0.,)*(len(micro.FEATURES)-1))
        row = model.score(100.)
        self.assertEqual(row['error'],.5)
        self.assertEqual(model.hits,0)
        self.assertEqual(model.history_limit,0)
        self.assertEqual(model.version,1)

    def test_backfill_respects_limit_and_preserves_live_rows(self):
        old = [(i,) for i in range(100)]
        self.assertEqual(micro.trade_context(old,[(98,),(99,),(100,)],5),
                         [(96,),(97,),(98,),(99,),(100,)])
        self.assertEqual(micro.trade_context(old,[(98,),(99,)],1),[(98,),(99,)])

    def test_rest_does_not_score_snapshot_taken_too_early_at_binance(self):
        model = micro.Forecast('REST')
        request = Mock(side_effect=[
            dict(lastUpdateId=1,E=1000,bids=[['99','1']],asks=[['101','1']]),
            dict(lastUpdateId=2,E=5900,bids=[['100','1']],asks=[['102','1']]),
        ])
        cancel = Mock(wait=Mock(return_value=False),is_set=Mock(return_value=False))
        recorded = []
        with patch.object(micro.time,'time_ns',side_effect=[1_000_000_000,6_100_000_000]):
            micro.rest_cycle('LTCUSDT',request,cancel,model,Mock(),recorded.append)
        self.assertEqual(model.skipped,1)
        self.assertEqual(model.n,0)
        self.assertNotIn('error',recorded[0])

    def test_bad_market_data_cannot_poison_next_formula(self):
        model = micro.Forecast()
        features = (1.,)+(0.,)*(len(micro.FEATURES)-1)
        with self.assertRaises(ValueError):
            model.start(0,100.,features[:-1]+(float('nan'),))
        model.start(0,100.,features)
        self.assertNotIn('error',model.score(float('nan')))
        self.assertEqual(model.n,0)
        self.assertEqual(model.weights,[0.]*len(micro.FEATURES))

    def test_horizon_uses_exchange_timestamp_even_with_late_arrival(self):
        trades = [(95,'older'),(100,'first'),(101,'future'),(99,'late'),(100,'second')]
        self.assertEqual(micro.last_trade_at(trades,100),(100,'second'))
        self.assertEqual(micro.last_trade_at(trades[:-1],100),(100,'first'))

    def test_invalid_depth_frame_does_not_partially_apply(self):
        book=micro.DepthBook(dict(lastUpdateId=10,bids=[['99','3']],asks=[['101','2']]))
        book.apply(dict(U=10,u=10,T=100,b=[],a=[]))
        with self.assertRaisesRegex(ValueError,'Cantidad'):
            book.apply(dict(U=11,u=11,pu=10,T=101,b=[['99','0']],a=[['101','nan']]))
        self.assertEqual(book.last_id,10)
        self.assertEqual(book.near()[0][0][1],3)
        with self.assertRaisesRegex(ValueError,'retroceso'):
            book.apply(dict(U=11,u=11,pu=10,T=99,b=[],a=[]))


    def test_small_move_changes_next_forecast_without_expanding_history(self):
        model = micro.Forecast()
        features=(1.,)+(0.,)*(len(micro.FEATURES)-1)
        model.start(0,100.,features)
        result=model.score(100.1)
        self.assertLess(result['error'],micro.GOAL)
        self.assertEqual(result['forecast'],100.)
        self.assertEqual(model.history_limit,0)
        model.start(5000,100.,features)
        self.assertAlmostEqual(model.pending['forecast'],100.035)
        self.assertEqual(model.pending['version'],1)

    def test_validation_freezes_weights_and_requires_beating_flat_price(self):
        model = micro.Forecast()
        features=(1.,)+(0.,)*(len(micro.FEATURES)-1)
        model.weights[0]=.10
        model.learned=micro.TRAIN_UPDATES
        for i in range(micro.BLOCK):
            model.start(i*5000,100.,features)
            model.score(100.1)
        self.assertTrue(model.confirmed)
        self.assertEqual(model.weights[0],.10)
        self.assertEqual(model.version,0)
        for i in range(micro.BLOCK):
            model.start((i+micro.BLOCK)*5000,100.,features)
            model.score(100.)
        self.assertFalse(model.confirmed)
        self.assertGreater(model.version,0)

    def test_equal_baseline_never_confirms_even_with_small_absolute_error(self):
        model = micro.Forecast()
        model.learned=micro.TRAIN_UPDATES
        features=(1.,)+(0.,)*(len(micro.FEATURES)-1)
        for i in range(micro.BLOCK):
            model.start(i*5000,100.,features)
            model.score(100.1)
        self.assertFalse(model.confirmed)
        self.assertEqual(model.learned,0)

    def test_error_uses_actual_as_denominator_and_records_price_timestamp(self):
        model = micro.Forecast()
        model.start(1000,100.,(1.,)+(0.,)*(len(micro.FEATURES)-1))
        row = model.score(102.,observed_ms=5800)
        self.assertAlmostEqual(row['error'],2/102*100)
        self.assertEqual(row['observed_ms'],5800)
        self.assertEqual(row['elapsed_ms'],4800)

    def test_rest_waits_with_monotonic_deadline(self):
        model = micro.Forecast('REST',horizon=60000)
        snapshots = [dict(lastUpdateId=i,E=t,bids=[[str(p-1),'2']],asks=[[str(p+1),'2']])
                     for i,t,p in ((1,1000,100),(2,61100,101))]
        cancel = Mock(wait=Mock(return_value=False),is_set=Mock(return_value=False))
        rows = []
        with patch.object(micro.time,'time_ns',side_effect=[1_000_000_000,61_100_000_000]), \
             patch.object(micro.time,'monotonic',side_effect=[10.,10.,70.1]):
            micro.rest_cycle('LTCUSDT',Mock(side_effect=snapshots),cancel,model,Mock(),rows.append)
        cancel.wait.assert_called_once_with(60.)
        self.assertEqual(rows[0]['elapsed_ms'],60100)
        self.assertAlmostEqual(rows[0]['error'],100/101)
