"""Tk UI for a single live Binance symbol."""
from concurrent.futures import ThreadPoolExecutor
import csv
import json
from math import lcm
import queue
import re
import shutil
import tempfile
import threading
import time
import tkinter as tk
from datetime import datetime, timezone
from tkinter import ttk, filedialog, messagebox

from forecast_lab import LabStream
from micro_checkpoint import FormulaCheckpoint
from micro_forecast import (BLOCK, FEATURES, HUBER_DELTA, LEARNING_RATE, WINDOW,
                            Forecast, book_session, rest_cycle)


def rest_batches(symbol, request, token, models, publish, record, **options):
    if options.get('observer') is not None or any(model.early_exit for model in models):
        try:
            rest_cycle(symbol,request,token,models,publish,record,**options)
        except (OSError,ValueError,KeyError,TypeError,IndexError) as exc:
            for forecast in models:
                publish('Sin datos REST · '+str(exc)[:110],[],forecast.statistics())
            return False
        return True
    short = [model for model in models if model.horizon <= 30000]
    long = [model for model in models if model.horizon > 30000]
    failures = (OSError,ValueError,KeyError,TypeError,IndexError)

    def run(group, rounds):
        try:
            for _ in range(rounds):
                if token.is_set():
                    return True
                rest_cycle(symbol,request,token,group,publish,record)
        except failures as exc:
            for forecast in group:
                publish('Sin datos REST · '+str(exc)[:110],[],forecast.statistics())
            return False
        return True

    groups = ([short] if short else []) + [[model] for model in long]
    if len(groups)==1:
        return run(groups[0],3 if short else 1)

    durations = [max(model.horizon for model in group) for group in groups]
    minimum = 3*durations[0] if short else 0
    longest = max(durations)
    # Finish each group's full rounds together before retrying WebSocket.
    batch_ms = lcm(*durations) if longest >= minimum else minimum
    rounds = [batch_ms//duration for duration in durations]
    with ThreadPoolExecutor(max_workers=len(groups)-1,thread_name_prefix='REST') as pool:
        remaining = [pool.submit(run,group,count)
                     for group,count in zip(groups[1:],rounds[1:])]
        first = run(groups[0],rounds[0])
        results = [job.result() for job in remaining]
    return first or any(results)


class MicroTab:
    def __init__(self, tabs, request, candidates, *, horizon=WINDOW, owner=None, extra_horizons=()):
        self.horizon = horizon
        if owner is None:
            self.page = ttk.Frame(tabs,padding=8)
            tabs.add(self.page,text='LIBRO EN VIVO')
            controls = ttk.Frame(self.page)
            controls.pack(fill='x')
            self.focus = tk.StringVar(value='Inicia el escaneo y espera una moneda elegible en Similares a LTC')
            ttk.Label(controls,textvariable=self.focus).pack(side='left')
            self.button = ttk.Button(controls,text='Pausar todos',command=self.toggle)
            self.button.pack(side='left',padx=8)
            filters = ttk.Menubutton(controls,text='Horizontes visibles')
            filters.pack(side='right')
            menu = tk.Menu(filters,tearoff=False)
            filters.configure(menu=menu)
            selector = ttk.Frame(self.page)
            selector.pack(fill='x',pady=(4,0))
            ttk.Label(selector,text='Moneda').pack(side='left')
            self.manual_symbol = tk.StringVar()
            entry = ttk.Entry(selector,textvariable=self.manual_symbol,width=16)
            entry.pack(side='left',padx=5)
            entry.bind('<Return>',self.choose_manual)
            self.manual_button = ttk.Button(selector,text='Usar moneda',command=self.choose_manual)
            self.manual_button.pack(side='left')
            ttk.Button(selector,text='Automático · Similares a LTC',
                       command=self.choose_automatic).pack(side='left',padx=5)
            self.selection_status = tk.StringVar()
            ttk.Label(selector,textvariable=self.selection_status).pack(side='left',padx=5)
            self.selection_id = 0
            self.selection_results = queue.SimpleQueue()
            self.manual = False
            self.early_exit = tk.BooleanVar(value=True)
            ttk.Checkbutton(self.page,text='Cerrar al tocar el objetivo',
                            variable=self.early_exit,command=self.change_exit_mode).pack(anchor='w')
            self.feed_status = tk.StringVar(value='Esperando escaneo')
            ttk.Label(self.page,textvariable=self.feed_status).pack(fill='x',pady=(4,0))
            overview = ttk.Frame(self.page)
            overview.pack(fill='x',pady=(6,0))
            horizons = sorted((horizon,*extra_horizons),reverse=True)
            self.overview = self.table(overview,
                ('Horizonte','Pronóstico','Precio observado','Error %',
                 'Restante','Muestras válidas','Fuente','Inicio UTC','Movimiento previsto %','Evaluación'),
                (130,100,100,64,64,82,55,90,116,121),height=min(8,2*len(horizons)))
            self.visibility = {}
            for seconds_ms in horizons:
                label = f'{seconds_ms//1000} s'
                visible = self.visibility[seconds_ms] = tk.BooleanVar(value=True)
                menu.add_checkbutton(label=label,variable=visible,command=self.filter_horizons)
                for cycle, name in (('closed','Anterior'),('active','En curso')):
                    self.overview.insert('','end',iid=f'{seconds_ms}:{cycle}',
                                         values=(f'{label} · {name}',*('—',)*9))
            self.overview.bind('<<TreeviewSelect>>',self.select_horizon)
            self.details = ttk.Frame(self.page)
            self.details.pack(fill='both',expand=True)
            self.selected = None
            owner = self
        self.frame = ttk.Frame(owner.details,padding=(0,6,0,0))
        self.lab = None
        self.paper = None
        self.ef = None
        self.confirmation = None
        self.request = request
        self.candidates = candidates
        self.enabled = True
        self.job = None
        self.cancel = threading.Event()
        self.symbol = ''
        self.symbol_generation = 0
        self.models = {}
        self.completed = None
        self.checkpoints = {}
        self.storage_status = {}
        self.revealed = set()
        self.latest = None
        self.records = queue.SimpleQueue()
        self.log = tempfile.TemporaryFile(mode='w+',encoding='utf-8',newline='')
        self.writer = csv.writer(self.log)
        self.writer.writerow(('símbolo','instante UTC','objetivo UTC','precio inicial',
                              'pronóstico','precio real','error %','referencia %','estado',
                              'versión','variables','pesos','objetivo confirmado','fuente','historial solicitado','horizonte real ms','precio observado UTC','plazo previsto ms'))
        controls = ttk.Frame(self.frame)
        controls.pack(fill='x')
        ttk.Label(controls,text=f'Detalle de {horizon//1000} s').pack(side='left',padx=(0,8))
        ttk.Button(controls,text='Exportar CSV',command=self.export).pack(side='left')
        self.status = tk.StringVar(value='Esperando candidatos de Similares a LTC')
        ttk.Label(controls,textvariable=self.status).pack(side='left',padx=10)
        self.prices = tk.StringVar()
        self.result = tk.StringVar()
        ttk.Label(self.frame,textvariable=self.prices).pack(anchor='w',pady=5)
        ttk.Label(self.frame,textvariable=self.result).pack(anchor='w')
        formula_panel = ttk.Frame(self.frame)
        formula_panel.pack(fill='x')
        self.formula = tk.StringVar()
        self.detail = ttk.Label(formula_panel,textvariable=self.formula,wraplength=1050,justify='left')
        self.show_formula = tk.BooleanVar(value=False)
        ttk.Checkbutton(formula_panel,text='Mostrar fórmula y método',variable=self.show_formula,
                        command=self.toggle_formula).pack(anchor='w')
        books = ttk.Frame(self.frame)
        books.pack(fill='both',expand=True)
        self.books = []
        for side in ('BID','ASK'):
            panel = ttk.LabelFrame(books,text=side,padding=3)
            panel.pack(side='left',fill='both',expand=True,padx=3)
            self.books.append(self.table(panel,
                ('Nivel','Precio','Visible','Ejecutado 5 s','Residual 5 s'),
                (48,90,87,100,100),height=6))
        self.stats = tk.StringVar()
        ttk.Label(self.frame,textvariable=self.stats,justify='left',wraplength=1070).pack(anchor='w',pady=3)
        history_frame = ttk.Frame(self.frame)
        history_frame.pack(fill='both',expand=True)
        self.history = self.table(history_frame,('Moneda','Hora UTC','Inicial','Pronóstico','Real','Error %','Acción'),
                                  (95,80,90,95,90,80,220),height=5)
        self.views = {horizon:self}
        if owner is self:
            for extra in extra_horizons:
                self.views[extra] = MicroTab(tabs,request,candidates,horizon=extra,owner=self)
            self.filter_horizons()
            self.timer = self.frame.after(150,self.poll)

    def filter_horizons(self):
        visible = []
        for horizon, flag in self.visibility.items():
            for cycle in ('closed','active'):
                iid = f'{horizon}:{cycle}'
                if flag.get():
                    self.overview.move(iid,'','end')
                    visible.append(iid)
                else:
                    self.overview.detach(iid)
        self.overview.configure(height=max(1,min(8,len(visible))))
        selected = self.overview.selection()
        if (not selected or selected[0] not in visible) and visible:
            self.overview.selection_set(visible[0])
        self.select_horizon()

    def select_horizon(self, _event=None):
        selected = self.overview.selection()
        view = self.views[int(selected[0].split(':',1)[0])] if selected and selected[0] in self.overview.get_children() else None
        if view is self.selected:
            return
        if self.selected is not None:
            self.selected.frame.pack_forget()
        self.selected = view
        if view is not None:
            view.frame.pack(fill='both',expand=True)
            current = view.latest
            if self.enabled and current and current[0] is self.cancel and not self.cancel.is_set():
                view.render(*current[1:])

    @staticmethod
    def table(parent, columns, widths, height):
        tree = ttk.Treeview(parent,columns=[str(i) for i in range(len(columns))],
                            show='headings',height=height)
        for column,(name,width) in enumerate(zip(columns,widths)):
            tree.heading(str(column),text=name)
            tree.column(str(column),width=width,minwidth=width//2,anchor='center')
        scroll = ttk.Scrollbar(parent,orient='vertical',command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        tree.pack(fill='both',expand=True)
        return tree

    def choose_manual(self, _event=None):
        if self.manual_button.instate(['disabled']):
            return
        entered = self.manual_symbol.get().strip().upper()
        if not re.fullmatch(r'[A-Z0-9]{1,30}',entered):
            self.selection_status.set('Escribe un símbolo como ETH o ETHUSDT.')
            return
        self.selection_id += 1
        selection_id = self.selection_id
        self.manual_button.state(['disabled'])
        self.selection_status.set('Verificando contrato en Binance…')

        def validate():
            try:
                info = self.request('/fapi/v1/exchangeInfo',None)
                active = {row['symbol'] for row in info['symbols']
                          if row.get('contractType')=='PERPETUAL'
                          and row.get('quoteAsset')=='USDT' and row.get('status')=='TRADING'}
                if entered in active:
                    symbol = entered
                else:
                    symbol = entered+'USDT' if entered+'USDT' in active else ''
                error = '' if symbol else 'Sin contrato perpetuo USDT activo para ese símbolo.'
            except (OSError,ValueError,KeyError,TypeError) as exc:
                symbol = ''
                error = 'Binance no pudo verificar el símbolo · '+str(exc)[:85]
            self.selection_results.put((selection_id,symbol,error))

        threading.Thread(target=validate,daemon=True).start()

    def choose_automatic(self):
        self.selection_id += 1
        self.manual_button.state(['!disabled'])
        self.selection_status.set('')
        self.set_symbol('',manual=False)

    def set_symbol(self, symbol, *, manual):
        self.manual = manual
        if symbol != self.symbol:
            if self.symbol:
                self.cancel.set()
            generation = self.symbol_generation+1
            for view in self.views.values():
                view.symbol = symbol
                view.symbol_generation = generation
                view.latest = None
                view.completed = None
                view.history.delete(*view.history.get_children())
                view.clear_display()
                view.status.set('Esperando conexión' if symbol else 'Esperando Similares a LTC')
                self.update_overview(view,None)
            self.symbol = symbol
        self.focus.set(symbol+(' · Manual' if manual else ' · Fija en esta sesión') if symbol
                       else 'Esperando una moneda elegible en Similares a LTC')
        if not symbol and self.enabled:
            self.feed_status.set('Esperando escaneo')

    def read_selection(self):
        while True:
            try:
                selection_id,symbol,error = self.selection_results.get_nowait()
            except queue.Empty:
                return
            if selection_id != self.selection_id:
                continue
            self.manual_button.state(['!disabled'])
            self.selection_status.set(error)
            if symbol:
                self.manual_symbol.set(symbol)
                self.set_symbol(symbol,manual=True)

    def change_exit_mode(self):
        self.cancel.set()
        if self.enabled and self.symbol:
            self.feed_status.set('Reiniciando con el modo de evaluación seleccionado…')

    def toggle(self):
        self.enabled = not self.enabled
        self.button.configure(text='Pausar todos' if self.enabled else 'Reanudar todos')
        if not self.enabled:
            self.cancel.set()
            self.feed_status.set('Pronósticos en pausa')
            for horizon, view in self.views.items():
                view.latest = None
                view.clear_display()
                view.status.set('En pausa')
                self.overview.item(f'{horizon}:active',values=(f'{horizon//1000} s · En curso',*('—',)*9))

    def toggle_formula(self):
        if self.show_formula.get():
            self.detail.pack(anchor='w')
        else:
            self.detail.pack_forget()

    def clear_display(self):
        for tree in self.books:
            tree.delete(*tree.get_children())
        self.prices.set('')
        self.result.set('')
        self.stats.set('')
        self.formula.set('')

    def start(self):
        symbol = self.symbol
        generation = self.symbol_generation
        token = self.cancel = threading.Event()
        sources = {'WS':'WS · última operación','REST':'REST · precio medio BID/ASK'}
        models = {(horizon,mode):view.models.setdefault((symbol,mode),Forecast(source,horizon,strategy=True,early_exit=True))
                  for horizon,view in self.views.items() for mode,source in sources.items()}

        for model in models.values():
            model.early_exit = self.early_exit.get()

        def publish(status, table, stats):
            self.views[stats['horizon']].latest = token,status,table,stats

        def record(row):
            horizon = row['horizon']
            mode = 'REST' if row['source'].startswith('REST') else 'WS'
            view = self.views[horizon]
            key = (symbol,mode)
            try:
                view.checkpoints[key].save_if_changed(models[horizon,mode])
                if view.storage_status.get(key,'').startswith('Error'):
                    view.storage_status[key] = 'Fórmula guardada en disco'
            except (OSError,ValueError) as exc:
                view.storage_status[key] = 'Error al guardar fórmula: '+str(exc)[:110]
            view.records.put((symbol,dict(row, valid_count=models[horizon,mode].n, symbol_generation=generation)))

        def load_available():
            available = {'WS':[],'REST':[]}
            for (horizon,mode),forecast in models.items():
                view = self.views[horizon]
                key = (symbol,mode)
                if key not in view.checkpoints:
                    checkpoint = FormulaCheckpoint(symbol,mode,horizon=horizon)
                    try:
                        if checkpoint.restore(forecast):
                            kind = 'confirmada recuperada' if checkpoint.used_confirmed else 'recuperada'
                            view.storage_status[key] = f'Fórmula v{forecast.version} {kind}'
                        view.checkpoints[key] = checkpoint
                    except (OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
                        detail = str(exc)[:90]
                        checkpoint = FormulaCheckpoint(symbol,mode,horizon=horizon)
                        checkpoint.path = checkpoint.path.with_suffix('.recovery.json')
                        try:
                            restored = checkpoint.restore(forecast)
                        except (OSError,ValueError,KeyError,TypeError,AttributeError) as recovery_error:
                            message = 'Fórmulas locales inaccesibles · '+str(recovery_error)[:90]
                            view.storage_status[key] = message
                            publish(message,[],forecast.statistics())
                            continue
                        state = 'pesos de recuperación' if restored else 'pesos iniciales'
                        view.storage_status[key] = f'Fórmula original conservada · {state} · {detail}'
                        view.checkpoints[key] = checkpoint
                available[mode].append(forecast)
            return available

        def lab_options(source):
            if self.lab is None:
                return {}
            return {'observer':LabStream(self.lab,symbol,source,self.paper,
                                         self.ef,self.confirmation)}

        def work():
            delay = 1
            failures = (OSError,ValueError,KeyError,TypeError,IndexError)
            while not token.is_set():
                available = load_available()
                if available['WS']:
                    for forecast in available['WS']:
                        publish('Sincronizando '+symbol,[],forecast.statistics())
                    try:
                        book_session(symbol,self.request,token,available['WS'],publish,record,**lab_options('WS'))
                    except failures as exc:
                        if not token.is_set():
                            for forecast in available['WS']:
                                publish('WebSocket sin muestra · '+str(exc)[:110],[],forecast.statistics())
                if token.is_set():
                    return
                for forecast in available['REST']:
                    publish('Conectando por REST',[],forecast.statistics())
                if available['REST'] and rest_batches(
                        symbol,self.request,token,available['REST'],publish,record,**lab_options('REST')):
                    delay = 1
                    continue
                token.wait(delay)
                delay = min(15,delay*2)

        self.job = threading.Thread(target=work,daemon=True)
        self.job.start()

    def poll(self):
        self.read_selection()
        if self.enabled and not self.manual and not self.symbol:
            symbol = next(iter(self.candidates()), '')
            if symbol:
                self.set_symbol(symbol,manual=False)
        if self.confirmation is not None:
            self.confirmation.select(self.symbol if self.enabled else '')
        if self.enabled and self.symbol and (self.job is None or not self.job.is_alive()):
            self.start()
        if self.enabled and self.symbol:
            self.feed_status.set('Conectando con Binance…')
        for view in self.views.values():
            current = view.latest
            view.drain()
            active = self.enabled and current and current[0] is self.cancel and not self.cancel.is_set()
            self.update_overview(view,current[3] if active else None)
            if active and view is self.selected:
                label = f'{view.horizon//1000} s · {current[1]}'
                if self.confirmation is not None:
                    pending = view.pending_cycle(current[3])
                    if pending:
                        direction = (pending['forecast']>pending['price'])-(pending['forecast']<pending['price'])
                        decision = self.confirmation.snapshot(self.symbol).decide(direction)
                        label += f' · Spot–Futures {decision}'
                self.feed_status.set(label)
                view.render(*current[1:])
        self.timer = self.frame.after(150,self.poll)

    def pending_cycle(self, stats):
        pending = stats['pending']
        row = self.completed
        if pending and row and pending['t'] == row['t'] and stats['source'] == row['source']:
            return None
        return pending

    def update_overview(self, view, stats):
        row = view.completed
        pending = view.pending_cycle(stats) if stats else None
        horizon = view.horizon
        label = f'{horizon//1000} s'
        self.overview.item(f'{horizon}:closed',values=(
            f'{label} · Anterior',
            f"{row['forecast']:.12g}" if row else '—',
            f"{row['actual']:.12g}" if row and 'actual' in row else '—',
            f"{row['error']:.4f}" if row and 'error' in row else 'Descartado' if row else '—',
            '—', row.get('valid_count','—') if row else '—',
            row['source'].split(' · ',1)[0] if row else '—',
            self.stamp(row['t'])[11:23] if row else '—',
            self.predicted_move(row),self.evaluation_kind(row)))
        self.overview.item(f'{horizon}:active',values=(
            f'{label} · En curso',
            f"{pending['forecast']:.12g}" if pending else '—',
            '—', '—',
            f'{view.seconds_left(pending):.1f} s' if pending else '—',
            '—', stats['source'].split(' · ',1)[0] if pending else '—',
            self.stamp(pending['t'])[11:23] if pending else '—',
            self.predicted_move(pending),'Pendiente' if pending else '—'))

    @staticmethod
    def evaluation_kind(row):
        if row is None:
            return '—'
        if 'actual' not in row:
            return 'Descartado'
        if row.get('early'):
            return f"Toque · {row['elapsed_ms']/1000:.1f} s"
        return 'Al vencimiento'

    @staticmethod
    def predicted_move(cycle):
        if cycle is None:
            return '—'
        start = cycle['price']
        change = (cycle['forecast']-start)/start*100
        return f'{change:+.4f} %'

    def seconds_left(self, pending):
        deadline = pending.get('monotonic_deadline')
        if deadline is not None:
            return max(0.,deadline-time.monotonic())
        return max(0.,(pending['t']+self.horizon-time.time_ns()/1e6)/1000)

    @staticmethod
    def stamp(ms):
        return datetime.fromtimestamp(ms/1000,timezone.utc).isoformat(timespec='milliseconds')

    def drain(self):
        while True:
            try:
                symbol,row = self.records.get_nowait()
            except queue.Empty:
                return
            self.writer.writerow((symbol,self.stamp(row['t']),self.stamp(row['t']+self.horizon),
                                  row['price'],row['forecast'],row.get('actual'),row.get('error'),
                                  row.get('baseline'),row['action'],row['version'],
                                  json.dumps(dict(zip(FEATURES,row['features'])),ensure_ascii=False),
                                  json.dumps(dict(zip(FEATURES,row['weights'])),ensure_ascii=False),row.get('confirmed'),
                                  row['source'],row['context'],row.get('elapsed_ms'),
                                  self.stamp(row['observed_ms']) if 'observed_ms' in row else None,
                                  self.horizon))
            if symbol != self.symbol or row.get('symbol_generation',self.symbol_generation) != self.symbol_generation:
                continue
            self.completed = row
            self.history.insert('',0,values=(symbol,self.stamp(row['t'])[11:19],
                                f"{row['price']:.12g}",f"{row['forecast']:.12g}",
                                f"{row['actual']:.12g}" if 'actual' in row else '—',
                                f"{row['error']:.4f}" if 'error' in row else '—',row['action']))
            if len(self.history.get_children())>100:
                self.history.delete(self.history.get_children()[-1])

    def render(self, status, table, stats):
        self.status.set(status)
        for side,tree in enumerate(self.books):
            rows = table[side] if table else []
            for i,(p,q,traded,residual) in enumerate(rows,1):
                iid = str(i)
                values = (i,p,f'{q:.5g}','—' if traded is None else f'{traded:.5g}', '—' if residual is None else f'{residual:+.5g}')
                if tree.exists(iid):
                    tree.item(iid,values=values)
                else:
                    tree.insert('','end',iid=iid,values=values)
            for iid in tree.get_children()[len(rows):]:
                tree.delete(iid)
        pending = self.pending_cycle(stats)
        if pending:
            seconds = self.seconds_left(pending)
            self.prices.set(f"{self.symbol} · Inicial {pending['price']:.12g} · "
                            f"Pronóstico {pending['forecast']:.12g} ({pending['move']*100:+.3f} pb) · Pendiente {seconds:.1f} s "
                            f"· Fórmula v{pending['version']}")
        else:
            self.prices.set(f'{self.symbol} · Esperando una muestra válida')
        previous = self.completed
        if previous and 'actual' in previous:
            elapsed = (f" · Dato a {previous['elapsed_ms']/1000:.3f} s"
                       if 'elapsed_ms' in previous else '')
            self.result.set(f"Último cierre · Real {previous['actual']:.12g} · "
                            f"Error {previous['error']:.4f}% · Referencia {previous['baseline']:.4f}%{elapsed} · {previous['action']}")
        elif previous:
            self.result.set(previous['action'])
        else:
            self.result.set('')
        key = (self.symbol,stats['source'],stats['version'])
        if stats['confirmed'] and key not in self.revealed:
            self.revealed.add(key)
            self.show_formula.set(True)
            self.toggle_formula()
        count = stats['n']
        stage = 'Objetivo confirmado' if stats['confirmed'] else (
            'Validando fórmula' if stats['validating'] else 'Aprendiendo')
        hits = f"{stats['hits']/count:.1%}" if count else '—'
        values = ' · '.join(f'{label} {stats[key]:.4f}%' for label,key in
                           (('Error medio','mae'),('P95 reciente','p95'),('Referencia','baseline'))
                           if stats[key] is not None)
        direction = f" · Dirección {stats['direction']:.1%}" if stats['direction'] is not None else ''
        mode = 'REST' if stats['source'].startswith('REST') else 'WS'
        checkpoint_status = self.storage_status.get((self.symbol,mode),'Guardado automático de fórmulas')
        self.stats.set(f"{checkpoint_status}\n{stage} · Bloque {stats['block']}/{BLOCK} · {count} válidas · "
                       f"{stats['discarded']} descartadas · Bajo 0,5 %: {hits}\n"
                       f"{stats['source']} · Historial solicitado: {stats['context']} ejecuciones · {values}{direction}")
        terms = ' '.join(f'{w:+.6g}·{name}' for name,w in zip(FEATURES,stats['weights']))
        self.formula.set(f"v{stats['version']} · P̂ = P₀ × (1 + limitar({terms}, −2, +2)/100)\n"
                         f'Regresión lineal adaptativa con pérdida de Huber. Paso normalizado {LEARNING_RATE:g}, delta {HUBER_DELTA:g} puntos porcentuales. '
                         'El ajuste usa el retorno observado completo. Un error superior al 0,5 % activa el ajuste y la ampliación del historial. '
                         'El CSV conserva los pesos usados en cada pronóstico.')

    def export(self):
        path = filedialog.asksaveasfilename(parent=self.frame,defaultextension='.csv',
                  initialfile=f'pronostico_libro_{self.horizon//1000}s.csv',filetypes=[('CSV','*.csv')])
        if path:
            try:
                self.drain()
                self.log.seek(0)
                try:
                    with open(path,'w',encoding='utf-8-sig',newline='') as target:
                        shutil.copyfileobj(self.log,target)
                finally:
                    self.log.seek(0,2)
            except OSError as exc:
                messagebox.showerror('Exportar',str(exc),parent=self.frame)

    def close(self):
        self.enabled = False
        self.cancel.set()
        self.frame.after_cancel(self.timer)
        for view in self.views.values():
            view.log.close()
