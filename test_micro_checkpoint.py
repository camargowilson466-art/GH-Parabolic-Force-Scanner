import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from micro_checkpoint import FormulaCheckpoint
from micro_forecast import Forecast


class FormulaPersistence(unittest.TestCase):
    def test_restores_latest_and_retains_last_confirmed(self):
        with TemporaryDirectory() as folder:
            model = Forecast()
            storage = FormulaCheckpoint('LTCUSDT','WS',folder)
            model.weights[0] = .35
            model.version = 1
            model.confirmed = True
            storage.save_if_changed(model)
            model.version = 2
            model.history_index = 2
            model.weights[0] = .8
            model.confirmed = False
            storage.save_if_changed(model)

            reopened = FormulaCheckpoint('LTCUSDT','WS',folder)
            fresh = Forecast()
            self.assertTrue(reopened.restore(fresh))
            self.assertEqual(fresh.weights[0],.8)
            self.assertEqual(fresh.version,2)
            self.assertEqual(fresh.history_limit,100)
            self.assertEqual(reopened.document['last_confirmed']['weights'][0],.35)
            self.assertFalse(FormulaCheckpoint('LTCUSDT','REST',folder).restore(Forecast()))

    def test_interrupted_replacement_preserves_last_complete_formula(self):
        with TemporaryDirectory() as folder:
            model = Forecast()
            storage = FormulaCheckpoint('LTCUSDT','WS',folder)
            storage.save_if_changed(model)
            model.version = 1
            with patch.object(Path,'replace',side_effect=OSError('Interrumpido')):
                with self.assertRaises(OSError):
                    storage.save_if_changed(model)
            self.assertEqual(json.loads(storage.path.read_text())['latest']['version'],0)
            storage.save_if_changed(model)
            self.assertEqual(json.loads(storage.path.read_text())['latest']['version'],1)

    def test_damaged_latest_recovers_last_confirmed(self):
        with TemporaryDirectory() as folder:
            model = Forecast()
            storage = FormulaCheckpoint('LTCUSDT','WS',folder)
            model.weights[0] = .35
            model.version = 1
            model.confirmed = True
            storage.save_if_changed(model)
            document = json.loads(storage.path.read_text())
            document['latest']['weights']=[]
            storage.path.write_text(json.dumps(document))
            reopened = FormulaCheckpoint('LTCUSDT','WS',folder)
            fresh = Forecast()
            self.assertTrue(reopened.restore(fresh))
            self.assertTrue(reopened.used_confirmed)
            self.assertEqual(fresh.version,1)
            self.assertEqual(fresh.weights[0],.35)
            reopened.save_if_changed(fresh)
            repaired=json.loads(storage.path.read_text())
            self.assertEqual(repaired['latest']['weights'][0],.35)
            self.assertTrue(repaired['last_confirmed']['confirmed'])
