# -*- coding: utf-8 -*-
import unittest,time
from types import SimpleNamespace
from coin_research import ResearchWindow

class TestIncremental(unittest.TestCase):
 def test_same_tf_live_only_downloads_eight_and_merges(self):
  now=int(time.time()*1000);anchor=now//60000*60000
  old=[]
  for i in range(1200):
   t=anchor-(1200-i)*60000
   old.append({'t':t,'o':1.,'h':1.01,'l':.99,'c':1.,'q':100.,'b':60.,'s':40.,'n':10})
  call=[]
  def req(path,params):
   call.append((path,params))
   out=[]
   for i in range(8):
    t=anchor-(7-i)*60000
    out.append([t,'1','1.01','0.99','1','100',t+59999,'100','10','60','60',0])
   return out
  fake=SimpleNamespace(symbol='TESTUSDT',local_bars=[],app_module_request=req)
  tf,bars,source=ResearchWindow._fetch_chart(fake,'1m',now,live=True,previous=old)
  self.assertEqual(call[0][1]['limit'],8)
  self.assertEqual(len(bars),1200)
  self.assertEqual(bars[-1]['t'],anchor-60000)
  self.assertEqual(tf,'1m')
  self.assertEqual(source,'API pública Binance Futures')
 def test_incomplete_candle_not_treated_as_confirmed(self):
  now=int(time.time()*1000);anchor=now//60000*60000
  fake=SimpleNamespace(symbol='TESTUSDT',local_bars=[],app_module_request=lambda path,params: [
   [anchor-60000,1,1,1,1,1,anchor-1,1,1,1,1,0],
   [anchor,2,2,2,2,2,anchor+59999,2,2,2,2,0]])
  _,bars,_=ResearchWindow._fetch_chart(fake,'1m',now,live=True,previous=[])
  self.assertEqual(len(bars),1)
  self.assertEqual(bars[0]['t'],anchor-60000)

if __name__=='__main__':unittest.main()
