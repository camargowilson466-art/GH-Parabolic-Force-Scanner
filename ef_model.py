"""Elementos finitos 1D para el libro de órdenes de Binance Futures."""
from dataclasses import dataclass
from math import ceil, sqrt

HORIZON = 300
LOOKBACK_MS = 30_000
ISSUE_MS = HORIZON*1000
MAX_GAP_MS = 2_500


@dataclass(frozen=True)
class BookFrame:
    stamp: int
    levels: tuple
    trades: tuple

    @property
    def mid(self):
        return (self.levels[0][0][0]+self.levels[1][0][0])/2


def forecast(history, tick, baseline_scale, step=1.):
    import numpy as np
    from scipy.linalg import solve_banded
    from scipy.special import expit

    now = history[-1]
    end = now.stamp
    initial = now.mid
    anchor = round(initial / tick)
    sigma = max(baseline_scale*initial/tick, .05)
    radius = max(100,ceil(5*sigma*sqrt(HORIZON)))
    if radius > 25_000:
        raise ValueError('Malla superior a 50.001 nodos para el tick y volatilidad actuales')
    center = min(radius,anchor-1)
    nodes = np.arange(-center,radius+1)
    books = [tuple({round(p/tick): q for p,q in side} for side in frame.levels)
             for frame in history]
    bid, ask = books[-1]
    scales = [np.median(list(side.values())) for side in (bid,ask)]
    pressure = np.zeros(len(nodes))
    residual = np.zeros(len(nodes))
    signed_flow = np.zeros(len(nodes))
    selected_trades = [(p,q,side) for t,p,q,side in now.trades if end-15_000<t<=end]
    for price,quantity,side in selected_trades:
        j = round(price/tick)-anchor+center
        if 0<=j<len(nodes):
            signed_flow[j] += quantity*(1 if side==1 else -1)
    signed_flow = np.tanh(signed_flow / max(sum(scales),1.))
    old_bid, old_ask = books[0]
    walls = []
    for side_idx, (side, scale) in enumerate(zip((bid,ask),scales)):
        sign = 1 if side_idx==0 else -1
        old_side = (old_bid,old_ask)[side_idx]
        lower = max(min(side),min(old_side))
        upper = min(max(side),max(old_side))
        for p in side.keys() | old_side.keys():
            j = p-anchor+center
            if lower<=p<=upper and 0<=j<len(nodes):
                change = side.get(p,0.)-old_side.get(p,0.)
                residual[j] = sign*np.tanh(change/max(scale,1.))
        for p,q in side.items():
            j = p-anchor+center
            if 0<=j<len(nodes):
                pressure[j] = sign*q/(q+scale)
            if not 0<j<len(nodes)-1 or q<3*scale:
                continue
            age = 0.
            for row, book in zip(reversed(history),reversed(books)):
                if book[side_idx].get(p,0)<3*scale:
                    break
                age = (end-row.stamp)/1000
            strength = q/(scale+1e-12)*(-np.expm1(-age/15.))
            if strength < 1:
                continue
            attacking = sum(quantity for price,quantity,side in selected_trades
                            if abs(round(price/tick)-p)<=2 and side==side_idx)
            walls.append(dict(price=p*tick,side='bid' if sign==1 else 'ask',depth=q,
                              ratio=q/scale,age=age,strength=strength,attack=attacking/q,
                              node=j))
    walls.sort(key=lambda wall: wall['strength'],reverse=True)
    walls = walls[:8]
    # Elementos lineales de longitud 1, con masa concentrada en los nodos.
    mass = np.ones(len(nodes))
    mass[[0,-1]] = .5

    def implicit(values, right, left):
        diagonal = np.ones(len(values))
        diagonal[:-1] += right*step
        diagonal[1:] += left*step
        band = np.zeros((3,len(values)))
        band[0,1:] = -left*step
        band[1] = diagonal
        band[2,:-1] = -right*step
        return solve_banded((1,1),band,values)
    diff = np.full(len(nodes)-1,.12)
    diag = mass*(1+step/45)
    diag[:-1] += step*diff
    diag[1:] += step*diff
    band = np.zeros((3,len(nodes)))
    band[0,1:] = band[2,:-1] = -step*diff
    band[1] = diag
    sample_weights = np.exp(-abs(nodes)/5.)
    sample_weights /= sum(sample_weights)
    momentum = np.clip((initial-history[0].mid)/tick/max(1.,(end-history[0].stamp)/1000),
                       -sigma,sigma)
    price_mass = np.zeros((len(nodes),2))
    offset = initial/tick-anchor
    if offset>=0 or center==0:
        offset = max(0.,offset)
        price_mass[center] = 1-offset
        price_mass[center+1] = offset
    else:
        price_mass[center] = 1+offset
        price_mass[center-1] = -offset
    for i in range(round(HORIZON/step)):
        t = i*step
        force = .08*signed_flow*np.exp(-t/8.)+.02*residual*np.exp(-t/20.)
        pressure = solve_banded((1,1),band,mass*(pressure+step*force))
        velocity = .5*sigma*np.dot(sample_weights,pressure)+.2*momentum*np.exp(-t/30.)
        right = (sigma*sigma/2+max(velocity,0.))/mass[:-1]
        left = (sigma*sigma/2+max(-velocity,0.))/mass[1:]
        price_mass[:,1] = implicit(price_mass[:,1],right,left)
        for wall in walls:
            coefficient = 2*expit(min(5.,wall['attack'])*np.exp(-t/15.)
                                   -.35*min(10.,wall['strength'])*np.exp(-t/90.))
            if wall['side']=='ask':
                right[wall['node']-1] *= min(1.,coefficient)
            else:
                left[wall['node']] *= min(1.,coefficient)
        price_mass[:,0] = implicit(price_mass[:,0],right,left)
    if not np.all(np.isfinite(price_mass)) or not np.allclose(price_mass.sum(axis=0),1.) or np.min(price_mass)<-1e-10:
        raise ValueError('La solución EF perdió validez numérica')
    price_grid = (anchor+nodes)*tick
    for wall in walls:
        distance = nodes-(wall['node']-center)
        wall['beyond'] = float(sum(price_mass[(distance>0) if wall['side']=='ask' else
                                              (distance<0),0]))
        wall['near'] = float(sum(price_mass[abs(distance)<=2,0]))
    return dict(initial=initial, forecast=float(price_grid@price_mass[:,0]),
                no_wall=float(price_grid@price_mass[:,1]), walls=walls,sigma=sigma,mesh_radius=radius*tick)
