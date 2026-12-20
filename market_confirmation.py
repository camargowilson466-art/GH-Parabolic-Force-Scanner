"""Public market confirmation. This module has no account or order endpoints."""
from collections import deque
from dataclasses import dataclass
import json
from math import isfinite
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener

WINDOW = 5.
FRESHNESS = 2.5
MIN_BPS = 1.
CONFIRMED = 'Confirmada'
PENDING = 'Pendiente'
DIVERGENT = 'Divergente'
UNAVAILABLE = 'Sin datos comparables'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


SPOT = build_opener(NoRedirect())


def spot_request(route, **params):
    if route not in ('ticker/bookTicker','aggTrades','klines'):
        raise ValueError('Ruta Spot fuera de solo lectura')
    with SPOT.open('https://api.binance.com/api/v3/'+route+'?'+urlencode(params),timeout=4) as response:
        return json.load(response)


@dataclass(frozen=True)
class Decision:
    state: str
    detail: str

    def __str__(self):
        return f'{self.state} · {self.detail}'


@dataclass(frozen=True)
class Snapshot:
    spot_bps: float | None = None
    futures_bps: float | None = None
    delta: float | None = None
    reason: str = ''
    futures_delta: float | None = None

    def decide(self, direction):
        if self.reason or self.delta is None or self.futures_delta is None:
            return Decision(UNAVAILABLE,self.reason or 'Sin ejecuciones comparables en ambos mercados')
        if not direction:
            return Decision(PENDING,'Señal sin dirección')
        detail = (f'Spot {self.spot_bps:+.1f} pb · Futures {self.futures_bps:+.1f} pb'
                  f' · delta Spot {self.delta:+.0%} / Futures {self.futures_delta:+.0%}')
        spot = direction*self.spot_bps
        futures = direction*self.futures_bps
        delta = min(direction*self.delta,direction*self.futures_delta)
        if spot<=-MIN_BPS or futures<=-MIN_BPS or delta<=-.10:
            return Decision(DIVERGENT,detail)
        if spot>=MIN_BPS and futures>=MIN_BPS and delta>=.10:
            return Decision(CONFIRMED,detail)
        return Decision(PENDING,detail)


def flow_delta(trades):
    buy = sell = 0.
    for notional, seller_aggressive in trades:
        if seller_aggressive:
            sell += notional
        else:
            buy += notional
    return (buy-sell)/(buy+sell) if buy+sell>0 else None


def sample(series, now):
    if not series or not 0<=now-series[-1][0]<=FRESHNESS:
        return None
    anchor = next((point for point in reversed(series) if point[0]<=now-WINDOW),None)
    if anchor is None or now-WINDOW-anchor[0]>FRESHNESS:
        return None
    return (series[-1][1]/anchor[1]-1)*10_000


class MarketConfirmation:
    """One reader for the symbol selected in Libro en vivo."""
    def __init__(self):
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.symbol = ''
        self.generation = 0
        self.spot = deque(maxlen=32)
        self.futures = deque(maxlen=128)
        self.futures_stream = None
        self.last_exchange = None
        self.delta = None
        self.futures_delta = None
        self.reason = 'Reuniendo cotizaciones'
        threading.Thread(target=self.worker,daemon=True).start()

    def select(self, symbol):
        with self.lock:
            if symbol!=self.symbol:
                self.symbol = symbol
                self.generation += 1
                self.spot.clear()
                self.futures.clear()
                self.futures_stream = None
                self.last_exchange = None
                self.delta = None
                self.futures_delta = None
                self.reason = 'Reuniendo cotizaciones'

    def on_futures(self, stream, symbol, stamp, levels, trades):
        now = time.monotonic()
        bid,ask = (float(side[0][0]) for side in levels)
        with self.lock:
            if symbol!=self.symbol or not (0<bid<ask):
                return
            if stream is not self.futures_stream:
                self.futures.clear()
                self.futures_stream = stream
                self.last_exchange = None
            if self.last_exchange is not None:
                if stamp<=self.last_exchange:
                    return
                if stamp-self.last_exchange>FRESHNESS*1000:
                    self.futures.clear()
            self.last_exchange = stamp
            if self.futures and now-self.futures[-1][0]>FRESHNESS:
                self.futures.clear()
            self.futures.append((now,(bid+ask)/2))
            self.futures_delta = flow_delta(
                (float(price)*quantity,side==0) for t,price,quantity,side in trades
                if stamp-int(WINDOW*1000)<t<=stamp)

    def snapshot(self, symbol, stream=None):
        with self.lock:
            if not symbol or symbol!=self.symbol or (stream is not None and stream is not self.futures_stream):
                return Snapshot(reason='Esperando ambos mercados')
            now = time.monotonic()
            spot = sample(self.spot,now)
            futures = sample(self.futures,now)
            if spot is None or futures is None:
                return Snapshot(reason=self.reason or 'Cotizaciones incompletas o atrasadas')
            if abs(self.spot[-1][0]-self.futures[-1][0])>FRESHNESS:
                return Snapshot(reason='Cotizaciones sin sincronía suficiente')
            return Snapshot(spot,futures,self.delta,futures_delta=self.futures_delta)

    def worker(self):
        while not self.closed.is_set():
            with self.lock:
                symbol,generation = self.symbol,self.generation
            delay = 1.
            if symbol:
                try:
                    started = time.monotonic()
                    quote = spot_request('ticker/bookTicker',symbol=symbol)
                    received = time.monotonic()
                    end = int(time.time()*1000)
                    trades = spot_request('aggTrades',symbol=symbol,limit=1000)
                    bid,ask = float(quote['bidPrice']),float(quote['askPrice'])
                    if not (isfinite(ask) and 0<bid<=ask and received-started<=1.):
                        raise ValueError('Cotización Spot inválida o lenta')
                    # The local clock gives a bounded alignment for the untimestamped quote.
                    cutoff = end-int(WINDOW*1000)
                    delta = None
                    if not trades or len(trades)<1000 or int(trades[0]['T'])<=cutoff:
                        delta = flow_delta(
                            (float(trade['q'])*float(trade['p']),trade['m']) for trade in trades
                            if cutoff<int(trade['T'])<=end)
                    with self.lock:
                        if generation==self.generation:
                            if self.spot and received-self.spot[-1][0]>FRESHNESS:
                                self.spot.clear()
                            self.spot.append((received,(bid+ask)/2))
                            self.delta,self.reason = delta,''
                except (OSError,ValueError,TypeError,KeyError,IndexError) as exc:
                    invalid = isinstance(exc,HTTPError) and exc.code==400
                    delay = 30. if invalid else 2.
                    with self.lock:
                        if generation==self.generation:
                            self.spot.clear()
                            self.reason = ('Par Spot no disponible' if invalid
                                           else 'Feed Spot no disponible')
            # Symbol changes interrupt backoff without sharing old market data.
            for _ in range(round(delay*4)):
                if self.closed.wait(.25):
                    return
                with self.lock:
                    if generation!=self.generation:
                        break

    def close(self):
        self.closed.set()


def breakout(sets, latest):
    """Same 5-minute structure interval for the two markets, own price levels."""
    one, five = sets
    recent = [row for row in one if latest-180_000<=int(row[0])<latest]
    boundary = (latest-180_000)//300_000*300_000
    base = [row for row in five if int(row[6])<boundary][-12:]
    if (len(recent)!=3 or len(base)!=12
            or [int(row[0]) for row in recent]!=list(range(latest-180_000,latest,60_000))
            or [int(row[0]) for row in base]!=list(range(boundary-3_600_000,boundary,300_000))):
        raise ValueError('Ventanas de velas sin cobertura comparable')
    resistance = max(float(row[2]) for row in base)
    support = min(float(row[3]) for row in base)
    ranges = []
    for i,row in enumerate(base):
        high,low = float(row[2]),float(row[3])
        previous = float(base[i-1][4]) if i else float(row[1])
        ranges.append(max(high-low,abs(high-previous),abs(low-previous)))
    buffer = sum(ranges)/len(ranges)*.10
    signals = [(int(row[0])+60_000,1 if float(row[4])>resistance+buffer
                else -1 if float(row[4])<support-buffer else 0) for row in recent]
    stamp,direction = signals[-1]
    if not direction:
        return 0,None,None
    for earlier,previous in reversed(signals[:-1]):
        if previous!=direction:
            break
        stamp = earlier
    return direction,resistance if direction==1 else support,stamp


def technical_confirmation(symbol, futures_request, latest):
    sets = []
    for request in (spot_request,lambda route,**params: futures_request('/fapi/v1/'+route,params)):
        sets.append(tuple(request('klines',symbol=symbol,interval=interval,limit=limit,endTime=latest-1)
                          for interval,limit in (('1m',3),('5m',16))))
    (spot,spot_level,spot_stamp),(futures,futures_level,futures_stamp) = (breakout(rows,latest) for rows in sets)
    if spot==futures and spot:
        lead = ('mismo minuto' if spot_stamp==futures_stamp else
                'Spot primero' if spot_stamp<futures_stamp else 'Futures primero')
        if min(spot_stamp,futures_stamp)==latest-120_000:
            lead = 'orden previo no verificable'
        return Decision(CONFIRMED,f'{"Alcista" if spot==1 else "Bajista"} · niveles Spot {spot_level:.8g} / Futures {futures_level:.8g} · {lead}')
    if spot and futures:
        return Decision(DIVERGENT,'Rupturas en direcciones distintas')
    if spot or futures:
        return Decision(PENDING,f'Solo {"Spot" if spot else "Futures"} cerró fuera de su rango')
    return Decision(PENDING,'Ambos mercados dentro de su rango')
