"""Descriptive aggressive-flow statistics, not actual whale positions or signals."""
from collections import defaultdict
from statistics import median
from math import log

def summarize(events, now_ms, horizon_ms=60000):
    groups=defaultdict(dict)
    for e in events:
        try:
            t=int(e['time_ms']); symbol=str(e['symbol']); price=float(e['price'])
            if not 0<=now_ms-t<=horizon_ms or price<=0:continue
            buy=float(e['buy_share']);sell=float(e['sell_share'])
            if not (0<=buy<=100 and 0<=sell<=100):continue
            # Overlapping 5-second windows: retain last observation per bucket.
            groups[symbol][t//5000]=(t,buy,sell,price,float(e.get('ratio') or 0),bool(e.get('baseline_ready')))
        except (KeyError,ValueError,TypeError):continue
    out=[]
    for sym,buckets in groups.items():
        vals=sorted(buckets.values());n=len(vals)
        buy=median(v[1] for v in vals);sell=median(v[2] for v in vals)
        move=100*log(vals[-1][3]/vals[0][3]) if n>1 else None
        baseline=[v[4] for v in vals if v[5] and v[4]>0]
        imbalance=(buy-sell)/100
        direction=('DATOS INSUFICIENTES' if n<3 else
                   'PRESIÓN COMPRADORA' if imbalance>=.2 and move is not None and move>0 else
                   'PRESIÓN VENDEDORA' if imbalance<=-.2 and move is not None and move<0 else
                   'MIXTO / SIN CONFIRMAR')
        out.append((sym,round(buy,1),round(sell,1),round(imbalance,3),
                    round(move,3) if move is not None else '—',
                    round(median(baseline),2) if baseline else '—',n,
                    round((now_ms-vals[-1][0])/1000,1),direction))
    return sorted(out,key=lambda r:(-r[6],-abs(r[3]),r[0]))
