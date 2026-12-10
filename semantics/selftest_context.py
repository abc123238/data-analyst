# 语义层分流自测：内置库 / 描述文件 / SQLite 兜底 / 租户隔离。
# 不依赖 LLM，也不依赖 BIRD 数据下载，纯本地可跑。
import pathlib
import sqlite3
import tempfile

import config
from semantics import auto, context

_DESC_CSV = (
    "original_column_name,column_name,column_description,data_format,value_description\n"
    "status,school status,school status,text,\"Active: open; Closed: shut down\"\n"
    "dtype,district type,district type,text,\"54: Unified; 56: Elementary\"\n"
)


def _make_db(root: pathlib.Path, name: str = "analytics.sqlite",
             tables=("schools", "scores", "acme__secret", "data__acme__x")):
    """造一个不含内置四表的外部库；含两处其它租户的表用于隔离检查。"""
    root.mkdir(parents=True, exist_ok=True)
    p = root / name
    con = sqlite3.connect(p)
    for t in tables:
        con.execute(f'CREATE TABLE "{t}" (id INTEGER, status TEXT, dtype TEXT)')
        con.execute(f'INSERT INTO "{t}" VALUES (1, \'Active\', \'54\')')
        con.execute(f'INSERT INTO "{t}" VALUES (2, \'Closed\', \'56\')')
    con.commit()
    con.close()
    return p


def _with_descriptions(root: pathlib.Path):
    d = root / "database_description"
    d.mkdir()
    (d / "schools.csv").write_text(_DESC_CSV, encoding="utf-8")


def main() -> int:
    ok = []

    def check(name, cond, extra=""):
        ok.append(bool(cond))
        print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" → {extra}" if extra else ""))

    # 1. 内置零售库：行为与改造前一致，仍走 metrics.json
    builtin = config.analytics_path()
    check("识别内置零售库", context.is_builtin(builtin))
    text, src = context.semantic_text("2025 年各品类营收如何", builtin)
    check("内置库走 metrics.json", src == "builtin:metrics.json", src)
    check("内置库口径块非空且非自动抽取", bool(text) and "自动抽取" not in text,
          f"{len(text)} 字符")
    truth = context.truth_context("demo", builtin)
    check("内置库有业务真值基准", truth.get("total_revenue", 0) > 0)

    # 2. 外部库 + 官方列描述：走人工口径，代码值要出现在块里
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td) / "with_desc"
        p = _make_db(root)
        _with_descriptions(root)
        check("外部库不误判为内置", not context.is_builtin(p))
        text, src = context.semantic_text("how many closed unified schools", p)
        check("描述文件被识别", src == "auto:database_description", src)
        check("列描述/代码值进入语义块", "closed" in text.lower() or "54" in text,
              text[:100].replace("\n", " "))
        check("外部库不注入零售真值",
              context.truth_context("demo", p)["total_revenue"] == 0)

    # 3. 外部库 + 无描述：从 SQLite 自动抽值域与外键
    with tempfile.TemporaryDirectory() as td:
        p = _make_db(pathlib.Path(td) / "no_desc")
        text, src = context.semantic_text("status breakdown", p)
        check("无描述时走 SQLite 兜底", src == "auto:sqlite_values", src)
        check("兜底块含值域", "取值" in text and "status" in text,
              f"{len(text)} 字符")

    # 4. 租户隔离：语义块不得出现其它租户的表
    with tempfile.TemporaryDirectory() as td:
        p = _make_db(pathlib.Path(td) / "isolation")
        vt = context.visible_tables(p, "demo")
        check("demo 租户看不到 acme 表", "acme__secret" not in vt, str(sorted(vt)))
        check("内部物化表不进白名单", "data__acme__x" not in vt)
        acme = context.visible_tables(p, "acme")
        check("acme 租户能看到自己的表", "acme__secret" in acme, str(sorted(acme)))
        block = auto.auto_values(p, tables=vt)
        check("值域抽取遵守白名单", "acme__secret" not in block)

    # 5. 长度预算生效
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td) / "budget"
        p = _make_db(root)
        _with_descriptions(root)
        text, _ = context.semantic_text("closed unified schools", p, max_chars=200)
        check("语义块长度受控", len(text) <= 200, f"{len(text)} 字符")

    all_ok = all(ok)
    print(f"\n语义层分流自测：{'PASS' if all_ok else 'FAIL'}（{sum(ok)}/{len(ok)}）")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
