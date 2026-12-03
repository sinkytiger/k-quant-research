"""알파 공장: 연산자 인과성(미래를 안 봄), 식 문법 제한, 업종 중립 롱숏 (docs/prereg/2026-12-03_alpha_factory.md)."""
import numpy as np
import pandas as pd
import pytest

from src import backtest as bt
from src.alpha import ops as aops
from src.alpha.engine import ls_weights


def _data(n=300, k=24, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2020-01-01", periods=n)
    cols = [f"S{i:02d}" for i in range(k)]
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, 0.01, (n, k)), axis=0)), idx, cols)
    vol = pd.DataFrame(rng.integers(1_000, 5_000, (n, k)).astype(float), idx, cols)
    flow = pd.DataFrame(rng.normal(0, 1, (n, k)), idx, cols)
    fields = {"close": close, "ret": close.pct_change(), "volume": vol, "flow_foreign": flow}
    uni = pd.DataFrame(rng.random((n, k)) > 0.1, idx, cols)
    sector = pd.Series([f"G{i % 4}" for i in range(k)], index=cols)
    return fields, uni, sector


EXPRS = ["rank(ts_mean(ret, 20))", "zscore(ts_sum(flow_foreign, 5))", "group_neutralize(ts_std(ret, 60), sector)",
         "group_rank(ts_min(ret, 10), sector)", "ts_max(close, 120) / close", "ts_rank(volume, 20)",
         "ts_delta(close, 5) * sign(ret)", "delay(log(close), 10)", "decay_linear(ret, 20)",
         "ts_corr(ret, flow_foreign, 60)", "abs(ret) - ts_mean(abs(ret), 250)", "-rank(close)"]


@pytest.mark.parametrize("expr", EXPRS)
def test_ops_are_causal(expr):
    """t 까지 자른 데이터로 계산한 값 = 전체 데이터로 계산한 값의 t 까지 (뒤 값을 읽지 않는다)."""
    fields, uni, sector = _data()
    full = aops.evaluate(expr, fields, aops.Ops(uni, sector))
    cut = 270
    short = aops.evaluate(expr, {k: v.iloc[:cut] for k, v in fields.items()}, aops.Ops(uni.iloc[:cut], sector))
    pd.testing.assert_frame_equal(short, full.iloc[:cut])
    assert full.iloc[:cut].notna().any().any()


@pytest.mark.parametrize("bad", ["ts_mean(ret, 21)", "ret + 1", "rank(ret, 5)", "close.shift(-1)", "__import__('os')",
                                 "ts_mean(ret, d=20)", "group_rank(ret, close)", "sector", "rank", "unknown_field",
                                 "ret ** 2", "ts_mean(5, 5)", "ret if ret else close", "[ret]", "ts_mean(ret, 20.0)"])
def test_parse_rejects(bad):
    fields, _, _ = _data(n=10)
    with pytest.raises((ValueError, SyntaxError)):
        aops.parse(bad, fields)


def test_canonical_ignores_spacing():
    fields, _, _ = _data(n=10)
    assert aops.canonical("rank( ts_mean(ret,20) )", fields) == aops.canonical("rank(ts_mean(ret, 20))", fields)


def test_cross_section_only_inside_universe_and_sector_demeaned():
    fields, uni, sector = _data()
    o = aops.Ops(uni, sector)
    r = o.rank(fields["close"])
    assert r.where(~uni).isna().all().all() and r.max().max() <= 1
    g = o.group_neutralize(fields["close"], sector)
    sums = g.T.groupby(sector).sum().T  # 업종마다 평균을 뺐으니 합 0
    assert np.allclose(sums.to_numpy(), 0, atol=1e-8)


def test_decay_linear_weights_recent_more():
    idx = pd.bdate_range("2020-01-01", periods=10)
    x = pd.DataFrame({"A": np.arange(10.0)}, index=idx)
    o = aops.Ops(pd.DataFrame(True, idx, ["A"]), pd.Series({"A": "G"}))
    # t − Σk(5−k)/15 = t − 20/15
    assert o.decay_linear(x, 5)["A"].iloc[-1] == pytest.approx(9 - 20 / 15)


def test_ls_weights_dollar_and_sector_neutral():
    _, uni, sector = _data()
    score = pd.Series(np.arange(24.0), index=sector.index)
    w = ls_weights(score, uni.iloc[0], sector)
    assert w.abs().sum() == pytest.approx(1) and w.sum() == pytest.approx(0, abs=1e-12)
    assert np.allclose(w.groupby(sector.reindex(w.index)).sum(), 0, atol=1e-12)


def test_long_short_run_is_market_neutral_and_costed():
    fields, uni, sector = _data(n=60)
    close = pd.DataFrame(np.outer(np.linspace(100, 130, 60), np.ones(24)), fields["close"].index, fields["close"].columns)
    score = fields["flow_foreign"]
    ok = pd.DataFrame(True, close.index, close.columns)
    out = bt.run(close, score, ok, close.index[0], close.index[-1], rebalance_every=20,
                 weigher=lambda t: ls_weights(score.loc[t], ok.loc[t], sector))
    trade = out.index[out["turnover"] > 0][0]
    assert out.loc[trade, "cost"] == pytest.approx(0.5 * 0.00065 + 0.5 * 0.00265)  # 롱 0.5 매수 + 숏 0.5 매도
    assert out.loc[out.index > trade, "gross"].abs().max() < 1e-12  # 모두 같이 오르면 손익 0


def test_combo_score_is_mean_of_universe_ranks_skipping_missing():
    from src.alpha import engine
    fields, uni, sector = _data()
    fields["half"] = -fields["close"].copy()
    fields["half"].iloc[:, 1::2] = np.nan  # 홀수 종목은 이 알파 값이 없다
    data = engine.Data("validation", fields, fields["close"], uni, sector, {})
    c = engine.combo_score(data, ["close", "half"])
    r1 = fields["close"].where(uni).rank(axis=1, pct=True)
    r2 = fields["half"].where(uni).rank(axis=1, pct=True)
    exp = (r1.fillna(0) + r2.fillna(0)) / (r1.notna().astype(int) + r2.notna().astype(int))
    assert np.allclose(c.to_numpy(), exp.to_numpy(), equal_nan=True)
    assert c.where(~uni).isna().all().all()
