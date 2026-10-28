"""DART 현금흐름 (OpenDART 단일회사 전체 재무제표 fnlttSinglAcntAll, 회사·보고서마다 한 번).

- 주요계정 API(dart_fin)에는 현금흐름이 없어서 따로 받는다. 대상은 현재 KOSPI200·KOSDAQ150 (발굴 탭).
- 받는 항목: 영업활동현금흐름(ocf), 유형자산 취득(capex_ppe), 무형자산 취득(capex_int), 배당금 지급(div_paid), 자기주식 취득(buyback).
  같은 응답에서 지배주주 순이익(ni_own, 누적)·지배주주 자본(eq_own)도 받는다 — 주요계정의 순이익·자본은 비지배지분을 포함해
  금융 자회사가 큰 지주사의 PER·PBR 이 크게 낮아 보인다(예: 한화 PBR 0.09).
  표준 계정 ID 로 먼저 찾고, 회사가 자체 계정을 쓰면 계정명으로 찾는다. 유출 항목은 회사마다 부호가 달라서 절댓값으로 저장한다.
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
    "ifrs-full_PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities": "capex_int",
    "ifrs-full_PurchaseOfIntangibleAssets": "capex_int",
    "ifrs-full_DividendsPaidClassifiedAsFinancingActivities": "div_paid",
    "ifrs-full_DividendsPaid": "div_paid",
    "ifrs-full_DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities": "div_paid",
    "ifrs-full_DividendsPaidToEquityHoldersOfParent": "div_paid",
    "dart_PurchaseOfOtherPropertyPlantAndEquipment": "capex_ppe",
    "dart_AcquisitionOfTreasuryShares": "buyback",
    "ifrs-full_PaymentsToAcquireOrRedeemEntitysShares": "buyback",
}
# 자체 계정(표준 ID 없음)일 때 계정명. 공백을 지운 이름 전체가 맞아야 한다(소계·하위 줄을 잘못 잡지 않게).
ITEMS_BY_NAME = [
    (re.compile(r"(Ⅰ\.|I\.|1\.)?영업활동(으로인한|에서발생한|으로부터의)?(순)?현금(흐름)?(유입|유출입|유입\(유출\))?(액)?(합계)?"), "ocf"),
    (re.compile(r"(기타)?유형자산(및투자부동산)?의?(취득|증가)(으로인한현금유출)?(액)?"), "capex_ppe"),
    (re.compile(r"무형자산의?(취득|증가)(으로인한현금유출)?(액)?"), "capex_int"),
    (re.compile(r"(현금)?배당금의?(지급|지급액)"), "div_paid"),
    (re.compile(r"자기주식의?(취득|취득으로인한현금유출)(액)?"), "buyback"),
]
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


def parse(items: list[dict], corp: str, stock: str, fs: str, reprt: str = "11011") -> pd.DataFrame:
    """전체 재무제표 응답 list → 현금흐름 항목 + 지배주주 순이익·자본 (항목마다 첫 줄)."""
    out, seen = [], set()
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
        item = ITEMS_BY_ID.get(_std_id(it.get("account_id")))
        if not item:
            nm = re.sub(r"\s+", "", str(it.get("account_nm", "")))
            item = next((k for rx, k in ITEMS_BY_NAME if rx.fullmatch(nm)), None)
        if not item or item in seen:
            continue
        v = f._num(it.get("thstrm_amount"))
        if v != v:
            continue
        seen.add(item)
        out.append({"corp_code": corp, "stock_code": stock, "rcept_no": it.get("rcept_no"), "fs": fs,
                    "item": item, "value": abs(v) if item in OUTFLOW else v})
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
