"""serialize 层 result_summary 与 composite_summary 输出结构测试。"""

from datetime import datetime, timezone

from fx.models import PeriodMetrics, ScanResult, SymbolMetrics
from fx.output.serialize import composite_summary, result_summary, symbol_summary
from fx.states import classify_composite_state


def _build_metrics(symbol="BTC/USDT:USDT", exchange="okx"):
    """构造一个 SymbolMetrics 让 classify_composite_state 能跑出有效 final_state。"""
    base = dict(open=100.0, high=101.0, low=99.0, close=100.0,
                amplitude_pct=1.0, atr_pct=2.0, remaining_energy_pct=0.5,
                amp_pct_rank=50.0, atr_pct_rank=50.0, pctB=0.5,
                bandwidth_pct=2.5, bandwidth_pct_rank=50.0,
                prev_close=100.0, change_pct=0.0, change_pct_rank=50.0)
    sm = SymbolMetrics(symbol=symbol, exchange=exchange,
                       mad21_pct=0.5, mad72_pct=1.0, mad21_pct_rank=50.0,
                       funding_rate=0.0001, funding_rate_pct_rank=50.0)
    sm.periods["1h"] = PeriodMetrics(timeframe="1h", **base)
    sm.periods["4h"] = PeriodMetrics(timeframe="4h", **base)
    sm.periods["1d"] = PeriodMetrics(timeframe="1d", **base)
    return sm


def test_symbol_summary_includes_all_periods():
    sm = _build_metrics()
    out = symbol_summary(sm)
    assert out["symbol"] == "BTC/USDT:USDT"
    assert out["exchange"] == "okx"
    assert set(out["periods"]) == {"1h", "4h", "1d"}
    assert out["periods"]["1d"]["change_pct"] == 0.0


def test_composite_summary_shape():
    sm = _build_metrics()
    c = classify_composite_state(sm)
    out = composite_summary(c)
    assert out["final_state"]
    assert out["main_tf"] == "4h"
    assert "anomaly_score" in out["scores"]
    assert "1d" in out["period_states"]
    assert out["state_version"]


def test_result_summary_aggregates_state_counts():
    sm = _build_metrics()
    result = ScanResult(as_of=datetime(2026, 6, 16, tzinfo=timezone.utc))
    result.metrics[sm.key] = sm
    result.composites[sm.key] = classify_composite_state(sm)
    out = result_summary(result)
    assert "metrics" in out and "composites" in out and "state_counts" in out
    # 10 个状态都在 counts 里（包含 INSUFFICIENT_DATA），未命中的为 0
    assert sum(out["state_counts"].values()) == 1
    assert out["state_order"][0] == "PANIC_DOWN"
