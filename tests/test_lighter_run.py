"""The Lighter candles reproduce the live XRP short of 2026-12-28."""
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

import bb_squeeze_combined_v6e_dynamic as frozen  # noqa: E402
from data_io import records                       # noqa: E402

BAR = 1798416000000                               # 2026-12-28 00:00Z, entry at 04:00


def last_row(rows):
    d = pd.DataFrame([r[:6] for r in rows], columns=['time', 'open', 'high', 'low', 'close', 'volume'])
    d = d.apply(pd.to_numeric).sort_values('time')
    d = d[d.time <= BAR].tail(599).reset_index(drop=True)
    d['timestamp'] = pd.to_datetime(d.time, unit='ms', utc=True)
    return frozen.prepare_symbol_data(d, False, True).iloc[-1]


def test_signal_exists_on_lighter_candles_only():
    lighter = last_row(json.loads((ROOT / 'data/lighter/XRPUSDT_4h.json').read_text()))
    binance = last_row(records(ROOT / 'data/raw', 'XRPUSDT', '4h'))
    assert bool(lighter.short_signal) and not bool(binance.short_signal)
    live_r = .0132747                             # 1R implied by the live 2R take-profit
    assert lighter.s_atr == pytest.approx(live_r, abs=2e-6)
    assert binance.s_atr != pytest.approx(live_r, abs=1e-4)
