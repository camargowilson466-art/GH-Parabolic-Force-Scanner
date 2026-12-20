# -*- coding: utf-8 -*-
"""ArcanaQuant V10.9: niveles TP/SL exploratorios, independientes del escaner.

No genera ordenes, no altera FER, DMI ni el ranking. Una frecuencia retrospectiva
NO es una probabilidad predictiva calibrada. Siempre excluye velas futuras del
instante focal. Los niveles se basan en velas cerradas y geometria disponible.
"""
import math
import statistics

TF_MIN={'1m':1,'5m':5,'15m':15,'1h':60,'1w':10080}


def true_range(b,prev_close):
    return max(b['h']-b['l'],abs(b['h']-prev_close),abs(b['l']-prev_close))


def atr_at(bars,index,period=20):
    if index<period or index>=len(bars):return None
    vals=[true_range(bars[k],bars[k-1]['c']) for k in range(index-period+1,index+1)]
    return sum(vals)/len(vals) if vals else None


def _wilson(w,n):
    if n<=0:return None
    z=1.96;p=w/n;den=1+z*z/n
    m=(p+z*z/(2*n))/den
    h=z*math.sqrt((p*(1-p)+z*z/(4*n))/n)/den
    return (max(0.,m-h),min(1.,m+h))


def historical_barriers(bars,side,tp_atr,sl_atr,horizon=12,max_back=9000,min_sample=30,interval_ms=None):
    """Eventos historicos no superpuestos; distancias congeladas en unidades ATR.

    J se evalua con ATR de j. Solo resultados de j+1...j+horizon; no se
    incluyen cierres futuros al punto del plan ni casos tocados intrabar en
    ambos sentidos. Rango de datos debe ser contiguo en TF solicitado.
    """
    if len(bars)<horizon+45:
        return dict(status='NO CALIBRABLE',n=0,reason='Historial insuficiente para comparación de barreras.')
    end=len(bars)-horizon-1
    start=max(30,end-max_back)
    counts={'tp':0,'sl':0,'none':0,'ambiguous':0}
    times=[];all_cases=0
    expected=interval_ms
    if expected is None:
        steps=[right['t']-left['t'] for left,right in zip(bars,bars[1:])
               if right['t']>left['t']]
        if not steps:
            return dict(status='NO CALIBRABLE',n=0,reason='Marcas de tiempo inválidas.')
        expected=statistics.mode(steps)
    gaps=[0]
    for left,right in zip(bars,bars[1:]):
        gaps.append(gaps[-1]+(right['t']-left['t']!=expected))
    for j in range(start,end+1,horizon):
        if gaps[j+horizon]!=gaps[j-20]:continue
        close=bars[j]['c']
        a=atr_at(bars,j)
        if not a or a<=0 or close<=0:continue
        window=bars[j+1:j+horizon+1]
        if len(window)<horizon:continue
        tdist=tp_atr*a;sdist=sl_atr*a
        if side=='LONG':tp=close+tdist;sl=close-sdist
        else:tp=close-tdist;sl=close+sdist
        if tp<=0 or sl<=0:continue
        all_cases+=1
        for step,b in enumerate(window,1):
            hit_tp=(b['h']>=tp if side=='LONG' else b['l']<=tp)
            hit_sl=(b['l']<=sl if side=='LONG' else b['h']>=sl)
            if hit_tp and hit_sl:counts['ambiguous']+=1;break
            if hit_tp:counts['tp']+=1;times.append(step);break
            if hit_sl:counts['sl']+=1;break
        else:counts['none']+=1
    definitive=all_cases-counts['ambiguous']
    result=dict(status='NO CALIBRABLE',n=definitive,total=all_cases,
                wins=counts['tp'],losses=counts['sl'],censored=counts['none'],ambiguous=counts['ambiguous'],
                horizon_bars=horizon,median_bars=statistics.median(times) if times else None,
                observed_fraction=None,ci95=None,reason='')
    if definitive>=min_sample:
        result['status']='EXPLORATORIO';result['observed_fraction']=counts['tp']/definitive
        result['ci95']=_wilson(counts['tp'],definitive)
        result['reason']='Frecuencia historica descriptiva; NO probabilidad calibrada ni validacion fuera de muestra.'
    else:
        result['reason']=f'Solo {definitive} episodios completos/interpretables; minimo {min_sample}.'
    return result


def build_plan(bars,technical,tf='5m',side='LONG',cost_pct=0.30,horizon=12):
    """Sugiere niveles condicionados al ultimo cierre; sin abrir operaciones.

    cost_pct es coste ida y vuelta supuesto en porcentaje del nocional (tasas
    y deslizamiento juntos). Precio de entrada = ultimo cierre conocido;
    no sustituye la ejecucion real. R/R se muestra sobre beneficio/riesgo NETOS.
    """
    result=dict(tf=tf,side=side,status='SIN DATOS',source='Precio de entrada hipotetico = ultimo cierre de vela',
                targets=[],sl=None,entry=None,cost_pct=cost_pct,horizon=horizon,asof=None,
                warnings=[],statistics_note='Frecuencias historicas NO implican eficacia fuera de muestra.')
    if side not in ('LONG','SHORT'):raise ValueError('Escenario debe ser LONG o SHORT')
    if not isinstance(cost_pct,(float,int)) or not math.isfinite(cost_pct) or not 0<=cost_pct<=5:
        raise ValueError('Coste total entre 0 y 5%')
    if not isinstance(horizon,int) or not 3<=horizon<=100:
        raise ValueError('Horizonte entre 3 y 100 velas')
    if not bars or not technical or not technical.get('sufficient'):
        result['warnings'].append('No hay suficientes velas cerradas para niveles estructurales.');return result
    interval_ms=TF_MIN[tf]*60000
    if any(right['t']-left['t']!=interval_ms for left,right in zip(bars,bars[1:])):
        result['warnings'].append('Hay huecos en el gráfico. Actualiza las velas antes de calcular TP/SL.')
        return result
    p=float(bars[-1]['c']);n=len(bars)
    if p<=0:return result
    a=atr_at(bars,n-1) or max((max(x['h'] for x in bars[-15:])-min(x['l'] for x in bars[-15:]))/5,p*.001)
    a=max(a,p*.0001)
    result.update(status='ESCENARIO CONDICIONADO',entry=p,atr=a,asof=bars[-1]['t'],
                  horizon_minutes=TF_MIN.get(tf,1)*horizon)
    def favorable(v):return (v>p if side=='LONG' else v<p)
    def unfavorable(v):return (v<p if side=='LONG' else v>p)
    level_candidates=[]
    for lv in technical.get('levels',[]):
        if lv['kind']==('resistance' if side=='LONG' else 'support'):
            level_candidates.append((float(lv['price']),lv.get('label','Nivel local')))
    sc=technical.get('scenario',{})
    if sc:
        level_candidates.append((float(sc['up_level'] if side=='LONG' else sc['down_level']),'Ruptura R' if side=='LONG' else 'Pérdida S'))
    metrics=technical.get('metrics',{})
    channel_key='channel_upper' if side=='LONG' else 'channel_lower'
    if channel_key in metrics:level_candidates.append((float(metrics[channel_key]),'Canal regresión'))
    piv=technical.get('pivots')
    if piv:
        keys=('R1','R2') if side=='LONG' else ('S1','S2')
        for key in keys:level_candidates.append((float(piv[key]),'Pivote '+key))
    # Objetivos de continuacion como alternativa a falta de niveles visibles.
    wave=metrics.get('wave_median_pct')
    if wave and wave>0:
        level_candidates.append((p*(1+wave/100) if side=='LONG' else p*(1-wave/100),'Amplitud onda histórica'))
    # SL: soporte/resistencia confirmado más cercano y suficientemente distante;
    # si falla se utiliza 1.5 ATR como referencia de volatilidad, no stop garantizado.
    sl_candidates=[]
    for lv in technical.get('levels',[]):
        if lv['kind']==('support' if side=='LONG' else 'resistance'):
            sl_candidates.append((float(lv['price']),lv.get('label','Nivel opuesto')))
    if sc:
        sl_candidates.append((float(sc['down_level'] if side=='LONG' else sc['up_level']),
                              'Soporte de decisión' if side=='LONG' else 'Resistencia de decisión'))
    if piv:
        keys=('S1','S2') if side=='LONG' else ('R1','R2')
        for key in keys:sl_candidates.append((float(piv[key]),'Pivote '+key))
    valid_sl=sorted([(abs(p-v),v,src) for v,src in sl_candidates if v>0 and unfavorable(v) and .8*a<=abs(p-v)<=4*a])
    if valid_sl:
        _,stop,stop_source=valid_sl[0]
    else:
        stop=p+(-1 if side=='LONG' else 1)*1.5*a;stop_source='Referencia 1,5 ATR (sin soporte confirmado)'
        result['warnings'].append('SL por volatilidad: no hay soporte/resistencia cercana validada.')
    stop=max(stop,p*.0000001)
    result['sl']={'price':stop,'source':stop_source,'gross_loss_pct':100*abs(stop-p)/p,
                  'net_loss_pct':100*abs(stop-p)/p+cost_pct,'distance_atr':abs(stop-p)/a}
    min_distance=max(.8*a,p*(cost_pct+.07)/100)
    # Niveles estructurales primero, rellenar con proyecciones ATR identificadas.
    valid=[(abs(v-p),v,src) for v,src in level_candidates if v>0 and favorable(v) and abs(v-p)>=min_distance]
    for mul in (1.25,2.0,3.0,4.2,5.5,7.0):
        v=p+(1 if side=='LONG' else -1)*max(mul*a,min_distance+(mul-1)*a)
        if v>0:valid.append((abs(v-p),v,f'Proyección {mul:g} ATR'))
    valid.sort(key=lambda obj:obj[0])
    selected=[]
    spacing=max(.6*a,p*.0004)
    for dist,v,src in valid:
        if selected and dist-selected[-1][0]<spacing:continue
        selected.append((dist,v,src))
        if len(selected)>=3:break
    for ix,(dist,v,src) in enumerate(selected,1):
        gain=100*dist/p;net=gain-cost_pct
        risk=result['sl']['net_loss_pct']
        rr=net/risk if risk>0 else None
        hist=historical_barriers(bars,side,dist/a,result['sl']['distance_atr'],horizon=horizon,interval_ms=interval_ms)
        result['targets'].append(dict(name=f'TP{ix}',price=v,source=src,
             gross_gain_pct=gain,net_gain_pct=net,rr_net=rr,
             distance_atr=dist/a,stats=hist,
             estimated_minutes=(hist['median_bars']*TF_MIN[tf] if hist.get('status')=='EXPLORATORIO' and hist['median_bars'] is not None else None)))
    if not result['targets']:
        result['status']='OBJETIVOS NO DISPONIBLES'
        result['warnings'].append('No existen objetivos de precio positivos adecuados para este escenario.')
    if result['targets'] and all(t['rr_net']<1 for t in result['targets']):
        result['warnings'].append('Todos los objetivos tienen beneficio/riesgo neto inferior a 1:1 en este escenario.')
    result['warnings'].append('Precios matemáticos: verificar tickSize, spread BID/ASK y liquidez real antes de intentar operar.')
    if 'RUPTURA' not in sc.get('state',''):
        result['warnings'].append('Estructura sin ruptura confirmada: el plan NO indica entrar en el mercado.')
    result['warnings'].append('Los costes son un supuesto editable; no incluyen funding, impacto adicional ni liquidación.')
    return result
