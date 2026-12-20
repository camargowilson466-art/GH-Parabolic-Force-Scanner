"""Tk integration for the paper trainer. Network and persistence stay off Tk."""
from copy import deepcopy
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

from ltc_training import ACTIONS, MIN_EVALUATED, Trainer
from ltc_history import DAY, study


class TrainingTab:
    def __init__(self, notebook, request, candidates, trend=None):
        self.request = request
        self.candidates = candidates
        self.trend = trend
        self.results = queue.Queue()
        self.job = None
        self.trainer = None
        self.enabled = False
        self.next_run = 0
        self.cancel = threading.Event()
        self.snapshot = {}
        self.frame = ttk.Frame(notebook,padding=12)
        notebook.add(self.frame,text='ENTRENAMIENTO LTC')
        controls = ttk.Frame(self.frame)
        controls.pack(fill='x')
        self.button = ttk.Button(controls,text='Detener entrenamiento',command=self.toggle)
        self.button.pack(side='left')
        self.status = tk.StringVar(value='Arranca automáticamente al iniciar el escáner.')
        ttk.Label(controls,textvariable=self.status).pack(side='left',padx=10)
        self.summary = tk.StringVar()
        ttk.Label(self.frame,textvariable=self.summary,justify='left',wraplength=1050).pack(anchor='w',pady=12)
        self.timer = self.frame.after(500,self.tick)

    def auto_start(self):
        if not self.enabled and not self.cancel.is_set():
            self.enabled = True
            self.status.set('Buscando candidatos para simulación')

    def toggle(self):
        if self.enabled:
            self.enabled = False
            self.cancel.set()
            self.status.set('Entrenamiento pausado')
            self.button.configure(text='Reanudar entrenamiento')
        else:
            self.cancel = threading.Event()
            self.next_run = 0
            self.auto_start()
            self.button.configure(text='Detener entrenamiento')

    def close(self):
        self.cancel.set()
        self.enabled = False
        self.frame.after_cancel(self.timer)

    def tick(self):
        try:
            token, message, snapshot = self.results.get_nowait()
            if token is self.cancel and self.enabled:
                self.status.set(message)
                self.snapshot = snapshot
        except queue.Empty:
            pass
        self.render()
        clock = time.monotonic()
        if self.enabled and clock >= self.next_run and (self.job is None or not self.job.is_alive()):
            self.next_run = clock+30
            token = self.cancel
            candidates = [dict(row) for row in self.candidates()]

            def run():
                try:
                    if self.trainer is None:
                        self.trainer = Trainer(self.request)
                    history = self.trainer.state.get('historical')
                    now = int(time.time()*1000)
                    if candidates and self.trend and (not history or now-history['cutoff']>=DAY):
                        symbol = candidates[0]['symbol']
                        self.results.put((token,'Descargando y evaluando el historial de '+symbol,
                                          deepcopy(self.trainer.state)))
                        def interim(partial):
                            snapshot = deepcopy(self.trainer.state)
                            snapshot['historical'] = partial
                            self.results.put((token,'Muestra pequeña; ampliando el historial de '+symbol,snapshot))

                        report = study(self.request,candidates[0],self.trend,token,now,interim)
                        if report is not None and not token.is_set():
                            self.trainer.state['historical'] = report
                            self.trainer.save()
                        message = 'Estudio histórico disponible' if report is not None else 'Pausado'
                    else:
                        message = self.trainer.step(candidates,token)
                    self.results.put((token,message,deepcopy(self.trainer.state)))
                except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
                    self.results.put((token,'Reintentando: '+str(exc)[:150],self.snapshot))

            self.job = threading.Thread(target=run,daemon=True)
            self.job.start()
        self.timer = self.frame.after(500,self.tick)

    def render(self):
        state = self.snapshot
        lines = []
        historical = state.get('historical')
        if historical:
            lines.append(f"Estudio histórico · {historical['symbol']} {historical['tf']} "
                         f"· {historical['days']} días · {historical['conclusion']}")
            model, fixed = historical['model'], historical['fixed']
            lines.append(f"{historical['train']} candidatos de entrenamiento / {historical['test']} de prueba "
                         f"· Modelo: {model['n']} ejecuciones, {model['net']:+.2f} pb acumulados "
                         f"· Regla fija: {fixed['n']} ejecuciones, {fixed['net']:+.2f} pb acumulados")
            if 'trends' in historical:
                lines.append(f"Filtro histórico: {historical['trends']} tendencias evaluadas "
                             f"· {historical['patterns']} confirmaciones junto al VPVR y al pivote")
            losses = historical['losses']
            if losses and losses[0] is not None:
                lines.append(f"Pérdida de ajuste en {len(losses)} pasadas: {losses[0]:.5f} → {losses[-1]:.5f}")
            lines.append('Histórico: perfil aproximado con velas. Libro histórico no disponible.')
        else:
            lines.append('Estudio histórico pendiente del primer candidato vigente.')
        lines.append('Simulación en vivo · dirección, TP antes de SL y retorno neto.')
        if state:
            lines.extend(f'{action} · {count} cierres · media {avg:+.2f} pb'
                         for action,count,avg in zip(ACTIONS,state['n'],state['mean']))
            lines.append(f"Variantes pendientes: {len(state['pending'])} · referencia mínima: {MIN_EVALUATED} cierres por variante")
            last = state['last']
            if last:
                lines.append(f"Última salida {last['symbol']} · {last['reason']} · neto {last['net']:+.2f} pb "
                             f"· error {last['error']:+.2f} pb · pérdida {last['loss']:.4f}")
            now = int(time.time()*1000)
            live = [row for row in state['suggestions'].values() if row['start']>now]
            candidate = max(live,key=lambda row:row['predicted'],default=None)
            if self.enabled and candidate:
                lines.append(f"{candidate['symbol']} {candidate['side']} · {candidate['action']} "
                             f"· zona VPVR {candidate['zone']:.8g} · pivote {candidate['pivot']:.8g} "
                             f"· stop {candidate['stop_atr']:.2f} ATR")
                lines.append(f"Libro · spread {candidate['spread']:.3%} "
                             f"· desequilibrio {candidate['imbalance']:+.2f} "
                             f"· profundidad mínima {candidate['depth']:,.0f} USDT")
                if candidate['action']!='Esperar':
                    lines.append(f"Entrada orientativa {candidate['entry']:.8g} · SL {candidate['stop']:.8g} "
                                 f"· TP {candidate['target']:.8g} · estimación {candidate['predicted']:+.2f} pb")
                if state['n'][0] >= MIN_EVALUATED:
                    lines.append(f"Modelo de confirmación: P(subida) {candidate['probability']:.1%} "
                                 f"· P(TP primero | TP o SL) {candidate['outcome']:.1%}")
            else:
                lines.append('Sin candidato vigente')
        self.summary.set('\n\n'.join(lines))
