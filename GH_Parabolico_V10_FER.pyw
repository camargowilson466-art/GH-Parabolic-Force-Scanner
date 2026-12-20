# -*- coding: utf-8 -*-
"""GH Fuerza Parabólica V10 FER - Escáner Binance Futures USD-M, solo lectura.
No abre posiciones ni envía órdenes. Python 3.10+; librería estándar.
"""
import csv, datetime as dt, json, math, queue, re, statistics, threading, time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.parse import urlencode
from live_flows import LiveFlows
from flow_tape import FlowTape
from matrix_signal import evaluate as evaluate_matrix
from ltc_training_tab import TrainingTab
from micro_tab import MicroTab
from forecast_lab import ForecastLab
from ef_tab import EFTab
from paper_market import PaperTab
from market_confirmation import MarketConfirmation

BASE='https://fapi.binance.com'
PUBLIC_ROUTES = frozenset({
    '/fapi/v1/aggTrades', '/fapi/v1/depth', '/fapi/v1/exchangeInfo',
    '/fapi/v1/klines', '/fapi/v1/ticker/24hr', '/fapi/v1/time',
})


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


PUBLIC_OPENER = build_opener(NoRedirect())
INTERVALS={'1m':60000,'3m':180000,'5m':300000,'15m':900000,'1h':3600000}

def request(path, params=None):
    if path not in PUBLIC_ROUTES:
        raise ValueError(f'Ruta fuera de la API pública de solo lectura: {path}')
    url=BASE+path+('?' + urlencode(params) if params else '')
    for attempt in range(3):
        try:
            with PUBLIC_OPENER.open(Request(url,headers={'User-Agent':'GH-Parabolico-V10-FER/1.0'},method='GET'),timeout=12) as response:
                return json.load(response)
        except Exception:
            if attempt==2: raise
            time.sleep(.4*(attempt+1))

def get_universe(count, min_quote, include_jenkins=False):
    info=request('/fapi/v1/exchangeInfo')
    valid={m['symbol'] for m in info['symbols'] if m.get('contractType')=='PERPETUAL'
           and m.get('quoteAsset')=='USDT' and m.get('status')=='TRADING' and m['symbol']!='BTCUSDT'}
    tick=request('/fapi/v1/ticker/24hr')
    ranked=sorted(((x['symbol'],float(x.get('quoteVolume') or 0)) for x in tick if x['symbol'] in valid),key=lambda x:x[1],reverse=True)
    primary=[x for x in ranked if x[1]>=min_quote][:count]
    if not include_jenkins:return primary
    # Jenkins 8.7 discovers from the 180 most traded symbols, independently
    # of the V10 minimum volume. Keep all these candidates for the 1h check.
    result={sym:vol for sym,vol in primary}
    for sym,vol in ranked[:180]:result.setdefault(sym,vol)
    return list(result.items())

SUSTAINED = 'TENDENCIA SOSTENIDA'
FER_PHASES = ('LENTA / RUIDO', 'IMPULSO', SUSTAINED, 'RÁPIDA', 'RÁPIDA EXTREMA')


def sustained_trend(closed):
    """Describe the last eight close-to-close moves against the prior ATR."""
    closes = [float(bar[4]) for bar in closed[-9:]]
    moves = [right - left for left, right in zip(closes, closes[1:])]
    net = sum(moves)
    path = sum(map(abs, moves))
    if not path or abs(net) / path < .50:
        return {}
    sign = 1 if net > 0 else -1
    if (sum(sign * move > 0 for move in moves) < 5
            or sign * sum(moves[:4]) <= 0 or sign * sum(moves[4:]) <= 0
            or max(map(abs, moves)) > .60 * path):
        return {}
    ranges = []
    for prev, bar in zip(closed[-23:-9], closed[-22:-8]):
        high, low, previous_close = float(bar[2]), float(bar[3]), float(prev[4])
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    atr = statistics.mean(ranges)
    if not atr or abs(net) < max(1.5 * atr, .0015 * closes[0]):
        return {}
    return dict(trend_side='LONG' if sign > 0 else 'SHORT',
                trend_atr=round(net / atr, 3),
                trend_move_pct=round(100 * net / closes[0], 3),
                trend_efficiency=round(abs(net) / path, 3))


def passes_rvol(row, minimum, include_trends):
    return (row['rvol'] >= minimum or bool(row.get('jenkins_force'))
            or (include_trends and bool(row.get('trend_side'))))


def tracked_signal(row):
    return (row['phase'] in ('EXPLOSIVA', 'FUERTE')
            or row['fer_phase'] in (SUSTAINED, 'RÁPIDA EXTREMA', 'RÁPIDA')
            or has_similar_score(row))


def scan_one(symbol,volume,tf):
    raw=request('/fapi/v1/klines',{'symbol':symbol,'interval':tf,'limit':160})
    if len(raw)<25: return None
    now=int(time.time()*1000); interval=INTERVALS[tf]
    closed=[x for x in raw if int(x[0])+interval<=now]
    if len(closed)<24:return None
    if now - int(closed[-1][0]) >= 2 * interval:
        return None
    recent_opens = [int(bar[0]) for bar in closed[-24:]]
    if any(end - start != interval for start, end in zip(recent_opens, recent_opens[1:])):
        return None
    # The latest fully closed candle avoids comparing an incomplete volume bar to complete bars.
    last=closed[-1]; hist=closed[-21:-1]
    close=float(last[4]); op=float(last[1]); high=float(last[2]);low=float(last[3]);v=float(last[5])
    histvol=[float(x[5]) for x in hist];avgvol=statistics.mean(histvol)
    if close<=0 or avgvol<=0:return None
    rvol=v/avgvol
    prior=float(closed[-2][4]); older=float(closed[-4][4]);
    move=(close/prior-1)*100; momentum=(close/older-1)*100
    prev_moves=[(float(b[4])/float(a[4])-1)*100 for a,b in zip(closed[-22:-2],closed[-21:-1]) if float(a[4])>0]
    sigma=statistics.pstdev(prev_moves) if len(prev_moves)>2 else 0
    z=abs(move)/(sigma+0.02)
    ranges=[(float(x[2])-float(x[3]))/float(x[4])*100 for x in hist if float(x[4])>0]
    range_pct=(high-low)/close*100
    expansion=range_pct/max(statistics.median(ranges),0.015)
    # Momentum confirmation, candle body and closing position are independent checks.
    body=abs(close-op)/max(high-low,1e-12)
    direction='LONG' if move>0 else 'SHORT' if move<0 else 'NEUTRAL'
    aligned=(momentum*move>0)
    close_location=(close-low)/max(high-low,1e-12)
    close_quality=close_location if direction=='LONG' else 1-close_location
    # FER: directional log-return speed, acceleration, path efficiency and fast volume pressure.
    # Closed candles only; each timeframe is independent.
    recent=closed[-7:]
    logs=[math.log(float(x[4])) for x in recent if float(x[4])>0]
    if len(logs)<7:return None
    returns=[(b-a)*100 for a,b in zip(logs[:-1],logs[1:])]
    direction_sign=1 if move>0 else -1 if move<0 else 0
    tf_minutes=interval/60000
    # % log per minute, measured over 1 and 3 CLOSED bars.
    velocity=returns[-1]/tf_minutes
    velocity3=sum(returns[-3:])/(3*tf_minutes)
    acceleration=(returns[-1]-returns[-2])/(tf_minutes**2)
    # Trend efficiency 0..1, rejects oscillation that produces little net progress.
    path=sum(abs(x) for x in returns[-5:])
    efficiency=max(0., direction_sign*sum(returns[-5:]))/path if path>1e-10 else 0
    # The current bar's directional flow proxy, NOT trade CVD/OFI.
    # Signed taker-buy volume imbalance is based on exchange-reported taker base volume.
    taker_buy=float(last[9])
    taker_imbalance=(2*taker_buy/v-1) if v>0 else 0
    taker_imbalance=max(-1,min(1,taker_imbalance))
    # 3-bar price pressure: sum of signed log-returns weighted by relative volume.
    recent_vols=[float(x[5]) for x in closed[-3:]]
    pressure=sum(r*min(vol/max(avgvol,1e-12),20) for r,vol in zip(returns[-3:],recent_vols))
    # Normalized directional scores. Saturation prevents one anomalous value dominating.
    speed_score=min(abs(velocity)/max(sigma/tf_minutes,0.025),3)/3
    accel_score=min(max(direction_sign*acceleration,0)/max(sigma/(tf_minutes**2),0.025),2)/2
    flow_score=max(0,direction_sign*taker_imbalance)
    pressure_score=min(max(direction_sign*pressure,0)/max(sigma*4,0.2),2)/2
    persist_score=max(0,direction_sign*velocity3)/(abs(velocity3)+0.02)
    fer=100*(.27*speed_score+.16*accel_score+.24*efficiency
             +.15*flow_score+.10*pressure_score+.08*persist_score)
    if direction_sign==0:fer=0
    # A quick signal needs BOTH velocity and directional progress.
    fast=(speed_score>=.45 and efficiency>=.60 and direction_sign*velocity3>0)
    fer_phase=('RÁPIDA EXTREMA' if fer>=75 and fast else
               'RÁPIDA' if fer>=58 and fast else
               'IMPULSO' if fer>=38 else 'LENTA / RUIDO')
    trend=sustained_trend(closed)
    if trend and fer_phase in ('IMPULSO','LENTA / RUIDO'):
        fer_phase=SUSTAINED
    # Score heuristic: a ranking, not calibrated probability. Avoid single huge-volume false positives.
    score=100*(.32*min(rvol/8,1)+.23*min(z/3,1)+.20*min(expansion/3,1)
               +.15*min(abs(move)/max(sigma*2,.1),1)+.10*(1 if aligned else 0))
    if body<.20 or close_quality<.45:score*=.82
    if not aligned:score*=.80
    if rvol>=8 and z>=1.4 and expansion>=1.2 and aligned and close_quality>=.55: phase='EXPLOSIVA'
    elif rvol>=3 and z>=1 and aligned:phase='FUERTE'
    elif rvol>=1.5 and (z>=.7 or expansion>=1.5):phase='ACTIVA'
    else:phase='VIGILAR'
    return dict(symbol=symbol,tf=tf,phase=phase,side=direction,score=round(score,2),fer=round(fer,2),fer_phase=fer_phase,velocity=round(velocity,5),
                acceleration=round(acceleration,5),efficiency=round(efficiency,3),
                taker_imbalance=round(taker_imbalance,3),
                rvol=round(rvol,2),move=round(move,3),z=round(z,2),expansion=round(expansion,2),
                body=round(body,2),close_quality=round(close_quality,2),volume=round(volume),
                price=close,candle_utc=dt.datetime.fromtimestamp(int(last[0])/1000,dt.timezone.utc).isoformat(),
                observed_utc=dt.datetime.now(dt.timezone.utc).isoformat(),
                **evaluate_matrix(closed,interval,now), **trend)

def jenkins_one(symbol):
    """Original Jenkins 8.7 ranking criterion, on its live 1h candle.

    Jenkins uses a live/incomplete last bar and 6 prior bars, unlike FER's
    closed-candle 20-bar RVOL. This score is not a probability.
    """
    raw=request('/fapi/v1/klines',{'symbol':symbol,'interval':'1h','limit':10})
    if len(raw)<=7:return None
    current=float(raw[-1][5]);mean=statistics.mean(float(x[5]) for x in raw[-7:-1])
    if mean<=0:return None
    force=current/mean
    if force<=1.10:return None
    price=float(raw[-1][4]);span=float(raw[-2][2])-float(raw[-2][3])
    if price<=0:return None
    return {'jenkins_force':round(force,3),'jenkins_score':round(force*span/price,7),
            'jenkins_side':'LONG' if float(raw[-1][4])>float(raw[-3][4]) else 'SHORT'}


SIMILAR_INTERVALS = ('3m', '5m')


def has_similar_score(row):
    return (row.get('tf') in SIMILAR_INTERVALS
            and row.get('trend_side') in ('LONG', 'SHORT')
            and bool(row.get('trend_atr')))


def stale_similar(row):
    return row.get('data_status', '').startswith('SIN ACTUALIZAR')


def similar_candidates(rows, side):
    eligible = (row for row in rows if has_similar_score(row)
                and (side == 'AMBOS' or row['trend_side'] == side))
    return sorted(eligible, key=lambda row: (
        stale_similar(row), -abs(row['trend_atr']), row['symbol'], row['tf']))


MATRIX_COLUMNS=('matrix_action','matrix_score','matrix_position','matrix_macd','matrix_dmi','matrix_volume','matrix_lrc')
MATRIX_LABELS=('SEÑAL MATRIZ','S MATRIZ','POSICIÓN MODELO','X MACD','X DMI','X VOLUMEN','X LRC')

def display_values(r):
    """Exact one-to-one mapping to App.COLS; never shift FER metrics."""
    return (r['symbol'],r['tf'],r['phase'],r['side'],f"{r['score']:.1f}",
            f"{r['fer']:.1f}",r['fer_phase'],f"{r['velocity']:+.5f}",
            f"{r['acceleration']:+.5f}",f"{r['efficiency']:.3f}",
            f"{r['taker_imbalance']:+.3f}",f"{r['rvol']:.2f}",
            f"{r['move']:+.3f}",f"{r['z']:.2f}",f"{r['expansion']:.2f}",
            f"{r['volume']:,.0f}",f"{r['price']:.9g}",r['observed_utc'][11:19],
            f"{r.get('jenkins_force',0):.2f}" if r.get('jenkins_force') else '—',
            r.get('origin','FER'),r.get('data_status','NUEVA VELA'),r.get('candle_utc','')[11:19]) + (
            'DATO VENCIDO' if r.get('data_status','').startswith('SIN ACTUALIZAR') else
            r.get('matrix_action','SIN DATOS')+(' *' if r.get('data_status')=='SIN NUEVA VELA' else ''),
            f"{r['matrix_score']:+.3f}" if 'matrix_score' in r else '—',
            r.get('matrix_position','—'),
            *(f"{r[col]:+.3f}" if col in r else '—' for col in MATRIX_COLUMNS[3:]),
            r.get('trend_side','—'),
            f"{r['trend_atr']:+.2f}" if 'trend_atr' in r else '—')


class App:
    COLS=('symbol','tf','phase','side','score','fer','fer_phase','velocity','acceleration','efficiency','taker_imbalance','rvol','move','z','expansion','volume','price','observed_utc','jenkins_force','origin','data_status','candle_time')+MATRIX_COLUMNS+('trend_side','trend_atr')
    LABELS=('MONEDA','TF','FASE','DIRECCIÓN','FUERZA /100','FER /100','CLASIFICACIÓN FER','VEL. %/min','ACEL. %/min²','EFIC. 0–1','TAKER IMB.','RVOL ×','CAMBIO %','Z MOV.','EXPANSIÓN ×','VOL. 24H USDT','PRECIO','ACTUALIZADO UTC','JENKINS 1H ×','ORIGEN','VIGENCIA DEL DATO','VELA UTC')+MATRIX_LABELS+('DIRECCIÓN TENDENCIA','TENDENCIA × ATR')
    def __init__(self,root):
        self.root=root;root.title('GH Fuerza Parabólica V10.6 · Laboratorio libre + cinta bursátil');root.geometry('1180x760')
        self.q=queue.Queue();self.running=False;self.rows={};self.errors=0;self.diagnostics={};self.jenkins={}
        self.tracked_symbols={}  # Símbolos con fuerza/rapidez detectadas; se reevalúan cada ciclo.
        self.loss_cycles={}
        # Los módulos del escáner original no cambian; el estudio es exclusivamente visual.
        self.research_popups={}
        self.sort_column=None;self.sort_reverse=True
        self.flow_monitor=LiveFlows(lambda k,d:self.q.put((k,d)))
        self.live_trades=[];self.flow_ws_status='DETENIDO';self.last_flow_render=0
        self.stagger_stats={'round':0,'inflight':0,'completed':0};self.scan_thread=None
        self.scan_mode=tk.StringVar(value='ESCALONADO 2s')
        style=ttk.Style(root)
        try:style.theme_use('clam')
        except:pass
        # Barra superior fija: los botones críticos nunca compiten con filtros.
        root.minsize(760, 480)
        head=ttk.Frame(root,padding=(10,7));head.pack(fill='x')
        monitor=ttk.LabelFrame(head,text='GRANDES FLUJOS EN VIVO · BUY / SELL (aggTrades)',padding=(7,4))
        monitor.pack(side='right',fill='x',padx=(10,0))
        self.ws_state_var=tk.StringVar(value='WS: detenido')
        self.whale_var=tk.StringVar(value='La cinta guarda los eventos. Pasa el ratón para detenerla.')
        ttk.Label(monitor,textvariable=self.ws_state_var,font=('Segoe UI',8)).pack(anchor='w')
        ttk.Label(monitor,textvariable=self.whale_var,justify='left',font=('Segoe UI',8),width=53).pack(anchor='w')
        ttk.Label(head,text='GH FUERZA PARABÓLICA V10.6 · FER + JENKINS',font=('Segoe UI',14,'bold')).pack(anchor='w')
        ttk.Label(head,text='Binance USD-M Futures · solo análisis · una fila por moneda y temporalidad').pack(anchor='w')
        tape_frame=ttk.Frame(root,padding=(10,0,10,3));tape_frame.pack(fill='x')
        self.flow_tape=FlowTape(tape_frame,on_research=self.open_research)
        self.flow_tape.pack(fill='x')
        actions=ttk.Frame(root,padding=(10,5));actions.pack(fill='x')
        self.start_button=ttk.Button(actions,text='▶ INICIAR ESCANEO',command=self.start)
        self.start_button.pack(side='left',padx=(0,6))
        self.stop_button=ttk.Button(actions,text='■ DETENER',command=self.stop)
        self.stop_button.pack(side='left',padx=(0,6))
        ttk.Button(actions,text='APLICAR FILTROS',command=self.draw).pack(side='left',padx=(0,6))
        ttk.Button(actions,text='EXPORTAR CSV',command=self.export).pack(side='left',padx=(0,6))
        self.run_state=tk.StringVar(value='● DETENIDO')
        ttk.Label(actions,textvariable=self.run_state,font=('Segoe UI',10,'bold')).pack(side='right',padx=8)

        self.pairs=tk.IntVar(value=200);self.refresh=tk.IntVar(value=90);self.minvolume=tk.StringVar(value='1000000')
        self.include_low_rvol_trends=tk.BooleanVar(value=True)
        self.minrvol=tk.StringVar(value='1.0');self.include_jenkins=tk.BooleanVar(value=True);self.symbol_query=tk.StringVar();self.manual_tf=tk.StringVar(value='5m');self.filter=tk.StringVar(value='TODAS');self.ferfilter=tk.StringVar(value='TODAS');self.order=tk.StringVar(value='FER')
        # Filtros en tres filas: no se cortan los botones con escalado de Windows.
        filters=ttk.LabelFrame(root,text='Configuración del escáner',padding=(8,5));filters.pack(fill='x',padx=10,pady=(2,3))
        f1=ttk.Frame(filters);f1.pack(fill='x',pady=2)
        f2=ttk.Frame(filters);f2.pack(fill='x',pady=2)
        f3=ttk.Frame(filters);f3.pack(fill='x',pady=2)
        def choice(parent,label,var,values,width):
            ttk.Label(parent,text=label).pack(side='left',padx=(8,3))
            ttk.Combobox(parent,textvariable=var,values=values,width=width,state='readonly').pack(side='left',padx=(0,5))
        choice(f1,'Pares',self.pairs,[50,100,200,300,400],5)
        choice(f1,'Universo (s)',self.refresh,[30,60,90,120,180],5)
        choice(f1,'Motor',self.scan_mode,['ESCALONADO 2s','CLÁSICO (CICLOS)'],21)
        ttk.Label(f1,text='Vol. 24h mínimo USDT').pack(side='left',padx=(8,3))
        ttk.Entry(f1,textvariable=self.minvolume,width=12).pack(side='left',padx=(0,5))
        ttk.Label(f1,text='RVOL mínimo').pack(side='left',padx=(8,3))
        ttk.Entry(f1,textvariable=self.minrvol,width=7).pack(side='left')
        choice(f2,'Mostrar',self.filter,['TODAS','EXPLOSIVA','FUERTE','ACTIVA','VIGILAR'],12)
        choice(f2,'FER',self.ferfilter,['TODAS', *reversed(FER_PHASES)],22)
        choice(f2,'Orden',self.order,['FER','FUERZA V9','VELOCIDAD','TENDENCIA'],11)
        ttk.Checkbutton(f2,text='Incluir Jenkins',variable=self.include_jenkins).pack(side='left',padx=9)
        ttk.Checkbutton(f3,text='Mostrar tendencias con RVOL bajo',variable=self.include_low_rvol_trends,command=self.draw).pack(side='right',padx=8)
        ttk.Label(f3,text='Temporalidades:').pack(side='left',padx=(8,4))
        self.tfs={}
        for tf in INTERVALS:
            v=tk.BooleanVar(value=True)
            self.tfs[tf]=v
            ttk.Checkbutton(f3,text=tf,variable=v).pack(side='left',padx=4)
        diag=ttk.Frame(root,padding=(10,3));diag.pack(fill='x')
        # CONSULTA LIBRE: abrir el mismo Laboratorio aunque la moneda NO esté en la lista,
        # aunque no cumpla los filtros y aunque el escáner esté detenido.
        # Reutiliza el símbolo de DIAGNÓSTICO, conservando su botón original.
        ttk.Label(diag,text='INVESTIGAR MONEDA (libre):',font=('Segoe UI',9,'bold')).pack(side='left')
        self.manual_entry=ttk.Entry(diag,textvariable=self.symbol_query,width=16)
        self.manual_entry.pack(side='left',padx=6)
        self.manual_entry.bind('<Return>',self.open_manual_research)
        ttk.Label(diag,text='Gráfico:').pack(side='left',padx=(5,3))
        self.manual_tf_selector=ttk.Combobox(diag,textvariable=self.manual_tf,
            values=('1m','5m','15m','1h','1w'),width=6,state='readonly')
        self.manual_tf_selector.pack(side='left',padx=(0,8))
        ttk.Button(diag,text='🔍 ANALIZAR MONEDA',command=self.open_manual_research).pack(side='left',padx=(0,8))
        ttk.Button(diag,text='¿POR QUÉ NO APARECE?',command=self.diagnose).pack(side='left',padx=4)
        ttk.Label(diag,text='Sin escanear · ejemplo: ATOMUSDT',foreground='#365377').pack(side='left',padx=(12,0))
        self.status=tk.StringVar(value='Detenido · Pulsa INICIAR para consultar Binance.')
        ttk.Label(root,textvariable=self.status,padding=(12,7)).pack(anchor='w')
        tabs=ttk.Notebook(root);tabs.pack(fill='both',expand=True,padx=8,pady=4)
        original_tab=ttk.Frame(tabs);tabs.add(original_tab,text='ESCÁNER ORIGINAL · FER + JENKINS')
        frame=ttk.Frame(original_tab,padding=(10,4));frame.pack(fill='both',expand=True)
        self.tree=ttk.Treeview(frame,columns=self.COLS,show='headings')
        widths=[110,55,110,75,90,85,175,105,115,100,100,75,90,75,95,130,100,120,100,110,165,90,145,85,145,78,78,90,78,150,135]
        for col,label,width in zip(self.COLS,self.LABELS,widths):
            self.tree.heading(col,text=label,command=lambda c=col:self.sort(c))
            self.tree.column(col,width=width,anchor='w' if col in ('symbol','phase','side','observed_utc') else 'e')
        self.tree.configure(displaycolumns=self.COLS[:2]+MATRIX_COLUMNS[:3]+self.COLS[-2:]+self.COLS[2:-9]+MATRIX_COLUMNS[3:])
        self.tree.tag_configure('EXPLOSIVA',background='#b9f1d7')
        self.tree.tag_configure('FUERTE',background='#dceee6')
        self.tree.tag_configure('ACTIVA',background='#e8eef6')
        self.tree.tag_configure('STALE',background='#f2e1e1')
        self.tree.tag_configure('REPEAT',background='#f3f0e4')
        sb=ttk.Scrollbar(frame,orient='vertical',command=self.tree.yview)
        hb=ttk.Scrollbar(frame,orient='horizontal',command=self.tree.xview)
        self.tree.configure(yscrollcommand=sb.set,xscrollcommand=hb.set)
        frame.columnconfigure(0,weight=1);frame.rowconfigure(0,weight=1)
        self.tree.grid(row=0,column=0,sticky='nsew')
        sb.grid(row=0,column=1,sticky='ns')
        hb.grid(row=1,column=0,sticky='ew')
        self.tree.bind('<ButtonRelease-1>',self.on_symbol_click,add='+')
        self.build_similar_tab(tabs)
        self.micro = MicroTab(tabs, request, self.live_book_candidates, extra_horizons=(10000,15000,30000,60000,120000,180000,300000))
        self.micro.confirmation = MarketConfirmation()
        self.micro.lab = ForecastLab(tabs, lambda: self.micro.symbol)
        self.micro.paper = PaperTab(tabs, self.micro)
        self.micro.ef = EFTab(tabs,self.micro,request)
        self.training = TrainingTab(tabs, request, self.training_candidates, sustained_trend)
        self.order.trace_add('write',lambda *_:self.reset_column_sort())
        ttk.Label(original_tab,text='Haz clic en MONEDA para investigar las velas, flujos y patrones dibujados. '
                  'También puedes abrir cualquier símbolo en INVESTIGAR MONEDA, sin que aparezca en esta tabla. '
                  'Pulsa un ENCABEZADO para ordenar. MATRIZ: posición simulada; * vela ya leída.',padding=(10,4)).pack(anchor='w')
        ttk.Label(root,text='FER = velocidad + aceleración + eficiencia + presión taker (proxy). Solo velas cerradas. Tendencia: 8 variaciones de cierre. Clasificación descriptiva.',padding=(12,7)).pack(anchor='w')
        root.after(100,self.poll)
        root.protocol('WM_DELETE_WINDOW',self._on_close)
    def build_similar_tab(self, tabs):
        tab = ttk.Frame(tabs, padding=(10, 6))
        tabs.add(tab, text='SIMILARES A LTC')
        controls = ttk.Frame(tab)
        controls.pack(fill='x', pady=(0, 6))
        ttk.Label(controls, text='Dirección').pack(side='left')
        self.similar_side = tk.StringVar(value='AMBOS')
        side = ttk.Combobox(controls, textvariable=self.similar_side,
                            values=('AMBOS','LONG','SHORT'), state='readonly', width=8)
        side.pack(side='left', padx=8)
        side.bind('<<ComboboxSelected>>', lambda _: self.draw_similar())
        self.similar_status = tk.StringVar()
        ttk.Label(controls, textvariable=self.similar_status).pack(side='left')
        frame = ttk.Frame(tab)
        frame.pack(fill='both', expand=True)
        columns = (
            ('rank','PUESTO',65), ('symbol','MONEDA',110), ('tf','TF',50), ('side','TENDENCIA',90),
            ('move','CAMBIO 8 VELAS',110), ('atr','AVANCE / ATR',105),
            ('eff','EFICIENCIA 0–1',105), ('rvol','RVOL ×',75),
            ('price','PRECIO',110), ('close','CIERRE UTC',90), ('status','VIGENCIA',125),
        )
        self.similar_tree = ttk.Treeview(frame, columns=[key for key, _, _ in columns],
                                         show='headings', selectmode='browse')
        for key, title, width in columns:
            self.similar_tree.heading(key, text=title)
            self.similar_tree.column(key, width=width, minwidth=width, anchor='center')
        vertical = ttk.Scrollbar(frame, orient='vertical', command=self.similar_tree.yview)
        horizontal = ttk.Scrollbar(frame, orient='horizontal', command=self.similar_tree.xview)
        self.similar_tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.similar_tree.grid(row=0, column=0, sticky='nsew')
        vertical.grid(row=0, column=1, sticky='ns')
        horizontal.grid(row=1, column=0, sticky='ew')
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.similar_tree.tag_configure('STALE', background='#f2e1e1')
        self.similar_tree.bind('<Double-1>', self.open_similar)
        self.similar_tree.bind('<Return>', self.open_similar)
        ttk.Label(tab, text='Doble clic o Intro para abrir el laboratorio de un candidato vigente. '
                  'Los datos sin actualizar quedan al final con su último puntaje.').pack(anchor='w', pady=(6, 0))
        self.draw_similar()

    def draw_similar(self):
        candidates = similar_candidates(self.rows.values(), self.similar_side.get())
        visible = set()
        stale_count = 0
        for index, row in enumerate(candidates):
            tf = row['tf']
            iid = row['symbol'] + '|' + tf
            visible.add(iid)
            closed_at = dt.datetime.fromisoformat(row['candle_utc']) + dt.timedelta(milliseconds=INTERVALS[tf])
            stale = stale_similar(row)
            stale_count += stale
            values = ('—' if stale else index+1, row['symbol'], tf, row['trend_side'], f"{row['trend_move_pct']:+.2f}%",
                      f"{row['trend_atr']:+.2f}", f"{row['trend_efficiency']:.2f}",
                      f"{row['rvol']:.2f}", f"{row['price']:.9g}", closed_at.strftime('%H:%M:%S'),
                      row.get('data_status','NUEVA VELA'))
            tags = ('STALE',) if stale else ()
            if self.similar_tree.exists(iid):
                self.similar_tree.item(iid, values=values, tags=tags)
            else:
                self.similar_tree.insert('', 'end', iid=iid, values=values, tags=tags)
            self.similar_tree.move(iid, '', index)
        for iid in self.similar_tree.get_children():
            if iid not in visible:
                self.similar_tree.delete(iid)
        self.similar_status.set(f'{len(candidates)-stale_count} vigentes · {stale_count} sin actualizar')

    def open_similar(self, event):
        tree = self.similar_tree
        if event.keysym == 'Return':
            selected = tree.selection()
            iid = selected[0] if selected else ''
        else:
            iid = tree.identify_row(event.y)
        if not iid:
            return
        symbol, tf = iid.split('|')
        row = self.rows.get((symbol,tf))
        if row is None or stale_similar(row) or not similar_candidates((row,), self.similar_side.get()):
            return
        previous = self.research_popups.get(symbol)
        self.open_research(symbol, tf, row['trend_side'])
        if previous and previous.alive and previous.chart_tf.get() != tf:
            previous.chart_tf.set(tf)
            previous.refresh_chart()

    def live_book_candidates(self):
        if not self.running:
            return []
        return [self.similar_tree.set(iid,'symbol') for iid in self.similar_tree.get_children()
                if self.similar_tree.set(iid,'rank') != '—']

    def training_candidates(self):
        if not self.running:
            return []
        return [row for row in similar_candidates(self.rows.values(),'AMBOS') if not stale_similar(row)]

    def _on_close(self):
        self.micro.confirmation.close()
        self.micro.close()
        self.micro.lab.close()
        self.micro.paper.close()
        self.micro.ef.close()
        self.training.close()
        self.running=False
        self.flow_monitor.stop()
        self.flow_tape.close()
        for popup in list(self.research_popups.values()):
            try:popup.close()
            except Exception:pass
        try:self.root.destroy()
        except tk.TclError:pass

    def start(self):
        if self.running:return
        if self.scan_thread is not None and self.scan_thread.is_alive():
            self.status.set('Motor anterior aún deteniéndose; vuelve a iniciar cuando termine.')
            return
        try:
            vol=float(self.minvolume.get());minrv=float(self.minrvol.get())
            if not all(math.isfinite(x) and x>=0 for x in (vol,minrv)):raise ValueError()
            tfs=[x for x,v in self.tfs.items() if v.get()]
            if not tfs:raise ValueError('Selecciona al menos una temporalidad')
        except Exception:messagebox.showerror('Configuración','Comprueba el volumen mínimo, RVOL y temporalidades');return
        self.running=True;self.run_state.set('● ESCANEANDO');self.rows={};self.tracked_symbols={};self.loss_cycles={};self.errors=0;self.diagnostics={};self.jenkins={};self.draw()
        # Conservar el historial al reiniciar el escáner; no borrar la cinta.
        self.flow_monitor.start()
        target=self.worker_continuous if self.scan_mode.get()=='ESCALONADO 2s' else self.worker
        self.scan_thread=threading.Thread(target=target,args=(vol,tfs),daemon=True)
        self.scan_thread.start()
        self.training.auto_start()
    def stop(self):
        self.running=False
        self.flow_monitor.stop()
        self.run_state.set('● DETENIENDO')
        self.status.set('Deteniendo al terminar solicitudes en curso…')
    def worker(self,vol,tfs):
        try:
            while self.running:
                use_j=self.include_jenkins.get()
                symbols=get_universe(self.pairs.get(),vol,include_jenkins=use_j)
                base_set={s for s,_ in get_universe(self.pairs.get(),vol)}
                self.q.put(('universe',(symbols,base_set)))
                j_found={}
                if use_j:
                    # Jenkins evaluates the same 1h live-candle formula as 8.7.
                    with ThreadPoolExecutor(max_workers=5) as pool:
                        jf={pool.submit(jenkins_one,s):s for s,_ in symbols}
                        for f in as_completed(jf):
                            if not self.running:break
                            symbol=jf[f]
                            try:
                                val=f.result()
                                if val:j_found[symbol]=val
                            except Exception as exc:
                                self.q.put(('error',(symbol,'1h Jenkins',str(exc))))
                self.q.put(('jenkins',j_found))
                # Candidates from Jenkins are evaluated by FER independently of
                # 24h minimum volume; a failed FER check does not hide Jenkins.
                targets=[(s,v) for s,v in symbols if s in base_set or s in j_found]
                # Añadir símbolos previamente detectados que el ranking de 24h dejó fuera.
                # No altera get_universe, scan_one, FER, Jenkins ni ningún umbral.
                target_names={s for s,_ in targets}
                for old_symbol,old_volume in list(self.tracked_symbols.items()):
                    if old_symbol not in target_names:
                        targets.append((old_symbol,old_volume))
                        target_names.add(old_symbol)
                total=len(targets)*len(tfs);done=0;successful=set();failed=set()
                self.q.put(('status',f'FER: {len(targets)} pares × {len(tfs)} TF; Jenkins activos: {len(j_found)}'))
                with ThreadPoolExecutor(max_workers=5) as pool:
                    futures={pool.submit(scan_one,s,v,tf):(s,tf) for s,v in targets for tf in tfs}
                    for fut in as_completed(futures):
                        if not self.running:break
                        done+=1;s,tf=futures[fut]
                        try:
                            item=fut.result()
                            if item:
                                item.update(j_found.get(s,{}))
                                item['origin']='FER + JENKINS' if s in j_found else 'FER'
                                successful.add((s,tf));self.q.put(('row',item))
                            else:
                                failed.add((s,tf));self.q.put(('rejected',(s,tf,'Sin velas suficientes o volumen histórico nulo')))
                        except Exception as exc:
                            self.errors+=1;failed.add((s,tf))
                            self.q.put(('error',(s,tf,str(exc))))
                        if done%20==0:self.q.put(('status',f'Procesadas {done}/{total} · errores de red {self.errors}'))
                if not self.running:break
                self.q.put(('cycle_complete',(successful,failed)))
                # PRE-PUMP eliminado a petición del usuario; sin solicitudes REST adicionales.
                self.q.put(('status',f'Ciclo completo: {done}/{total}; Jenkins: {len(j_found)} · próximo en {self.refresh.get()} s'))
                for _ in range(self.refresh.get()*2):
                    if not self.running:break
                    time.sleep(.5)
        except Exception as exc:self.q.put(('status','Error general: '+str(exc)))
        finally:
            self.flow_monitor.stop()
            self.running=False
            self.q.put(('finished',None))
    def worker_continuous(self,vol,tfs):
        """Tandas cada 2s; cola acotada y sin peticiones repetidas simultáneas.

        Reutiliza EXACTAMENTE scan_one/get_universe/jenkins_one del bot original.
        No son 200 ciclos enteros cada 2s: eso excedería límites de Binance.
        """
        from collections import deque
        self.q.put(('status','Motor escalonado: arranque de rondas cada 2s, actualizaciones incrementales.'))
        active={};last_run={};pending=deque();last_universe=0.;j_found={};j_jobs={}
        successful=set();failed=set();seen=set();total_completed=0;round_number=0
        try:
            with ThreadPoolExecutor(max_workers=5,thread_name_prefix='GH-FER') as pool, \
                 ThreadPoolExecutor(max_workers=2,thread_name_prefix='GH-Jenkins') as jp:
                next_dispatch=time.monotonic()
                while self.running:
                    clock=time.monotonic()
                    if not pending and not active and clock-last_universe<3:
                        time.sleep(.05)
                    if not last_universe or (clock-last_universe>=max(30,self.refresh.get()) and not pending and not active):
                        try:
                            use_j=self.include_jenkins.get()
                            symbols=get_universe(self.pairs.get(),vol,include_jenkins=use_j)
                            base_set={sym for sym,_ in get_universe(self.pairs.get(),vol)} if use_j else {sym for sym,_ in symbols}
                            self.q.put(('universe',(symbols,base_set)))
                            names={sym for sym,v in symbols}
                            for sym,previous_volume in list(self.tracked_symbols.items()):
                                if sym not in names:symbols.append((sym,previous_volume));names.add(sym)
                            pairs=[(sym,volume,tf) for sym,volume in symbols for tf in tfs]
                            # Dar prioridad a lo ya detectado, sin excluir símbolos nuevos.
                            tracked=set(self.tracked_symbols)
                            pairs.sort(key=lambda x:(x[0] not in tracked,-x[1],x[0],x[2]))
                            pending=deque(pairs)
                            last_universe=clock
                            # Se analizan Jenkins asíncronamente sin bloquear FER.
                            if use_j and not j_jobs:
                                j_found = {sym: row for sym, row in j_found.items() if sym in names}
                                self.q.put(('jenkins',dict(j_found)))
                                j_jobs={jp.submit(jenkins_one,sym):sym for sym,_ in symbols}
                            elif not use_j:
                                for future in j_jobs:
                                    future.cancel()
                                j_jobs.clear()
                                j_found.clear()
                                self.q.put(('jenkins',{}))
                            self.flow_monitor.set_symbols(list(tracked)+[sym for sym,_ in symbols])
                            self.q.put(('status',f'Universo actualizado: {len(symbols)} monedas × {len(tfs)} TF; despachos cada 2s.'))
                            seen=set();successful=set();failed=set()
                        except Exception as exc:
                            self.q.put(('status','Error actualizando universo: '+str(exc)[:170]+' · reintento'))
                            last_universe=clock- max(10,self.refresh.get()-12)
                    j_dirty=False
                    for future,sym in list(j_jobs.items()):
                        if not future.done():continue
                        j_jobs.pop(future,None)
                        try:
                            row=future.result()
                            if row:
                                j_found[sym]=row
                            else:
                                j_found.pop(sym,None)
                        except Exception as exc:
                            j_found.pop(sym,None)
                            self.q.put(('error',(sym,'1h Jenkins',str(exc))))
                        j_dirty=True
                    if j_dirty:self.q.put(('jenkins',dict(j_found)))
                    j_found_for_rows=j_found
                    # Entregar filas EN CUANTO termina cada evaluación, antes del resto de monedas.
                    for future,key in list(active.items()):
                        if not future.done():continue
                        active.pop(future,None)
                        sym,tf=key;seen.add(key);total_completed+=1
                        try:
                            item=future.result()
                            if item:
                                item.update(j_found_for_rows.get(sym,{}))
                                item['origin']='FER + JENKINS' if sym in j_found_for_rows else 'FER'
                                successful.add(key);self.q.put(('row',item))
                            else:
                                failed.add(key);self.q.put(('rejected',(sym,tf,'No devuelve velas cerradas suficientes')))
                        except Exception as exc:
                            self.errors+=1;failed.add(key)
                            self.q.put(('error',(sym,tf,str(exc))))
                    if clock>=next_dispatch:
                        round_number+=1
                        # Tandas pequeñas -> en vuelo máximo 12, ejecutores reales 5.
                        capacity=max(0,12-len(active));budget=min(10,capacity)
                        busy=set(active.values());dispatched=0
                        for _ in range(len(pending)):
                            if dispatched>=budget:break
                            sym,volume,tf=pending.popleft();key=(sym,tf)
                            if key in busy:
                                pending.append((sym,volume,tf));continue
                            # Datos closed-candle: un mismo TF no mejora por consultar
                            # en milisegundos. El flujo WebSocket sí se actualiza en vivo.
                            min_gap={'1m':18,'3m':35,'5m':45,'15m':75,'1h':95}.get(tf,60)
                            if clock-last_run.get(key,-1e15)<min_gap:
                                pending.append((sym,volume,tf));continue
                            active[pool.submit(scan_one,sym,volume,tf)]=key
                            busy.add(key);last_run[key]=clock;dispatched+=1
                        self.q.put(('stagger_stats',{'round':round_number,'inflight':len(active),'completed':total_completed}))
                        # Conservar filas de la ronda anterior sin borrar la tabla.
                        next_dispatch=clock+2.
                    if clock-getattr(self,'_last_stagger_status',0)>10:
                        self._last_stagger_status=clock
                        self.q.put(('status',f'Escaneo continuo: ronda {round_number}, {len(active)} evaluaciones en curso, {total_completed} completadas.'))
                    # Cuando todo el universo tuvo ocasión de evaluarse, se aplica la
                    # misma política original de dos ciclos para seguimiento persistente.
                    if not pending and not active and seen:
                        self.q.put(('cycle_complete',(successful,failed)))
                        # Evitar espera por el ciclo entero: recorrer de nuevo con
                        # ventanas de vigencia por TF, nunca lanzar peticiones infinitas.
                        last_universe=0.
                        seen=set();successful=set();failed=set()
                    time.sleep(.14)
        except Exception as exc:self.q.put(('status','Error del motor escalonado: '+str(exc)[:230]))
        finally:
            for f in list(active)+list(j_jobs):
                try:f.cancel()
                except Exception:pass
            self.running=False;self.flow_monitor.stop();self.q.put(('finished',None))

    def poll(self):
        changed=False
        try:
            while True:
                kind,data=self.q.get_nowait()
                if kind=='row':
                    key=(data['symbol'],data['tf'])
                    previous=self.rows.get(key)
                    data['data_status']=('SIN NUEVA VELA' if previous and previous.get('candle_utc')==data['candle_utc'] else 'NUEVA VELA')
                    self.rows[key]=data
                    # La selección de seguimiento utiliza SOLO las clasificaciones ya existentes.
                    if tracked_signal(data):
                        self.tracked_symbols[data['symbol']]=data['volume']
                    changed=True
                elif kind=='cycle_complete':
                    successful,failed=data
                    for key in failed:
                        if key in self.rows:self.rows[key]['data_status']='SIN ACTUALIZAR / ERROR'
                    # Retirar del seguimiento SOLO tras dos ciclos con datos válidos
                    # sin clasificación fuerte/rápida en ninguna TF evaluada.
                    seen_symbols={sym for sym,tf in successful}
                    retry_similar={key[0] for key in failed if has_similar_score(self.rows.get(key,{}))}
                    for sym in list(self.tracked_symbols):
                        if sym not in seen_symbols or sym in retry_similar:continue
                        latest=[r for (s,tf),r in self.rows.items() if s==sym and (s,tf) in successful]
                        active=any(tracked_signal(r) for r in latest)
                        if active:self.loss_cycles[sym]=0
                        elif latest:
                            self.loss_cycles[sym]=self.loss_cycles.get(sym,0)+1
                            if self.loss_cycles[sym]>=2:
                                self.tracked_symbols.pop(sym,None)
                                self.loss_cycles.pop(sym,None)
                    changed=True
                elif kind=='universe':
                    symbols,base=data
                    self.diagnostics={s:('En universo FER' if s in base else 'Solo universo Jenkins') for s,_ in symbols}
                    self.flow_monitor.set_symbols([s for s in self.tracked_symbols]+[s for s,_ in symbols])
                elif kind=='stagger_stats':
                    self.stagger_stats=data
                elif kind=='flow_status':
                    self.flow_ws_status=data
                    self.ws_state_var.set('WS: '+data[:60])
                elif kind=='flow_event':
                    # Historial cronológico completo de los eventos recibidos en esta sesión.
                    # La cinta avanza lentamente, mientras que el WebSocket no se pausa.
                    self.flow_tape.add_event(data)
                    self.render_live_flows()
                elif kind=='jenkins':
                    self.jenkins=data
                    for (symbol, _), row in self.rows.items():
                        for field in ('jenkins_force','jenkins_score','jenkins_side'):
                            row.pop(field,None)
                        row.update(data.get(symbol,{}))
                        row['origin']='FER + JENKINS' if symbol in data else 'FER'
                    changed=True
                elif kind in ('rejected','error'):
                    symbol, tf, reason=data
                    self.diagnostics[symbol]=f'{tf}: {reason[:100]}' if kind=='rejected' else f'Error {tf}: {reason[:100]}'
                    row=self.rows.get((symbol,tf))
                    if row is not None:
                        row['data_status']='SIN ACTUALIZAR / ERROR'
                        changed=True
                elif kind=='status':self.status.set(data)
                elif kind=='finished':
                    self.run_state.set('● DETENIDO')
                    self.status.set(self.status.get()+' · DETENIDO')
        except queue.Empty:pass
        now=dt.datetime.now(dt.timezone.utc)
        for row in self.rows.values():
            if row['data_status'].startswith('SIN ACTUALIZAR'):
                continue
            candle=dt.datetime.fromisoformat(row['candle_utc'])
            if (now-candle).total_seconds()*1000>=2*INTERVALS[row['tf']]:
                row['data_status']='SIN ACTUALIZAR / VELA VENCIDA'
                changed=True
        if changed:self.draw()
        self.root.after(150,self.poll)
    def render_live_flows(self):
        # Compatibilidad con la V10.4: no hacer parpadear los últimos tres flujos.
        self.whale_var.set('Eventos: '+str(len(self.flow_tape.history))+' · consulta HISTORIAL para estudiar cada uno')

    def draw(self):
        # Actualización incremental: conserva las filas en pantalla entre ciclos.
        # La identidad es (símbolo, temporalidad), nunca solamente el símbolo.
        try:minrv=float(self.minrvol.get())
        except ValueError:minrv=0
        phase=self.filter.get()
        selected=[r for r in self.rows.values() if passes_rvol(r,minrv,self.include_low_rvol_trends.get()) and (phase=='TODAS' or r['phase']==phase)
                  and (self.ferfilter.get()=='TODAS' or r['fer_phase']==self.ferfilter.get())]
        order=self.order.get()
        if self.sort_column:
            selected.sort(key=lambda r:(self._sort_value(r,self.sort_column),r['fer'],r['rvol']),reverse=self.sort_reverse)
        elif order=='TENDENCIA':
            selected.sort(key=lambda r:(not r.get('data_status','').startswith('SIN ACTUALIZAR'), abs(r.get('trend_atr',0)),r['fer']),reverse=True)
        else:
            selected.sort(key=lambda r:(abs(r['velocity']) if order=='VELOCIDAD' else r['score'] if order=='FUERZA V9' else r['fer'],r['rvol']),reverse=True)
        visible=set()
        for position,r in enumerate(selected):
            iid=r['symbol']+'|'+r['tf']
            visible.add(iid)
            values=display_values(r)
            if self.tree.exists(iid):
                self.tree.item(iid,values=values,tags=(('STALE' if r.get('data_status','').startswith('SIN ACTUALIZAR') else 'REPEAT' if r.get('data_status')=='SIN NUEVA VELA' else r['phase']),))
                self.tree.move(iid,'',position)
            else:
                self.tree.insert('','end',iid=iid,values=values,tags=(('STALE' if r.get('data_status','').startswith('SIN ACTUALIZAR') else 'REPEAT' if r.get('data_status')=='SIN NUEVA VELA' else r['phase']),))
                self.tree.move(iid,'',position)
        # Solo se ocultan filas que dejan de cumplir los filtros de VISUALIZACIÓN.
        # Sus resultados no se borran de self.rows y reaparecen al cambiar filtros.
        for iid in self.tree.get_children():
            if iid not in visible:self.tree.delete(iid)
        self.draw_similar()

    def diagnose(self):
        symbol=self.symbol_query.get().strip().upper().replace('/','').replace(':','')
        if not symbol:return
        if not symbol.endswith('USDT'):symbol+='USDT'
        records=[r for r in self.rows.values() if r['symbol']==symbol]
        if records:
            parts=[]
            for r in records:
                why=[]
                try:
                    if not passes_rvol(r,float(self.minrvol.get()),self.include_low_rvol_trends.get()):why.append('RVOL bajo')
                except ValueError:pass
                if self.filter.get()!='TODAS' and r['phase']!=self.filter.get():why.append('filtro de fase')
                if self.ferfilter.get()!='TODAS' and r['fer_phase']!=self.ferfilter.get():why.append('filtro FER')
                parts.append(f"{r['tf']}: " + (', '.join(why) if why else 'VISIBLE'))
            msg='\n'.join(parts)
        elif symbol in self.diagnostics:msg=self.diagnostics[symbol]
        else:msg='No incluido en el universo actual; revisa pares, volumen mínimo y modo Jenkins. También puede no estar listado en Futures.'
        if symbol in self.jenkins:msg+=f"\nJenkins 1h: fuerza {self.jenkins[symbol]['jenkins_force']:.2f}x"
        messagebox.showinfo('Diagnóstico '+symbol,msg)

    @staticmethod
    def normalize_manual_symbol(raw):
        """Acepta ATOM, ATOMUSDT, ATOM/USDT, ATOMUSDT.P (TradingView).

        Entrada manual independiente de get_universe y de los filtros del escáner.
        El contrato real se comprueba al consultar el endpoint público de Binance.
        """
        symbol=str(raw or '').strip().upper().replace(' ', '')
        if symbol.startswith('BINANCE:'):symbol=symbol.split(':',1)[1]
        if symbol.endswith('.P'):symbol=symbol[:-2]
        if symbol.endswith(':USDT'):symbol=symbol[:-5]+'USDT'
        symbol=symbol.replace('/','').replace('-','').replace('_','')
        if not symbol:raise ValueError('Escribe una moneda, por ejemplo ATOMUSDT o ATOM.')
        if symbol.endswith(('USDC','FDUSD','BUSD')):
            raise ValueError('Este laboratorio consulta contratos USD-M cotizados en USDT. Escribe una moneda USDT.')
        if not symbol.endswith('USDT'):symbol+='USDT'
        if not re.fullmatch(r'[A-Z0-9]{2,30}',symbol):
            raise ValueError('Símbolo no válido. Usa letras y números, por ejemplo BTCUSDT o 1000PEPEUSDT.')
        if len(symbol)<=4:raise ValueError('La moneda no puede estar vacía.')
        return symbol

    def open_manual_research(self,event=None):
        """Investigar sin que exista fila ni escaneo activo; mantiene la selección de TF."""
        try:
            symbol=self.normalize_manual_symbol(self.symbol_query.get())
            tf=self.manual_tf.get()
            if tf not in ('1m','5m','15m','1h','1w'):tf='5m'
        except ValueError as exc:
            messagebox.showwarning('Consulta de moneda',str(exc),parent=self.root)
            return
        self.symbol_query.set(symbol)
        previous=self.research_popups.get(symbol)
        self.open_research(symbol,tf)
        if previous and previous.alive and previous.chart_tf.get()!=tf:
            previous.chart_tf.set(tf)
            previous.refresh_chart()
        # No agregar símbolo al ranking ni aplicar filtros de volumen, FER o DMI.

    def _sort_value(self,r,col):
        # Ordenación por VALOR de origen, no por texto formateado de la tabla.
        # Mantiene TF independientes e idéntica fórmula de fuerza, FER y velocidad.
        if col=='phase':return {'VIGILAR':0,'ACTIVA':1,'FUERTE':2,'EXPLOSIVA':3}.get(r['phase'],-1)
        if col=='fer_phase':return FER_PHASES.index(r['fer_phase']) if r['fer_phase'] in FER_PHASES else -1
        if col=='trend_atr':return abs(r.get(col,0))
        if col=='trend_side':return {'SHORT':-1,'LONG':1}.get(r.get(col),0)
        if col=='side':return {'SHORT':-1,'NEUTRAL':0,'LONG':1}.get(r['side'],0)
        if col=='tf':return INTERVALS.get(r['tf'],0)
        if col=='candle_time':return r.get('candle_utc','')
        if col=='jenkins_force':return r.get('jenkins_force',0)
        if col=='origin':return r.get('origin','')
        if col=='data_status':return r.get('data_status','')
        if col in ('matrix_action','matrix_position'):
            return display_values(r)[self.COLS.index(col)]
        if col in MATRIX_COLUMNS:return r.get(col,float('-inf'))
        val=r.get(col,0)
        return val if isinstance(val,(int,float)) else str(val)

    def reset_column_sort(self):
        self.sort_column=None
        self._sort_headings()
        self.draw()

    def _sort_headings(self):
        for col,label in zip(self.COLS,self.LABELS):
            arrow=(' ▼' if self.sort_reverse else ' ▲') if self.sort_column==col else ''
            self.tree.heading(col,text=label+arrow)

    def sort(self,col):
        # Persistente entre nuevos ciclos de escaneo: cambia el orden en draw().
        if self.sort_column==col:self.sort_reverse=not self.sort_reverse
        else:
            self.sort_column=col
            self.sort_reverse=col not in ('symbol','tf','origin','observed_utc','candle_time','data_status','matrix_action','matrix_position')
        self._sort_headings()
        self.draw()

    def on_symbol_click(self,event):
        if self.tree.identify('region',event.x,event.y)!='cell':return
        if self.tree.identify_column(event.x)!='#1':return
        iid=self.tree.identify_row(event.y)
        if not iid:return
        values=self.tree.item(iid,'values')
        if len(values)<2:return
        symbol,tf=str(values[0]),str(values[1])
        side=None
        try:
            from direction_resolver import normalize_side
            side=normalize_side(values[self.COLS.index('side')])
        except (ValueError,IndexError,TypeError):pass
        self.open_research(symbol,tf,side)

    def open_research(self,symbol,tf='1m',side=None):
        # Dar preferencia al símbolo investigado en la siguiente rotación WS.
        try:self.flow_monitor.set_symbols([symbol]+[s for s in self.tracked_symbols]+[r['symbol'] for r in self.rows.values()])
        except Exception:pass
        existing=self.research_popups.get(symbol)
        if existing and existing.alive:
            try:existing.root.lift();existing.root.focus_force();return
            except tk.TclError:pass
        try:
            from coin_research import ResearchWindow
            self.research_popups[symbol]=ResearchWindow(self,symbol,tf,request_callback=request,initial_side=side)
        except Exception as exc:
            messagebox.showerror('Laboratorio por moneda',
                f'No se pudo abrir el estudio de {symbol}:\n{exc}')

    def export(self):
        if not self.rows:messagebox.showinfo('Sin datos','Primero ejecuta el escaneo');return
        path=filedialog.asksaveasfilename(defaultextension='.csv',initialfile='GH_V10_FER_explosivas.csv',filetypes=[('CSV','*.csv')])
        if path:
            with open(path,'w',encoding='utf-8-sig',newline='') as f:
                fields=list(dict.fromkeys(key for row in self.rows.values() for key in row))
                w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(self.rows.values())
            self.status.set('CSV exportado: '+path)

if __name__=='__main__':
    # Portfolio edition: read-only market analysis; legacy demo order instrumentation excluded.
    root=tk.Tk();App(root);root.mainloop()
