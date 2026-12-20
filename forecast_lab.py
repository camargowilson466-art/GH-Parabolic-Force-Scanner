"""Fixed-horizon shadow evaluation for Libro en vivo."""
from collections import deque
import json
from pathlib import Path
import threading
from tkinter import ttk
import tkinter as tk

from ltc_training import state_path

HORIZONS = (180000, 300000)
WINDOW = 60
STEP_MS = 30000
MAX_GAP_MS = 2500


class LabStream:
    def __init__(self, lab, symbol, source, paper=None, ef=None, confirmation=None):
        self.lab = lab
        self.paper = paper
        self.ef = ef
        self.confirmation = confirmation
        self.paper_gap = False
        self.symbol = symbol
        self.source = source
        self.frames = deque(maxlen=WINDOW)
        self.pending = []
        self.last = None
        self.last_issue = None
        self.dropped = 0

    def market_quote(self, stamp, levels, trades):
        if self.confirmation is not None:
            self.confirmation.on_futures(self,self.symbol,stamp,levels,trades)

    def quote(self, stamp, levels, models):
        if self.paper is not None:
            self.paper.quote(self,self.symbol,self.source,stamp,levels,models)

    def due(self, stamp):
        return self.last is None or stamp//1000 > self.last[0]//1000

    def observe(self, stamp, price, levels, table, forecasts):
        if not self.due(stamp):
            return
        try:
            self._observe(stamp,price,levels,table,forecasts)
        except (OSError, ValueError) as exc:
            self.lab.error = str(exc)

    def _observe(self, stamp, price, levels, table, forecasts):
        bid, ask = (float(side[0][0]) for side in levels)
        if self.last and stamp-self.last[0] > MAX_GAP_MS:
            self.dropped += len(self.pending)
            self.pending.clear()
            self.frames.clear()
        remaining = []
        for row in self.pending:
            target = row['target']
            direction = 1 if target>row['start'] else -1 if target<row['start'] else 0
            if stamp<=row['end'] and row['touch'] is None and direction and direction*(price-target)>=0:
                row['touch'] = stamp-row['t']
            if stamp < row['end']:
                remaining.append(row)
                continue
            actual = (stamp,price,bid,ask) if stamp==row['end'] else self.last
            if not actual or row['end']-actual[0] > MAX_GAP_MS:
                self.dropped += 1
                continue
            row['actual_t'],row['actual'],row['exit_bid'],row['exit_ask'] = actual
            self.lab.append(self.symbol,self.source,row)
        self.pending = remaining
        ladder = []
        for side in table:
            for level,q,executed,_ in side[:8]:
                ladder.extend(((float(level)-price)/price,q,executed or 0.))
            ladder.extend([0.]*(3*(8-min(8,len(side)))))
        fingerprint = next(iter(forecasts.values()),None)
        if fingerprint is not None:
            self.frames.append([*ladder,*fingerprint[1]])
        self.last = stamp,price,bid,ask
        if (len(self.frames)==WINDOW and forecasts and
                (self.last_issue is None or stamp-self.last_issue>=STEP_MS)):
            self.last_issue = stamp
            for horizon,(target,_) in forecasts.items():
                direction = (target>price)-(target<price)
                agreement = (self.confirmation.snapshot(self.symbol,self).decide(direction).state
                             if self.confirmation is not None else None)
                self.pending.append(dict(confirmation=agreement,t=stamp,end=stamp+horizon,horizon=horizon,
                    start=price,target=target,touch=None,entry_bid=bid,entry_ask=ask,
                    sequence=list(self.frames)))
        self.lab.stream = self


class ForecastLab:
    def __init__(self, tabs, symbol, folder=None):
        self.folder = Path(folder) if folder is not None else state_path().with_name('laboratorio_pronosticos')
        self.symbol = symbol
        self.stream = None
        self.error = ''
        self.training = None
        self.report = ''
        self.reports = {}
        self.summary = {}
        self.summary_lock = threading.Lock()
        self.frame = ttk.Frame(tabs,padding=10)
        tabs.add(self.frame,text='LABORATORIO DE PRONÓSTICOS')
        self.status = tk.StringVar()
        ttk.Label(self.frame,textvariable=self.status).pack(anchor='w')
        controls = ttk.Frame(self.frame)
        controls.pack(fill='x',pady=6)
        self.mode = tk.StringVar(value='WS')
        ttk.Combobox(controls,textvariable=self.mode,values=('WS','REST'),state='readonly',width=6).pack(side='left')
        ttk.Label(controls,text='Comisión por lado (%)').pack(side='left',padx=(10,4))
        self.fee = tk.StringVar()
        ttk.Entry(controls,textvariable=self.fee,width=8).pack(side='left')
        ttk.Button(controls,text='Entrenar y comparar LSTM',command=self.train).pack(side='left',padx=8)
        cols = ('Plazo','Muestras','Error sin cambio %','Error Huber %','P95 Huber %','Toques Huber','Tiempo al toque','Neto medio %')
        self.grid = ttk.Treeview(self.frame,columns=cols,show='headings',height=2)
        for col in cols:
            self.grid.heading(col,text=col)
            self.grid.column(col,width=105,minwidth=65,anchor='center')
        self.grid.pack(fill='x')
        for horizon in HORIZONS:
            self.grid.insert('','end',iid=str(horizon),values=(f'{horizon//1000} s',))
        self.detail = tk.StringVar()
        ttk.Label(self.frame,textvariable=self.detail,wraplength=950,justify='left').pack(anchor='w',pady=12)
        self.timer = self.frame.after(500,self.refresh)

    def path(self, symbol, source, horizon):
        return self.folder/f'{symbol}_{source}_{horizon//1000}s.jsonl'

    def append(self, symbol, source, row):
        path = self.path(symbol,source,row['horizon'])
        self.folder.mkdir(parents=True,exist_ok=True)
        with self.summary_lock:
            with path.open('a',encoding='utf-8') as file:
                file.write(json.dumps(row,separators=(',',':'),allow_nan=False)+'\n')
            key = symbol,source,row['horizon']
            if key in self.summary:
                self.summary[key].append(self.metrics(row))

    @staticmethod
    def metrics(row):
        start,target,actual = (row[k] for k in ('start','target','actual'))
        trades = ((row['entry_ask'],row['exit_bid'],1) if target>start else
                  (row['entry_bid'],row['exit_ask'],-1) if target<start else None)
        return abs(start-actual)/actual*100,abs(target-actual)/actual*100,row['touch'],trades

    @staticmethod
    def rows(path):
        if path.exists():
            with path.open(encoding='utf-8') as file:
                for line in file:
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue

    def refresh(self):
        symbol,source = self.symbol(),self.mode.get()
        stream = self.stream
        if stream and stream.symbol==symbol:
            progress = (f'{stream.source} · ventana {len(stream.frames)}/{WINDOW} · '
                        f'{len(stream.pending)} en seguimiento · {stream.dropped} descartes por huecos')
        else:
            progress = 'Esperando datos de Libro en vivo'
        self.status.set(f'{symbol or "Sin moneda"} · {progress}')
        try:
            fee = float(self.fee.get().replace(',','.'))
            fee = fee/100 if 0<=fee<=100 else None
        except ValueError:
            fee = None
        for horizon in HORIZONS:
            key = symbol,source,horizon
            with self.summary_lock:
                if key not in self.summary:
                    try:
                        self.summary[key] = deque(
                            (self.metrics(row) for row in self.rows(self.path(*key))),maxlen=3000)
                    except (OSError,ValueError,KeyError) as exc:
                        self.error = str(exc)
                        self.summary[key] = deque(maxlen=3000)
                metrics = list(self.summary[key])
            n = len(metrics)
            values = (f'{horizon//1000} s',n,*('—',)*6)
            if n:
                baseline,errors,touches,trades = zip(*metrics)
                hits = [t for t in touches if t is not None]
                net = [100*(sign*(end-start)-fee*(start+end))/start
                       for start,end,sign in filter(None,trades)] if fee is not None else []
                fmt = lambda xs: f'{sum(xs)/len(xs):.4f}'
                values = (f'{horizon//1000} s',n,fmt(baseline),fmt(errors),
                          f'{sorted(errors)[(95*n+99)//100-1]:.4f}',f'{len(hits)}/{n}',
                          f'{sum(hits)/len(hits)/1000:.1f} s' if hits else '—',
                          fmt(net) if net else '—')
            self.grid.item(str(horizon),values=values)
        report = self.report if self.training and self.training.is_alive() else self.reports.get((symbol,source),'')
        self.detail.set(self.error or report or
            'Hasta 3000 muestras recientes por horizonte. El entrenamiento LSTM requiere PyTorch.')
        self.timer = self.frame.after(750,self.refresh)

    def train(self):
        if self.training and self.training.is_alive():
            return
        symbol,source = self.symbol(),self.mode.get()
        if not symbol:
            return
        self.report = f'{symbol} · {source} · Entrenando y evaluando…'

        def run():
            try:
                from forecast_lstm import compare
                result = '\n'.join(compare(self.rows(self.path(symbol,source,h)),h) for h in HORIZONS)
            except (ImportError,OSError,ValueError,RuntimeError) as exc:
                result = str(exc)
            self.reports[symbol,source] = result

        self.training = threading.Thread(target=run,daemon=True)
        self.training.start()

    def close(self):
        self.frame.after_cancel(self.timer)
