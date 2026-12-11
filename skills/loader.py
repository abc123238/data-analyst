# 技能加载器：SKILL.md 渐进加载——规划阶段只看 name/description，真正用到某技能时才读全文正文。
import pathlib
import re

ROOT = pathlib.Path(__file__).parent


def list_skills() -> list[dict]:
    """只返回技能索引(name+description)，不读正文，节省上下文预算。"""
    out = []
    for f in sorted(ROOT.glob("*/SKILL.md")):
        meta = _parse(f.read_text(encoding="utf-8"))[0]
        out.append({"name": f.parent.name, "description": meta.get("description", "")})
    return out


def load(name: str) -> dict | None:
    """按需加载某个技能的完整正文（渐进披露）。"""
    f = ROOT / name / "SKILL.md"
    if not f.exists():
        return None
    meta, body = _parse(f.read_text(encoding="utf-8"))
    return {"name": name, "meta": meta, "body": body}


def _parse(txt: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", txt.strip(), re.S)
    if not m:
        return {}, txt.strip()
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, m.group(2).strip()
