# 自动语义层自测：不依赖 LLM、不依赖 BIRD 数据下载，纯本地可跑。
import pathlib
import tempfile

from semantics import auto

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_BIRD = _ROOT / "data" / "bird" / "minidev" / "minidev" / "MINIDEV" / "dev_databases"


def _tmp_descriptions():
    """造一个含 BOM、重复描述、代码值、乱码的最小描述目录。"""
    d = pathlib.Path(tempfile.mkdtemp())
    (d / "database_description").mkdir()
    p = d / "database_description" / "t.csv"
    p.write_text(
        "\ufefforiginal_column_name,column_name,column_description,data_format,value_description\n"
        "status,status,status,text,\n"
        "kind,kind,kind,text,\"gold: high level; classic: standard\"\n"
        "rate,eligible free rate,eligible free rate,text,"
        "eligible free rate = Free Meal Count / Enrollment\n"
        "weird,weird,weird,text,\"caf\xe9 encoding\"\n",
        encoding="utf-8", errors="replace")
    return d


def main() -> int:
    ok = []

    def check(name, cond, extra=""):
        ok.append(bool(cond))
        print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" → {extra}" if extra else ""))

    # 1. 解析：BOM 容错、空描述行丢弃、重复描述去重
    d = auto.load_descriptions(_tmp_descriptions())
    rows = d.get("t", [])
    check("解析临时描述目录", len(rows) >= 3, f"{len(rows)} 行")
    no_dup = all(r["desc"].lower() != r["value"].lower()
                 for r in rows if r["desc"] and r["value"])
    check("重复描述已去重", no_dup)
    check("无描述目录返回空", auto.load_descriptions(pathlib.Path(tempfile.mkdtemp())) == {})

    # 2. 裁剪：题目词命中相关列，代码值列无条件保留
    block = auto.build_block(d, "how many gold cards with high eligible free rate")
    check("裁剪后语义块非空", bool(block))
    check("命中题目相关的代码值列", "gold" in block or "kind" in block, block[:80])
    check("语义块长度受控", len(block) <= 2800, f"{len(block)} 字符")

    # 3. 不相关题目也要给代码值（模型最容易猜错）
    block2 = auto.build_block(d, "unrelated totally different question xyz", max_chars=600)
    check("代码值列无条件保留", "gold" in block2, block2[:80])

    # 4. 无关词表 / 空描述
    check("无描述时返回空块", auto.build_block({}, "any question") == "")
    check("停用词被过滤", auto._terms("what is the total number of orders") ==
          {"total", "number", "orders"})

    # 5. SQLite 兜底：任意库都能抽值域与外键（BIRD 数据存在时才跑）
    if _BIRD.exists():
        sqlite = next(_BIRD.rglob("*.sqlite"), None)
        if sqlite:
            txt = auto.auto_values(sqlite)
            check("无描述文件也能抽值域", "表 " in txt and "取值" in txt,
                  f"{len(txt)} 字符")
        else:
            print("[SKIP] 未找到 sqlite，跳过兜底检查")
    else:
        print("[SKIP] BIRD 数据未下载，跳过兜底检查")

    all_ok = all(ok)
    print(f"\n自动语义层自测：{'PASS' if all_ok else 'FAIL'}（{sum(ok)}/{len(ok)}）")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
