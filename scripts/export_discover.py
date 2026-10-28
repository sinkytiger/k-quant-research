"""발굴 탭 데이터북 (엑셀): outputs/discover_<날짜>.xlsx

  python scripts/export_discover.py

시트: 점수판 · 10년 재무 · 주주환원·IR 공시 · 지표 정의. 대시보드와 같은 계산(src/discover.py)을 쓴다.
"""
from __future__ import annotations

import sys

import _boot  # noqa: F401
import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from src import cli, config, discover

HEAD = {
    "code": "종목코드", "name": "종목명", "market": "시장", "sector": "업종", "mcap": "시가총액(억원)", "total": "종합 점수",
    "g_꾸준함": "꾸준함 점수", "g_현금": "현금 점수", "g_가치": "가치 점수", "g_환원": "환원 점수",
    "roe_avg": "10년 평균 ROE", "roe_min": "10년 최저 ROE", "loss_years": "적자 연도 수", "rev_cagr": "매출 연평균 성장률",
    "opm_sd": "영업이익률 표준편차", "debt": "부채비율", "fcf_pos": "FCF 흑자 연도 비율", "cash_conv": "이익의 현금 전환율(배)",
    "per": "PER(배)", "pbr": "PBR(배)", "roe_ttm": "ROE(최근 4분기)", "fcf_yield": "FCF 수익률", "sh_yield": "주주환원 수익률",
    "div_streak": "배당 연속 연수", "payout_3y": "3년 배당성향", "buyback_3y": "3년 자사주 취득 결정(건)", "cancel_3y": "3년 주식 소각 결정(건)",
    "ir_1y": "1년 IR 공시(건)", "last_ir": "최근 IR 공시일", "val_basis": "PER·PBR 기준", "cf_label": "현금흐름 기준",
    "years": "재무 연수", "last_year": "최근 사업연도", "fin": "금융업",
}
PCT = {"roe_avg", "roe_min", "rev_cagr", "opm_sd", "debt", "fcf_pos", "roe_ttm", "fcf_yield", "sh_yield", "payout_3y"}


def fmt_sheet(ws, df: pd.DataFrame, pct_cols: set[str] = frozenset(), width: dict | None = None) -> None:
    hdr = PatternFill("solid", fgColor="1F3A5F")
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), hdr
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.freeze_panes = "C2"
    ws.row_dimensions[1].height = 32
    for j, col in enumerate(df.columns, 1):
        L = get_column_letter(j)
        ws.column_dimensions[L].width = (width or {}).get(col, 12)
        if col in pct_cols:
            for cell in ws[L][1:]:
                cell.number_format = "0.0%"
        elif pd.api.types.is_float_dtype(df[col]):
            for cell in ws[L][1:]:
                cell.number_format = "#,##0.0"


def main() -> int:
    log = cli.setup("export_discover")
    fin, cf, fl, info, asof = discover.load_inputs()
    res = discover.build(fin, cf, fl, info, asof)
    df = res["rows"].reset_index()
    df["mcap"] = (df["mcap"] / 1e8).round(0)
    cols = [c for c in HEAD if c in df.columns]
    board = df[cols].sort_values("total", ascending=False, na_position="last")
    board_k = board.rename(columns=HEAD)

    hist = []
    for code, h in res["hist"].items():
        for i, y in enumerate(h["y"]):
            hist.append({"종목코드": code, "종목명": info.at[code, "name"], "사업연도": y, "매출액(억원)": h["rev"][i], "영업이익(억원)": h["op"][i],
                         "순이익(억원)": h["ni"][i], "ROE": h["roe"][i], "영업현금흐름(억원)": h["ocf"][i], "FCF(억원)": h["fcf"][i],
                         "배당금 지급(억원)": h["div"][i], "자기주식 취득(억원)": h["bb"][i]})
    hist = pd.DataFrame(hist)
    ev = pd.DataFrame([{"종목코드": code, "종목명": info.at[code, "name"], "접수일": d, "구분": k, "공시명": n, "접수번호": no,
                        "링크": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={no}"}
                       for code, es in res["events"].items() for d, k, n, no in es])
    defs = pd.DataFrame([{"묶음": g, "지표": n, "방향": "높을수록 좋음" if hi else "낮을수록 좋음", "금융업": "쓰지 않음" if fx else "씀"}
                         for _, g, n, hi, fx in discover.METRICS])
    notes = pd.DataFrame({"설명": [
        f"기준일 {asof:%Y-%m-%d} (시가총액). 대상: 오늘 기준 KOSPI200·KOSDAQ150 {len(info)}종목.",
        "점수 = 대상 종목 안 백분위(0~100). 묶음 점수 = 지표 백분위 평균(절반 이상 있을 때), 종합 = 묶음 점수 평균(세 묶음 이상).",
        "손익·재무상태: DART 주요계정(연결 우선). 지배주주 순이익·자본이 있는 해·분기는 그 값을 쓴다(DART 전체 재무제표).",
        "FCF = 영업활동현금흐름 − 유형자산 취득 − 무형자산 취득. TTM = 직전 사업보고서 + 올해 누적 − 작년 같은 기간 누적.",
        "주주환원 수익률 = (배당금 지급 + 자기주식 취득, 현금흐름표) ÷ 보통주 시가총액. 우선주 배당·연결 자회사 배당이 섞일 수 있다.",
        "금융사(은행·카드·증권·보험·금융지주 등)는 현금 묶음·FCF 수익률·부채비율을 쓰지 않는다.",
        "점수는 순위일 뿐 기대수익이 아니다. 사전 등록 검증(fin_factor_v1·fin_bt_v1)에서 이 지표로 만든 전략은 채택 기준을 넘지 못했다. 매매 권유가 아니다.",
    ]})
    out = config.OUTPUTS / f"discover_{asof:%Y%m%d}.xlsx"
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        board_k.to_excel(xw, sheet_name="점수판", index=False)
        fmt_sheet(xw.sheets["점수판"], board_k, {HEAD[c] for c in PCT}, {"종목명": 16, "업종": 12, "PER·PBR 기준": 18, "현금흐름 기준": 14})
        hist.to_excel(xw, sheet_name="10년 재무", index=False)
        fmt_sheet(xw.sheets["10년 재무"], hist, {"ROE"}, {"종목명": 16})
        ev.to_excel(xw, sheet_name="주주환원·IR 공시", index=False)
        fmt_sheet(xw.sheets["주주환원·IR 공시"], ev, set(), {"종목명": 16, "공시명": 44, "접수번호": 16, "링크": 60})
        defs.to_excel(xw, sheet_name="지표 정의", index=False)
        fmt_sheet(xw.sheets["지표 정의"], defs, set(), {"지표": 22, "방향": 14})
        notes.to_excel(xw, sheet_name="읽는 법", index=False)
        xw.sheets["읽는 법"].column_dimensions["A"].width = 120
    log.info("데이터북: %s (점수판 %d종목, 10년 재무 %d행, 공시 %d건)", out, len(board), len(hist), len(ev))
    return 0


if __name__ == "__main__":
    sys.exit(main())
