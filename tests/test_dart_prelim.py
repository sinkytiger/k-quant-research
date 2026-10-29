"""DART 잠정실적 원문 파서: 2026년 서식(실적기간 표·7칸)과 예전 서식(머리글 기간·5칸), 증감률·전환·단위 검증, 공시 고르기."""
import io
import zipfile

import pandas as pd
import pytest

from src.data import dart_fin as f
from src.data import dart_prelim as P


def td(text, colspan=1, rowspan=1):
    return f'<td colspan="{colspan}" rowspan="{rowspan}"> <span style="width:80px;">{text}</span> </td>'


def tr(*cells):
    return "<tr>" + "".join(c if c.startswith("<td") else td(c) for c in cells) + "</tr>"


PERIOD_TABLE = ('<table id="XFormD1_Form0_Table0"><tbody>' + tr(td("실적기간", 4))
                + tr("당기실적", "2026-07-01", "~", "2026-09-30") + tr("전기실적", "2026-04-01", "~", "2026-06-30")
                + tr("전년동기실적", "2025-07-01", "~", "2025-09-30") + tr("당기누계실적", "2026-01-01", "~", "2026-09-30")
                + tr("전년동기누적실적", "2025-01-01", "~", "2025-09-30") + "</tbody></table>")


def new_doc(rows, unit="억원", title="1. 연결실적내용", extra_before=""):
    """2026년 서식: 항목마다 (라벨, 당해 7칸, 누계 7칸)."""
    body = (tr(td("※ 동 정보는 잠정치로서 향후 확정치와는 다를 수 있음.", 9)) + tr(td(title, 4), td(f"단위 : {unit}, %", 5))
            + tr(td("구분", 2, 2), "당기실적", "전기실적", td("전기대비", 2), "전년동기실적", td("전년동기대비", 2))
            + tr("('26.3분기)", "('26.2분기)", "증감율(%)", "흑자적자전환여부", "('25.3분기)", "증감율(%)", "흑자적자전환여부"))
    for label, dang, nu in rows:
        body += tr(td(label, 1, 2), "당해실적", *dang) + tr("누계실적", *nu)
    body += tr(td("-", 2), *["-"] * 7)
    return f"<html><body>{extra_before}{PERIOD_TABLE}<table id='XFormD1_Form0_RepeatTable0'><tbody>{body}</tbody></table></body></html>"


CARD = new_doc([
    ("매출액", ["11,823", "11,775", "0.4", "-", "10,078", "17.3", "-"], ["36,456", "-", "-", "-", "33,325", "9.4", "-"]),
    ("영업이익", ["1,871", "2,086", "-10.3", "-", "2,136", "-12.4", "-"], ["6,057", "-", "-", "-", "6,590", "-8.1", "-"]),
    ("법인세비용차감전계속사업이익", ["1,889", "2,090", "-9.6", "-", "2,155", "-12.4", "-"], ["6,100", "-", "-", "-", "6,644", "-8.2", "-"]),
    ("당기순이익", ["1,398", "1,542", "-9.3", "-", "1,617", "-13.5", "-"], ["4,503", "-", "-", "-", "4,973", "-9.5", "-"]),
    ("지배기업 소유주지분 순이익", ["1,398", "1,542", "-9.3", "-", "1,617", "-13.5", "-"], ["4,503", "-", "-", "-", "4,973", "-9.5", "-"]),
])


def old_doc(rows, labels=("(2015년 3분기)", "(2015년 2분기 )", "(2014년 3분기 )"), unit="백만원"):
    """예전 서식: 실적기간 표 없음, 5칸(전환 칸 없음), 단위가 구분 칸에."""
    body = (tr(td("※ 동 정보는 잠정치로서 향후 확정치와는 다를 수 있음.", 7)) + tr(td("1. 실적내용", 7))
            + tr(td(f"구분(단위 : {unit}, %)", 2, 2), "당기실적", "전기실적", td("전기대비증감율(%)", 1, 2), "전년동기실적", td("전년동기대비증감율(%)", 1, 2))
            + tr(*labels))
    for label, dang, nu in rows:
        body += tr(td(label, 1, 2), "당해실적", *dang) + tr("누계실적", *nu)
    return f"<html><body><table id='XFormD29_Form0_RepeatTable0'><tbody>{body}</tbody></table></body></html>"


OLD = old_doc([
    ("매출액", ["55,807", "53,656", "+4.01", "50,509", "+10.49"], ["160,995", "105,189", "-", "151,123", "+6.53"]),
    ("영업이익", ["10,164", "10,068", "+0.95", "8,066", "+26.01"], ["29,528", "19,365", "-", "25,785", "+14.52"]),
    ("법인세비용차감전순이익", ["9,479", "9,780", "-3.08", "7,869", "+20.46"], ["28,398", "18,919", "-", "24,887", "+14.11"]),
    ("당기순이익", ["7,291", "7,165", "+1.76", "5,810", "+25.49"], ["21,049", "13,758", "-", "18,189", "+15.72"]),
])


def zipped(html: str, enc="utf-8") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("20261027800045.xml", html.encode(enc))
    return buf.getvalue()


def by(rows, item, basis="당해"):
    return next(r for r in rows if r["item"] == item and r["basis"] == basis)


def test_new_format_values_units_periods():
    p = P.parse_html(CARD)
    assert p["status"] == "ok" and p["unit"] == "억원" and not p["flags"]
    assert p["periods"]["cur"] == ("2026-07-01", "2026-09-30") and p["periods"]["cum"] == ("2026-01-01", "2026-09-30")
    assert {r["item"] for r in p["rows"]} == set(P.ITEMS) and len(p["rows"]) == 10
    rev = by(p["rows"], "revenue")
    assert (rev["cur"], rev["prev"], rev["yoy"], rev["yoy_rate"]) == (11823, 11775, 10078, 17.3)
    cum = by(p["rows"], "ni", "누계")
    assert cum["cur"] == 4503 and cum["yoy"] == 4973 and cum["prev"] != cum["prev"]  # 누계 줄 전기 칸은 '-'
    assert by(p["rows"], "ni_owner")["label"] == "지배기업 소유주지분 순이익"


def test_old_format_five_columns_and_header_periods():
    p = P.parse_html(OLD)
    assert p["status"] == "ok" and p["unit"] == "백만원" and not p["flags"]
    assert p["periods"]["cur"] == ("2015-07-01", "2015-09-30") and p["periods"]["yoy"] == ("2014-07-01", "2014-09-30")
    assert p["periods"]["src"][0] == "머리글"
    pre = by(p["rows"], "pretax")
    assert pre["label"] == "법인세비용차감전순이익" and pre["yoy_rate"] == 20.46 and pre["yoy_turn"] == ""
    assert by(p["rows"], "revenue", "누계")["prev"] == 105189  # 예전 서식 누계 줄 전기 = 전기 누계


def test_old_format_turn_written_in_rate_cell():
    p = P.parse_html(old_doc([("당기순이익", ["2,900", "3,239", "-10.5", "-1,942", "흑자전환"], ["-"] * 5)]))
    r = by(p["rows"], "ni")
    assert r["yoy_turn"] == "흑자전환" and r["yoy_rate"] != r["yoy_rate"] and r["flags"] == ""


def test_rate_mismatch_is_flagged():
    """증감률을 당기 값으로 나눈 사례(원문 9.0, 계산 9.8)."""
    html = new_doc([("매출액", ["138,559", "126,153", "9.0", "-", "113,113", "18.0", "-"], ["-"] * 7)], unit="백만원")
    p = P.parse_html(html)
    r = by(p["rows"], "revenue")
    assert set(r["flags"].split(";")) == {"rate_prev", "rate_yoy"}
    assert round(r["yoy_rate_calc"], 1) == 22.5


def test_rate_tolerates_rounding_of_coarse_units():
    # 억원 반올림: 원 단위로 계산한 증감률(대한항공 "증감율은 원 단위 금액 기준")
    assert P.rate_ok("912.2", 9297, 919) is True
    assert P.rate_ok("25.8", 50448, 40085) is True
    assert P.rate_ok("-42", 250568, 431037) is True and P.rate_ok("-42.0", 250568, 431037) is False
    assert P.rate_ok("-", 1, 2) is None and P.rate_ok("10", 5, 0) is None
    # 둘 다 적자면 (a-b)/b 로 쓴 회사도 받는다
    assert P.rate_ok("50.0", -150, -100) is True and P.rate_ok("-50.0", -150, -100) is True


def test_turn_flags():
    html = new_doc([("영업이익", ["-2,137", "24,243", "-", "흑자전환", "18,846", "-", "적자전환"], ["-"] * 7)], unit="백만원")
    r = by(P.parse_html(html)["rows"], "op")
    assert r["flags"] == "turn_prev" and r["yoy_turn"] == "적자전환"


def test_monthly_sales_only_doc_is_empty():
    rows = [(nm, ["-"] * 7, ["-"] * 7) for nm in ("매출액", "영업이익", "법인세비용차감전계속사업이익", "당기순이익")]
    p = P.parse_html(new_doc(rows, unit="백만원", title="1. 실적내용"))
    assert p["status"] == "empty" and p["rows"] == []
    assert P.parse_html("<html><body><table><tr><td>정정일자</td></tr></table></body></html>")["status"] == "no_table"


@pytest.mark.parametrize("txt,val", [("1,234", 1234), ("-973", -973), ("△973", -973), ("(1,000)", -1000),
                                     ("+17.11", 17.11), ("12.5%", 12.5)])
def test_num(txt, val):
    assert P.num(txt) == val


def test_num_blank_and_garbage():
    assert P.num("-") != P.num("-") and P.num("") != P.num("")
    with pytest.raises(ValueError):
        P.num("흑자전환")


@pytest.mark.parametrize("label,want", [
    ("(2024.7.1~ 2024.9.30)", ("2024-07-01", "2024-09-30")),
    ("(2015년 3분기)", ("2015-07-01", "2015-09-30")),
    ("('22.2Q)", ("2022-04-01", "2022-06-30")),
    ("(26.3Q)", ("2026-07-01", "2026-09-30")),
    ("2017년4분기", ("2017-10-01", "2017-12-31")),
    ("3Q25", ("2025-07-01", "2025-09-30")),
    ("(2023년)", ("2023-01-01", "2023-12-31")),
    ("(26.09)", ("2026-09-01", "2026-09-30")),
    ("(2026.9월)", ("2026-09-01", "2026-09-30")),
    ("(2015.07~09)", ("2015-07-01", "2015-09-30")),
    ("(2016.4.1 ~ 6.30 )", ("2016-04-01", "2016-06-30")),
    ("(16.1.1~16.3)", ("2016-01-01", "2016-03-31")),
    ("(15년도2분기)", ("2015-04-01", "2015-06-30")),
    ("( 2022-4Q )", ("2022-10-01", "2022-12-31")),
    ("('20.Q2 )", ("2020-04-01", "2020-06-30")),
    ("(Q1.'25 )", ("2025-01-01", "2025-03-31")),
    ("(18년 반기)", ("2018-01-01", "2018-06-30")),
    ("(2020 하반기)", ("2020-07-01", "2020-12-31")),
    ("(18.2월누계)", None),
    ("(6~12월)", None),
    ("(-)", None),
])
def test_label_period(label, want):
    assert P.label_period(label) == want


def test_header_period_typo_is_fixed_and_flagged():
    """LG이노텍 2023.7.26: 2분기 공시인데 당기 머리글만 '23.3Q → 전기('23.1Q)·전년동기('22.2Q)로 당기를 2분기로 고친다."""
    html = old_doc([("매출액", ["3,907,209", "4,375,862", "-10.71", "3,702,583", "5.53"], ["-"] * 5)], labels=("('23.3Q)", "('23.1Q)", "('22.2Q)"))
    doc, _ = P.parse_doc(meta("20230726800371"), zipped(html))
    assert (doc["cur_start"], doc["cur_end"]) == ("2023-04-01", "2023-06-30") and doc["flags"] == "period_label"
    per = {"cur": ("2026-07-01", "2026-09-30"), "yoy": ("2025-07-01", "2025-09-30"), "src": ("표", "")}
    assert P.check_periods(dict(per), "2026-10-28") == set()
    assert P.check_periods(dict(per), "2026-09-15") == {"period_future"}


@pytest.mark.parametrize("name,want", [
    ("연결재무제표기준영업(잠정)실적(공정공시)", ("연결", False, False)),
    ("영업(잠정)실적(공정공시)", ("별도", False, False)),
    ("[기재정정]연결재무제표기준영업(잠정)실적(공정공시)", ("연결", True, False)),
    ("연결재무제표기준영업(잠정)실적(공정공시)(자회사의 주요경영사항)   ", ("연결", False, True)),
    ("[기재정정]영업(잠정)실적(공정공시)(자회사의 주요경영사항)", ("별도", True, True)),
])
def test_kind_targets(name, want):
    k = P.kind(name)
    assert (k["fs"], k["correction"], k["subsidiary"]) == want


@pytest.mark.parametrize("name", ["연결재무제표기준영업실적등에대한전망(공정공시)", "[기재정정]연결재무제표기준영업실적등에대한전망(공정공시)",
                                  "매출액또는손익구조30%(대규모법인은15%)이상변동", "분기보고서 (2026.09)"])
def test_kind_excludes_forecasts_and_others(name):
    assert P.kind(name) is None


def test_unit_flags_against_market_cap():
    rows = P.parse_html(CARD)["rows"]
    assert P.unit_flags(rows, 1e8, mcap=4.7e12) == set()
    assert P.unit_flags(rows, 1e8 * 1e4, mcap=4.7e12) == {"unit_big"}  # 단위를 1만 배 크게 읽은 경우
    assert P.unit_flags(rows, 1.0, mcap=4.7e12) == {"unit_small"}  # 억원을 원으로 읽은 경우
    assert P.unit_flags(rows, 1e8, mcap=None) == set()


def meta(rcept_no="20261027800045", name="연결재무제표기준영업(잠정)실적(공정공시)"):
    return {"rcept_no": rcept_no, "rcept_dt": pd.Timestamp(rcept_no[:8]), "corp_code": "00000001", "corp_name": "삼성카드",
            "stock_code": "029780", "report_nm": name}


def test_parse_doc_cp949_zip_and_fin_cross_check():
    fin = pd.DataFrame([{"stock_code": "029780", "fs": "CFS", "item": "ni", "value": 4973e8, "year": 2025, "reprt": "11014"},
                        {"stock_code": "029780", "fs": "CFS", "item": "revenue", "value": 33325e8, "year": 2025, "reprt": "11014"}])
    doc, vals = P.parse_doc(meta(), zipped(CARD, "cp949"), caps=None, fin=fin)
    assert doc["status"] == "ok" and doc["period"] == "분기" and doc["period_src"] == "표" and doc["flags"] == ""
    assert doc["fin_ratio"] == pytest.approx(1.0) and len(vals) == 10 and vals[0]["unit_won"] == 1e8
    doc, _ = P.parse_doc(meta(), zipped(CARD), caps=None, fin=fin.assign(value=fin["value"] / 1000))  # 정기보고서와 1000배 차이
    assert "unit_fin" in doc["flags"]


def test_subsidiary_doc_is_marked_and_skips_unit_checks():
    sub = '<table><tr><td>자회사인</td><td>신한카드</td><td>의 주요경영사항신고</td></tr></table>'
    html = CARD.replace("<body>", "<body>" + sub)
    doc, vals = P.parse_doc(meta(name="연결재무제표기준영업(잠정)실적(공정공시)(자회사의 주요경영사항)"), zipped(html))
    assert doc["subsidiary"] == "신한카드" and vals[0]["subsidiary"] == "신한카드"


def test_latest_prefers_correction():
    d = pd.DataFrame([
        {"rcept_no": "20261012800004", "corp_code": "1", "fs": "연결", "subsidiary": "", "cur_start": "2026-07-01", "cur_end": "2026-09-30", "status": "ok"},
        {"rcept_no": "20261027800047", "corp_code": "1", "fs": "연결", "subsidiary": "", "cur_start": "2026-07-01", "cur_end": "2026-09-30", "status": "ok"},
        {"rcept_no": "20261027800050", "corp_code": "1", "fs": "연결", "subsidiary": "자회사A", "cur_start": "2026-07-01", "cur_end": "2026-09-30", "status": "ok"},
    ])
    assert P.mark_latest(d)["latest"].tolist() == [False, True, True]


def test_old_correction_does_not_replace_newer_filing():
    """삼성전자 3Q26: 10-29 확정 공시(800087) 뒤에 10-08 잠정치 정정(800099)이 나와도 확정 공시가 남는다."""
    row = {"corp_code": "1", "fs": "연결", "subsidiary": "", "cur_start": "2026-07-01", "cur_end": "2026-09-30", "status": "ok"}
    d = pd.DataFrame([
        {**row, "rcept_no": "20261008800004", "rcept_dt": "2026-10-08", "orig_dt": ""},
        {**row, "rcept_no": "20261029800087", "rcept_dt": "2026-10-29", "orig_dt": ""},
        {**row, "rcept_no": "20261029800099", "rcept_dt": "2026-10-29", "orig_dt": "2026-10-08"},
    ])
    assert P.mark_latest(d)["latest"].tolist() == [False, True, False]


def test_orig_date_reads_correction_header():
    html = "<table><tr><td>2. 정정관련 공시서류제출일</td><td>2026년 10월 08일</td></tr></table>"
    assert P.orig_date(html) == "2026-10-08"
    assert P.orig_date("<p>정정 없음</p>") == ""


def test_fetch_doc_caches_and_maps_errors(tmp_data, monkeypatch):
    calls = []

    def get(path, params, binary=False, retries=3):
        calls.append(params["rcept_no"])
        return {"20261027800045": zipped(CARD),
                "20161114801590": '<?xml version="1.0"?><result><status>014</status><message>파일이 존재하지 않습니다.</message></result>'.encode(),
                "20261028000001": '<result><status>020</status><message>사용한도를 초과</message></result>'.encode()}[params["rcept_no"]]

    monkeypatch.setattr(f, "_get", get)
    assert P.fetch_doc("20261027800045").startswith(b"PK")
    P.fetch_doc("20261027800045")
    assert calls == ["20261027800045"] and P.doc_path("20261027800045").exists()  # 두 번째는 캐시
    with pytest.raises(P.PrelimError, match="014"):
        P.fetch_doc("20161114801590")
    with pytest.raises(f.DartFinError, match="한도"):
        P.fetch_doc("20261028000001")


def test_collect_save_roundtrip(tmp_data, monkeypatch):
    monkeypatch.setattr(f, "_get", lambda path, params, binary=False, retries=3: zipped(CARD) if params["rcept_no"].endswith("45") else b"<result><status>014</status></result>")
    listing = P.select(pd.DataFrame([meta(), meta("20261027800046", "연결재무제표기준영업실적등에대한전망(공정공시)"), meta("20261027800099")]))
    assert listing["rcept_no"].tolist() == ["20261027800045", "20261027800099"]
    docs, vals = P.collect(listing)
    P.save(docs, vals)
    d, v = P.load_docs(), P.load_values()
    assert d.set_index("rcept_no")["status"].to_dict() == {"20261027800045": "ok", "20261027800099": "nodoc"}
    assert (d["subsidiary"] == "").all() and (v["flags"] == "").all()  # 빈 칸은 NaN 이 아니라 빈 문자열
    lv = P.latest_values(v, d)
    assert len(lv) == 10 and set(lv["rcept_no"]) == {"20261027800045"}
    w = P.wide(lv)
    assert w.loc[0, "cur_ni"] == 1398e8 and w.loc[0, "yoy_rate_ni"] == -13.5
    P.save(docs.iloc[:1], vals)  # 다시 저장해도 겹치지 않는다
    assert len(P.load_values()) == 10 and len(P.load_docs()) == 2
