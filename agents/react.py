# 通用 tool-calling 循环（ReAct 风格）：工具执行与「决策策略」解耦。
# - 在线：LLMPolicy —— 模型边想边调工具，失败观察回灌，支持 SQL 报错后自纠错重试。
# - 离线：ScriptedPolicy —— 确定性策略跑同一套循环，保证无 API Key 时也可复现/评测。
import json


def run_react(task: str, tools: dict, policy, max_steps: int = 8, verbose: bool = True) -> dict:
    """循环：policy 给出动作 → 执行工具 → 观察回灌 → 直到 final 或达到最大步数。"""
    log = print if verbose else (lambda *a, **k: None)
    history = []
    for step in range(1, max_steps + 1):
        try:
            action = policy.next(task, history) or {}
        except Exception as e:
            # 策略崩溃不应拖垮整体：降级为结束
            log(f"    step {step}: policy 异常 → 降级结束：{e}")
            return {"steps": history, "final": {"answer": "", "error": str(e)},
                    "stopped": "policy_error", "step_count": step}
        name = action.get("action")
        if name == "final":
            log(f"    step {step}: final")
            return {"steps": history, "final": action.get("input", {}),
                    "stopped": "final", "step_count": step}
        fn = tools.get(name)
        if fn is None:
            obs = {"ok": False, "error": f"未知工具：{name}"}
        else:
            try:
                obs = fn(**(action.get("input") or {}))
            except TypeError as e:
                obs = {"ok": False, "error": f"参数错误：{e}"}
            except Exception as e:
                obs = {"ok": False, "error": str(e)}
        log(f"    step {step}: {name} → {_brief(obs)}")
        history.append({"step": step, "action": action, "observation": obs})
    return {"steps": history, "final": {}, "stopped": "max_steps", "step_count": max_steps}


def _brief(obs) -> str:
    if not isinstance(obs, dict):
        return str(obs)[:60]
    if obs.get("ok"):
        return f"{obs['row_count']} 行" if "row_count" in obs else "ok"
    return "错误：" + str(obs.get("error", ""))[:70]


def _shrink(obs, max_rows: int = 20, max_text: int = 4000):
    """上下文工程：回灌给模型前截断大结果集与大段输出，避免撑爆上下文。

    除 rows 外，run_python 的 stdout/stderr 也可能是十万行级别，必须一并截断。
    """
    if not isinstance(obs, dict):
        return obs
    o = dict(obs)
    if isinstance(o.get("rows"), list) and len(o["rows"]) > max_rows:
        o["rows"] = o["rows"][:max_rows]
        o["note"] = f"仅显示前 {max_rows} 行"
    for key in ("stdout", "stderr"):
        text = o.get(key)
        if isinstance(text, str) and len(text) > max_text:
            o[key] = text[:max_text] + f"\n…（已截断，原长 {len(text)} 字符）"
    return o


def extract_json(text: str):
    """从模型输出里抽出第一个合法 JSON 对象或数组。

    用 JSONDecoder.raw_decode 逐个候选起点试解析，字符串里出现 { } [ ] 也不会截错。
    """
    if not text:
        return None
    decoder = json.JSONDecoder()
    s = text.strip()
    for i, ch in enumerate(s):
        if ch not in "{[":
            continue
        try:
            obj, _end = decoder.raw_decode(s[i:])
        except ValueError:
            continue
        if isinstance(obj, (dict, list)):
            return obj
    return None


_SYS = """你是一个数据分析 agent，用「工具调用」一步步完成任务。
可用工具：
- run_sql(sql): 只读执行 SQLite 查询，返回 {columns, rows, row_count} 或 {error}
- run_python(code): 在沙箱执行 Python，返回 {stdout, stderr}
- list_schema(): 查看表结构

规则：
1. 只能写只读 SQL（SELECT / WITH 开头），禁止任何写操作。
2. 工具返回 error 时，分析原因、修正后重试（例如列名写错就改成真实列名）。
3. 数据足够就停止，输出 final。

每一步只输出一个 JSON 对象，不要多余文字，二选一：
{"thought":"推理","action":"run_sql","input":{"sql":"..."}}
{"thought":"推理","action":"final","input":{"answer":"结论"}}
"""


class LLMPolicy:
    def __init__(self, llm, schema: str = "", guide: str = ""):
        self.llm, self.schema, self.guide = llm, schema, guide

    def next(self, task: str, history: list) -> dict:
        msgs = [{"role": "system", "content": _SYS}]
        ctx = f"任务：{task}"
        if self.schema:
            ctx += f"\n\n表结构：\n{self.schema}"
        if self.guide:
            ctx += f"\n\n技能指引：\n{self.guide}"
        msgs.append({"role": "user", "content": ctx})
        for h in history:
            msgs.append({"role": "assistant", "content": json.dumps(h["action"], ensure_ascii=False)})
            obs = _shrink(h["observation"])
            try:
                from enterprise.redact import redact_obj
                obs = redact_obj(obs)          # 回灌给模型前脱敏 PII
            except Exception:
                pass
            msgs.append({"role": "user",
                         "content": "观察：" + json.dumps(obs, ensure_ascii=False)})
        msgs.append({"role": "user", "content": "请输出下一步动作的 JSON。"})
        try:
            text = self.llm.chat_multi(msgs)
        except Exception:
            text = None
        action = extract_json(text) if text else None
        if not isinstance(action, dict) or "action" not in action:
            return {"thought": "无法解析，结束", "action": "final", "input": {"answer": text or ""}}
        return action


class ScriptedPolicy:
    """离线确定性策略：按技能模板执行一条 SQL 后收尾。"""

    def __init__(self, sql: str):
        self.sql = sql

    def next(self, task: str, history: list) -> dict:
        if not history:
            return {"thought": "按技能模板查询", "action": "run_sql", "input": {"sql": self.sql}}
        return {"thought": "已拿到数据", "action": "final", "input": {"answer": "ok"}}
