"""scripts/kis_closes.py: 지정 종목의 한국투자증권 임시 시세 CSV (네트워크 없음)."""
import logging
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import kis_closes  # noqa: E402
from src import kis  # noqa: E402
from src.universe import krx_daily, price_source  # noqa: E402

LOG = logging.getLogger("test")
DAY = date(2026, 12, 15)


def _krx(code, name, mkt, close, shares=100):
    return {"BAS_DD": "20261214", "ISU_CD": code, "ISU_NM": name, "MKT_NM": mkt, "SECT_TP_NM": "",
            "TDD_CLSPRC": str(close), "CMPPREVDD_PRC": "0", "FLUC_RT": "0.00", "TDD_OPNPRC": str(close),
            "TDD_HGPRC": str(close), "TDD_LWPRC": str(close), "ACC_TRDVOL": "10", "ACC_TRDVAL": str(10 * close),
            "MKTCAP": str(close * shares), "LIST_SHRS": str(shares)}


def _bar(day, close, chg, vol=100, sign="2"):
    return {"stck_bsop_date": day, "stck_clpr": str(close), "prdy_vrss": str(chg), "prdy_vrss_sign": sign,
            "stck_oprc": str(close), "stck_hgpr": str(close), "stck_lwpr": str(close),
            "acml_vol": str(vol), "acml_tr_pbmn": str(vol * close)}


def _seed(tmp_data):
    krx_daily.write_rows(krx_daily.snap_path("stk", "2026-12-14"),
                         [_krx("005930", "삼성전자", "KOSPI", 100), _krx("000660", "SK하이닉스", "KOSPI", 200)])
    krx_daily.write_rows(krx_daily.snap_path("ksq", "2026-12-14"), [_krx("247540", "에코프로비엠", "KOSDAQ", 50)])


def _quiet(monkeypatch):
    monkeypatch.setattr(price_source, "KIS_BULK_INTERVAL", 0)
    monkeypatch.setattr(price_source.time, "sleep", lambda s: None)


def test_writes_only_requested_codes_with_provisional_column(tmp_data, monkeypatch, tmp_path):
    _seed(tmp_data)
    _quiet(monkeypatch)
    asked = []

    def day(code, bas):
        asked.append((code, bas))
        return _bar(bas, {"005930": 110, "247540": 45}[code], 10 if code == "005930" else 5,
                    sign="2" if code == "005930" else "5")
    monkeypatch.setattr(price_source, "kis_stock_day", day)
    out = tmp_path / "ecc" / "20261215.csv"
    assert kis_closes.run(DAY, ["5930", "247540", "005930"], out, LOG) == 0
    assert asked == [("005930", "20261215"), ("247540", "20261215")]
    rows = pd.read_csv(out, dtype=str, encoding="utf-8-sig", keep_default_na=False).to_dict("records")
    by = {r["ISU_CD"]: r for r in rows}
    assert set(by) == {"005930", "247540"}
    assert by["005930"]["TDD_CLSPRC"] == "110" and by["005930"]["MKT_NM"] == "KOSPI"
    assert by["247540"]["CMPPREVDD_PRC"] == "-5" and by["247540"]["MKT_NM"] == "KOSDAQ"
    assert by["247540"]["ISU_NM"] == "에코프로비엠"
    assert all(r[price_source.PROV_COL] == "kis" for r in rows)
    assert not list(out.parent.glob("*.tmp"))


def test_too_many_misses_writes_nothing(tmp_data, monkeypatch, tmp_path):
    _seed(tmp_data)
    _quiet(monkeypatch)
    monkeypatch.setattr(price_source, "kis_stock_day", lambda code, bas: None)
    out = tmp_path / "20261215.csv"
    assert kis_closes.run(DAY, ["005930", "000660", "247540"], out, LOG) == 1
    assert not out.exists()


def test_kis_error_is_a_failure(tmp_data, monkeypatch, tmp_path):
    _seed(tmp_data)
    _quiet(monkeypatch)

    def down(code, bas):
        raise kis.KisError("EGW00201")
    monkeypatch.setattr(price_source, "kis_stock_day", down)
    out = tmp_path / "x.csv"
    assert kis_closes.run(DAY, ["005930"], out, LOG) == 1
    assert not out.exists()


def test_codes_missing_from_kquant_snapshot(tmp_data, monkeypatch, tmp_path):
    _seed(tmp_data)
    _quiet(monkeypatch)
    monkeypatch.setattr(price_source, "kis_stock_day", lambda code, bas: _bar(bas, 100, 0))
    out = tmp_path / "x.csv"
    assert kis_closes.run(DAY, ["005930", "999999"], out, LOG) == 1      # 2종목 중 1개 모름: 2% 넘음
    assert not out.exists()


def test_refuses_today_future_and_weekend(tmp_data, monkeypatch, tmp_path):
    _seed(tmp_data)
    monkeypatch.setattr(price_source, "kis_stock_day", lambda code, bas: _bar(bas, 100, 0))
    out = tmp_path / "x.csv"
    assert kis_closes.run(date.today(), ["005930"], out, LOG) == 1
    assert kis_closes.run(date.today() + timedelta(days=1), ["005930"], out, LOG) == 1
    assert kis_closes.run(date(2026, 12, 12), ["005930"], out, LOG) == 1   # 토요일
    assert not out.exists()


def test_no_snapshot_before_day(tmp_data, monkeypatch, tmp_path):
    monkeypatch.setattr(price_source, "kis_stock_day", lambda code, bas: _bar(bas, 100, 0))
    out = tmp_path / "x.csv"
    assert kis_closes.run(DAY, ["005930"], out, LOG) == 1
    assert not out.exists()


def test_main_rejects_bad_day(tmp_data, tmp_path, monkeypatch):
    monkeypatch.setattr(kis_closes.cli, "setup", lambda name: LOG)     # 로그 파일을 만들지 않는다
    assert kis_closes.main(["--day", "2026-12-15", "--out", str(tmp_path / "x.csv"), "--codes", "005930"]) == 1
