# 技能渐进加载测试：索引只读 front-matter，按需加载正文。
from skills import loader

_EXPECTED = {"overview", "revenue-trend", "category-breakdown", "region-analysis"}


def test_list_skills_covers_all_four():
    items = loader.list_skills()
    assert {s["name"] for s in items} == _EXPECTED
    assert all(s["description"] for s in items)


def test_load_returns_meta_and_body():
    sk = loader.load("revenue-trend")
    assert sk is not None
    assert sk["meta"]["name"] == "revenue-trend"
    assert "status='completed'" in sk["body"]


def test_every_skill_has_completed_filter():
    for name in _EXPECTED:
        sk = loader.load(name)
        assert sk is not None and "completed" in sk["body"], name


def test_load_missing_returns_none():
    assert loader.load("no-such-skill") is None


def test_parse_without_front_matter():
    meta, body = loader._parse("plain text")
    assert meta == {} and body == "plain text"
