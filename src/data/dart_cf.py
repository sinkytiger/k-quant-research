"""DART 현금흐름 (OpenDART 단일회사 전체 재무제표 fnlttSinglAcntAll, 회사·보고서마다 한 번).

- 주요계정 API(dart_fin)에는 현금흐름이 없어서 따로 받는다. 대상은 현재 KOSPI200·KOSDAQ150 (발굴 탭).
- 받는 항목: 영업활동현금흐름(ocf), 유형자산 취득(capex_ppe), 무형자산 취득(capex_int), 배당금 지급(div_paid), 자기주식 취득(buyback).
  같은 응답에서 지배주주 순이익(ni_own, 누적)·지배주주 자본(eq_own)도 받는다 — 주요계정의 순이익·자본은 비지배지분을 포함해
  금융 자회사가 큰 지주사의 PER·PBR 이 크게 낮아 보인다(예: 한화 PBR 0.09).
  표준 계정 ID 로 먼저 찾고, 회사가 자체 계정을 쓰면 계정명으로 찾는다. 유출 항목은 회사마다 부호가 달라서 절댓값으로 저장한다.
- 유형·무형자산 취득과 배당금 지급은 줄을 모두 더한다 (2026-12-13). 토지·건물·기계장치처럼 나눠 적거나
  '유형자산의 취득' 옆에 '건설중인자산의 취득'을 따로 적는 회사가 있다. 첫 줄만 읽으면 한라캐스트 2025년 설비투자가 0,
  '기타유형자산의 취득' 한 줄만 읽던 회사는 실제보다 작게 잡혔다. 줄마다 절댓값으로 더한다(같은 표 안에서도 부호가 섞인
  회사가 있다). '유형자산의 취득'처럼 합계 이름인 줄이 나머지 줄의 합과 같으면(머리 줄) 그 줄만 쓴다.
  배당은 영업활동으로 분류한 '배당금지급(영업)'도 읽는다(DB하이텍 2023~2025년이 0 이었다). 비지배지분·종속기업·
  신종자본증권 배당과 사용권자산·회원권 취득, 따로 적은 투자부동산 취득은 넣지 않는다('유형자산및투자부동산의 취득'처럼
  묶어 적은 줄은 나눌 수 없어 그대로 넣는다). 계정명 앞의 번호(12. 가. (4) 5))는 떼고 맞춘다.
  한계: 연결 현금흐름표에 '배당의 지급' 한 줄만 있으면 자회사가 다른 주주에게 준 배당과 가를 수 없다(CJ대한통운 2020·2022).
- 현금흐름표 값(thstrm_amount)은 분기·반기 보고서에서도 연초부터 누적이다 → TTM = 직전 사업보고서 + 올해 누적 − 작년 같은 기간 누적.
- 연결(CFS)을 먼저, 없으면(013) 별도(OFS).
- 저장: raw/dart/cf/<연도>_<보고서>.csv. 자료가 없는 회사는 item='_none' 한 줄로 남겨 다시 묻지 않는다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from src import config
from src.data import dart_fin as f

ITEMS_BY_ID = {
    "ifrs-full_CashFlowsFromUsedInOperatingActivities": "ocf",
    "ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": "capex_ppe",
    "ifrs-full_PurchaseOfPropertyPlantAndEquipment": "capex_ppe",
    "dart_PurchaseOfLand": "capex_ppe",
    "dart_PurchaseOfBuildings": "capex_ppe",
    "dart_PurchaseOfStructure": "capex_ppe",
    "dart_PurchaseOfMachinery": "capex_ppe",
    "dart_PurchaseOfVehicles": "capex_ppe",
    "dart_PurchaseOfOfficeEquipment": "capex_ppe",
    "dart_PurchaseOfFixturesAndFittings": "capex_ppe",
    "dart_PurchaseOfConstructionInProgress": "capex_ppe",
    "dart_PurchaseOfOtherPropertyPlantAndEquipment": "capex_ppe",
    "ifrs-full_PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities": "capex_int",
    "ifrs-full_PurchaseOfIntangibleAssets": "capex_int",
    "dart_PurchaseOfIntangibleAssetsOtherThanGoodwill": "capex_int",
    "dart_PurchaseOfComputerSoftware": "capex_int",
    "dart_PurchaseOfCopyrightsPatentsAndOtherIndustrialPropertyRightsServiceAndOperatingRights": "capex_int",
    "dart_PurchaseOfIntangibleAssetsUnderDevelopment": "capex_int",
    "dart_PurchaseOfOtherIntangibleAssets": "capex_int",
    "ifrs-full_DividendsPaidClassifiedAsFinancingActivities": "div_paid",
    "ifrs-full_DividendsPaidClassifiedAsOperatingActivities": "div_paid",
    "ifrs-full_DividendsPaid": "div_paid",
    "ifrs-full_DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities": "div_paid",
    "ifrs-full_DividendsPaidToEquityHoldersOfParent": "div_paid",
    "ifrs-full_DividendsRecognisedAsDistributionsToOwnersOfParent": "div_paid",  # 한국타이어앤테크놀로지 2023~2024 (현금흐름표 줄)
    "dart_AcquisitionOfTreasuryShares": "buyback",
    "ifrs-full_PaymentsToAcquireOrRedeemEntitysShares": "buyback",
}
# 자체 계정(표준 ID 없음)일 때 계정명. 공백과 앞 번호를 지운 이름 전체가 맞아야 한다(소계·하위 줄을 잘못 잡지 않게).
_PPE = (r"(기타의?)?(유형자산|토지|건물|구축물|기계장치|차량운반구|선박|공구와?기구|공구와?비품|공기구와?비품|공구기구와비품"
        r"|기구비품|집기비품|집기|비품|사무용비품|시설장치|금형|실험기구|연구개발시설|건설중인자산|건설중인유형자산|건설중인자산\(유형자산\))")
_INT = (r"(기타의?)?(무형자산|산업재산권|특허권|컴퓨터소프트웨어|소프트웨어|개발비|건설중인무형자산|건설중인자산\(무형(자산)?\))")
ITEMS_BY_NAME = [
    (re.compile(r"영업활동(으로인한|에서발생한|으로부터의)?(순)?현금(흐름)?(유입|유출입|유입\(유출\))?(액)?(합계)?"), "ocf"),
    (re.compile(r"(유ㆍ무형자산|유·무형자산|유형자산및투자부동산|투자부동산및유형자산)의?(취득|증가)(으로인한현금유출)?(액)?"), "capex_ppe"),
    (re.compile(_PPE + r"의?(취득|증가)(으로인한현금유출)?(액)?"), "capex_ppe"),
    (re.compile(_INT + r"의?(취득|증가)(으로인한현금유출)?(액)?"), "capex_int"),
    (re.compile(r"(현금|보통주|우선주|연차|중간|분기|결산)?배당금?의?(지급|지급액)(\((영업|재무)\))?(으로인한현금유출액?)?"
                r"|현금배당금?|(재무|영업)활동으로분류된배당금의?지급|주주에대한배당금?의?지급|지배기업의?소유주에게지급한배당금"), "div_paid"),
    (re.compile(r"자기주식의?(취득|취득으로인한현금유출)(액)?"), "buyback"),
]
# 계정명 앞 번호: 1. 12. 가. 자. (4) 5) Ⅰ. I.
_PREFIX = re.compile(r"^([0-9]+[.)]|\([0-9]+\)|[가나다라마바사아자차카타파하][.)]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\.|[IVX]+\.)")
# 표준 ID 는 맞는데 이름이 다른 것을 말하는 줄 (실제 공시: '종속기업의 배당금 지급', '기타투자자산의 취득', '회원권의 취득',
# 구축물 ID 의 '단기보증금의 증가', 건설중인무형자산 ID 의 '선급금고정자산의 증가', 배당금 지급 ID 의 '배당금의 수취').
# '리스'·'관련'은 '유형자산의 취득(리스 제외)' 같은 정상 이름에도 들어가 넣지 않았다.
# 이름으로 찾는 줄은 이름 전체가 맞아야 해서 따로 거를 필요가 없다.
_NOT = {
    "div_paid": re.compile(r"비지배|종속기업|소수주주|신종자본|수취|수익|수입|수령|미지급"),
    "capex_ppe": re.compile(r"투자자산|회원권|사용권|보증금|선급|처분|미지급|미수|환입|환급"),
    "capex_int": re.compile(r"회원권|보증금|선급|처분|미지급|미수|환입|환급"),
}
# ID 로 찾은 줄도 이름에 이 말이 있어야 넣는다. 에프에스티 2016~2020 은 '영업으로창출된현금흐름' 줄에
# 영업활동 배당금 지급 ID 를 붙여 배당이 12억 → 196억원으로 잡혔다.
_NEED = {
    "div_paid": re.compile(r"배당"),
    "capex_ppe": re.compile(r"취득|증가|구입|매입|투자|지출|유출"),
    "capex_int": re.compile(r"취득|증가|구입|매입|투자|지출|유출|개발"),
}
# 합계 이름: 이 이름의 줄이 나머지 줄의 합과 같을 때만 머리 줄로 본다
_HEAD = re.compile(r"(유형자산|무형자산|유[ㆍ·]무형자산|유형자산및투자부동산|투자부동산및유형자산)의?(취득|증가)(으로인한현금유출)?(액)?"
                   r"|(현금)?배당금?의?(지급|지급액)(\((영업|재무)\))?")
# ID 가 다른 항목을 말하면 이름이 비슷해도 넣지 않는다
_NOT_ID = re.compile(r"Noncontrolling|HybridBond|DividendsReceived")
SUM_ITEMS = {"capex_ppe", "capex_int", "div_paid"}
RULES = "2026-12-14"  # 읽는 규칙을 바꾸면 날짜를 바꾼다. collect_cf.py --refetch 가 이 날짜로 다 받은 보고서를 건너뛴다
OUTFLOW = {"capex_ppe", "capex_int", "div_paid", "buyback"}
OWN_IDS = {"ifrs-full_ProfitLossAttributableToOwnersOfParent": "ni_own", "ifrs-full_EquityAttributableToOwnersOfParent": "eq_own"}
COLS = ["corp_code", "stock_code", "rcept_no", "fs", "item", "value"]


def cf_dir() -> Path:
    return config.DATA / "raw" / "dart" / "cf"


def path(year: int, reprt: str) -> Path:
    return cf_dir() / f"{year}_{reprt}.csv"


def _std_id(account_id) -> str:
    """2018년 이전 공시는 표준 계정 ID 접두어가 'ifrs_' 다 (이후 'ifrs-full_')."""
    return re.sub(r"^ifrs_", "ifrs-full_", str(account_id or "").strip())


def _name(account_nm) -> str:
    return _PREFIX.sub("", re.sub(r"\s+", "", str(account_nm or "")))


def classify(account_id, account_nm) -> str | None:
    """현금흐름표 한 줄 → 항목 이름 또는 None. ID 로 먼저, 없으면 이름으로. 이름에 빼는 말이 있으면 None."""
    nm = _name(account_nm)
    sid = _std_id(account_id)
    if _NOT_ID.search(sid):
        return None  # 비지배지분 배당을 '배당금의 지급'이라고만 적은 회사
    item = ITEMS_BY_ID.get(sid)
    if item == "capex_ppe" and "무형" in nm and not re.search(r"유[ㆍ·]?무형", nm):
        item = "capex_int"  # 건설중인무형자산의 취득을 건설중인자산 ID 로 적은 회사
    if item:
        if item in _NOT and _NOT[item].search(nm):
            return None
        return None if item in _NEED and not _NEED[item].search(nm) else item
    return next((k for rx, k in ITEMS_BY_NAME if rx.fullmatch(nm)), None)


def _total(lines: dict) -> float:
    """{(이름, 값): 값} → 줄마다 절댓값의 합. 합계 이름인 줄이 나머지 줄의 합과 같으면(0.1% 안) 머리 줄이라 그 줄만 쓴다."""
    vals = [(nm, abs(v)) for (nm, _), v in lines.items()]
    s = sum(v for _, v in vals)
    if len(vals) >= 2:
        for nm, v in vals:
            if v and _HEAD.fullmatch(nm) and abs((s - v) - v) <= 0.001 * v:
                return v
    return s


def parse(items: list[dict], corp: str, stock: str, fs: str, reprt: str = "11011") -> pd.DataFrame:
    """전체 재무제표 응답 list → 현금흐름 항목 + 지배주주 순이익·자본.
    유형·무형자산 취득과 배당금 지급은 해당 줄을 모두 더하고(같은 이름·같은 값이 겹치면 한 번), 나머지는 항목마다 첫 줄."""
    out, seen = [], set()
    sums: dict[str, dict] = {}
    for it in items:
        sj = it.get("sj_div")
        own = OWN_IDS.get(_std_id(it.get("account_id")))
        if own and own not in seen and ((own == "ni_own" and sj in ("IS", "CIS")) or (own == "eq_own" and sj == "BS")):
            # 손익은 분기·반기 보고서에서 thstrm 이 3개월이라 누적(thstrm_add)을 쓴다
            raw = it.get("thstrm_add_amount") if own == "ni_own" and reprt in ("11012", "11014") else it.get("thstrm_amount")
            val = f._num(raw)
            if val == val:
                seen.add(own)
                out.append({"corp_code": corp, "stock_code": stock, "rcept_no": it.get("rcept_no"), "fs": fs, "item": own, "value": val})
            continue
        if sj != "CF":
            continue
        item = classify(it.get("account_id"), it.get("account_nm"))
        if not item or item in seen:
            continue
        v = f._num(it.get("thstrm_amount"))
        if v != v:
            continue
        if item in SUM_ITEMS:
            s = sums.setdefault(item, {"rcept_no": it.get("rcept_no"), "lines": {}})
            s["lines"].setdefault((_name(it.get("account_nm")), v), v)
            continue
        seen.add(item)
        out.append({"corp_code": corp, "stock_code": stock, "rcept_no": it.get("rcept_no"), "fs": fs,
                    "item": item, "value": abs(v) if item in OUTFLOW else v})
    for item, s in sums.items():
        out.append({"corp_code": corp, "stock_code": stock, "rcept_no": s["rcept_no"], "fs": fs,
                    "item": item, "value": _total(s["lines"])})
    return pd.DataFrame(out, columns=COLS)


def fetch_one(corp: str, stock: str, year: int, reprt: str) -> pd.DataFrame:
    """연결 → 없으면 별도. 둘 다 없으면 '_none' 한 줄."""
    for fs in ("CFS", "OFS"):
        j = f._get("fnlttSinglAcntAll.json", {"corp_code": corp, "bsns_year": str(year), "reprt_code": reprt, "fs_div": fs})
        if str(j.get("status")) == "000":
            d = parse(list(j.get("list") or []), corp, stock, fs, reprt)
            if len(d):
                return d
    return pd.DataFrame([{"corp_code": corp, "stock_code": stock, "rcept_no": "", "fs": "", "item": "_none", "value": float("nan")}],
                        columns=COLS)


def load(year: int, reprt: str) -> pd.DataFrame:
    p = path(year, reprt)
    if not p.exists():
        return pd.DataFrame(columns=COLS)
    return pd.read_csv(p, dtype={"corp_code": str, "stock_code": str, "rcept_no": str}, encoding="utf-8-sig")


def save(year: int, reprt: str, df: pd.DataFrame) -> None:
    p = path(year, reprt)
    p.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(p, index=False, encoding="utf-8-sig")


def load_all() -> pd.DataFrame:
    """(year, q, corp_code, stock_code, rcept_no, rcept_dt, fs, item, value). '_none' 줄은 뺀다."""
    parts = []
    for p in sorted(cf_dir().glob("*.csv")) if cf_dir().exists() else []:
        y, r = p.stem.split("_")
        d = pd.read_csv(p, dtype={"corp_code": str, "stock_code": str, "rcept_no": str}, encoding="utf-8-sig")
        d = d[d["item"] != "_none"]
        if d.empty:
            continue
        d["year"], d["q"] = int(y), f.REPORTS[r]
        parts.append(d)
    if not parts:
        return pd.DataFrame(columns=["year", "q", *COLS, "rcept_dt"])
    df = pd.concat(parts, ignore_index=True)
    df["stock_code"] = df["stock_code"].str.zfill(6)
    df["rcept_dt"] = pd.to_datetime(df["rcept_no"].str[:8], format="%Y%m%d", errors="coerce")
    return df
