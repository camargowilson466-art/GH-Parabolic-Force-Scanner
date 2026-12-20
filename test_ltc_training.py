from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock

from ltc_training import HORIZON, M3, WIDTH, Trainer, gradient_step, predict, simulate, volume_profile
from ltc_training_tab import TrainingTab


class LearningTest(unittest.TestCase):
    def test_gradient_decreases_error(self):
        for binary in (False, True):
            weights = [0.,0.]
            first = gradient_step(weights,[1.,.5],1.,binary)
            for _ in range(40):
                last = gradient_step(weights,[1.,.5],1.,binary)
            self.assertLess(last,first)

    def test_profile_area_contains_poc(self):
        poc, low, high = volume_profile([dict(p=10,q=100),dict(p=12,q=1)])
        self.assertLess(low,poc)
        self.assertGreater(high,poc)

    def test_ambiguous_bar_prefers_stop_and_deducts_cost(self):
        trial = dict(action=0,sign=1,stop=99,target=103,reference=100,atr=1,cost=.0014,limit=99.75)
        result = simulate(trial,[dict(o=100,h=104,l=98,c=102)])
        self.assertEqual(result['reason'],'SL')
        self.assertAlmostEqual(result['net'],-114)
        self.assertEqual(result['up'],1)

    def test_retouched_limit_does_not_take_ambiguous_same_bar_profit(self):
        trial = dict(action=2,sign=-1,stop=102,target=97,reference=100,atr=1,cost=.0014,limit=100.25)
        result = simulate(trial,[dict(o=100,h=101,l=96,c=99)])
        self.assertEqual(result['reason'],'TIEMPO')

    def test_only_closed_outcomes_train_and_persist(self):
        start=M3
        end=start+HORIZON*M3
        raw=[[start+i*M3,100,104,99.9,102] for i in range(HORIZON)]
        request=Mock(return_value=raw)
        with TemporaryDirectory() as folder:
            path=Path(folder)/'weights.json'
            trainer=Trainer(request,path)
            trainer.state['pending']=[dict(symbol='LTCUSDT',start=start,action=0,sign=1,
                stop=99,target=103,reference=100,limit=99.75,atr=1,cost=.0014,
                features=[1.]+[0.]*(WIDTH-1),estimate=0.)]
            trainer.resolve(end-1,Event())
            request.assert_not_called()
            trainer.resolve(end,Event())
            again=Trainer(request,path)
            self.assertEqual(again.state['n'][0],1)
            self.assertFalse(again.state['pending'])
            self.assertGreater(predict(again.state['weights'][0],[1.]+[0.]*(WIDTH-1)),0)
            again.resolve(end,Event())
            request.assert_called_once()


class TrainingControlsTest(unittest.TestCase):
    def test_auto_start_pause_and_resume(self):
        root=tk.Tk()
        root.withdraw()
        tab=TrainingTab(ttk.Notebook(root),Mock(),lambda: [])
        try:
            tab.auto_start()
            self.assertTrue(tab.enabled)
            tab.toggle()
            self.assertTrue(tab.cancel.is_set())
            tab.auto_start()
            self.assertFalse(tab.enabled)
            tab.toggle()
            self.assertTrue(tab.enabled)
            self.assertFalse(tab.cancel.is_set())
        finally:
            tab.close()
            root.destroy()
