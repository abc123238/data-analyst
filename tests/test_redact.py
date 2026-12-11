# PII 脱敏测试：文本模式、嵌套对象、OpenAI payload 与按列掩码。
from enterprise import redact


def test_redact_text_each_pattern():
    assert redact.redact_text("a.b+c@mail.com") == "[EMAIL]"
    assert redact.redact_text("电话 13800138000") == "电话 [PHONE]"
    assert redact.redact_text("110101199001011234") == "[ID_CARD]"
    assert redact.redact_text("6222020200112233445") == "[CARD]"


def test_redact_text_non_string_passthrough():
    assert redact.redact_text(123) == 123


def test_redact_obj_nested():
    out = redact.redact_obj({"u": {"email": "a@b.com"}, "xs": ["13800138000"]})
    assert out["u"]["email"] == "[EMAIL]"
    assert out["xs"] == ["[PHONE]"]


def test_redact_payload_messages():
    payload = {"model": "m", "messages": [{"role": "user", "content": "找 a@b.com"}]}
    out = redact.redact_payload(payload)
    assert out["messages"][0]["content"] == "找 [EMAIL]"
    assert payload["messages"][0]["content"] == "找 a@b.com"   # 不修改入参


def test_mask_rows_sensitive_columns_only():
    rows = [{"email": "a@b.com", "revenue": 1.5}]
    out = redact.mask_rows(rows, ["email", "revenue"])
    assert out[0]["email"] == "***"
    assert out[0]["revenue"] == 1.5


def test_mask_column_detects_sensitive_names():
    assert redact.mask_column("customer_phone") is True
    assert redact.mask_column("邮箱") is True
    assert redact.mask_column("revenue") is False
    assert redact.mask_column("") is False
