"""Overbought exit short: MACD falling + RSI leaves 70 + Stochastic leaves 80, together.

The rule as stated: MACD slope is down, RSI has stayed at or above 70 and now drops
below 70 while falling, Stochastic has stayed at or above 80 and now drops below 80
while falling, all at the same time. The long side is the mirror (30 / 20, rising)
and was not stated by the user; it is reported as a mirror, not as their rule.
Everything below was fixed before the first run. Only event counts (not returns)
were looked at before fixing it, to make sure each test has enough events.

Data       as src/indicator_alignment_study.py: 11 Binance USD-M perpetuals, 4h and
           daily (six 4h bars per UTC day), 2021-01-01 .. 2026-11-22, observed funding.
Indicators TradingView defaults: MACD(12,26,9), RSI(14) Wilder, Stochastic %K(14,1).
Signal at the close of bar t (short; long mirrors every inequality and threshold):
           MACD[t] < MACD[t-1]
           RSI >= 70 for at least N bars up to t-1 and RSI[t] < 70  (so RSI is falling)
           %K  >= 80 for at least N bars up to t-1 and %K[t] < 80   (so %K is falling)
           "together": the later of the two crosses is at t and the other is within the
           last W bars, with RSI < 70, %K < 80 and both still falling at t.
           Primary: N = 2 ("stayed" = at least two bars), W = 1 (same bar).
           Sensitivity (descriptive only, not part of the verdict): N in 1,2,3 x W in 1,3.
Exit       E1 (primary): enter at the next open, exit at the open after the first close
           where the MACD slope turns against the position. Each event is its own trade
           (overlap allowed) for trade statistics; the portfolio skips a symbol's new
           signals while that symbol is already in a trade.
           Fixed horizons 1/3/6/12/24 bars are reported as an exit-free event study.
Costs      per side gross 0 / lighter 2 bp / binance 7 bp; funding charged/received.
Null       2000 circular shifts of each symbol's event series by the same offset
           (>= 30 days), which keeps the market-wide clustering of events.
           E1: each shifted event moves forward to the next bar where the MACD slope
           already points the trade's way, so the null is "random times with MACD
           falling" and the test asks what RSI/Stochastic add on top of MACD.
           Horizons: plain shift (random times).
           p = (1 + #{null mean >= actual mean}) / 2001.
Verdict    per timeframe and side (4 primary tests, alpha = 0.05/4): with binance costs,
           mean net return per E1 trade > 0, E1 p < alpha, and mean > 0 in both
           2021-2023 and 2024-2026-11.

    python src/overbought_cross_study.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from data_io import SYMBOLS, START, END, H4                    # noqa: E402
from indicator_alignment_study import (load, indicators, funding_per_bar, bar_pnl,  # noqa: E402
                                       equity_stats, D1, SPLIT, COSTS)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'results_overbought_cross'
PRIMARY = (2, 1)
GRID = [(n, w) for n in (1, 2, 3) for w in (1, 3)]
SIDES = {'short': -1, 'long': 1}
HORIZONS = (1, 3, 6, 12, 24)
PRE = 5
N_SHIFT = 2000
SEED = 20261203
ALPHA = 0.05 / 4


def run_length(ok: np.ndarray) -> np.ndarray:
    out = np.zeros(len(ok), dtype=int)
    c = 0
    for i, v in enumerate(ok):
        c = c + 1 if v else 0
        out[i] = c
    return out


def windowed(a: np.ndarray, w: int) -> np.ndarray:
    return pd.Series(a).rolling(w, min_periods=1).max().to_numpy().astype(bool)


def signal(x: pd.DataFrame, side: int, n: int, w: int) -> np.ndarray:
    rsi, k, macd = x.rsi.to_numpy(), x.k.to_numpy(), x.macd.to_numpy()
    with np.errstate(invalid='ignore'):
        if side < 0:
            r_in, k_in = run_length(rsi >= 70), run_length(k >= 80)
            r_x = np.r_[False, (r_in[:-1] >= n) & (rsi[1:] < 70)]
            k_x = np.r_[False, (k_in[:-1] >= n) & (k[1:] < 80)]
            still = (rsi < 70) & (k < 80)
            moving = np.r_[False, (macd[1:] < macd[:-1]) & (rsi[1:] < rsi[:-1]) & (k[1:] < k[:-1])]
        else:
            r_in, k_in = run_length(rsi <= 30), run_length(k <= 20)
            r_x = np.r_[False, (r_in[:-1] >= n) & (rsi[1:] > 30)]
            k_x = np.r_[False, (k_in[:-1] >= n) & (k[1:] > 20)]
            still = (rsi > 30) & (k > 20)
            moving = np.r_[False, (macd[1:] > macd[:-1]) & (rsi[1:] > rsi[:-1]) & (k[1:] > k[:-1])]
    return moving & still & ((r_x & windowed(k_x, w)) | (k_x & windowed(r_x, w)))


def trimmed(x: np.ndarray, q: float = 0.01) -> float:
    lo, hi = np.quantile(x, [q, 1 - q])
    return float(x[(x >= lo) & (x <= hi)].mean())


def next_true(a: np.ndarray) -> np.ndarray:
    """Index of the first True at or after each position (len(a) if none)."""
    out = np.full(len(a) + 1, len(a))
    for i in range(len(a) - 1, -1, -1):
        out[i] = i if a[i] else out[i + 1]
    return out[:-1]


class Sym:
    def __init__(self, s: str, tf: str, bar_ms: int):
        d = load(s, tf)
        self.name, self.x = s, indicators(d)
        self.t = d.time.to_numpy()
        self.o = np.r_[d.open.to_numpy(), d.close.to_numpy()[-1]]
        self.c = d.close.to_numpy()
        self.n = len(self.t)
        self.fund = funding_per_bar(s, self.t, bar_ms)
        self.cumf = np.r_[0.0, np.cumsum(self.fund)]
        macd = self.x.macd.to_numpy()
        self.mdir = np.r_[0, np.sign(macd[1:] - macd[:-1])]
        self.ev = np.flatnonzero((self.t >= START) & (self.t < END))
        # first close at or after each bar where the MACD slope points against a side
        self.exit_short = next_true(self.mdir > 0)
        self.exit_long = next_true(self.mdir < 0)
        self.with_short = next_true(self.mdir < 0)
        self.with_long = next_true(self.mdir > 0)

    def e1(self, t: np.ndarray, side: int, cost: float):
        """Trades for signal bars t: entry open t+1, exit open after the first opposing close."""
        t = t[t + 1 < self.n]
        i = t + 1
        k = (self.exit_short if side < 0 else self.exit_long)[i]
        k = np.minimum(k, self.n - 1)
        ratio = self.o[k + 1] / self.o[i]
        gross = side * (ratio - 1)
        # funding approximated at the average notional of entry and exit
        fpnl = -side * (self.cumf[k + 1] - self.cumf[i]) * (1 + ratio) / 2
        return t, gross, gross - cost * (1 + ratio) + fpnl, k - i + 1, fpnl

    def horizon(self, t: np.ndarray, side: int, h: int):
        t = t[t + 1 + h < len(self.o)]
        return t, side * (self.o[t + 1 + h] / self.o[t + 1] - 1)


def stats(net: np.ndarray, gross: np.ndarray, bars: np.ndarray, t_ms: np.ndarray, fpnl: np.ndarray) -> dict:
    if len(net) == 0:
        return {'trades': 0}
    win, loss = net[net > 0].sum(), -net[net < 0].sum()
    first = t_ms < SPLIT
    return {'trades': int(len(net)), 'distinct_days': int(len(np.unique(t_ms // D1))),
            'mean_net_pct': float(net.mean() * 100), 'median_net_pct': float(np.median(net) * 100),
            'mean_gross_pct': float(gross.mean() * 100), 'win_rate_pct': float((net > 0).mean() * 100),
            'profit_factor': float(win / loss) if loss > 0 else None, 'avg_bars': float(bars.mean()),
            'mean_funding_pct': float(fpnl.mean() * 100),
            'mean_net_2021_2023_pct': float(net[first].mean() * 100) if first.any() else None,
            'trades_2021_2023': int(first.sum()),
            'mean_net_2024_2026_pct': float(net[~first].mean() * 100) if (~first).any() else None,
            'trades_2024_2026': int((~first).sum())}


def run_tf(tf: str, rng: np.random.Generator) -> dict:
    bar_ms, bpy = (H4, 365.25 * 6) if tf == '4h' else (D1, 365.25)
    syms = [Sym(s, tf, bar_ms) for s in SYMBOLS]
    ev = syms[0].ev
    n_ev = len(ev)
    shifts = rng.integers(30 * D1 // bar_ms, n_ev - 30 * D1 // bar_ms, size=N_SHIFT)
    out = {'first_bar': str(pd.Timestamp(syms[0].t[ev[0]], unit='ms', tz='UTC')),
           'last_bar': str(pd.Timestamp(syms[0].t[ev[-1]], unit='ms', tz='UTC')), 'sides': {}}
    for side_name, side in SIDES.items():
        res = {'grid': {}}
        for n, w in GRID:
            ev_idx = {S.name: S.ev[signal(S.x, side, n, w)[S.ev]] for S in syms}
            row = {}
            for cname, c in COSTS.items():
                parts = [S.e1(ev_idx[S.name], side, c) for S in syms]
                tt = np.concatenate([S.t[p[0]] for S, p in zip(syms, parts)])
                row[cname] = stats(np.concatenate([p[2] for p in parts]), np.concatenate([p[1] for p in parts]),
                                   np.concatenate([p[3] for p in parts]), tt, np.concatenate([p[4] for p in parts]))
            primary = (n, w) == PRIMARY
            # E1 null: shifted events, moved to the next bar with MACD already pointing the trade's way.
            actual = row['binance'].get('mean_net_pct')
            if actual is not None:
                nulls, null_med, null_trim = [], [], []
                for k in shifts:
                    vals = []
                    for S in syms:
                        mask = np.zeros(n_ev, bool)
                        mask[np.searchsorted(S.ev, ev_idx[S.name])] = True
                        sh = S.ev[np.flatnonzero(np.roll(mask, k))]
                        sh = (S.with_short if side < 0 else S.with_long)[sh]
                        sh = sh[sh < S.n]
                        vals.append(S.e1(sh, side, COSTS['binance'])[2])
                    v = np.concatenate(vals)
                    nulls.append(v.mean() * 100)
                    if primary:
                        null_med.append(np.median(v) * 100)
                        null_trim.append(trimmed(v) * 100)
                nulls = np.array(nulls)
                row['e1_null'] = {'p_value': float((1 + (nulls >= actual).sum()) / (N_SHIFT + 1)),
                                  'null_median_mean_net_pct': float(np.median(nulls)),
                                  'null_p95_mean_net_pct': float(np.percentile(nulls, 95))}
                b = row['binance']
                row['verdict'] = {
                    'net_positive': b['mean_net_pct'] > 0,
                    'significant': row['e1_null']['p_value'] < ALPHA,
                    'both_halves_positive': all(v is not None and v > 0
                                                for v in (b['mean_net_2021_2023_pct'], b['mean_net_2024_2026_pct']))}
                row['verdict']['works'] = all(row['verdict'].values())
            if primary and actual is not None:
                # POST-HOC, added after the first run showed one DOGE trade (2021-01-28) at +487%.
                # Not part of the verdict; it asks how much the mean leans on a few trades or days.
                parts = [S.e1(ev_idx[S.name], side, COSTS['binance']) for S in syms]
                net = np.concatenate([p[2] for p in parts])
                tms = np.concatenate([S.t[p[0]] for S, p in zip(syms, parts)])
                day_sum = pd.Series(net).groupby(tms // D1).sum().sort_values(ascending=False)
                yrs = pd.to_datetime(tms, unit='ms', utc=True).year
                med_a, trim_a = np.median(net) * 100, trimmed(net) * 100
                row['post_hoc'] = {
                    'median_net_pct': float(med_a),
                    'median_p_value': float((1 + (np.array(null_med) >= med_a).sum()) / (N_SHIFT + 1)),
                    'trimmed_1pct_mean_net_pct': float(trim_a),
                    'trimmed_p_value': float((1 + (np.array(null_trim) >= trim_a).sum()) / (N_SHIFT + 1)),
                    'mean_without_best_trade_pct': float(np.sort(net)[:-1].mean() * 100) if len(net) > 1 else None,
                    'best_trade_pct': float(net.max() * 100),
                    **{f'mean_without_best_{d}_days_pct': float(net[~np.isin(tms // D1, day_sum.index[:d])].mean() * 100)
                       for d in (1, 3, 5) if len(day_sum) > d},
                    'by_year': {int(y): {'trades': int((yrs == y).sum()), 'mean_net_pct': float(net[yrs == y].mean() * 100)}
                                for y in np.unique(yrs)}}
            if primary:
                # Exit-free event study, with the move that had already happened before the signal.
                es = {}
                pre = np.concatenate([side * (S.c[e] / S.c[e - PRE] - 1) for S in syms
                                      for e in [ev_idx[S.name][ev_idx[S.name] >= PRE]]])
                es[f'pre_{PRE}_bars_signed_pct'] = float(pre.mean() * 100) if len(pre) else None
                for h in HORIZONS:
                    act = np.concatenate([S.horizon(ev_idx[S.name], side, h)[1] for S in syms])
                    base = np.concatenate([S.horizon(S.ev, side, h)[1] for S in syms])
                    null = []
                    for k in shifts:
                        v = []
                        for S in syms:
                            mask = np.zeros(n_ev, bool)
                            mask[np.searchsorted(S.ev, ev_idx[S.name])] = True
                            v.append(S.horizon(S.ev[np.flatnonzero(np.roll(mask, k))], side, h)[1])
                        null.append(np.concatenate(v).mean())
                    null = np.array(null)
                    es[f'h{h}'] = {'signed_pct': float(act.mean() * 100) if len(act) else None,
                                   'win_rate_pct': float((act > 0).mean() * 100) if len(act) else None,
                                   'unconditional_signed_pct': float(base.mean() * 100),
                                   'p_value': float((1 + (null >= act.mean()).sum()) / (N_SHIFT + 1)) if len(act) else None}
                row['event_study'] = es
                # Portfolio: equal weight 1/11, one trade per symbol at a time.
                for cname, c in COSTS.items():
                    pnl = []
                    for S in syms:
                        pos = np.zeros(S.n)
                        free = -1
                        for t in ev_idx[S.name]:
                            if t + 1 <= free or t + 1 >= S.n:
                                continue
                            k = min((S.exit_short if side < 0 else S.exit_long)[t + 1], S.n - 1)
                            pos[t + 1:k + 1] = side
                            free = k
                        sig = np.r_[pos[1:], 0.0]          # bar_pnl holds sig[i] in bar i+1
                        ret = S.o[1:] / S.o[:-1] - 1
                        pnl.append(bar_pnl(sig[None, S.ev], ret[None, S.ev], S.fund[None, S.ev], c)[0])
                    port = np.vstack(pnl).mean(axis=0)
                    st = equity_stats(port, syms[0].t[ev], bpy)
                    st['time_in_market_pct'] = float(np.mean([np.mean(p != 0) for p in pnl]) * 100)
                    row.setdefault('portfolio', {})[cname] = st
                # MACD-only comparison: every bar where the MACD slope turns the trade's way.
                parts = []
                for S in syms:
                    turn = (S.mdir == side) & (np.r_[0, S.mdir[:-1]] != side)
                    parts.append(S.e1(S.ev[turn[S.ev]], side, COSTS['binance']))
                tt = np.concatenate([S.t[p[0]] for S, p in zip(syms, parts)])
                row['macd_turn_only_binance'] = stats(np.concatenate([p[2] for p in parts]),
                                                      np.concatenate([p[1] for p in parts]),
                                                      np.concatenate([p[3] for p in parts]), tt,
                                                      np.concatenate([p[4] for p in parts]))
            res['grid'][f'N{n}_W{w}'] = row
        out['sides'][side_name] = res
    return out


def f(v, nd=2):
    return '-' if v is None else f'{v:,.{nd}f}'


def report(summary: dict) -> str:
    key = f'N{PRIMARY[0]}_W{PRIMARY[1]}'
    L = ['# 과매수 이탈 숏(MACD 하향 + RSI 70 하향 이탈 + 스토캐스틱 80 하향 이탈) 검증', '',
         '`python src/overbought_cross_study.py`가 생성. 설계는 스크립트 docstring에 실행 전 고정.', '',
         '- 1차 정의: RSI ≥ 70과 %K ≥ 80에 각각 2봉 이상 머문 뒤, 같은 봉에서 둘 다 하향 이탈, MACD 하향',
         '- 롱은 사용자가 정의하지 않은 대칭 규칙(30/20 상향 이탈, MACD 상향)',
         '- 청산 E1: 다음 봉 시가 진입, MACD 기울기가 반대로 꺾인 봉의 다음 시가에 청산',
         '- 비용(편도) gross 0 / lighter 2bp / binance 7bp, 실측 펀딩 반영',
         f'- 판정: binance 비용으로 거래당 평균 순손익 > 0, E1 귀무 p < {ALPHA:.4f}, 두 기간 모두 평균 > 0', '']
    for tf, res in summary['timeframes'].items():
        L += [f'## {tf} ({res["first_bar"][:10]} ~ {res["last_bar"][:10]})', '']
        for side, sres in res['sides'].items():
            r = sres['grid'][key]
            b, v = r['binance'], r.get('verdict')
            L += [f'### {side} — 1차 정의 {key}', '']
            if not b.get('trades'):
                L += ['신호 없음', '']
                continue
            L += ['| 항목 | gross | lighter | binance |', '|---|---:|---:|---:|',
                  f"| 거래당 평균 순손익 | {f(r['gross']['mean_net_pct'], 3)}% | {f(r['lighter']['mean_net_pct'], 3)}% | {f(b['mean_net_pct'], 3)}% |",
                  f"| 승률 | {f(r['gross']['win_rate_pct'], 1)}% | {f(r['lighter']['win_rate_pct'], 1)}% | {f(b['win_rate_pct'], 1)}% |",
                  f"| PF | {f(r['gross']['profit_factor'])} | {f(r['lighter']['profit_factor'])} | {f(b['profit_factor'])} |",
                  f"| 포트폴리오 총수익 | {f(r['portfolio']['gross']['total_return_pct'])}% | {f(r['portfolio']['lighter']['total_return_pct'])}% | {f(r['portfolio']['binance']['total_return_pct'])}% |",
                  f"| 포트폴리오 MDD | {f(r['portfolio']['gross']['mdd_pct'])}% | {f(r['portfolio']['lighter']['mdd_pct'])}% | {f(r['portfolio']['binance']['mdd_pct'])}% |",
                  '',
                  f"거래 {b['trades']}건(서로 다른 날짜 {b['distinct_days']}일), 평균 보유 {f(b['avg_bars'], 1)}봉, "
                  f"2021-23 평균 {f(b['mean_net_2021_2023_pct'], 3)}% ({b['trades_2021_2023']}건), "
                  f"2024-26 평균 {f(b['mean_net_2024_2026_pct'], 3)}% ({b['trades_2024_2026']}건). "
                  f"E1 귀무(MACD 하향 중 무작위 시점) p = {f(r['e1_null']['p_value'], 4)}, "
                  f"귀무 중앙값 {f(r['e1_null']['null_median_mean_net_pct'], 3)}%. "
                  f"판정: {'통과' if v and v['works'] else '기각'}", '',
                  '사후 점검(첫 실행 결과를 본 뒤 추가, 판정에 미포함, binance): '
                  f"중앙값 {f(r['post_hoc']['median_net_pct'], 3)}% (p {f(r['post_hoc']['median_p_value'], 4)}), "
                  f"상하위 1% 제외 평균 {f(r['post_hoc']['trimmed_1pct_mean_net_pct'], 3)}% (p {f(r['post_hoc']['trimmed_p_value'], 4)}), "
                  f"최고 거래 {f(r['post_hoc']['best_trade_pct'], 1)}% 제외 평균 {f(r['post_hoc']['mean_without_best_trade_pct'], 3)}%, "
                  f"상위 1/3/5일 제외 평균 {f(r['post_hoc'].get('mean_without_best_1_days_pct'), 3)}% / "
                  f"{f(r['post_hoc'].get('mean_without_best_3_days_pct'), 3)}% / {f(r['post_hoc'].get('mean_without_best_5_days_pct'), 3)}%. "
                  '연도별 평균: ' + ', '.join(f"{y} {f(v['mean_net_pct'], 2)}%({v['trades']})"
                                          for y, v in r['post_hoc']['by_year'].items()), '',
                  f"비교: MACD 기울기 전환만으로 진입(같은 청산, binance) {r['macd_turn_only_binance']['trades']:,}건, "
                  f"평균 {f(r['macd_turn_only_binance']['mean_net_pct'], 3)}%, 승률 {f(r['macd_turn_only_binance']['win_rate_pct'], 1)}%", '',
                  f"이벤트 분석(청산 무관, 방향 부호 반영 가격 변화, 비용 전): 확정 전 {PRE}봉 {f(r['event_study'][f'pre_{PRE}_bars_signed_pct'], 3)}%", '',
                  '| 보유 봉수 | 신호 후 평균 | 승률 | 무작위 평균 | p |', '|---:|---:|---:|---:|---:|']
            for h in HORIZONS:
                e = r['event_study'][f'h{h}']
                L.append(f"| {h} | {f(e['signed_pct'], 3)}% | {f(e['win_rate_pct'], 1)}% | {f(e['unconditional_signed_pct'], 3)}% | {f(e['p_value'], 4)} |")
            L += ['', '민감도(설명용, 판정에 미포함, binance 비용):', '',
                  '| 정의 | 거래 | 평균 순손익 | 승률 | PF | p |', '|---|---:|---:|---:|---:|---:|']
            for g, gr in sres['grid'].items():
                gb = gr['binance']
                L.append(f"| {g} | {gb.get('trades', 0)} | {f(gb.get('mean_net_pct'), 3)}% | {f(gb.get('win_rate_pct'), 1)}% | "
                         f"{f(gb.get('profit_factor'))} | {f(gr.get('e1_null', {}).get('p_value'), 4)} |")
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
