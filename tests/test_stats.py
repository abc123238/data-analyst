# 统计工具纯函数测试：McNemar 精确检验、配对计数、Wilson 置信区间。
import pytest

from eval.bird_mcnemar import mcnemar_chi2, mcnemar_exact, pair
from eval.selfcheck_bench import wilson_ci


def test_mcnemar_degenerate():
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_chi2(0, 0) == (0.0, 1.0)


def test_mcnemar_extreme_and_symmetric():
    assert mcnemar_exact(5, 0) == pytest.approx(0.0625)
    assert mcnemar_exact(0, 5) == mcnemar_exact(5, 0)
    assert mcnemar_exact(10, 2) < 0.05


def test_pair_counts_and_labels():
    base = {"q1": {"ok": True}, "q2": {"ok": True}, "q3": {"ok": False}, "q4": {"ok": False}}
    treat = {"q1": {"ok": True}, "q2": {"ok": False}, "q3": {"ok": True},
             "q4": {"ok": False}, "q5": {"ok": True}}
    r = pair(base, treat)
    assert (r["n"], r["a"], r["b"], r["c"], r["d"]) == (4, 1, 1, 1, 1)
    assert r["dropped_treat"] == 1
    assert r["status"]["q2"] == "lost"
    assert r["status"]["q3"] == "gained"


def test_wilson_bounds():
    assert wilson_ci(0, 0) == (0.0, 0.0)
    lo, hi = wilson_ci(24, 24)
    assert 0 < lo < 1 and hi == 1.0
    lo0, hi0 = wilson_ci(0, 24)
    assert lo0 == 0.0 and hi0 < 1
