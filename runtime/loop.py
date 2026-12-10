# 运行时主循环：编排「规划 → 并行探查(子agent) → HITL → 汇总」，每步打 OTel span。
import contextvars
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from telemetry.otel import span, incr, observe
from hitl.gate import require_approval
from agents import planner, explorer, reporter
from semantics import loader as metrics
from semantics import context as sem_context
from skills import loader
from storage.factory import get_dataset_store
import config


def _concurrency(n: int) -> int:
    """子 agent 并行度：默认最多 4 路，可用 EXPLORER_CONCURRENCY 调低（如网关限流）。"""
    try:
        want = int(os.environ.get("EXPLORER_CONCURRENCY", "4"))
    except ValueError:
        want = 4
    return max(1, min(want, n))


def run(question: str, llm=None, auto_approve: bool = False, verbose: bool = True,
        on_event=None, tenant_id: str = "demo", owner_id: str | None = None) -> dict:
    log = print if verbose else (lambda *a, **k: None)
    emit = on_event or (lambda e: None)     # 进度事件回调，默认 no-op（不影响旧调用方）
    emit_lock = threading.Lock()            # 并行探查时保证事件逐条完整发出

    def safe_emit(evt: dict) -> None:
        with emit_lock:
            try:
                emit(evt)
            except Exception:
                pass

    def investigate_one(p: dict) -> dict:
        """单个子问题：技能渐进加载 → 独立 ReAct 循环 → 失败降级为空结论。"""
        with span("explorer", skill=p["skill"]):
            sk = loader.load(p["skill"])          # 渐进加载：仅此处读取技能全文
            if sk:
                log(f"  [技能加载] {p['skill']}")
            safe_emit({"type": "subagent_start", "skill": p["skill"],
                       "sub_question": p["sub_question"]})
            try:
                f = explorer.investigate(p, schema, sk, llm, verbose=verbose,
                                         tenant_id=tenant_id, sem=sem_text, ctx=truth)
            except Exception as e:
                # 单个子问题失败不应拖垮整体：降级为空结论，继续其它维度
                log(f"  [{p['skill']}] 探查失败，降级为空结论：{e}")
                incr("explorer_failures_total", 1, skill=p["skill"])
                f = {"sub_question": p["sub_question"], "skill": p["skill"], "sql": None,
                     "columns": [], "rows": [], "summary": f"探查失败：{e}",
                     "steps": 0, "stopped": "error", "degraded": True,
                     "repair_mode": "failed"}
            tag = " [降级]" if f.get("degraded") else ""
            log(f"  [{p['skill']}] 完成，agent {f['steps']} 步（{f['stopped']}）{tag}")
            safe_emit({"type": "subagent_done", "skill": p["skill"], "rows": len(f["rows"]),
                       "steps": f["steps"], "stopped": f["stopped"],
                       "degraded": bool(f.get("degraded"))})
            return f

    with span("pipeline", question=question, tenant_id=tenant_id):
        schema = get_dataset_store().schema_summary(tenant_id=tenant_id)

        # 语义层：口径只在这里定义一次，生成与校验共用同一份定义。
        # 内置零售库走 metrics.json（行为不变）；外部库/上传数据集自动从
        # database_description 或 SQLite 值域生成，不再硬注入零售口径。
        with span("semantics"):
            db_path = config.analytics_path()
            truth = sem_context.truth_context(tenant_id, db_path)
            sem_text, sem_source = sem_context.semantic_text(
                question, db_path, tenant_id=tenant_id,
                span=truth.get("span"))
            if verbose:
                log(f"  [语义层] 来源 {sem_source}，{len(sem_text)} 字符")

        with span("planner"):
            if sem_source.startswith("auto:"):
                # 外部库没有内置技能模板，改走通用查询（否则会去查 orders）
                plan = planner.plan_external(question, schema, llm, context=sem_text)
            else:
                plan = planner.plan(question, schema, llm, verbose=verbose, context=sem_text)
        log(f"规划出 {len(plan)} 个子问题：")
        for p in plan:
            log(f"  - [{p['skill']}] {p['sub_question']}")
        safe_emit({"type": "planned", "count": len(plan),
                   "sub_questions": [p["sub_question"] for p in plan],
                   "skills": [p["skill"] for p in plan]})

        workers = _concurrency(len(plan))
        if workers <= 1:
            findings = [investigate_one(p) for p in plan]
        else:
            log(f"  [并行探查] {workers} 路并发")
            findings = [None] * len(plan)
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="explorer") as ex:
                futures = {}
                for i, p in enumerate(plan):
                    # 每个线程复制一份上下文：trace_id 一致、计量表共享，但 span 栈互不干扰
                    ctx = contextvars.copy_context()
                    futures[ex.submit(ctx.run, investigate_one, p)] = i
                for fut in as_completed(futures):
                    findings[futures[fut]] = fut.result()

        # 发布前人工确认（HITL）：危险/对外动作必须过闸，拒绝则中断本次流水线
        safe_emit({"type": "hitl", "action": "生成并发布分析报告",
                   "detail": f"{len(findings)} 条结论"})
        require_approval("生成并发布分析报告", detail=f"{len(findings)} 条结论",
                         auto=auto_approve, verbose=verbose)

        with span("reporter"):
            result = reporter.compose(question, findings, llm, tenant_id=tenant_id)
        safe_emit({"type": "report", "report_path": result["report_path"],
                   "charts": len(result["charts"])})

        incr("pipeline_runs_total", 1)
        observe("pipeline_steps", sum(f["steps"] for f in findings))
    return result
