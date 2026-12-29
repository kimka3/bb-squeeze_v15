"""Would a wider short stop help? Chosen on 2021-2025, only checked on 2026.

2026 shorts were stopped and then fell: 64% of the losers reached their 2R target
within 7 days of entry, against 36-56% in earlier years. That is a reason to ask,
not evidence for the answer, so 2026 is excluded from the comparison that decides.

Widening the stop widens 1R, so three versions are separated:
  A  stop only. The 2R take-profit moves out with it; the trail stays at 2 ATR.
  B  A, with the trail widened to 3 ATR so it cannot undercut a 2-3 ATR stop.
  C  stop only, take-profit kept at the live price level (2 ATR below entry).
Risk per trade stays 2%, so a wider stop means a smaller position, which cuts
return and drawdown together. The last table therefore varies risk as well and
compares each stop with the live stop at equal drawdown.

    python src/live/stop_study.py --out stop_study.json

Findings (ten symbols, zero fee, 2 bp, data to 2026-12-29 04:00Z):
  Widening does not fix 2026: short win rate is 27-28% at every width in family A.
  On 2021-2025 the live 1.0 ATR has the highest CAGR (50.7%) and CAGR/MDD (2.31);
  2.0 ATR gives 33.9% and 2.14. At equal drawdown the widths are within 1-2%p, so
  on ten symbols a wider stop is close to just trading smaller. Six symbols do
  prefer 1.5 ATR on 2021-2025 (2.33 vs 1.69), but 2026 reverses it (5.5% vs 12.2%).
  Widening the trail too (B) is worse everywhere on 2021-2025. No change adopted.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np                                                   # noqa: E402
import pandas as pd                                                  # noqa: E402

import data_io                                                       # noqa: E402
import equity_replay                                                 # noqa: E402
import frontier_engine                                               # noqa: E402
from data_io import END, START                                       # noqa: E402
from frontier_engine import Strategy, run                            # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
U10 = [s for s in data_io.SYMBOLS if s != 'BCHUSDT']
U6 = [s for s in U10 if s not in ('ADAUSDT', 'LTCUSDT', 'AVAXUSDT', 'LINKUSDT')]
ms = lambda d: int(pd.Timestamp(d, tz='UTC').timestamp() * 1000)     # noqa: E731
Y24, Y26, LSTART = ms('2024-01-01'), ms('2026-01-01'), ms('2025-07-01')
BASE = Strategy(name='stop', risk=.02, short_btc_bull_risk=.5, fee=0., slippage=.0002, total_risk=.04)
STOPS = (1.25, 1.5, 1.75, 2., 2.5, 3.)
GRID = [('A', 1.)] + [(f, s) for f in 'ABC' for s in STOPS]
_open = frontier_engine.open_position
MARKETS = {}


def fixed_target(multiple):
    """Family C: undo the stop multiple in the take-profit distance only."""
    def build(side, ts, signal_ms, plan, qty, wealth, fee, level):
        p = _open(side, ts, signal_ms, plan, qty, wealth, fee, level)
        if side == 'SHORT':
            p['tp2r'] = p['entry'] - 2 * p['risk_unit'] / multiple
        return p
    return build


def span(e, a, b):
    """CAGR and max drawdown of the 5m equity path inside [a, b]."""
    x = e[(e.time_ms >= a) & (e.time_ms <= b)].equity.to_numpy()
    before = e[e.time_ms <= a].equity
    x = np.r_[before.iloc[-1] if len(before) else 100000., x]
    years = (b - a) / (365.25 * 86400000)
    return dict(ret=100 * (x[-1] / x[0] - 1), cagr=100 * ((x[-1] / x[0]) ** (1 / years) - 1),
                mdd=100 * float((x / np.maximum.accumulate(x) - 1).min()))


def one(job):
    venue, universe, family, stop, slip, risk = job
    market, start = MARKETS[venue], LSTART if venue == 'lighter' else START
    cfg = replace(BASE, risk=risk, total_risk=2 * risk, short_stop_atr=stop, slippage=slip, short_trail_atr=3. if family == 'B' else 2.)
    frontier_engine.SYMBOLS = universe
    frontier_engine.LONGS = [s for s in data_io.LONGS if s in universe]
    frontier_engine.open_position = fixed_target(stop) if family == 'C' else _open
    equity_replay.START = start
    r = run(market, cfg, start, END)
    need = r['active_bars'] - set(market.micro)
    if need:
        return job, None, need
    e, dd = equity_replay.equity_5m(market, r)
    t = r['trades']
    s = t[t.side == 'SHORT']
    yr = pd.to_datetime(s.entry_ms, unit='ms').dt.year
    pct = 100 * s.net_pnl / s.entry_equity
    out = dict(venue=venue, n=len(universe), family=family, stop=stop, slip=slip, risk=risk, full=span(e, start, END) | {'mdd': dd},
               shorts=len(s), win=100 * float((s.net_pnl > 0).mean()), avg_r=float(s.r_multiple.mean()),
               short_pct={int(k): float(v) for k, v in pct.groupby(yr).sum().items()},
               win_y={int(k): 100 * float((v > 0).mean()) for k, v in s.net_pnl.groupby(yr)},
               pct=pct.round(4).tolist(), entry=s.entry_ms.tolist(), symbol=s.symbol.tolist())
    if venue == 'binance':
        out |= dict(sel=span(e, START, Y26), h1=span(e, START, Y24), h2=span(e, Y24, Y26), oos=span(e, Y26, END))
    return job, out, None


def load():
    from run_frontier import market_data
    from live import lighter_run
    MARKETS['binance'] = market_data()
    MARKETS['lighter'] = lighter_run.lighter_market()


def jobs():
    for f, s in GRID:
        yield 'binance', U10, f, s, .0002, .02
        yield 'binance', U6, f, s, .0002, .02
        yield 'binance', U10, f, s, .0005, .02
        yield 'lighter', U10, f, s, .0002, .02
    for uni in (U10, U6):
        for s in (1., 1.5, 2., 3.):
            for risk in (.0075, .01, .0125, .015, .0175):      # the engine caps risk at 2%
                yield 'binance', uni, 'A', s, .0002, risk


def main(out: Path) -> int:
    from live import lighter_run
    for _ in range(6):
        load()
        # fork: workers inherit the loaded markets instead of pickling them
        with ProcessPoolExecutor(4) as pool:
            res = list(pool.map(one, jobs()))
        need = {v: set().union(*[n for j, _, n in res if n and j[0] == v] or [set()]) for v in MARKETS}
        print({v: len(n) for v, n in need.items()}, 'bars missing 5m paths', flush=True)
        if not any(need.values()):
            break
        if need['lighter']:
            lighter_run.fetch_micro(need['lighter'])
        if need['binance']:
            path = out.with_suffix('.need.json')
            path.write_text(json.dumps(sorted([s, int(t)] for s, t in need['binance'])))
            subprocess.run([sys.executable, str(ROOT / 'src/fetch_data.py'), '--micro', str(path)],
                           check=True, stdout=subprocess.DEVNULL)
            path.unlink()
    rows = [o for _, o, _ in res if o]
    out.write_text(json.dumps(rows))
    for title, v, n, slip in (('10종목 Binance', 'binance', 10, .0002), ('10종목 Binance 5bp', 'binance', 10, .0005),
                              ('6종목 Binance', 'binance', 6, .0002)):
        print(f'\n{title}\n      |  2021-25 CAGR   MDD  Calmar | 21-23   24-25 |  2026 수익   MDD | 전체 CAGR   MDD | 숏 승률')
        for o in (r for r in rows if (r['venue'], r['n'], r['slip']) == (v, n, slip) and r['risk'] == .02):
            a = o['sel']
            print(f"{o['family']} {o['stop']:<4}|{a['cagr']:>10.1f}% {a['mdd']:>6.1f} {a['cagr'] / -a['mdd']:>6.2f} |"
                  f"{o['h1']['cagr']:>6.1f} {o['h2']['cagr']:>6.1f}  |{o['oos']['ret']:>7.1f}% {o['oos']['mdd']:>7.1f} |"
                  f"{o['full']['cagr']:>7.1f}% {o['full']['mdd']:>7.1f} | {o['shorts']} {o['win']:.0f}%")
    print('\n10종목 Lighter 2025-07~')
    for o in (r for r in rows if r['venue'] == 'lighter'):
        print(f"{o['family']} {o['stop']:<4} 수익 {o['full']['ret']:>+6.1f}%  MDD {o['full']['mdd']:>6.1f}  숏 {o['shorts']} {o['win']:.0f}%")
    print('\n같은 낙폭에서 비교 (2021-25로 위험을 보간해 맞춤, 총한도 = 위험 x 2)')
    for n in (10, 6):
        table = {}
        for o in rows:
            if (o['venue'], o['n'], o['slip'], o['family']) == ('binance', n, .0002, 'A') and o['stop'] in (1., 1.5, 2., 3.):
                table.setdefault(o['stop'], []).append((-o['sel']['mdd'], o['sel']['cagr'], o['risk'], o['oos']['ret'], -o['oos']['mdd']))
        for target in (12, 14, 16, 18, 20):
            line = f'{n:>2}종목 MDD -{target}% |'
            for stop, pts in sorted(table.items()):
                pts = np.array(sorted(pts, key=lambda q: q[2]))
                m = np.maximum.accumulate(pts[:, 0])
                line += (f' {stop}ATR {np.interp(target, m, pts[:, 1]):5.1f}% (위험 {100 * np.interp(target, m, pts[:, 2]):.2f}%) |'
                         if m[0] <= target <= m[-1] else f' {stop}ATR   범위 밖        |')
            print(line)
    return 0


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    raise SystemExit(main(Path(ap.parse_args().out).resolve()))
