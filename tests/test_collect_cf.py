"""collect_cf.py: 다시 받기(--update·--refetch)가 옛 값을 잃지 않고, 끊긴 뒤 이어서 받는다."""
import logging
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import collect_cf  # noqa: E402
from src.data import dart_cf as cf  # noqa: E402

LOG = logging.getLogger("test")


def _rows(corp, items):
    return pd.DataFrame([{"corp_code": corp, "stock_code": corp, "rcept_no": "r", "fs": "CFS", "item": k, "value": v}
                         for k, v in items], columns=cf.COLS)


def _none(corp):
    return _rows(corp, [("_none", float("nan"))])


def test_refresh_keeps_old_values_when_dart_returns_nothing(tmp_data, monkeypatch):
    cf.save(2025, "11011", pd.concat([_rows("A", [("ocf", 10)]), _rows("B", [("ocf", 20)])], ignore_index=True))
    monkeypatch.setattr(cf, "fetch_one", lambda c, s, y, r: _rows(c, [("ocf", 11)]) if c == "A" else _none(c))
    assert collect_cf.fill(LOG, 2025, "11011", [("A", "A"), ("B", "B")], refresh=True) == 0
    d = cf.load(2025, "11011")
    assert d.loc[d["corp_code"] == "A", "value"].tolist() == [11]  # 새로 받은 값
    assert d.loc[d["corp_code"] == "B", "value"].tolist() == [20]  # 빈 응답이라 옛 값을 남김


def test_keep_old_counts_empty_answers_apart_from_companies_not_asked():
    prev = pd.concat([_rows("A", [("ocf", 1)]), _rows("B", [("ocf", 2)]), _rows("C", [("ocf", 3)])], ignore_index=True)
    new = pd.concat([_rows("A", [("ocf", 5)]), _none("B")], ignore_index=True)  # C 는 지금 지수 밖이라 묻지 않음
    out, empty, outside = collect_cf.keep_old_when_none(new, prev, {"A", "B"})
    assert (empty, outside) == (1, 1)
    assert sorted(out.loc[out["item"] != "_none", "corp_code"]) == ["A", "B", "C"]


def test_dart_error_message_hides_the_key(monkeypatch):
    import pytest
    import requests
    monkeypatch.setenv("DART_API_KEY", "abc123secret")
    monkeypatch.setattr(collect_cf.f.time, "sleep", lambda s: None)

    def down(url, params, timeout):
        raise requests.ConnectionError(f"Max retries exceeded with url: /api/x.json?crtfc_key={params['crtfc_key']}&corp_code=1")
    monkeypatch.setattr(collect_cf.f.requests, "get", down)
    with pytest.raises(collect_cf.f.DartFinError) as e:
        collect_cf.f._get("x.json", {"corp_code": "1"})
    assert "abc123secret" not in str(e.value) and "***" in str(e.value)


def test_refresh_error_leaves_old_file(tmp_data, monkeypatch):
    cf.save(2025, "11011", _rows("A", [("ocf", 10)]))

    def boom(c, s, y, r):
        raise collect_cf.f.DartFinError("한도")
    monkeypatch.setattr(cf, "fetch_one", boom)
    assert collect_cf.fill(LOG, 2025, "11011", [("A", "A")], refresh=True) == 2
    assert cf.load(2025, "11011")["value"].tolist() == [10]


def test_refetch_skips_reports_done_with_same_rules(tmp_data, monkeypatch):
    calls = []
    monkeypatch.setattr(collect_cf, "fill", lambda log, y, r, tg, refresh: calls.append((y, r)) or (2 if (y, r) == (2017, "11011") else 0))
    sl = [(2016, "11011"), (2017, "11011"), (2018, "11011")]
    assert collect_cf.refetch(LOG, sl, []) == 2  # 2017 에서 멈춤
    calls.clear()
    monkeypatch.setattr(collect_cf, "fill", lambda log, y, r, tg, refresh: calls.append((y, r)) or 0)
    assert collect_cf.refetch(LOG, sl, []) == 0
    assert calls == [(2017, "11011"), (2018, "11011")]  # 2016 은 건너뜀
    monkeypatch.setattr(cf, "RULES", "다음 규칙")
    calls.clear()
    assert collect_cf.refetch(LOG, sl, []) == 0
    assert calls == sl  # 규칙이 바뀌면 처음부터
