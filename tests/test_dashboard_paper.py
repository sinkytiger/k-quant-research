"""대시보드 페이퍼 섹션: 신호 포트폴리오 목표 비중 요약과 사전 등록 비교 차이."""
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import build_dashboard as b  # noqa: E402


def _nav(rets, bench):
    idx = pd.to_datetime(["2026-12-04", "2026-12-07", "2026-12-08"])
    r = pd.Series(rets, idx)
    return pd.DataFrame({"nav": (1 + r).cumprod(), "ret": r, "cost": 0.0, "n_hold": 3, "bench_ret": bench}, idx)


def test_paper_section_targets_and_control_diffs(tmp_path, monkeypatch):
    sig = {"type": "signal", "alphas": ["cap"], "top_frac": 0.2, "rebalance_every": 20, "benchmark": "069500", "start": "2026-12-03"}
    defs = {"core": {"weights": {"069500": 1.0}, "benchmark": "069500", "start": "2026-12-03", "status": "paper"},
            "alpha_factory_v3_B": {**sig, "weighting": "cap", "status": "paper"},
            "alpha_factory_v3_B_ctrl_cap": {**sig, "weighting": "cap", "status": "control"},
            "alpha_factory_v3_B_sector": {**sig, "weighting": "cap_sector", "status": "control"}}
    (tmp_path / "paper").mkdir()
    (tmp_path / "paper" / "portfolios.json").write_text(json.dumps(defs), encoding="utf-8")
    out = tmp_path / "outputs" / "paper"
    out.mkdir(parents=True)
    kodex = [0.0, 0.01, -0.02]
    navs = {"alpha_factory_v3_B": _nav([-0.001, 0.02, 0.01], kodex),
            "alpha_factory_v3_B_ctrl_cap": _nav([-0.001, 0.01, 0.0], kodex),
            "alpha_factory_v3_B_sector": _nav([-0.001, 0.0, -0.01], kodex)}
    for n, df in navs.items():
        df.to_csv(out / f"nav_{n}.csv")
    pd.Series({"005930": 0.5, "000660": 0.3, "068270": 0.2}).to_frame("2026-12-03").to_csv(out / "target_alpha_factory_v3_B.csv")
    pd.Series({"005930": 0.6, "035420": 0.4}).to_frame("weight").to_csv(out / "target_alpha_factory_v3_B_sector.csv")  # 옛 형식
    monkeypatch.setattr(b.config, "ROOT", tmp_path)
    monkeypatch.setattr(b.config, "OUTPUTS", tmp_path / "outputs")
    monkeypatch.setattr(b.membership, "load_names", lambda: {"005930": "삼성전자"})

    s = b.paper_section()
    p = {x["name"]: x for x in s["portfolios"]}
    assert p["core"]["type"] == "weights" and p["core"]["target"] is None and p["core"]["days"] == 0
    t = p["alpha_factory_v3_B"]["target"]
    assert t["signal_date"] == "2026-12-03" and t["n"] == 3 and t["semis"] == pytest.approx(0.8)
    assert t["top"][0] == ["005930", "삼성전자", 0.5] and t["top"][1][1] == "000660"  # 이름 없으면 코드
    assert p["alpha_factory_v3_B_sector"]["target"]["signal_date"] is None
    assert p["alpha_factory_v3_B_ctrl_cap"]["target"] is None  # 파일 없음

    cum = {n: (1 + df["ret"]).prod() - 1 for n, df in navs.items()}
    k = (1 + pd.Series(kodex[1:])).prod() - 1  # 첫날 벤치 수익 0
    d = {(x["a"], x["b"]): x["cum_diff"] for x in s["diffs"]}
    assert d == pytest.approx({("alpha_factory_v3_B_ctrl_cap", "KODEX200"): cum["alpha_factory_v3_B_ctrl_cap"] - k,
                               ("alpha_factory_v3_B", "alpha_factory_v3_B_ctrl_cap"): cum["alpha_factory_v3_B"] - cum["alpha_factory_v3_B_ctrl_cap"],
                               ("alpha_factory_v3_B_sector", "KODEX200"): cum["alpha_factory_v3_B_sector"] - k,
                               ("alpha_factory_v3_B", "alpha_factory_v3_B_sector"): cum["alpha_factory_v3_B"] - cum["alpha_factory_v3_B_sector"]})
