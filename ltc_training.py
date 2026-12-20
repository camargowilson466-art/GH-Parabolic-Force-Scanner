"""Continuous paper training on confirmed LTC-like setups and public market data."""
import json
import math
import os
from pathlib import Path
import tempfile
import time

from technical_patterns import confirmed_swings
from tp_sl_research import atr_at

M3 = 180_000
M5 = 300_000
HORIZON = 10
PROFILE_MS = 6 * M5
FEE_AND_SLIPPAGE = .0014
MIN_EVALUATED = 30
STEP = .025
WIDTH = 10
ACTIONS = ('Confirmación / zona siguiente', 'Confirmación / TP cercano',
           'Retroceso / zona siguiente', 'Retroceso / TP cercano')


def closed_bars(raw, interval, now):
    bars = [dict(t=int(r[0]), o=float(r[1]), h=float(r[2]), l=float(r[3]), c=float(r[4]))
            for r in raw if int(r[0]) + interval <= now]
    if not bars or bars[-1]['t'] + 2 * interval <= now or any(
            b['t'] - a['t'] != interval for a, b in zip(bars, bars[1:])):
        return []
    return bars


def volume_profile(trades):
    prices = [(float(t['p']), float(t['q'])) for t in trades]
    if not prices:
        return None
    low, high = min(p for p, _ in prices), max(p for p, _ in prices)
    if high <= low:
        return None
    width = (high - low) / 24
    volume = [0.] * 24
    for price, quantity in prices:
        volume[min(23, int((price-low)/width))] += quantity
    poc = max(range(24), key=volume.__getitem__)
    lower = upper = poc
    total = volume[poc]
    target = .70 * sum(volume)
    while total < target and (lower > 0 or upper < 23):
        if upper == 23 or (lower > 0 and volume[lower-1] >= volume[upper+1]):
            lower -= 1
            total += volume[lower]
        else:
            upper += 1
            total += volume[upper]
    return low+(poc+.5)*width, low+lower*width, low+(upper+1)*width


def profile_trades(request, symbol, end, cancel):
    start = end - PROFILE_MS
    params = dict(symbol=symbol, startTime=start, endTime=end-1, limit=1000)
    trades = []
    for _ in range(4):
        if cancel.is_set():
            return None
        page = request('/fapi/v1/aggTrades', params)
        if not isinstance(page, list):
            return None
        trades.extend(t for t in page if start <= t['T'] < end)
        if len(page) < 1000 or page[-1]['T'] >= end:
            return trades
        params = dict(symbol=symbol, fromId=page[-1]['a']+1, limit=1000)
    return None


def book_sample(book):
    bids, asks = book['bids'][:10], book['asks'][:10]
    bid, ask = float(bids[0][0]), float(asks[0][0])
    if not 0 < bid < ask:
        raise ValueError('Libro cruzado o sin precios válidos.')
    buy, sell = (sum(float(p)*float(q) for p,q in side) for side in (bids, asks))
    if min(buy,sell) <= 0:
        raise ValueError('Profundidad no disponible.')
    mid = (ask+bid)/2
    return (ask-bid)/mid, (buy-sell)/(buy+sell), min(buy,sell), mid


def pattern(bars3, bars5, sign, zones):
    if len(bars3)<22 or len(bars5)<16:
        return None
    atr = atr_at(bars3, len(bars3)-1, period=14)
    if not atr:
        return None
    highs, lows = confirmed_swings(bars5, 2)
    supports, resistances = (lows, highs) if sign==1 else (highs, lows)
    if len(supports)<2 or sign*(supports[-1][1]-supports[-2][1])<=0:
        return None
    pivot = supports[-1][1]
    zone = min(zones, key=lambda level: abs(level-pivot))
    if abs(pivot-zone) > atr:
        return None
    close = bars3[-1]['c']
    pullback = bars3[-5:-1]
    extreme = min(b['l'] for b in pullback) if sign==1 else max(b['h'] for b in pullback)
    trigger = max(b['h'] for b in pullback[-2:]) if sign==1 else min(b['l'] for b in pullback[-2:])
    if abs(extreme-pivot)>atr or sign*(extreme-pivot)<-.25*atr or sign*(close-trigger)<=0:
        return None
    stop = min(extreme,pivot)-.15*atr if sign==1 else max(extreme,pivot)+.15*atr
    objectives = [p for _,p in resistances]+list(zones)
    objectives = [p for p in objectives if sign*(p-close)>0]
    if not objectives or sign*(close-stop)<.8*atr:
        return None
    target = min(objectives, key=lambda p: abs(p-close))
    return dict(close=close, atr=atr, pivot=pivot, zone=zone, stop=stop, target=target)


def viable(entry, stop, target, sign, cost):
    return (entry>0 and sign*(entry-stop)>0
            and sign*(target-entry)/entry-cost >= sign*(entry-stop)/entry+cost)


def simulate(trial, bars):
    """Future bars only, gap-aware stop and adverse intrabar ordering."""
    sign, stop, target = (trial[k] for k in ('sign','stop','target'))
    entry = None
    for i, bar in enumerate(bars):
        opening = bar['o']
        was_open = entry is not None
        if entry is None:
            if trial['action'] < 2:
                if i or abs(opening-trial['reference'])>.5*trial['atr']:
                    return None
                entry = opening
            else:
                if i>=3:
                    return None
                limit = trial['limit']
                if sign*((bar['l'] if sign==1 else bar['h'])-limit)>0:
                    continue
                entry = limit if sign*(opening-limit)>0 else opening
            if not viable(entry,stop,target,sign,trial['cost']):
                return None
        if was_open and sign*(opening-target)>=0:
            exit_price,reason = target,'TP'
            break
        stop_hit = sign*((bar['l'] if sign==1 else bar['h'])-stop)<=0
        tp_hit = sign*((bar['h'] if sign==1 else bar['l'])-target)>=0
        if stop_hit:
            exit_price = opening if sign*(opening-stop)<0 else stop
            reason = 'SL'
            break
        # An intrabar limit fill may occur after the candle touched TP.
        entered_at_open = trial['action']<2 or sign*(opening-trial['limit'])<=0
        if tp_hit and (was_open or entered_at_open):
            exit_price, reason = target, 'TP'
            break
    else:
        if entry is None:
            return None
        exit_price, reason = bars[-1]['c'], 'TIEMPO'
    raw = (exit_price/entry-1)
    return dict(net=10000*(sign*raw-trial['cost']), reason=reason,
                up=int(bars[-1]['c']>entry) if bars[-1]['c']!=entry else None)


def predict(weights, features):
    return sum(w*x for w,x in zip(weights,features))


def logistic(score):
    return 1/(1+math.exp(-max(-35,min(35,score))))


def gradient_step(weights, features, target, binary=False):
    predicted = predict(weights,features)
    if binary:
        predicted = logistic(predicted)
    error = predicted-target
    for i,x in enumerate(features):
        weights[i] -= STEP*(max(-2,min(2,error))*x + .002*weights[i])
    if binary:
        expected = predicted if target else 1-predicted
        return -math.log(max(1e-12,expected))
    return .5*error*error


def state_path():
    base = Path(os.environ.get('LOCALAPPDATA') or Path.home()/'.local'/'share')
    return base/'GH_Parabolico'/'entrenamiento_ltc_v1.json'


class Trainer:
    def __init__(self, request, path=None):
        self.request = request
        self.path = path or state_path()
        self.state = dict(weights=[[0.]*WIDTH for _ in ACTIONS], direction=[0.]*WIDTH,
                          outcome=[0.]*WIDTH, pending=[], seen={}, n=[0]*len(ACTIONS),
                          mean=[0.]*len(ACTIONS), last=None, suggestions={})
        if self.path.is_file():
            self.state = json.loads(self.path.read_text(encoding='utf-8'))

    def save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=self.path.parent,delete=False) as out:
            temp = Path(out.name)
            try:
                json.dump(self.state,out,allow_nan=False)
                out.close()
                temp.replace(self.path)
            finally:
                temp.unlink(missing_ok=True)

    def step(self, candidates, cancel, now=None):
        now = int(time.time()*1000) if now is None else now
        self.resolve(now,cancel)
        if cancel.is_set():
            return 'Pausado'
        pending = {trial['symbol'] for trial in self.state['pending']}
        if len(pending)>=10:
            return 'Esperando cierres de simulaciones abiertas'
        for row in candidates:
            key = row['symbol']+'|'+row['tf']
            if row['symbol'] in pending or self.state['seen'].get(key)==row['candle_utc']:
                continue
            result = self.observe(row, now, cancel)
            if not cancel.is_set():
                self.state['seen'][key] = row['candle_utc']
                self.save()
            return result
        return 'Esperando nuevos candidatos de Similares a LTC'

    def observe(self, row, now, cancel):
        symbol = row['symbol']
        sign = 1 if row['trend_side']=='LONG' else -1
        raw3 = self.request('/fapi/v1/klines',dict(symbol=symbol,interval='3m',limit=48))
        if cancel.is_set():
            return 'Pausado'
        raw5 = self.request('/fapi/v1/klines',dict(symbol=symbol,interval='5m',limit=48))
        bars3, bars5 = closed_bars(raw3,M3,now), closed_bars(raw5,M5,now)
        if not bars3 or not bars5 or cancel.is_set():
            return 'Esperando velas cerradas y continuas'
        profile = volume_profile(profile_trades(self.request,symbol,bars5[-1]['t']+M5,cancel) or [])
        if profile is None:
            return symbol+' · VPVR incompleto'
        setup = pattern(bars3,bars5,sign,profile)
        if not setup or cancel.is_set():
            return symbol+' · Esperando retroceso confirmado en zona VPVR'
        depth = dict(symbol=symbol,limit=10)
        first = book_sample(self.request('/fapi/v1/depth',depth))
        if cancel.wait(.7):
            return 'Pausado'
        second = book_sample(self.request('/fapi/v1/depth',depth))
        spread = max(first[0],second[0])
        imbalance = sign*min(sign*first[1],sign*second[1])
        if spread>.0015 or min(first[2],second[2])<250 or sign*imbalance<-.10:
            return symbol+' · Spread, profundidad o desequilibrio desfavorables'
        observed = int(time.time()*1000)
        start = (observed//M3+1)*M3
        cost = FEE_AND_SLIPPAGE + spread
        close,atr,stop,target = (setup[k] for k in ('close','atr','stop','target'))
        if abs(second[3]-close)>.5*atr:
            return symbol+' · El precio se alejó de la confirmación'
        near = close + .85*(target-close)
        retest = close-sign*.25*atr
        variants = [(idx, close if idx<2 else retest, near if idx%2 else target)
                    for idx in range(len(ACTIONS))]
        if not any(viable(entry,stop,tp,sign,cost) for _,entry,tp in variants):
            return symbol+' · Beneficio/riesgo insuficiente tras costes'
        features = [1., float(sign), min(3,abs(row['trend_atr']))/3, row['trend_efficiency'],
                    min(3,abs(close-stop)/atr)/3, min(3,abs(target-close)/atr)/3,
                    min(3,atr/close*100)/3, min(3,spread*1000)/3,
                    sign*imbalance, min(3,row['rvol'])/3]
        scores = [100*predict(weights,features) for weights in self.state['weights']]
        ready = [i for i,entry,tp in variants if self.state['n'][i]>=MIN_EVALUATED
                 and self.state['mean'][i]>0 and scores[i]>0 and viable(entry,stop,tp,sign,cost)]
        best = max(ready,key=scores.__getitem__) if ready else None
        if cancel.is_set():
            return 'Pausado'
        entry = close if best is None or best<2 else retest
        objective = near if best is not None and best%2 else target
        self.state['suggestions'] = {key:value for key,value in self.state['suggestions'].items()
                                     if value['start']>observed}
        self.state['suggestions'][symbol] = dict(symbol=symbol,side=row['trend_side'],start=start,
            entry=entry, stop=stop,target=objective, zone=setup['zone'],pivot=setup['pivot'],
            spread=spread, imbalance=imbalance, depth=min(first[2],second[2]),
            stop_atr=abs(entry-stop)/atr,
            action=ACTIONS[best] if best is not None else 'Esperar',
            probability=logistic(predict(self.state['direction'],features)),
            outcome=logistic(predict(self.state['outcome'],features)),
            predicted=scores[best] if best is not None else 0.)
        for i in range(len(ACTIONS)):
            self.state['pending'].append(dict(symbol=symbol,start=start,sign=sign,
                features=features,cost=cost,stop=stop,target=near if i%2 else target,atr=atr,
                reference=close,limit=retest,action=i,estimate=scores[i]))
        return symbol+' · 4 variantes en simulación'

    def resolve(self, now, cancel):
        candidates = self.state['pending']
        trial = next((p for p in candidates if p['start']+HORIZON*M3<=now),None)
        if trial is None or cancel.is_set():
            return
        start, symbol = trial['start'], trial['symbol']
        end = start+HORIZON*M3
        raw = self.request('/fapi/v1/klines',dict(symbol=symbol,interval='3m',startTime=start,
                                                 endTime=end-1,limit=HORIZON))
        bars = closed_bars(raw,M3,end)
        if cancel.is_set():
            return
        group = [p for p in candidates if p['symbol']==symbol and p['start']==start]
        if len(bars)==HORIZON and bars[0]['t']==start:
            for item in group:
                result = simulate(item,bars)
                if result is None:
                    continue
                idx,x = item['action'],item['features']
                target = result['net']/100
                error = item['estimate']-result['net']
                loss = gradient_step(self.state['weights'][idx],x,target)
                self.state['n'][idx] += 1
                n = self.state['n'][idx]
                old = self.state['mean'][idx]
                self.state['mean'][idx] = old+(result['net']-old)/n
                if idx==0 and result['up'] is not None:
                    gradient_step(self.state['direction'],x,result['up'],binary=True)
                if idx==0 and result['reason'] in ('TP','SL'):
                    gradient_step(self.state['outcome'],x,int(result['reason']=='TP'),binary=True)
                self.state['last'] = dict(symbol=symbol,loss=loss,error=error,
                                           net=result['net'],reason=result['reason'])
        elif now-end<2*M3:
            return
        self.state['pending'] = [p for p in candidates if p not in group]
        self.save()
