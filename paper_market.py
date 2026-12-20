"""Local paper fills using executable quotes from the public futures book."""
from dataclasses import dataclass
import math
import queue
import time
import tkinter as tk
from tkinter import ttk

from market_confirmation import CONFIRMED, Snapshot

MAX_GAP_MS = 2500


@dataclass(frozen=True)
class Settings:
    horizon: int
    notional: float
    fee: float
    stop: float


class PaperMarket:
    def __init__(self, require_confirmation=False):
        self.require_confirmation = require_confirmation
        self.decision = None
        self.settings = None
        self.position = None
        self.last_signal = None
        self.last_quote = None
        self.closed = []

    def interrupt(self, reason):
        if self.position:
            self.finish(None,None,reason)

    def finish(self, price, stamp, reason):
        pos = self.position
        net = None
        if price is not None:
            gross = pos['side']*(price-pos['entry'])*pos['quantity']
            fees = (pos['entry']+price)*pos['quantity']*pos['fee']
            net = gross-fees
        self.closed.append(dict(pos,exit=price,closed_at=stamp,reason=reason,net=net))
        self.position = None

    def on_quote(self, stream, symbol, source, stamp, bid, ask, signals, comparison=None):
        if not (0 < bid < ask):
            return
        prior = self.last_quote
        if prior and prior[0] is stream and stamp<=prior[1]:
            return
        self.last_quote = stream,stamp
        if self.position:
            pos = self.position
            if pos['stream'] is not stream or (prior and stamp-prior[1]>MAX_GAP_MS):
                self.interrupt('Sin evaluación · interrupción de datos')
                return
            executable = bid if pos['side']==1 else ask
            if stamp>pos['end']:
                self.finish(executable,stamp,'Vencimiento')
            elif pos['side']*(executable-pos['target'])>=0:
                self.finish(executable,stamp,'Objetivo')
            elif pos['side']*(executable-pos['stop'])<=0:
                self.finish(executable,stamp,'Stop')
            elif stamp==pos['end']:
                self.finish(executable,stamp,'Vencimiento')
            return

        cfg = self.settings
        signal = signals.get(cfg.horizon) if cfg else None
        if not signal:
            return
        t,initial,target = signal
        key = stream,cfg.horizon,t
        if self.last_signal==key or stamp>=t+cfg.horizon or stamp+MAX_GAP_MS<t:
            return
        side = 1 if target>initial else -1 if target<initial else 0
        if self.require_confirmation:
            self.decision = (comparison or Snapshot()).decide(side)
            if stamp<t or self.decision.state!=CONFIRMED:
                return
        self.last_signal = key
        entry = ask if side==1 else bid
        if side*(target-entry)<=0:
            return
        self.position = dict(stream=stream,symbol=symbol,source=source,horizon=cfg.horizon,
            side=side,entry=entry,quantity=cfg.notional/entry,fee=cfg.fee,
            stop=entry*(1-side*cfg.stop),target=target,end=t+cfg.horizon,opened_at=stamp,signal_at=t)


class PaperTab:
    def __init__(self, tabs, micro):
        self.micro = micro
        self.market = PaperMarket(require_confirmation=True)
        self.reference = PaperMarket()
        self.quotes = queue.Queue(maxsize=200)
        self.accept_quotes = False
        self.last_received = None
        self.rendered = 0
        self.frame = ttk.Frame(tabs,padding=10)
        tabs.add(self.frame,text='SIMULACIÓN REAL')
        ttk.Label(self.frame,text='Operaciones ficticias con confirmación obligatoria Spot–Futures').pack(anchor='w')
        controls = ttk.Frame(self.frame)
        controls.pack(fill='x',pady=8)
        horizons = tuple(str(h//1000) for h in sorted(micro.views,reverse=True))
        self.horizon = tk.StringVar(value=horizons[0])
        ttk.Label(controls,text='Horizonte (s)').pack(side='left')
        ttk.Combobox(controls,textvariable=self.horizon,values=horizons,
                     state='readonly',width=5).pack(side='left',padx=4)
        self.notional = tk.StringVar(value='100')
        self.fee = tk.StringVar()
        self.stop = tk.StringVar()
        for label,value in (('Nominal USDT',self.notional),('Comisión por lado %',self.fee),('Stop %',self.stop)):
            ttk.Label(controls,text=label).pack(side='left',padx=(8,2))
            ttk.Entry(controls,textvariable=value,width=7).pack(side='left')
        self.button = ttk.Button(controls,text='Iniciar simulación',command=self.toggle)
        self.button.pack(side='left',padx=8)
        self.status = tk.StringVar(value='Introduce la comisión y el stop para iniciar.')
        ttk.Label(self.frame,textvariable=self.status).pack(anchor='w')
        self.open_status = tk.StringVar()
        ttk.Label(self.frame,textvariable=self.open_status).pack(anchor='w',pady=4)
        self.comparison_status = tk.StringVar()
        ttk.Label(self.frame,textvariable=self.comparison_status).pack(anchor='w')
        columns = ('Moneda','Fuente','Plazo','Lado','Entrada','TP','SL','Salida','Motivo','Neto USDT')
        self.table = ttk.Treeview(self.frame,columns=columns,show='headings')
        for column in columns:
            self.table.heading(column,text=column)
            self.table.column(column,width=165 if column=='Motivo' else 85,minwidth=55,anchor='center')
        scroll = ttk.Scrollbar(self.frame,command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        self.table.pack(fill='both',expand=True)
        self.timer = self.frame.after(100,self.poll)

    def toggle(self):
        if self.market.settings:
            self.market.settings = self.reference.settings = None
            self.button.configure(text='Iniciar simulación')
            self.status.set('Entradas pausadas. La posición abierta sigue en seguimiento.')
            return
        try:
            nominal,fee,stop = (float(v.get().replace(',','.')) for v in (self.notional,self.fee,self.stop))
            if not all(map(math.isfinite,(nominal,fee,stop))) or not (nominal>0 and 0<=fee<100 and 0<stop<100):
                raise ValueError
        except ValueError:
            self.status.set('Indica nominal positivo, comisión por lado y stop entre 0 y 100 %.')
            return
        self.market.settings = self.reference.settings = Settings(int(self.horizon.get())*1000,nominal,fee/100,stop/100)
        self.accept_quotes = True
        self.button.configure(text='Pausar entradas')
        self.status.set('Simulación activa · esperando objetivo vigente y confirmación de ambos mercados.')

    def quote(self, stream, symbol, source, stamp, levels, models):
        if not self.accept_quotes:
            return
        signals = {}
        for model in models:
            pending = model.pending
            if pending:
                signals[model.horizon] = pending['t'],pending['price'],pending['forecast']
        bid,ask = (float(side[0][0]) for side in levels)
        confirmation = getattr(self.micro,'confirmation',None)
        comparison = confirmation.snapshot(symbol,stream) if confirmation else None
        try:
            self.quotes.put_nowait((time.monotonic(),stream,symbol,source,stamp,bid,ask,signals,comparison))
        except queue.Full:
            # Replacing the stream identity marks an interruption instead of guessing a fill.
            stream.paper_gap = True

    def poll(self):
        while True:
            try:
                received,stream,symbol,source,stamp,bid,ask,signals,comparison = self.quotes.get_nowait()
            except queue.Empty:
                break
            if (symbol!=self.micro.symbol or not self.micro.enabled or
                    time.monotonic()-received>MAX_GAP_MS/1000 or getattr(stream,'paper_gap',False)):
                self.market.interrupt('Sin evaluación · interrupción de datos')
                self.reference.interrupt('Sin evaluación · interrupción de datos')
                continue
            self.last_received = received
            self.market.on_quote(stream,symbol,source,stamp,bid,ask,signals,comparison)
            self.reference.on_quote(stream,symbol,source,stamp,bid,ask,signals)
        for market in (self.market,self.reference):
            pos = market.position
            if pos and (pos['symbol']!=self.micro.symbol or not self.micro.enabled or
                        time.monotonic()-self.last_received>MAX_GAP_MS/1000):
                market.interrupt('Sin evaluación · interrupción de datos')
        pos = self.market.position
        if self.market.settings and self.market.decision is not None:
            self.status.set(f'Spot–Futures · {self.market.decision}')
        if pos:
            gross_side = 'Largo' if pos['side']==1 else 'Corto'
            self.open_status.set(f"Abierta · {pos['symbol']} · {gross_side} · entrada {pos['entry']:.8g} · "
                                 f"TP {pos['target']:.8g} · SL {pos['stop']:.8g}")
        else:
            self.open_status.set('Sin posición abierta')
        for row in self.market.closed[self.rendered:]:
            net = row['net']
            self.table.insert('','0',values=(row['symbol'],row['source'],row['horizon']//1000,
                'Largo' if row['side']==1 else 'Corto',f"{row['entry']:.8g}",f"{row['target']:.8g}",
                f"{row['stop']:.8g}",f"{row['exit']:.8g}" if net is not None else '—',
                row['reason'],f'{net:+.4f}' if net is not None else '—'))
        self.rendered = len(self.market.closed)
        comparisons = []
        for label,market in (('Con confirmación',self.market),('Referencia sin filtro',self.reference)):
            closed = [row for row in market.closed if row['net'] is not None
                      and row['symbol']==self.micro.symbol and row['horizon']==int(self.horizon.get())*1000]
            if closed:
                delay = sum(row['opened_at']-row['signal_at'] for row in closed)/len(closed)/1000
                comparisons.append(f'{label} {len(closed)} cierres · {sum(row["net"] for row in closed):+.2f} USDT · espera {delay:.1f} s')
            else:
                comparisons.append(f'{label} 0 cierres')
        self.comparison_status.set(' | '.join(comparisons))
        self.accept_quotes = bool(self.market.settings or self.market.position or self.reference.position)
        self.timer = self.frame.after(100,self.poll)

    def close(self):
        self.accept_quotes = False
        self.frame.after_cancel(self.timer)
