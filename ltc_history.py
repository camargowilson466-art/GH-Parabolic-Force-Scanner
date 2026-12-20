"""Historical warm-up, kept separate from the model using observed order books."""
from bisect import bisect_right
from collections import Counter
import time

from ltc_training import (ACTIONS, FEE_AND_SLIPPAGE, HORIZON, M3, M5, WIDTH,
                          gradient_step, predict, pattern, simulate, viable, volume_profile)

DAY = 86_400_000
HISTORY_DAYS = 30
MAX_HISTORY_DAYS = 180
EPOCHS = 8
MIN_TRAIN = 20
MIN_TEST = 10
ESTIMATED_SPREAD = .0002


def download_bars(request, symbol, tf, interval, cutoff, cancel, days=None):
    end = cutoff//interval*interval
    cursor = end-(HISTORY_DAYS if days is None else days)*DAY
    rows = []
    while cursor < end and not cancel.is_set():
        page = request('/fapi/v1/klines', dict(symbol=symbol,interval=tf,startTime=cursor,
                                               endTime=end-1,limit=1000))
        if not isinstance(page,list):
            raise ValueError('Respuesta de velas históricas inválida.')
        if not page:
            break
        rows.extend(row for row in page if cursor<=int(row[0])<end)
        following = int(page[-1][0])+interval
        if following<=cursor:
            raise ValueError('Paginación histórica sin avance.')
        cursor = following
    return rows


def bars_with_volume(rows):
    return [dict(t=int(r[0]),o=float(r[1]),h=float(r[2]),l=float(r[3]),c=float(r[4]),v=float(r[5]))
            for r in rows]


def continuous(window, interval):
    return all(b['t']-a['t']==interval for a,b in zip(window,window[1:]))


def opportunities(raw3, raw5, source_tf, trend, cancel, diagnostics):
    bars3, bars5 = bars_with_volume(raw3), bars_with_volume(raw5)
    closes5 = [b['t']+M5 for b in bars5]
    next_index = 0
    cost = FEE_AND_SLIPPAGE+ESTIMATED_SPREAD
    for i in range(47,len(bars3)-HORIZON):
        if cancel.is_set():
            return
        if i<next_index:
            continue
        cutoff = bars3[i]['t']+M3
        j = bisect_right(closes5,cutoff)
        if j<48 or cutoff-closes5[j-1]>=M5:
            continue
        past3, past5 = bars3[i-47:i+1], bars5[j-48:j]
        if not continuous(past3,M3) or not continuous(past5,M5):
            continue
        if source_tf=='5m' and (i>47 and bars3[i-1]['t']+M3>=closes5[j-1]):
            continue
        trend_raw = raw3[i-23:i+1] if source_tf=='3m' else raw5[j-24:j]
        direction = trend(trend_raw)
        if not direction:
            continue
        diagnostics['trends'] += 1
        sign = 1 if direction['trend_side']=='LONG' else -1
        # Approximation: place each 5m candle's volume at its typical price.
        profile = volume_profile([dict(p=(b['h']+b['l']+b['c'])/3,q=b['v']) for b in past5[-6:]])
        setup = pattern(past3,past5,sign,profile) if profile else None
        if not setup:
            continue
        diagnostics['patterns'] += 1
        future = bars3[i+1:i+1+HORIZON]
        if future[0]['t']!=cutoff or not continuous(future,M3):
            continue
        close, atr, stop, target = (setup[key] for key in ('close','atr','stop','target'))
        base_volume = sum(float(r[5]) for r in trend_raw[-21:-1])/20
        rvol = float(trend_raw[-1][5])/base_volume if base_volume>0 else 0.
        features = [1.,float(sign),min(3,abs(direction['trend_atr']))/3,direction['trend_efficiency'],
                    min(3,abs(close-stop)/atr)/3,min(3,abs(target-close)/atr)/3,
                    min(3,atr/close*100)/3,min(3,ESTIMATED_SPREAD*1000)/3,0.,min(3,rvol)/3]
        trial = dict(sign=sign,stop=stop,reference=close,atr=atr,cost=cost,limit=close-sign*.25*atr)
        results = []
        valid = []
        for action in range(len(ACTIONS)):
            tp = close+.85*(target-close) if action%2 else target
            reference = close if action<2 else trial['limit']
            admissible = viable(reference,stop,tp,sign,cost)
            valid.append(admissible)
            results.append(simulate(dict(trial,action=action,target=tp),future) if admissible else None)
        if any(valid):
            next_index = i+HORIZON
            yield dict(start=cutoff,end=future[-1]['t']+M3,features=features,valid=valid,results=results)


def metrics(values, total):
    pnl = peak = drawdown = 0.
    for value in values:
        pnl += value
        peak = max(peak,pnl)
        drawdown = max(drawdown,peak-pnl)
    n = len(values)
    return dict(n=n,net=round(pnl,2),mean=round(pnl/n,2) if n else None,
                per_candidate=round(pnl/total,2) if total else None,drawdown=round(drawdown,2))


def evaluate(episodes, split, cancel):
    train = [row for row in episodes if row['end']<=split]
    test = [row for row in episodes if row['start']>=split]
    weights = [[0.]*WIDTH for _ in ACTIONS]
    direction = [0.]*WIDTH
    outcome = [0.]*WIDTH
    counts = [sum(row['results'][i] is not None for row in train) for i in range(len(ACTIONS))]
    errors = []
    for _ in range(EPOCHS):
        losses = []
        for row in train:
            if cancel.is_set():
                return None
            for i,result in enumerate(row['results']):
                if result is None:
                    continue
                losses.append(gradient_step(weights[i],row['features'],result['net']/100))
                if i==0 and result['up'] is not None:
                    gradient_step(direction,row['features'],result['up'],binary=True)
                if i==0 and result['reason'] in ('TP','SL'):
                    gradient_step(outcome,row['features'],int(result['reason']=='TP'),binary=True)
        errors.append(round(sum(losses)/len(losses),5) if losses else None)
    model_net, fixed_net = [], []
    for row in test:
        scores = {i:predict(weights[i],row['features']) for i in range(len(ACTIONS))
                  if row['valid'][i] and counts[i]>=MIN_TRAIN}
        best = max(scores,key=scores.get) if scores else None
        if best is not None and scores[best]>0 and row['results'][best] is not None:
            model_net.append(row['results'][best]['net'])
        if row['results'][0] is not None:
            fixed_net.append(row['results'][0]['net'])
    model, fixed = metrics(model_net,len(test)), metrics(fixed_net,len(test))
    enough = model['n']>=MIN_TEST and max(counts,default=0)>=MIN_TRAIN
    favourable = enough and model['net']>max(0,fixed['net'])
    return dict(train=len(train),test=len(test),counts=counts,losses=errors,
                model=model,fixed=fixed,weights=weights,direction=direction,outcome=outcome,
                conclusion='Superó las referencias en esta prueba' if favourable else
                'Sin mejora neta frente a las referencias' if enough else 'Muestra insuficiente')


def study(request, row, trend, cancel, now=None, interim=None):
    cutoff = int(time.time()*1000) if now is None else now
    symbol, tf = row['symbol'], row['tf']
    raw3, raw5 = [], []
    previous_days = 0
    report = None
    for days in (HISTORY_DAYS,90,MAX_HISTORY_DAYS):
        before = cutoff-previous_days*DAY
        extension = days-previous_days
        raw3 = download_bars(request,symbol,'3m',M3,before,cancel,extension)+raw3
        raw5 = download_bars(request,symbol,'5m',M5,before,cancel,extension)+raw5
        if cancel.is_set():
            return None
        split = cutoff-(days*3//10)*DAY
        diagnostics = Counter(trends=0,patterns=0)
        episodes = list(opportunities(raw3,raw5,tf,trend,cancel,diagnostics))
        if cancel.is_set():
            return None
        report = evaluate(episodes,split,cancel)
        if report is None:
            return None
        report.update(symbol=symbol,tf=tf,cutoff=cutoff,split=split,days=days,
                      bars3=len(raw3),bars5=len(raw5),trends=diagnostics['trends'],
                      patterns=diagnostics['patterns'])
        if max(report['counts'])>=MIN_TRAIN and report['test']>=MIN_TEST:
            break
        if days<MAX_HISTORY_DAYS and interim:
            interim(report)
        previous_days = days
    return report
