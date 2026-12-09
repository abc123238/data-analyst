# PII 脱敏：LLM 出站与审计 detail 前对邮箱/手机/证件/银行卡做掩码。
# 列名含敏感词时整列掩码。规则足够覆盖常见场景，不追求穷尽。
import re

_PATTERNS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[EMAIL]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[PHONE]"),
    (re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "[ID_CARD]"),
    (re.compile(r"(?<!\d)\d{16,19}(?!\d)"), "[CARD]"),
]

_SENSITIVE_COL = re.compile(
    r"(email|e_mail|phone|mobile|tel|id_card|idcard|ssn|passport|address|bank|card|credit"
    r"|手机|电话|邮箱|身份证|银行卡|地址|姓名)",
    re.I,
)


def redact_text(text: str) -> str:
    if not isinstance(text, str):
        return text
    for pat, repl in _PATTERNS:
        text = pat.sub(repl, text)
    return text


def redact_obj(obj):
    """递归脱敏 dict/list/str；其他类型原样返回。"""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, list):
        return [redact_obj(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(redact_obj(v) for v in obj)
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    return obj


def redact_payload(payload: dict) -> dict:
    """对 OpenAI 协议 messages 内容脱敏后再出网。"""
    out = dict(payload)
    msgs = out.get("messages")
    if isinstance(msgs, list):
        out["messages"] = [dict(m, content=redact_text(m.get("content", ""))
                                if isinstance(m.get("content"), str) else m.get("content"))
                           for m in msgs]
    return out


def mask_column(name: str) -> bool:
    return bool(name and _SENSITIVE_COL.search(str(name)))


def mask_rows(rows: list, columns: list | None = None) -> list:
    """按列名掩码敏感字段，保持行结构与数值列不变。"""
    if not rows:
        return rows
    cols = columns or list(rows[0].keys())
    masked = [c for c in cols if mask_column(c)]
    if not masked:
        return rows
    out = []
    for row in rows:
        r = dict(row)
        for c in masked:
            if r.get(c) not in (None, ""):
                r[c] = "***"
        out.append(r)
    return out
