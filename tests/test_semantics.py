# 语义层分流测试：非内置库不注入零售口径、真值基准为零值。
import sqlite3

from semantics import context as sem


def _empty_db(tmp_path, name="empty.db"):
    db = tmp_path / name
    con = sqlite3.connect(db)
    con.close()
    return db


def test_truth_context_external_is_zero(tmp_path):
    t = sem.truth_context("demo", _empty_db(tmp_path))
    assert t["total_revenue"] == 0.0
    assert t["total_count"] == 0


def test_is_builtin_false_for_missing_db(tmp_path):
    assert sem.is_builtin(tmp_path / "missing.db") is False


def test_semantic_text_external_empty(tmp_path):
    text, source = sem.semantic_text("看看数据", _empty_db(tmp_path, "ext.db"))
    assert text == "" and source == "none"
