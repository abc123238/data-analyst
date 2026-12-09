# PII 脱敏自测：文本模式、嵌套对象、敏感列掩码、出站 payload。纯函数，无外部依赖。
# 运行：python -m enterprise.selftest_redact
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from enterprise import redact

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" → {detail}" if detail else ""))


def main() -> int:
    s = "联系 alice@example.com 或 13800138000，身份证 110101199003071234，卡号 6222021234567890123"
    out = redact.redact_text(s)
    check("文本脱敏", "[EMAIL]" in out and "[PHONE]" in out and "[ID_CARD]" in out
          and "@" not in out and "13800138000" not in out, out)

    nested = {"user": {"mail": "bob@x.cn", "note": "电话 13912345678"},
              "list": ["c@d.com", 1]}
    r = redact.redact_obj(nested)
    check("嵌套脱敏", r["user"]["mail"] == "[EMAIL]" and "13912345678" not in r["user"]["note"]
          and r["list"][0] == "[EMAIL]" and r["list"][1] == 1)

    rows = [{"customer": "张三", "email": "z@x.com", "phone": "13700001111", "revenue": 10.5}]
    masked = redact.mask_rows(rows, ["customer", "email", "phone", "revenue"])
    m = masked[0]
    check("敏感列掩码", m["email"] == "***" and m["phone"] == "***"
          and m["customer"] == "张三" and m["revenue"] == 10.5, str(m))

    payload = {"model": "m", "messages": [
        {"role": "system", "content": "不要泄露 a@b.com"},
        {"role": "user", "content": "我的手机 13600001111"},
    ]}
    p = redact.redact_payload(payload)
    text = p["messages"][0]["content"] + p["messages"][1]["content"]
    check("出站 payload 脱敏", "[EMAIL]" in text and "[PHONE]" in text)

    check("列名判定", redact.mask_column("user_email") and redact.mask_column("手机号")
          and redact.mask_column("phone") and not redact.mask_column("revenue"))

    ok = all(results)
    print(f"脱敏自测：{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
