# -*- coding: utf-8 -*-
"""Pruebas sin internet de consulta manual para símbolos fuera del ranking."""
import ast
import datetime as dt
import importlib.machinery
import importlib.util
import pathlib
import time
import tkinter as tk
import unittest
from unittest.mock import patch

DIR=pathlib.Path(__file__).resolve().parent
loader=importlib.machinery.SourceFileLoader('scanner_v106',str(DIR/'GH_Parabolico_V10_FER.pyw'))
spec=importlib.util.spec_from_loader(loader.name,loader)
scanner=importlib.util.module_from_spec(spec);loader.exec_module(scanner)

class ConsultaLibre(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=tk.Tk();cls.root.withdraw()
    @classmethod
    def tearDownClass(cls):cls.root.destroy()
    def setUp(self):
        self.win=tk.Toplevel(self.root)
        self.app=scanner.App(self.win)
        self.win.update()
    def tearDown(self):
        try:self.app._on_close()
        except tk.TclError:pass
        self.root.update()

    def test_symbols(self):
        norm=self.app.normalize_manual_symbol
        for supplied,expected in [('ATOM','ATOMUSDT'),('ATOMUSDT','ATOMUSDT'),
            ('bnb/usdt','BNBUSDT'),('BINANCE:SOLUSDT.P','SOLUSDT'),
            ('1000pepe','1000PEPEUSDT'),('btc','BTCUSDT')]:
            self.assertEqual(norm(supplied),expected)
        with self.assertRaises(ValueError):norm('')
        with self.assertRaises(ValueError):norm('ETH/USDC')
        with self.assertRaises(ValueError):norm('BTC!')

    def test_open_not_in_scanner_even_when_stopped(self):
        self.assertFalse(self.app.running)
        self.assertFalse(self.app.rows)
        calls=[]
        self.app.open_research=lambda sym,tf:calls.append((sym,tf))
        self.app.symbol_query.set('ATOM')
        self.app.manual_tf.set('15m')
        self.app.open_manual_research()
        self.assertEqual(calls,[('ATOMUSDT','15m')])
        self.assertEqual(self.app.symbol_query.get(),'ATOMUSDT')
        self.assertEqual(self.app.rows,{})

    def test_wrong_symbol_user_feedback(self):
        self.app.symbol_query.set('abc!')
        with patch.object(scanner.messagebox,'showwarning') as warn:
            self.app.open_manual_research()
        warn.assert_called_once()

    def test_popup_real_widgets_with_offline_candles(self):
        now_ms=int(time.time()*1000)
        def candles(tf,n=300):
            step={'1m':60000,'3m':180000,'5m':300000,'15m':900000,'1h':3600000,'1w':604800000}.get(tf,60000)
            anchor=(now_ms//step-1)*step
            rows=[]
            for i in range(n):
                start=anchor-(n-1-i)*step
                close=1.0+.0002*i
                rows.append([start,close-.0001,close+.0008,close-.0008,close,1000.,start+step-1,1000*close,100,650.,650*close,0])
            return rows
        def fake_request(path,params=None):
            self.assertEqual(path,'/fapi/v1/klines')
            self.assertEqual(params['symbol'],'ATOMUSDT')
            return candles(params['interval'],min(params.get('limit',300),300))
        self.app.symbol_query.set('ATOMUSDT')
        self.app.manual_tf.set('5m')
        with patch.object(scanner,'request',side_effect=fake_request):
            self.app.open_manual_research()
            popup=self.app.research_popups['ATOMUSDT']
            self.assertEqual(popup.chart_tf.get(),'5m')
            for i in range(45):
                self.win.update();self.root.update();time.sleep(.04)
                if popup.chart_bars:break
            self.assertGreaterEqual(len(popup.chart_bars),30)
            self.assertTrue(popup.technical_result)
            self.assertEqual(popup.symbol,'ATOMUSDT')
            self.assertFalse(self.app.running)
            self.assertFalse(self.app.rows)
            # Al pedir el mismo símbolo con 15m, se reusa la ventana y cambia el gráfico.
            self.app.manual_tf.set('15m')
            self.app.open_manual_research()
            self.assertIs(self.app.research_popups['ATOMUSDT'],popup)
            self.assertEqual(popup.chart_tf.get(),'15m')
            self.root.update()

    def test_scan_functions_ast_identical(self):
        original=pathlib.Path('/mnt/data/gh_v105_build/GH_Parabolico_V10_FER/GH_Parabolico_V10_FER.pyw')
        if not original.exists():self.skipTest('Código V10.5 original no disponible')
        new=DIR/'GH_Parabolico_V10_FER.pyw'
        def get(path):
            return {n.name:ast.dump(n,include_attributes=False) for n in ast.parse(path.read_text(encoding='utf-8')).body if isinstance(n,ast.FunctionDef)}
        a,b=get(original),get(new)
        for key in ('request','get_universe','scan_one','jenkins_one','display_values'):
            self.assertEqual(a[key],b[key],key)

if __name__=='__main__':unittest.main(verbosity=2)
