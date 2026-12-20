# -*- coding: utf-8 -*-
"""ArcanaQuant: figuras técnicas dibujables sobre velas de Binance Futures.

No altera FER/DMI/escáner. Solo usa velas de la temporalidad seleccionada,
excluye pivotes sin confirmar y no inventa probabilidades de ruptura.
"""
import math
import statistics
import datetime as dt
import html

PALETTE = {
    'channel':'#5db8ff', 'support':'#38c79a', 'resistance':'#fa9a63',
    'triangle':'#f3cf70', 'wave':'#c09aff', 'pivot':'#9ca3af',
    'reversal':'#fd8d9d', 'forecast':'#e9e6fb', 'volume':'#ffc960',
}


def _fit(points):
    """OLS y = a + b*x. No usa numpy; los índices son barras cerradas."""
    n=len(points)
    if n<2: return None
    xm=sum(x for x,y in points)/n; ym=sum(y for x,y in points)/n
    ss=sum((x-xm)**2 for x,y in points)
    if ss<=1e-12:return None
    slope=sum((x-xm)*(y-ym) for x,y in points)/ss
    return (ym-slope*xm,slope)


def confirmed_swings(bars,k=3):
    """Un extremo en i solo se confirma cuando existen k velas cerradas POSTERIORES."""
    h=[]; l=[]
    for i in range(k,len(bars)-k):
        top=bars[i]['h']; low=bars[i]['l']
        if all(top>bars[j]['h'] for j in range(i-k,i+k+1) if j!=i):h.append((i,top))
        if all(low<bars[j]['l'] for j in range(i-k,i+k+1) if j!=i):l.append((i,low))
    return h,l


def _atr(bars,n=20):
    rows=bars[-min(n,len(bars)-1):]
    if not rows:return 0
    start=len(bars)-len(rows)
    return statistics.mean(max(r['h']-r['l'],abs(r['h']-bars[i-1]['c']),abs(r['l']-bars[i-1]['c']))
                           for i,r in enumerate(rows,start) if i>0)


def _previous_utc_day(bars):
    """Pivotes floor basados SOLO en el día UTC completamente anterior."""
    if not bars:return None
    last_day=dt.datetime.fromtimestamp(bars[-1]['t']/1000,dt.timezone.utc).date()
    days={}
    for b in bars:
        d=dt.datetime.fromtimestamp(b['t']/1000,dt.timezone.utc).date()
        if d<last_day:days.setdefault(d,[]).append(b)
    if not days:return None
    d=max(days); group=days[d]
    # No convertir un par de velas incompletas en un pivot diario válido.
    if len(group)<12:return None
    hi=max(x['h'] for x in group);lo=min(x['l'] for x in group);cl=group[-1]['c']
    pp=(hi+lo+cl)/3
    return {'date':d.isoformat(),'PP':pp,'R1':2*pp-lo,'S1':2*pp-hi,'R2':pp+(hi-lo),'S2':pp-(hi-lo)}


def _level_clusters(points, tolerance):
    """Agrupa precios de pivotes confirmados; solo zonas con >=2 toques se etiquetan validadas."""
    groups=[]
    for i,v in sorted(points,key=lambda x:x[1]):
        if groups and abs(v-statistics.median([p for _,p in groups[-1]]))<=tolerance:
            groups[-1].append((i,v))
        else:groups.append([(i,v)])
    return [{'price':statistics.median([p for _,p in g]),'touches':len(g),'start_i':min(i for i,p in g)} for g in groups]


def _line(kind, i0,p0,i1,p1,status='confirmado',label=''):
    return dict(kind=kind,i0=int(i0),p0=float(p0),i1=int(i1),p1=float(p1),status=status,label=label)


def analyze(bars,tf='5m'):
    """Estructura causal al cierre de la última vela recibida.

    El resultado es un descriptor gráfico, NO una señal ni probabilidad calibrada.
    """
    n=len(bars)
    output=dict(tf=tf,bars=n,asof=bars[-1]['t'] if bars else None,
                sufficient=False,levels=[],lines=[],waves=[],shapes=[],
                annotations=[],scenario={},summary='',warnings=[],metrics={},pivots=None)
    minimum=20 if tf=='1w' else 35
    if n<minimum:
        output['summary']=f'DATOS INSUFICIENTES: {n} velas {tf}; mínimo {minimum}. No se dibujan figuras no verificables.'
        output['warnings'].append('La temporalidad semanal requiere al menos 20 semanas cerradas: una semana de velas 1m no alcanza.') if tf=='1w' else None
        return output
    out=output;out['sufficient']=True
    curr=bars[-1]['c'];atr=max(_atr(bars),curr*.00001)
    hi,lo=confirmed_swings(bars,3)
    recent_hi=[p for p in hi if p[0]>=n-110]
    recent_lo=[p for p in lo if p[0]>=n-110]
    tol=max(.65*atr,curr*.001)
    rcl=_level_clusters(recent_hi,tol)
    scl=_level_clusters(recent_lo,tol)
    supports=sorted((p for p in scl if p['price']<curr),key=lambda x:curr-x['price'])
    resist=sorted((p for p in rcl if p['price']>curr),key=lambda x:x['price']-curr)
    # Niveles cercanos al precio desde swings confirmados; no fingir validación de un toque.
    for kind,items in (('support',supports[:2]),('resistance',resist[:2])):
        for item in items:
            out['levels'].append(dict(kind=kind,price=item['price'],touches=item['touches'],
                 label=('S' if kind=='support' else 'R')+f' {item["touches"]} toques',status='confirmado' if item['touches']>=2 else 'tentativo'))
    # Canal de regresión de log-precio. Bandas basadas en desvío de residuos, no intervalos predictivos.
    length=min(80,n);start=n-length
    ps=[(i,math.log(bars[i]['c'])) for i in range(start,n) if bars[i]['c']>0]
    fit=_fit(ps)
    if fit:
        a,b=fit
        res=[y-(a+b*x) for x,y in ps]
        sigma=statistics.pstdev(res) if len(res)>2 else 0
        width=max(1.6*sigma,1.5*atr/curr)
        for shift,label in ((0,'Eje regresión'),(width,'Banda superior'),(-width,'Banda inferior')):
            out['lines'].append(_line('channel',start,math.exp(a+b*start+shift),n-1,math.exp(a+b*(n-1)+shift),label=label))
        slope_pc=(math.exp(b)-1)*100
        out['metrics'].update(regression_slope_pct_per_candle=round(slope_pc,5),regression_sigma_pct=round(sigma*100,4),
                              channel_upper=math.exp(a+b*(n-1)+width),channel_lower=math.exp(a+b*(n-1)-width))
    # La curva zigzag de mínimos/máximos CONFIRMADOS es un resumen de ondas.
    pivs=sorted([(i,p,'H') for i,p in recent_hi]+[(i,p,'L') for i,p in recent_lo],key=lambda p:p[0])
    sequence=[]
    for item in pivs:
        if sequence and sequence[-1][2]==item[2]:
            if (item[2]=='H' and item[1]>sequence[-1][1]) or (item[2]=='L' and item[1]<sequence[-1][1]):sequence[-1]=item
        else:sequence.append(item)
    out['waves']=[dict(i=i,price=p,kind=k) for i,p,k in sequence[-16:]]
    if len(sequence)>=3:
        segs=[abs((b[1]/a[1]-1)*100) for a,b in zip(sequence[-9:-1],sequence[-8:]) if a[1]>0]
        if segs:out['metrics']['wave_median_pct']=round(statistics.median(segs),3)
    # Líneas de pivotes altos/bajos para compresión y cuña, usando solo pivotes confirmados.
    hip=recent_hi[-5:];lop=recent_lo[-5:]
    if len(hip)>=2 and len(lop)>=2:
        fh=_fit(hip);fl=_fit(lop)
        if fh and fl:
            ah,bh=fh;al,bl=fl
            i0=max(min(x for x,y in hip),min(x for x,y in lop));i1=n-1
            upper0,upper1=ah+bh*i0,ah+bh*i1
            lower0,lower1=al+bl*i0,al+bl*i1
            gap0=upper0-lower0;gap1=upper1-lower1
            # No dibujar un triángulo por regresiones que se cruzaron o no convergen.
            converges=gap0>max(atr,.001*curr) and gap1>max(atr*.25,.0001*curr) and gap1/gap0<.88
            reg_error_h=statistics.mean(abs(y-(ah+bh*x)) for x,y in hip)
            reg_error_l=statistics.mean(abs(y-(al+bl*x)) for x,y in lop)
            quality=(reg_error_h+reg_error_l)<=max(2.5*atr,.015*curr)
            if converges and quality and i1-i0>=9:
                flat=max(atr/55,curr*.00006)
                if abs(bh)<flat and bl>flat:kind='TRIÁNGULO ASCENDENTE'
                elif abs(bl)<flat and bh< -flat:kind='TRIÁNGULO DESCENDENTE'
                elif bh>flat and bl>bh:kind='CUÑA ASCENDENTE'
                elif bh< -flat and bl<bh:kind='CUÑA DESCENDENTE'
                else:kind='TRIÁNGULO SIMÉTRICO'
                out['shapes'].append(dict(kind=kind,status='EN FORMACIÓN',start_i=i0,end_i=i1,
                                    upper=upper1,lower=lower1,compression=round((1-gap1/gap0)*100,1)))
                out['lines'].append(_line('triangle',i0,upper0,i1,upper1,'tentativo',kind+' / techo'))
                out['lines'].append(_line('triangle',i0,lower0,i1,lower1,'tentativo',kind+' / suelo'))
                out['annotations'].append(dict(i=i1,price=upper1,text=kind,kind='triangle'))
    # Patrón rectangular (sin confirmación si no hay mínimos de contactos).
    window=bars[-min(45,n):]
    win_hi=max(x['h'] for x in window);win_lo=min(x['l'] for x in window)
    if win_hi>win_lo and (win_hi/win_lo-1)*100<max(2.5,atr/curr*100*3.0):
        out['shapes'].append(dict(kind='RANGO / RECTÁNGULO',status='EN FORMACIÓN',start_i=n-len(window),end_i=n-1,
                                 upper=win_hi,lower=win_lo))
        out['levels'].append(dict(kind='resistance',price=win_hi,touches=1,label='Techo rango',status='tentativo'))
        out['levels'].append(dict(kind='support',price=win_lo,touches=1,label='Suelo rango',status='tentativo'))
    # Bandera: impulso previo y corrección de orientación opuesta que no borra >65% del impulso.
    if n>=50:
        length=15;pole_start=n-30;pole_end=n-16
        pole=bars[pole_end]['c']-bars[pole_start]['c'];corr=bars[-1]['c']-bars[pole_end]['c']
        if abs(pole)>4*atr and pole*corr<0 and abs(corr)<.65*abs(pole):
            pre=[(i,bars[i]['c']) for i in range(n-15,n)]
            cf=_fit(pre)
            if cf and cf[1]*pole<0:
                kind='BANDERA ALCISTA' if pole>0 else 'BANDERA BAJISTA'
                out['shapes'].append(dict(kind=kind,status='EN FORMACIÓN',start_i=pole_start,end_i=n-1,
                                         pole_pct=round(100*pole/max(bars[pole_start]['c'],1e-12),3)))
                out['lines'].append(_line('flag',pole_start,bars[pole_start]['c'],pole_end,bars[pole_end]['c'],'confirmado','Mástil'))
                lowc=min(bars[i]['l'] for i in range(n-15,n));hic=max(bars[i]['h'] for i in range(n-15,n))
                out['lines'].append(_line('flag',n-15,hic,n-1,hic,'tentativo','Bandera techo'))
                out['lines'].append(_line('flag',n-15,lowc,n-1,lowc,'tentativo','Bandera suelo'))
    # Doble techo/suelo: pivotes no futuros. El neckline se busca ENTRE los dos pivotes.
    for name,pts,sign in (('DOBLE TECHO',recent_hi,-1),('DOBLE SUELO',recent_lo,1)):
        if len(pts)<2:continue
        i0,p0=pts[-2];i1,p1=pts[-1]
        if 5<=i1-i0<=65 and abs(p1-p0)<=max(1.25*atr,curr*.006):
            middle=bars[i0:i1+1]
            neck=min(v['l'] for v in middle) if sign==-1 else max(v['h'] for v in middle)
            relief=min(p0,p1)-neck if sign==-1 else neck-max(p0,p1)
            if relief>=1.2*atr:
                out['shapes'].append(dict(kind=name,status='EN FORMACIÓN',start_i=i0,end_i=i1,neckline=neck))
                out['lines'].append(_line('reversal',i0,p0,i1,p1,'tentativo',name))
                out['lines'].append(_line('reversal',i0,neck,i1+5,neck,'tentativo','Línea clavicular'))
    # Head & shoulders: tres picos/valles recientes comparables y cabeza dominante.
    if len(recent_hi)>=3:
        h0,h1,h2=recent_hi[-3:]
        if 6<=h2[0]-h0[0]<=90 and h1[1]>max(h0[1],h2[1])+atr*.9 and abs(h0[1]-h2[1])<1.8*atr:
            lows=[p for p in recent_lo if h0[0]<p[0]<h2[0]]
            if len(lows)>=2:
                out['shapes'].append(dict(kind='HOMBRO-CABEZA-HOMBRO',status='EN FORMACIÓN',start_i=h0[0],end_i=h2[0]))
                for a,b in ((h0,h1),(h1,h2)):
                    out['lines'].append(_line('reversal',a[0],a[1],b[0],b[1],'tentativo','HCH'))
                out['lines'].append(_line('reversal',lows[0][0],lows[0][1],lows[-1][0],lows[-1][1],'tentativo','Clavicular HCH'))
    if len(recent_lo)>=3:
        l0,l1,l2=recent_lo[-3:]
        if 6<=l2[0]-l0[0]<=90 and l1[1]<min(l0[1],l2[1])-atr*.9 and abs(l0[1]-l2[1])<1.8*atr:
            highs=[p for p in recent_hi if l0[0]<p[0]<l2[0]]
            if len(highs)>=2:
                out['shapes'].append(dict(kind='HCH INVERTIDO',status='EN FORMACIÓN',start_i=l0[0],end_i=l2[0]))
                for a,b in ((l0,l1),(l1,l2)):
                    out['lines'].append(_line('reversal',a[0],a[1],b[0],b[1],'tentativo','HCH invertido'))
                out['lines'].append(_line('reversal',highs[0][0],highs[0][1],highs[-1][0],highs[-1][1],'tentativo','Clavicular HCH invertido'))
    # Barrido y retorno al rango: 20 velas previas, nunca incluir la vela en el umbral.
    if n>=28:
        for i in range(max(20,n-4),n):
            prior=bars[i-20:i]
            resist0=max(v['h'] for v in prior);supp0=min(v['l'] for v in prior)
            b=bars[i];buffer=max(.25*atr,b['c']*.0005)
            if b['h']>resist0+buffer and b['c']<resist0:
                out['shapes'].append(dict(kind='BARRIDO SUPERIOR / RUPTURA FALSA',status='OBSERVADO',start_i=i,end_i=i))
                out['annotations'].append(dict(i=i,price=b['h'],text='Barrido ↑ / retorno',kind='reversal'))
            if b['l']<supp0-buffer and b['c']>supp0:
                out['shapes'].append(dict(kind='BARRIDO INFERIOR / RUPTURA FALSA',status='OBSERVADO',start_i=i,end_i=i))
                out['annotations'].append(dict(i=i,price=b['l'],text='Barrido ↓ / retorno',kind='reversal'))
    # Suelo y techo de decisión: no confundimos escenario condicionado con probabilidad.
    # Freeze decision levels BEFORE the two candles being tested. Selecting
    # resistance above the latest close makes a bullish confirmation impossible.
    baseline=bars[:-2]
    base_close=baseline[-1]['c']
    base_atr=max(_atr(baseline),base_close*.00001)
    base_hi,base_lo=confirmed_swings(baseline,3)
    base_tol=max(.65*base_atr,base_close*.001)
    base_res=sorted(p['price'] for p in _level_clusters(base_hi,base_tol)
                    if p['price']>base_close)
    base_sup=sorted((p['price'] for p in _level_clusters(base_lo,base_tol)
                    if p['price']<base_close),reverse=True)
    upper=base_res[0] if base_res else max(v['h'] for v in baseline[-30:])
    lower=base_sup[0] if base_sup else min(v['l'] for v in baseline[-30:])
    margin=max(.25*base_atr,base_close*.0005)
    closes=[v['c'] for v in bars[-2:]]
    if all(c>upper+margin for c in closes):state='RUPTURA ALCISTA (2 CIERRES)'
    elif all(c<lower-margin for c in closes):state='RUPTURA BAJISTA (2 CIERRES)'
    else:state='DIRECCIÓN NO CONFIRMADA'
    out['scenario']=dict(state=state,up_level=upper,down_level=lower,
         up_condition=f'2 cierres {tf} sobre {upper:.8g} + margen',
         down_condition=f'2 cierres {tf} bajo {lower:.8g} − margen',
         caution='Los niveles son zonas aproximadas. No representan probabilidad ni rentabilidad.')
    out['pivots']=_previous_utc_day(bars) if tf!='1w' else None
    out['summary']=f'{state} · {len(out["shapes"])} figuras/episodios · '
    out['summary']+=f'{len(out["waves"])} giros confirmados · pendiente canal {out["metrics"].get("regression_slope_pct_per_candle",0):+.4f}%/vela'
    if tf=='1w' and n<40:out['warnings'].append('Semana: estructura exploratoria con menos de 40 velas; no extrapolar ciclos largos.')
    out['warnings'].append('Figuras geométricas son heurísticas; no se atribuye intención a ballenas ni certeza de ruptura.')
    return out


def draw_tk(canvas,bars,analysis,layers,geom,compact=False):
    """Dibuja vectores directamente sobre el Canvas existente, sin modificar velas.

    geom: (left,right,top,bottom,step,yfunc). Los índices corresponden a bars,
    no al subconjunto visible; las líneas fuera del tramo se recortan.
    """
    if not bars or not analysis.get('sufficient'):return
    left,right,top,bottom,step,y=geom
    n=len(bars)
    def x(i):return left+(i+.5)*step
    def line(i0,p0,i1,p1,color,width=1.8,dash=(),label='',status='confirmado'):
        if i1==i0:return
        # Recorte horizontal e interpolación lineal de precio en i.
        first=max(0.,float(i0));last=min(float(n-1),float(i1))
        if last<=first:return
        pp=lambda t:p0+(p1-p0)*(t-i0)/(i1-i0)
        yy0=y(pp(first));yy1=y(pp(last))
        if not (math.isfinite(yy0) and math.isfinite(yy1)):return
        # Recortar también por el área vertical de precio: nunca dibujar
        # canales sobre el panel inferior de volumen por extrapolación.
        xx0,xx1=x(first),x(last)
        if yy0==yy1:
            if not top<=yy0<=bottom:return
        else:
            tlo=min((top-yy0)/(yy1-yy0),(bottom-yy0)/(yy1-yy0))
            thi=max((top-yy0)/(yy1-yy0),(bottom-yy0)/(yy1-yy0))
            a=max(0,tlo);b=min(1,thi)
            if a>=b:return
            origx0,origx1=xx0,xx1;origy0,origy1=yy0,yy1
            xx0,xx1=origx0+(origx1-origx0)*a,origx0+(origx1-origx0)*b
            yy0,yy1=origy0+(origy1-origy0)*a,origy0+(origy1-origy0)*b
        dash=dash or ((5,4) if status=='tentativo' else ())
        canvas.create_line(xx0,yy0,xx1,yy1,fill=color,width=width,dash=dash,tags='arcana_overlay')
        if label and not compact and top-8<=yy1<=bottom+8:
            canvas.create_text(max(left+40,min(right-80,x(last)-35)),max(top+7,min(bottom-6,yy1-7)),
                 text=label[:31],fill=color,font=('Segoe UI',8,'bold'),tags='arcana_overlay')
    if layers.get('channel'):
        for obj in analysis['lines']:
            if obj['kind']=='channel':line(obj['i0'],obj['p0'],obj['i1'],obj['p1'],PALETTE['channel'],1.4,
                                           label=obj['label'] if obj['label']=='Eje regresión' else '')
    if layers.get('levels'):
        placed=[]
        for lv in sorted(analysis['levels'][:7],key=lambda d:y(d['price'])):
            yy=y(lv['price'])
            if not math.isfinite(yy) or not top<yy<bottom:continue
            col=PALETTE[lv['kind']]
            canvas.create_line(left,yy,right,yy,fill=col,
               width=1.2,dash=(4,4) if lv['status']=='tentativo' else (),tags='arcana_overlay')
            # Evitar etiquetas superpuestas, manteniendo un líder al precio real.
            text_y=yy-9
            while any(abs(text_y-old)<14 for old in placed):text_y+=14
            text_y=max(top+18,min(bottom-9,text_y));placed.append(text_y)
            if not compact and abs(text_y-yy)>12:canvas.create_line(right-40,yy,right-40,text_y,fill=col,dash=(2,3),tags='arcana_overlay')
            if not compact:
                canvas.create_text(right-4,text_y,anchor='e',text=f'{lv["label"]} {lv["price"]:.8g}',
                    fill=col,font=('Segoe UI',8,'bold'),tags='arcana_overlay')
    if layers.get('triangles'):
        for line_obj in analysis['lines']:
            if line_obj['kind'] in ('triangle','flag'):
                line(line_obj['i0'],line_obj['p0'],line_obj['i1'],line_obj['p1'],PALETTE['triangle'],2,
                     label=line_obj.get('label',''),status=line_obj['status'])
    if layers.get('reversal'):
        for line_obj in analysis['lines']:
            if line_obj['kind']=='reversal':
                line(line_obj['i0'],line_obj['p0'],line_obj['i1'],line_obj['p1'],PALETTE['reversal'],2,
                     label=line_obj.get('label',''),status='tentativo')
        for anno in analysis['annotations']:
            if anno['kind']!='reversal' or not 0<=anno['i']<n:continue
            yy=y(anno['price'])
            if top<yy<bottom:
                canvas.create_oval(x(anno['i'])-5,yy-5,x(anno['i'])+5,yy+5,outline=PALETTE['reversal'],width=2,tags='arcana_overlay')
                if not compact:
                    canvas.create_text(x(anno['i']),max(top+9,yy-13),text=anno['text'][:24],
                        fill=PALETTE['reversal'],font=('Segoe UI',8,'bold'),tags='arcana_overlay')
    if layers.get('waves'):
        waves=analysis['waves']
        for a,b in zip(waves,waves[1:]):
            line(a['i'],a['price'],b['i'],b['price'],PALETTE['wave'],1.6,status='tentativo')
        for wave in waves:
            if 0<=wave['i']<n and top<y(wave['price'])<bottom:
                canvas.create_oval(x(wave['i'])-2.7,y(wave['price'])-2.7,x(wave['i'])+2.7,y(wave['price'])+2.7,
                                   fill=PALETTE['wave'],outline='',tags='arcana_overlay')
    if layers.get('pivots') and analysis.get('pivots'):
        for name in ('PP','R1','S1','R2','S2'):
            value=analysis['pivots'][name];yy=y(value)
            if top<yy<bottom:
                canvas.create_line(left,yy,right,yy,fill=PALETTE['pivot'],dash=(2,6),tags='arcana_overlay')
                if not compact:
                    canvas.create_text(left+5,yy-7,anchor='w',text=name,fill=PALETTE['pivot'],font=('Consolas',8),tags='arcana_overlay')
    if layers.get('forecast'):
        scen=analysis.get('scenario',{})
        if scen:
            cur=bars[-1]['c'];up=scen['up_level'];down=scen['down_level'];yy=y(cur)
            # En el Laboratorio V10.7 el detalle numérico está en la ficha lateral.
            # En el gráfico solo quedan dos indicadores visuales compactos.
            for value,col,arrow,label in ((up,PALETTE['support'],'↑','Si rompe R'),(down,PALETTE['reversal'],'↓','Si pierde S')):
                py=y(value)
                if top+12<py<bottom-12:
                    if compact:
                        canvas.create_line(right-32,py,right-2,py,fill=col,dash=(3,4),
                                           width=2,arrow='last',tags='arcana_overlay')
                    else:
                        canvas.create_line(x(n-1),yy,right+24,py,fill=col,dash=(3,6),width=1.5,
                                           arrow='last',tags='arcana_overlay')
                        canvas.create_text(right+28,py-8,anchor='w',text=arrow+' '+label,fill=col,
                                           font=('Segoe UI',8,'bold'),tags='arcana_overlay')
                        canvas.create_text(right+28,py+7,anchor='w',text=f'{value:.8g}',fill=col,
                                           font=('Consolas',8),tags='arcana_overlay')


def technical_svg(bars,tf,events=None,visible=140,tp_plan=None):
    """Informe offline: gráfico SVG con velas, líneas, ondas y niveles dibujados."""
    if not bars:return '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="450" />'
    bars=bars[-max(40,visible):]
    an=analyze(bars,tf)
    left,right,top,bottom=80,1030,28,335
    w,h=1140,470;dx=(right-left)/len(bars)
    hmax=max(r['h'] for r in bars);lmin=min(r['l'] for r in bars);pad=max(hmax-lmin,hmax*.0001)*.11
    high=hmax+pad;low=lmin-pad;y=lambda p:top+(high-p)/(high-low)*(bottom-top)
    parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
            '<rect width="100%" height="100%" fill="#101b2f"/>',
            f'<text x="80" y="17" fill="#e2e8f0" font-family="Arial" font-size="13">{html.escape(tf)} · {html.escape(an["summary"])}</text>']
    def ln(x1,y1,x2,y2,color,dash=False):
        style=' stroke-dasharray="5,4"' if dash else ''
        parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{color}" stroke-width="1.5"{style}/>')
    for i in range(5):
        price=low+(high-low)*i/4;yy=y(price)
        ln(left,yy,right,yy,'#273b55')
        parts.append(f'<text x="74" y="{yy+4:.1f}" text-anchor="end" fill="#a5b8cd" font-size="11">{price:.7g}</text>')
    for i,r in enumerate(bars):
        x=left+(i+.5)*dx;col='#20c997' if r['c']>=r['o'] else '#ff6376'
        ln(x,y(r['h']),x,y(r['l']),col)
        yt=min(y(r['o']),y(r['c']));hh=max(1,abs(y(r['o'])-y(r['c'])))
        parts.append(f'<rect x="{x-dx*.28:.1f}" y="{yt:.1f}" width="{dx*.56:.1f}" height="{hh:.1f}" fill="{col}"/>')
    def plot(i0,p0,i1,p1,color,dash=False):
        if i0==i1:return
        a=max(i0,0);b=min(i1,len(bars)-1)
        if a>=b:return
        interp=lambda i:p0+(p1-p0)*(i-i0)/(i1-i0)
        ln(left+(a+.5)*dx,y(interp(a)),left+(b+.5)*dx,y(interp(b)),color,dash)
    for o in an['lines']:
        plot(o['i0'],o['p0'],o['i1'],o['p1'],PALETTE.get(o['kind'],'#d2bc81'),o['status']=='tentativo')
    for a,b in zip(an['waves'],an['waves'][1:]):plot(a['i'],a['price'],b['i'],b['price'],PALETTE['wave'],True)
    for lv in an['levels']:
        py=y(lv['price'])
        if top<=py<=bottom:
            ln(left,py,right,py,PALETTE[lv['kind']],lv['status']=='tentativo')
            parts.append(f'<text x="{right-4}" y="{py-6:.1f}" text-anchor="end" fill="{PALETTE[lv["kind"]]}" font-size="9">{html.escape(lv["label"])}</text>')
    if an.get('pivots'):
        for name in ('PP','R1','S1','R2','S2'):
            py=y(an['pivots'][name])
            if top<py<bottom:ln(left,py,right,py,'#999faf',True)
    if events:
        tms=(bars[1]['t']-bars[0]['t']) if len(bars)>1 else 60000
        ev_bucket={}
        for ev in events:
            btime=int(ev['t'])//tms*tms
            ev_bucket.setdefault(btime,[]).append(ev)
        for i,r in enumerate(bars):
            if r['t'] not in ev_bucket:continue
            x=left+(i+.5)*dx
            sides={ev['side'] for ev in ev_bucket[r['t']]}
            if 'COMPRA' in sides:
                parts.append(f'<circle cx="{x:.1f}" cy="{y(r["h"])-9:.1f}" r="4" fill="#facc15"/>')
            if 'VENTA' in sides:
                parts.append(f'<circle cx="{x:.1f}" cy="{y(r["l"])+9:.1f}" r="4" fill="#f472b6"/>')
    for i in range(6):
        ix=round((len(bars)-1)*i/5);xx=left+(ix+.5)*dx
        t=dt.datetime.fromtimestamp(bars[ix]['t']/1000,dt.timezone.utc)
        parts.append(f'<text x="{xx:.1f}" y="{h-19}" font-size="10" text-anchor="middle" fill="#a5b8cd">{t.strftime("%d/%m %H:%M UTC")}</text>')
    if tp_plan and tp_plan.get('entry') and tp_plan.get('sl'):
        tps=[('ENTRADA',tp_plan['entry'],'#e2e8f0'),('SL',tp_plan['sl']['price'],'#fb7185')]
        tps.extend((o['name'],o['price'],'#4ade80') for o in tp_plan['targets'])
        labels=[]
        for name,price,col in tps:
            py=y(price)
            if not top+8<py<bottom-8:continue
            ln(left+(right-left)*.66,py,right,py,col,True)
            label_y=py-7
            while any(abs(label_y-z)<15 for z in labels):label_y+=15
            label_y=max(top+9,min(bottom-8,label_y));labels.append(label_y)
            parts.append(f'<text x="{right-5}" y="{label_y:.1f}" font-size="10" text-anchor="end" fill="{col}" font-weight="bold">{html.escape(name)}</text>')
    parts.append('</svg>')
    return ''.join(parts)
