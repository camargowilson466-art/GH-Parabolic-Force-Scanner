# -*- coding: utf-8 -*-
"""Cinta bursatil de flujo agresivo Binance Futures.

Capa de PRESENTACION: no calcula señales, no modifica FER, ni crea ordenes.
Las operaciones que llegan se conservan mientras el usuario pausa/lee la cinta.
"""
import calendar
import collections
import csv
import datetime as dt
import json
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, filedialog, messagebox

COLS = ('time_malta', 'symbol', 'direction', 'amount', 'total', 'buy_share',
        'sell_share', 'price', 'ratio', 'baseline_ready', 'window_seconds', 'time_ms')
HEADERS = ('MALTA', 'MONEDA', 'AGRESOR', 'USDT', 'TOTAL 5s', 'BUY %',
           'SELL %', 'PRECIO', 'ANOMALÍA ×', 'BASE', 'VENTANA s', 'UTC ms')


def malta_time(timestamp_ms):
    """Hora Europe/Malta independientemente de la zona del PC y de tzdata.

    La UE aplica el cambio de hora a las 01:00 UTC, ultimo domingo de marzo/octubre.
    En caso de cambios regulatorios futuros, la biblioteca zoneinfo tiene prioridad.
    """
    utc = dt.datetime.fromtimestamp(int(timestamp_ms) / 1000, dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        local = utc.astimezone(ZoneInfo('Europe/Malta'))
    except (ImportError, KeyError, OSError):
        year=utc.year
        mar=calendar.monthrange(year,3)[1]
        octo=calendar.monthrange(year,10)[1]
        last_march_sunday=mar - (dt.date(year,3,mar).weekday()+1)%7
        last_october_sunday=octo - (dt.date(year,10,octo).weekday()+1)%7
        summer_start=dt.datetime(year,3,last_march_sunday,1,tzinfo=dt.timezone.utc)
        summer_end=dt.datetime(year,10,last_october_sunday,1,tzinfo=dt.timezone.utc)
        offset=2 if summer_start<=utc<summer_end else 1
        local=utc.astimezone(dt.timezone(dt.timedelta(hours=offset)))
    return local.strftime('%d/%m %H:%M:%S')


def event_display(ev):
    side='▲ COMPRA' if ev.get('direction')=='COMPRA' else '▼ VENTA'
    baseline=f"×{ev['ratio']:g}" if ev.get('baseline_ready') and ev.get('ratio') is not None else 'sin base'
    percent=ev.get('buy_share',0) if ev.get('direction')=='COMPRA' else ev.get('sell_share',0)
    return (f"  {malta_time(ev['time_ms'])} Malta   {ev['symbol']}   {side}   "
            f"{ev['amount']:,.0f} USDT / {ev.get('window_seconds',5)}s   "
            f"{percent:.1f}% agresor   {baseline}   ·   ")


class FlowTape(ttk.Frame):
    """Canvas desplazable + buffer e historial; los widgets se usan SOLO en hilo GUI."""
    SPEED={'MUY LENTA':16.0, 'LENTA':30.0, 'NORMAL':52.0, 'RÁPIDA':85.0}
    def __init__(self, parent, on_research=None, **kwargs):
        super().__init__(parent, **kwargs)
        self.on_research=on_research
        self.history=collections.deque(maxlen=2500)
        self.pending=collections.deque(maxlen=500)
        self.evicted_pending=0
        self.active=[]
        self._paused=False
        self._hover=False
        self._closed=False
        self._last=time.monotonic()
        self.speed=tk.StringVar(self,value='LENTA')
        self.count=tk.StringVar(self,value='0 registrados · 0 por mostrar')
        self.pause_label=tk.StringVar(self,value='⏸ PAUSAR CINTA')
        self._font=tkfont.Font(family='Consolas',size=10,weight='bold')
        bar=ttk.Frame(self)
        bar.pack(fill='x',pady=(0,3))
        ttk.Label(bar,text='CINTA BURSÁTIL · FLUJOS EJECUTADOS',font=('Segoe UI',9,'bold')).pack(side='left',padx=(0,9))
        ttk.Button(bar,textvariable=self.pause_label,command=self.toggle_pause).pack(side='left',padx=(0,8))
        ttk.Label(bar,text='Velocidad:').pack(side='left')
        ttk.Combobox(bar,textvariable=self.speed,values=list(self.SPEED),state='readonly',width=10).pack(side='left',padx=(3,8))
        ttk.Button(bar,text='HISTORIAL',command=self.open_history).pack(side='left',padx=(0,5))
        ttk.Button(bar,text='FLUJO DIRECCIONAL',command=self.open_directional).pack(side='left',padx=(0,5))
        ttk.Button(bar,text='EXPORTAR CSV',command=self.export_csv).pack(side='left',padx=(0,5))
        ttk.Label(bar,textvariable=self.count,font=('Segoe UI',8)).pack(side='right',padx=(5,2))
        self.canvas=tk.Canvas(self,height=39,bg='#111B2C',highlightthickness=0,cursor='hand2')
        self.canvas.pack(fill='x')
        self._placeholder=self.canvas.create_text(13,19,text='Esperando operaciones agresivas extraordinarias de Binance Futures…',
                                                 fill='#A8BACF',anchor='w',font=self._font)
        self.canvas.bind('<Enter>',self._on_enter)
        self.canvas.bind('<Leave>',self._on_leave)
        self.canvas.bind('<Button-1>',self._on_click)
        self._history_window=None
        self._history_tree=None
        self._history_detail=None
        self._filter_symbol=None
        self._last_window_update=0
        self.after(50,self._tick)

    def _on_enter(self,_event):
        self._hover=True
        self.canvas.configure(cursor='hand2')
        self._update_count()

    def _on_leave(self,_event):
        self._hover=False
        self._update_count()

    def _on_click(self,event):
        found=self.canvas.find_overlapping(event.x,event.y,event.x,event.y)
        for iid in reversed(found):
            for row in self.active:
                if row['id']==iid:
                    self.open_history(highlight=row['event'])
                    return
        self.open_history()

    def toggle_pause(self):
        self._paused=not self._paused
        self.pause_label.set('▶ REANUDAR CINTA' if self._paused else '⏸ PAUSAR CINTA')
        self._update_count()

    def _update_count(self):
        n=len(self.pending)
        label=f'{len(self.history)} registrados · {n} en espera'
        if self.evicted_pending:label+=f' · {self.evicted_pending} omitidos en cinta (guardados en historial)'
        if self._paused:label+=' · CINTA EN PAUSA'
        elif self._hover:label+=' · PAUSA AL SEÑALAR'
        self.count.set(label)

    def add_event(self, event):
        ev=dict(event)
        if not ev.get('time_ms') or not ev.get('symbol'):return
        self.history.append(ev)
        if len(self.pending)==self.pending.maxlen:
            self.pending.popleft()
            self.evicted_pending+=1
        self.pending.append(ev)
        self._update_count()
        # La ventana de historial no se reordena automaticamente: protege la lectura.

    def _create_piece(self, x):
        if not self.pending:return
        ev=self.pending.popleft()
        self.canvas.delete(self._placeholder)
        text=event_display(ev)
        width=self._font.measure(text)
        color='#7CE5A6' if ev.get('direction')=='COMPRA' else '#FF9B91'
        iid=self.canvas.create_text(x,19,anchor='w',font=self._font,fill=color,text=text)
        self.active.append({'id':iid,'x':float(x),'width':float(width),'event':ev})
        self._update_count()

    def _tick(self):
        if self._closed:return
        now=time.monotonic()
        delta=min(0.15,max(0,now-self._last))
        self._last=now
        if not self._paused and not self._hover:
            dx=self.SPEED.get(self.speed.get(),30.0)*delta
            width=max(int(self.canvas.winfo_width()),300)
            for row in self.active:
                row['x']-=dx
                self.canvas.move(row['id'],-dx,0)
            for row in tuple(self.active):
                if row['x']+row['width']<-3:
                    self.canvas.delete(row['id'])
                    self.active.remove(row)
            tail=max((row['x']+row['width'] for row in self.active),default=-999)
            if self.pending and tail<width-45:
                self._create_piece(max(width,tail+45))
        self.after(50,self._tick)

    def open_directional(self):
        """Independent observational window; never changes execution decisions."""
        w=getattr(self,'_directional_window',None)
        if w is None or not w.winfo_exists():
            w=tk.Toplevel(self)
            self._directional_window=w
            w.title('ArcanaQuant · Flujo direccional observado')
            w.geometry('1080x480')
            ttk.Label(w,text='FLUJO AGRESIVO · NO identifica ballenas ni posiciones LONG/SHORT',
                      font=('Segoe UI',10,'bold')).pack(anchor='w',padx=10,pady=8)
            ttk.Label(w,text='Ventanas recientes de 60 s. Lectura descriptiva, NO probabilidad ni señal de trading. '
                            'Las ventanas se solapan: no sumar sus USDT.',wraplength=1030).pack(anchor='w',padx=10)
            area=ttk.Frame(w);area.pack(fill='both',expand=True,padx=10,pady=8)
            columns=('symbol','buy','sell','imbalance','move','anomaly','samples','age','reading')
            titles=('MONEDA','BUY %','SELL %','BALANCE','MOV. %','ANOMALÍA ×','VENTANAS','EDAD s','LECTURA')
            tree=ttk.Treeview(area,columns=columns,show='headings')
            for col,title in zip(columns,titles):
                tree.heading(col,text=title)
                tree.column(col,width=180 if col=='reading' else 110,anchor='w' if col in ('symbol','reading') else 'e')
            scroll=ttk.Scrollbar(area,orient='vertical',command=tree.yview)
            tree.configure(yscrollcommand=scroll.set)
            tree.pack(side='left',fill='both',expand=True);scroll.pack(side='right',fill='y')
            self._directional_tree=tree
            ttk.Button(w,text='ACTUALIZAR',command=self._refresh_directional).pack(anchor='e',padx=10,pady=8)
        self._refresh_directional()
        w.lift()

    def _refresh_directional(self):
        from whale_directional import summarize
        tree=getattr(self,'_directional_tree',None)
        if tree is None or not tree.winfo_exists():return
        tree.delete(*tree.get_children())
        for values in summarize(self.history,int(time.time()*1000)):
            tree.insert('', 'end',values=values)

    def _rows(self,filter_symbol=''):
        values=list(self.history)
        if filter_symbol:
            filt=filter_symbol.strip().upper()
            values=[r for r in values if filt in r['symbol'] or filt in r['direction']]
        return list(reversed(values))

    def open_history(self, highlight=None):
        if self._history_window and self._history_window.winfo_exists():
            w=self._history_window
            w.lift()
        else:
            w=tk.Toplevel(self)
            self._history_window=w
            w.title('ArcanaQuant · Historial de grandes flujos en vivo')
            w.geometry('1120x540');w.minsize(700,350)
            top=ttk.Frame(w,padding=8);top.pack(fill='x')
            ttk.Label(top,text='MONITOR DE OPERACIONES AGRESIVAS · Hora Malta · No identifica ballenas',
                      font=('Segoe UI',10,'bold')).pack(anchor='w')
            controls=ttk.Frame(w,padding=(8,1));controls.pack(fill='x')
            ttk.Label(controls,text='Moneda / COMPRA / VENTA:').pack(side='left')
            self._filter_symbol=tk.StringVar(value='')
            ttk.Entry(controls,textvariable=self._filter_symbol,width=18).pack(side='left',padx=5)
            ttk.Button(controls,text='FILTRAR / ACTUALIZAR',command=self._reload_history).pack(side='left',padx=3)
            ttk.Button(controls,text='EXPORTAR CSV',command=self.export_csv).pack(side='left',padx=3)
            ttk.Button(controls,text='ABRIR LABORATORIO',command=self._research_selected).pack(side='right',padx=3)
            frame=ttk.Frame(w,padding=(8,4));frame.pack(fill='both',expand=True)
            tree=ttk.Treeview(frame,columns=COLS,show='headings',selectmode='browse')
            self._history_tree=tree
            widths=[130,100,95,115,115,70,70,115,105,70,90,150]
            for col,label,width in zip(COLS,HEADERS,widths):
                tree.heading(col,text=label);tree.column(col,width=width,anchor='e' if col not in ('symbol','direction','time_malta') else 'w')
            tree.tag_configure('COMPRA',foreground='#0A8550')
            tree.tag_configure('VENTA',foreground='#B52B2B')
            vs=ttk.Scrollbar(frame,orient='vertical',command=tree.yview)
            hs=ttk.Scrollbar(frame,orient='horizontal',command=tree.xview)
            tree.configure(yscrollcommand=vs.set,xscrollcommand=hs.set)
            frame.columnconfigure(0,weight=1);frame.rowconfigure(0,weight=1)
            tree.grid(row=0,column=0,sticky='nsew');vs.grid(row=0,column=1,sticky='ns');hs.grid(row=1,column=0,sticky='ew')
            detail=ttk.Frame(w,padding=(8,4));detail.pack(fill='x')
            self._history_detail=tk.StringVar(value='Selecciona una operación para ver sus datos completos.')
            ttk.Label(detail,textvariable=self._history_detail,wraplength=950).pack(anchor='w')
            ttk.Label(w,text='El historial no desaparece a los 15 segundos. Pausar la cinta NO detiene la recepción WebSocket. '
                      'Las operaciones agresivas no revelan identidad ni apertura/cierre de posiciones.',
                      padding=8).pack(anchor='w')
            tree.bind('<<TreeviewSelect>>',self._select_row)
            tree.bind('<Double-1>',lambda _event:self._research_selected())
        self._reload_history(highlight=highlight)

    def _reload_history(self,highlight=None):
        if not self._history_tree or not self._history_tree.winfo_exists():return
        tree=self._history_tree
        previous=highlight or self._selected_event()
        for iid in tree.get_children():tree.delete(iid)
        filt=self._filter_symbol.get() if self._filter_symbol is not None else ''
        items=self._rows(filt)
        target=None
        for i, ev in enumerate(items):
            ratio=f"×{ev['ratio']}" if ev.get('baseline_ready') and ev.get('ratio') is not None else 'sin base'
            vals=(malta_time(ev['time_ms']),ev['symbol'],ev['direction'],f"{ev['amount']:,.0f}",
                  f"{ev.get('total',0):,.0f}",ev.get('buy_share','—'),ev.get('sell_share','—'),
                  f"{ev.get('price',0):.9g}",ratio,'Sí' if ev.get('baseline_ready') else 'No',
                  ev.get('window_seconds',5),ev['time_ms'])
            iid=str(i)
            tree.insert('', 'end',iid=iid,values=vals,tags=(ev['direction'],))
            if previous and ev==previous:target=iid
        self._history_items=items
        if target is not None:
            tree.selection_set(target);tree.see(target)
        self._update_count()

    def _selected_event(self):
        tree=self._history_tree
        if not tree or not tree.winfo_exists():return None
        selected=tree.selection()
        if not selected:return None
        try:return self._history_items[int(selected[0])]
        except (ValueError,IndexError,AttributeError):return None

    def _select_row(self,_event):
        ev=self._selected_event()
        if ev and self._history_detail is not None:
            self._history_detail.set(event_display(ev).strip()+f" · Precio {ev.get('price',0):.9g} · Total 5s {ev.get('total',0):,.0f} USDT")

    def _research_selected(self):
        ev=self._selected_event()
        if ev and self.on_research:
            self.on_research(ev['symbol'],'1m')

    def export_csv(self):
        if not self.history:
            messagebox.showinfo('Sin registros','Todavía no se han detectado operaciones extraordinarias.')
            return
        filename=f"ArcanaQuant_Flujos_{dt.datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        path=filedialog.asksaveasfilename(defaultextension='.csv',initialfile=filename,
               filetypes=[('CSV','*.csv')],title='Exportar historial de flujos agresivos')
        if not path:return
        try:
            with open(path,'w',newline='',encoding='utf-8-sig') as out:
                writer=csv.DictWriter(out,fieldnames=COLS,extrasaction='ignore')
                writer.writeheader()
                for ev in self.history:
                    row=dict(ev);row['time_malta']=malta_time(ev['time_ms'])
                    writer.writerow(row)
        except OSError as exc:
            messagebox.showerror('Error de exportación',str(exc));return
        messagebox.showinfo('Historial exportado',f'{len(self.history)} eventos guardados en:\n{path}')

    def close(self):
        self._closed=True
