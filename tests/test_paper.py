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


def test_sector_matched_keeps_universe_sector_weights():
    cap = pd.Series({"A": 60.0, "B": 20.0, "C": 20.0, "D": 50.0, "E": 30.0, "F": 20.0, "X": 900.0})
    sector = pd.Series({"A": "G1", "B": "G1", "C": "G1", "D": "G2", "E": "G2", "F": "G2", "X": "G1"})
    ok = pd.Series(True, index=cap.index).mask(cap.index == "X", False)  # 유니버스 밖 종목은 업종 비중에도 안 들어간다
    w = paper.sector_matched(pd.Series({"A": 6, "B": 5, "D": 4, "C": 3, "E": 2, "F": 1, "X": 9}), ok, cap, sector, 0.34)
    assert w.to_dict() == pytest.approx({"A": 0.375, "B": 0.125, "D": 0.5})  # G1 은 A·B 시총가중, G2 는 D
    w = paper.sector_matched(pd.Series({"A": 6, "B": 5, "C": 4, "D": 3, "E": 2, "F": 1}), ok, cap, sector, 0.34)
    assert w.to_dict() == pytest.approx({"A": 0.3, "B": 0.1, "C": 0.1, "D": 0.25, "E": 0.15, "F": 0.1})  # G2 고른 것 없음 → 업종 전체


def test_signal_nav_cap_sector_and_bad_weighting():
    import numpy as np

    from src.alpha import engine

    rng = np.random.default_rng(5)
    idx = pd.bdate_range("2026-01-01", periods=40)
    cols = [f"S{i}" for i in range(10)]
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, 0.01, (40, 10)), axis=0)), idx, cols)
    ok = pd.DataFrame(True, idx, cols)
    sector = pd.Series(["G1"] * 5 + ["G2"] * 5, index=cols)
    data = engine.Data("paper", {"close": close, "cap": close * 1e9}, close, ok, sector, {})
    spec = {"alphas": ["close"], "top_frac": 0.2, "weighting": "cap_sector", "rebalance_every": 20, "start": "2026-01-05"}
    port, target = paper.signal_nav(spec, data)
    assert len(port) and target.sum() == pytest.approx(1.0)
    by = target.groupby(sector).sum()
    last = pd.Timestamp(target.name)
    u = (close * 1e9).loc[last]
    assert by.to_dict() == pytest.approx((u.groupby(sector).sum() / u.sum()).to_dict())
    with pytest.raises(ValueError):
        paper.signal_nav({**spec, "weighting": "cpa"}, data)


def test_capped_redistributes_until_no_name_over_cap():
    w = paper.capped(pd.Series({"A": 0.5, "B": 0.3, "C": 0.1, "D": 0.1}), 0.3)
    assert w.to_dict() == pytest.approx({"A": 0.3, "B": 0.3, "C": 0.2, "D": 0.2})  # B 는 첫 재분배 뒤 0.42 → 다시 상한
    assert paper.capped(pd.Series({"A": 3.0, "B": 1.0, "C": 1.0}), 0.3).to_dict() == pytest.approx({"A": 1 / 3, "B": 1 / 3, "C": 1 / 3})
    assert paper.capped(pd.Series(dtype=float), 0.1).empty


def test_signal_nav_cap_max_and_gate_threshold():
    import numpy as np

    from src.alpha import engine

    rng = np.random.default_rng(7)
    idx = pd.bdate_range("2026-01-01", periods=40)
    cols = [f"S{i}" for i in range(50)]
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, 0.01, (40, 50)), axis=0)), idx, cols)
    cap = close * np.r_[[50.0, 30.0], np.ones(48)] * 1e9  # 두 종목이 시총 대부분
    data = engine.Data("paper", {"close": close, "cap": cap}, close, pd.DataFrame(True, idx, cols), pd.Series("G", index=cols), {})
    spec = {"alphas": ["cap"], "top_frac": 0.2, "weighting": "cap_max", "max_weight": 0.1, "rebalance_every": 20, "start": "2026-01-05"}
    port, target = paper.signal_nav(spec, data)
    assert len(port) and len(target) == 10 and target.sum() == pytest.approx(1.0)
    assert target.max() == pytest.approx(0.1)
    g = paper.gate(port, port["ret"] * 0, 2.24)
    assert "excess_t>=2.24" in g["checks"]
