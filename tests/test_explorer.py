# 探查摘要与校验委托测试：摘要失败时的兜底路径必须有覆盖。
from agents import explorer, verify


def test_trend_summary_with_mom_and_yoy():
    months = [f"2024-{m:02d}" for m in range(1, 13)] + ["2025-01"]
    rows = [{"month": mo, "revenue": 100.0 + i, "mom_pct": 1.5}
            for i, mo in enumerate(months)]
    txt = explorer._summarize("revenue-trend", rows)
    assert "环比" in txt and "同比" in txt
    assert "2024-01" in txt and "2025-01" in txt


def test_category_summary_mentions_top_share():
    rows = [{"category": "A", "revenue": 80}, {"category": "B", "revenue": 20}]
    txt = explorer._summarize("category-breakdown", rows)
    assert "A" in txt and "80.0%" in txt


def test_region_summary_mentions_share():
    rows = [{"region": "华东", "revenue": 500}, {"region": "华北", "revenue": 500}]
    txt = explorer._summarize("region-analysis", rows)
    assert "华东" in txt and "50.0%" in txt


def test_free_query_summary_is_readable():
    txt = explorer._summarize("free-query", [{"x": 1, "y": "a"}])
    assert "共 1 行" in txt and "x=1" in txt


def test_safe_summary_falls_back_to_columns():
    txt = explorer._safe_summary("category-breakdown", [{"category": "A"}], ["category"])
    assert "字段：category" in txt


def test_trend_truncated_delegates_to_verify():
    rows = [{"month": "2024-01", "revenue": 1}]
    span = (24, "2024-01", "2025-12")
    assert explorer.trend_truncated("近两年趋势", rows, span) is True
    assert explorer.trend_truncated("近两年趋势", rows, span) == verify.coverage_short(
        "近两年趋势", rows, span)


def test_needs_more_only_for_coverage():
    assert explorer._needs_more([{"code": "coverage_short"}]) is True
    assert explorer._needs_more([{"code": "sum_short"}]) is False
