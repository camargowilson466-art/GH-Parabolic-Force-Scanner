# GH Parabolic Force Scanner — Quantitative Market Analysis

**Python desktop application | Market-data engineering | Numerical modelling | Research & testing**

> Portfolio edition — December 2026. **Research software, not an investment product.** No trading execution is performed by this edition.

## Overview

GH Parabolic Force Scanner examines public cryptocurrency market data with a desktop GUI, combining closed-candle trend/momentum classification, order-book and trade-flow analysis, multi-horizon forecasting, numerical modelling and paper-only market simulation. The scanner focuses on Binance USD-M futures, with a separate confirmation layer comparing compatible Binance Spot and Futures markets.

The repository demonstrates **real software engineering and quantitative research**, not evidence of profitable live trading. The original source includes historical demo-order modules; those components and credential-handling flows are **intentionally omitted from this public portfolio edition**.

## Highlights

| Component | Engineering evidence |
| --- | --- |
| **Closed-candle scanner** | Fetches public exchange metadata, klines and market statistics; checks candle freshness and continuity; ranks symbols and timeframes. |
| **FER / parabolic-force classification** | Relative movement speed (%/min), acceleration (%/min²), directional efficiency, volume and taker imbalance; outputs heuristic categories, **not calibrated probabilities**. |
| **Order-book & trade-flow research** | Public depth/trade feeds with data-freshness checks, liquidity context and diagnostics. |
| **Finite-element research (EF)** | A numerical pressure field using finite elements and an experimental stochastic price projection; see `docs/EF.md`. |
| **Spot–Futures confirmation** | Compares market movements and aggressive trading flow, handles missing/stale sources and reports divergence; see `docs/SPOT_FUTUROS.md`. |
| **Micro-forecast experiments** | Five-second to multi-minute horizons, Huber-style updates, observations and comparison with unchanged-price baseline; outcomes require out-of-sample validation. |
| **Paper simulation** | Simulates fills with bid/ask quotes and configurable spreads/fees; **no live orders are sent**. |
| **Desktop UI** | Tkinter application with scanner, technical laboratory, research/forecasting tabs and export workflows. |

## Quick start (Windows)

Requirements: **Python 3.10+**, Tkinter (typically included with standard Windows Python), Internet access to public market endpoints.

1. Clone or download this repository.
2. Install scientific dependencies when using the finite-element features: `py -3 -m pip install -r requirements.txt`.
3. Run **`RUN_WINDOWS.bat`** or `py -3 GH_Parabolico_V10_FER.pyw`.
4. Open the scanner and select a market/timeframe; specific research tabs require additional data to accumulate.

The **experimental LSTM** module uses PyTorch only if that feature is activated (`requirements-optional.txt`). Main scanner features rely primarily on the Python standard library.

## Reproducible tests

Tests use `unittest` and mocked/replayed market observations where applicable. GUI tests require a graphical display.

```bash
python -m unittest discover -p 'test_*.py' -v
```

CI runs these tests using a virtual display on Ubuntu. The original supplied project passed **219 tests (3 skipped)** in a local virtual-display audit on 20 December 2026; that figure includes legacy modules that are not distributed in this public edition. The portfolio edition has its own reduced test suite; do not treat these totals as interchangeable.

## Technical architecture

```mermaid
flowchart TD
    A[Public Binance REST / WebSocket] --> B[Validation: timestamps, gaps, stale feeds]
    B --> C[Closed candle scanner and FER ranking]
    B --> D[Order book and trade flow]
    B --> E[Spot–Futures confirmation]
    D --> F[Finite-element research / micro forecasts]
    C --> G[Tkinter GUI and exports]
    E --> G
    F --> G
    G --> H[Paper simulation and diagnostics]
```

## Verification boundaries

- FER categories and model outputs are **heuristics or experimental forecasts**. They are not calibrated market-move probabilities.
- No audited real-money performance or guaranteed return is claimed. Backtests and paper simulations are not proof of future profitability.
- REST snapshots can miss transactions between polls; WebSocket gaps can invalidate a forecast or signal.
- Quantitative predictions depend on feed quality, market regime and external exchange access.
- The current portfolio edition intentionally excludes **legacy Binance Futures Demo order execution**, authentication/credential code, private telemetry and generated datasets.

See `docs/PORTFOLIO.md` for a recruiter-oriented summary and `docs/SECURITY.md` for disclosure boundaries.

## Author

**Wilson Stive Camargo Grajales** — Mathematics graduate (MQF 6), MSc Petroleum Engineering (MQF 7); quantitative software developer and founder of CamaLogic. Malta.

[GitHub](https://github.com/camargowilson466-art) · [LinkedIn](https://www.linkedin.com/in/wilson-camargo-a5bab836)

**Copyright © 2026 Wilson Stive Camargo Grajales.** No license to reuse or redistribute proprietary code is granted by this repository.
