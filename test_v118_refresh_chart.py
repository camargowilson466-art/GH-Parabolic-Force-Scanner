# -*- coding: utf-8 -*-
"""Verifica la vela abierta sin contaminar los modelos basados en velas cerradas."""
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from coin_research import ResearchWindow


class RefreshChartTests(unittest.TestCase):
    def make_api(self, prices):
        calls=[]
        def req(_path,params):
            calls.append(dict(params))
            anchor=int(time.time()*1000)//60000*60000
            out=[]
            n=int(params.get('limit',1200))
            for i in range(n-1):
                stamp=anchor-(n-1-i)*60000
                out.append([stamp,'2','2.1','1.9','2',0,stamp+59999,'100','10','60','60',0])
            price=prices[min(len(calls)-1,len(prices)-1)]
            out.append([anchor,'2',str(max(2,price)),'1.9',str(price),0,anchor+59999,'120','15','72','72',0])
            return out
        return req,calls

    def test_live_provisional_updates_between_minute_closes(self):
        req,calls=self.make_api([2.02,2.06])
        w=SimpleNamespace(symbol='TESTUSDT',local_bars=[],app_module_request=req)
        now=int(time.time()*1000)
        tf,closed,source,openbar=ResearchWindow._fetch_chart(w,'1m',now,live=True,include_open=True)
        self.assertEqual(openbar['c'],2.02)
        self.assertEqual(closed[-1]['c'],2)
        self.assertEqual(closed[-1]['t']+60000,openbar['t'])
        tf,closed2,source,openbar2=ResearchWindow._fetch_chart(w,'1m',now,live=True,previous=closed,include_open=True)
        self.assertEqual(calls[1]['limit'],8)
        self.assertEqual(openbar2['c'],2.06)
        self.assertEqual(closed2[-1]['c'],2)  # Confirmado sigue sin falsos cambios
        self.assertEqual(closed2[-1]['t'],closed[-1]['t'])
        self.assertGreaterEqual(calls[0]['endTime'],openbar['t'])

    def test_history_does_not_return_provisional(self):
        req,_=self.make_api([2.1])
        w=SimpleNamespace(symbol='TESTUSDT',local_bars=[],app_module_request=req)
        t=int(time.time()*1000)
        result=ResearchWindow._fetch_chart(w,'1m',t,live=False,include_open=False)
        self.assertEqual(len(result),3)
        self.assertTrue(all(x['t']+60000<=t for x in result[1]))

    def test_auto_refresh_even_without_private_demo_client(self):
        root=tk.Tk();root.withdraw()
        try:
            calls=[]
            fake=SimpleNamespace(alive=True,live_mode=tk.BooleanVar(master=root,value=True),
                busy_chart=False,root=root,_chart_refresh_job=None,
                refresh_chart=lambda:calls.append('refresh'))
            fake._auto_refresh_live_chart=lambda:ResearchWindow._auto_refresh_live_chart(fake)
            ResearchWindow._auto_refresh_live_chart(fake)
            self.assertEqual(calls,['refresh'])
            fake.live_mode.set(False)
            ResearchWindow._auto_refresh_live_chart(fake)
            self.assertEqual(calls,['refresh'])
            root.after_cancel(fake._chart_refresh_job)
        finally:root.destroy()

if __name__=='__main__':unittest.main()
