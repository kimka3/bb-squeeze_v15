"""Backtest on Lighter's own candles, next to Binance over the same window.

Live fills on 2026-12-28 matched a signal that exists on Lighter candles and not
on Binance ones (BB-width growth 12.3% vs 11.8%, threshold 12%), so the Binance
backtest is not always the trade list live follows. This runs the unchanged
engine on Lighter 4h/5m candles and Lighter hourly funding.

The window starts 2025-07-01: ADA, the last of the ten, listed on Lighter on
2025-05-15 and MA200 needs ~34 days of bars. Both venues start flat from the same
equity at that date, so the comparison is price source only.

    python src/live/lighter_run.py --fetch
    python src/live/lighter_run.py --out results_lighter10_20261229
    python src/live/lighter_run.py --drop ADAUSDT LTCUSDT AVAXUSDT LINKUSDT \
        --out results_lighter6_20261229

A subset keeps the ten-symbol window so the two universes stay comparable.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np                                                   # noqa: E402
import pandas as pd                                                  # noqa: E402

import bb_squeeze_combined_v6e_dynamic as frozen                     # noqa: E402
import data_io                                                       # noqa: E402
import equity_replay                                                 # noqa: E402
import frontier_engine                                               # noqa: E402
from data_io import END, H4                                          # noqa: E402
from frontier_engine import Market, Strategy, run                    # noqa: E402
from live.config import LiveConfig                                   # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / 'data' / 'lighter'
HOST = 'https://mainnet.zklighter.elliot.ai'
M5, H1 = 300_000, 3_600_000
FIRST = int(pd.Timestamp('2025-04-01', tz='UTC').timestamp() * 1000)
LSTART = int(pd.Timestamp('2025-07-01', tz='UTC').timestamp() * 1000)
CFG = LiveConfig()
UNI = list(CFG.universe)
COSTS = {'zero_fee': (0., .0002), 'zero_fee_slip5': (0., .0005)}


# ---- download -------------------------------------------------------------

def get(path: str) -> dict:
    for attempt in range(5):
        try:
            req = urllib.request.Request(HOST + path, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception:
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


def market_ids() -> dict:
    ids = {m['symbol']: m['market_id'] for m in get('/api/v1/orderBooks')['order_books']
           if m['market_type'] == 'perp'}
    return {s: ids[CFG.lighter_universe[s]] for s in UNI}


def candles(mid: int, res: str, step: int, start: int, end: int) -> list:
    """[t,o,h,l,c,v] for bars opening in [start, end)."""
    rows = {}
    for a in range(start, end, 450 * step):
        b = min(a + 450 * step, end) - 1          # end_timestamp is exclusive
        for r in get(f'/api/v1/candles?market_id={mid}&resolution={res}&start_timestamp={a}'
                     f'&end_timestamp={b}&count_back=500').get('c') or []:
            if start <= r['t'] < end:
                rows[r['t']] = [r['t'], r['o'], r['h'], r['l'], r['c'], r['v']]
    return [rows[t] for t in sorted(rows)]


def fundings(mid: int, start: int, end: int) -> list:
    """[settlement ms, USD per unit, signed so positive means longs pay]."""
    rows = {}
    for a in range(start, end, 700 * H1):
        for r in get(f'/api/v1/fundings?market_id={mid}&resolution=1h&start_timestamp={a}'
                     f'&end_timestamp={min(a + 700 * H1, end)}&count_back=750')['fundings']:
            t = int(r['timestamp']) * 1000
            if start <= t < end:
                rows[t] = [t, float(r['value']) * (1 if r['direction'] == 'long' else -1)]
    return [rows[t] for t in sorted(rows)]


def dump(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, separators=(',', ':')))


def fetch() -> None:
    ids = market_ids()

    def one(s):
        k, f = candles(ids[s], '4h', H4, FIRST, END), fundings(ids[s], LSTART, END)
        dump(DATA / f'{s}_4h.json', k)
        dump(DATA / f'{s}_funding.json', f)
        return f'{s} 4h {len(k)} funding {len(f)}'
    with ThreadPoolExecutor(3) as pool:
        for line in pool.map(one, UNI):
            print(line, flush=True)


def fetch_micro(need) -> None:
    """5m paths for the 4h bars in need, one file per symbol, merged in place."""
    ids = market_ids()

    def one(s):
        path = DATA / f'{s}_5m.json'
        have = {int(r[0]): r for r in json.loads(path.read_text())} if path.exists() else {}
        times = sorted(t for a, t in need if a == s)
        while times:
            stop = [t for t in times if t < times[0] + 9 * H4][-1] + H4
            have.update({r[0]: r for r in candles(ids[s], '5m', M5, times[0], stop)})
            times = [t for t in times if t >= stop]
        dump(path, [have[t] for t in sorted(have)])
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(one, sorted({s for s, _ in need})))


# ---- market ---------------------------------------------------------------

def lighter_market() -> Market:
    data, funding, marks, micro, mismatched = {}, {}, {}, {}, set()
    for s in UNI:
        d = pd.DataFrame(json.loads((DATA / f'{s}_4h.json').read_text()),
                         columns=['time', 'open', 'high', 'low', 'close', 'volume'])
        if d.time.diff().dropna().ne(H4).any():
            raise ValueError(f'{s}: missing 4h candle')
        if d.time.iloc[-1] != END - H4:
            raise ValueError(f'{s}: incomplete period')
        d['timestamp'] = pd.to_datetime(d.time, unit='ms', utc=True)
        p = frozen.prepare_symbol_data(d, s in data_io.LONGS, True)
        p['time'] = d.time.to_numpy(dtype='int64')
        p['x_ma200'] = d.close.rolling(200).mean().to_numpy()
        p['x_rvol'] = (d.volume / d.volume.rolling(20).mean().shift(1)).to_numpy()
        p['x_bb_lower'] = (d.close.rolling(20).mean() - 2 * d.close.rolling(20).std(ddof=0)).to_numpy()
        p = p[p.time >= LSTART].set_index('time', drop=False)
        if p.x_ma200.isna().any():
            raise ValueError(f'{s}: MA200 not warm at start')
        data[s] = p
        marks[s] = d.set_index('time')[['open', 'high', 'low', 'close']].astype(float)
        # The API gives USD paid per unit; carry it through as rate x price so the
        # engine's qty * mark * rate returns exactly qty * value.
        f = pd.DataFrame(json.loads((DATA / f'{s}_funding.json').read_text()), columns=['fundingTime', 'value'])
        gap = f.fundingTime.diff().dropna()
        if gap.ne(H1).any():
            print(f'{s}: {int((gap / H1 - 1).sum())} funding hours missing (treated as 0)')
        f['markPrice'] = p.open.reindex(f.fundingTime // H4 * H4).to_numpy()
        f['fundingRate'] = f.value / f.markPrice
        f['settlement_ms'] = f.fundingTime
        funding[s] = f
        path = DATA / f'{s}_5m.json'
        if path.exists():
            g = np.array(json.loads(path.read_text()), dtype=float)[:, :5]
            for t in np.unique(g[:, 0] // H4 * H4):
                k = g[(g[:, 0] >= t) & (g[:, 0] < t + H4)]
                if len(k) != 48:
                    raise ValueError(f'{s}: 5m gap at {int(t)} ({len(k)}/48)')
                bar = p.loc[int(t)]
                off = np.abs(np.array([k[0, 1], k[:, 2].max(), k[:, 3].min(), k[-1, 4]]) /
                             np.array([bar.open, bar.high, bar.low, bar.close], dtype=float) - 1).max() * 1e4
                # The API's own 5m and 4h candles disagree by up to 31 bp on the
                # opening print of a few bars. Report those; refuse anything larger.
                if off > 40:
                    raise ValueError(f'{s}: 5m does not aggregate to 4h at {int(t)} ({off:.0f} bp)')
                if off > 1e-4:
                    mismatched.add((s, int(t), round(off, 1)))
                micro[(s, int(t))] = k
    if mismatched:
        print('5m/4h candle mismatch (bp):', sorted(mismatched))
    return Market(data, funding, marks, micro)


def binance_market() -> Market:
    from run_frontier import market_data
    return market_data()


def simulate(market: Market, cfg: Strategy):
    saved = frontier_engine.SYMBOLS, frontier_engine.LONGS, equity_replay.START
    frontier_engine.SYMBOLS = UNI
    frontier_engine.LONGS = [s for s in data_io.LONGS if s in UNI]
    equity_replay.START = LSTART
    try:
        r = run(market, cfg, LSTART, END)
        need = r['active_bars'] - set(market.micro)
        if need:
            return r, None, None, need
        fine, dd = equity_replay.equity_5m(market, r)
        return r, fine, dd, need
    finally:
        frontier_engine.SYMBOLS, frontier_engine.LONGS, equity_replay.START = saved


def configs():
    for base, (fee, slip) in COSTS.items():
        for cap in (4, 6):
            yield Strategy(name=f'{base}_cap{cap}_risk200', risk=.02, short_btc_bull_risk=.5,
                           fee=fee, slippage=slip, total_risk=cap / 100)


def main(out: Path) -> int:
    from run_frontier import write_csv_atomic
    for venue, build in (('lighter', lighter_market), ('binance', binance_market)):
        market = build()
        for cfg in configs():
            r, fine, dd, need = simulate(market, cfg)
            while need:
                if venue == 'binance':
                    path = out / 'missing_micro.json'
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(sorted([s, int(t)] for s, t in need)))
                    raise SystemExit(f'binance {cfg.name}: 5분봉 {len(need)}개 누락 -> '
                                     f'python src/fetch_data.py --micro {path}')
                fetch_micro(need)
                market = build()
                r, fine, dd, need = simulate(market, cfg)
            folder = out / venue / cfg.name
            folder.mkdir(parents=True, exist_ok=True)
            t = r['trades'].copy()
            t['fills'] = t.fills.map(json.dumps)
            write_csv_atomic(t, folder / 'trades.csv')
            write_csv_atomic(fine, folder / 'equity_5m.csv')
            row = {'name': cfg.name, 'venue': venue, 'start_ms': LSTART, 'end_ms': END, 'universe': UNI,
                   'config': asdict(cfg), **r['metrics'], **r['stats'], 'mdd_5m_close_pct': dd}
            (folder / 'metrics.json').write_text(json.dumps(row, default=float, indent=2))
            print(f"{venue:8s}{cfg.name:28s} 수익 {row['final_equity'] / 1000 - 100:>+7.2f}%  "
                  f"CAGR {row['cagr_pct']:>6.2f}%  MDD(5분) {dd:>7.2f}%  PF {row['profit_factor']:.3f}  "
                  f"거래 {row['trades']:>3d}  승률 {row['win_rate_pct']:.1f}%  펀딩 {row['funding_pnl']:>+8.0f}", flush=True)
    return 0


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--fetch', action='store_true')
    ap.add_argument('--out')
    ap.add_argument('--drop', nargs='*', default=[], help='symbols to leave out of the live ten')
    a = ap.parse_args()
    if set(a.drop) - set(UNI) or 'BTCUSDT' in a.drop:
        raise SystemExit(f'--drop takes symbols from {UNI}, and BTCUSDT must stay')
    if a.fetch:
        fetch()
    UNI = [s for s in UNI if s not in a.drop]
    if a.out:
        raise SystemExit(main(ROOT / a.out))
