"""홀드아웃 문지기: 잠금·--confirm·묶음 기록이 맞지 않으면 데이터를 읽기 전에 멈춘다. 기준선을 못 읽으면 멈춘다."""
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import alpha  # noqa: E402

SUB = {"n": 1, "expr": "rank(pe_age)", "passed": True}
COMBO = {"alphas": ["rank(pe_age)"], "long_only": {"A": {"go": True}, "B": {"go": False}}}


@pytest.fixture
def logs(tmp_path, monkeypatch):
    monkeypatch.setattr(alpha, "SUBMISSIONS", tmp_path / "submissions.jsonl")
    monkeypatch.setattr(alpha, "COMBO", tmp_path / "combo.jsonl")
    monkeypatch.setattr(alpha, "HOLDOUT", tmp_path / "holdout.json")
    monkeypatch.setattr(alpha.engine, "load", lambda phase: pytest.fail("데이터를 읽으면 안 된다"))
    (tmp_path / "submissions.jsonl").write_text(json.dumps(SUB) + "\n", encoding="utf-8")
    (tmp_path / "combo.jsonl").write_text(json.dumps(COMBO) + "\n", encoding="utf-8")
    return tmp_path


def test_needs_confirm(logs):
    assert alpha.cmd_holdout(confirm=False) == 1


def test_lock_blocks_second_run(logs):
    (logs / "holdout.json").write_text("{}", encoding="utf-8")
    assert alpha.cmd_holdout(confirm=True) == 1


def test_combo_must_match_current_passed(logs):
    (logs / "combo.jsonl").write_text(json.dumps({**COMBO, "alphas": ["rank(op_q)"]}) + "\n", encoding="utf-8")
    assert alpha.cmd_holdout(confirm=True) == 1


def test_no_go_strategy_stops(logs):
    no_go = {**COMBO, "long_only": {"A": {"go": False}, "B": {"go": False}}}
    (logs / "combo.jsonl").write_text(json.dumps(no_go) + "\n", encoding="utf-8")
    assert alpha.cmd_holdout(confirm=True) == 1


def test_kodex_missing_day_stops(monkeypatch):
    idx = pd.bdate_range("2026-01-01", periods=6)
    close = pd.DataFrame({"Close": [100.0, 101, 102, 103, 104, 105]}, index=idx)
    monkeypatch.setattr(alpha.prices, "load_bench", lambda name: close)
    assert alpha.kodex_cum(idx[1:]) == pytest.approx(105 / 100 - 1)
    with pytest.raises(RuntimeError):
        alpha.kodex_cum(idx[1:].append(pd.DatetimeIndex(["2026-01-12"])))
