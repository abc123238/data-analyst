# 规划智能体：把用户问题拆成子问题并映射技能。
# 在线时由 LLM 出计划（JSON），失败或离线则回退确定性关键词规划。
from agents.react import extract_json

_VALID = {"overview", "revenue-trend", "category-breakdown", "region-analysis"}

_PLAN_SYS = """你是数据分析规划器。把用户问题拆成有序子问题，并为每个子问题选择一个技能。
可用技能（名称: 说明）：
- overview: 整体营收概览（完成订单数/总营收/客单价）
- revenue-trend: 月度营收趋势
- category-breakdown: 各品类销售额及占比
- region-analysis: 各区域销售额分布

只输出 JSON 数组，不要多余文字，第一个必须是 overview，例如：
[{"skill":"overview","sub_question":"整体营收概览"}]
"""


def plan(question: str, schema: str, llm=None, verbose: bool = True,
         context: str = "") -> list:
    """拆解问题并映射技能。context 为语义层口径块，用于消除指标歧义。"""
    if llm is not None and getattr(llm, "online", False):
        try:
            user = f"问题：{question}\n表结构：\n{schema}"
            if context:
                user += f"\n\n{context}"
            txt = llm.chat(_PLAN_SYS, user)
            subs = _normalize(extract_json(txt))
            if subs:
                return subs
        except Exception:
            pass
    return _keyword_plan(question)


def _normalize(arr) -> list | None:
    if isinstance(arr, dict):
        arr = arr.get("plan") or arr.get("sub_questions") or []
    if not isinstance(arr, list):
        return None
    subs = []
    for it in arr:
        if not isinstance(it, dict):
            continue
        sk = it.get("skill")
        q = it.get("sub_question") or it.get("question") or ""
        if sk in _VALID and q:
            subs.append({"skill": sk, "sub_question": q})
    if not subs:
        return None
    if not any(x["skill"] == "overview" for x in subs):
        subs.insert(0, {"skill": "overview", "sub_question": "整体营收概览（完成订单数、总营收、客单价）"})
    seen, uniq = set(), []
    for x in subs:
        if x["skill"] in seen:
            continue
        seen.add(x["skill"])
        uniq.append(x)
    for i, x in enumerate(uniq, 1):
        x["id"] = i
    return uniq


def plan_external(question: str, schema: str, llm=None, context: str = "") -> list:
    """外部库/上传数据集的规划：不做技能映射，只派一个通用查询子任务。

    内置的四个技能全部绑定零售表（orders / order_items），换库后照旧映射
    必然去查不存在的表。外部库没有预置模板，直接把「问题 + 表结构 + 语义块」
    交给 explorer 的 LLMPolicy 写 SQL —— 这与 BIRD 评测里验证过 45.0% 的
    生成路径是同一套输入，语义块在这里才真正能起作用。
    """
    task = question.strip()
    if context:
        task += "\n请优先采信上面的列含义与取值口径。"
    return [{"id": 1, "skill": "free-query", "sub_question": task}]


def _keyword_plan(question: str) -> list:
    q = question
    sub = [{"id": 1, "skill": "overview",
            "sub_question": "整体营收概览（完成订单数、总营收、客单价）"}]
    i = 2
    if any(k in q for k in ["趋势", "营收", "收入", "增长", "同比", "环比", "月"]):
        sub.append({"id": i, "skill": "revenue-trend", "sub_question": "月度营收趋势"})
        i += 1
    if any(k in q for k in ["品类", "占比", "结构", "分类"]):
        sub.append({"id": i, "skill": "category-breakdown", "sub_question": "各品类销售额及占比"})
        i += 1
    if any(k in q for k in ["区域", "地区", "地域", "分布", "地方"]):
        sub.append({"id": i, "skill": "region-analysis", "sub_question": "各区域销售额分布"})
        i += 1
    if len(sub) == 1:
        sub.append({"id": 2, "skill": "revenue-trend", "sub_question": "月度营收趋势"})
    return sub
