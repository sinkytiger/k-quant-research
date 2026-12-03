"""페이퍼 트래킹: NAV 계산, 월초 재조정, 게이트."""
import pandas as pd
import pytest

from src import paper
from src.backtest import CostModel

ZERO = CostModel(0, 0)


def test_single_asset_nav_is_price_ratio_minus_buy_cost():
    idx = pd.bdate_range("2026-09-28", periods=6)
    px = pd.Series([100, 101, 103, 102, 104, 110], index=idx, dtype=float)
    out = paper.nav({"X": 1.0}, "2026-09-28", {"X": px}, {"X": CostModel(buy=0.001, sell=0.001)})
    assert out.index[0] == idx[1]  # 시작일 다음 거래일 종가에 매수
    assert out["nav"].iloc[-1] == pytest.approx((110 / 101) * (1 - 0.001))


def test_monthly_rebalance_back_to_target():
    idx = pd.bdate_range("2026-01-28", "2026-02-05")
    a = pd.Series(100.0, index=idx)
    b = pd.Series(100.0, index=idx)
    b.loc["2026-01-30":] = 200.0  # 1월 말 B 두 배 → 비중 1/3 : 2/3
    out = paper.nav({"A": 0.5, "B": 0.5}, "2026-01-27", {"A": a, "B": b}, {"A": ZERO, "B": ZERO})
    assert out["nav"].loc["2026-01-30"] == pytest.approx(1.5)
    b.loc["2026-02-03":] = 400.0  # 2월 첫 거래일(2/2) 재조정 후 B 두 배 → 절반만 두 배
    out = paper.nav({"A": 0.5, "B": 0.5}, "2026-01-27", {"A": a, "B": b}, {"A": ZERO, "B": ZERO})
    assert out["nav"].loc["2026-02-03"] == pytest.approx(1.5 * 1.5)


def test_gate_counts_only_completed_months_and_requires_all_checks():
    idx = pd.bdate_range("2026-01-02", "2026-08-10")
    port = pd.DataFrame({"ret": 0.001}, index=idx)
    bench = pd.Series(0.0, index=idx)
    g = paper.gate(port, bench)
    assert g["months_complete"] == 7  # 1~7월 완료, 8월은 진행 중
    assert g["checks"]["months>=6"] and g["checks"]["cum>bench"]
    short = paper.gate(port.loc[:"2026-03-15"], bench)
    assert short["months_complete"] == 2 and not short["pass"]


def test_signal_nav_matches_backtest_engine_from_first_buy():
    import numpy as np

    from src import backtest as bt
    from src.alpha import engine

    rng = np.random.default_rng(3)
    idx = pd.bdate_range("2026-01-01", periods=80)
    cols = [f"S{i}" for i in range(10)]
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, 0.01, (80, 10)), axis=0)), idx, cols)
    cap = close * 1e9
    ok = pd.DataFrame(True, idx, cols)
    data = engine.Data("paper", {"close": close, "cap": cap}, close, ok, pd.Series("G", index=cols), {})
    spec = {"alphas": ["close"], "top_frac": 0.2, "weighting": "cap", "rebalance_every": 20, "start": "2026-01-15"}
    port, target = paper.signal_nav(spec, data)
    assert port.index[0] == idx[idx >= "2026-01-15"][1]  # 시작일이 첫 신호일, 다음 거래일 종가에 매수
    ref = bt.run(close, engine.combo_score(data, ["close"]), ok, "2026-01-15", idx[-1], rebalance_every=20,
                 top_frac=0.2, size=cap)
    assert port["ret"].to_numpy() == pytest.approx(ref["ret"].loc[port.index[0]:].to_numpy())
    assert port["nav"].iloc[-1] == pytest.approx((1 + port["ret"]).prod())
    assert target.sum() == pytest.approx(1.0) and len(target) == 2
    none, _ = paper.signal_nav({**spec, "start": "2026-12-01"}, data)
    assert none.empty
