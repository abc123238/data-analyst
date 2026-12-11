# ReAct 循环与两种动作协议策略的纯离线测试：不连 LLM、不碰数据库。

from agents import react


def _ok_sql(sql, limit=500):
    return {"ok": True, "rows": [{"n": 1}], "columns": ["n"], "row_count": 1}


class _MultiLLM:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def chat_multi(self, messages, temperature=None):
        self.calls.append(messages)
        return self.replies.pop(0) if self.replies else None


class _ToolLLM:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def chat_tools(self, messages, tools, temperature=None):
        self.calls.append([dict(m) for m in messages])
        return self.replies.pop(0) if self.replies else None


class _BoomPolicy:
    def next(self, task, history):
        raise RuntimeError("boom")


class _AlwaysQueryPolicy:
    def next(self, task, history):
        return {"action": "run_sql", "input": {"sql": "SELECT 1"}}


class _UnknownToolPolicy:
    def next(self, task, history):
        if not history:
            return {"action": "drop_table", "input": {}}
        return {"action": "final", "input": {"answer": "done"}}


def test_extract_json_forms():
    assert react.extract_json('{"a": 1}') == {"a": 1}
    assert react.extract_json('[1, 2]') == [1, 2]
    assert react.extract_json("") is None
    assert react.extract_json("纯文本没有 JSON") is None


def test_extract_json_survives_braces_in_strings():
    text = '思考一下 {"sql": "SELECT \'}\' AS x", "action": "run_sql"} 尾巴'
    assert react.extract_json(text)["action"] == "run_sql"


def test_shrink_rows_and_stdout():
    obs = {"ok": True, "rows": [{"i": i} for i in range(25)], "stdout": "x" * 5000}
    out = react._shrink(obs)
    assert len(out["rows"]) == 20
    assert "note" in out
    assert "已截断" in out["stdout"]
    assert react._shrink("plain") == "plain"


def test_run_react_scripted_reaches_final():
    res = react.run_react("q", {"run_sql": _ok_sql},
                          react.ScriptedPolicy("SELECT 1"), verbose=False)
    assert res["stopped"] == "final"
    assert res["step_count"] == 2
    assert res["steps"][0]["observation"]["ok"] is True


def test_run_react_stops_at_max_steps():
    res = react.run_react("q", {"run_sql": _ok_sql}, _AlwaysQueryPolicy(),
                          max_steps=3, verbose=False)
    assert res["stopped"] == "max_steps"
    assert res["step_count"] == 3
    assert len(res["steps"]) == 3


def test_run_react_policy_error_degrades():
    res = react.run_react("q", {"run_sql": _ok_sql}, _BoomPolicy(), verbose=False)
    assert res["stopped"] == "policy_error"
    assert "boom" in res["final"]["error"]


def test_run_react_unknown_tool_is_observation():
    res = react.run_react("q", {"run_sql": _ok_sql}, _UnknownToolPolicy(), verbose=False)
    assert "未知工具" in res["steps"][0]["observation"]["error"]
    assert res["stopped"] == "final"


def test_run_react_bad_arguments_is_observation():
    class _BadArgs:
        def next(self, task, history):
            if not history:
                return {"action": "run_sql", "input": {"bad_arg": 1}}
            return {"action": "final", "input": {"answer": "done"}}

    res = react.run_react("q", {"run_sql": _ok_sql}, _BadArgs(), verbose=False)
    assert "参数错误" in res["steps"][0]["observation"]["error"]


def test_llm_policy_parses_action_and_falls_back():
    p = react.LLMPolicy(_MultiLLM(
        '{"thought": "先查", "action": "run_sql", "input": {"sql": "SELECT 1"}}',
        "这轮没输出 JSON",
    ))
    first = p.next("q", [])
    assert first["action"] == "run_sql"
    second = p.next("q", [{"step": 1, "action": first, "observation": {"ok": True}}])
    assert second["action"] == "final"


def test_tools_spec_is_complete():
    names = {t["function"]["name"] for t in react.TOOLS_SPEC}
    assert names == {"run_sql", "run_python", "list_schema", "final_answer"}


def test_native_policy_roundtrip():
    sql_call = {"id": "call_1", "type": "function",
                "function": {"name": "run_sql", "arguments": "{\"sql\": \"SELECT 1\"}"}}
    final_call = {"id": "call_2", "type": "function",
                  "function": {"name": "final_answer", "arguments": "{\"answer\": \"完成\"}"}}
    llm = _ToolLLM(
        {"content": "先查订单", "tool_calls": [sql_call]},
        {"content": "", "tool_calls": [final_call]},
    )
    p = react.NativeToolPolicy(llm)
    first = p.next("q", [])
    assert first["action"] == "run_sql"
    assert first["input"]["sql"] == "SELECT 1"

    second = p.next("q", [{"step": 1, "action": first,
                           "observation": {"ok": True, "rows": [{"n": 1}]}}])
    assert second["action"] == "final"
    assert second["input"]["answer"] == "完成"

    msgs = llm.calls[1]
    assert msgs[-2]["role"] == "assistant" and msgs[-2]["tool_calls"][0]["id"] == "call_1"
    assert msgs[-1]["role"] == "tool" and msgs[-1]["tool_call_id"] == "call_1"


def test_native_policy_plain_text_is_final():
    p = react.NativeToolPolicy(_ToolLLM({"content": "直接回答"}))
    act = p.next("q", [])
    assert act["action"] == "final"
    assert act["input"]["answer"] == "直接回答"


def test_native_policy_api_failure_degrades():
    p = react.NativeToolPolicy(_ToolLLM(None))
    assert p.next("q", [])["action"] == "final"
