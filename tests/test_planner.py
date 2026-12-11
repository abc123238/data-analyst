# 规划层纯函数测试：LLM 输出归一化、关键词回退、外部库单任务规划。
from agents import planner


def test_normalize_rejects_garbage():
    assert planner._normalize(None) is None
    assert planner._normalize("not a list") is None
    assert planner._normalize([{"skill": "unknown", "sub_question": "x"}]) is None


def test_normalize_fills_overview_and_dedupes():
    subs = planner._normalize({"plan": [
        {"skill": "revenue-trend", "sub_question": "月度趋势"},
        {"skill": "revenue-trend", "sub_question": "重复的同类"},
    ]})
    assert [s["skill"] for s in subs] == ["overview", "revenue-trend"]
    assert [s["id"] for s in subs] == [1, 2]
    assert subs[0]["sub_question"].startswith("整体营收概览")


def test_keyword_plan_maps_all_dimensions():
    subs = planner._keyword_plan("看看近两年营收趋势、品类占比和区域分布")
    assert [s["skill"] for s in subs] == [
        "overview", "revenue-trend", "category-breakdown", "region-analysis"]


def test_keyword_plan_defaults_to_trend():
    subs = planner._keyword_plan("随便看看")
    assert [s["skill"] for s in subs] == ["overview", "revenue-trend"]


def test_plan_offline_uses_keywords():
    subs = planner.plan("各品类占比", "schema", llm=None, verbose=False)
    assert [s["skill"] for s in subs] == ["overview", "category-breakdown"]


def test_plan_external_single_free_query():
    subs = planner.plan_external("有多少顾客", "schema", llm=None, context="c.region 表示地区")
    assert len(subs) == 1
    assert subs[0]["skill"] == "free-query"
    assert "列含义" in subs[0]["sub_question"]
