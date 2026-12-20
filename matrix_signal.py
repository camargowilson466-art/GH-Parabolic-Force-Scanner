"""Directional score and simulated position, calculated from closed candles."""
import math
from statistics import median

from dmi_prepump_addon import _wilder, calculate_dmi

WEIGHTS = (0.30, 0.25, 0.15, 0.30)
ENTRY = 0.35
EXIT = 0.10
WARMUP = 55


def ema(values, period):
    alpha = 2 / (period + 1)
    result = [values[0]]
    for value in values[1:]:
        result.append(result[-1] + alpha * (value - result[-1]))
    return result


def transition(previous, score, dmi, lrc, position):
    if position == 'LONG':
        return ('SALIR LONG', 'SIN POSICIÓN') if score <= EXIT else ('MANTENER LONG', position)
    if position == 'SHORT':
        return ('SALIR SHORT', 'SIN POSICIÓN') if score >= -EXIT else ('MANTENER SHORT', position)
    if previous is not None:
        if previous < ENTRY <= score and dmi > 0 and lrc > 0:
            return 'ENTRAR LONG', 'LONG'
        if previous > -ENTRY >= score and dmi < 0 and lrc < 0:
            return 'ENTRAR SHORT', 'SHORT'
    return 'SIN SEÑAL', position


def evaluate(candles, interval, now):
    """Replay the model within the available lookback, independently per scan."""
    candles = [bar for bar in candles if int(bar[0]) + interval <= now]
    if not candles or now - int(candles[-1][0]) >= 2 * interval:
        return {}
    # Reset indicator warmup and simulated position after any data gap.
    for i in range(len(candles) - 1, 0, -1):
        if int(candles[i][0]) - int(candles[i-1][0]) != interval:
            candles = candles[i:]
            break
    if len(candles) < WARMUP + 1:
        return {}
    try:
        dmi = calculate_dmi(candles, interval, now)
    except ValueError:
        return {}
    close, high, low, volume = (dmi[k] for k in ('close', 'high', 'low', 'volume'))
    if not all(math.isfinite(x) for series in (close, high, low, volume) for x in series):
        return {}
    ranges = [max(high[i] - low[i], abs(high[i] - close[i-1]), abs(low[i] - close[i-1]))
              for i in range(1, len(close))]
    atr = _wilder(ranges)
    macd = [fast - slow for fast, slow in zip(ema(close, 12), ema(close, 26))]
    signal = ema(macd, 9)
    lrc_weights = [j - 14.5 for j in range(30)]
    lrc_divisor = sum(w * w for w in lrc_weights)
    position, previous, result = 'SIN POSICIÓN', None, {}
    for i in range(WARMUP - 1, len(close)):
        p, m, adx, scale = (a[i-1] for a in (dmi['p'], dmi['m'], dmi['a'], atr))
        reference = median(volume[i-20:i])
        if None in (p, m, adx, scale) or not scale or p + m <= 0 or reference <= 0 or volume[i] <= 0:
            previous, result = None, {}
            continue
        direction = (close[i] > close[i-1]) - (close[i] < close[i-1])
        slope = sum(w * (c - close[i]) for w, c in zip(lrc_weights, close[i-29:i+1])) / lrc_divisor
        components = (
            math.tanh((macd[i] - signal[i]) / scale),
            ((p - m) / (p + m)) * adx / 100,
            direction * max(0., math.tanh(math.log(volume[i] / reference))),
            math.tanh(slope * 29 / scale),
        )
        score = sum(weight * value for weight, value in zip(WEIGHTS, components))
        action, position = transition(previous, score, components[1], components[3], position)
        previous = score
        result = dict(zip(('matrix_macd', 'matrix_dmi', 'matrix_volume', 'matrix_lrc'), components))
        result.update(matrix_score=score, matrix_action=action, matrix_position=position)
    return result
