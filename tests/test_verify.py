# 结果不变量校验测试：合计守恒、量纲、计数、时间覆盖。
from agents import verify

_CTX = {"total_revenue": 1000.0, "total_count": 10, "span": (24, "2024-01", "2025-12")}


def _codes(issues):
    return [i["code"] for i in issues]


def test_empty_rows():
    assert _codes(verify.check("category-breakdown", [], _CTX)) == ["empty"]


def test_category_sum_within_total_passes():
    rows = [{"category": "A", "revenue": 600}, {"category": "B", "revenue": 400}]
    assert verify.check("category-breakdown", rows, _CTX) == []


def test_category_sum_exceeds_total():
    rows = [{"category": "A", "revenue": 900}, {"category": "B", "revenue": 600}]
    assert _codes(verify.check("category-breakdown", rows, _CTX)) == ["sum_exceeds"]


def test_category_scale_error():
    rows = [{"category": "A", "revenue": 50}]
    assert _codes(verify.check("category-breakdown", rows, _CTX)) == ["scale_error"]


def test_category_sum_short():
    rows = [{"category": "A", "revenue": 900}]
    assert _codes(verify.check("category-breakdown", rows, _CTX)) == ["sum_short"]


def test_missing_revenue_column():
    rows = [{"category": "A", "amount_x": 1}]
    assert _codes(verify.check("category-breakdown", rows, _CTX)) == ["no_revenue_col"]


def test_overview_count_mismatch():
    rows = [{"revenue": 1000, "order_count": 9}]
    assert _codes(verify.check("overview", rows, _CTX)) == ["count_mismatch"]


def test_overview_passes():
    rows = [{"revenue": 1000, "order_count": 10}]
    assert verify.check("overview", rows, _CTX) == []


def test_trend_relative_range_needs_full_span():
    rows = [{"month": f"2024-{m:02d}", "revenue": 1000 / 12} for m in range(1, 13)]
    assert "coverage_short" in _codes(verify.check("revenue-trend", rows, _CTX, "近两年营收趋势"))


def test_trend_explicit_year_is_satisfied():
    rows = [{"month": f"2024-{m:02d}", "revenue": 1000 / 12} for m in range(1, 13)]
    assert verify.check("revenue-trend", rows, _CTX, "2024 年营收趋势") == []


def test_coverage_ignores_out_of_range_year():
    rows = [{"month": "2024-01", "revenue": 1}]
    assert verify.coverage_short("2023 年的趋势", rows, _CTX["span"]) is False
