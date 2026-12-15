"""일별 시세의 출처: KRX Open API (2027-01-29 종료) → 공공데이터포털(확정) + 한국투자증권(아침 임시).

저장 형식은 그대로 KRX 응답 열 이름이다 (raw/krx/<종류>/<날짜>.csv). 읽는 코드는 바꾸지 않는다.

- 확정 값(official): KQ_PRICE_SOURCE=krx|datagokr. 비어 있으면 SWITCH 날 전에는 krx, 그 뒤로는 datagokr.
  공공데이터포털은 기준일 다음 영업일 13시 이후에 올라온다 (KRX 는 다음 날 08:00).
- 아침 임시 값(provisional): 확정 값이 아직 없는 최근 거래일을 한국투자증권 일봉(원주가)으로 채운다.
  주식(stk, ksq)과 벤치마크 지수 4개만. ETF 는 확정 값이 올 때까지 비워 둔다.
  임시 날은 raw/krx/provisional.json 에 적고, 확정 값이 오면 바꿔 끼운 뒤 두 값의 차이를 provisional_log.jsonl 에 남긴다.
- 2026-12-15 대조 (20거래일): 공공데이터 주식 55,423줄 × 12칸 불일치 0, 기준가 조정 22줄 모두 같음.
  공공 지수 '코스피'·'코스닥'의 거래량·거래대금·시가총액은 KRX '(외국주포함)' 행과 같다 (가격은 같음).
  한국투자증권 일봉은 종가·대비·거래량·거래대금 220/220 같음. 거래가 없는 날 시가·고가·저가를 종가로 채우므로 0 으로 바꾼다
  (KRX 관례. adjust() 가 시가 0 을 거래정지로 읽는다).
- 임시 주식 행의 시가총액은 종가 × 직전 확정 상장주식수다 (그날 주식 수 변동은 확정 값에서 바로잡힌다).
  12-14 시험: 코스피 934/934·코스닥 1,836/1,836 받음, 가격·대비·거래량·대금 KRX 와 다른 칸 0, 주식수 바뀐 12종목만 시총 다름.
- 임시 행에는 PROVISIONAL 열(값 kis)이 붙는다. 표시 파일이 없어져도 파일만 보고 임시인지 안다.
- 한국투자증권 업종 일봉의 거래량은 천 주, 거래대금은 백만 원 단위다 (2026-12-14 코스피: 185,555 vs KRX 외국주포함
  185,554,751). 임시 지수 행은 원 단위로 바꿔 적는다 (반올림된 근사치).
"""
from __future__ import annotations

import os
import time
from datetime import date, datetime, timedelta

from src import data_go_kr, kis, krx_api

SWITCH = date(2027, 1, 22)
KRX_API = {"stk": krx_api.STOCK_KOSPI, "ksq": krx_api.STOCK_KOSDAQ, "idx_kospi": krx_api.INDEX_KOSPI,
           "idx_kosdaq": krx_api.INDEX_KOSDAQ, "etf": krx_api.ETF}
DGK_KIND = {"stk": "stock", "ksq": "stock", "idx_kospi": "index", "idx_kosdaq": "index", "etf": "etf"}
MARKET = {"stk": "KOSPI", "ksq": "KOSDAQ"}
INDEX_CLASS = {"idx_kospi": ("KOSPI", "KOSPI시리즈", "코스피"), "idx_kosdaq": ("KOSDAQ", "KOSDAQ시리즈", "코스닥")}
KIS_INDEX = {"idx_kospi": (("0001", "코스피"), ("2001", "코스피 200")),
             "idx_kosdaq": (("1001", "코스닥"), ("2203", "코스닥 150"))}
PROVISIONAL_DS = ("stk", "ksq", "idx_kospi", "idx_kosdaq")
PROV_COL = "PROVISIONAL"  # 임시 행에만 붙는 열 (값 "kis")
# 공공데이터는 늦게 올라오므로 빈 응답을 휴장으로 적기 전에 더 오래 기다린다 (달력일)
HOLIDAY_AFTER = {"krx": 2, "datagokr": 6}
KIS_BULK_INTERVAL = 0.1  # 전 종목을 이어 부를 때 초당 10건 이하 (0.08초 간격에서 초당 건수 초과가 5% 나왔다)
MISSING_OK = 0.02        # 임시 값을 못 받은 종목이 이보다 많으면 그날 임시 파일을 쓰지 않는다
BULK_BUDGET_SEC = 1200   # 전 종목 임시 값이 20분을 넘기면 멈춘다 (아침 수집 전체를 붙잡지 않게)


def official() -> str:
    v = (os.environ.get("KQ_PRICE_SOURCE") or "").strip().lower()
    if v in ("krx", "datagokr"):
        return v
    return "krx" if date.today() < SWITCH else "datagokr"


# ---------------- 확정 값 ----------------
_dgk_cache: dict[tuple[str, str], list[dict]] = {}


def _dgk(kind: str, bas_dd: str) -> list[dict]:
    """주식(stk·ksq)과 지수(코스피·코스닥)는 한 번 부르면 두 데이터셋이 같이 나온다. 같은 실행 안에서 다시 부르지 않는다."""
    k = (kind, bas_dd)
    if k not in _dgk_cache:
        if len(_dgk_cache) > 6:
            _dgk_cache.clear()
        _dgk_cache[k] = data_go_kr.fetch(kind, bas_dd)
    return _dgk_cache[k]


STOCK_MARKETS = {"KOSPI", "KOSDAQ", "KONEX"}


def official_rows(ds: str, bas_dd: str, source: str | None = None) -> list[dict]:
    """하루치 KRX 형식 행. 아직 없거나 휴장이면 [].

    공공데이터포털: 다른 날짜가 섞였거나, 모르는 시장 이름이 있거나, 받은 줄이 있는데 이 데이터셋으로 바뀐 줄이 0이면
    (분류 이름이 바뀐 경우) 멈춘다. 조용히 빈 날로 넘기면 휴장·누락으로 굳을 수 있다."""
    source = source or official()
    if source == "krx":
        return krx_api.fetch(KRX_API[ds], bas_dd)
    kind = DGK_KIND[ds]
    items = _dgk(kind, bas_dd)
    days = {_s(x.get("basDt")) for x in items} - {bas_dd}
    if days:
        raise data_go_kr.DgkError(f"{kind} {bas_dd}: 다른 날짜가 섞여 왔다 {sorted(days)[:3]}")
    if kind == "stock":
        odd = {_s(x.get("mrktCtg")) for x in items} - STOCK_MARKETS
        if odd:
            raise data_go_kr.DgkError(f"stock {bas_dd}: 모르는 시장 이름 {sorted(odd)[:3]} (KOSPI·KOSDAQ·KONEX 만 안다)")
    if ds in MARKET:
        rows = stock_rows(items, MARKET[ds])
    elif ds in INDEX_CLASS:
        rows = index_rows(items, ds)
    else:
        rows = etf_rows(items)
    if items and not rows:
        raise data_go_kr.DgkError(f"[{ds}] {bas_dd}: {kind} {len(items)}줄을 받았는데 이 데이터셋 줄이 0 (분류 이름이 바뀐 듯)")
    return rows


def portal_has_index(bas_dd: str) -> bool:
    """휴장으로 적기 전 확인: 공공데이터포털에 그날 지수가 있으면 거래일이다 (주식만 늦게 올라온 경우)."""
    return bool(_dgk("index", bas_dd))


def _s(x) -> str:
    return "" if x is None else str(x).strip()


def _rate(x) -> str:
    """등락률을 KRX 처럼 소수 둘째 자리 문자열로 ('.82' → '0.82', '-0' → '0.00')."""
    t = _s(x).replace(",", "")
    if t in ("", "-"):
        return ""
    try:
        v = round(float(t), 2)
    except ValueError:
        return ""
    return "%.2f" % (0.0 if v == 0 else v)


def stock_rows(items: list[dict], market: str) -> list[dict]:
    out = []
    for x in items:
        if _s(x.get("mrktCtg")) != market:
            continue
        out.append({"BAS_DD": _s(x.get("basDt")), "ISU_CD": _s(x.get("srtnCd")), "ISU_NM": _s(x.get("itmsNm")),
                    "MKT_NM": market, "SECT_TP_NM": "", "TDD_CLSPRC": _s(x.get("clpr")),
                    "CMPPREVDD_PRC": _s(x.get("vs")), "FLUC_RT": _rate(x.get("fltRt")),
                    "TDD_OPNPRC": _s(x.get("mkp")), "TDD_HGPRC": _s(x.get("hipr")), "TDD_LWPRC": _s(x.get("lopr")),
                    "ACC_TRDVOL": _s(x.get("trqu")), "ACC_TRDVAL": _s(x.get("trPrc")),
                    "MKTCAP": _s(x.get("mrktTotAmt")), "LIST_SHRS": _s(x.get("lstgStCnt"))})
    return out


def index_rows(items: list[dict], ds: str) -> list[dict]:
    """KOSPI시리즈 → idx_kospi, KOSDAQ시리즈 → idx_kosdaq. 공공 '코스피'·'코스닥'의 거래량·대금·시총은 외국주 포함 값이라
    KRX 처럼 가격 칸이 빈 '(외국주포함)' 행도 함께 만든다 (가격 행의 거래량도 같은 값이 된다)."""
    clss, csf, main = INDEX_CLASS[ds]
    out = []
    for x in items:
        if _s(x.get("idxCsf")) != csf:
            continue
        row = {"BAS_DD": _s(x.get("basDt")), "IDX_CLSS": clss, "IDX_NM": _s(x.get("idxNm")),
               "CLSPRC_IDX": _s(x.get("clpr")), "CMPPREVDD_IDX": _s(x.get("vs")), "FLUC_RT": _rate(x.get("fltRt")),
               "OPNPRC_IDX": _s(x.get("mkp")), "HGPRC_IDX": _s(x.get("hipr")), "LWPRC_IDX": _s(x.get("lopr")),
               "ACC_TRDVOL": _s(x.get("trqu")), "ACC_TRDVAL": _s(x.get("trPrc")), "MKTCAP": _s(x.get("lstgMrktTotAmt"))}
        out.append(row)
        if row["IDX_NM"] == main:
            out.append(dict(row, IDX_NM=f"{main} (외국주포함)", CLSPRC_IDX="", CMPPREVDD_IDX="", FLUC_RT="",
                            OPNPRC_IDX="", HGPRC_IDX="", LWPRC_IDX=""))
    return out


def etf_rows(items: list[dict]) -> list[dict]:
    return [{"BAS_DD": _s(x.get("basDt")), "ISU_CD": _s(x.get("srtnCd")), "ISU_NM": _s(x.get("itmsNm")),
             "TDD_CLSPRC": _s(x.get("clpr")), "CMPPREVDD_PRC": _s(x.get("vs")), "FLUC_RT": _rate(x.get("fltRt")),
             "NAV": _s(x.get("nav")), "TDD_OPNPRC": _s(x.get("mkp")), "TDD_HGPRC": _s(x.get("hipr")),
             "TDD_LWPRC": _s(x.get("lopr")), "ACC_TRDVOL": _s(x.get("trqu")), "ACC_TRDVAL": _s(x.get("trPrc")),
             "MKTCAP": _s(x.get("mrktTotAmt")), "INVSTASST_NETASST_TOTAMT": _s(x.get("nPptTotAmt")),
             "LIST_SHRS": _s(x.get("stLstgCnt")), "IDX_IND_NM": _s(x.get("bssIdxIdxNm")),
             "OBJ_STKPRC_IDX": _s(x.get("bssIdxClpr")), "CMPPREVDD_IDX": "", "FLUC_RT_IDX": ""} for x in items]


# ---------------- 아침 임시 값 (한국투자증권, 조회 전용) ----------------
def _num(x) -> float | None:
    t = _s(x).replace(",", "")
    try:
        return float(t) if t not in ("", "-") else None
    except ValueError:
        return None


def _int(x) -> str:
    v = _num(x)
    return "" if v is None else str(int(round(v)))


def kis_stock_bars(code: str, start: str, end: str) -> list[dict]:
    """start~end 일봉 (원주가), 날짜 오름차순."""
    body, _ = kis.call("FHKST03010100", "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice",
                       {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": start,
                        "FID_INPUT_DATE_2": end, "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "1"})
    return sorted((r for r in body.get("output2") or [] if _s(r.get("stck_bsop_date"))),
                  key=lambda r: _s(r["stck_bsop_date"]))


def kis_stock_day(code: str, bas_dd: str) -> dict | None:
    """그날 일봉 한 줄 (원주가). 그날 봉이 없으면 None."""
    return next((r for r in kis_stock_bars(code, bas_dd, bas_dd) if _s(r.get("stck_bsop_date")) == bas_dd), None)


def kis_index_day(code: str, bas_dd: str) -> tuple[dict | None, dict | None]:
    """(그날 봉, 바로 전 봉). 업종 일봉에는 대비 칸이 없어서 전 봉 종가로 대비를 낸다."""
    start = (datetime.strptime(bas_dd, "%Y%m%d") - timedelta(days=20)).strftime("%Y%m%d")
    body, _ = kis.call("FHKUP03500100", "/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice",
                       {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": start,
                        "FID_INPUT_DATE_2": bas_dd, "FID_PERIOD_DIV_CODE": "D"})
    bars = sorted((r for r in body.get("output2") or [] if _s(r.get("stck_bsop_date"))),
                  key=lambda r: _s(r["stck_bsop_date"]))
    cur = next((r for r in bars if _s(r["stck_bsop_date"]) == bas_dd), None)
    before = [r for r in bars if _s(r["stck_bsop_date"]) < bas_dd]
    return cur, (before[-1] if before else None)


def is_trading_day(bas_dd: str) -> bool:
    """한국투자증권에 그날 삼성전자 봉이 있으면 거래일."""
    return kis_stock_day("005930", bas_dd) is not None


def confirm_holiday(bas_dd: str) -> bool:
    """휴장으로 적어도 되는지. 아래가 모두 맞을 때만 True, 확인하지 못하면 False (적지 않고 다음에 다시 본다).

    - 삼성전자 일봉과 코스피 지수 일봉 모두 그날 봉이 없다 (두 가지로 확인).
    - 둘 다 그 앞 2주 안에는 봉이 있다 (조회가 제대로 되었다는 표시: 빈 응답만으로 휴장이라 하지 않는다).
    """
    start = (datetime.strptime(bas_dd, "%Y%m%d") - timedelta(days=14)).strftime("%Y%m%d")
    try:
        days = {_s(r["stck_bsop_date"]) for r in kis_stock_bars("005930", start, bas_dd)}
        cur, prev = kis_index_day("0001", bas_dd)
    except kis.KisError:
        return False
    return bas_dd not in days and any(d < bas_dd for d in days) and cur is None and prev is not None


def _signed_chg(r: dict) -> float | None:
    v = _num(r.get("prdy_vrss"))
    if v is not None and _s(r.get("prdy_vrss_sign")) in ("4", "5") and v > 0:
        v = -v                                   # 4·5 = 하락. 부호를 따로 주는 경우
    return v


def stock_from_kis(base: dict, r: dict, bas_dd: str) -> dict:
    """base: 직전 확정(또는 임시) 행 (이름·시장·상장주식수). r: 한국투자증권 일봉."""
    close, chg, vol = _num(r.get("stck_clpr")), _signed_chg(r), _num(r.get("acml_vol"))
    halted = not vol
    prev = close - chg if close is not None and chg is not None else None
    shares = _num(base.get("LIST_SHRS"))
    return {"BAS_DD": bas_dd, "ISU_CD": base["ISU_CD"], "ISU_NM": base.get("ISU_NM", ""),
            "MKT_NM": base.get("MKT_NM", ""), "SECT_TP_NM": base.get("SECT_TP_NM", ""),
            "TDD_CLSPRC": _int(close), "CMPPREVDD_PRC": _int(chg),
            "FLUC_RT": _rate(chg / prev * 100) if prev else "",
            "TDD_OPNPRC": "0" if halted else _int(r.get("stck_oprc")),
            "TDD_HGPRC": "0" if halted else _int(r.get("stck_hgpr")),
            "TDD_LWPRC": "0" if halted else _int(r.get("stck_lwpr")),
            "ACC_TRDVOL": _int(vol), "ACC_TRDVAL": _int(r.get("acml_tr_pbmn")),
            "MKTCAP": _int(close * shares) if close is not None and shares else "",
            "LIST_SHRS": _int(shares)}


def provisional_stock_rows(base_rows: list[dict], bas_dd: str, log=None) -> list[dict]:
    """직전 파일의 종목마다 한국투자증권 일봉을 받는다 (차례로, 초당 10건 이하).

    못 받은 종목이 MISSING_OK 를 넘거나 BULK_BUDGET_SEC 를 넘기면 그 자리에서 멈추고 KrxApiError
    (임시 파일을 쓰지 않는다. 확정 값이 오면 그때 받는다)."""
    allowed = int(len(base_rows) * MISSING_OK)
    start = time.monotonic()
    rows, errors, miss, missed = [], [], 0, []
    for i, b in enumerate(base_rows, 1):
        if time.monotonic() - start > BULK_BUDGET_SEC:
            raise krx_api.KrxApiError(f"임시 값 {bas_dd}: {BULK_BUDGET_SEC}초 안에 {len(base_rows)}종목 중 {i - 1}종목만"
                                      f" 물었다 (못 받음 {miss}, 오류 {len(errors)}): 쓰지 않는다")
        t = time.monotonic()
        try:
            r = kis_stock_day(str(b["ISU_CD"]).zfill(6), bas_dd)
        except kis.KisError as e:
            errors.append(e)
            r = None
        if r is not None and (_num(r.get("stck_clpr")) is None or _signed_chg(r) is None):
            r = None                             # 종가·대비가 비면 수정주가 계수를 못 낸다: 못 받은 것으로 센다
        if r is None:
            miss += 1
            missed.append(str(b["ISU_CD"]))
            if miss > allowed:
                raise krx_api.KrxApiError(f"임시 값 {bas_dd}: {len(base_rows)}종목 중 {i}종목째까지 {miss}종목을 못 받아"
                                          f" 쓰지 않는다 (오류 {len(errors)}, 첫 오류 {errors[0] if errors else '-'})")
        else:
            rows.append({**stock_from_kis(b, r, bas_dd), PROV_COL: "kis"})
        wait = KIS_BULK_INTERVAL - (time.monotonic() - t)
        if wait > 0:
            time.sleep(wait)
    if log:
        log.info("한국투자증권 임시 %s: %d/%d종목, 못 받음 %d (오류 %d), %.0f초%s", bas_dd, len(rows), len(base_rows),
                 miss, len(errors), time.monotonic() - start,
                 f" 못 받은 종목 {' '.join(missed[:20])}{' 외' if len(missed) > 20 else ''}" if missed else "")
    if not base_rows:
        raise krx_api.KrxApiError(f"임시 값 {bas_dd}: 직전 파일에 종목이 없다")
    return rows


def _scaled(x, unit: int) -> str:
    v = _num(x)
    return "" if v is None else str(int(round(v * unit)))


def provisional_index_rows(ds: str, bas_dd: str) -> list[dict]:
    """벤치마크 지수만 (코스피·코스피 200 / 코스닥·코스닥 150). 시가총액은 비운다."""
    clss = INDEX_CLASS[ds][0]
    out = []
    for code, name in KIS_INDEX[ds]:
        r, prev = kis_index_day(code, bas_dd)
        if r is None:
            raise krx_api.KrxApiError(f"임시 지수 {name} {bas_dd}: 한국투자증권에 그날 값이 없다")
        close, p = _num(r.get("bstp_nmix_prpr")), _num((prev or {}).get("bstp_nmix_prpr"))
        chg = round(close - p, 2) if close is not None and p else None
        out.append({"BAS_DD": bas_dd, "IDX_CLSS": clss, "IDX_NM": name, "CLSPRC_IDX": _s(r.get("bstp_nmix_prpr")),
                    "CMPPREVDD_IDX": "" if chg is None else "%.2f" % chg,
                    "FLUC_RT": "" if chg is None else _rate(chg / p * 100),
                    "OPNPRC_IDX": _s(r.get("bstp_nmix_oprc")), "HGPRC_IDX": _s(r.get("bstp_nmix_hgpr")),
                    "LWPRC_IDX": _s(r.get("bstp_nmix_lwpr")), "ACC_TRDVOL": _scaled(r.get("acml_vol"), 1_000),
                    "ACC_TRDVAL": _scaled(r.get("acml_tr_pbmn"), 1_000_000), "MKTCAP": "", PROV_COL: "kis"})
    return out


# ---------------- 두 자료 대조 ----------------
KEY_COL = {"stk": "ISU_CD", "ksq": "ISU_CD", "etf": "ISU_CD", "idx_kospi": "IDX_NM", "idx_kosdaq": "IDX_NM"}
CMP_COLS = {
    "stk": ("TDD_CLSPRC", "CMPPREVDD_PRC", "TDD_OPNPRC", "TDD_HGPRC", "TDD_LWPRC", "ACC_TRDVOL", "ACC_TRDVAL",
            "MKTCAP", "LIST_SHRS"),
    "idx": ("CLSPRC_IDX", "CMPPREVDD_IDX", "OPNPRC_IDX", "HGPRC_IDX", "LWPRC_IDX"),
    "etf": ("TDD_CLSPRC", "CMPPREVDD_PRC", "NAV", "ACC_TRDVOL", "ACC_TRDVAL", "MKTCAP", "INVSTASST_NETASST_TOTAMT",
            "LIST_SHRS"),
}


def compare(ds: str, a: list[dict], b: list[dict], cols=None) -> dict:
    """a 와 b (KRX 형식 행)를 키 열로 맞춰 칸별 불일치 수를 센다. 소수 칸은 0.005 까지 같다고 본다."""
    k = KEY_COL[ds]
    cols = cols or CMP_COLS["idx" if ds.startswith("idx") else "etf" if ds == "etf" else "stk"]
    am, bm = {str(r.get(k)): r for r in a}, {str(r.get(k)): r for r in b}
    both = set(am) & set(bm)
    mis = {}
    for c in cols:
        n = 0
        for key in both:
            x, y = _num(am[key].get(c)), _num(bm[key].get(c))
            if (x is None) != (y is None) or (x is not None and abs(x - y) > 0.005):
                n += 1
        mis[c] = n
    return {"a": len(am), "b": len(bm), "both": len(both), "only_a": len(set(am) - set(bm)),
            "only_b": len(set(bm) - set(am)), "mismatch": mis}
