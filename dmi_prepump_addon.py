"""Independent, read-only DMI research addon. No original source modifications."""
import csv, datetime as dt, math, queue, threading, time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from concurrent.futures import ThreadPoolExecutor, as_completed

N=14

def _wilder(values, period=14):
    if len(values)<period:return []
    out=[None]*(period-1)
    last=sum(values[:period])/period
    out.append(last)
    for x in values[period:]:
        last=(last*(period-1)+x)/period
        out.append(last)
    return out

def calculate_dmi(klines, interval_ms, now_ms=None):
    now_ms=now_ms or int(time.time()*1000)
    candles=[r for r in klines if int(r[0])+interval_ms<=now_ms]
    if len(candles)<55:raise ValueError('Velas cerradas insuficientes para DMI(14)')
    h=[float(r[2]) for r in candles]; l=[float(r[3]) for r in candles]; c=[float(r[4]) for r in candles]
    plus=[];minus=[];tr=[]
    for i in range(1,len(c)):
        up=h[i]-h[i-1]; down=l[i-1]-l[i]
        plus.append(up if up>down and up>0 else 0.)
        minus.append(down if down>up and down>0 else 0.)
        tr.append(max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])))
    psm=_wilder(plus);msm=_wilder(minus);tsm=_wilder(tr)
    pd=[];md=[];dx=[]
    for a,b,t in zip(psm,msm,tsm):
        if a is None or t is None or t<=0:pd.append(None);md.append(None);dx.append(None);continue
        p=100*a/t;m=100*b/t
        pd.append(p);md.append(m);dx.append(100*abs(p-m)/(p+m) if p+m else 0.)
    # Wilder ADX seeded from first 14 non-None DX values.
    valid=[(i,x) for i,x in enumerate(dx) if x is not None]
    adx=[None]*len(dx)
    if len(valid)>=N:
        idx=valid[N-1][0];prev=sum(x for _,x in valid[:N])/N;adx[idx]=prev
        for i in range(idx+1,len(dx)):
            if dx[i] is not None:prev=(prev*(N-1)+dx[i])/N;adx[i]=prev
    if any(a[-4] is None for a in (pd,md,adx)):raise ValueError('Historial insuficiente para ADX')
    return {'p':pd,'m':md,'a':adx,'close':c,'high':h,'low':l,'volume':[float(r[5]) for r in candles], 'candle_utc':dt.datetime.fromtimestamp(int(candles[-1][0])/1000,dt.timezone.utc).strftime('%Y-%m-%d %H:%M')}

def _clip(x):return max(0.,min(1.,x))

def evaluate(symbol,tf,request,intervals):
    raw=request('/fapi/v1/klines',{'symbol':symbol,'interval':tf,'limit':130})
    d=calculate_dmi(raw,intervals[tf]);p=d['p'];m=d['m'];a=d['a'];cl=d['close'];v=d['volume']
    sp=p[-1]-p[-4];sm=m[-1]-m[-4];sa=a[-1]-a[-4]
    gap=p[-1]-m[-1];old_gap=p[-4]-m[-4]
    # Triple proximity in a 3-bar window; distinct crossings need not coincide.
    spans=[max(p[-i],m[-i],a[-i])-min(p[-i],m[-i],a[-i]) for i in (1,2,3,4)]
    triple=min(spans);cross=any(p[-i]>m[-i] and p[-i-1]<=m[-i-1] for i in (1,2,3,4))
    convergence=old_gap<0 and gap>old_gap
    slopes=sp>0 and sm<0 and sa>0
    if gap>0 and cross:phase='CRUCE ALCISTA'
    elif gap>0 and sp>0 and sa>0:phase='EXPANSIÓN'
    elif convergence and sp>0 and sm<0:phase='APROXIMACIÓN'
    elif gap<0 and sm>0 and sa>0:phase='SESGO BAJISTA'
    else:phase='SIN PATRÓN'
    vol_base=sum(v[-21:-1])/20 if len(v)>=21 else 0
    rvol=v[-1]/vol_base if vol_base else 0
    ret=(cl[-1]/cl[-4]-1)*100 if cl[-4] else 0
    recent_high=max(d['high'][-21:-1]);dist=(recent_high/cl[-1]-1)*100 if cl[-1] else 0
    # Transparent heuristic index, NOT a probability. Penalize already-extended price.
    score=100*(.22*_clip((12-triple)/12)+.22*_clip((sp-sm+2)/17)+.18*_clip((sa+1)/10)+.16*(1 if cross else .55 if convergence else .1)+.12*_clip(rvol/2)+.10*_clip((gap+5)/20))
    if not slopes:score*=.70
    if gap<0:score*=.70
    if ret>12:score*=.75
    if ret>25:score*=.65
    score=round(score,1)
    if phase=='EXPANSIÓN' and ret>12:phase='PUMP EN CURSO'
    if phase=='CRUCE ALCISTA' and ret>12:phase='CRUCE TARDÍO'
    return {'symbol':symbol,'tf':tf,'phase':phase,'score':score,'di_plus':round(p[-1],2),'di_minus':round(m[-1],2),'adx':round(a[-1],2),'slope_plus':round(sp/3,2),'slope_minus':round(sm/3,2),'slope_adx':round(sa/3,2),'triple_gap':round(triple,2),'cross':'SÍ' if cross else 'NO','rvol':round(rvol,2),'move3':round(ret,2),'resistance_pct':round(dist,2),'price':round(cl[-1],8),'candle_utc':d['candle_utc'],'status':'HEURÍSTICO · NO CALIBRADO'}

class DMIAddon:
    COLS=('symbol','tf','phase','score','di_plus','di_minus','adx','slope_plus','slope_minus','slope_adx','triple_gap','cross','rvol','move3','resistance_pct','price','candle_utc','status')
    LABELS=('MONEDA','TF','MICROFASE','ÍNDICE /100','+DI','−DI','ADX','PEND. +DI','PEND. −DI','PEND. ADX','DIST. TRIPLE','CRUCE +/−','RVOL ×','CAMBIO 3 VELAS %','DIST. MÁX. 20 %','CIERRE','VELA UTC','VALIDACIÓN')
    def __init__(self,app,original_module):
        self.app=app;self.mod=original_module;self.root=app.root
        self.enabled=tk.BooleanVar(value=True);self.maxpairs=tk.IntVar(value=30)
        self.rows={};self.events=queue.Queue();self.busy=False;self.stopped=False;self.last_run=0
        tabs=self._find_tabs(self.root)
        if tabs is None:raise RuntimeError('No se encontró Notebook original')
        tab=ttk.Frame(tabs);tabs.add(tab,text='DMI · CRUCES (ANEXO)')
        top=ttk.Frame(tab,padding=8);top.pack(fill='x')
        ttk.Checkbutton(top,text='Activar detector DMI independiente',variable=self.enabled).pack(side='left',padx=4)
        ttk.Label(top,text='Pares por ciclo:').pack(side='left',padx=5)
        ttk.Combobox(top,textvariable=self.maxpairs,values=[10,20,30,50,80],width=5,state='readonly').pack(side='left')
        ttk.Button(top,text='EXPORTAR DMI CSV',command=self.export).pack(side='left',padx=10)
        self.status=tk.StringVar(value='En espera del escáner original. Orden descendente por índice experimental, NO probabilidad.')
        ttk.Label(tab,textvariable=self.status,padding=6).pack(anchor='w')
        area=ttk.Frame(tab);area.pack(fill='both',expand=True,padx=8,pady=4)
        self.tree=ttk.Treeview(area,columns=self.COLS,show='headings')
        for col,label in zip(self.COLS,self.LABELS):
            self.tree.heading(col,text=label)
            self.tree.column(col,width=150 if col in ('phase','status') else 105,anchor='w' if col in ('symbol','phase','status') else 'e')
        sb=ttk.Scrollbar(area,orient='vertical',command=self.tree.yview);hb=ttk.Scrollbar(area,orient='horizontal',command=self.tree.xview)
        self.tree.configure(yscrollcommand=sb.set,xscrollcommand=hb.set)
        area.rowconfigure(0,weight=1);area.columnconfigure(0,weight=1)
        self.tree.grid(row=0,column=0,sticky='nsew');sb.grid(row=0,column=1,sticky='ns');hb.grid(row=1,column=0,sticky='ew')
        ttk.Label(tab,text='Usa las TF seleccionadas del escáner. DMI(14) Wilder sobre velas cerradas. Distancia triple en puntos. La clasificación NO es una probabilidad estadística validada.',wraplength=1100,padding=8).pack(anchor='w')
        self.root.after(600,self.tick)
    def _find_tabs(self,widget):
        for child in widget.winfo_children():
            if isinstance(child,ttk.Notebook):return child
            found=self._find_tabs(child)
            if found:return found
        return None
    def tick(self):
        try:
            updated=False
            while True:
                kind,data=self.events.get_nowait()
                if kind=='row':self.rows[(data['symbol'],data['tf'])]=data;updated=True
                elif kind=='done':self.busy=False;self.last_run=time.monotonic();self.status.set(data)
            
        except queue.Empty:pass
        if updated:self.draw()
        if self.app.running and self.enabled.get() and not self.busy and time.monotonic()-self.last_run>=max(30,self.app.refresh.get()):
            tfs=[tf for tf,var in self.app.tfs.items() if var.get()]
            # Reuse the universe already selected by original scanner; never modify its rows.
            symbols=list(dict.fromkeys(s for s,tf in self.app.rows if tf in tfs))[:self.maxpairs.get()]
            if symbols and tfs:
                self.busy=True
                self.status.set(f'DMI: analizando {len(symbols)} monedas × {len(tfs)} TF; escáner original independiente…')
                threading.Thread(target=self.run,args=(symbols,tfs),daemon=True).start()
        self.root.after(600,self.tick)
    def run(self,symbols,tfs):
        count=0;errors=0
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                futures=[pool.submit(evaluate,s,tf,self.mod.request,self.mod.INTERVALS) for s in symbols for tf in tfs]
                for f in as_completed(futures):
                    try:self.events.put(('row',f.result()));count+=1
                    except Exception:errors+=1
        finally:self.events.put(('done',f'DMI: {count} combinaciones actualizadas · {errors} errores · ranking experimental, sin calibración.'))
    def draw(self):
        self.tree.delete(*self.tree.get_children())
        for r in sorted(self.rows.values(),key=lambda x:x['score'],reverse=True):
            self.tree.insert('','end',values=[r[k] for k in self.COLS])
    def export(self):
        if not self.rows:messagebox.showinfo('Sin datos','Primero inicia el escáner y espera los resultados DMI.');return
        path=filedialog.asksaveasfilename(defaultextension='.csv',initialfile='ArcanaQuant_DMI_CRUCES.csv',filetypes=[('CSV','*.csv')])
        if path:
            with open(path,'w',encoding='utf-8-sig',newline='') as f:
                w=csv.DictWriter(f,fieldnames=self.COLS);w.writeheader();w.writerows(sorted(self.rows.values(),key=lambda r:r['score'],reverse=True))
            self.status.set('Exportado: '+path)
