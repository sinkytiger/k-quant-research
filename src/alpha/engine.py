"""알파 평가 (docs/prereg/2026-12-03_alpha_factory.md "평가"·"단계 1~2").

- load(phase): 원자료를 한 번 읽고, 그 구간 **끝 날짜에서 자른 뒤** 재료를 만든다. 뒤 구간 값은 메모리에도 없다.
- evaluate(data, expr): IC(20일 선행 총수익, NW lag 40), 업종 중립 롱숏(비용 후), 롱온리 상위 20%(참고),
  이미 시험한 피처와의 순위상관(제출 조건 4 를 숫자로 확인: |ρ| ≥ 0.95 면 "그대로 낸 식"으로 본다).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache

import pandas as pd

from src import backtest as bt
from src.alpha import ops as aops
from src.alpha import prelim
from src.data import dart_fin, flows
from src.features import dividend as dv
from src.features import fundamental as fu
from src.features import library
from src.features.ic import cross_sectional_ic, daily_returns, forward_returns
from src.panel import load_panel, universe_mask
from src.stats import nw_tstat
from src.universe import kis_master, marketcap, membership

PERIODS = {"discovery": ("2016-06-01", "2021-12-30"), "validation": ("2022-01-03", "2025-09-29"),
           "holdout": ("2025-09-30", "2026-12-01")}
H, REBAL, MIN_NAMES, TOP = 20, 20, 30, 0.2
IC_T, MAX_CORR, DUP_RHO, MAX_SUBMIT = 2.0, 0.7, 0.95, 20
FLOWS = {"기관합계": "inst", "기타법인": "corp", "개인": "indiv", "외국인합계": "foreign"}


@lru_cache(maxsize=1)
def _raw() -> dict:
    """원자료(자르기 전). 여기서는 재료를 계산하지 않는다. 업종을 못 읽으면 멈춘다(기타로 채우지 않음)."""
    codes = membership.all_members()
    p = load_panel(codes, total_return=True)
    sector = pd.Series(kis_master.sectors())
    if sector.empty:
        raise RuntimeError("KIS 업종을 읽지 못했다")
    return {"price": p["price"], "tr": p["close"], "volume": p["volume"], "cap": marketcap.cap_panel(codes),
            "flows": {k: flows.flow_panel(codes, k) for k in FLOWS}, "fin": dart_fin.load_all(), "sector": sector,
            "prelim": prelim.table()}  # v2 재료: 잠정실적 공시 한 줄씩 (시점 규칙은 prelim.panels)


@dataclass
class Data:
    phase: str
    fields: dict
    tr: pd.DataFrame
    ok: pd.DataFrame
    sector: pd.Series
    known: dict
    _uew: pd.Series | None = field(default=None, repr=False)

    def window(self) -> pd.DatetimeIndex:
        s, e = PERIODS[self.phase]
        i = self.ok.index
        return i[(i >= s) & (i <= e)]

    def universe_ew(self) -> pd.Series:
        if self._uew is None:
            s, e = PERIODS[self.phase]
            ones = pd.DataFrame(1.0, index=self.ok.index, columns=self.ok.columns)
            self._uew = bt.run(self.tr, ones, self.ok, s, e, rebalance_every=REBAL, top_frac=1.0)["ret"]
        return self._uew


def load(phase: str, end: str | None = None) -> Data:
    """end 를 주면 그 날까지 자른다(페이퍼 추적처럼 등록 구간 밖에서 쓸 때). 아니면 구간 끝."""
    raw = _raw()
    days = raw["price"].dropna(how="all").index
    days = days[days <= pd.Timestamp(end or PERIODS[phase][1])]
    cols = raw["price"].columns

    def cut(df):
        return df.reindex(index=days, columns=cols)

    price, tr, volume, cap = cut(raw["price"]), cut(raw["tr"]), cut(raw["volume"]), cut(raw["cap"])
    ok = bt.eligible(price, universe_mask(price, volume))
    value = price * volume
    fp = {FLOWS[k]: cut(v) for k, v in raw["flows"].items()}
    f = fu.features(raw["fin"], cap)
    dy = dv.features(price)["dy_ttm"]
    fields = {"close": price, "ret": daily_returns(price).reindex(days), "volume": volume, "value": value, "cap": cap,
              "ep": f["ep"], "bp": f["bp"], "roe": f["roe"], "dy": dy,
              **{f"flow_{w}": flows.normalized_flow(v, value).reindex(days) for w, v in fp.items()},
              **prelim.fields(raw["prelim"], days, cap)}  # 아는 날이 구간 끝 뒤인 공시는 panels 에서 빠진다
    pf = library.price_features(price)
    known = {k: pf[k] for k in ("low_vol", "tail", "mom_12_1", "rev_1m", "rel_60", "trend_120")}
    known["size"] = library.size_feature(cap)
    known.update(library.flow_features(fp, value))  # flow_inst 등 20일 합 (기존 피처)
    known.update({"ep": f["ep"], "bp": f["bp"], "roe": f["roe"], "dy": dy,
                  "qv": fu.qv_from(f["bp"].where(ok), f["roe"].where(ok))})
    return Data(phase, fields, tr, ok, raw["sector"], known)


def ls_weights(score: pd.Series, ok: pd.Series, sector: pd.Series) -> pd.Series:
    """업종 중립·달러 중립 비중: 그날 유니버스 안 백분위 순위 − 업종 평균, |비중| 합 1 (롱 0.5·숏 0.5)."""
    r = score.where(ok).rank(pct=True).dropna()
    if r.empty:
        return pd.Series(dtype=float)
    dm = r - r.groupby(sector.reindex(r.index).fillna("기타")).transform("mean")
    s = dm.abs().sum()
    return dm / s if s > 0 else pd.Series(dtype=float)


def evaluate(data: Data, expr: str) -> tuple[dict, pd.Series]:
    """(지표, 롱숏 일별 수익). 값이 하나도 없으면 ValueError."""
    a = aops.evaluate(expr, data.fields, aops.Ops(data.ok, data.sector)).reindex_like(data.ok)
    s, e = PERIODS[data.phase]
    win = data.window()
    am = a.where(data.ok)
    if not am.loc[win].notna().any().any():
        raise ValueError("이 구간에 알파 값이 없다")
    fwd = forward_returns(data.tr, H).where(data.ok)
    icd = win[: max(0, len(win) - H)]  # 라벨이 구간 안에서 끝나는 날만
    ic = cross_sectional_ic(am.loc[icd], fwd.loc[icd], MIN_NAMES)
    ls = bt.run(data.tr, a, data.ok, s, e, rebalance_every=REBAL,
                weigher=lambda t: ls_weights(a.loc[t], data.ok.loc[t], data.sector))
    held = ls.index[ls["n_hold"] > 0]
    d = ls.index[ls.index > held[0]]
    lr = ls["ret"].loc[d]
    eq = (1 + lr).cumprod()
    lo = bt.run(data.tr, a, data.ok, s, e, rebalance_every=REBAL, top_frac=TOP)
    ex = bt.excess_test(lo["ret"].loc[d], data.universe_ew().loc[d])
    sd = win[::REBAL]
    rho = {k: float(cross_sectional_ic(am.loc[sd], v.where(data.ok).reindex(index=sd, columns=a.columns),
                                       MIN_NAMES).mean()) for k, v in data.known.items()}
    near = max(rho, key=lambda k: abs(rho[k]) if rho[k] == rho[k] else -1)
    m = {"ic_mean": float(ic.mean()), "ic_t": nw_tstat(ic, lags=2 * H), "ic_days": int(len(ic)),
         "ls_ann": float(lr.mean() * 252), "ls_sharpe": float(lr.mean() / lr.std() * math.sqrt(252)),
         "ls_total": float(eq.iloc[-1] - 1), "ls_mdd": float((eq / eq.cummax() - 1).min()),
         "ls_turnover_ann": float(ls["turnover"].loc[d].sum() / (len(d) / 252)),
         "lo_excess_ann": float(ex["excess_ann"]), "lo_excess_t": float(ex["excess_t"]),
         "coverage": float(am.loc[win].notna().sum().sum() / max(1, data.ok.loc[win].sum().sum())),
         "nearest_known": near, "known_rho": rho[near], "window": [f"{d[0]:%Y-%m-%d}", f"{d[-1]:%Y-%m-%d}"]}
    return m, lr


def submit_gates(m: dict, lr: pd.Series, prev: dict[str, pd.Series]) -> tuple[dict, dict]:
    """제출 조건 (발굴 구간). v3 에서 롱숏 샤프 ≥ 0.5 를 뺐다(2026-12-03_alpha_factory_v3.md). prev: 이미 제출한 알파의 발굴 구간 롱숏 일별 수익."""
    corr = {k: float(lr.corr(v)) for k, v in prev.items()}
    g = {"ic_t>=2.0": bool(m["ic_mean"] > 0 and m["ic_t"] >= IC_T),
         "corr<0.7": all(c < MAX_CORR for c in corr.values()),
         "not_known": bool(abs(m["known_rho"]) < DUP_RHO)}
    return g, corr


def validation_pass(m: dict) -> bool:
    return bool(m["ic_mean"] > 0 and m["ic_t"] >= IC_T and m["ls_total"] > 0)


def combo_score(data: Data, exprs: list[str]) -> pd.DataFrame:
    """단계 3 묶음 점수: 알파마다 그날 유니버스 안 백분위 순위 → 같은 비중 평균. 값이 없는 알파는 그 종목 평균에서 빠진다."""
    ops = aops.Ops(data.ok, data.sector)
    ranks = [aops.evaluate(e, data.fields, ops).reindex_like(data.ok).where(data.ok).rank(axis=1, pct=True) for e in exprs]
    return pd.concat(ranks).groupby(level=0).mean()


def combo_check(data: Data, score: pd.DataFrame) -> dict:
    """단계 3 홀드아웃 진행 조건: 묶음 상위 20% 롱온리 A(동일)·B(시총)가 같은 가중 유니버스 대비 누적 초과 > 0."""
    s, e = PERIODS[data.phase]
    ones = pd.DataFrame(1.0, index=data.ok.index, columns=data.ok.columns)
    out = {}
    for k, size in (("A", None), ("B", data.fields["cap"])):
        r = bt.run(data.tr, score, data.ok, s, e, rebalance_every=REBAL, top_frac=TOP, size=size)
        u = bt.run(data.tr, ones, data.ok, s, e, rebalance_every=REBAL, top_frac=1.0, size=size)["ret"]
        d = r.index[r.index > r.index[r["n_hold"] > 0][0]]
        cum, ucum = float((1 + r["ret"].loc[d]).prod() - 1), float((1 + u.loc[d]).prod() - 1)
        ex = bt.excess_test(r["ret"].loc[d], u.loc[d])
        out[k] = {"cum": cum, "universe_cum": ucum, "cum_excess": cum - ucum, "excess_ann": float(ex["excess_ann"]),
                  "excess_t": float(ex["excess_t"]), "go": cum > ucum, "window": [f"{d[0]:%Y-%m-%d}", f"{d[-1]:%Y-%m-%d}"]}
    return out
