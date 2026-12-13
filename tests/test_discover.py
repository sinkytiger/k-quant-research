"""발굴 탭: 현금흐름 파싱·TTM·지배주주 기준·점수 방향."""
import numpy as np
import pandas as pd

from src import discover as d
from src.data import dart_cf


def test_parse_takes_ids_then_names_and_cumulative_owner_income():
    items = [
        {"sj_div": "IS", "account_id": "ifrs-full_ProfitLossAttributableToOwnersOfParent", "account_nm": "지배기업 소유주지분",
         "thstrm_amount": "30", "thstrm_add_amount": "100", "rcept_no": "20260814000001"},
        {"sj_div": "BS", "account_id": "ifrs-full_EquityAttributableToOwnersOfParent", "account_nm": "지배기업 소유주지분",
         "thstrm_amount": "1,000", "rcept_no": "20260814000001"},
        {"sj_div": "CF", "account_id": "ifrs-full_CashFlowsFromUsedInOperatingActivities", "account_nm": "영업활동현금흐름",
         "thstrm_amount": "200", "rcept_no": "20260814000001"},
        {"sj_div": "CF", "account_id": "-표준계정코드 미사용-", "account_nm": "유형자산의 취득", "thstrm_amount": "-80", "rcept_no": "x"},
        {"sj_div": "CF", "account_id": "-표준계정코드 미사용-", "account_nm": "유형자산의 취득 관련 미지급금 변동", "thstrm_amount": "5", "rcept_no": "x"},
    ]
    out = dart_cf.parse(items, "001", "000001", "CFS", "11012").set_index("item")["value"]
    assert out["ni_own"] == 100  # 반기 보고서: 3개월(30)이 아니라 누적(100)
    assert out["eq_own"] == 1000
    assert out["ocf"] == 200
    assert out["capex_ppe"] == 80  # 유출은 부호와 상관없이 절댓값, 비슷한 이름의 다른 줄은 잡지 않는다


def _cf(rows):
    return pd.DataFrame(rows, columns=["year", "q", "stock_code", "fs", "item", "value"])


def test_cf_table_prefers_consolidated_and_ttm_adds_ytd():
    rows = []
    for fs, scale in (("CFS", 1), ("OFS", 100)):  # 별도 값은 연결이 있으면 버려져야 한다
        rows += [(2025, 4, "A", fs, "ocf", 100 * scale), (2025, 4, "A", fs, "capex_ppe", 40 * scale),
                 (2025, 2, "A", fs, "ocf", 30 * scale), (2025, 2, "A", fs, "capex_ppe", 10 * scale),
                 (2026, 2, "A", fs, "ocf", 50 * scale), (2026, 2, "A", fs, "capex_ppe", 15 * scale),
                 (2025, 4, "A", fs, "ni_own", 60 * scale), (2025, 2, "A", fs, "ni_own", 20 * scale), (2026, 2, "A", fs, "ni_own", 35 * scale),
                 (2026, 2, "A", fs, "eq_own", 500 * scale), (2025, 2, "A", fs, "eq_own", 400 * scale)]
    ct = d.cf_table(_cf(rows))
    t, lab = d.ttm_cf(ct, "A", 2025)
    assert lab == "26.2Q TTM"
    assert t["ocf"] == 100 + 50 - 30
    assert t["fcf"] == (100 - 40) + (50 - 15) - (30 - 10)
    assert t["ni_own"] == 60 + 35 - 20
    assert (t["eq_own"], t["eq_own_prev"]) == (500, 400)


def test_ttm_falls_back_to_annual_without_prior_year_interim():
    ct = d.cf_table(_cf([(2025, 4, "A", "CFS", "ocf", 100), (2026, 2, "A", "CFS", "ocf", 50)]))
    t, lab = d.ttm_cf(ct, "A", 2025)
    assert lab == "2025 연간" and t["ocf"] == 100


def test_score_direction_loss_and_financial_exclusion():
    df = pd.DataFrame({
        "per": [5.0, 20.0, np.nan, 8.0], "loss": [False, False, True, False],
        "debt": [0.5, 2.0, 1.0, 0.1], "fin": [False, False, False, True],
        "roe_avg": [0.2, 0.05, 0.1, 0.15],
    }, index=["cheap", "pricey", "loss", "bank"])
    d.score(df)
    assert df.at["cheap", "s_per"] > df.at["pricey", "s_per"] > df.at["loss", "s_per"]  # 낮은 PER 이 좋고, 적자는 맨 아래
    assert np.isnan(df.at["bank", "s_debt"])  # 금융업은 부채비율을 쓰지 않는다
    assert df.at["cheap", "s_debt"] > df.at["pricey", "s_debt"]
    assert df.at["cheap", "s_roe_avg"] == 100


def test_filing_counts_skip_corrections_and_subsidiaries():
    fl = pd.DataFrame({
        "stock_code": ["000001"] * 5,
        "rcept_dt": pd.to_datetime(["2026-01-05", "2026-02-05", "2026-03-05", "2026-04-05", "2022-01-01"]),
        "report_nm": ["주요사항보고서(자기주식취득결정)", "[기재정정]주요사항보고서(자기주식취득결정)", "주식소각결정(자회사의 주요경영사항)",
                      "기업설명회(IR)개최(안내공시)", "주식소각결정"],
        "rcept_no": ["1", "2", "3", "4", "5"],
    })
    c, ev = d.filing_counts(fl, pd.Timestamp("2026-10-27"))
    assert c["000001"]["buyback_3y"] == 1  # 정정 공시는 한 번만
    assert c["000001"]["cancel_3y"] == 0  # 자회사 공시·3년 넘은 공시 제외
    assert c["000001"]["ir_1y"] == 1 and c["000001"]["last_ir"] == "2026-04-05"
    assert [e[0] for e in ev["000001"]] == ["2026-04-05", "2026-01-05"]


def test_parse_old_ifrs_prefix_and_account_variants():
    items = [
        {"sj_div": "IS", "account_id": "ifrs_ProfitLossAttributableToOwnersOfParent", "account_nm": "지배기업의 소유주에게 귀속되는 당기순이익", "thstrm_amount": "41"},
        {"sj_div": "CF", "account_id": "ifrs_CashFlowsFromUsedInOperatingActivities", "account_nm": "영업활동 현금흐름", "thstrm_amount": "62"},
        {"sj_div": "CF", "account_id": "-표준계정코드 미사용-", "account_nm": "유형자산및투자부동산의 취득", "thstrm_amount": "36"},
        {"sj_div": "CF", "account_id": "ifrs-full_DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities",
         "account_nm": "지배기업의 소유주에게 지급한 배당금", "thstrm_amount": "-3"},
    ]
    out = dart_cf.parse(items, "001", "000001", "CFS").set_index("item")["value"]
    assert out["ni_own"] == 41  # 2018년 이전 접두어 'ifrs_'
    assert out["ocf"] == 62
    assert out["capex_ppe"] == 36  # KT 처럼 투자부동산과 묶인 이름
    assert out["div_paid"] == 3  # 지배주주 배당만 따로 적은 회사


def test_is_financial_keeps_holding_companies_out():
    assert d.is_financial("금융", "KB금융") and d.is_financial("금융", "신한지주") and d.is_financial("금융", "카카오뱅크")
    assert d.is_financial("보험", "삼성화재") and d.is_financial("증권", "키움증권")
    assert not d.is_financial("금융", "LG") and not d.is_financial("금융", "에코프로") and not d.is_financial("금융", "오리온홀딩스")


def _cfl(acc, nm, amt):
    return {"sj_div": "CF", "account_id": acc, "account_nm": nm, "thstrm_amount": amt, "rcept_no": "r"}


def test_parse_dividends_classified_as_operating_and_skips_minority_dividends():
    # DB하이텍(2023~2025): 배당을 영업활동에 '배당금지급(영업)'으로 적었다. 예전에는 못 읽어 0 이 됐다.
    items = [_cfl("ifrs-full_CashFlowsFromUsedInOperatingActivities", "영업활동현금흐름", "300"),
             _cfl("ifrs-full_DividendsReceivedClassifiedAsOperatingActivities", "배당금수취(영업)", "9"),
             _cfl("ifrs-full_DividendsPaidClassifiedAsOperatingActivities", "배당금지급(영업)", "-56")]
    assert dart_cf.parse(items, "1", "1", "CFS").set_index("item")["value"]["div_paid"] == 56
    # 종속기업·비지배지분·신종자본증권 배당은 표준 '배당금 지급' ID 로 적혀 있어도 넣지 않는다
    items = [_cfl("ifrs-full_DividendsPaidClassifiedAsFinancingActivities", "종속기업의 배당금지급", "-4"),
             _cfl("ifrs-full_DividendsPaidToNoncontrollingInterestsClassifiedAsFinancingActivities", "배당금의 지급", "-2"),
             _cfl("dart_DividendsPaidToHybridBond", "신종자본증권의 배당", "-3"),
             _cfl("ifrs-full_DividendsPaidClassifiedAsFinancingActivities", "배당금의 지급", "-10"),
             _cfl("-표준계정코드 미사용-", "중간배당금의 지급", "-5")]
    assert dart_cf.parse(items, "1", "1", "CFS").set_index("item")["value"]["div_paid"] == 15  # 결산 10 + 중간 5
    items = [_cfl("ifrs-full_DividendsPaidToNoncontrollingInterestsClassifiedAsFinancingActivities", "비지배지분에 지급된 배당금", "7"),
             _cfl("ifrs-full_DividendsRecognisedAsDistributionsToOwnersOfParent", "지배기업의 소유주지분에 대한 배당금", "976")]
    assert dart_cf.parse(items, "1", "1", "CFS").set_index("item")["value"]["div_paid"] == 976


def test_parse_sums_split_ppe_lines_and_sibling_construction():
    # 한라캐스트 2025: '유형자산의 취득' 없이 토지·건물·금형 등으로 나눠 적었다. 예전에는 0 이었다.
    items = [_cfl("dart_PurchaseOfLand", "토지의 취득", "-100"), _cfl("dart_PurchaseOfBuildings", "건물의 취득", "-20"),
             _cfl("-표준계정코드 미사용-", "금형의 취득", "-7"), _cfl("dart_PurchaseOfConstructionInProgress", "건설중인자산의 취득", "-30"),
             _cfl("dart_PurchaseOfOtherIntangibleAssets", "회원권의 취득", "-5"),  # 회원권은 넣지 않는다
             _cfl("dart_PurchaseOfComputerSoftware", "소프트웨어의 취득", "-1"),
             _cfl("dart_PurchaseOfFinanceLeaseAssets", "사용권자산의 취득", "-9")]  # ID 가 없는 항목은 그대로 빠진다
    out = dart_cf.parse(items, "1", "1", "CFS").set_index("item")["value"]
    assert out["capex_ppe"] == 157 and out["capex_int"] == 1
    # '유형자산의 취득' 옆에 '건설중인유형자산의 취득'을 따로 적은 회사: 둘 다 더한다
    items = [_cfl("ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "유형자산의 취득", "44.9"),
             _cfl("-표준계정코드 미사용-", "건설중인유형자산의 취득", "0.5"),
             _cfl("-표준계정코드 미사용-", "유형자산취득관련 미지급금의 상환", "3")]
    assert dart_cf.parse(items, "1", "1", "CFS").set_index("item")["value"]["capex_ppe"] == 45.4


def test_parse_ppe_header_line_is_not_double_counted_and_id_name_mismatch():
    items = [_cfl("-표준계정코드 미사용-", "유형자산의 취득", "-90"), _cfl("dart_PurchaseOfLand", "토지의 취득", "-60"),
             _cfl("dart_PurchaseOfMachinery", "기계장치의 취득", "-30")]
    assert dart_cf.parse(items, "1", "1", "CFS").set_index("item")["value"]["capex_ppe"] == 90  # 머리 줄 = 하위 줄 합
    items = [_cfl("dart_PurchaseOfConstructionInProgress", "건설중인무형자산의 취득", "-8"),  # 유형 ID 에 무형 이름
             _cfl("dart_PurchaseOfOtherPropertyPlantAndEquipment", "기타투자자산의 취득", "-50"),  # 유형 ID 에 투자자산
             _cfl("ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "12. 유형자산의 취득", "-12")]
    out = dart_cf.parse(items, "1", "1", "CFS").set_index("item")["value"]
    assert out["capex_int"] == 8 and out["capex_ppe"] == 12


def test_classify_strips_numbering_and_keeps_old_ocf_names():
    assert dart_cf.classify("-표준계정코드 미사용-", "마. 유형자산의 취득") == "capex_ppe"
    assert dart_cf.classify("-표준계정코드 미사용-", "(5)무형자산의 취득") == "capex_int"
    assert dart_cf.classify("-표준계정코드 미사용-", "3)배당금의 지급") == "div_paid"
    assert dart_cf.classify("-표준계정코드 미사용-", "Ⅰ. 영업활동으로 인한 현금흐름") == "ocf"
    assert dart_cf.classify("-표준계정코드 미사용-", "배당금수익") is None
    assert dart_cf.classify("-표준계정코드 미사용-", "유형자산의 처분") is None


def test_parse_header_rule_only_for_total_names_and_abs_per_line():
    # 실제 공시(2019 사업보고서): 기계장치 502,783,887 이 나머지 다섯 줄 합 504,117,874 와 0.27% 차이. 머리 줄이 아니다
    items = [_cfl("dart_PurchaseOfBuildings", "건물의 취득", "0"), _cfl("dart_PurchaseOfMachinery", "기계장치의 취득", "502783887"),
             _cfl("dart_PurchaseOfVehicles", "차량운반구의 취득", "118725900"), _cfl("-표준계정코드 미사용-", "시설장치의 취득", "87382000"),
             _cfl("dart_PurchaseOfOfficeEquipment", "사무용비품의 취득", "112545060"),
             _cfl("dart_PurchaseOfConstructionInProgress", "건설중인자산의 취득", "185464914")]
    assert dart_cf.parse(items, "1", "1", "CFS").set_index("item")["value"]["capex_ppe"] == 1006901761
    # 같은 표에서 부호가 섞여도 줄마다 취득이라 절댓값으로 더한다 (실제 공시 2016: 건설중인자산 +, 시설장치·공기구비품 -)
    items = [_cfl("dart_PurchaseOfConstructionInProgress", "건설중인자산의 취득", "1390"),
             _cfl("-표준계정코드 미사용-", "시설장치의취득", "-1.5"), _cfl("-표준계정코드 미사용-", "공기구비품의취득", "-11.5")]
    assert dart_cf.parse(items, "1", "1", "CFS").set_index("item")["value"]["capex_ppe"] == 1403
    # 합계 이름 줄과 하위 줄이 하나뿐이고 값이 같으면 두 번 세지 않는다
    items = [_cfl("-표준계정코드 미사용-", "유형자산의 취득", "-100"), _cfl("dart_PurchaseOfConstructionInProgress", "건설중인자산의 취득", "-100")]
    assert dart_cf.parse(items, "1", "1", "CFS").set_index("item")["value"]["capex_ppe"] == 100


def test_classify_prefix_is_narrow_and_id_lines_keep_ordinary_words():
    assert dart_cf.classify("-표준계정코드 미사용-", "주.유형자산의 취득") is None  # '주.'는 번호가 아니다
    assert dart_cf.classify("ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
                            "유형자산의 취득(리스 제외)") == "capex_ppe"  # ID 가 맞으면 이름의 '리스'로 버리지 않는다
    assert dart_cf.classify("dart_PurchaseOfOtherIntangibleAssets", "회원권의 취득") is None
    # 실제 공시에서 ID 를 잘못 붙인 줄
    assert dart_cf.classify("dart_PurchaseOfStructure", "단기보증금의 증가") is None
    assert dart_cf.classify("dart_PurchaseOfIntangibleAssetsUnderDevelopment", "선급금고정자산의 증가") is None
    assert dart_cf.classify("ifrs-full_DividendsPaidClassifiedAsOperatingActivities", "배당금의 수취") is None
    assert dart_cf.classify("ifrs_DividendsPaidClassifiedAsOperatingActivities", "영업으로창출된현금흐름") is None  # 에프에스티 2018
    assert dart_cf.classify("ifrs_DividendsPaidClassifiedAsFinancingActivities", "배당금지급") == "div_paid"
