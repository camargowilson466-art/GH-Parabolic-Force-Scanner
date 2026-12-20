"""Pestaña EF y evaluación causal sobre el WebSocket de Libro en vivo."""
from collections import defaultdict, deque
from datetime import datetime, timezone
from math import isfinite, log, sqrt
from queue import Empty, Full, Queue, SimpleQueue
from statistics import mean, stdev
import threading
import time
import tkinter as tk
from tkinter import ttk

from ef_model import BookFrame, HORIZON, ISSUE_MS, LOOKBACK_MS, MAX_GAP_MS, forecast


FORMULAS = """Malla 1D de un tick. x = (precio − origen) / tick.
Presión en un nodo ocupado u₀ = ±Q/(Q + mediana del lado), con signo + para bid.
Flujo F = tanh(volumen agresor firmado / max(1, suma de medianas)).
Variación R = ±tanh((Q actual − Q inicial) / max(1, mediana del lado)).
M·dU/dt + (K + M/45)·U = M·(0,08 F e^(−t/8) + 0,02 R e^(−t/20)).
M es la masa concentrada y K la rigidez con difusión 0,12 ticks²/s.
Velocidad = 0,5 σ · media ponderada de U + 0,2 · impulso reciente · e^(−t/30).
σ se estima con retornos de velas de un minuto ya cerradas y se expresa en ticks/√s.
La distribución avanza por difusión σ²/2 y transporte dirigido por la velocidad.
W = (Q / mediana del lado) · (1 − e^(−edad/15)), con Q ≥ 3 × mediana.
Paso contra una pared = paso base × min(1, 2 · logística(A e^(−t/15) − 0,35 W e^(−t/90))).
A es volumen atacante / Q, acotado a 5. W se acota a 10 en el término de paso.
Pronóstico = Σ precio de nodo × probabilidad a 300 s. Deformación = pronóstico − precio inicial.
Error (%) = 100 × |pronóstico − observado| / observado.
Los coeficientes son provisionales. La diferencia entre pasos de 1 y 0,5 s mide sensibilidad temporal."""


def utc(stamp):
    return datetime.fromtimestamp(stamp/1000,timezone.utc).strftime('%H:%M:%S')


class EFRun:
    """Evalúa un único flujo continuo. Las tres alternativas usan el mismo cierre."""
    def __init__(self):
        self.frames = deque()
        self.pending = None
        self.last = None

    def observe(self, frame):
        previous = self.last
        if previous is not None and frame.stamp <= previous:
            return []
        self.last = frame.stamp
        self.last_frame = frame
        events = []
        if previous is not None and frame.stamp-previous>MAX_GAP_MS:
            if self.pending:
                events.append(('discard',self.pending))
            self.pending = None
            self.frames.clear()
        if self.pending:
            row = self.pending
            deadline = row['stamp']+ISSUE_MS
            for wall in row['walls']:
                attacking_side = 0 if wall['side']=='bid' else 1
                wall_price = round(wall['price']/row['tick'])
                wall['traded'] |= any(
                    row['stamp'] < stamp <= min(frame.stamp,deadline)
                    and side==attacking_side and round(price/row['tick'])==wall_price
                    for stamp,price,_,side in frame.trades)
                if frame.stamp<=deadline:
                    wall['crossed'] |= ((frame.mid-wall['price'])*(1 if attacking_side else -1)
                                        < -row['tick']/100)
            if frame.stamp>=deadline:
                self.pending = None
                if frame.stamp-deadline>MAX_GAP_MS:
                    events.append(('discard',row))
                else:
                    actual = frame.mid
                    errors = tuple(abs(row[key]-actual)/actual*100
                                   for key in ('forecast','no_wall','initial'))
                    events.append(('score',dict(row,actual=actual,observed=frame.stamp,errors=errors)))
        self.frames.append(BookFrame(frame.stamp,frame.levels,()))
        cutoff = frame.stamp-LOOKBACK_MS
        while len(self.frames)>1 and self.frames[1].stamp<=cutoff:
            self.frames.popleft()
        return events

    def ready(self):
        return self.pending is None and self.last-self.frames[0].stamp>=LOOKBACK_MS

    def issue(self, tick, scale):
        frames = (*tuple(self.frames)[:-1],self.last_frame)
        row = forecast(frames,tick,scale)
        fine = forecast(frames,tick,scale,step=.5)
        for wall in row['walls']:
            wall.update(traded=False,crossed=False)
        self.pending = dict(row,stamp=self.last,tick=tick,
                            step_difference=abs(row['forecast']-fine['forecast']))
        return self.pending


class EFTab:
    def __init__(self, tabs, micro, request):
        self.micro = micro
        self.request = request
        self.inbox = Queue(maxsize=8)
        self.results = SimpleQueue()
        self.activation = None
        self.closed = threading.Event()
        self.active_stream = None
        self.last_sample = None
        self.history = defaultdict(lambda: deque(maxlen=200))
        self.summary = defaultdict(lambda: [0,0.,0.,0.])
        self.frame = ttk.Frame(tabs,padding=10)
        tabs.add(self.frame,text='EF')
        controls = ttk.Frame(self.frame)
        controls.pack(fill='x')
        self.button = ttk.Button(controls,text='Iniciar EF',command=self.toggle)
        self.button.pack(side='left')
        ttk.Button(controls,text='Fórmulas',command=self.show_formulas).pack(side='left',padx=8)
        self.status = tk.StringVar(value='Selecciona una moneda en Libro en vivo e inicia EF.')
        self.stats = tk.StringVar()
        self.detail = tk.StringVar()
        for variable in (self.status,self.stats,self.detail):
            ttk.Label(self.frame,textvariable=variable).pack(anchor='w',pady=3)
        self.table = self.tree(
            ('Inicio UTC','Fuente','Estado','Inicial','EF paredes','EF sin paredes','Observado',
             'Error EF %','Error sin %','Error inicial %'),height=7)
        self.displayed_rows = {}
        self.table.bind('<<TreeviewSelect>>',self.select_cycle)
        self.walls = self.tree(
            ('Lado','Nivel','Cantidad','Edad (s)','Fuerza W','P. más allá','P. cerca',
             'Ejecución','Cruce medio'),height=5)
        threading.Thread(target=self.worker,daemon=True).start()
        self.timer = self.frame.after(250,self.poll)

    def tree(self, columns, height):
        frame = ttk.Frame(self.frame)
        frame.pack(fill='both',expand=True,pady=4)
        tree = ttk.Treeview(frame,columns=columns,show='headings',height=height)
        scroll = ttk.Scrollbar(frame,orient='vertical',command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        tree.pack(fill='both',expand=True)
        for label in columns:
            tree.heading(label,text=label)
            tree.column(label,width=105,minwidth=75,anchor='center')
        return tree

    def toggle(self):
        if self.activation and self.last_sample:
            self.history[self.micro.symbol].append(('discard',self.last_sample))
        self.activation = object() if self.activation is None else None
        self.button.configure(text='Detener EF' if self.activation else 'Iniciar EF')
        self.last_sample = None
        self.status.set('Esperando datos de Libro en vivo…' if self.activation else 'EF detenido.')
        self.render()

    def submit(self, activation, stream, symbol, source, frame):
        try:
            confirmation = getattr(self.micro,'confirmation',None)
            snapshot = confirmation.snapshot(symbol) if confirmation is not None else None
            self.inbox.put_nowait((activation,stream,symbol,source,frame,time.monotonic(),snapshot))
        except Full:
            # A dropped sample will be detected by the exchange timestamp gap.
            pass

    def metadata(self, symbol, cutoff):
        info = self.request('/fapi/v1/exchangeInfo',None)
        contract = next(row for row in info['symbols'] if row['symbol']==symbol)
        tick = float(next(row['tickSize'] for row in contract['filters']
                          if row['filterType']=='PRICE_FILTER'))
        candles = self.request('/fapi/v1/klines',dict(symbol=symbol,interval='1m',limit=61,
                                                     endTime=cutoff-1))
        logs = [log(float(row[4])) for row in candles if int(row[6])<cutoff]
        if not isfinite(tick) or tick<=0 or len(logs)<30:
            raise ValueError('Metadatos o velas cerradas insuficientes')
        return tick,stdev(b-a for a,b in zip(logs,logs[1:]))/sqrt(60)

    def worker(self):
        key = None
        while not self.closed.is_set():
            try:
                activation,stream,symbol,source,frame,captured,snapshot = self.inbox.get(timeout=.25)
            except Empty:
                continue
            if activation is not self.activation or stream.is_set():
                continue
            current = (activation,stream,symbol,source)
            if current!=key:
                key = current
                run = EFRun()
                metadata = None
                retry_at = 0
                self.results.put((key,'warmup',None))
            for kind,row in run.observe(frame):
                self.results.put((key,kind,row))
            if not run.ready() or frame.stamp<retry_at:
                continue
            try:
                if metadata is None or frame.stamp-metadata[0]>=900_000:
                    metadata = (frame.stamp,*self.metadata(symbol,frame.stamp))
                if (activation is not self.activation or stream.is_set()
                        or time.monotonic()-captured>MAX_GAP_MS/1000):
                    continue
                row = run.issue(*metadata[1:])
                if snapshot is not None:
                    direction = (row['forecast']>row['initial'])-(row['forecast']<row['initial'])
                    row['confirmation'] = str(snapshot.decide(direction))
                if time.monotonic()-captured>MAX_GAP_MS/1000:
                    run.pending = None
                    raise ValueError('El cálculo superó el margen de frescura de 2,5 s')
                self.results.put((key,'issue',dict(row,walls=[dict(w) for w in row['walls']])))
            except (ImportError,OSError,ValueError,TypeError,KeyError,StopIteration,ArithmeticError) as exc:
                retry_at = frame.stamp+30_000
                detail = ('Instala NumPy y SciPy con el mismo Python del bot.'
                          if isinstance(exc,ImportError) else str(exc))
                self.results.put((key,'error',detail))

    def poll(self):
        updated = False
        while True:
            try:
                (activation,stream,symbol,source),kind,row = self.results.get_nowait()
            except Empty:
                break
            if activation is not self.activation or symbol!=self.micro.symbol:
                continue
            if kind=='warmup' and not stream.is_set():
                self.status.set(f'{symbol} · {source} · Reuniendo 30 s de libro')
            if kind=='error' and not stream.is_set():
                self.status.set('EF · '+row)
            if kind=='issue' and not stream.is_set():
                self.active_stream = stream
                self.last_sample = dict(row,source=source)
                self.status.set(f'{symbol} · {source} · Vence a las {utc(row["stamp"]+ISSUE_MS)} UTC')
                updated = True
            if kind in ('score','discard'):
                self.history[symbol].append((kind,dict(row,source=source)))
                if self.last_sample and row['stamp']==self.last_sample['stamp']:
                    self.last_sample = None
                if kind=='score':
                    sums = self.summary[symbol,source]
                    sums[0] += 1
                    for i,error in enumerate(row['errors'],1):
                        sums[i] += error
                    self.status.set(f'{symbol} · {source} · Ciclo evaluado a los 300 s')
                else:
                    self.status.set(f'{symbol} · {source} · Ciclo descartado por interrupción de datos')
                updated = True
        symbol = self.micro.symbol
        if self.activation and self.active_stream is not None and self.active_stream.is_set():
            if self.last_sample:
                self.history[getattr(self,'shown_symbol',symbol)].append(('discard',self.last_sample))
            self.active_stream = None
            self.last_sample = None
            self.status.set('EF · Esperando reconexión de Libro en vivo…')
            updated = True
        if symbol!=getattr(self,'shown_symbol',None):
            self.shown_symbol = symbol
            updated = True
        if updated:
            self.render()
        self.timer = self.frame.after(250,self.poll)

    def render(self):
        symbol = self.micro.symbol
        rows = list(self.history[symbol])[-25:]
        if self.last_sample:
            rows.append(('issue',self.last_sample))
        self.table.delete(*self.table.get_children())
        self.displayed_rows.clear()
        for kind,row in reversed(rows):
            errors = row.get('errors')
            prices = tuple(f'{row[key]:.10g}' if key in row else '—'
                           for key in ('initial','forecast','no_wall','actual'))
            iid = self.table.insert('','end',values=(
                utc(row['stamp']),row['source'],{'score':'Evaluado','issue':'Pendiente','discard':'Descartado'}[kind],
                *prices,*(tuple(f'{x:.4f}' for x in errors) if errors else ('—',)*3)))
            self.displayed_rows[iid] = (kind,row)
        metrics = []
        for source in ('WS','REST'):
            count,*sums = self.summary[symbol,source]
            if count:
                averages = ' · '.join(f'{name} {total/count:.4f}%'
                                    for name,total in zip(('EF paredes','EF sin paredes','Inicial'),sums))
                metrics.append(f'{source} · {count} ciclos a 300 s · {averages}')
        self.stats.set('\n'.join(metrics) or f'{symbol or "Sin moneda"} · Sin ciclos evaluados')
        if rows:
            first = self.table.get_children()[0]
            self.table.selection_set(first)
        self.select_cycle()

    def select_cycle(self, _event=None):
        self.walls.delete(*self.walls.get_children())
        self.detail.set('')
        selection = self.table.selection()
        if selection and selection[0] in self.displayed_rows:
            kind,row = self.displayed_rows[selection[0]]
            self.detail.set(f'Δ precio {row["forecast"]-row["initial"]:+.6g} USDT · '
                            f'Sensibilidad de paso {row["step_difference"]:.4g} USDT · '
                            f'Malla ±{row["mesh_radius"]:.5g} USDT · Spot–Futures {row.get("confirmation","—")}')
            for wall in row['walls']:
                self.walls.insert('','end',values=(
                    wall['side'].upper(),f'{wall["price"]:.10g}',f'{wall["depth"]:.6g}',
                    f'{wall["age"]:.1f}',f'{wall["strength"]:.2f}',f'{wall["beyond"]:.1%}',
                    f'{wall["near"]:.1%}',*(('—','—') if kind!='score' else
                    tuple('Sí' if wall[key] else 'Sin registro' for key in ('traded','crossed')))))

    def show_formulas(self):
        popup = tk.Toplevel(self.frame)
        popup.title('EF · Formulación matemática')
        text = tk.Text(popup,wrap='word',width=88,height=23,padx=12,pady=12)
        text.pack(fill='both',expand=True)
        text.insert('1.0',FORMULAS)
        text.configure(state='disabled')

    def close(self):
        self.closed.set()
        self.activation = None
        self.frame.after_cancel(self.timer)
