"""MACD, RSI and Stochastic all falling -> short; all rising -> long. Tested, not assumed.

The claim came from looking at a chart: when the three oscillators fall together,
price falls. Every one of them is computed from past closes, so on a chart they
fall *because* price already fell. The question that matters is whether price
keeps falling after the signal is known, net of costs, more than it would at a
random time. Everything below was fixed before the first run.

Data      Binance USD-M perpetual 4h bars, 11 symbols (data_io.SYMBOLS), warm-up from
          2020-11-01, evaluation 2021-01-01 .. 2026-11-22 (exclusive). Daily bars are
          the six 4h bars of each UTC day. Observed funding is charged/received.
Indicators TradingView defaults: MACD(12,26,9) on EMAs, RSI(14) Wilder with an SMA(14)
          signal line, Stochastic %K(14, smoothing 1) and %D = SMA(%K, 3).
Signals   three readings of "falling together" (reverse inequalities for "rising"):
            cross  MACD < signal  and RSI < RSI-MA   and %K < %D
            slope  MACD < MACD[1] and RSI < RSI[1]   and %K < %K[1]
            both   cross and slope
Execution signal read at the bar close, position taken at the next bar open and held
          while the signal holds; exit (or flip) at the open after it stops holding.
Costs     per side: gross 0, lighter 2 bp (slippage only), binance 7 bp (5 fee + 2 slip),
          the same assumptions as research_design.json.
Null      circular shift: every symbol's signal is rotated by the same random offset
          (>= 30 days) against its own returns, 2000 times. Time in market, number of
          trades, cost drag and the market's drift are preserved; only the timing is
          destroyed. p = (1 + #{shifted >= actual}) / 2001.
Verdict   a side (long or short) of a reading on a timeframe "works" only if, with
          binance costs: total return > 0, p < 0.05/12 (12 primary tests: 3 readings x
          2 timeframes x 2 sides), and positive in both 2021-2023 and 2024-2026-11.

Portfolio bars are equal-weight across symbols (1/11 notional each, gross <= 1x),
rebalanced to unit notional each bar. Trade statistics use constant quantity.

    python src/indicator_alignment_study.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from data_io import SYMBOLS, START, END, H4, records          # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'results_indicator_alignment'
SPLIT = int(pd.Timestamp('2024-01-01', tz='UTC').timestamp() * 1000)
D1 = 86_400_000
COSTS = {'gross': 0.0, 'lighter': 0.0002, 'binance': 0.0007}
READINGS = ('cross', 'slope', 'both')
SIDES = {'long': 1, 'short': -1, 'long+short': 0}
N_SHIFT = 2000
SEED = 20261202
ALPHA = 0.05 / 12
HORIZONS = (1, 3, 6, 12)
PRE = 5


# ----------------------------------------------------------------------------- data
def load(symbol: str, tf: str) -> pd.DataFrame:
    rows = records(ROOT / 'data/raw', symbol, '4h')
    d = pd.DataFrame([r[:6] for r in rows], columns=['time', 'open', 'high', 'low', 'close', 'volume'])
    d['time'] = d.time.astype('int64')
    for c in ['open', 'high', 'low', 'close', 'volume']:
        d[c] = pd.to_numeric(d[c])
    d = d.sort_values('time').reset_index(drop=True)
    if d.time.duplicated().any() or d.time.diff().dropna().ne(H4).any():
        raise ValueError(f'{symbol}: gap or duplicate in 4h bars')
    d = d[d.time < END]
    if d.time.iloc[-1] != END - H4:
        raise ValueError(f'{symbol}: data ends before END')
    if tf == '4h':
        return d.reset_index(drop=True)
    d['day'] = d.time // D1 * D1
    g = d.groupby('day')
    out = pd.DataFrame({'time': g.time.first().index.astype('int64'),
                        'open': g.open.first().values, 'high': g.high.max().values,
                        'low': g.low.min().values, 'close': g.close.last().values,
                        'volume': g.volume.sum().values, 'n': g.size().values})
    out = out[out.n == 6].drop(columns='n')
    if out.time.diff().dropna().ne(D1).any():
        raise ValueError(f'{symbol}: incomplete day inside the sample')
    return out.reset_index(drop=True)


def funding_per_bar(symbol: str, times: np.ndarray, bar_ms: int) -> np.ndarray:
    """Sum of funding rates settled at the end of each bar (open < s <= open + bar)."""
    fr = pd.DataFrame(records(ROOT / 'data/raw', symbol, 'funding'))
    s = (fr.fundingTime.astype('int64') // 60000 * 60000).to_numpy()
    rate = pd.to_numeric(fr.fundingRate).to_numpy()
    if len(np.unique(s)) != len(s):
        raise ValueError(f'{symbol}: duplicate funding settlement')
    idx = np.searchsorted(times, s, side='left') - 1
    ok = (idx >= 0) & (s <= times[np.clip(idx, 0, None)] + bar_ms) & (s < END)
    out = np.zeros(len(times))
    np.add.at(out, idx[ok], rate[ok])
    return out


# ----------------------------------------------------------------------- indicators
def ema(x: pd.Series, n: int) -> pd.Series:
    return x.ewm(span=n, adjust=False).mean()


def indicators(d: pd.DataFrame) -> pd.DataFrame:
    c = d.close
    macd = ema(c, 12) - ema(c, 26)
    sig = ema(macd, 9)
    ch = c.diff()
    up = ch.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-ch).clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + up / dn)
    rsi = rsi.where(dn > 0, 100.0).where(up > 0, rsi.where(dn > 0, 50.0))
    hh, ll = d.high.rolling(14).max(), d.low.rolling(14).min()
    k = (100 * (c - ll) / (hh - ll)).where(hh > ll)
    return pd.DataFrame({'macd': macd, 'sig': sig, 'rsi': rsi, 'rsi_ma': rsi.rolling(14).mean(),
                         'k': k, 'd': k.rolling(3).mean()})


def signal(x: pd.DataFrame, reading: str) -> np.ndarray:
    cross_dn = (x.macd < x.sig) & (x.rsi < x.rsi_ma) & (x.k < x.d)
    cross_up = (x.macd > x.sig) & (x.rsi > x.rsi_ma) & (x.k > x.d)
    slope_dn = (x.macd < x.macd.shift()) & (x.rsi < x.rsi.shift()) & (x.k < x.k.shift())
    slope_up = (x.macd > x.macd.shift()) & (x.rsi > x.rsi.shift()) & (x.k > x.k.shift())
    dn, up = {'cross': (cross_dn, cross_up), 'slope': (slope_dn, slope_up),
              'both': (cross_dn & slope_dn, cross_up & slope_up)}[reading]
    return (up.astype('int8') - dn.astype('int8')).to_numpy()


# ------------------------------------------------------------------------ simulation
def bar_pnl(sig: np.ndarray, ret: np.ndarray, fund: np.ndarray, cost: float) -> np.ndarray:
    """sig[..., i] is read at the close of bar i; the position is held in bar i+1."""
    pos = np.zeros_like(sig, dtype=float)
    pos[..., 1:] = sig[..., :-1]
    prev = np.zeros_like(pos)
    prev[..., 1:] = pos[..., :-1]
    return pos * ret - cost * np.abs(pos - prev) - pos * fund


def restrict(sig: np.ndarray, side: int) -> np.ndarray:
    return sig if side == 0 else np.where(sig == side, sig, 0).astype(sig.dtype)


def equity_stats(port: np.ndarray, times: np.ndarray, bars_per_year: float) -> dict:
    eq = np.cumprod(1 + port)
    years = len(port) / bars_per_year
    mdd = (eq / np.maximum.accumulate(eq) - 1).min()
    sd = port.std(ddof=1)
    return {'total_return_pct': float((eq[-1] - 1) * 100),
            'cagr_pct': float((eq[-1] ** (1 / years) - 1) * 100),
            'mdd_pct': float(mdd * 100),
            'sharpe': float(port.mean() / sd * np.sqrt(bars_per_year)) if sd > 0 else 0.0}


def trades(sig: np.ndarray, opens: np.ndarray, times: np.ndarray, fund: np.ndarray,
           cost: float, symbol: str) -> list[dict]:
    """Constant-quantity trades. opens has one extra element: the price at END."""
    pos = np.r_[0, sig[:-1]]
    out, i, n = [], 0, len(pos)
    while i < n:
        if pos[i] == 0:
            i += 1
            continue
        j = i
        while j + 1 < n and pos[j + 1] == pos[i]:
            j += 1
        side, entry, exit_ = int(pos[i]), opens[i], opens[j + 1]
        gross = side * (exit_ / entry - 1)
        fees = cost * (1 + exit_ / entry)
        fpnl = float(-side * np.sum(fund[i:j + 1] * opens[i + 1:j + 2] / entry))
        out.append({'symbol': symbol, 'side': 'LONG' if side > 0 else 'SHORT',
                    'entry_ms': int(times[i]), 'bars': j - i + 1, 'gross': gross,
                    'funding': fpnl, 'net': gross - fees + fpnl})
        i = j + 1
    return out


def trade_stats(tr: pd.DataFrame) -> dict:
    if tr.empty:
        return {'trades': 0}
    win, loss = tr.net[tr.net > 0].sum(), -tr.net[tr.net < 0].sum()
    return {'trades': int(len(tr)), 'win_rate_pct': float((tr.net > 0).mean() * 100),
            'avg_net_pct': float(tr.net.mean() * 100), 'median_net_pct': float(tr.net.median() * 100),
            'avg_gross_pct': float(tr.gross.mean() * 100), 'profit_factor': float(win / loss) if loss > 0 else None,
            'avg_bars': float(tr.bars.mean()), 'sum_funding_pct': float(tr.funding.sum() * 100)}


# --------------------------------------------------------------------------- study
def run_tf(tf: str, rng: np.random.Generator) -> dict:
    bar_ms, bpy = (H4, 365.25 * 6) if tf == '4h' else (D1, 365.25)
    min_shift = 30 * D1 // bar_ms
    frames = {s: load(s, tf) for s in SYMBOLS}
    times = frames[SYMBOLS[0]].time.to_numpy()
    for s, d in frames.items():
        if not np.array_equal(d.time.to_numpy(), times):
            raise ValueError(f'{s}: timeline differs')
    ev = (times >= START) & (times < END)
    t_ev = times[ev]
    n_ev = int(ev.sum())
    opens_x, ret, fund, closes = {}, [], [], {}
    sigs = {r: [] for r in READINGS}
    for s in SYMBOLS:
        d = frames[s]
        o = np.r_[d.open.to_numpy(), d.close.to_numpy()[-1]]
        opens_x[s] = o[np.r_[np.flatnonzero(ev), np.flatnonzero(ev)[-1] + 1]]
        ret.append((o[1:] / o[:-1] - 1)[ev])
        fund.append(funding_per_bar(s, times, bar_ms)[ev])
        closes[s] = d.close.to_numpy()
        x = indicators(d)
        for r in READINGS:
            sg = signal(x, r)
            sigs[r].append(sg[ev])
    ret, fund = np.vstack(ret), np.vstack(fund)
    shifts = rng.integers(min_shift, n_ev - min_shift, size=N_SHIFT)
    halves = {'2021-2023': t_ev < SPLIT, '2024-2026-11': t_ev >= SPLIT}
    years = pd.to_datetime(t_ev, unit='ms', utc=True).year.to_numpy()

    res = {'bars': n_ev, 'first_bar': str(pd.Timestamp(t_ev[0], unit='ms', tz='UTC')),
           'last_bar': str(pd.Timestamp(t_ev[-1], unit='ms', tz='UTC')), 'readings': {}}

    # What the market did with no signal at all (the drift every side must beat).
    bh = ret.mean(axis=0)
    res['buy_and_hold_equal_weight'] = equity_stats(bh, t_ev, bpy)
    res['short_and_hold_equal_weight'] = equity_stats(-bh, t_ev, bpy)

    for r in READINGS:
        S = np.vstack(sigs[r])
        rr = {'time_in_market_pct': {'long': float((S == 1).mean() * 100), 'short': float((S == -1).mean() * 100)}}
        for side_name, side in SIDES.items():
            Sx = restrict(S, side)
            block = {}
            for cname, c in COSTS.items():
                pnl = bar_pnl(Sx, ret, fund, c)
                port = pnl.mean(axis=0)
                st = equity_stats(port, t_ev, bpy)
                st['halves_total_return_pct'] = {h: float((np.prod(1 + port[m]) - 1) * 100) for h, m in halves.items()}
                st['years_total_return_pct'] = {int(y): float((np.prod(1 + port[years == y]) - 1) * 100)
                                                for y in np.unique(years)}
                actual = port.sum()
                null = np.array([bar_pnl(np.roll(Sx, k, axis=1), ret, fund, c).mean(axis=0).sum() for k in shifts])
                st['shift_null'] = {'p_value': float((1 + (null >= actual).sum()) / (N_SHIFT + 1)),
                                    'actual_sum_bar_return_pct': float(actual * 100),
                                    'null_median_pct': float(np.median(null) * 100),
                                    'null_p95_pct': float(np.percentile(null, 95) * 100)}
                tr = pd.DataFrame([t for i, s in enumerate(SYMBOLS)
                                   for t in trades(Sx[i], opens_x[s], t_ev, fund[i], c, s)])
                st['trades'] = trade_stats(tr)
                if cname == 'binance':
                    st['by_symbol_avg_net_pct'] = ({k: float(v * 100) for k, v in tr.groupby('symbol').net.mean().items()}
                                                   if len(tr) else {})
                    st['by_symbol_sum_net_pct'] = ({k: float(v * 100) for k, v in tr.groupby('symbol').net.sum().items()}
                                                   if len(tr) else {})
                block[cname] = st
            if side != 0:
                b = block['binance']
                block['verdict'] = {
                    'net_positive': b['total_return_pct'] > 0,
                    'significant': b['shift_null']['p_value'] < ALPHA,
                    'both_halves_positive': all(v > 0 for v in b['halves_total_return_pct'].values())}
                block['verdict']['works'] = all(block['verdict'].values())
            rr[side_name] = block

        # Event study: the move that made the signal vs the move after it is known.
        ev_rows = {'long': [], 'short': []}
        for i, s in enumerate(SYMBOLS):
            sg = S[i]
            o = opens_x[s]
            c_all = closes[s][ev]
            onset = np.flatnonzero((sg != 0) & (np.r_[0, sg[:-1]] != sg))
            for t in onset:
                if t < PRE or t + 1 + max(HORIZONS) >= len(o):
                    continue
                side = int(sg[t])
                row = {'pre': side * (c_all[t] / c_all[t - PRE] - 1)}
                for h in HORIZONS:
                    row[f'h{h}'] = side * (o[t + 1 + h] / o[t + 1] - 1)
                ev_rows['long' if side > 0 else 'short'].append(row)
        base = {}
        for h in HORIZONS:
            f = np.vstack([opens_x[s][1 + h:] / opens_x[s][1:-h] - 1 for s in SYMBOLS])
            base[f'h{h}'] = float(np.nanmean(f) * 100)
        rr['event_study'] = {}
        for side_name, rows in ev_rows.items():
            e = pd.DataFrame(rows)
            sgn = 1 if side_name == 'long' else -1
            rr['event_study'][side_name] = {
                'events': int(len(e)),
                f'pre_{PRE}_bars_signed_pct': float(e.pre.mean() * 100),
                **{f'h{h}_signed_pct': float(e[f'h{h}'].mean() * 100) for h in HORIZONS},
                **{f'h{h}_unconditional_signed_pct': sgn * base[f'h{h}'] for h in HORIZONS}}
        res['readings'][r] = rr
    return res


def fmt(v, nd=2):
    return '-' if v is None else f'{v:,.{nd}f}'


def report(summary: dict) -> str:
    L = ['# MACD·RSI·스토캐스틱 동반 하락→숏 / 동반 상승→롱 규칙 검증', '',
         '`python src/indicator_alignment_study.py`가 생성. 설계는 스크립트 docstring에 실행 전 고정.', '',
         f"- 유니버스: {', '.join(SYMBOLS)} (Binance USD-M 무기한, 동일가중 1/11, 총 노출 ≤ 1배)",
         '- 진입: 봉 마감에 신호 확정 → 다음 봉 시가 진입, 신호가 유지되는 동안 보유',
         '- 비용(편도): gross 0 / lighter 2bp / binance 7bp, 펀딩 실측 반영',
         f'- 판정: binance 비용으로 총수익 > 0, 순환 이동 귀무 p < {ALPHA:.4f} (0.05/12), 2021-2023·2024-2026 모두 양수', '']
    for tf, res in summary['timeframes'].items():
        L += [f'## {tf} ({res["first_bar"][:10]} ~ {res["last_bar"][:10]}, {res["bars"]:,}봉)', '',
              f"동일가중 보유 기준선: 롱 보유 총수익 {fmt(res['buy_and_hold_equal_weight']['total_return_pct'])}%, "
              f"숏 보유 총수익 {fmt(res['short_and_hold_equal_weight']['total_return_pct'])}%", '',
              '| 정의 | 방향 | 총수익 gross | 총수익 lighter | 총수익 binance | MDD binance | p (순환이동) | 거래수 | 승률 | 평균 순손익/거래 | PF | 2021-23 | 2024-26 | 판정 |',
              '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|']
        for r, rr in res['readings'].items():
            for side in SIDES:
                b = rr[side]
                bn = b['binance']
                t = bn['trades']
                v = b.get('verdict')
                L.append(f"| {r} | {side} | {fmt(b['gross']['total_return_pct'])}% | {fmt(b['lighter']['total_return_pct'])}% | "
                         f"{fmt(bn['total_return_pct'])}% | {fmt(bn['mdd_pct'])}% | {fmt(bn['shift_null']['p_value'], 4)} | "
                         f"{t.get('trades', 0):,} | {fmt(t.get('win_rate_pct'), 1)}% | {fmt(t.get('avg_net_pct'), 3)}% | "
                         f"{fmt(t.get('profit_factor'), 2)} | {fmt(bn['halves_total_return_pct']['2021-2023'])}% | "
                         f"{fmt(bn['halves_total_return_pct']['2024-2026-11'])}% | "
                         f"{'-' if v is None else ('통과' if v['works'] else '기각')} |")
        L += ['', '### 신호가 만들어지기까지의 움직임 vs 신호 확정 후의 움직임 (방향 부호 반영, 평균 %)', '',
              f'| 정의 | 방향 | 신호 수 | 확정 전 {PRE}봉 | ' + ' | '.join(f'확정 후 {h}봉' for h in HORIZONS) +
              ' | ' + ' | '.join(f'무조건 {h}봉' for h in HORIZONS) + ' |',
              '|---|---|---:|---:|' + '---:|' * (2 * len(HORIZONS))]
        for r, rr in res['readings'].items():
            for side, e in rr['event_study'].items():
                L.append(f"| {r} | {side} | {e['events']:,} | {fmt(e[f'pre_{PRE}_bars_signed_pct'], 3)} | " +
                         ' | '.join(fmt(e[f'h{h}_signed_pct'], 3) for h in HORIZONS) + ' | ' +
                         ' | '.join(fmt(e[f'h{h}_unconditional_signed_pct'], 3) for h in HORIZONS) + ' |')
        L.append('')
    return '\n'.join(L)


def main() -> None:
    rng = np.random.default_rng(SEED)
    summary = {'design': __doc__, 'seed': SEED, 'n_shift': N_SHIFT, 'alpha': ALPHA,
               'timeframes': {tf: run_tf(tf, rng) for tf in ('4h', '1d')}}
    OUT.mkdir(exist_ok=True)
    (OUT / 'summary.json').write_text(json.dumps(summary, indent=1, ensure_ascii=False))
    (OUT / 'report.md').write_text(report(summary))
    print(report(summary))


if __name__ == '__main__':
    main()
