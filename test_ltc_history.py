from threading import Event
import unittest
from unittest.mock import Mock, patch

import ltc_history as history
from ltc_training import M3, WIDTH


class HistoricalStudy(unittest.TestCase):
    @staticmethod
    def episode(start, end, net):
        outcome = dict(net=net, up=1, reason='TP' if net>0 else 'SL')
        return dict(start=start,end=end,features=[1.]+[0.]*(WIDTH-1),
                    valid=[True,False,False,False],results=[outcome,None,None,None])

    def test_holdout_does_not_change_weights_or_use_overlapping_labels(self):
        training = [self.episode(i,i+1,25) for i in range(30)]
        crossing = self.episode(49,51,-500)
        holdout = [self.episode(51+i,52+i,22) for i in range(15)]
        report = history.evaluate(training+[crossing]+holdout,50,Event())
        inverse = history.evaluate(training+[crossing]+[
            self.episode(i['start'],i['end'],-22) for i in holdout],50,Event())
        self.assertEqual(report['weights'], inverse['weights'])
        self.assertEqual(report['train'],30)
        self.assertEqual(report['test'],15)
        self.assertEqual(report['model']['n'],15)
        self.assertEqual(report['model']['net'],330)
        self.assertEqual(inverse['model']['net'],-330)
        self.assertLess(report['losses'][-1],report['losses'][0])

    def test_untrained_policy_abstains(self):
        report=history.evaluate([self.episode(11,12,40)],10,Event())
        self.assertEqual(report['model']['n'],0)
        self.assertEqual(report['fixed']['n'],1)
        self.assertEqual(report['conclusion'],'Muestra insuficiente')

    def test_download_pages_until_last_closed_candle(self):
        cutoff = history.DAY+M3//2
        request=Mock(side_effect=[[[0]],[[M3]],[[history.DAY-M3],[history.DAY]]])
        with patch.object(history,'HISTORY_DAYS',1):
            rows=history.download_bars(request,'LTCUSDT','3m',M3,cutoff,Event())
        self.assertEqual(rows,[[0],[M3],[history.DAY-M3]])
        self.assertEqual(request.call_args_list[1].args[1]['startTime'],M3)
        self.assertEqual(request.call_args_list[-1].args[1]['endTime'],history.DAY-1)

    def test_study_expands_a_single_symbol_and_reuses_downloads(self):
        interim = Mock()
        with patch.object(history,'download_bars',return_value=[]) as fetch, \
             patch.object(history,'evaluate',return_value=dict(counts=[0]*4,test=0)):
            info = history.study(Mock(),dict(symbol='LTCUSDT',tf='5m'),Mock(),
                                 Event(),now=200*history.DAY,interim=interim)
        self.assertEqual(info['days'],180)
        self.assertEqual(interim.call_count,2)
        self.assertEqual([call.args[-1] for call in fetch.call_args_list],[30,30,60,60,90,90])
        self.assertEqual({call.args[1] for call in fetch.call_args_list},{'LTCUSDT'})
