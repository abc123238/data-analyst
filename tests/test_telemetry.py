# 可观测层测试：计数器、span 生命周期与指标快照结构。
from telemetry import otel


def test_counter_increment_visible_in_snapshot():
    name = "pytest_counter_total"
    before = sum(c["value"] for c in otel.snapshot()["counters"] if c["name"] == name)
    otel.incr(name, 2, case="unit")
    after = sum(c["value"] for c in otel.snapshot()["counters"] if c["name"] == name)
    assert after - before == 2


def test_span_lifecycle_and_dump(tmp_path):
    n = otel.span_count()
    with otel.span("pytest_span", foo="bar"):
        pass
    assert otel.span_count() == n + 1
    out = tmp_path / "metrics.json"
    data = otel.dump_metrics(out)
    assert out.exists()
    assert any(h["name"] == "span_duration_ms" for h in data["histograms"])


def test_usage_summary_shape():
    u = otel.usage_summary()
    assert {"llm_calls", "prompt_tokens", "completion_tokens", "cost_usd"} <= set(u)
