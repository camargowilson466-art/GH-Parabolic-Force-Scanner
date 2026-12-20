# -*- coding: utf-8 -*-
"""Ventana de investigación de microestructura, independiente del escáner GH.
Datos Binance Futures USD-M. No presupone identidad de ballenas ni causalidad.
Solo librería estándar; trabajo de red, cálculos y lectura ZIP fuera del hilo Tk.
"""
import csv
import datetime as dt
import html
import io
import json
import math
import queue
import statistics
import threading
import time
import zipfile
from pathlib import Path
from tkinter import ttk, filedialog, messagebox
import tkinter as tk
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from technical_patterns import analyze as analyze_technical, draw_tk as draw_technical, technical_svg
from tp_sl_research import build_plan as build_tpsl_plan
from direction_resolver import normalize_side, infer_analysis_side, resolve_side
from ui_touchpad import install_touchpad_scroll
from market_confirmation import technical_confirmation


def _last_sunday(year,month):
    import calendar
    last=calendar.monthrange(year,month)[1]
    day=dt.date(year,month,last)
    return day-dt.timedelta(days=(day.weekday()+1)%7)

class _MaltaFallback(dt.tzinfo):
    # En algunos Windows Python no encuentra la base IANA. Horario UE
    # (UTC+1 invierno, UTC+2 verano), sin depender de pip/tzdata.
    def utcoffset(self,x):
        if x is None:return dt.timedelta(hours=1)
        day=x.date();start=_last_sunday(x.year,3);end=_last_sunday(x.year,10)
        if start<day<end:return dt.timedelta(hours=2)
        if day==start and x.hour>=3:return dt.timedelta(hours=2)
        if day==end and x.hour<3 and not(x.hour==2 and x.fold==1):return dt.timedelta(hours=2)
        return dt.timedelta(hours=1)
    def dst(self,x):return self.utcoffset(x)-dt.timedelta(hours=1)
    def tzname(self,x):return 'CEST' if self.dst(x).total_seconds() else 'CET'
    def fromutc(self,x):
        if x.tzinfo is not self:raise ValueError('Timezone incorrecta')
        u=x.replace(tzinfo=None)
        a=dt.datetime.combine(_last_sunday(u.year,3),dt.time(1))
        b=dt.datetime.combine(_last_sunday(u.year,10),dt.time(1))
        summer=a<=u<b
        result=(u+dt.timedelta(hours=2 if summer else 1)).replace(tzinfo=self)
        if not summer and b<=u<b+dt.timedelta(hours=1):result=result.replace(fold=1)
        return result

try:TZ=ZoneInfo('Europe/Malta')
except ZoneInfoNotFoundError:TZ=_MaltaFallback()
UTC=dt.timezone.utc
TF_MS={'1m':60_000,'5m':300_000,'15m':900_000,'1h':3_600_000,'1w':604_800_000}
COLORS={'up':'#20c997','down':'#ff6376','line':'#9db0c8','panel':'#101b2f','grid':'#283850','text':'#e2e8f0'}


def local_stamp(ms, seconds=False):
    fmt='%d/%m %H:%M:%S' if seconds else '%d/%m %H:%M'
    return dt.datetime.fromtimestamp(ms/1000,TZ).strftime(fmt)


def utc_stamp(ms):
    return dt.datetime.fromtimestamp(ms/1000,UTC).strftime('%Y-%m-%d %H:%M:%S')


def ms_timestamp(v):
    n=int(float(v))
    return n//1000 if n>=100_000_000_000_000 else n


def normalize_bars(raw):
    """OHLCV 12 columnas (API/CSV Binance). Devuelve solo datos reales."""
    rows={}
    for v in raw:
        try:
            if isinstance(v,dict):
                t=ms_timestamp(v.get('open_time',v.get('t')))
                r=dict(t=t,o=float(v['open']),h=float(v['high']),l=float(v['low']),c=float(v['close']),
                       q=float(v.get('quote_volume',v.get('quote_asset_volume',0))),
                       b=float(v.get('taker_buy_quote_volume',v.get('taker_buy_quote_asset_volume',0))),
                       n=int(float(v.get('number_of_trades',0))))
            else:
                if len(v)<11:continue
                t=ms_timestamp(v[0])
                r=dict(t=t,o=float(v[1]),h=float(v[2]),l=float(v[3]),c=float(v[4]),
                       q=float(v[7]),b=float(v[10]),n=int(float(v[8])))
            if r['c']<=0 or r['l']<=0:continue
            r['b']=max(0.,min(r['q'],r['b']));r['s']=max(0.,r['q']-r['b'])
            rows[t]=r
        except (TypeError,ValueError,KeyError,OverflowError):continue
    return [rows[k] for k in sorted(rows)]


def _read_csv_bars(data):
    rdr=csv.reader(io.StringIO(data.decode('utf-8-sig')))
    return normalize_bars(rdr)


def load_local_bars(path, symbol):
    """ZIP diarios, JSON Binance o ZIP PARA_CHAT con ZIP anidados; omite aggTrades pesados."""
    path=Path(path)
    suffix=path.suffix.lower()
    bars=[]
    if suffix=='.json':
        with path.open('r',encoding='utf-8-sig') as f:return normalize_bars(json.load(f))
    if suffix=='.csv':return _read_csv_bars(path.read_bytes())
    if suffix!='.zip':raise ValueError('Archivo no compatible (ZIP, JSON o CSV).')
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            name=info.filename.rsplit('/',1)[-1].lower()
            if info.is_dir() or ('-1m-' not in name and 'klines' not in name):continue
            if '-1m-' in name and name.split('-1m-')[0].upper()!=symbol.upper():continue
            # No leer operaciones de alta frecuencia cuando solo necesitamos klines.
            if info.file_size>12_000_000:continue
            data=z.read(info)
            if name.endswith('.zip'):
                with zipfile.ZipFile(io.BytesIO(data)) as nested:
                    for ni in nested.infolist():
                        if ni.is_dir() or ni.file_size>12_000_000:continue
                        if ni.filename.lower().endswith('.csv'):
                            bars.extend(_read_csv_bars(nested.read(ni)))
                        elif ni.filename.lower().endswith('.json'):
                            bars.extend(normalize_bars(json.loads(nested.read(ni).decode('utf-8-sig'))))
            elif name.endswith('.json'):bars.extend(normalize_bars(json.loads(data.decode('utf-8-sig'))))
            elif name.endswith('.csv'):bars.extend(_read_csv_bars(data))
    return normalize_bars([[b['t'],b['o'],b['h'],b['l'],b['c'],0,0,b['q'],b['n'],0,b['b']] for b in bars])


def aggregate_bars(bars, tf):
    if tf=='1m':return list(bars)
    n=TF_MS[tf];grouped=[]
    for r in bars:
        if tf=='1w':
            d=dt.datetime.fromtimestamp(r['t']/1000,UTC)
            day=(d-dt.timedelta(days=d.weekday())).replace(hour=0,minute=0,second=0,microsecond=0)
            key=int(day.timestamp()*1000)
        else:key=r['t']//n*n
        if not grouped or grouped[-1]['t']!=key:
            grouped.append(dict(t=key,o=r['o'],h=r['h'],l=r['l'],c=r['c'],q=r['q'],b=r['b'],s=r['s'],n=r['n']))
        else:
            g=grouped[-1];g['h']=max(g['h'],r['h']);g['l']=min(g['l'],r['l']);g['c']=r['c']
            for v in ('q','b','s','n'):g[v]+=r[v]
    return grouped


def _follow_up(bars,i,span=60):
    """Solo velas futuras; precio de referencia: cierre de vela detectada."""
    base=bars[i]['c'];start_ms=bars[i]['t']
    future=[v for v in bars[i+1:min(len(bars),i+span+1)] if v['t']<=start_ms+span*60000]
    if not future:return dict(up=None,down=None,up_min=None,down_min=None,order='PENDIENTE',complete=False)
    up=max(v['h']/base-1 for v in future)*100
    down=(min(v['l']/base for v in future)-1)*100
    hit_up=next((int((r['t']-start_ms)/60000) for r in future if r['h']>=base*1.01),None)
    hit_dn=next((int((r['t']-start_ms)/60000) for r in future if r['l']<=base*.99),None)
    if hit_up and hit_dn:
        order='MISMA VELA / ORDEN DESCONOCIDO' if hit_up==hit_dn else 'SUBIDA PRIMERO' if hit_up<hit_dn else 'CAÍDA PRIMERO'
    elif hit_up:order='SUBIDA PRIMERO'
    elif hit_dn:order='CAÍDA PRIMERO'
    else:order='NINGUNO' if len(future)>=span and future[-1]['t']==start_ms+span*60000 else 'PENDIENTE'
    return dict(up=round(up,3),down=round(down,3),up_min=hit_up,down_min=hit_dn,
                order=order,complete=len(future)>=span and future[-1]['t']==start_ms+span*60000)


def study_flow(bars,min_usdt=5000,multiple=5,share=0.60):
    """Detecta compra y venta agresora; 120 velas anteriores; ningún indicador nuevo modifica FER."""
    events=[];N=len(bars)
    for i in range(120,N):
        v=bars[i]
        # La historia 120m ha de ser cronológicamente contigua, sin saltos de datos.
        if v['t']-bars[i-120]['t']>121*60000:continue
        if v['q']<=0:continue
        prior=bars[i-120:i]
        for side,key in (('COMPRA','b'),('VENTA','s')):
            val=v[key];part=val/v['q']
            if val<min_usdt or part<share:continue
            prior_positive=[x[key] for x in prior if x[key]>0]
            baseline=statistics.median(prior_positive) if len(prior_positive)>=30 else None
            ratio=val/baseline if baseline and baseline>0 else None
            if ratio is not None and ratio<multiple:continue
            p0=bars[i-1]['c'];delta=(v['c']/p0-1)*100 if p0>0 else 0
            seq=bars[max(0,i-20):i]
            turns=0;last=0
            for a,b in zip(seq[:-1],seq[1:]):
                d=1 if b['c']>a['c'] else -1 if b['c']<a['c'] else 0
                if d and last and d!=last:turns+=1
                if d:last=d
            wave=(max(r['h'] for r in seq)/min(r['l'] for r in seq)-1)*100 if seq else 0
            buys=sum(x['b'] for x in seq);total=sum(x['q'] for x in seq)
            f5=_follow_up(bars,i,5);f15=_follow_up(bars,i,15);f30=_follow_up(bars,i,30);f60=_follow_up(bars,i,60)
            events.append(dict(t=v['t'],side=side,amount=round(val,2),opposite=round(v['s'] if side=='COMPRA' else v['b'],2),
               quote=round(v['q'],2),part=round(part*100,2),ratio=round(ratio,2) if ratio is not None else None,
               price=v['c'],delta=round(delta,3),wave20=round(wave,3),turns20=turns,
               persistence=round(buys/total*100,2) if total else None,
               up5=f5['up'],down5=f5['down'],up15=f15['up'],down15=f15['down'],
               up30=f30['up'],down30=f30['down'],up60=f60['up'],down60=f60['down'],
               t_up1=f60['up_min'],t_down1=f60['down_min'],outcome=f60['order'],
               complete60=f60['complete']))
    return events


def study_moves(bars):
    result=[]
    for length in (1,5,15,60):
        if len(bars)<length+1:continue
        candidates=[]
        for i in range(length,len(bars)):
            p0=bars[i-length]['c'];p1=bars[i]['c'];pct=100*(p1/p0-1)
            candidates.append((abs(pct),i,pct))
        chosen=[]
        for _,i,pct in sorted(candidates,reverse=True):
            if sum(1 for item in chosen if (item[1]>0)==(pct>0))>=6:continue
            if any(abs(i-j)<length for j,_,_ in chosen):continue
            chosen.append((i,pct,i))
            b=bars[i-length+1:i+1]
            q=sum(v['q'] for v in b);bu=sum(v['b'] for v in b)
            result.append(dict(kind='PUMP / SUBIDA' if pct>0 else 'MARKDOWN / BAJADA',
                 duration=length,start=bars[i-length]['t'],end=bars[i]['t'],
                 pct=round(pct,3),p0=p0,p1=p1,volume=round(q,2),buy_share=round(100*bu/q,2) if q else 0))
            if len(chosen)>=12:break
    return sorted(result,key=lambda x:abs(x['pct']),reverse=True)


def study_clusters(events,bars,gap_minutes=30):
    """Rachas temporales de flujo; NO prueba de un único comprador/institución."""
    from bisect import bisect_left
    sorted_t=[v['t'] for v in bars]
    result=[]
    for side in ('COMPRA','VENTA'):
        matching=sorted((x for x in events if x['side']==side),key=lambda x:x['t'])
        batches=[]
        for e in matching:
            if not batches or e['t']-batches[-1][-1]['t']>gap_minutes*60000:batches.append([e])
            else:batches[-1].append(e)
        for group in batches:
            first,last=group[0],group[-1]
            t0,t1=first['t'],last['t']
            index=bisect_left(sorted_t,t1)
            future=_follow_up(bars,index,60) if 0<=index<len(bars) else {}
            pct=100*(last['price']/first['price']-1) if first['price'] else 0
            result.append(dict(side=side,start=t0,end=t1,events=len(group),
                amount=round(sum(x['amount'] for x in group),2),
                duration_min=round((t1-t0)/60000,1),
                price_change=round(pct,3),
                up60=future.get('up'),down60=future.get('down'),
                first_outcome=future.get('order','PENDIENTE')))
    return sorted(result,key=lambda x:x['amount'],reverse=True)


def render_svg(bars,events,focus=None,max_bars=210):
    """Gráfico SVG autónomo de candles y volumen; se exporta sin dependencias."""
    if not bars:return '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="440"></svg>'
    if focus is None:focus=bars[-1]['t']
    i=min(range(len(bars)),key=lambda j:abs(bars[j]['t']-focus))
    start=max(0,min(i-105,len(bars)-max_bars));points=bars[start:start+max_bars]
    width=1150;height=515;left=95;right=1128;top=40;bottom=355;vtop=400;vbottom=470
    hi=max(x['h'] for x in points);lo=min(x['l'] for x in points)
    pad=max(hi-lo,hi*.0001)*.08;hi+=pad;lo-=pad
    y=lambda v:top+(hi-v)/(hi-lo)*(bottom-top)
    vol=max(x['q'] for x in points) or 1
    dx=(right-left)/len(points);bw=max(1.,dx*.62)
    parts=['<svg xmlns="http://www.w3.org/2000/svg" width="1150" height="515" viewBox="0 0 1150 515" role="img" aria-label="Gráfico histórico OHLCV y anomalías">',
           '<rect width="1150" height="515" fill="#101b2f"/>',
           '<text x="95" y="25" font-size="16" font-family="Arial" font-weight="bold" fill="#e2e8f0">Compras/ventas anómalas · velas 1m · horario Malta</text>']
    for t in range(5):
        val=lo+(hi-lo)*t/4;yy=y(val)
        parts.append(f'<line x1="{left}" x2="{right}" y1="{yy:.2f}" y2="{yy:.2f}" stroke="#283850"/>')
        parts.append(f'<text x="{left-8}" y="{yy+4:.2f}" fill="#9db0c8" font-size="11" text-anchor="end">{val:.7g}</text>')
    for j,r in enumerate(points):
        x=left+(j+.5)*dx;col='#20c997' if r['c']>=r['o'] else '#ff6376'
        parts.append(f'<line x1="{x:.2f}" x2="{x:.2f}" y1="{y(r["h"]):.2f}" y2="{y(r["l"]):.2f}" stroke="{col}"/>')
        p1,p2=y(r['o']),y(r['c']);yt=min(p1,p2);hh=max(1,abs(p1-p2))
        parts.append(f'<rect x="{x-bw/2:.2f}" y="{yt:.2f}" width="{bw:.2f}" height="{hh:.2f}" fill="{col}"/>')
        vy=vbottom-r['q']/vol*(vbottom-vtop)
        parts.append(f'<rect x="{x-bw/2:.2f}" y="{vy:.2f}" width="{bw:.2f}" height="{vbottom-vy:.2f}" fill="{col}" opacity="0.8"/>')
    buys={x['t'] for x in events if x['side']=='COMPRA'};sells={x['t'] for x in events if x['side']=='VENTA'}
    for j,r in enumerate(points):
        x=left+(j+.5)*dx
        if r['t'] in buys:
            yy=max(top+8,y(r['h'])-12)
            parts.append(f'<polygon points="{x:.1f},{yy-6:.1f} {x-6:.1f},{yy+5:.1f} {x+6:.1f},{yy+5:.1f}" fill="#facc15"/>')
        if r['t'] in sells:
            yy=min(bottom-8,y(r['l'])+12)
            parts.append(f'<polygon points="{x:.1f},{yy+6:.1f} {x-6:.1f},{yy-5:.1f} {x+6:.1f},{yy-5:.1f}" fill="#f472b6"/>')
    for t in range(6):
        j=round((len(points)-1)*t/5);x=left+(j+.5)*dx
        parts.append(f'<text x="{x:.1f}" y="{height-13}" font-size="11" font-family="Arial" fill="#aebbd0" text-anchor="middle">{local_stamp(points[j]["t"])}</text>')
    parts.append('<text x="95" y="390" fill="#c4d0df" font-family="Arial" font-size="12">Volumen USDT · ▲ dorado: compra anómala  ▼ rosa: venta anómala</text>')
    parts.append('</svg>')
    return ''.join(parts)


def textnum(v,digits=2):
    return 'N/D' if v is None else f'{v:,.{digits}f}'


class ResearchWindow:
    def __init__(self,app,symbol,initial_tf='1m',request_callback=None,initial_side=None):
        self.app=app;self.symbol=symbol;self.request_callback=request_callback;self.root=tk.Toplevel(app.root)
        self.root.title(f'ArcanaQuant · Laboratorio de flujo V10.22 · {symbol} · Binance Futures')
        # V10.8: ventana independiente de tamaño normal (no transient/dialog).
        # En Windows, las ventanas transient pueden ocultar/desactivar Maximizar.
        # Evitar una geometría mayor que la pantalla real del usuario.
        sw=max(900,self.root.winfo_screenwidth())
        sh=max(650,self.root.winfo_screenheight())
        ww=min(1360,max(820,sw-80))
        wh=min(820,max(540,sh-110))
        self._restored_geometry=f'{ww}x{wh}+{max(0,(sw-ww)//2)}+{max(0,(sh-wh)//2)}'
        self.root.geometry(self._restored_geometry)
        self.root.minsize(840,550)
        self.root.protocol('WM_DELETE_WINDOW',self.close)
        # NO transient(): permite maximización nativa, con la cinta y el escáner activos.
        self.root.configure(background='#e9eff6')
        self._maximized=False
        self.window_mode_label=tk.StringVar(value='⛶ MAXIMIZAR (F11)')
        self.root.bind('<F11>',self._toggle_maximize_event,add='+')
        self.root.bind('<Escape>',self._restore_if_maximized,add='+')
        self.alive=True;self.tasks=queue.Queue();self.chart_bars=[];self.flow_bars=[];self.local_bars=[];self.local_source_path=None
        self.events=[];self.moves=[];self.clusters=[];self._event_lookup={};self._detail_trades=[];self._chart_count=150
        self.technical_result={};self.overlay_layers={};self._pending_tf=False
        self._chart_analysis_key=None;self._tp_cache_key=None
        self._manual_tp_running=False;self._activity_kind=None
        self.chart_loaded_ms=0;self.chart_data_source='';self._syncing_live_fields=False
        self.live_candle=None;self.live_candle_tf=None;self._chart_refresh_job=None
        self.live_mode=tk.BooleanVar(value=True)
        self.tp_plan=None
        self.scanner_side=normalize_side(initial_side)
        self.direction_mode=tk.StringVar(value='AUTO')
        self.tp_side=tk.StringVar(value='')
        self.tp_cost=tk.StringVar(value='0.30')
        self.tp_horizon=tk.StringVar(value='12')
        self.tech_font_size=10
        self.chart_tf=tk.StringVar(value=initial_tf if initial_tf in TF_MS else '1m')
        self.date=tk.StringVar(value=dt.datetime.now(TZ).date().isoformat())
        self.hour=tk.StringVar(value=dt.datetime.now(TZ).strftime('%H:%M'))
        self.days=tk.IntVar(value=1);self.min_usdt=tk.StringVar(value='5000')
        self.multiple=tk.StringVar(value='5');self.share=tk.StringVar(value='60')
        self.direction=tk.StringVar(value='AMBAS');self.status=tk.StringVar(value='Preparando consulta a Binance…')
        self.pair_status=tk.StringVar(value='Spot–Futures · Esperando velas cerradas')
        self.pair_minute=None
        self.pair_busy=False
        self.chart_status=tk.StringVar(value='Seleccione una temporalidad. Los precios son de Binance Futures.')
        self.flow_status=tk.StringVar(value='Anomalías: importe y participación de compras/ventas agresivas; no identidad de ballenas.')
        self.detail_status=tk.StringVar(value='Seleccione un evento para ver su ficha.')
        self.source='Binance Futures USD-M, API pública';self.busy_chart=False;self.busy_flow=False
        self._make_ui()
        install_touchpad_scroll(self.root)
        self.date.trace_add('write',self._disable_live_on_manual_time)
        self.hour.trace_add('write',self._disable_live_on_manual_time)
        # Abrir a tamaño máximo para mostrar la gráfica y la ficha sin recortes.
        # Si el SO no soporta maximizar, usar la superficie de trabajo disponible.
        self.root.after(120,lambda:self.maximize_laboratory(record_geometry=False))
        self.root.after(140,self._poll)
        self.root.after(5000,self._auto_refresh_live_chart)
        self.refresh_chart()
        self.refresh_flow()

    def _on_direction_mode_changed(self):
        # El selector manual tiene prioridad explícita; AUTO requiere estructura confirmada.
        self._tp_cache_key=None
        self.tp_plan=None
        self.tp_side.set('')
        self.draw_chart()

    def _resolve_direction_for_analysis(self,analysis):
        mode=self.direction_mode.get()
        side=resolve_side(mode,analysis)
        self.tp_side.set(side or '')
        source='manual' if mode!='AUTO' else 'estructura técnica'
        scanner=self.scanner_side or 'NO DISPONIBLE'
        self.direction_status.set(
            f'{mode}: {side or "NO CONFIRMADA"} ({source}) · Escáner: {scanner}'
        )
        return side

    def _toggle_maximize_event(self,event=None):
        self.toggle_maximize()
        return 'break'

    def _restore_if_maximized(self,event=None):
        if self._maximized:
            self.restore_laboratory()
            return 'break'

    def maximize_laboratory(self,record_geometry=True):
        """Maximiza la ventana en Windows, Linux y otros Tk; sin tocar el escáner."""
        if not self.alive:return
        try:
            # La geometría de restauración es la anterior a maximizar.
            if record_geometry and not self._maximized:
                # Guardar el último tamaño elegido por el usuario, no la geometría
                # inicial que el gestor de ventanas puede alterar al abrir.
                self._restored_geometry=self.root.geometry()
            try:
                self.root.state('zoomed')       # Windows / gestores compatibles
            except tk.TclError:
                try:
                    self.root.attributes('-zoomed',True)   # Linux / X11
                except tk.TclError:
                    sw=self.root.winfo_screenwidth()
                    sh=self.root.winfo_screenheight()
                    self.root.geometry(f'{max(840,sw-12)}x{max(550,sh-75)}+0+0')
            self._maximized=True
            self.window_mode_label.set('◱ RESTAURAR (F11)')
            self.root.after(180,self._size_chart_pane)
        except tk.TclError:pass

    def restore_laboratory(self):
        """Devuelve la ventana a su tamaño normal; la investigación sigue activa."""
        if not self.alive:return
        try:
            try:self.root.state('normal')
            except tk.TclError:pass
            try:self.root.attributes('-zoomed',False)
            except tk.TclError:pass
            self.root.geometry(self._restored_geometry)
            self._maximized=False
            self.window_mode_label.set('⛶ MAXIMIZAR (F11)')
            self.root.after(180,self._size_chart_pane)
        except tk.TclError:pass

    def toggle_maximize(self):
        if self._maximized:self.restore_laboratory()
        else:self.maximize_laboratory()

    def _disable_live_on_manual_time(self,*_):
        if not self._syncing_live_fields:
            self.live_mode.set(False)
            self.chart_loaded_ms=0
            if hasattr(self,'chart_status'):
                self.chart_status.set('HISTÓRICO · Fecha/hora fija. Para ver nuevas cotizaciones, pulsa VOLVER A AHORA.')

    def _sync_live_date_time(self):
        if not self.live_mode.get():return
        now=dt.datetime.now(TZ)
        self._syncing_live_fields=True
        try:
            self.date.set(now.date().isoformat())
            self.hour.set(now.strftime('%H:%M'))
        finally:self._syncing_live_fields=False

    def _on_live_toggle(self):
        self.chart_loaded_ms=0
        if self.live_mode.get():self._sync_live_date_time()
        else:
            self.live_candle=None;self.live_candle_tf=None
        self.refresh_chart()

    def return_to_live(self):
        """Un clic vuelve al presente después de estudiar una fecha histórica."""
        self.local_bars=[];self.local_source_path=None
        self.live_mode.set(True)
        self._sync_live_date_time()
        self.chart_loaded_ms=0
        self.refresh_chart()

    def _auto_refresh_live_chart(self):
        """Refresco del gráfico con datos públicos y concurrencia limitada."""
        if not self.alive:return
        try:
            if self.live_mode.get() and not self.busy_chart:
                # Una sola petición pública incremental cada cinco segundos por laboratorio abierto.
                self.refresh_chart()
            self._chart_refresh_job=self.root.after(5000,self._auto_refresh_live_chart)
        except tk.TclError:self.alive=False

    def go_to_analysis(self):
        """Presentation-only navigation to the existing analysis tab."""
        self.tabs.select(self._analysis_tab)

    def _make_ui(self):
        header=ttk.Frame(self.root,padding=(12,8));header.pack(fill='x')
        # Siempre visible incluso si el gestor de ventanas oculta la acción Maximizar.
        ttk.Button(header,textvariable=self.window_mode_label,
                   command=self.toggle_maximize).pack(side='right',padx=(8,0))
        ttk.Label(header,text='F11: ampliar/restaurar · ESC: restaurar',
                  foreground='#526b80',font=('Segoe UI',9)).pack(side='right',padx=(5,7))
        ttk.Label(header,text=f'{self.symbol}  ·  LABORATORIO DE FLUJO V10.22',
                  font=('Segoe UI',15,'bold')).pack(side='left',fill='x',expand=True)
        top=ttk.Frame(self.root,padding=(12,2));top.pack(fill='x')
        ttk.Label(top,text='Fecha Malta').pack(side='left',padx=(3,3))
        ttk.Entry(top,textvariable=self.date,width=12).pack(side='left',padx=(0,10))
        ttk.Label(top,text='Hora').pack(side='left',padx=(0,3))
        ttk.Entry(top,textvariable=self.hour,width=9).pack(side='left',padx=(0,10))
        ttk.Checkbutton(top,text='EN VIVO · 5 s',variable=self.live_mode,command=self._on_live_toggle).pack(side='left',padx=(0,9))
        ttk.Button(top,text='ACTUALIZAR GRÁFICO',command=self.manual_refresh_chart).pack(side='left',padx=(0,6))
        ttk.Button(top,text='VOLVER A AHORA',command=self.return_to_live).pack(side='left',padx=(0,6))
        ttk.Button(top,text='CARGAR ZIP / JSON',command=self.open_historical_file).pack(side='left',padx=(0,6))
        ttk.Button(top,text='EXPORTAR ESTUDIO ZIP',command=self.export_study).pack(side='left')
        ttk.Label(self.root,textvariable=self.status,padding=(12,3),foreground='#34465b').pack(anchor='w')
        ttk.Label(self.root,textvariable=self.pair_status,padding=(12,2)).pack(anchor='w')
        self.tabs=ttk.Notebook(self.root);self.tabs.pack(fill='both',expand=True,padx=8,pady=4)
        ch=ttk.Frame(self.tabs);fl=ttk.Frame(self.tabs);cl=ttk.Frame(self.tabs);mv=ttk.Frame(self.tabs);cx=ttk.Frame(self.tabs);tp=ttk.Frame(self.tabs)
        self.tabs.add(ch,text='1 · ANÁLISIS / GRÁFICO')
        self.tabs.add(tp,text='2 · TP / SL · ESTADÍSTICA')
        self.tabs.add(fl,text='3 · COMPRAS / VENTAS ANÓMALAS')
        self.tabs.add(cl,text='4 · RACHAS · FLUJO REPETIDO')
        self.tabs.add(mv,text='5 · PUMPS / MARKDOWNS')
        self.tabs.add(cx,text='6 · CONTEXTO / DATOS')
        fastnav=ttk.Frame(self.root,padding=(10,1))
        fastnav.pack(before=self.tabs,fill='x')
        ttk.Label(fastnav,text='ACCESO DIRECTO:',foreground='#345268',font=('Segoe UI',9,'bold')).pack(side='left',padx=(0,8))
        ttk.Button(fastnav,text='1 · ANÁLISIS',command=lambda:self.go_to_analysis()).pack(side='left',padx=(0,5))
        ttk.Button(fastnav,text='TP/SL COMPLETO',command=lambda:self.tabs.select(tp)).pack(side='left',padx=(0,8))
        ttk.Label(fastnav,text='Binance Futures USD-M · datos públicos de producción · solo lectura',foreground='#526779').pack(side='left')
        self._analysis_tab=ch
        # Gráfico integrado, sin navegador ni dependencias externas.
        chartbar=ttk.Frame(ch,padding=(7,3));chartbar.pack(fill='x')
        ttk.Label(chartbar,text='Temporalidad:').pack(side='left',padx=(0,8))
        for tf in TF_MS:
            ttk.Radiobutton(chartbar,text=('1 semana' if tf=='1w' else tf),value=tf,variable=self.chart_tf,command=self.refresh_chart).pack(side='left',padx=8)
        ttk.Label(chartbar,text='Velas visibles:').pack(side='left',padx=(20,6))
        self.nvisible=tk.IntVar(value=140)
        for n in (60,140,220):
            ttk.Radiobutton(chartbar,text=str(n),variable=self.nvisible,value=n,command=self.draw_chart).pack(side='left',padx=3)
        # Capas independientes: activables sin redibujar ni recalcular las fórmulas del escáner.
        layersbar=ttk.Frame(ch,padding=(8,1));layersbar.pack(fill='x')
        ttk.Label(layersbar,text='CAPAS DIBUJADAS SOBRE LAS VELAS:').grid(row=0,column=0,sticky='w',padx=(0,7))
        for layer_index,(key,label,enabled) in enumerate([
             ('channel','Canal regresión',True),('levels','Soportes / resistencias',True),
             ('triangles','Triángulos / banderas / cuñas',True),('waves','Ondas',True),
             ('reversal','Reversiones / barridos',True),('pivots','Pivotes',False),
             ('forecast','Escenarios',True),('flow','Flujo BUY / SELL',True),('tpsl','Dibujar TP / SL',True)]):
            v=tk.BooleanVar(value=enabled);self.overlay_layers[key]=v
            row,col=divmod(layer_index,5)
            ttk.Checkbutton(layersbar,text=label,variable=v,command=self.draw_chart).grid(row=row,column=col+1,sticky='w',padx=(0,9),pady=1)
        # V10.9: selector del escenario y costes, sin tocar fórmulas ni entradas del escáner.
        riskbar=ttk.Frame(ch,padding=(9,2));riskbar.pack(fill='x')
        ttk.Label(riskbar,text='TP / SL TÉCNICOS · Escenario:').pack(side='left',padx=(0,4))
        for side in ('AUTO','LONG','SHORT'):
            ttk.Radiobutton(riskbar,text=side,variable=self.direction_mode,value=side,command=self._on_direction_mode_changed).pack(side='left',padx=(2,9))
        self.direction_status=tk.StringVar(value='AUTO: esperando análisis técnico.')
        ttk.Label(riskbar,textvariable=self.direction_status,foreground='#395a78').pack(side='left',padx=(2,8))
        ttk.Label(riskbar,text='Costes ida+vuelta %:').pack(side='left',padx=(6,4))
        ttk.Entry(riskbar,textvariable=self.tp_cost,width=6).pack(side='left')
        ttk.Label(riskbar,text='Horizonte (velas):').pack(side='left',padx=(12,4))
        ttk.Entry(riskbar,textvariable=self.tp_horizon,width=5).pack(side='left')
        ttk.Button(riskbar,text='RECALCULAR TP/SL',command=self.manual_recalculate_tp).pack(side='left',padx=9)
        ttk.Label(riskbar,text='Niveles hipotéticos; no ejecuta órdenes',foreground='#60738a').pack(side='left',padx=6)
        # Estado en una fila propia: el panel de riesgo suele desbordarse en pantallas de 1366 px.
        # Nunca colocar el progreso al final de riskbar: quedaría fuera de la ventana.
        activitybar=ttk.Frame(ch,padding=(9,1))
        activitybar.pack(fill='x',before=None)
        self.activity_text=tk.StringVar(value='● LISTO · sin operación manual en curso')
        self.activity_indicator=ttk.Progressbar(activitybar,mode='indeterminate',length=150)
        self.activity_indicator.pack(side='left',padx=(0,9))
        self.activity_label=ttk.Label(activitybar,textvariable=self.activity_text,foreground='#245580',font=('Segoe UI',10,'bold'))
        self.activity_label.pack(side='left',padx=2)
        self.live_price_status=tk.StringVar(value='Precio en vivo: esperando datos públicos de Binance…')
        # Ajuste visual solicitado: retirar únicamente la franja duplicada
        # de estados EN VIVO encima del gráfico. Las variables y su actualización
        # permanecen intactas para el resto del laboratorio y las órdenes.
        # V10.7: el gráfico y la explicación son dos zonas distintas.
        # Antes se escribían números y nombres encima de las últimas velas,
        # provocando colisiones visuales y pérdida de legibilidad.
        self.technical_status=tk.StringVar(value='Análisis gráfico: esperando velas cerradas del timeframe.')
        self.candle_info=tk.StringVar(value='Haz clic sobre una vela para consultar sus valores exactos.')
        self.chart_pane=ttk.Panedwindow(ch,orient='horizontal')
        self.chart_pane.pack(fill='both',expand=True,padx=8,pady=(1,3))
        chartleft=ttk.Frame(self.chart_pane)
        chartside=ttk.Frame(self.chart_pane,width=540)
        self.chart_pane.add(chartleft,weight=11)
        self.chart_pane.add(chartside,weight=9)
        self.canvas=tk.Canvas(chartleft,background=COLORS['panel'],highlightthickness=0,height=450)
        self.canvas.pack(fill='both',expand=True,pady=(0,3))
        self.canvas.bind('<Configure>',lambda e:self.draw_chart())
        self.canvas.bind('<Button-1>',self.chart_click)
        self.candle_label=ttk.Label(chartleft,textvariable=self.candle_info,padding=(8,6),
                  wraplength=845,foreground='#283d52')
        self.candle_label.pack(fill='x')
        chartleft.bind('<Configure>',lambda e:self.candle_label.configure(wraplength=max(200,e.width-28)))
        sidehead=ttk.Frame(chartside,padding=(10,3))
        sidehead.pack(fill='x')
        ttk.Label(sidehead,text='LECTURA TÉCNICA',
                  font=('Segoe UI',12,'bold'),foreground='#16334a').pack(side='left')
        ttk.Button(sidehead,text='AMPLIAR',command=self.open_technical_report,width=8).pack(side='right',padx=(3,0))
        ttk.Button(sidehead,text='A+',command=lambda:self.adjust_technical_font(1),width=3).pack(side='right')
        ttk.Button(sidehead,text='A−',command=lambda:self.adjust_technical_font(-1),width=3).pack(side='right')
        ttk.Label(chartside,text='Precios, niveles, patrones y condiciones · temporalidad independiente',
                  wraplength=460,foreground='#516479',padding=(10,0)).pack(fill='x')
        textarea=ttk.Frame(chartside);textarea.pack(fill='both',expand=True,pady=(1,0))
        self.tech_text=tk.Text(textarea,wrap='word',font=('Segoe UI',10),
                  padx=10,pady=4,spacing1=1,spacing3=1,relief='flat',
                  background='#f5f8fc',foreground='#203449',cursor='arrow',
                  borderwidth=0,takefocus=True)
        scroll=ttk.Scrollbar(textarea,orient='vertical',command=self.tech_text.yview)
        self.tech_text.configure(yscrollcommand=scroll.set,state='disabled')
        self.tech_text.pack(side='left',fill='both',expand=True)
        scroll.pack(side='right',fill='y')
        self._style_technical_text(self.tech_text,self.tech_font_size)
        self._populate_technical_text(self.tech_text,None)
        self.root.after(350,self._size_chart_pane)
        # Flujo: puede cargarse por API o desde ZIP históricos completos.
        options=ttk.Frame(fl,padding=6);options.pack(fill='x')
        second=ttk.Frame(fl,padding=(6,2));second.pack(fill='x')
        ttk.Label(options,text='Período retrospectivo:').pack(side='left',padx=5)
        for n in (1,3,7):
            ttk.Radiobutton(options,text=f'{n}d',variable=self.days,value=n).pack(side='left',padx=3)
        ttk.Label(options,text='Importe mín. USDT:').pack(side='left',padx=(15,4))
        ttk.Entry(options,textvariable=self.min_usdt,width=9).pack(side='left')
        ttk.Label(options,text='Anomalía ×:').pack(side='left',padx=(12,4))
        ttk.Entry(options,textvariable=self.multiple,width=6).pack(side='left')
        ttk.Label(options,text='% agresor:').pack(side='left',padx=(12,4))
        ttk.Entry(options,textvariable=self.share,width=6).pack(side='left')
        ttk.Button(options,text='ANALIZAR PERÍODO',command=self.refresh_flow).pack(side='left',padx=10)
        ttk.Button(second,text='RECALCULAR SIN DESCARGAR',command=self.recalculate).pack(side='left',padx=3)
        ttk.Label(second,text='Tipo:').pack(side='left',padx=(12,4))
        self.side_selector=ttk.Combobox(second,textvariable=self.direction,values=['AMBAS','COMPRA','VENTA'],width=9,state='readonly')
        self.side_selector.pack(side='left');self.side_selector.bind('<<ComboboxSelected>>',lambda e:self.draw_events())
        ttk.Label(second,text='Doble análisis: importe y reacción posterior. Sin puntuación de probabilidad ficticia.').pack(side='left',padx=12)
        ttk.Label(fl,textvariable=self.flow_status,padding=(10,5),wraplength=1280).pack(anchor='w')
        ecols=('time','side','amount','part','ratio','price','change','up5','dn5','up30','dn30','up1','dn1','wave','turns','outcome')
        elabel=('HORA MALTA','AGRESOR','USDT AGRESOR','PART. %','ANOM. ×','PRECIO','VELA %','MÁX. +5m %','MÍN. 5m %','MÁX. +30m %','MÍN. 30m %','T +1% min','T −1% min','ONDA 20m %','GIROS 20m','RESULTADO +1%/−1%')
        self.event_tree=self._table(fl,ecols,elabel,[130,80,126,82,80,120,85,95,95,95,95,90,90,90,85,210])
        self.event_tree.bind('<<TreeviewSelect>>',self.select_event)
        detail=ttk.Frame(fl,padding=(8,5));detail.pack(fill='x')
        ttk.Label(detail,textvariable=self.detail_status,wraplength=1120).pack(side='left',fill='x',expand=True)
        ttk.Button(detail,text='INSPECCIONAR aggTrades (1m)',command=self.inspect_trades).pack(side='right',padx=5)
        # Rachas de eventos cercanos para investigar flujo repetido.
        ttk.Label(cl,text='Agrupa episodios del mismo lado separados por un máximo de 30 minutos. '
                  'No prueba que pertenezcan a la misma ballena. Incluye resultado después de la ÚLTIMA compra/venta.',
                  padding=9,wraplength=1260).pack(anchor='w')
        self.cluster_tree=self._table(cl,('side','start','end','count','amount','elapsed','price','up60','down60','first'),
            ('LADO','INICIO MALTA','ÚLTIMA MALTA','EVENTOS','USDT ACUM.','DURACIÓN min','CAMBIO PRECIO %','MÁX. POST 60m %','MÍN. POST 60m %','QUÉ LLEGÓ PRIMERO'),
            [90,145,145,95,165,115,135,145,145,220])
        # Movimientos reales y duración, no supuestas señales.
        ttk.Label(mv,text='Mayores movimientos de cierre a cierre en ventanas de 1, 5, 15 y 60 minutos. Se separan ventanas superpuestas; histórico, NO pronóstico.',padding=8).pack(anchor='w')
        mcols=('type','min','start','end','change','startp','endp','usdt','buyers')
        mlabels=('MOVIMIENTO','DURACIÓN min','INICIO MALTA','FINAL MALTA','CAMBIO %','PRECIO INICIO','PRECIO FINAL','VOL. USDT','COMPRA %')
        self.moves_tree=self._table(mv,mcols,mlabels,[195,130,150,150,130,140,140,155,100])
        # Transparencia de datos y scanner original.
        ttk.Label(cx,text='Lectura del escáner original (sus fórmulas se preservan sin cambio):',padding=(10,8)).pack(anchor='w')
        self.scanner_tree=self._table(cx,('tf','phase','side','force','fer','speed','v','rvol','imb','price','utc'),
            ('TF','FASE','DIRECCIÓN','FUERZA /100','FER /100','RAPIDEZ','VEL %/min','RVOL ×','TAKER IMB.','PRECIO','VELA UTC'),
            [65,105,95,110,100,130,105,95,110,120,100],height=6)
        ttk.Button(cx,text='ACTUALIZAR DATOS DEL ESCÁNER',command=self.draw_scanner).pack(anchor='w',padx=10)
        self.notes=tk.Text(cx,height=12,wrap='word',font=('Segoe UI',10),background='#f7fafd',relief='flat',padx=12,pady=12)
        self.notes.pack(fill='both',expand=True,padx=8,pady=8)
        self.notes.insert('1.0',
            'FUENTE: Binance USD-M Futures; datos de mercado públicos, sin claves API.\n\n'
            '«Compras de ballenas» = proxy de compras agresivas ejecutadas. NO identifica participantes, wallets ni si la misma entidad compró y vendió. '
            'Una compra agresiva puede ser cierre de un short y no acumulación.\n\n'
            'ANOMALÍA: importe agresor del minuto / mediana de importes del mismo lado en las 120 velas previas; '
            'los mínimos son exploratorios. Si faltan al menos 30 minutos positivos de referencia, la anomalía es N/D.\n\n'
            'REACCIÓN: máximo/mínimo de los minutos estrictamente POSTERIORES al cierre que detectó el evento; '
            'primero +1% o −1% en 60m. Si ambos objetivos se tocan en la misma vela, el orden es DESCONOCIDO. '
            'El resultado puede estar PENDIENTE cuando faltan velas futuras.\n\n'
            'ONDAS: amplitud precio máx./mín. y número de giros de los 20 minutos anteriores; no confirma manipulación.\n\n'
            'GRAFICO: OHLCV auténtico del intervalo elegido. 1w = velas semanales, no historial semanal de compras 1m. '
            'La hora de consulta está en Malta; los registros de Binance se guardan en UTC.\n\n'
            'AGGTRADES: cuando están disponibles, identifican timestamp y lado agresor; '
            'no contienen identidad. La API puede limitar operaciones muy activas, por lo que se avisa si la descarga queda incompleta.\n\n'
            'EXPORTAR: ZIP incluye eventos, rachas, movimientos, 1m, SVG y un informe HTML autónomo que puedes subir al chat.\n\n'
            'TP/SL: niveles técnicos hipotéticos anclados al último cierre; costes ida+vuelta configurables. La frecuencia de TP antes que SL usa episodios históricos sin solapamiento y no es una probabilidad validada. El tiempo mostrado corresponde solo a los casos que alcanzaron TP.\n\n'
            'RIESGO: este módulo NO abre órdenes ni predice pumps; el volumen extremo también aparece en máximos, liquidaciones y markdowns. '
            'No confundir correlación con causalidad; validar eventos negativos, costes y pruebas fuera de muestra.')
        self.notes.configure(state='disabled')
        tphead=ttk.Frame(tp,padding=(13,12));tphead.pack(fill='x')
        ttk.Label(tphead,text='TP1 / TP2 / TP3 Y SL · INVESTIGACIÓN DE NIVELES',
                  font=('Segoe UI',14,'bold')).pack(anchor='w')
        ttk.Label(tphead,text='Entrada = cierre de la última vela del timeframe seleccionado. No es precio de ejecución garantizado. '
                  'Resultados históricos: barreras TP/SL comparables en unidades ATR; no probabilidades calibradas.',
                  wraplength=1140,foreground='#566b7d').pack(anchor='w',pady=(6,0))
        tpf=ttk.Frame(tp);tpf.pack(fill='both',expand=True,padx=13,pady=(0,10))
        self.tp_detail=tk.Text(tpf,wrap='word',font=('Segoe UI',11),background='#f5f8fc',
             foreground='#203449',padx=16,pady=14,spacing3=6,relief='flat',state='disabled')
        tp_scroll=ttk.Scrollbar(tpf,orient='vertical',command=self.tp_detail.yview)
        self.tp_detail.configure(yscrollcommand=tp_scroll.set)
        self.tp_detail.pack(side='left',fill='both',expand=True)
        tp_scroll.pack(side='right',fill='y')
        self._style_technical_text(self.tp_detail,12)
        self._populate_tp_detail()
        self.draw_scanner()

    def _table(self,parent,cols,labels,widths,height=12):
        f=ttk.Frame(parent);f.pack(fill='both',expand=True,padx=8,pady=4)
        tr=ttk.Treeview(f,columns=cols,show='headings',height=height,selectmode='browse')
        for c,l,w in zip(cols,labels,widths):
            tr.heading(c,text=l)
            tr.column(c,width=w,minwidth=60,anchor='w' if c in ('time','side','type','start','end','phase','outcome','tf') else 'e')
        tr.tag_configure('BUY',background='#dff6eb')
        tr.tag_configure('SELL',background='#ffe5e8')
        y=ttk.Scrollbar(f,orient='vertical',command=tr.yview)
        x=ttk.Scrollbar(f,orient='horizontal',command=tr.xview)
        tr.configure(yscrollcommand=y.set,xscrollcommand=x.set)
        f.grid_columnconfigure(0,weight=1);f.grid_rowconfigure(0,weight=1)
        tr.grid(row=0,column=0,sticky='nsew');y.grid(row=0,column=1,sticky='ns');x.grid(row=1,column=0,sticky='ew')
        return tr

    def _focus_ms(self):
        if self.live_mode.get():
            self._sync_live_date_time()
            return int(time.time()*1000)
        day=dt.date.fromisoformat(self.date.get().strip())
        parts=[int(i) for i in self.hour.get().strip().split(':')]
        if len(parts) not in (2,3):raise ValueError('Formato hora: HH:MM o HH:MM:SS (Malta).')
        hour,minu=parts[:2];sec=parts[2] if len(parts)==3 else 0
        if hour not in range(24) or minu not in range(60) or sec not in range(60):
            raise ValueError('Hora de Malta inválida (HH:MM o HH:MM:SS).')
        return int(dt.datetime.combine(day,dt.time(hour,minu,sec),TZ).timestamp()*1000)

    def _range(self):
        day=dt.date.fromisoformat(self.date.get().strip())
        days=self.days.get()
        end=dt.datetime.combine(day+dt.timedelta(days=1),dt.time(0),TZ)
        start=dt.datetime.combine(day-dt.timedelta(days=days-1),dt.time(0),TZ)
        # No solicitar velas del futuro; solo datos cerrados.
        end_ms=min(int(end.timestamp()*1000),int(time.time()*1000)//60000*60000)
        start_ms=int(start.timestamp()*1000)
        if start_ms>=end_ms:raise ValueError('El período de análisis está en el futuro.')
        return start_ms,end_ms

    def _validate_options(self):
        min_usdt=float(self.min_usdt.get());multiple=float(self.multiple.get());share=float(self.share.get())/100
        if min_usdt<0 or multiple<0 or share<0 or share>1:raise ValueError('Umbrales fuera de rango')
        return min_usdt,multiple,share

    def _start(self,name,func):
        def task():
            try:self.tasks.put((name,func(),None))
            except Exception as ex:self.tasks.put((name,None,str(ex)))
        threading.Thread(target=task,daemon=True,name='ArcanaQuant-'+name).start()

    def _activity_start(self,kind,message):
        self._activity_kind=kind
        self.activity_text.set('● '+message)
        self.activity_indicator.start(12)

    def _activity_finish(self,kind,message):
        if self._activity_kind!=kind:return
        self._activity_kind=None
        self.activity_indicator.stop()
        self.activity_text.set('● '+message)

    def manual_refresh_chart(self):
        if self.busy_chart:
            self.refresh_chart()  # Mantener la actualización pendiente existente.
            self._activity_start('chart','ACTUALIZACIÓN EN COLA…')
            return
        self._activity_start('chart','ACTUALIZANDO GRÁFICO…')
        self.refresh_chart()
        if not self.busy_chart:
            self._activity_finish('chart','NO INICIADO · revisa fecha/hora')

    def manual_recalculate_tp(self):
        if self._manual_tp_running:return
        self._manual_tp_running=True
        self._activity_start('tp','RECALCULANDO TP/SL…')
        # Dejar que Tkinter pinte el indicador antes del cálculo sin cambiar la fórmula.
        self.root.after(40,self._execute_manual_tp)

    def _execute_manual_tp(self):
        try:
            self.draw_chart()
            if not self.chart_bars:
                message='SIN VELAS · actualiza gráfico'
            elif self.tp_plan is None:
                message='TP/SL NO DISPONIBLE · revisa parámetros'
            else:
                message='TP/SL RECALCULADO · '+dt.datetime.now(TZ).strftime('%H:%M:%S')
        except Exception as exc:
            message='ERROR RECALCULANDO TP/SL'
            try:self.chart_status.set('Error al recalcular TP/SL: '+str(exc)[:240])
            except Exception:pass
        finally:
            self._manual_tp_running=False
            self._activity_finish('tp',message)

    def refresh_chart(self):
        if not self.alive:return
        if self.busy_chart:
            self._pending_tf=True
            self.chart_status.set('Descarga en curso · se volverá a actualizar cuando termine…')
            return
        try:focus=self._focus_ms()
        except Exception as e:messagebox.showerror('Fecha/hora',str(e),parent=self.root);return
        tf=self.chart_tf.get();self.busy_chart=True
        live=self.live_mode.get()
        previous=(list(self.chart_bars) if live and getattr(self,'_last_chart_tf',None)==tf
                  and self.chart_data_source.startswith('API pública Binance Futures')
                  and self.chart_bars and focus-(self.chart_bars[-1]['t']+TF_MS[tf])<=3*TF_MS[tf]
                  else [])
        self.chart_status.set('Actualizando velas '+tf+' de '+self.symbol+'…')
        self._start('chart',lambda:self._fetch_chart(tf,focus,live=live,previous=previous,include_open=live))

    def _fetch_chart(self,tf,focus,live=False,previous=None,include_open=False):
        """Cerradas para análisis, vela abierta separada para lectura del mercado en vivo.

        Por compatibilidad, si include_open=False conserva el resultado de tres elementos.
        No utiliza la vela parcial en patrones confirmados ni en el TP/SL.
        """
        n=1200 if tf in ('1m','5m','15m') else (600 if tf=='1h' else 104)
        old=list(previous or [])
        if live and len(old)>=30:
            n=min(n,8)  # Incremental: no descargar 1200 velas cada 5s.
        now=int(time.time()*1000)
        end=now if live else min(now,focus)-1
        fallback=None
        if self.local_bars and not live:
            agg=aggregate_bars(self.local_bars,tf)
            within=[v for v in agg if v['t']+TF_MS[tf]<=focus]
            if within and min(abs(v['t']-focus) for v in within)<TF_MS[tf]*max(3,n//2) and len(within)>=(1 if tf=='1w' else 2):
                fallback=(tf,within[-n:],'Archivo histórico local')
                if tf!='1w' or len(within)>=20 or self.request_callback is None:
                    return (*fallback,None) if include_open else fallback
        try:
            data=self.app_module_request('/fapi/v1/klines',{'symbol':self.symbol,'interval':tf,'endTime':end,'limit':n})
        except Exception:
            if fallback:
                return (*fallback,None) if include_open else fallback
            raise
        recent=normalize_bars(data)
        # El candle parcial NO debe entrar en la caché de las cerradas.
        provisional=None
        if live:
            active=[r for r in recent if r['t']<=now<r['t']+TF_MS[tf]]
            if active:provisional=active[-1]
        closed=[r for r in recent if r['t']+TF_MS[tf]<=min(now,focus)]
        if live and old:
            closed=sorted({r['t']:r for r in (old+closed)}.values(),key=lambda r:r['t'])
        if live:closed=closed[-1200:]
        result=(tf,closed,'API pública Binance Futures')
        return (*result,provisional) if include_open else result

    def app_module_request(self,path,params):
        # Reusar el mismo cliente HTTP del escáner, suministrado por la app.
        if self.request_callback is None:raise RuntimeError('Falta cliente de Binance del escáner original')
        return self.request_callback(path,params)

    def refresh_flow(self):
        if self.busy_flow or not self.alive:return
        try:
            a,b=self._range();self._validate_options()
        except Exception as ex:messagebox.showerror('Período/umbrales',str(ex),parent=self.root);return
        self.busy_flow=True;self.flow_status.set('Cargando velas 1m del período seleccionado. El escáner original sigue funcionando…')
        self._start('flow',lambda:self._fetch_flow(a,b))

    def _fetch_flow(self,start,end):
        if self.local_bars:
            bars=[v for v in self.local_bars if start<=v['t']<end]
            if bars:
                extra=[v for v in self.local_bars if start-120*60000<=v['t']<start]
                return bars,extra,'Archivo histórico local'
        result=[];pos=max(0,start-120*60000)
        max_loops=18
        for i in range(max_loops):
            if pos>=end:break
            data=self.app_module_request('/fapi/v1/klines',{'symbol':self.symbol,'interval':'1m',
                         'startTime':pos,'endTime':end-1,'limit':1500})
            chunk=normalize_bars(data)
            if not chunk:break
            result.extend(chunk)
            next_pos=chunk[-1]['t']+60000
            if next_pos<=pos:break
            pos=next_pos
            if len(chunk)<1500:break
        result=normalize_bars([[v['t'],v['o'],v['h'],v['l'],v['c'],0,0,v['q'],v['n'],0,v['b']] for v in result])
        return [v for v in result if start<=v['t']<end],[v for v in result if v['t']<start], 'API pública Binance Futures'

    def recalculate(self):
        if self.busy_flow:return
        if not self.flow_bars:
            messagebox.showinfo('Sin datos','Primero carga el período o abre un archivo histórico.',parent=self.root);return
        try:settings=self._validate_options()
        except Exception as ex:messagebox.showerror('Umbrales',str(ex),parent=self.root);return
        self.busy_flow=True;self.flow_status.set('Recalculando anomalías y movimientos sin descargar datos…')
        self._start('analysis',lambda:self._analyze(self.flow_bars,settings))

    def _analyze(self,bars,settings):
        events=study_flow(bars,*settings)
        return events,study_moves(bars),study_clusters(events,bars)

    def open_historical_file(self):
        p=filedialog.askopenfilename(title='Archivo Binance histórico (acepta ZIP PARA_CHAT)',
            filetypes=[('Binance klines (ZIP, JSON, CSV)','*.zip *.json *.csv'),('Todos los archivos','*.*')],parent=self.root)
        if not p:return
        self.live_mode.set(False);self.chart_loaded_ms=0
        self.status.set('Leyendo ZIP histórico en segundo plano…')
        self._start('file',lambda:(p,load_local_bars(p,self.symbol)))

    def _poll(self):
        if not self.alive:return
        try:
            while True:
                name,value,error=self.tasks.get_nowait()
                if name=='market_pair':
                    self.pair_busy=False
                    if self.live_mode.get():
                        detail = 'Sin datos comparables · revisa la disponibilidad del par' if error else str(value)
                        self.pair_status.set(f'Spot–Futures · {detail}')
                elif name=='chart':
                    self.busy_chart=False
                    self._activity_finish('chart',('ERROR AL ACTUALIZAR' if error else 'GRÁFICO ACTUALIZADO · '+dt.datetime.now(TZ).strftime('%H:%M:%S')))
                    if not error:
                        tf,bars,src=value[:3]
                        provisional=value[3] if len(value)>3 else None
                        # Descartar resultados de otra temporalidad que llegó tarde.
                        if tf==self.chart_tf.get():
                            self.chart_bars=bars;self._last_chart_tf=tf
                            self.live_candle=provisional if self.live_mode.get() else None
                            self.live_candle_tf=tf if self.live_candle else None
                            now_ms=int(time.time()*1000)
                            # Una respuesta HTTP exitosa NO prueba que Binance devolvió datos recientes.
                            # Si falta actividad durante demasiado tiempo, no marcar gráfico como vigente.
                            newest_end=(bars[-1]['t']+TF_MS[tf]) if bars else 0
                            market_recent=bool(bars and now_ms-newest_end<=max(90000,2*TF_MS[tf]))
                            self.chart_loaded_ms=now_ms if bars and (not self.live_mode.get() or market_recent) else 0
                            self.chart_data_source=src
                            fetched=dt.datetime.now(TZ).strftime('%H:%M:%S')
                            if self.live_mode.get():
                                if provisional:
                                    price_change=(provisional['c']/provisional['o']-1)*100 if provisional['o'] else 0
                                    self.live_price_status.set(f'EN VIVO · {self.symbol} · {provisional["c"]:.8g} USDT  |  vela {tf} en formación  |  {price_change:+.3f}% desde su apertura  |  actualización {fetched} Malta')
                                elif bars:
                                    self.live_price_status.set(f'EN VIVO · {self.symbol} · última vela CERRADA {bars[-1]["c"]:.8g} USDT · todavía sin vela abierta · {fetched} Malta')
                                candle=(f' · VELA ABIERTA {local_stamp(provisional["t"])}: '
                                        f'precio {provisional["c"]:.8g} · '
                                        f'BUY {provisional["b"]:,.0f} / SELL {provisional["s"]:,.0f} USDT'
                                        if provisional else ' · esperando primera operación de la vela actual')
                                self.chart_status.set(f'EN VIVO · {len(bars)} velas cerradas {tf} · consultado {fetched} Malta'+candle+
                                                      ' · patrones y TP/SL sobre velas CERRADAS')
                            else:
                                self.live_price_status.set(f'HISTÓRICO · {self.symbol} · cotización NO en vivo · {fetched} Malta')
                                self.chart_status.set(f'HISTÓRICO · {len(bars)} velas {tf} · {src} · hora focal fija · consulta {fetched}')
                            if self.live_mode.get() and not market_recent:
                                self.live_price_status.set('DATOS ATRASADOS · Binance no devolvió velas recientes; no utilices estos niveles como cotización actual')
                                self.chart_status.set('DATOS ATRASADOS · última vela cerrada: '+(local_stamp(bars[-1]['t']) if bars else 'N/D')+' · NO se ha validado frescura')
                            self.draw_chart()
                            if self.live_mode.get() and market_recent and self.request_callback:
                                minute = (now_ms-2_000)//60_000*60_000
                                if minute!=self.pair_minute and not self.pair_busy:
                                    self.pair_minute,self.pair_busy = minute,True
                                    self._start('market_pair',lambda latest=minute: technical_confirmation(
                                        self.symbol,self.app_module_request,latest))
                            elif not self.live_mode.get():
                                self.pair_minute = None
                                self.pair_status.set('Spot–Futures · Solo disponible con datos en vivo')
                    else:
                        self.pair_status.set('Spot–Futures · Gráfico sin actualización')
                        self.live_price_status.set('SIN ACTUALIZACIÓN · conexión pública de Binance no disponible')
                        self.chart_status.set('NO ACTUALIZADO · Error de Binance: '+error[:260])
                    if self._pending_tf:
                        self._pending_tf=False
                        self.root.after(5,self.refresh_chart)
                elif name=='flow':
                    self.busy_flow=False
                    if not error:
                        visible,extra,src=value
                        self.flow_bars=extra+visible;self.source=src
                        self.status.set(f'{self.symbol} · {src} · {len(visible)} velas del intervalo; {len(extra)} de referencia')
                        if self.flow_bars:self.recalculate()
                        else:self.flow_status.set('No hay velas para esas fechas. Comprueba el listado del contrato.')
                    else:self.flow_status.set('Error al consultar Binance: '+error[:260])
                elif name=='analysis':
                    self.busy_flow=False
                    if not error:
                        self.events,self.moves,self.clusters=value
                        nbuy=sum(x['side']=='COMPRA' for x in self.events)
                        nsell=len(self.events)-nbuy
                        self.flow_status.set(f'{len(self.flow_bars)} velas en memoria · {nbuy} minutos compradores anómalos, {nsell} vendedores · fuente: {self.source}. '
                            'El precio futuro se mide tras el CIERRE del evento; N/D si hay historial insuficiente.')
                        self.draw_events();self.draw_moves();self.draw_clusters();self.draw_chart()
                    else:self.flow_status.set('Fallo en cálculo: '+error[:260])
                elif name=='file':
                    if not error:
                        p,bars=value
                        if not bars:messagebox.showerror('Archivo sin datos','No se encontraron velas 1m en este ZIP/JSON/CSV.',parent=self.root)
                        else:
                            self.local_bars=bars;self.local_source_path=p
                            # La fecha del fichero Binance es UTC; no confundirla con la fecha local tras medianoche.
                            date=dt.datetime.fromtimestamp(bars[-1]['t']/1000,UTC).date()
                            self.date.set(date.isoformat())
                            days=min(7,max(1,(bars[-1]['t']-bars[0]['t'])//86400000+1))
                            self.days.set(days)
                            self.source='Archivo histórico local: '+Path(p).name
                            self.status.set(f'Cargadas {len(bars)} velas 1m · {local_stamp(bars[0]["t"])} a {local_stamp(bars[-1]["t"])} Malta')
                            # Analizar la cobertura COMPLETA del ZIP sin perder horas por el cambio UTC/Malta.
                            self.flow_bars=bars
                            self.recalculate()
                            self.refresh_chart()
                    else:messagebox.showerror('Error de lectura',error[:500],parent=self.root)
                elif name=='trades':
                    if not error:self._show_trades(value)
                    else:messagebox.showerror('aggTrades',error[:400],parent=self.root)
        except queue.Empty:pass
        try:self.root.after(160,self._poll)
        except tk.TclError:self.alive=False

    def _size_chart_pane(self):
        """Proporción inicial: un gráfico ancho y una ficha de 350-385 píxeles."""
        try:
            if not self.alive or not self.chart_pane.winfo_exists():return
            width=self.chart_pane.winfo_width()
            if width>760:self.chart_pane.sashpos(0,max(460,int(width*.56)))
        except (tk.TclError,AttributeError):pass

    @staticmethod
    def _style_technical_text(widget,base=10):
        widget.configure(font=('Segoe UI',base))
        widget.tag_configure('section',font=('Segoe UI',base+1,'bold'),foreground='#193e64',
                             spacing1=5,spacing3=2)
        widget.tag_configure('header',font=('Segoe UI',base+1,'bold'),foreground='#172f47')
        widget.tag_configure('value',font=('Consolas',base+1,'bold'),foreground='#182d47',
                             spacing1=1,spacing3=2)
        widget.tag_configure('positive',font=('Segoe UI',base,'bold'),foreground='#078064')
        widget.tag_configure('negative',font=('Segoe UI',base,'bold'),foreground='#b13d4c')
        widget.tag_configure('muted',font=('Segoe UI',max(9,base-1)),foreground='#566b7d')
        widget.tag_configure('warning',font=('Segoe UI',max(9,base-1)),foreground='#8f5713')
        widget.tag_configure('body',font=('Segoe UI',base),foreground='#203449')

    def adjust_technical_font(self,delta):
        self.tech_font_size=max(9,min(15,self.tech_font_size+int(delta)))
        self._style_technical_text(self.tech_text,self.tech_font_size)

    def _tp_settings(self):
        # Si el usuario está editando un campo (vacío temporalmente), no
        # bloquear el gráfico ni reinterpretar un valor incompleto.
        try:
            cost=float(self.tp_cost.get().replace(',','.'))
            horizon=int(self.tp_horizon.get())
            if not 0<=cost<=5 or not 3<=horizon<=100:raise ValueError
            return cost,horizon
        except (TypeError,ValueError):
            return None,None

    def _populate_tp_detail(self):
        if not hasattr(self,'tp_detail') or not self.tp_detail.winfo_exists():return
        w=self.tp_detail;w.configure(state='normal');w.delete('1.0','end')
        def add(txt,tag='body'):w.insert('end',str(txt)+'\n',tag)
        def head(txt):add('\n'+txt,'section')
        plan=self.tp_plan
        if not plan:
            add('Seleccione una moneda y una temporalidad con velas cerradas.','muted')
        elif not plan.get('entry'):
            add('TP/SL: '+plan.get('status','Sin datos'),'warning')
            for note in plan.get('warnings',[]):add(note,'warning')
        else:
            tf=plan['tf'];side=plan['side']
            head(f'{side} · {self.symbol} · {tf} · {plan["status"]}')
            add(f'Última vela cerrada: {local_stamp(plan["asof"])} Malta','muted')
            add(f'Entrada de referencia: {plan["entry"]:.8g} USDT','value')
            add(f'ATR: {plan["atr"]:.8g} · Costes ida+vuelta: {plan["cost_pct"]:.3f}% · Horizonte: {plan["horizon"]} velas ({plan["horizon_minutes"]} min)','body')
            stop=plan['sl'];head('STOP LOSS TÉCNICO')
            add(f'SL: {stop["price"]:.8g} USDT','negative')
            add(f'Origen: {stop["source"]} · Pérdida bruta {stop["gross_loss_pct"]:.3f}% · Pérdida neta estimada {stop["net_loss_pct"]:.3f}%','body')
            for target in plan['targets']:
                head(target['name']+' · '+target['source'])
                add(f'Objetivo: {target["price"]:.8g} USDT','positive')
                add(f'Beneficio bruto: +{target["gross_gain_pct"]:.3f}% · Neto supuesto: {target["net_gain_pct"]:+.3f}% · B/R neto: {target["rr_net"]:.2f}','body')
                hist=target['stats']
                if hist['status']=='EXPLORATORIO':
                    add(f'Frecuencia histórica TP primero en {plan["horizon"]} velas: {100*hist["observed_fraction"]:.1f}% ({hist["wins"]}/{hist["n"]} episodios).','header')
                    low,high=hist['ci95'];add(f'Intervalo Wilson descriptivo 95%: {100*low:.1f}%–{100*high:.1f}%','muted')
                    if target['estimated_minutes'] is not None:
                        add(f'Tiempo mediano ENTRE LOS CASOS QUE ALCANZARON TP: {target["estimated_minutes"]:g} minutos','muted')
                    add(f'Otros desenlaces: SL primero {hist["losses"]}; ninguno {hist["censored"]}; misma vela ambiguo {hist["ambiguous"]}.','muted')
                else:add('Frecuencia NO DISPONIBLE: '+hist.get('reason','Muestra insuficiente'),'warning')
            head('ADVERTENCIAS Y VALIDACIÓN')
            add('No existe señal de entrada. Los TP y SL dependen del precio de entrada, volatilidad y niveles históricos.','warning')
            add('Frecuencia retrospectiva con ventanas históricas no superpuestas; NO prueba de probabilidad futura ni backtest de ejecución.','warning')
            add('Si TP y SL se alcanzan en la misma vela, el orden es indeterminado y se excluye de la frecuencia.','muted')
            for warn in plan.get('warnings',[]):add('• '+warn,'muted')
        w.configure(state='disabled')

    def _draw_tp_levels(self,canvas,y,left,right,top,bottom):
        plan=self.tp_plan
        if not plan or not plan.get('entry') or not self.overlay_layers.get('tpsl',tk.BooleanVar(value=False)).get():return
        # Cortas líneas en el último tercio del gráfico; no invaden volumen.
        lines=[('ENTRADA',plan['entry'],'#e2e8f0'),('SL',plan['sl']['price'],'#fb7185')]
        lines.extend((t['name'],t['price'],'#4ade80') for t in plan['targets'])
        occupied=[]
        for name,price,color in lines:
            py=y(price)
            if not top+10<=py<=bottom-10:continue
            canvas.create_line(left+(right-left)*.65,py,right-2,py,fill=color,width=1.6,
                               dash=(6,4) if name!='ENTRADA' else (2,3),tags='tp_sl_overlay')
            label_y=py-8
            while any(abs(label_y-z)<14 for z in occupied):label_y+=14
            label_y=max(top+9,min(bottom-8,label_y));occupied.append(label_y)
            if abs(label_y-py)>12:
                canvas.create_line(right+3,py,right+3,label_y,fill=color,dash=(2,3),tags='tp_sl_overlay')
            canvas.create_text(right+7,label_y,anchor='w',text=name,
                         fill=color,font=('Segoe UI',9,'bold'),tags='tp_sl_overlay')

    def _populate_technical_text(self,widget,analysis,reason=None):
        """Ficha estructurada y desplazable. Nada de texto técnico sobre las velas."""
        if not widget.winfo_exists():return
        previous_scroll=widget.yview()[0] if widget.get('1.0','end-1c').strip() else 0.0
        widget.configure(state='normal')
        widget.delete('1.0','end')
        def add(s,tag='body'):
            widget.insert('end',str(s)+'\n',tag)
        def section(title):
            add(title.upper(),'section')
        if reason:
            section('Estado de la lectura')
            add(reason,'warning')
        elif not analysis or not analysis.get('sufficient'):
            section('Datos del gráfico')
            add((analysis or {}).get('summary','Esperando velas y análisis de esta temporalidad.'),'muted')
            for warning in (analysis or {}).get('warnings',[]):add('Aviso: '+warning,'warning')
        else:
            tf=analysis.get('tf',self.chart_tf.get())
            scenario=analysis.get('scenario',{})
            state=scenario.get('state','SIN CONCLUSIÓN')
            section('1 · Estado actual')
            add('Temporalidad: '+str(tf),'header')
            when=analysis.get('asof')
            if when:add('Última vela: '+local_stamp(when)+' · Malta','muted')
            sttag='positive' if 'ALCISTA' in state else ('negative' if 'BAJISTA' in state else 'header')
            add(state,sttag)
            add(f"Velas estudiadas: {analysis.get('bars',0)}",'muted')
            section('2 · Rupturas y niveles')
            if scenario:
                add('Resistencia de decisión','header')
                add(f"{scenario['up_level']:.8g} USDT",'value')
                add('Confirmación: '+scenario['up_condition'],'muted')
                add('Soporte de decisión','header')
                add(f"{scenario['down_level']:.8g} USDT",'value')
                add('Confirmación: '+scenario['down_condition'],'muted')
            levels=analysis.get('levels',[])
            if levels:
                add('Zonas detectadas:','header')
                for item in levels[:10]:
                    ico='SOPORTE' if item['kind']=='support' else 'RESISTENCIA'
                    add(f"{ico}  {item['price']:.8g} USDT",'positive' if item['kind']=='support' else 'negative')
                    add(f"{item['label']} · {item['status']}",'muted')
            else:add('Sin niveles locales suficientemente definidos.','muted')
            section('3 · TP / SL y riesgo')
            plan=self.tp_plan
            if plan and plan.get('entry'):
                add(f"Escenario {plan['side']} · Entrada de referencia {plan['entry']:.8g} USDT",'header')
                add(f"SL {plan['sl']['price']:.8g} USDT · {plan['sl']['source']}",'negative')
                for t in plan['targets']:
                    add(f"{t['name']}: {t['price']:.8g} USDT · neto {t['net_gain_pct']:+.3f}% · B/R {t['rr_net']:.2f}",'positive')
                    st=t['stats']
                    if st['status']=='EXPLORATORIO':
                        add(f"Frecuencia histórica TP primero: {100*st['observed_fraction']:.1f}% (n={st['n']}) · Tiempo mediano de los aciertos: "
                            + (f"{t['estimated_minutes']:g} min" if t['estimated_minutes'] is not None else 'N/D'),'muted')
                    else:add(f"Frecuencia histórica: N/D · {st['reason']}",'warning')
                add('Coste ida/vuelta supuesto '+f"{plan['cost_pct']:.2f}%"+' · No es señal de entrada.','muted')
                add('Detalles de la muestra y tiempos en la pestaña TP / SL.','muted')
            else:add('TP/SL requiere velas completas y análisis estructural.','muted')
            section('4 · Figuras geométricas')
            shapes=analysis.get('shapes',[])
            if shapes:
                for item in shapes[:14]:
                    add('• '+item.get('kind','Figura'),'header')
                    extra=[]
                    if item.get('status'):extra.append(item['status'])
                    if item.get('compression') is not None:extra.append(f"compresión {item['compression']:.1f}%")
                    if item.get('pole_pct') is not None:extra.append(f"impulso {item['pole_pct']:+.2f}%")
                    if extra:add(' · '.join(extra),'muted')
                if len(shapes)>14:add(f"Otras {len(shapes)-14} figuras en el informe exportado.",'muted')
            else:add('No se ha confirmado una figura geométrica destacable.','muted')
            section('4 · Canal y ondas')
            metrics=analysis.get('metrics',{})
            if 'regression_slope_pct_per_candle' in metrics:
                add('Pendiente del eje de regresión','header')
                add(f"{metrics['regression_slope_pct_per_candle']:+.5f} % por vela",'value')
                add('Bandas de regresión','header')
                add(f"Superior: {metrics.get('channel_upper',0):.8g} USDT",'body')
                add(f"Inferior: {metrics.get('channel_lower',0):.8g} USDT",'body')
            if 'wave_median_pct' in metrics:
                add(f"Amplitud mediana de ondas: {metrics['wave_median_pct']:.3f} %",'body')
            add(f"Extremos confirmados: {len(analysis.get('waves',[]))}",'muted')
            if analysis.get('pivots'):
                section('5 · Pivotes del día previo (UTC)')
                p=analysis['pivots']
                add('Referencia: '+p['date'],'muted')
                for key in ('PP','R1','S1','R2','S2'):
                    add(f"{key}: {p[key]:.8g} USDT",'body')
            section('Interpretación y límites')
            add('Los trazos son hipótesis geométricas, no órdenes de entrada ni probabilidades calibradas.','muted')
            for warning in analysis.get('warnings',[]):add('• '+warning,'warning')
        widget.configure(state='disabled')
        widget.yview_moveto(previous_scroll)

    def open_technical_report(self):
        """Lectura a pantalla separada sin impedir que siga abierto el laboratorio."""
        if not self.alive:return
        win=tk.Toplevel(self.root)
        win.title(f'Lectura técnica ampliada · {self.symbol} · {self.chart_tf.get()}')
        win.geometry('730x650');win.minsize(470,360)
        ttk.Label(win,text=f'{self.symbol} · ANÁLISIS TÉCNICO · {self.chart_tf.get()}',
                  font=('Segoe UI',15,'bold'),padding=(15,12)).pack(anchor='w')
        f=ttk.Frame(win);f.pack(fill='both',expand=True,padx=12,pady=(0,12))
        text=tk.Text(f,wrap='word',font=('Segoe UI',11),padx=18,pady=15,
                     background='#f5f8fc',relief='flat')
        scr=ttk.Scrollbar(f,orient='vertical',command=text.yview)
        text.configure(yscrollcommand=scr.set)
        text.pack(side='left',fill='both',expand=True);scr.pack(side='right',fill='y')
        self._style_technical_text(text,max(self.tech_font_size,11))
        self._populate_technical_text(text,self.technical_result)
        install_touchpad_scroll(win)

    def draw_chart(self):
        canvas=self.canvas
        if not self.alive or not canvas.winfo_exists():return
        w=canvas.winfo_width();h=canvas.winfo_height()
        if w<110 or h<110:return
        canvas.delete('all')
        active=(self.live_candle if self.live_mode.get() and self.live_candle_tf==self.chart_tf.get() else None)
        if active and self.chart_bars and active['t']<=self.chart_bars[-1]['t']:
            active=None
        closed_visible=self.chart_bars[-max(1,self.nvisible.get()-(1 if active else 0)):]
        bars=closed_visible+([active] if active else [])
        if not bars:
            self.technical_result={}
            self.tp_plan=None;self._populate_tp_detail()
            self.technical_status.set('Esperando velas cerradas de esta temporalidad.')
            canvas.create_text(w//2,h//2,text='Sin velas: comprueba conexión o carga un ZIP histórico',fill=COLORS['text'],font=('Segoe UI',12))
            self._populate_technical_text(self.tech_text,None)
            return
        left,right,top,bottom=78,w-78,28,int(h*.69)
        volume_top=int(h*.78);volume_bottom=h-44
        allhigh=max(v['h'] for v in bars);alllow=min(v['l'] for v in bars)
        pad=max(allhigh-alllow,allhigh*.0003)*.08
        high=allhigh+pad;low=alllow-pad
        step=(right-left)/len(bars);bw=max(1,min(11,step*.65))
        y=lambda p:top+(high-p)/(high-low)*(bottom-top)
        canvas.create_rectangle(0,0,w,h,fill=COLORS['panel'],outline='')
        for i in range(6):
            val=low+(high-low)*i/5;yy=y(val)
            canvas.create_line(left,yy,right,yy,fill=COLORS['grid'])
            canvas.create_text(left-8,yy,text=f'{val:.8g}',fill=COLORS['line'],anchor='e',font=('Consolas',9))
        maxvol=max(x['q'] for x in bars) or 1.
        for i,r in enumerate(bars):
            x=left+(i+.5)*step
            col=COLORS['up'] if r['c']>=r['o'] else COLORS['down']
            canvas.create_line(x,y(r['h']),x,y(r['l']),fill=col,width=1)
            ya,yb=y(r['o']),y(r['c'])
            if active is not None and r is active:
                canvas.create_rectangle(x-bw/2,min(ya,yb),x+bw/2,max(ya,yb,min(ya,yb)+1),fill=col,outline='#facc15',width=2,dash=(3,2))
            else:
                canvas.create_rectangle(x-bw/2,min(ya,yb),x+bw/2,max(ya,yb,min(ya,yb)+1),fill=col,outline=col)
            vtop=volume_bottom-(r['q']/maxvol)*(volume_bottom-volume_top)
            canvas.create_rectangle(x-bw/2,vtop,x+bw/2,volume_bottom,fill=col,outline='')
        # Modelos confirmados: recalcular SOLO si cierra una vela o cambia el
        # timeframe/opciones. Las velas provisionales siguen dibujándose cada 5 s
        # pero no provocan un backtest completo ni bloquean la GUI.
        try:
            analysis_key=(self.chart_tf.get(),len(self.chart_bars),
                 self.chart_bars[-1]['t'] if self.chart_bars else None,
                 self.chart_bars[-1]['c'] if self.chart_bars else None,
                 self.chart_bars[-1]['q'] if self.chart_bars else None)
            if self._chart_analysis_key!=analysis_key:
                analysis=analyze_technical(self.chart_bars,self.chart_tf.get())
                self.technical_result=analysis;self._chart_analysis_key=analysis_key
                self.technical_status.set(analysis['summary']+(' · '+analysis['warnings'][0] if analysis.get('warnings') else ''))
                self._populate_technical_text(self.tech_text,analysis)
            else:
                analysis=self.technical_result
            resolved_side=self._resolve_direction_for_analysis(analysis)
            cost,horizon=self._tp_settings()
            plan_key=(analysis_key,self.direction_mode.get(),resolved_side,cost,horizon)
            if self._tp_cache_key!=plan_key:
                if cost is not None and resolved_side:
                    self.tp_plan=build_tpsl_plan(self.chart_bars,analysis,self.chart_tf.get(),resolved_side,cost,horizon)
                else:
                    self.tp_plan=None
                    if cost is None:
                        self.chart_status.set('TP/SL: coste permitido 0–5%; horizonte 3–100 velas. Corrige esos campos.')
                    else:
                        self.chart_status.set('AUTO: dirección técnica no confirmada.')
                self._tp_cache_key=plan_key
                self._populate_tp_detail()
            if analysis.get('sufficient'):
                original_first=max(0,len(self.chart_bars)-len(closed_visible))
                # Convertir anclajes globales en índices de las velas visibles.
                sub=dict(analysis)
                sub['lines']=[dict(o,i0=o['i0']-original_first,i1=o['i1']-original_first) for o in analysis['lines']]
                sub['waves']=[dict(o,i=o['i']-original_first) for o in analysis['waves']]
                sub['annotations']=[dict(o,i=o['i']-original_first) for o in analysis['annotations']]
                lmap={key:var.get() for key,var in self.overlay_layers.items()}
                draw_technical(canvas,bars,sub,lmap,(left,right,top,bottom,step,y),compact=True)
                self._draw_tp_levels(canvas,y,left,right,top,bottom)
        except Exception as ex:
            self.technical_status.set('Error de superposición gráfica (las velas siguen disponibles): '+str(ex)[:120])
            self._populate_technical_text(self.tech_text,None,reason='No fue posible dibujar las figuras: '+str(ex)[:160])
        # Eje de tiempo, 6 marcadores claros en horario de Malta.
        for i in range(6):
            idx=round((len(bars)-1)*i/5);x=left+(idx+.5)*step
            canvas.create_line(x,top,x,volume_bottom,fill='#243149',dash=(2,6))
            canvas.create_text(x,h-7,text=local_stamp(bars[idx]['t']),fill=COLORS['line'],font=('Segoe UI',8))
        canvas.create_text(left,12,anchor='w',text=f'OHLC · {self.symbol} / {self.chart_tf.get()} · Binance Futures USDT-M · Malta',fill=COLORS['text'],font=('Segoe UI',10,'bold'))
        if active is not None:
            canvas.create_text(right,top+11,anchor='e',text=f'EN FORMACIÓN · {active["c"]:.8g} USDT · cambia hasta el cierre',fill='#facc15',font=('Segoe UI',10,'bold'))
        canvas.create_line(left,volume_top-17,right,volume_top-17,fill=COLORS['grid'])
        canvas.create_text(left,volume_top-22,anchor='w',text='VOLUMEN EJECUTADO · USDT · verde: cierre ≥ apertura; rojo: cierre < apertura',
                           fill=COLORS['line'],font=('Segoe UI',8))
        # Superponer las anomalías detectadas desde el cierre de cada vela.
        # En temporalidades mayores se marca el período que contiene la anomalía.
        if self.chart_tf.get()!='1w' and self.events and self.overlay_layers['flow'].get():
            tfms=TF_MS[self.chart_tf.get()]
            event_by_bucket={}
            for event in self.events:
                k=event['t']//tfms*tfms
                event_by_bucket.setdefault(k,[]).append(event)
            marked=0
            for i,r in enumerate(bars):
                matches=event_by_bucket.get(r['t'],[])
                if not matches:continue
                x=left+(i+.5)*step
                if any(ev['side']=='COMPRA' for ev in matches):
                    yy=max(top+5,y(r['h'])-9)
                    canvas.create_polygon(x,yy-5,x-5,yy+3,x+5,yy+3,fill='#facc15',outline='#fff5b8')
                if any(ev['side']=='VENTA' for ev in matches):
                    yy=min(bottom-5,y(r['l'])+9)
                    canvas.create_polygon(x,yy+5,x-5,yy-3,x+5,yy-3,fill='#f472b6',outline='#ffd1e5')
                marked+=1
            if marked and w>610:canvas.create_text(right,12,anchor='e',text='▲ compras  ▼ ventas',fill='#e5c46e',font=('Segoe UI',9))
        self._chart_draw_meta=(left,step,bars)

    def chart_click(self,event):
        if not hasattr(self,'_chart_draw_meta'):return
        left,step,bars=self._chart_draw_meta
        idx=int((event.x-left)/step)
        if not 0<=idx<len(bars):return
        v=bars[idx];p=100*v['b']/v['q'] if v['q'] else 0
        self.candle_info.set(('VELA ABIERTA / PROVISIONAL · ' if self.live_candle is not None and v is self.live_candle else 'VELA CERRADA · ')+f'{local_stamp(v["t"])} Malta | UTC {utc_stamp(v["t"])} | O {v["o"]:.8g}  H {v["h"]:.8g}  L {v["l"]:.8g}  C {v["c"]:.8g} '
          f'| Vol {v["q"]:,.2f} USDT | Compra agresora {v["b"]:,.2f} ({p:.1f}%) | Venta agresora {v["s"]:,.2f} | operaciones {v["n"]:,}')

    def draw_events(self):
        tr=self.event_tree;tr.delete(*tr.get_children());self._event_lookup={}
        side=self.direction.get()
        chosen=[v for v in self.events if side=='AMBAS' or side==v['side']]
        chosen=sorted(chosen,key=lambda x:(x['ratio'] if x['ratio'] is not None else -1,x['amount']),reverse=True)
        for i,e in enumerate(chosen[:600]):
            tag='BUY' if e['side']=='COMPRA' else 'SELL';iid=f'evt_{i}';self._event_lookup[iid]=e
            tr.insert('','end',iid=iid,tags=(tag,),values=(
                local_stamp(e['t']),e['side'],textnum(e['amount'],0),textnum(e['part'],1),textnum(e['ratio'],1),
                f'{e["price"]:.8g}',f'{e["delta"]:+.3f}',textnum(e['up5']),textnum(e['down5']),
                textnum(e['up30']),textnum(e['down30']),e['t_up1'] if e['t_up1'] is not None else '—',
                e['t_down1'] if e['t_down1'] is not None else '—',textnum(e['wave20']),e['turns20'],e['outcome']))
        self.detail_status.set(f'{len(chosen)} eventos ({min(600,len(chosen))} visibles, ordenados por anomalía). Selecciona uno para inspeccionar la ejecución.')

    def select_event(self,_=None):
        iid=next(iter(self.event_tree.selection()),None)
        e=self._event_lookup.get(iid)
        if not e:return
        self.detail_status.set(f'{local_stamp(e["t"])} Malta · UTC {utc_stamp(e["t"])} · {e["side"]} {e["amount"]:,.0f} USDT '
            f'· anomalía ×{textnum(e["ratio"])} · compras 20m anteriores: {textnum(e["persistence"],1)}% '
            f'· onda 20m: {e["wave20"]:.2f}% ({e["turns20"]} giros) · +1%: {e["t_up1"] or "N/D"} min · −1%: {e["t_down1"] or "N/D"} min')
        self.selected_event=e

    def draw_clusters(self):
        tr=self.cluster_tree;tr.delete(*tr.get_children())
        for e in self.clusters[:300]:
            tr.insert('','end',tags=('BUY' if e['side']=='COMPRA' else 'SELL',),values=(
                e['side'],local_stamp(e['start']),local_stamp(e['end']),e['events'],
                f'{e["amount"]:,.2f}',e['duration_min'],f'{e["price_change"]:+.3f}',
                textnum(e['up60']),textnum(e['down60']),e['first_outcome']))

    def draw_moves(self):
        tr=self.moves_tree;tr.delete(*tr.get_children())
        for i,m in enumerate(self.moves):
            tr.insert('','end',tags=('BUY' if m['pct']>=0 else 'SELL',),values=(m['kind'],m['duration'],
             local_stamp(m['start']),local_stamp(m['end']),f'{m["pct"]:+.3f}',f'{m["p0"]:.8g}',f'{m["p1"]:.8g}',
             f'{m["volume"]:,.0f}',f'{m["buy_share"]:.1f}'))

    def draw_scanner(self):
        tr=self.scanner_tree;tr.delete(*tr.get_children())
        for (sym,tf),r in sorted(self.app.rows.items()):
            if sym!=self.symbol:continue
            tr.insert('','end',values=(tf,r['phase'],r['side'],r['score'],r['fer'],r['fer_phase'],r['velocity'],
                r['rvol'],r['taker_imbalance'],f'{r["price"]:.8g}',r.get('candle_utc','')[11:19]))

    def inspect_trades(self):
        e=getattr(self,'selected_event',None)
        if e is None:
            messagebox.showinfo('Selecciona un evento','Haz clic en una fila de compras o ventas.',parent=self.root);return
        self.detail_status.set(f'Consultando aggTrades de {local_stamp(e["t"])} (ZIP local si existe; API en otro caso)…')
        self._start('trades',lambda:self._fetch_trades(e['t']))

    def _local_aggtrades(self,minute):
        """Consulta opcional del ZIP PARA_CHAT en archivo local. Nunca lee todos los días."""
        if not self.local_source_path or Path(self.local_source_path).suffix.lower()!='.zip':return None
        day=dt.datetime.fromtimestamp(minute/1000,UTC).strftime('%Y-%m-%d')
        expected=f'{self.symbol.lower()}-aggtrades-{day}.zip'
        end=minute+59999
        with zipfile.ZipFile(self.local_source_path) as outer:
            match=next((n for n in outer.namelist() if n.rsplit('/',1)[-1].lower()==expected),None)
            if match is None:return None
            with zipfile.ZipFile(io.BytesIO(outer.read(match))) as inner:
                members=[x for x in inner.namelist() if x.lower().endswith('.csv')]
                if not members:return None
                trades=[]
                with inner.open(members[0]) as raw:
                    stream=io.TextIOWrapper(raw,encoding='utf-8-sig',newline='')
                    for row in csv.reader(stream):
                        if len(row)<7:continue
                        try:
                            t=ms_timestamp(row[5]);px=float(row[1]);quantity=float(row[2])
                            buyer_maker=str(row[6]).strip().lower() in ('true','1','yes')
                            tradeid=int(row[0])
                        except (ValueError,TypeError):continue
                        if t<minute:continue
                        if t>end:break
                        trades.append(dict(a=tradeid,T=t,p=str(px),q=str(quantity),m=buyer_maker))
                return trades

    @staticmethod
    def _summarize_trades(minute,data,truncated=False):
        secs={}
        for x in data:
            tm=int(x['T']);key=tm//1000*1000
            rec=secs.setdefault(key,[0.,0.,0.,0])
            val=float(x['p'])*float(x['q'])
            if x['m']:rec[1]+=val
            else:rec[0]+=val
            rec[2]+=val;rec[3]+=1
        leaders=sorted(secs.items(),key=lambda it:it[1][2],reverse=True)[:12]
        return minute,data,truncated,leaders

    def _fetch_trades(self,minute):
        data=self._local_aggtrades(minute)
        if data is not None:return self._summarize_trades(minute,data)
        end=minute+59_999
        data=[];truncated=False;first=self.app_module_request('/fapi/v1/aggTrades',{'symbol':self.symbol,
                                                     'startTime':minute,'endTime':end,'limit':1000})
        data.extend(x for x in first if minute<=int(x['T'])<=end)
        batch=first
        for _ in range(4):
            if len(batch)<1000 or not batch or int(batch[-1]['T'])>end:break
            nextid=int(batch[-1]['a'])+1
            batch=self.app_module_request('/fapi/v1/aggTrades',{'symbol':self.symbol,'fromId':nextid,'limit':1000})
            new=[x for x in batch if minute<=int(x['T'])<=end]
            if not new:break
            data.extend(new)
        if batch and len(batch)>=1000 and int(batch[-1]['T'])<=end:truncated=True
        return self._summarize_trades(minute,data,truncated)

    def _show_trades(self,result):
        minute,items,truncated,leaders=result
        win=tk.Toplevel(self.root);win.title('AggTrades · detalle por segundo · '+self.symbol)
        win.geometry('850x540');win.transient(self.root)
        t=tk.Text(win,wrap='word',font=('Consolas',10),padx=12,pady=12)
        t.pack(fill='both',expand=True)
        b=sum(float(x['p'])*float(x['q']) for x in items if not x['m'])
        s=sum(float(x['p'])*float(x['q']) for x in items if x['m'])
        notes=(f'{self.symbol} · {local_stamp(minute)} Malta / UTC {utc_stamp(minute)}\n'
               f'{len(items)} operaciones agregadas · COMPRA {b:,.2f} USDT · VENTA {s:,.2f} USDT\n'
               f'ESTADO: {"INCOMPLETO (límite 5000 eventos)" if truncated else "consulta cubierta, si API devuelve historial"}\n'
               'Esto muestra el lado AGRESOR, no la identidad de una ballena.\n\n'
               'SEGUNDOS CON MAYOR IMPORTE EJECUTADO:\n'
               'Hora Malta                 BUY USDT      SELL USDT     TOTAL USDT   aggTrades\n')
        for tm,rec in leaders:
            notes+=f'{local_stamp(tm,True):23s} {rec[0]:12,.2f} {rec[1]:12,.2f} {rec[2]:13,.2f} {rec[3]:8d}\n'
        t.insert('1.0',notes);t.configure(state='disabled')
        install_touchpad_scroll(win)
        self.detail_status.set(f'aggTrades: {len(items)} registros de {local_stamp(minute)}'+(' · INCOMPLETOS' if truncated else ''))

    def _report_html(self):
        e=self.events;m=self.moves;cl=self.clusters
        head='''<!doctype html><html lang="es"><head><meta charset="utf-8"><title>ArcanaQuant: estudio de flujo</title>
        <style>body{font:15px Segoe UI,Arial,sans-serif;max-width:1300px;margin:24px auto;color:#17263b;padding:0 16px}h1{color:#0f4e76}
        .meta{padding:14px;background:#eaf2fb;border-radius:8px}.warn{background:#fff4e3;padding:12px;border-radius:8px}table{border-collapse:collapse;width:100%;font-size:12px;white-space:nowrap}
        td,th{border-bottom:1px solid #d5dce5;text-align:right;padding:7px}td:first-child,th:first-child{text-align:left}th{position:sticky;top:0;background:#dfeaf3}
        .wrap{overflow:auto;max-height:650px}</style></head><body>'''
        tag=f'<h1>ArcanaQuant · {html.escape(self.symbol)} · Compras/ventas extraordinarias</h1>'
        meta=f'<p class="meta">Fuente: {html.escape(self.source)}. {len(self.flow_bars)} velas 1m; {len(e)} anomalías; {len(m)} movimientos. Hora: Malta; UTC disponible en exportación.</p>'
        warn='<p class="warn">Las operaciones taker no identifican ballenas. La anomalía es relativa a la historia previa. Los máximos/mínimos futuros se miden DESPUÉS del cierre; no son pronósticos ni ganancias realizables. Los períodos sin seguimiento completo no se tratan como fallos definitivos.</p>'
        def table(rows,fields,labels):
            out='<div class="wrap"><table><thead><tr>'+''.join('<th>'+html.escape(x)+'</th>' for x in labels)+'</tr></thead><tbody>'
            for row in rows[:2000]:
                out+='<tr>'+''.join('<td>'+html.escape(str(row.get(f,'')))+'</td>' for f in fields)+'</tr>'
            return out+'</tbody></table></div>'
        es=[dict(x,time=local_stamp(x['t']),utc=utc_stamp(x['t'])) for x in e]
        ms=[dict(x,start_local=local_stamp(x['start']),end_local=local_stamp(x['end'])) for x in m]
        cs=[dict(x,start_local=local_stamp(x['start']),end_local=local_stamp(x['end'])) for x in cl]
        try:focus=self._focus_ms()
        except Exception:focus=None
        chart=render_svg(self.flow_bars,self.events,focus)
        tech_html=''
        for tf in TF_MS:
            tb=aggregate_bars(self.flow_bars,tf)
            if focus is not None:tb=[v for v in tb if v['t']+TF_MS[tf]<=focus]
            if not tb:continue
            an=analyze_technical(tb,tf)
            if not an['sufficient']:
                tech_html+=f'<h3>{html.escape(tf)} · {html.escape(an["summary"])}</h3>'
                continue
            listing=', '.join(html.escape(v['kind']+' ('+v['status']+')') for v in an['shapes'][:10]) or 'Sin patrón específico confirmado'
            tech_html+=f'<h3>{html.escape(tf)} — {html.escape(an["summary"])}</h3><p>{listing}</p>'
            cost,horizon=self._tp_settings();cost=0.30 if cost is None else cost;horizon=12 if horizon is None else horizon
            html_plan=''
            for side in ('LONG','SHORT'):
                plan=build_tpsl_plan(tb,an,tf,side,cost,horizon)
                if not plan.get('entry'):continue
                html_plan+=f'<h4>{side} · Entrada {plan["entry"]:.8g} · SL {plan["sl"]["price"]:.8g}</h4><table><tr><th>Objetivo</th><th>Precio</th><th>Origen</th><th>Neto supuesto %</th><th>B/R</th><th>Frecuencia histórica</th><th>Muestra</th><th>Tiempo de aciertos</th></tr>'
                for t in plan['targets']:
                    h=t['stats'];freq=f'{h["observed_fraction"]*100:.1f}%' if h.get('observed_fraction') is not None else 'N/D'
                    eta=f'{t["estimated_minutes"]:g} min' if t['estimated_minutes'] is not None else 'N/D'
                    html_plan+=f'<tr><td>{t["name"]}</td><td>{t["price"]:.8g}</td><td>{html.escape(t["source"])}</td><td>{t["net_gain_pct"]:.3f}</td><td>{t["rr_net"]:.2f}</td><td>{freq}</td><td>{h["n"]}</td><td>{eta}</td></tr>'
                html_plan+='</table>'
            tech_html+=html_plan+technical_svg(tb,tf,self.events,tp_plan=(build_tpsl_plan(tb,an,tf,infer_analysis_side(an),cost,horizon) if infer_analysis_side(an) else None))
        return (head+tag+meta+warn+'<h2>Patrones dibujados por temporalidad (datos conocidos hasta el instante focal)</h2>'+tech_html+
              '<h2>Velas, volumen y anomalías (ventana focal)</h2>'+chart+
            '<h2>Rachas de compras/ventas repetidas (sin identidad atribuida)</h2>'+
           table(cs,['side','start_local','end_local','events','amount','duration_min','price_change','up60','down60','first_outcome'],
              ['Lado','Inicio Malta','Última Malta','Núm.','USDT','Min','Precio %','+60m %','−60m %','Orden'])+'<h2>Eventos de flujo agresor</h2>'+
           table(es,['time','utc','side','amount','part','ratio','delta','up5','down5','up30','down30','t_up1','t_down1','outcome'],
              ['Malta','UTC','Lado','USDT','%','Anom ×','Cambio %','+5m %','−5m %','+30m %','−30m %','Tiempo +1%','Tiempo −1%','Primero'])+
           '<h2>Mayores movimientos por período</h2>'+
           table(ms,['kind','duration','start_local','end_local','pct','volume','buy_share'],['Movimiento','Min','Inicio Malta','Fin Malta','%','Vol USDT','Compra %'])+
           '</body></html>')

    def export_study(self):
        if not self.flow_bars:
            messagebox.showinfo('Sin análisis','Carga primero las velas con ANALIZAR PERÍODO o CARGAR ZIP/JSON.',parent=self.root);return
        default=f'ArcanaQuant_{self.symbol}_{self.date.get()}_PARA_CHAT.zip'
        dest=filedialog.asksaveasfilename(defaultextension='.zip',initialfile=default,
             filetypes=[('ZIP para chat','*.zip')],parent=self.root)
        if not dest:return
        try:
            def csv_bytes(rows,fields):
                f=io.StringIO(newline='');w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore')
                w.writeheader();w.writerows(rows);return f.getvalue().encode('utf-8-sig')
            events=[dict(v,hora_malta=local_stamp(v['t']),hora_utc=utc_stamp(v['t'])) for v in self.events]
            moves=[dict(v,inicio_malta=local_stamp(v['start']),fin_malta=local_stamp(v['end'])) for v in self.moves]
            ctx=[r for (s,tf),r in self.app.rows.items() if s==self.symbol]
            summary={'symbol':self.symbol,'source':self.source,'time_zone':'Europe/Malta',
               'interval':'1m','analysis_utc':dt.datetime.now(UTC).isoformat(),'candles':len(self.flow_bars),
               'events':len(events),'movements':len(moves),'clusters':len(self.clusters),'scanner_original':ctx,
               'research_settings':dict(days=self.days.get(),min_usdt=self.min_usdt.get(),ratio=self.multiple.get(),share_percent=self.share.get()),
               'limitations':['Una compra agresiva no demuestra que un comprador sea una ballena.',
                'Tiempos a objetivo son resultados retrospectivos, no ETA predicha. TP/SL requieren validación OOS y costes reales.',
                'Una vela con dos objetivos tocados no permite saber cuál fue primero.']}
            with zipfile.ZipFile(dest,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
                z.writestr('00_Resumen_y_Escaner.json',json.dumps(summary,ensure_ascii=False,indent=2))
                z.writestr('01_Anomalias_Compras_Ventas.csv',csv_bytes(events,list(events[0]) if events else ['hora_malta','side','amount']))
                z.writestr('02_Movimientos_Pump_Markdown.csv',csv_bytes(moves,list(moves[0]) if moves else ['kind','pct']))
                z.writestr('02B_Rachas_Compras_Ventas.csv',csv_bytes(self.clusters,list(self.clusters[0]) if self.clusters else ['side','start','end','amount']))
                z.writestr('03_Velas_1m.csv',csv_bytes(self.flow_bars,['t','o','h','l','c','q','b','s','n']))
                z.writestr('04_Informe.html',self._report_html())
                try:focus=self._focus_ms()
                except Exception:focus=None
                z.writestr('05_Grafico_Velas_Flujo_1m.svg',render_svg(self.flow_bars,self.events,focus))
                for tf in TF_MS:
                    tb=aggregate_bars(self.flow_bars,tf)
                    if focus is not None:tb=[r for r in tb if r['t']+TF_MS[tf]<=focus]
                    if not tb:continue
                    an=analyze_technical(tb,tf)
                    cost,horizon=self._tp_settings();cost=0.30 if cost is None else cost;horizon=12 if horizon is None else horizon
                    tp_plans={side:build_tpsl_plan(tb,an,tf,side,cost,horizon) for side in ('LONG','SHORT')}
                    z.writestr('08_TPSL_'+tf+'.json',json.dumps(tp_plans,ensure_ascii=False,indent=2))
                    z.writestr('06_Patrones_'+tf+'.json',json.dumps(an,ensure_ascii=False,indent=2))
                    if an['sufficient']:
                        z.writestr('07_Grafico_Tecnico_'+tf+'.svg',technical_svg(tb,tf,self.events,tp_plan=tp_plans.get(infer_analysis_side(an))))
            self.status.set('Exportación creada: '+dest)
            messagebox.showinfo('Estudio exportado',f'ZIP listo para subir aquí:\n{dest}',parent=self.root)
        except Exception as exc:messagebox.showerror('Exportación',str(exc),parent=self.root)

    def close(self):
        self.alive=False
        if self._chart_refresh_job is not None:
            try:self.root.after_cancel(self._chart_refresh_job)
            except tk.TclError:pass
        self.app.research_popups.pop(self.symbol,None)
        try:self.root.destroy()
        except tk.TclError:pass
