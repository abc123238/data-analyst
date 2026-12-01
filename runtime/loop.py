# 运行时主循环：编排「规划 → 并行探查(子agent) → HITL → 汇总」，每步打 OTel span。
from telemetry.otel import span, incr, observe
from hitl.gate import require_approval
from agents import planner, explorer, reporter
from skills import loader
from tools import db


def run(question: str, llm=None, auto_approve: bool = False, verbose: bool = True,
        on_event=None) -> dict:
    log = print if verbose else (lambda *a, **k: None)
    emit = on_event or (lambda e: None)     # 进度事件回调，默认 no-op（不影响旧调用方）

    with span("pipeline", question=question):
        schema = db.schema_summary()

        with span("planner"):
            plan = planner.plan(question, schema, llm, verbose=verbose)
        log(f"规划出 {len(plan)} 个子问题：")
        for p in plan:
            log(f"  - [{p['skill']}] {p['sub_question']}")
        emit({"type": "planned", "count": len(plan),
              "sub_questions": [p["sub_question"] for p in plan],
              "skills": [p["skill"] for p in plan]})

        findings = []
        for p in plan:
            with span("explorer", skill=p["skill"]):
                sk = loader.load(p["skill"])          # 渐进加载：仅此处读取技能全文
                if sk:
                    log(f"  [技能加载] {p['skill']}")
                emit({"type": "subagent_start", "skill": p["skill"], "sub_question": p["sub_question"]})
                try:
                    f = explorer.investigate(p, schema, sk, llm, verbose=verbose)
                except Exception as e:
                    # 单个子问题失败不应拖垮整体：降级为空结论，继续其它维度
                    log(f"  [{p['skill']}] 探查失败，降级为空结论：{e}")
                    incr("explorer_failures_total", 1, skill=p["skill"])
                    f = {"sub_question": p["sub_question"], "skill": p["skill"], "sql": None,
                         "columns": [], "rows": [], "summary": f"探查失败：{e}",
                         "steps": 0, "stopped": "error", "degraded": True}
                tag = " [降级]" if f.get("degraded") else ""
                log(f"  [{p['skill']}] 完成，agent {f['steps']} 步（{f['stopped']}）{tag}")
                emit({"type": "subagent_done", "skill": p["skill"], "rows": len(f["rows"]),
                      "steps": f["steps"], "stopped": f["stopped"], "degraded": bool(f.get("degraded"))})
                findings.append(f)

        # 发布前人工确认（HITL）：危险/对外动作必须过闸
        emit({"type": "hitl", "action": "生成并发布分析报告", "detail": f"{len(findings)} 条结论"})
        require_approval("生成并发布分析报告", detail=f"{len(findings)} 条结论",
                         auto=auto_approve, verbose=verbose)

        with span("reporter"):
            result = reporter.compose(question, findings, llm)
        emit({"type": "report", "report_path": result["report_path"], "charts": len(result["charts"])})

        incr("pipeline_runs_total", 1)
        observe("pipeline_steps", sum(f["steps"] for f in findings))
    return result
