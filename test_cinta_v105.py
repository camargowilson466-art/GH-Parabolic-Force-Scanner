# -*- coding: utf-8 -*-
import importlib.util
import importlib.machinery
import ast
import csv
import tempfile
import os
import datetime
import time
import unittest
import tkinter as tk
from pathlib import Path
from unittest.mock import patch
from flow_tape import FlowTape, malta_time, event_display

HERE=Path(__file__).parent

def sample(sym='ERAUSDT', side='COMPRA', ts=None, amount=95000):
    if ts is None:ts=int(time.time()*1000)
    return {'symbol':sym,'time_ms':ts,'direction':side,'amount':amount,
            'total':123000.,'buy_share':77.2,'sell_share':22.8,
            'price':.01234,'ratio':5.3,'baseline_ready':True,'window_seconds':5}

class FlowTapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=tk.Tk();cls.root.withdraw()
    @classmethod
    def tearDownClass(cls):cls.root.destroy()
    def setUp(self):
        self.win=tk.Toplevel(self.root)
        self.win.geometry('1100x300')
        self.tape=FlowTape(self.win)
        self.tape.pack(fill='x')
        self.win.update()
    def tearDown(self):
        self.tape.close();self.win.destroy();self.root.update()
    def test_pause_keeps_receiving_and_can_resume(self):
        self.tape.add_event(sample())
        self.tape._tick();self.win.update()
        self.assertEqual(len(self.tape.history),1)
        self.assertEqual(len(self.tape.active),1)
        self.tape.toggle_pause()
        self.assertTrue(self.tape._paused)
        old=self.tape.active[0]['x']
        self.tape.add_event(sample(sym='IDOLUSDT'))
        self.tape._last-=0.12;self.tape._tick();self.win.update()
        self.assertEqual(self.tape.active[0]['x'],old)
        self.assertEqual(len(self.tape.history),2)
        self.tape.toggle_pause()
        self.tape._last-=0.12;self.tape._tick()
        self.assertLess(self.tape.active[0]['x'],old)
    def test_history_has_same_symbol_multiple_events(self):
        for i in range(8):self.tape.add_event(sample(ts=int(time.time()*1000)+i))
        self.assertEqual(len(self.tape.history),8)
        self.assertEqual(len(self.tape.pending),8)
        self.tape.open_history()
        self.win.update()
        self.assertEqual(len(self.tape._history_tree.get_children()),8)
        self.tape._filter_symbol.set('ERA')
        self.tape._reload_history()
        self.assertEqual(len(self.tape._history_tree.get_children()),8)
    def test_filtered_history_and_export(self):
        self.tape.add_event(sample('ERAUSDT'))
        self.tape.add_event(sample('IDOLUSDT',side='VENTA'))
        self.assertEqual(len(self.tape._rows('IDOL')),1)
        self.assertEqual(len(self.tape._rows('VENTA')),1)
        dest=os.path.join(tempfile.gettempdir(),'ArcanaQuant_Test_Flujos_V105.csv')
        with patch('flow_tape.filedialog.asksaveasfilename',return_value=dest),patch('flow_tape.messagebox.showinfo'):
            self.tape.export_csv()
        with open(dest,encoding='utf-8-sig',newline='') as f:rows=list(csv.DictReader(f))
        self.assertEqual(len(rows),2)
        self.assertTrue(rows[0]['time_malta'])
        self.assertEqual(rows[1]['direction'],'VENTA')
        os.remove(dest)
    def test_clock_malta_winter_and_summer(self):
        winter=int(datetime.datetime(2026,11,12,2,15,56,tzinfo=datetime.timezone.utc).timestamp()*1000)
        summer=int(datetime.datetime(2026,7,12,2,15,56,tzinfo=datetime.timezone.utc).timestamp()*1000)
        self.assertEqual(malta_time(winter),'12/11 03:15:56')
        self.assertEqual(malta_time(summer),'12/07 04:15:56')
    def test_app_integration(self):
        src=HERE/'GH_Parabolico_V10_FER.pyw'
        loader=importlib.machinery.SourceFileLoader('gh_v105_testapp',str(src))
        spec=importlib.util.spec_from_loader(loader.name,loader)
        mod=importlib.util.module_from_spec(spec);loader.exec_module(mod)
        win=tk.Toplevel(self.root)
        app=mod.App(win)
        app.q.put(('flow_event',sample()))
        app.q.put(('flow_event',sample('IDOLUSDT','VENTA')))
        app.poll();win.update()
        self.assertEqual(len(app.flow_tape.history),2)
        self.assertEqual(len(app.flow_tape.pending)+len(app.flow_tape.active),2)
        app._on_close()
    def test_scanning_formulas_not_modified(self):
        orig=Path('/mnt/data/gh_v104_build/GH_Parabolico_V10_FER/GH_Parabolico_V10_FER.pyw')
        if not orig.exists():self.skipTest('Origen no disponible')
        newer=HERE/'GH_Parabolico_V10_FER.pyw'
        def code(p):
            tree=ast.parse(p.read_text(encoding='utf-8'))
            return {n.name:ast.dump(n,include_attributes=False) for n in tree.body if isinstance(n,ast.FunctionDef)}
        a,b=code(orig),code(newer)
        for function in ('scan_one','jenkins_one','display_values','get_universe'):
            self.assertEqual(a[function],b[function],function)

if __name__=='__main__':unittest.main()
