"""시세 출처 바꾸기: 공공데이터포털(확정) + 한국투자증권(임시) → KRX 열 이름 스냅샷 (네트워크 없음)."""
import json
import logging
from datetime import date

import pandas as pd
import pytest

from src import data_go_kr, kis, krx_api
from src.universe import krx_daily, price_source, provisional

LOG = logging.getLogger("test")


def _stock(day, code, close, chg, mkt="KOSPI", vol=100, shares=10, name="X", open_=None):
    open_ = close if open_ is None else open_
    return {"basDt": day, "srtnCd": code, "isinCd": "KR" + code, "itmsNm": name, "mrktCtg": mkt,
            "clpr": str(close), "vs": str(chg), "fltRt": "%.2f" % (chg / (close - chg) * 100),
            "mkp": str(open_), "hipr": str(max(open_, close)), "lopr": str(min(open_, close)),
            "trqu": str(vol), "trPrc": str(vol * close), "lstgStCnt": str(shares), "mrktTotAmt": str(close * shares)}


def _index(day, name, close, csf="KOSPI시리즈"):
    return {"basDt": day, "idxNm": name, "idxCsf": csf, "clpr": str(close), "vs": "1.5", "fltRt": ".06",
            "mkp": "100", "hipr": "110", "lopr": "90", "trqu": "999", "trPrc": "888", "lstgMrktTotAmt": "777"}


@pytest.fixture
def dgk_env(tmp_data, monkeypatch):
    monkeypatch.setenv("KQ_PRICE_SOURCE", "datagokr")
    monkeypatch.setenv("DATA_GO_KR_KEY", "secret-key/with+chars==")
    monkeypatch.setattr(data_go_kr, "MIN_INTERVAL", 0)
    monkeypatch.setattr(data_go_kr.time, "sleep", lambda s: None)
    price_source._dgk_cache.clear()
    yield tmp_data
    price_source._dgk_cache.clear()


def _serve(monkeypatch, by_day):
    """by_day: {(kind, YYYYMMDD): [items]} → data_go_kr.fetch 대신."""
    calls = []

    def fake(kind, bas_dd, retries=3):
        calls.append((kind, bas_dd))
        return list(by_day.get((kind, bas_dd), []))
    monkeypatch.setattr(data_go_kr, "fetch", fake)
    return calls


# ---------------- 출처 고르기 ----------------
def test_official_source_env_and_switch_date(monkeypatch):
    monkeypatch.setenv("KQ_PRICE_SOURCE", "DataGoKr")
    assert price_source.official() == "datagokr"
    monkeypatch.setenv("KQ_PRICE_SOURCE", "")

    class D(date):
        @classmethod
        def today(cls):
            return cls(2027, 1, 22)
    monkeypatch.setattr(price_source, "date", D)
    assert price_source.official() == "datagokr"
    D.today = classmethod(lambda cls: cls(2027, 1, 21))
    assert price_source.official() == "krx"


# ---------------- KRX 열 이름으로 바꾸기 ----------------
def test_stock_rows_keep_market_and_krx_columns():
    items = [_stock("20261211", "005930", 100, 2), _stock("20261211", "247540", 50, -1, mkt="KOSDAQ"),
             _stock("20261211", "123456", 10, 0, mkt="KONEX")]
    k = price_source.stock_rows(items, "KOSPI")
    assert [r["ISU_CD"] for r in k] == ["005930"]
    assert k[0]["MKT_NM"] == "KOSPI" and k[0]["TDD_CLSPRC"] == "100" and k[0]["CMPPREVDD_PRC"] == "2"
    assert set(k[0]) >= set(krx_daily.NUM) | {"BAS_DD", "ISU_CD", "ISU_NM", "MKT_NM", "FLUC_RT"}
    assert [r["ISU_CD"] for r in price_source.stock_rows(items, "KOSDAQ")] == ["247540"]


@pytest.mark.parametrize("raw,want", [(".82", "0.82"), ("-.5", "-0.50"), ("-0", "0.00"), ("12.345", "12.35"),
                                      ("", ""), ("-", ""), ("abc", "")])
def test_rate_is_formatted_like_krx(raw, want):
    assert price_source._rate(raw) == want


def test_converted_rows_adjust_a_split_like_krx_rows():
    """기준가 조정(분할) 날: 공공 대비(vs)도 KRX 처럼 조정 기준가 대비라서 adjust() 가 그대로 계수를 낸다."""
    items = [_stock("20261209", "000001", 1000, 0), _stock("20261210", "000001", 210, 10)]  # 1:5 분할, 기준가 200
    raw = pd.DataFrame(price_source.stock_rows(items, "KOSPI"))
    adj = krx_daily.adjust(krx_daily.tidy_stock(raw))
    assert adj["Close"].iloc[0] == pytest.approx(200.0)
    assert adj["Close"].iloc[1] == pytest.approx(210.0)


def test_index_rows_split_by_class_and_add_foreign_row():
    items = [_index("20261211", "코스피", 2500.5), _index("20261211", "코스피 200", 330.1),
             _index("20261211", "코스닥", 800.0, csf="KOSDAQ시리즈"), _index("20261211", "건설", 70, csf="KOSDAQ시리즈"),
             _index("20261211", "건설", 90), _index("20261211", "KRX 300", 1700, csf="KRX시리즈")]
    k = price_source.index_rows(items, "idx_kospi")
    names = [r["IDX_NM"] for r in k]
    assert names == ["코스피", "코스피 (외국주포함)", "코스피 200", "건설"]
    assert k[0]["CLSPRC_IDX"] == "2500.5" and k[0]["ACC_TRDVOL"] == "999" and k[0]["MKTCAP"] == "777"
    assert k[1]["CLSPRC_IDX"] == "" and k[1]["ACC_TRDVOL"] == "999"
    assert [r["IDX_NM"] for r in price_source.index_rows(items, "idx_kosdaq")] == ["코스닥", "코스닥 (외국주포함)", "건설"]
    assert next(r for r in price_source.index_rows(items, "idx_kosdaq") if r["IDX_NM"] == "건설")["CLSPRC_IDX"] == "70"


def test_etf_rows_carry_nav_and_net_assets():
    x = {"basDt": "20261211", "srtnCd": "069500", "itmsNm": "KODEX 200", "clpr": "50000", "vs": "100", "fltRt": ".2",
         "nav": "50010.5", "mkp": "49900", "hipr": "50100", "lopr": "49800", "trqu": "10", "trPrc": "500000",
         "mrktTotAmt": "9", "nPptTotAmt": "8", "stLstgCnt": "7", "bssIdxIdxNm": "코스피 200", "bssIdxClpr": "330.1"}
    r = price_source.etf_rows([x])[0]
    assert (r["ISU_CD"], r["NAV"], r["INVSTASST_NETASST_TOTAMT"], r["OBJ_STKPRC_IDX"], r["FLUC_RT"]) == \
        ("069500", "50010.5", "8", "330.1", "0.20")
    assert krx_daily.has_prices("etf", [r])


# ---------------- 공공데이터포털 클라이언트 ----------------
def _resp(total, items, code="00"):
    return json.dumps({"response": {"header": {"resultCode": code, "resultMsg": "OK"},
                                    "body": {"totalCount": total, "items": {"item": items}}}})


def test_fetch_pages_until_total(dgk_env, monkeypatch):
    monkeypatch.setattr(data_go_kr, "ROWS", 2)
    pages = {1: [{"a": 1}, {"a": 2}], 2: [{"a": 3}, {"a": 4}], 3: {"a": 5}}  # 마지막 쪽은 한 줄이면 dict 로 온다
    monkeypatch.setattr(data_go_kr, "_get", lambda url, p: (200, _resp(5, pages[p["pageNo"]])))
    assert [x["a"] for x in data_go_kr.fetch("stock", "20261211")] == [1, 2, 3, 4, 5]
    assert data_go_kr.used_today() == 3


def test_fetch_stops_when_rows_short(dgk_env, monkeypatch):
    monkeypatch.setattr(data_go_kr, "ROWS", 2)
    pages = {1: [{"a": 1}, {"a": 2}], 2: []}
    monkeypatch.setattr(data_go_kr, "_get", lambda url, p: (200, _resp(5, pages[p["pageNo"]])))
    with pytest.raises(data_go_kr.DgkError, match="5줄인데 2줄"):
        data_go_kr.fetch("stock", "20261211")


def test_fetch_empty_day_is_empty_list(dgk_env, monkeypatch):
    monkeypatch.setattr(data_go_kr, "_get", lambda url, p: (200, _resp(0, "")))
    assert data_go_kr.fetch("etf", "20261212") == []


def test_gateway_key_error_is_fatal_and_hides_key(dgk_env, monkeypatch):
    key = "secret-key/with+chars=="
    body = json.dumps({"OpenAPI_ServiceResponse": {"cmmMsgHeader": {
        "errMsg": "SERVICE ERROR " + key, "returnAuthMsg": "SERVICE_KEY_IS_NOT_REGISTERED_ERROR",
        "returnReasonCode": "30"}}})
    monkeypatch.setattr(data_go_kr, "_get", lambda url, p: (200, body))
    with pytest.raises(data_go_kr.AuthError) as e:
        data_go_kr.fetch("stock", "20261211")
    assert key not in str(e.value) and e.value.fatal
    assert isinstance(e.value, krx_api.KrxApiError)  # collect_snapshots 가 같은 자리에서 잡는다


def test_xml_gateway_error_is_still_recognised(dgk_env, monkeypatch):
    body = ("<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
            "<returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg>"
            "<returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>")
    monkeypatch.setattr(data_go_kr, "_get", lambda url, p: (403, body))
    with pytest.raises(data_go_kr.AuthError):
        data_go_kr.fetch("stock", "20261211")


def test_corrupt_quota_counter_does_not_stop_the_run(dgk_env, monkeypatch):
    data_go_kr._quota_path().parent.mkdir(parents=True, exist_ok=True)
    data_go_kr._quota_path().write_text("{half", encoding="utf-8")
    assert data_go_kr.used_today() == 0
    monkeypatch.setattr(data_go_kr, "_get", lambda url, p: (200, _resp(0, "")))
    assert data_go_kr.fetch("stock", "20261211") == []
    assert data_go_kr.used_today() == 1


def test_portal_quota_error_is_quota(dgk_env, monkeypatch):
    body = json.dumps({"OpenAPI_ServiceResponse": {"cmmMsgHeader": {
        "errMsg": "SERVICE ERROR", "returnAuthMsg": "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR",
        "returnReasonCode": "22"}}})
    monkeypatch.setattr(data_go_kr, "_get", lambda url, p: (200, body))
    with pytest.raises(krx_api.QuotaExceeded):
        data_go_kr.fetch("stock", "20261211")


def test_bad_result_code_retries_then_raises(dgk_env, monkeypatch):
    n = []

    def get(url, p):
        n.append(1)
        return 200, _resp(0, "", code="99")
    monkeypatch.setattr(data_go_kr, "_get", get)
    with pytest.raises(data_go_kr.DgkError, match="99"):
        data_go_kr.fetch("stock", "20261211")
    assert len(n) == 3


def test_non_json_and_connection_error_hide_key(dgk_env, monkeypatch):
    key = "secret-key/with+chars=="
    monkeypatch.setattr(data_go_kr, "_get", lambda url, p: (500, "<html>" + key + "</html>"))
    with pytest.raises(data_go_kr.DgkError) as e:
        data_go_kr.fetch("stock", "20261211")
    assert key not in str(e.value)

    def boom(url, p):
        raise data_go_kr.requests.ConnectionError(f"{url}?serviceKey={data_go_kr.quote(key, safe='')}")
    monkeypatch.setattr(data_go_kr, "_get", boom)
    with pytest.raises(data_go_kr.DgkError) as e:
        data_go_kr.fetch("stock", "20261211")
    assert key not in str(e.value) and data_go_kr.quote(key, safe="") not in str(e.value)


def test_missing_key_is_fatal(tmp_data, monkeypatch):
    monkeypatch.delenv("DATA_GO_KR_KEY", raising=False)
    with pytest.raises(data_go_kr.AuthError):
        data_go_kr.fetch("stock", "20261211")


def test_encoded_key_is_decoded(monkeypatch):
    monkeypatch.setenv("DATA_GO_KR_KEY", "ab%2Bcd%3D%3D")
    assert data_go_kr._key() == "ab+cd=="


def test_daily_budget_stops(dgk_env, monkeypatch):
    monkeypatch.setattr(data_go_kr, "DAILY_BUDGET", 0)
    with pytest.raises(krx_api.QuotaExceeded):
        data_go_kr.fetch("stock", "20261211")


# ---------------- 수집 (collect_day) ----------------
def test_collect_day_saves_converted_rows_once_per_market(dgk_env, monkeypatch):
    calls = _serve(monkeypatch, {("stock", "20261211"): [_stock("20261211", "005930", 100, 2),
                                                         _stock("20261211", "247540", 50, -1, mkt="KOSDAQ")]})
    assert krx_daily.collect_day("stk", "2026-12-11") == "saved"
    assert krx_daily.collect_day("ksq", "2026-12-11") == "saved"
    assert calls == [("stock", "20261211")]  # 두 시장이 한 번 부른 것을 같이 쓴다
    assert [r["ISU_CD"] for r in krx_daily.read_rows("ksq", "2026-12-11")] == ["247540"]
    t = krx_daily.tidy_stock(krx_daily.load_snapshots("stk"))
    assert t["Close"].tolist() == [100] and t["market"].tolist() == ["KOSPI"]


def test_recent_empty_day_is_missing_not_holiday(dgk_env, monkeypatch):
    _serve(monkeypatch, {})
    yday = pd.Timestamp.today().normalize() - pd.Timedelta(days=1)
    monkeypatch.setattr(price_source, "confirm_holiday", lambda d: pytest.fail("아직 기다릴 날인데 휴장을 확인했다"))
    assert krx_daily.collect_day("stk", yday) == "missing"
    assert krx_daily.load_holidays() == set()


def test_old_empty_day_is_holiday_only_when_kis_confirms(dgk_env, monkeypatch):
    _serve(monkeypatch, {})
    monkeypatch.setattr(price_source, "confirm_holiday", lambda d: False)  # 한국투자증권엔 봉이 있다: 포털이 늦은 것
    assert krx_daily.collect_day("stk", "2026-11-02") == "missing"
    assert krx_daily.load_holidays() == set()
    monkeypatch.setattr(price_source, "confirm_holiday", lambda d: True)
    assert krx_daily.collect_day("stk", "2026-11-02") == "holiday"
    assert krx_daily.load_holidays() == {pd.Timestamp("2026-11-02")}


def test_no_holiday_when_portal_has_index_that_day(dgk_env, monkeypatch):
    """주식만 비고 지수는 있다 → 거래일이다 (주식만 늦게 올라온 경우)."""
    _serve(monkeypatch, {("index", "20261102"): [_index("20261102", "코스피", 2500)]})
    monkeypatch.setattr(price_source, "confirm_holiday", lambda d: pytest.fail("지수가 있으면 묻지 않는다"))
    assert krx_daily.collect_day("stk", "2026-11-02") == "missing"
    assert krx_daily.load_holidays() == set()


def _kis_days(monkeypatch, stock_days, index_days, fail=False):
    def bars(code, start, end):
        if fail:
            raise kis.KisError("접속 실패")
        return [{"stck_bsop_date": d} for d in stock_days if start <= d <= end]

    def idx(code, bas):
        cur = {"stck_bsop_date": bas} if bas in index_days else None
        before = [d for d in index_days if d < bas]
        return cur, ({"stck_bsop_date": before[-1]} if before else None)
    monkeypatch.setattr(price_source, "kis_stock_bars", bars)
    monkeypatch.setattr(price_source, "kis_index_day", idx)


@pytest.mark.parametrize("stock_days,index_days,fail,want", [
    (["20261030"], ["20261030"], False, True),                # 앞에는 봉이 있고 그날은 둘 다 없다 → 휴장
    ([], [], False, False),                                   # 빈 응답뿐: 조회가 제대로 됐는지 모른다
    (["20261030", "20261102"], ["20261030"], False, False),   # 삼성전자 봉이 있다
    (["20261030"], ["20261030", "20261102"], False, False),   # 코스피 지수 봉이 있다
    (["20261030"], ["20261030"], True, False),                # 한국투자증권 오류
])
def test_confirm_holiday_needs_two_sources_and_a_positive_control(monkeypatch, stock_days, index_days, fail, want):
    _kis_days(monkeypatch, stock_days, index_days, fail)
    assert price_source.confirm_holiday("20261102") is want


def test_portal_rows_for_another_day_or_unknown_market_stop(dgk_env, monkeypatch):
    _serve(monkeypatch, {("stock", "20261211"): [_stock("20261210", "005930", 100, 2)],
                         ("stock", "20261210"): [_stock("20261210", "005930", 100, 2, mkt="KOSDAQ GLOBAL")],
                         ("index", "20261211"): [_index("20261211", "코스피", 2500, csf="코스피시리즈")]})
    with pytest.raises(data_go_kr.DgkError, match="다른 날짜"):
        price_source.official_rows("stk", "20261211")
    with pytest.raises(data_go_kr.DgkError, match="모르는 시장"):
        price_source.official_rows("stk", "20261210")
    with pytest.raises(data_go_kr.DgkError, match="분류 이름"):
        price_source.official_rows("idx_kospi", "20261211")


def test_short_portal_day_is_not_saved(dgk_env, monkeypatch):
    krx_daily.write_rows(krx_daily.snap_path("stk", "20261210"),
                         price_source.stock_rows([_stock("20261210", "%06d" % i, 100, 0) for i in range(10)], "KOSPI"))
    _serve(monkeypatch, {("stock", "20261211"): [_stock("20261211", "%06d" % i, 100, 0) for i in range(8)]})
    with pytest.raises(data_go_kr.DgkError, match="90%"):
        krx_daily.collect_day("stk", "2026-12-11")
    assert not krx_daily.snap_path("stk", "20261211").exists()


def test_provisional_file_without_mark_is_still_found(dgk_env):
    """표시를 남기기 전에 멈췄거나 provisional.json 을 잃어도 PROVISIONAL 열로 찾는다."""
    day = f"{pd.Timestamp.today().normalize() - pd.Timedelta(days=1):%Y%m%d}"
    krx_daily.write_rows(krx_daily.snap_path("stk", day), [{"BAS_DD": day, "ISU_CD": "005930", "TDD_CLSPRC": "1",
                                                            price_source.PROV_COL: "kis"}])
    krx_daily.write_rows(krx_daily.snap_path("ksq", day), [{"BAS_DD": day, "ISU_CD": "247540", "TDD_CLSPRC": "1"}])
    assert krx_daily.load_provisional() == {}
    assert krx_daily.provisional_days() == {"stk": [day]}


@pytest.mark.parametrize("text", ["[1, 2]", '{"stk": "20261211"}', "3"])
def test_provisional_file_of_wrong_shape_stops(dgk_env, text):
    krx_daily.provisional_path().parent.mkdir(parents=True, exist_ok=True)
    krx_daily.provisional_path().write_text(text, encoding="utf-8")
    with pytest.raises(krx_api.KrxApiError, match="모양"):
        krx_daily.load_provisional()


def test_saving_official_clears_provisional_mark(dgk_env, monkeypatch):
    krx_daily.mark_provisional("stk", "2026-12-11")
    _serve(monkeypatch, {("stock", "20261211"): [_stock("20261211", "005930", 100, 2)]})
    assert krx_daily.collect_day("stk", "2026-12-11", force=True) == "saved"
    assert krx_daily.load_provisional() == {}


def test_broken_provisional_file_stops(dgk_env):
    krx_daily.provisional_path().parent.mkdir(parents=True, exist_ok=True)
    krx_daily.provisional_path().write_text("{broken", encoding="utf-8")
    with pytest.raises(krx_api.KrxApiError):
        krx_daily.load_provisional()


# ---------------- 한국투자증권 임시 값 ----------------
def _bar(day, close, chg, vol=100, sign="2", o=None, h=None, low=None):
    return {"stck_bsop_date": day, "stck_clpr": str(close), "prdy_vrss": str(chg), "prdy_vrss_sign": sign,
            "stck_oprc": str(o or close), "stck_hgpr": str(h or close), "stck_lwpr": str(low or close),
            "acml_vol": str(vol), "acml_tr_pbmn": str(vol * close)}


def test_stock_from_kis_matches_krx_conventions():
    base = {"ISU_CD": "005930", "ISU_NM": "삼성전자", "MKT_NM": "KOSPI", "LIST_SHRS": "1000"}
    r = price_source.stock_from_kis(base, _bar("20261214", 110, 10, o=105, h=112, low=104), "20261214")
    assert (r["TDD_CLSPRC"], r["CMPPREVDD_PRC"], r["FLUC_RT"], r["TDD_OPNPRC"], r["MKTCAP"], r["LIST_SHRS"]) == \
        ("110", "10", "10.00", "105", "110000", "1000")
    down = price_source.stock_from_kis(base, _bar("20261214", 90, 10, sign="5"), "20261214")
    assert down["CMPPREVDD_PRC"] == "-10" and down["FLUC_RT"] == "-10.00"
    already = price_source.stock_from_kis(base, _bar("20261214", 90, -10, sign="5"), "20261214")
    assert already["CMPPREVDD_PRC"] == "-10"
    halted = price_source.stock_from_kis(base, _bar("20261214", 797, 0, vol=0, sign="3"), "20261214")
    assert (halted["TDD_OPNPRC"], halted["TDD_HGPRC"], halted["TDD_LWPRC"], halted["TDD_CLSPRC"]) == ("0", "0", "0", "797")


def test_provisional_stock_rows_refuses_when_too_many_missing(monkeypatch):
    monkeypatch.setattr(price_source, "KIS_BULK_INTERVAL", 0)
    base = [{"ISU_CD": "%06d" % i, "ISU_NM": "X", "MKT_NM": "KOSPI", "LIST_SHRS": "10"} for i in range(100)]

    def day(code, bas):
        if code == "000003":
            raise kis.KisError("없는 종목")
        return None if code in ("000001", "000002") else _bar(bas, 10, 0)
    monkeypatch.setattr(price_source, "kis_stock_day", day)
    with pytest.raises(krx_api.KrxApiError, match="3종목을 못 받아"):
        price_source.provisional_stock_rows(base, "20261214")
    monkeypatch.setattr(price_source, "MISSING_OK", 0.05)
    rows = price_source.provisional_stock_rows(base, "20261214")
    assert len(rows) == 97 and all(r[price_source.PROV_COL] == "kis" for r in rows)


def test_kis_bar_without_close_or_change_counts_as_missing(monkeypatch):
    monkeypatch.setattr(price_source, "KIS_BULK_INTERVAL", 0)
    base = [{"ISU_CD": "%06d" % i, "ISU_NM": "X", "MKT_NM": "KOSPI", "LIST_SHRS": "10"} for i in range(3)]
    bars = {"000000": _bar("20261214", 10, 0), "000001": dict(_bar("20261214", 10, 0), stck_clpr=""),
            "000002": dict(_bar("20261214", 10, 0), prdy_vrss="")}
    monkeypatch.setattr(price_source, "kis_stock_day", lambda code, bas: bars[code])
    monkeypatch.setattr(price_source, "MISSING_OK", 1.0)
    assert [r["ISU_CD"] for r in price_source.provisional_stock_rows(base, "20261214")] == ["000000"]


def test_provisional_stock_rows_stop_early_and_on_time_budget(monkeypatch):
    """못 받는 종목이 한도를 넘으면 나머지를 묻지 않고 멈춘다. 시간 한도를 넘겨도 멈춘다 (몇 시간씩 붙잡지 않게)."""
    monkeypatch.setattr(price_source, "KIS_BULK_INTERVAL", 0)
    base = [{"ISU_CD": "%06d" % i, "ISU_NM": "X", "MKT_NM": "KOSPI", "LIST_SHRS": "10"} for i in range(100)]
    asked = []

    def down(code, bas):
        asked.append(code)
        raise kis.KisError("연결 실패")
    monkeypatch.setattr(price_source, "kis_stock_day", down)
    with pytest.raises(krx_api.KrxApiError, match="3종목째까지 3종목"):
        price_source.provisional_stock_rows(base, "20261214")
    assert len(asked) == 3
    monkeypatch.setattr(price_source, "kis_stock_day", lambda code, bas: _bar(bas, 10, 0))
    monkeypatch.setattr(price_source, "BULK_BUDGET_SEC", -1)
    with pytest.raises(krx_api.KrxApiError, match="초 안에"):
        price_source.provisional_stock_rows(base, "20261214")


def test_kis_reuses_one_connection_per_thread():
    import threading
    a, b = kis._session(), kis._session()
    other = []
    t = threading.Thread(target=lambda: other.append(kis._session()))
    t.start(); t.join()
    assert a is b and other[0] is not a


def test_provisional_index_change_from_previous_bar(monkeypatch):
    bars = {"0001": ({"stck_bsop_date": "20261214", "bstp_nmix_prpr": "2510.00", "bstp_nmix_oprc": "2500",
                      "bstp_nmix_hgpr": "2520", "bstp_nmix_lwpr": "2490", "acml_vol": "5", "acml_tr_pbmn": "6"},
                     {"stck_bsop_date": "20261211", "bstp_nmix_prpr": "2500.00"}),
            "2001": ({"stck_bsop_date": "20261214", "bstp_nmix_prpr": "330"}, None)}
    monkeypatch.setattr(price_source, "kis_index_day", lambda code, bas: bars[code])
    rows = price_source.provisional_index_rows("idx_kospi", "20261214")
    assert [r["IDX_NM"] for r in rows] == ["코스피", "코스피 200"]
    assert (rows[0]["CMPPREVDD_IDX"], rows[0]["FLUC_RT"], rows[0]["OPNPRC_IDX"]) == ("10.00", "0.40", "2500")
    # 한국투자증권 업종 거래량은 천 주, 대금은 백만 원 → KRX 처럼 주·원으로
    assert (rows[0]["ACC_TRDVOL"], rows[0]["ACC_TRDVAL"], rows[0][price_source.PROV_COL]) == ("5000", "6000000", "kis")
    assert rows[1]["CMPPREVDD_IDX"] == "" and rows[1]["FLUC_RT"] == ""


# ---------------- 채우기 → 바꿔 끼우기 ----------------
def _seed_official(day):
    krx_daily.write_rows(krx_daily.snap_path("stk", day), price_source.stock_rows(
        [_stock(day, "005930", 100, 0, shares=1000)], "KOSPI"))
    krx_daily.write_rows(krx_daily.snap_path("ksq", day), price_source.stock_rows(
        [_stock(day, "247540", 50, 0, mkt="KOSDAQ", shares=10)], "KOSDAQ"))
    for ds in ("idx_kospi", "idx_kosdaq"):
        krx_daily.write_rows(krx_daily.snap_path(ds, day), [{"BAS_DD": day, "IDX_NM": "코스피", "CLSPRC_IDX": "2500"}])


def test_fill_then_refresh_round_trip(dgk_env, monkeypatch):
    today = pd.Timestamp.today().normalize()
    days = [d for d in pd.bdate_range(end=today - pd.Timedelta(days=1), periods=2)]
    d0, d1 = (f"{d:%Y%m%d}" for d in days)
    _seed_official(d0)
    monkeypatch.setattr(price_source, "is_trading_day", lambda bas: bas == d1)
    monkeypatch.setattr(price_source, "KIS_BULK_INTERVAL", 0)
    monkeypatch.setattr(price_source, "kis_stock_day", lambda code, bas: _bar(bas, 110 if code == "005930" else 55, 0))
    monkeypatch.setattr(price_source, "kis_index_day", lambda code, bas: (
        {"stck_bsop_date": bas, "bstp_nmix_prpr": "2510"}, {"stck_bsop_date": d0, "bstp_nmix_prpr": "2500"}))
    assert provisional.fill(LOG) == [d1]
    assert krx_daily.load_provisional() == {ds: [d1] for ds in price_source.PROVISIONAL_DS}
    assert krx_daily.read_rows("stk", d1)[0]["MKTCAP"] == "110000"
    assert not krx_daily.snap_path("etf", days[1]).exists()
    assert provisional.fill(LOG) == []  # 이미 채운 날은 다시 부르지 않는다 (확정 날 뒤라 후보이지만 파일이 있다)

    # 확정 값이 아직 없다 → 그대로
    _serve(monkeypatch, {})
    assert provisional.refresh(LOG) == {"replaced": 0, "waiting": 4, "stale": 0, "refused": 0}
    # 확정 값이 왔다 → 바꿔 끼우고 차이를 남긴다
    price_source._dgk_cache.clear()
    _serve(monkeypatch, {("stock", d1): [_stock(d1, "005930", 111, 11, shares=1000),
                                         _stock(d1, "247540", 55, 5, mkt="KOSDAQ", shares=10)],
                         ("index", d1): [_index(d1, "코스피", 2510), _index(d1, "코스닥", 800, csf="KOSDAQ시리즈")]})
    assert provisional.refresh(LOG) == {"replaced": 4, "waiting": 0, "stale": 0, "refused": 0}
    assert krx_daily.load_provisional() == {} and krx_daily.provisional_days() == {}
    assert krx_daily.read_rows("stk", d1)[0]["TDD_CLSPRC"] == "111"
    log = [json.loads(x) for x in provisional.log_path().read_text(encoding="utf-8").splitlines()]
    stk = next(x for x in log if x["ds"] == "stk")
    assert stk["kind"] == "provisional_vs_official" and stk["both"] == 1 and stk["mismatch"]["TDD_CLSPRC"] == 1


def test_fill_writes_nothing_for_the_day_when_one_market_fails(dgk_env, monkeypatch):
    today = pd.Timestamp.today().normalize()
    d0, d1 = (f"{d:%Y%m%d}" for d in pd.bdate_range(end=today - pd.Timedelta(days=1), periods=2))
    _seed_official(d0)
    monkeypatch.setattr(price_source, "is_trading_day", lambda bas: bas == d1)
    monkeypatch.setattr(price_source, "KIS_BULK_INTERVAL", 0)

    def day(code, bas):
        if code == "247540":
            raise kis.KisError("접속 실패")
        return _bar(bas, 110, 0)
    monkeypatch.setattr(price_source, "kis_stock_day", day)
    with pytest.raises(krx_api.KrxApiError):
        provisional.fill(LOG)
    assert not krx_daily.snap_path("stk", d1).exists() and krx_daily.provisional_days() == {}


def test_old_unconfirmed_provisional_day_is_stale(dgk_env, monkeypatch):
    old = f"{pd.Timestamp.today().normalize() - pd.Timedelta(days=12):%Y%m%d}"
    krx_daily.mark_provisional("stk", old)
    krx_daily.write_rows(krx_daily.snap_path("stk", old), [{"BAS_DD": old, "ISU_CD": "1", "TDD_CLSPRC": "1",
                                                            price_source.PROV_COL: "kis"}])
    _serve(monkeypatch, {})
    assert provisional.refresh(LOG) == {"replaced": 0, "waiting": 1, "stale": 1, "refused": 0}


def test_refresh_keeps_provisional_when_portal_day_is_short(dgk_env, monkeypatch):
    d0, d1 = "20261210", "20261211"
    krx_daily.write_rows(krx_daily.snap_path("stk", d0),
                         price_source.stock_rows([_stock(d0, "%06d" % i, 100, 0) for i in range(10)], "KOSPI"))
    krx_daily.mark_provisional("stk", d1)
    krx_daily.write_rows(krx_daily.snap_path("stk", d1), [{"BAS_DD": d1, "ISU_CD": "%06d" % i, "TDD_CLSPRC": "1",
                                                           price_source.PROV_COL: "kis"} for i in range(10)])
    _serve(monkeypatch, {("stock", d1): [_stock(d1, "%06d" % i, 100, 0) for i in range(5)]})
    assert provisional.refresh(LOG)["refused"] == 1
    assert krx_daily.load_provisional() == {"stk": [d1]} and krx_daily.is_provisional_file("stk", d1)


def test_fill_does_nothing_on_krx(dgk_env, monkeypatch):
    monkeypatch.setenv("KQ_PRICE_SOURCE", "krx")
    monkeypatch.setattr(price_source, "is_trading_day", lambda bas: pytest.fail("KRX 일 때는 임시 값을 만들지 않는다"))
    assert provisional.fill(LOG) == []


def test_fill_skips_today_and_holidays(dgk_env, monkeypatch):
    today = pd.Timestamp.today().normalize()
    d0 = f"{today - pd.Timedelta(days=10):%Y%m%d}"
    _seed_official(d0)
    asked = []
    monkeypatch.setattr(price_source, "is_trading_day", lambda bas: asked.append(bas) or False)
    assert provisional.fill(LOG) == []
    assert asked and f"{today:%Y%m%d}" not in asked
    assert krx_daily.load_provisional() == {}


def test_source_check_records_and_needs_something(dgk_env, monkeypatch):
    assert provisional.source_check(LOG, 3) == 1  # 저장 파일이 없다
    _seed_official("20261211")
    _serve(monkeypatch, {("stock", "20261211"): [_stock("20261211", "005930", 100, 0, shares=1000),
                                                 _stock("20261211", "247540", 50, 0, mkt="KOSDAQ", shares=10)]})
    assert provisional.source_check(LOG, 3) == 0
    log = [json.loads(x) for x in provisional.log_path().read_text(encoding="utf-8").splitlines()]
    assert {x["ds"] for x in log} == {"stk", "ksq"} and all(not any(x["mismatch"].values()) for x in log)
    assert not krx_daily.load_provisional()


def test_compare_counts_cells_and_one_sided_keys():
    a = [{"ISU_CD": "1", "TDD_CLSPRC": "100", "NAV": ""}, {"ISU_CD": "2", "TDD_CLSPRC": "5"}]
    b = [{"ISU_CD": "1", "TDD_CLSPRC": "100.004", "NAV": "3"}, {"ISU_CD": "3", "TDD_CLSPRC": "5"}]
    res = price_source.compare("etf", a, b, cols=("TDD_CLSPRC", "NAV"))
    assert (res["both"], res["only_a"], res["only_b"]) == (1, 1, 1)
    assert res["mismatch"] == {"TDD_CLSPRC": 0, "NAV": 1}
