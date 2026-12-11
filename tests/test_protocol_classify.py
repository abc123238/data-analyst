# 协议分类器纯函数测试：A/B 评测里「协议合法性」的判定依据。
from eval.protocol_bench import _classify_json, _classify_native


def test_json_action_recognized():
    assert _classify_json('{"action": "run_sql", "input": {"sql": "SELECT 1"}}') == "action"
    # 回归点：合法 JSON 的 final 是正常收尾，不能被当成解析失败
    assert _classify_json('{"action": "final", "input": {"answer": "done"}}') == "action"


def test_json_failures():
    assert _classify_json(None) == "api_none"
    assert _classify_json("我觉得应该查一下") == "unparsed"
    assert _classify_json('{"action": "drop_table"}') == "unparsed"


def test_native_tool_call():
    msg = {"content": "", "tool_calls": [{"function": {"name": "run_sql", "arguments": "{}"}}]}
    assert _classify_native(msg) == "tool_call"
    unknown = {"content": "", "tool_calls": [{"function": {"name": "rm_rf"}}]}
    assert _classify_native(unknown) == "unknown_tool"


def test_native_text_and_empty():
    assert _classify_native({"content": "回答"}) == "text_final"
    assert _classify_native({"content": "   "}) == "empty"
    assert _classify_native(None) == "api_none"
