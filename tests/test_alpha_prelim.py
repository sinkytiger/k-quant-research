"""잠정실적 재료의 시점 규칙 (docs/prereg/2026-12-03_alpha_factory_v2.md)."""
import numpy as np
import pandas as pd

from src.alpha import prelim


def _row(code, rcept_no, rcept_dt, cur_end, fs="연결", op=(10.0, 4.0), unit=1e8):
    r = {"stock_code": code, "rcept_no": rcept_no, "rcept_dt": pd.Timestamp(rcept_dt), "fs": fs,
         "cur_end": pd.Timestamp(cur_end), "unit_won": unit}
    for i in prelim.ITEMS:
        r[f"cur_{i}"], r[f"yoy_{i}"] = op
    return r


def _panels(rows, n=320):
    days = pd.bdate_range("2020-01-01", periods=n)
    return days, prelim.panels(pd.DataFrame(rows, columns=prelim.COLS), days, ["A", "B"])


def test_known_next_trading_day_and_unit():
    days, p = _panels([_row("A", "1", "2020-01-06", "2019-12-31")])
    s = p["cur_op"]["A"]
    assert np.isnan(s.loc["2020-01-06"]) and s.loc["2020-01-07"] == 10.0 * 1e8
    assert p["age"]["A"].loc["2020-01-07"] == 0 and p["age"]["A"].loc["2020-01-10"] == 3
    assert p["cur_op"]["B"].isna().all()


def test_correction_applies_only_from_its_known_day():
    days, p = _panels([_row("A", "1", "2020-01-06", "2019-12-31", op=(10.0, 4.0)),
                       _row("A", "2", "2020-02-03", "2019-12-31", op=(12.0, 4.0))])
    s = p["cur_op"]["A"] / 1e8
    assert s.loc["2020-02-03"] == 10.0 and s.loc["2020-02-04"] == 12.0


def test_newer_quarter_wins_over_later_correction_of_older_quarter():
    days, p = _panels([_row("A", "1", "2020-01-06", "2019-12-31", op=(10.0, 4.0)),
                       _row("A", "2", "2020-04-06", "2020-03-31", op=(20.0, 4.0)),
                       _row("A", "3", "2020-04-20", "2019-12-31", op=(11.0, 4.0))])  # 옛 분기 정정
    assert (p["cur_op"]["A"] / 1e8).loc["2020-04-21"] == 20.0


def test_consolidated_preferred_for_same_quarter():
    days, p = _panels([_row("A", "1", "2020-01-06", "2019-12-31", fs="연결", op=(10.0, 4.0)),
                       _row("A", "2", "2020-01-08", "2019-12-31", fs="별도", op=(7.0, 4.0))])
    assert (p["cur_op"]["A"] / 1e8).loc["2020-01-10"] == 10.0


def test_stale_after_200_days():
    days, p = _panels([_row("A", "1", "2020-01-06", "2019-12-31")])
    s = p["cur_op"]["A"]
    assert s.loc["2020-07-17"] == 10.0 * 1e8  # 199일
    assert np.isnan(s.loc["2020-07-20"])  # 202일


def test_fields_scale_by_cap():
    days = pd.bdate_range("2020-01-01", periods=30)
    tbl = pd.DataFrame([_row("A", "1", "2020-01-06", "2019-12-31", op=(10.0, 4.0), unit=1.0)], columns=prelim.COLS)
    cap = pd.DataFrame(100.0, index=days, columns=["A"])
    f = prelim.fields(tbl, days, cap)
    assert f["sur_op"]["A"].loc["2020-01-07"] == (10 - 4) / 100 and f["op_q"]["A"].loc["2020-01-07"] == 0.1
