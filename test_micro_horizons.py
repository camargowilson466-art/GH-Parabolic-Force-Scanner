import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, patch

import micro_forecast as micro
from micro_checkpoint import FormulaCheckpoint
from micro_tab import MicroTab


class ForecastHorizons(unittest.TestCase):
    def test_rest_uses_one_initial_book_and_separate_real_prices(self):
        models = [micro.Forecast('REST',horizon) for horizon in (5000,10000,15000,30000)]
        snapshots = [dict(lastUpdateId=i,E=t,bids=[[str(p-1),'2']],asks=[[str(p+1),'2']])
                     for i,t,p in ((1,1000,100),(2,6100,101),(3,11200,99),(4,16300,102),(5,31400,98))]
        request = Mock(side_effect=snapshots)
        rows = []
        wait = Mock(return_value=False)
        cancel = Mock(wait=wait,is_set=Mock(return_value=False))
        with patch.object(micro.time,'time_ns',side_effect=[1_000_000_000,6_110_000_000,11_210_000_000,16_310_000_000,31_410_000_000]):
            micro.rest_cycle('LTCUSDT',request,cancel,models,Mock(),rows.append)
        self.assertEqual(request.call_count,5)
        self.assertEqual([(r['horizon'],r['price'],r['actual']) for r in rows],
                         [(5000,100.,101.),(10000,100.,99.),(15000,100.,102.),(30000,100.,98.)])
        self.assertGreater(models[0].weights[0],0)
        self.assertLess(models[1].weights[0],0)
        self.assertGreater(models[2].weights[0],0)

    def test_ws_uses_one_connection_pair_for_all_horizons(self):
        cancel = Event()
        models = [micro.Forecast(horizon=h) for h in (5000,10000,15000,30000,60000,120000,180000,300000)]
        output = []
        base = 1_000_000

        def feeder(symbol, topic, route, stop, events):
            if topic!='depth@100ms':
                return
            for i in range(302):
                ts=base+1000*i
                events.put(('aggTrade',dict(a=i,T=ts,p=str(100+i/1000),q='1',m=False)))
                events.put(('depth@100ms',dict(U=10+i,u=10+i,pu=9+i,T=ts,b=[],a=[])))

        def record(row):
            if 'actual' in row:
                output.append(row)
                if row['horizon']==300000:
                    cancel.set()

        ticks=iter(range(2000))
        stamps=iter(base+i*1000 for i in range(302))
        with patch.object(micro,'socket_reader',side_effect=feeder) as reader, \
             patch.object(micro.time,'monotonic',side_effect=lambda: next(ticks)*.25), \
             patch.object(micro.time,'time_ns',side_effect=lambda: next(stamps)*1_000_000):
            request = Mock(return_value=dict(lastUpdateId=10,bids=[['99','2']],asks=[['102','2']]))
            micro.book_session('LTCUSDT',request,cancel,models,Mock(),record)
        self.assertEqual(reader.call_count,2)
        request.assert_called_once()
        self.assertEqual([(r['horizon'],r['actual']) for r in output if r['t']==base],
                         [(5000,100.005),(10000,100.010),(15000,100.015),(30000,100.030),
                          (60000,100.060),(120000,100.120),(180000,100.180),(300000,100.300)])

    def test_existing_five_second_checkpoint_is_not_shared(self):
        with TemporaryDirectory() as folder:
            model = micro.Forecast()
            model.weights[0] = .2
            old = FormulaCheckpoint('LTCUSDT','WS',folder)
            old.save_if_changed(model)
            ten = FormulaCheckpoint('LTCUSDT','WS',folder,horizon=10000)
            self.assertFalse(ten.restore(micro.Forecast(horizon=10000)))
            self.assertEqual(old.path,Path(folder)/'LTCUSDT_WS.json')
            self.assertEqual(ten.path,Path(folder)/'LTCUSDT_WS_10s.json')
            ten.save_if_changed(micro.Forecast(horizon=10000))
            fifteen = FormulaCheckpoint('LTCUSDT','WS',folder,horizon=15000)
            self.assertFalse(fifteen.restore(micro.Forecast(horizon=15000)))
            self.assertEqual(fifteen.path,Path(folder)/'LTCUSDT_WS_15s.json')
            thirty = FormulaCheckpoint('LTCUSDT','WS',folder,horizon=30000)
            self.assertFalse(thirty.restore(micro.Forecast(horizon=30000)))
            self.assertEqual(thirty.path,Path(folder)/'LTCUSDT_WS_30s.json')

    def test_unified_tab_filters_and_selects_without_stopping_worker(self):
        root=tk.Tk()
        root.withdraw()
        tabs=ttk.Notebook(root)
        tab=MicroTab(tabs,Mock(),lambda:['LTCUSDT'],extra_horizons=(10000,15000,30000,60000,120000,180000,300000))
        tab.start=Mock()
        try:
            tab.frame.after_cancel(tab.timer)
            tab.poll()
            tab.start.assert_called_once()
            tab.job = Mock(is_alive=Mock(return_value=True))
            peer=tab.views[120000]
            self.assertEqual(len(tabs.tabs()),1)
            expected = tuple(f'{h}:{cycle}' for h in (300000,180000,120000,60000,30000,15000,10000,5000)
                             for cycle in ('closed','active'))
            self.assertEqual(tab.overview.get_children(),expected)
            self.assertIs(tab.selected,tab.views[300000])
            tab.overview.selection_set('120000:active')
            tab.select_horizon()
            self.assertIs(tab.selected,peer)
            source = 'WS · última operación'
            stats = micro.Forecast(source,120000).statistics()
            peer.records.put(('LTCUSDT',dict(t=1000,price=100,forecast=101,actual=102,
                error=0.980392,baseline=1.96,action='Evaluado',version=0,
                source=source,features=[],weights=[],context=0)))
            stats['pending'] = dict(t=11000,forecast=103,price=102,move=0.98,version=0)
            peer.latest = tab.cancel,'Sincronizado',[],stats
            tab.visibility[120000].set(False)
            tab.filter_horizons()
            self.assertIs(tab.selected,tab.views[300000])
            tab.frame.after_cancel(tab.timer)
            with patch('micro_tab.time.time_ns',return_value=21_300_000_000):
                tab.poll()
            self.assertEqual(len(peer.history.get_children()),1)
            tab.start.assert_called_once()
            self.assertFalse(tab.cancel.is_set())
            tab.visibility[120000].set(True)
            tab.filter_horizons()
            self.assertEqual(tab.overview.get_children(),expected)
            self.assertEqual(tab.overview.item('120000:closed','values')[1:5],('101','102','0.9804','—'))
            self.assertEqual(tab.overview.item('120000:active','values')[1:5],('103','—','—','109.7 s'))
            self.assertEqual(tab.overview.set('120000:closed','8'),'+1.0000 %')
            self.assertEqual(tab.overview.set('120000:active','8'),'+0.9804 %')
            self.assertEqual(tab.predicted_move({'price':100.,'forecast':99.5}),'-0.5000 %')
            self.assertEqual(tab.overview.set('120000:closed','9'),'Al vencimiento')
            peer.completed = dict(peer.completed,early=True,elapsed_ms=18000)
            tab.update_overview(peer,stats)
            self.assertEqual(tab.overview.set('120000:closed','9'),'Toque · 18.0 s')
            self.assertEqual(peer.symbol,'LTCUSDT')
            self.assertFalse(hasattr(peer,'timer'))
            tab.overview.selection_set('120000:active')
            tab.select_horizon()
            with TemporaryDirectory() as folder:
                path = Path(folder)/'120s.csv'
                with patch('micro_tab.filedialog.asksaveasfilename',return_value=str(path)) as dialog:
                    tab.selected.export()
                self.assertEqual(dialog.call_args.kwargs['initialfile'],'pronostico_libro_120s.csv')
                self.assertTrue(path.read_text(encoding='utf-8-sig').splitlines()[1].endswith(',120000'))
            tab.button.invoke()
            self.assertFalse(tab.enabled)
            self.assertEqual(tab.overview.item('120000:active','values')[1:5],('—',)*4)
            self.assertEqual(tab.overview.item('120000:closed','values')[1:5],('101','102','0.9804','—'))
        finally:
            tab.close()
            root.destroy()

    def test_manual_symbol_validates_and_invalid_input_preserves_current_symbol(self):
        root = tk.Tk()
        root.withdraw()
        request = Mock(return_value={'symbols':[
            dict(symbol='ETHUSDT',contractType='PERPETUAL',quoteAsset='USDT',status='TRADING'),
            dict(symbol='OLDUSDT',contractType='PERPETUAL',quoteAsset='USDT',status='BREAK')]})
        tab = MicroTab(ttk.Notebook(root),request,lambda:['LTCUSDT'])
        try:
            tab.set_symbol('LTCUSDT',manual=False)
            tab.completed = {'forecast':100.}
            with patch('micro_tab.threading.Thread',side_effect=lambda target,daemon: Mock(start=target)):
                tab.manual_symbol.set('eth')
                tab.choose_manual()
                tab.read_selection()
                self.assertEqual(tab.symbol,'ETHUSDT')
                self.assertTrue(tab.manual)
                self.assertTrue(tab.cancel.is_set())
                self.assertIsNone(tab.completed)
                tab.manual_symbol.set('old')
                tab.choose_manual()
                tab.read_selection()
                self.assertEqual(tab.symbol,'ETHUSDT')
                self.assertIn('Sin contrato',tab.selection_status.get())
            tab.choose_automatic()
            tab.start = Mock()
            tab.frame.after_cancel(tab.timer)
            tab.poll()
            self.assertEqual(tab.symbol,'LTCUSDT')
        finally:
            tab.close()
            root.destroy()

    def test_cycle_keeps_published_forecast_when_discarded_and_source_changes(self):
        root = tk.Tk()
        root.withdraw()
        tab = MicroTab(ttk.Notebook(root), Mock(), lambda: [], horizon=180000)
        try:
            tab.set_symbol('LTCUSDT',manual=False)
            model = micro.Forecast(horizon=180000)
            model.start(1000,100.,(1.,)+(0.,)*(len(micro.FEATURES)-1))
            issued = model.statistics()
            tab.update_overview(tab,issued)
            displayed = tab.overview.item('180000:active','values')
            with self.assertRaises(TypeError):
                issued['pending']['forecast'] = 101.
            tab.records.put(('LTCUSDT',model.discard('Muestra descartada: flujo interrumpido')))
            tab.drain()
            tab.update_overview(tab,issued)
            self.assertEqual(tab.overview.item('180000:active','values')[1],'—')
            rest = micro.Forecast('REST · precio medio BID/ASK',180000)
            rest.start(2000,102.,(1.,)+(0.,)*(len(micro.FEATURES)-1))
            tab.update_overview(tab,rest.statistics())
            previous = tab.overview.item('180000:closed','values')
            self.assertEqual(previous[1:5],(displayed[1],'—','Descartado','—'))
            self.assertEqual(previous[-4:-1],displayed[-4:-1])
            self.assertEqual(previous[-2:],('+0.0000 %','Descartado'))
            self.assertEqual(tab.overview.item('180000:active','values')[1],'102')
        finally:
            tab.close()
            root.destroy()

    def test_backup_keeps_short_rounds_independent_of_sixty_seconds(self):
        gc.collect()
        from micro_tab import rest_batches
        models=[micro.Forecast('REST',h) for h in (5000,10000,15000,30000,60000)]
        with patch('micro_tab.rest_cycle') as cycle:
            ok=rest_batches('LTCUSDT',Mock(),Event(),models,Mock(),Mock())
        self.assertTrue(ok)
        calls=[tuple(model.horizon for model in call.args[3]) for call in cycle.call_args_list]
        self.assertEqual(calls.count((5000,10000,15000,30000)),3)
        self.assertEqual(calls.count((60000,)),1)


    def test_120_second_backup_preserves_short_and_minute_cadences(self):
        gc.collect()  # Finalize closed Tk test widgets on the main thread.
        from micro_tab import rest_batches
        models=[micro.Forecast('REST',h) for h in (5000,10000,15000,30000,60000,120000)]
        with patch('micro_tab.rest_cycle') as cycle:
            self.assertTrue(rest_batches('LTCUSDT',Mock(),Event(),models,Mock(),Mock()))
        calls=[tuple(model.horizon for model in call.args[3]) for call in cycle.call_args_list]
        self.assertEqual(calls.count((5000,10000,15000,30000)),4)
        self.assertEqual(calls.count((60000,)),2)
        self.assertEqual(calls.count((120000,)),1)

    def test_180_and_120_second_rest_groups_finish_full_rounds(self):
        gc.collect()
        from micro_tab import rest_batches
        models = [micro.Forecast('REST',h) for h in (5000,10000,15000,30000,60000,120000,180000)]
        with patch('micro_tab.rest_cycle') as cycle:
            self.assertTrue(rest_batches('LTCUSDT',Mock(),Event(),models,Mock(),Mock()))
        calls = [tuple(model.horizon for model in call.args[3]) for call in cycle.call_args_list]
        self.assertEqual(calls.count((5000,10000,15000,30000)),12)
        self.assertEqual(calls.count((60000,)),6)
        self.assertEqual(calls.count((120000,)),3)
        self.assertEqual(calls.count((180000,)),2)

    def test_rest_120_uses_its_own_price_time_and_checkpoint(self):
        model = micro.Forecast('REST',120000)
        cancel = Mock(wait=Mock(return_value=False),is_set=Mock(return_value=False))
        snapshots = [dict(lastUpdateId=i,E=t,bids=[[str(p-1),'2']],asks=[[str(p+1),'2']])
                     for i,t,p in ((1,1000,100),(2,121230,101))]
        output=[]
        with patch.object(micro.time,'time_ns',side_effect=[1_000_000_000,121_230_000_000]), \
             patch.object(micro.time,'monotonic',side_effect=[50.,50.,170.23]):
            micro.rest_cycle('LTCUSDT',Mock(side_effect=snapshots),cancel,model,Mock(),output.append)
        cancel.wait.assert_called_once_with(120.)
        self.assertEqual(output[0]['elapsed_ms'],120230)
        self.assertEqual(output[0]['observed_ms'],121230)
        self.assertAlmostEqual(output[0]['error'],100/101)
        with TemporaryDirectory() as folder:
            checkpoint=FormulaCheckpoint('LTCUSDT','REST',folder,horizon=120000)
            checkpoint.save_if_changed(model)
            self.assertEqual(checkpoint.path.name,'LTCUSDT_REST_120s.json')
            self.assertFalse(FormulaCheckpoint('LTCUSDT','REST',folder,horizon=60000).path.exists())
