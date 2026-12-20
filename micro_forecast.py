"""Public USD-M depth and trade streaming, with causal five-second evaluation."""
from collections import defaultdict, deque
import json
import math
import queue
import struct
import threading
import time
from decimal import Decimal, InvalidOperation
from types import MappingProxyType

from ef_model import BookFrame
from live_flows import _send_frame, _ws_connect
from ltc_training import volume_profile
from technical_patterns import confirmed_swings

LEVELS = 12
WINDOW = 5000
FRESH = 1200
GRACE = 400
GOAL = .5
HISTORY_STEPS = (0,50,100,200,400,800,1000)
HISTORY_REFRESH = 15_000
RETURN_CAP = 2.0
LEARNING_RATE = 0.35
HUBER_DELTA = 0.5
GRADIENT_EPSILON = 1e-12
BLOCK = 30
TRAIN_UPDATES = 10
NUMERIC_TOLERANCE = 1e-10
BASE_FEATURES = ('sesgo','desequilibrio cerca','desequilibrio medio','desequilibrio lejos',
            'flujo agresor','variación neta del libro','spread en %','retorno reciente en %')

STRATEGY_FEATURES = ('presión por nivel','confluencia pivotes','confluencia VPVR')
FEATURES = BASE_FEATURES + STRATEGY_FEATURES
STRATEGY_WEIGHTS = (0.08,0.06,0.06)
PROFILE_WINDOW = 300_000
PIVOT_INTERVAL = 30_000


def liquidity_context(trades, now):
    recent = [trade for trade in trades if now-PROFILE_WINDOW <= trade[0] <= now]
    profile = volume_profile([{'p':p,'q':q} for _,p,q,_ in recent])
    buckets = {}
    for timestamp,p,_,_ in recent:
        opened = timestamp//PIVOT_INTERVAL*PIVOT_INTERVAL
        if opened < recent[0][0] or opened+PIVOT_INTERVAL > now:
            continue
        price = float(p)
        bar = buckets.setdefault(opened,{'h':price,'l':price})
        bar['h'] = max(bar['h'],price)
        bar['l'] = min(bar['l'],price)
    highs,lows = [],[]
    run = []
    for opened,bar in sorted(buckets.items()):
        if run and opened != run[-1][0]+PIVOT_INTERVAL:
            tops,bottoms = confirmed_swings([b for _,b in run],2)
            highs.extend(tops)
            lows.extend(bottoms)
            run.clear()
        run.append((opened,bar))
    tops,bottoms = confirmed_swings([b for _,b in run],2)
    highs.extend(tops)
    lows.extend(bottoms)
    return profile or (), tuple(p for _,p in lows), tuple(p for _,p in highs)


def level_strategy(depth, trades, price, zones):
    executed = [defaultdict(float),defaultdict(float)]
    for _,level,quantity,side in trades:
        executed[side][level] += quantity
    profile,supports,resistances = zones
    pressure = pivot = vpvr = mass = 0.
    for side,levels in enumerate(depth):
        sign = 1 if side == 0 else -1
        pivots = supports if side == 0 else resistances
        visible_levels = dict(levels)
        prices = sorted(visible_levels.keys() | executed[side].keys(),
                        key=lambda level: (abs(float(level)-price),level))
        for rank,level in enumerate(prices,1):
            visible = visible_levels.get(level,0.)
            distance = abs(float(level)-price)/price
            weight = 1/(rank**0.5*(1+distance*1000))
            aggressor = executed[side][level]
            # Visible liquidity supports its side. Executions consuming it oppose it.
            strength = weight*(visible-aggressor)
            mass += weight*(visible+aggressor)
            pressure += sign*strength
            if pivots:
                pivot += sign*strength/(1+1000*min(abs(float(level)-p) for p in pivots)/price)
            if profile:
                vpvr += sign*strength/(1+1000*min(abs(float(level)-p) for p in profile)/price)
    return (pressure/mass,pivot/mass,vpvr/mass) if mass else (0.,0.,0.)


def binance_clock(request):
    """Estimate exchange time from the midpoint of a bounded round trip."""
    before = time.monotonic()
    server_ms = int(request('/fapi/v1/time',{})['serverTime'])
    after = time.monotonic()
    round_trip_ms = (after-before)*1000
    if server_ms <= 0 or round_trip_ms > FRESH:
        raise ValueError(f'Reloj de Binance no verificable · ida y vuelta {round_trip_ms:.0f} ms')
    midpoint = (before+after)/2

    def now_ms():
        return int(server_ms+(time.monotonic()-midpoint)*1000)

    return now_ms


def price_quantity(price, quantity):
    try:
        price, quantity = Decimal(price), float(quantity)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError('Precio o cantidad inválidos') from exc
    if not price.is_finite() or price<=0 or not math.isfinite(float(price)):
        raise ValueError('Precio inválido')
    if not math.isfinite(quantity) or quantity<0:
        raise ValueError('Cantidad inválida')
    return price,quantity


def trade_fields(event):
    price,quantity = price_quantity(event['p'],event['q'])
    if quantity<=0:
        raise ValueError('Ejecución sin cantidad positiva')
    return int(event['T']),price,quantity,0 if event['m'] else 1


class DepthBook:
    def __init__(self, snapshot):
        self.last_id = snapshot['lastUpdateId']
        self.sides = [dict((p,q) for p,q in map(lambda level:price_quantity(*level),snapshot[k]) if q)
                      for k in ('bids','asks')]
        self.ready = False
        self.timestamp = 0

    def apply(self, event):
        if not self.ready:
            if event['u'] < self.last_id:
                return False
            if not event['U'] <= self.last_id <= event['u']:
                raise ValueError('Snapshot fuera de la secuencia de profundidad')
        elif event['u'] <= self.last_id:
            return False
        elif event['pu'] != self.last_id:
            raise ValueError('Salto de secuencia en el libro')
        timestamp = int(event['T'])
        if timestamp<self.timestamp:
            raise ValueError('Marca de tiempo de profundidad en retroceso')
        updates = [[price_quantity(p,q) for p,q in event[key]] for key in ('b','a')]
        for levels, changes in zip(self.sides,updates):
            for p,q in changes:
                if q:
                    levels[p] = q
                else:
                    levels.pop(p,None)
        self.timestamp = timestamp
        self.last_id = event['u']
        self.ready = True
        return True

    def near(self, limit=LEVELS):
        return tuple([(p,side[p]) for p in sorted(side,reverse=i==0)[:limit]]
                     for i,side in enumerate(self.sides))


def balance(left, right):
    return (left-right)/(left+right) if left+right else 0.


def market_features(levels, previous, trades, price, old_price):
    groups = [balance(*(sum(q for _,q in side[start:stop]) for side in levels))
              for start,stop in ((0,3),(3,7),(7,LEVELS))]
    flow = balance(sum(q for _,_,q,side in trades if side==1),
                   sum(q for _,_,q,side in trades if side==0))
    changes = []
    for index,(side,old) in enumerate(zip(levels,previous)):
        current = dict(side)
        if not old:
            changes.append(0.)
            continue
        # Only compare levels inside the price band covered by both snapshots.
        if index == 0:
            boundary = max(min(current),min(old))
            prices = (p for p in current.keys() | old.keys() if p>=boundary)
        else:
            boundary = min(max(current),max(old))
            prices = (p for p in current.keys() | old.keys() if p<=boundary)
        changes.append(sum(current.get(p,0.)-old.get(p,0.) for p in prices))
    scale = sum(q for side in levels for _,q in side) or 1.
    spread = float(levels[1][0][0]-levels[0][0][0])/price*100
    momentum = (price/old_price-1)*100 if old_price else 0.
    return (1.,*groups,flow,max(-1.,min(1.,(changes[0]-changes[1])/scale)),
            min(2.,spread),max(-2.,min(2.,momentum)))


class Forecast:
    def __init__(self, source='WS · última operación', horizon=WINDOW, *, strategy=False, early_exit=False):
        self.source = source
        self.horizon = horizon
        self.history_index = 0
        self.strategy = strategy
        self.early_exit = early_exit
        self.weights = [0.]*len(FEATURES)
        if strategy:
            self.weights[-len(STRATEGY_WEIGHTS):] = STRATEGY_WEIGHTS
        self.version = 0
        self.pending = None
        self.n = self.hits = self.direction = self.direction_n = 0
        self.skipped = 0
        self.error_sum = self.baseline_sum = 0.
        self.errors = deque(maxlen=1000)
        self.block = deque(maxlen=BLOCK)
        self.block_baseline = deque(maxlen=BLOCK)
        self.learned = 0
        self.confirmed = False

    @property
    def history_limit(self):
        return HISTORY_STEPS[self.history_index]

    def start(self, time_ms, price, features, *, monotonic_deadline=None):
        features = tuple(features)
        if len(features)==len(BASE_FEATURES):
            features += (0.,)*len(STRATEGY_FEATURES)
        if not math.isfinite(price) or price<=0 or len(features)!=len(FEATURES) or not all(
                math.isfinite(value) for value in features):
            raise ValueError('Datos inválidos para emitir un pronóstico')
        raw = sum(w*x for w,x in zip(self.weights,features))
        move = max(-RETURN_CAP,min(RETURN_CAP,raw))
        self.pending = MappingProxyType(dict(t=time_ms, price=price, forecast=price*(1+move/100),
                            features=features, weights=tuple(self.weights), version=self.version,
                            source=self.source, context=self.history_limit, raw_move=raw, move=move,
                            horizon=self.horizon,monotonic_deadline=monotonic_deadline))

    def discard(self, reason):
        if self.pending is None:
            return None
        row = self.pending
        self.pending = None
        self.skipped += 1
        return dict(row, action=reason)

    def hit_target(self, actual, observed_ms):
        row = self.pending
        if not self.early_exit or not row or not row['t'] < observed_ms < row['t']+self.horizon:
            return None
        target,initial = row['forecast'],row['price']
        if (target>initial and actual>=target) or (target<initial and actual<=target):
            return self.score(actual,observed_ms,early=True)
        return None

    def score(self, actual, observed_ms=None, *, early=False):
        if not math.isfinite(actual) or actual<=0:
            return self.discard('Muestra descartada: precio de evaluación inválido')
        row = self.pending
        self.pending = None
        error = abs(row['forecast']-actual)/actual*100
        baseline = abs(row['price']-actual)/actual*100
        if early:
            return dict(row,actual=actual,error=error,baseline=baseline,
                        action='Objetivo alcanzado antes del plazo',confirmed=self.confirmed,early=True,
                        observed_ms=observed_ms,elapsed_ms=observed_ms-row['t'])
        if math.isclose(error,GOAL,rel_tol=0.,abs_tol=1e-12):
            error = GOAL
        self.n += 1
        self.hits += error < GOAL
        self.error_sum += error
        self.baseline_sum += baseline
        self.errors.append(error)
        if actual != row['price']:
            self.direction_n += 1
            self.direction += (row['forecast']-row['price'])*(actual-row['price'])>0
        action = 'Sin ajuste'
        validating = self.learned >= TRAIN_UPDATES
        if validating and error <= GOAL:
            self.block.append(error)
            self.block_baseline.append(baseline)
            if len(self.block)==BLOCK:
                total = sum(self.block)
                self.confirmed = (sum(value<GOAL for value in self.block)>=29
                                  and total/BLOCK<GOAL
                                  and total+NUMERIC_TOLERANCE<sum(self.block_baseline))
                if not self.confirmed:
                    self.block.clear()
                    self.block_baseline.clear()
                    self.learned = 0
                    action = 'No superó la referencia; vuelve a aprender'
        if error>GOAL or not validating:
            target = (actual-row['price'])/row['price']*100
            residual = target-row['raw_move']
            # Negative Huber gradient with respect to the linear output.
            signal = max(-HUBER_DELTA,min(HUBER_DELTA,residual))
            adjustment = LEARNING_RATE*signal
            norm = GRADIENT_EPSILON + sum(x*x for x in row['features'])
            if abs(adjustment)>NUMERIC_TOLERANCE:
                for i,x in enumerate(row['features']):
                    self.weights[i] += adjustment*x/norm
                self.learned += 1
                action = 'Ajustó pesos'
            previous = self.history_index
            if error>GOAL:
                self.history_index = min(previous+1,len(HISTORY_STEPS)-1)
            if self.history_index!=previous:
                action = ('Ajustó pesos y amplió historial' if action=='Ajustó pesos'
                          else 'Amplió historial')
            if error>GOAL or action!='Sin ajuste':
                self.version += action != 'Sin ajuste'
                self.block.clear()
                self.block_baseline.clear()
                self.confirmed = False
                if validating:
                    self.learned = int(action.startswith('Ajustó pesos'))
        scored = dict(row, actual=actual, error=error, baseline=baseline, action=action,
                      confirmed=self.confirmed)
        if observed_ms is not None:
            scored.update(observed_ms=observed_ms,elapsed_ms=observed_ms-row['t'])
        return scored

    def statistics(self):
        recent = sorted(self.errors)
        return dict(n=self.n, hits=self.hits, discarded=self.skipped,
                    mae=self.error_sum/self.n if self.n else None,
                    baseline=self.baseline_sum/self.n if self.n else None,
                    p95=recent[(95*len(recent)+99)//100-1] if recent else None,
                    direction=self.direction/self.direction_n if self.direction_n else None,
                    block=len(self.block), validating=self.learned>=TRAIN_UPDATES,
                    confirmed=self.confirmed, version=self.version,
                    weights=tuple(self.weights), pending=self.pending,
                    source=self.source, context=self.history_limit,horizon=self.horizon)


def messages(sock, initial, stop):
    data = bytearray(initial)
    fragments = bytearray()

    def read(size):
        while len(data)<size:
            if stop.is_set():
                raise ConnectionAbortedError('Detenido')
            chunk = sock.recv(65536)
            if not chunk:
                raise ConnectionError('WebSocket cerrado')
            data.extend(chunk)
        value = bytes(data[:size])
        del data[:size]
        return value

    sock.settimeout(4)
    while not stop.is_set():
        header, size = read(2)
        opcode = header & 15
        if size & 128:
            raise ValueError('Frame de servidor inválido')
        if size in (126,127):
            size = struct.unpack('!H' if size==126 else '!Q',read(2 if size==126 else 8))[0]
        if size>2_000_000:
            raise ValueError('Frame WebSocket demasiado grande')
        payload = read(size)
        if opcode==8:
            raise ConnectionError('Servidor cerró el flujo')
        if opcode==9:
            _send_frame(sock,10,payload)
        elif opcode in (0,1):
            if opcode==1:
                fragments.clear()
            fragments.extend(payload)
            if len(fragments)>2_000_000:
                raise ValueError('Mensaje WebSocket demasiado grande')
            if header & 128:
                decoded = json.loads(fragments)
                yield decoded.get('data',decoded)


def socket_reader(symbol, topic, route, stop, events):
    try:
        sock, initial = _ws_connect([symbol],topic,route)
        with sock:
            for event in messages(sock,initial,stop):
                events.put_nowait((topic,event))
    except Exception as exc:
        if not stop.is_set():
            stop.set()
            try:
                events.put_nowait(('error',str(exc)))
            except queue.Full:
                pass


def forecast_group(model):
    return (model,) if isinstance(model,Forecast) else tuple(model)


def discard_group(models, reason, record):
    for model in models:
        row = model.discard(reason)
        if row:
            record(row)


def book_session(symbol, request, cancel, model, publish, record, *, observer=None):
    models = forecast_group(model)
    sample_timeout = max(18., min(item.horizon for item in models)/1000+8.)
    closed = threading.Event()
    ef = getattr(observer,'ef',None)
    ef_last_second = None
    events = queue.Queue(maxsize=4096)
    readers = [
        threading.Thread(target=socket_reader,args=(symbol,'depth@100ms','/public/stream?streams=',closed,events),daemon=True),
        threading.Thread(target=socket_reader,args=(symbol,'aggTrade','/market/stream?streams=',closed,events),daemon=True),
    ]
    for reader in readers:
        reader.start()
    try:
        buffered = []
        deadline = time.monotonic()+12
        while not cancel.is_set() and not closed.is_set():
            if time.monotonic()>=deadline:
                raise ConnectionError('Sin mensaje inicial de profundidad')
            try:
                item = events.get(timeout=.2)
            except queue.Empty:
                continue
            buffered.append(item)
            if item[0]=='depth@100ms':
                break
        if cancel.is_set():
            return
        if closed.is_set():
            raise ConnectionError('No se pudo establecer el flujo público')
        initial_events = iter(buffered)
        book = DepthBook(request('/fapi/v1/depth',dict(symbol=symbol,limit=100)))
        trades = deque(maxlen=20000)
        depth_history = deque(maxlen=200)
        previous_trade = None
        last_depth_received = time.monotonic()
        last_render = 0.
        history_limit = -1
        older = []
        refreshed = 0
        history_unavailable = False
        last_valid = time.monotonic()
        exchange_clock = None
        checked_clock = False
        while not cancel.is_set():
            if closed.is_set():
                raise ConnectionError('Flujo interrumpido; se reconstruirá el libro')
            if time.monotonic()-last_valid>sample_timeout:
                raise ConnectionError('Sin muestra válida en WebSocket')
            try:
                item = next(initial_events,None)
                topic,event = item if item is not None else events.get(timeout=.2)
            except queue.Empty:
                if time.monotonic()-last_depth_received>3:
                    raise ConnectionError('Libro sin actualizaciones')
                continue
            if topic=='error':
                raise ConnectionError(event)
            if topic=='depth@100ms':
                if not book.apply(event):
                    continue
                last_depth_received = time.monotonic()
                levels = book.near()
                if not all(levels) or levels[0][0][0]>=levels[1][0][0]:
                    raise ValueError('Libro vacío o cruzado')
                now = book.timestamp
                depth_history.append((now,tuple(dict(side) for side in levels)))
            else:
                agg_id = int(event['a'])
                if previous_trade is not None and agg_id>previous_trade+1:
                    raise ConnectionError('Salto de secuencia en operaciones')
                if previous_trade is not None and agg_id<=previous_trade:
                    continue
                previous_trade = agg_id
                trade = trade_fields(event)
                trades.append(trade)
                if cancel.is_set():
                    return
                for forecast in models:
                    result = forecast.hit_target(float(trade[1]),trade[0])
                    if result:
                        record(result)
                        last_valid = time.monotonic()
                continue
            clock = time.monotonic()
            if clock-last_render<.20:
                continue
            last_render = clock
            wall_now = exchange_clock() if exchange_clock else time.time_ns()//1_000_000
            if abs(wall_now-now)>FRESH and not checked_clock and any(item.strategy for item in models):
                checked_clock = True
                try:
                    exchange_clock = binance_clock(request)
                except (OSError,ValueError,KeyError,TypeError) as exc:
                    raise ConnectionError('No se pudo verificar la hora de Binance · '+str(exc)) from exc
                continue
            if abs(wall_now-now)>FRESH:
                discard_group(models,'Muestra descartada: datos atrasados',record)
                for item in models:
                    publish('Datos atrasados · comprueba reloj y conexión',[],item.statistics())
                continue
            cutoff = now-WINDOW
            while len(depth_history)>1 and depth_history[1][0]<=cutoff:
                depth_history.popleft()
            old_time, old = depth_history[0]
            past = sorted((trade for trade in trades if cutoff<trade[0]<=now),key=lambda trade:trade[0])
            market_quote = getattr(observer,'market_quote',None)
            if market_quote is not None:
                market_quote(now,levels,past)
            activation = ef.activation if ef is not None else None
            if activation is not None and now//1000!=ef_last_second:
                ef_last_second = now//1000
                ef_levels = tuple(tuple((float(p),q) for p,q in side) for side in book.near(100))
                ef_trades = tuple((stamp,float(p),q,side) for stamp,p,q,side in trades
                                  if now-15_000<stamp<=now)
                ef.submit(activation,closed,symbol,'WS',BookFrame(now,ef_levels,ef_trades))
            executed = [defaultdict(float),defaultdict(float)]
            for _,p,q,side in past:
                executed[side][p] += q
            mid = (levels[0][0][0]+levels[1][0][0])/2
            table = []
            for i,side in enumerate(levels):
                removed = sorted((p for p in old[i] if p not in book.sides[i]),
                                 key=lambda p:abs(p-mid))[:3] if old_time<=cutoff else []
                displayed = sorted(side+[(p,0.) for p in removed],key=lambda level:abs(level[0]-mid))
                table.append([(str(p),q,executed[i][p],
                               q-old[i][p]+executed[i][p] if old_time<=cutoff and p in old[i] else None)
                              for p,q in displayed])
            for item in models:
                if cancel.is_set():
                    return
                pending = item.pending
                if not pending or now<pending['t']+item.horizon+GRACE:
                    continue
                deadline = pending['t']+item.horizon
                latest = last_trade_at(trades,deadline)
                if latest and deadline-latest[0]<=FRESH:
                    record(item.score(float(latest[1]),observed_ms=latest[0]))
                    last_valid = time.monotonic()
                else:
                    record(item.discard('Muestra descartada: precio real atrasado'))
            waiting = [item for item in models if item.pending is None]
            collect = observer is not None and observer.due(now)
            if (waiting or collect) and past and now-past[-1][0]<=FRESH:
                limit = max(max(item.history_limit for item in models),
                            1000 if any(item.strategy for item in models) else 0)
                if limit and (history_limit != limit or now-refreshed >= HISTORY_REFRESH):
                    try:
                        older = trade_history(request,symbol,limit)
                        history_unavailable = False
                    except (OSError,ValueError,KeyError,TypeError):
                        history_unavailable = True
                    history_limit,refreshed = limit,now
                    continue
                price = float(past[-1][1])
                strategy_active = any(item.strategy for item in models)
                if strategy_active:
                    depth = book.near(None)
                    live = [trade for trade in trades if now-PROFILE_WINDOW <= trade[0] <= now]
                    zones = liquidity_context(trade_context(older,sorted(live,key=lambda trade:trade[0]),1000),now)
                    signals = level_strategy(depth,past,price,zones)
                forecasts = {}
                for item in models:
                    comparing = collect and item.horizon in (180000,300000)
                    if item not in waiting and not comparing:
                        continue
                    context = trade_context(older,past,item.history_limit)
                    features = market_features(levels,old,context,price,float(context[0][1]))
                    cycle_features = features+signals if item.strategy else features
                    if comparing:
                        forecasts[item.horizon] = shadow_prediction(item,price,cycle_features)
                    if item in waiting:
                        item.start(max(now,wall_now),price,cycle_features,
                                   monotonic_deadline=clock+item.horizon/1000)
                if collect:
                    observer.observe(now,price,levels,table,forecasts)
            if observer is not None:
                observer.quote(now,levels,models)
            for item in models:
                status = 'Sincronizado · historial REST no disponible' if history_unavailable else 'Sincronizado'
                publish(status,table,item.statistics())
    finally:
        closed.set()
        discard_group(models,'Muestra descartada: flujo interrumpido o detenido',record)


def last_trade_at(trades, horizon):
    return max((trade for trade in reversed(trades) if trade[0]<=horizon),
               key=lambda trade:trade[0],default=None)


def trade_context(history, live, limit):
    if not limit or not live:
        return live
    backfill = [item for item in history if item[0]<live[0][0]]
    return (backfill+live)[-max(limit,len(live)):]


def trade_history(request, symbol, limit):
    if not limit:
        return []
    raw = request('/fapi/v1/aggTrades',dict(symbol=symbol,limit=limit))
    if not isinstance(raw,list) or not raw:
        raise ValueError('Historial de ejecuciones no disponible')
    return sorted(map(trade_fields,raw),key=lambda trade:trade[0])


def rest_levels(request, symbol):
    snapshot = request('/fapi/v1/depth',dict(symbol=symbol,limit=20))
    levels = DepthBook(snapshot).near(None)
    if not all(levels) or levels[0][0][0]>=levels[1][0][0]:
        raise ValueError('Snapshot REST vacío o cruzado')
    mid = float((levels[0][0][0]+levels[1][0][0])/2)
    return levels,mid,int(snapshot['E'])


def shadow_prediction(model, price, features):
    raw = sum(weight*feature for weight,feature in zip(model.weights,features))
    move = max(-RETURN_CAP,min(RETURN_CAP,raw))
    return price*(1+move/100),features


def rest_cycle(symbol, request, cancel, model, publish, record, *, observer=None):
    models = forecast_group(model)
    strategy_active = any(item.strategy for item in models)
    history_limit = max(max(item.history_limit for item in models),1000 if strategy_active else 0)
    history_unavailable = False
    try:
        history = trade_history(request,symbol,history_limit)
    except (OSError,ValueError,KeyError,TypeError):
        history = []
        history_unavailable = True
    history_status = ' · sin historial de ejecuciones' if history_unavailable else ''
    if cancel.is_set():
        return
    levels,price,server_time = rest_levels(request,symbol)
    if cancel.is_set():
        return
    started = time.monotonic()
    exchange_clock = None
    t = time.time_ns()//1_000_000
    if abs(t-server_time)>FRESH and strategy_active:
        exchange_clock = binance_clock(request)
        if cancel.is_set():
            return
        levels,price,server_time = rest_levels(request,symbol)
        started = time.monotonic()
        t = exchange_clock()
    if cancel.is_set():
        return
    if abs(t-server_time)>FRESH:
        raise ValueError(f'Snapshot REST inicial atrasado · diferencia {t-server_time:+d} ms')
    if observer is not None or any(item.early_exit for item in models):
        return rest_monitor(symbol,request,cancel,models,publish,record,
                            (levels,price,server_time),history,history_status,started,exchange_clock,observer=observer)
    previous = tuple(dict(side) for side in levels)
    history = [trade for trade in history if trade[0]<=server_time]
    table = [[(str(p),q,None,None) for p,q in side] for side in levels]
    if strategy_active:
        zones = liquidity_context(history,server_time)
        recent = [trade for trade in history if server_time-WINDOW < trade[0]]
        signals = level_strategy(levels,recent,price,zones)
    for item in models:
        context = history[-item.history_limit:] if item.history_limit else []
        features = market_features(levels,previous,context,price,float(context[0][1]) if context else price)
        cycle_features = features+signals if item.strategy else features
        item.start(server_time,price,cycle_features,monotonic_deadline=started+item.horizon/1000)
        publish('REST · esperando el precio de evaluación'+history_status,table,item.statistics())
    try:
        for horizon in sorted({item.horizon for item in models}):
            deadline = started+horizon/1000
            if cancel.wait(max(0.,deadline-time.monotonic())):
                return
            current,actual,end_server_time = rest_levels(request,symbol)
            received = exchange_clock() if exchange_clock else time.time_ns()//1_000_000
            elapsed = end_server_time-server_time
            table = [[(str(p),q,None,None) for p,q in side] for side in current]
            valid = (not cancel.is_set() and horizon<=elapsed<=horizon+FRESH
                     and abs(received-end_server_time)<=FRESH
                     and (time.monotonic()-started)*1000<=horizon+2*FRESH)
            for item in models:
                if item.horizon==horizon:
                    if valid:
                        record(item.score(actual,observed_ms=end_server_time))
                    else:
                        record(item.discard('Muestra descartada: respuesta REST fuera de plazo'))
                publish('REST · precio medio BID/ASK'+history_status,table,item.statistics())
    finally:
        discard_group(models,'Muestra descartada: respuesta REST interrumpida',record)


def rest_monitor(symbol, request, cancel, models, publish, record, initial,
                 history, history_status, started, exchange_clock, *, observer=None):
    # Share a snapshot across all horizons and let each start its next cycle independently.
    stop_issuing = started+360
    current = initial
    captured = started
    confirmation = getattr(observer,'confirmation',None)
    history_interval = 2. if confirmation is not None else HISTORY_REFRESH/1000
    refresh_history = started+history_interval
    previous = tuple(dict(side) for side in current[0])
    ef = getattr(observer,'ef',None)
    ef_closed = threading.Event()
    try:
        while not cancel.is_set():
            levels,price,observed = current
            market_quote = getattr(observer,'market_quote',None)
            if market_quote is not None:
                market_quote(observed,levels,history)
            activation = ef.activation if ef is not None else None
            if activation is not None:
                ef_levels = tuple(tuple((float(p),q) for p,q in side) for side in levels)
                ef_trades = tuple((stamp,float(p),q,side) for stamp,p,q,side in history
                                  if observed-15_000<stamp<=observed)
                ef.submit(activation,ef_closed,symbol,'REST',BookFrame(observed,ef_levels,ef_trades))
            table = [[(str(p),q,None,None) for p,q in side[:LEVELS]] for side in levels]
            waiting = []
            for item in models:
                row = item.pending
                if row:
                    elapsed = observed-row['t']
                    result = item.hit_target(price,observed)
                    if result is None and elapsed>=item.horizon:
                        if elapsed<=item.horizon+FRESH:
                            result = item.score(price,observed)
                        else:
                            result = item.discard('Muestra descartada: respuesta REST fuera de plazo')
                    if result:
                        record(result)
                if item.pending is None and captured<stop_issuing:
                    waiting.append(item)
            collect = observer is not None and observer.due(observed)
            if waiting or collect:
                known = [trade for trade in history if trade[0]<=observed]
                recent = [trade for trade in known if trade[0]>observed-WINDOW]
                signals = level_strategy(levels,recent,price,liquidity_context(known,observed))
                forecasts = {}
                for item in models:
                    comparing = collect and item.horizon in (180000,300000)
                    if item not in waiting and not comparing:
                        continue
                    context = known[-item.history_limit:] if item.history_limit else []
                    features = market_features(levels,previous,context,price,
                                               float(context[0][1]) if context else price)
                    cycle_features = features+signals if item.strategy else features
                    if comparing:
                        forecasts[item.horizon] = shadow_prediction(item,price,cycle_features)
                    if item in waiting:
                        item.start(observed,price,cycle_features,monotonic_deadline=captured+item.horizon/1000)
                if collect:
                    observer.observe(observed,price,levels,table,forecasts)
            if observer is not None:
                observer.quote(observed,levels,models)
            for item in models:
                publish('REST · muestreo de precio medio BID/ASK'+history_status,table,item.statistics())
            if not any(item.pending for item in models):
                return
            deadlines = [item.pending['monotonic_deadline'] for item in models if item.pending]
            wait = min(1.,max(.1,min(deadlines)-time.monotonic()))
            if cancel.wait(wait):
                return
            if captured >= refresh_history and captured < stop_issuing:
                try:
                    history = trade_history(request,symbol,1000)
                    history_status = ''
                except (OSError,ValueError,KeyError,TypeError):
                    history_status = ' · sin actualización de ejecuciones'
                refresh_history = captured+history_interval
                if cancel.is_set():
                    return
            previous = tuple(dict(side) for side in levels)
            current = rest_levels(request,symbol)
            captured = time.monotonic()
            now = exchange_clock() if exchange_clock else time.time_ns()//1_000_000
            if abs(now-current[2])>FRESH or current[2]<observed:
                raise ValueError('Captura REST atrasada o fuera de secuencia')
    finally:
        ef_closed.set()
        discard_group(models,'Muestra descartada: seguimiento REST interrumpido',record)
