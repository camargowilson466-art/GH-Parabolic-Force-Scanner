"""Durable forecast checkpoints, separate by Binance symbol and price source."""
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import tempfile

from ltc_training import state_path
from micro_forecast import BASE_FEATURES, FEATURES, HISTORY_STEPS, STRATEGY_WEIGHTS, WINDOW


class FormulaCheckpoint:
    def __init__(self, symbol, mode, folder=None, horizon=WINDOW):
        if not re.fullmatch(r'[A-Z0-9]{1,30}',symbol) or mode not in ('WS','REST'):
            raise ValueError('Identificador de fórmula inválido')
        folder = state_path().with_name('formulas_libro_5s') if folder is None else Path(folder)
        suffix = '' if horizon==WINDOW else f'_{horizon//1000}s'
        self.path = folder / f'{symbol}_{mode}{suffix}.json'
        self.document = {}
        self.last = None
        self.used_confirmed = False

    def restore(self, model):
        if not self.path.exists():
            return False
        document = json.loads(self.path.read_text(encoding='utf-8'))
        saved_features = document.get('features')
        legacy = saved_features == list(BASE_FEATURES)
        if not legacy and saved_features != list(FEATURES):
            raise ValueError('Variables de la fórmula guardada incompatibles')

        def valid(candidate):
            if not isinstance(candidate,dict):
                return False
            weights = candidate.get('weights')
            version = candidate.get('version')
            return (isinstance(weights,list) and len(weights)==len(saved_features)
                    and all(isinstance(w,(int,float)) and math.isfinite(w) for w in weights)
                    and isinstance(version,int) and version>=0
                    and candidate.get('history') in HISTORY_STEPS)

        latest = document.get('latest')
        self.used_confirmed = not valid(latest)
        if self.used_confirmed:
            latest = document.get('last_confirmed')
            if not valid(latest) or latest.get('confirmed') is not True:
                raise ValueError('No hay una versión guardada válida')
        weights,version,history = (latest[k] for k in ('weights','version','history'))
        if legacy:
            weights = [*weights,*STRATEGY_WEIGHTS]
            version += 1
            document = dict(document,features=list(FEATURES),last_confirmed=None)
        model.weights = list(weights)
        model.version = version
        model.history_index = HISTORY_STEPS.index(history)
        self.document = document
        self.last = None if legacy or self.used_confirmed else (version,history,tuple(weights),False)
        return True

    def save_if_changed(self, model):
        identity = (model.version,model.history_limit,tuple(model.weights),model.confirmed)
        if identity==self.last:
            return
        checkpoint = dict(version=model.version,history=model.history_limit,
                          weights=list(model.weights),confirmed=model.confirmed,
                          utc=datetime.now(timezone.utc).isoformat())
        updated = dict(features=list(FEATURES),latest=checkpoint,
                       last_confirmed=checkpoint if model.confirmed else self.document.get('last_confirmed'))
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',delete=False,
                                         dir=self.path.parent) as stream:
            temporary = Path(stream.name)
            try:
                json.dump(updated,stream,ensure_ascii=False,allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
        self.last = identity
        self.document = updated
