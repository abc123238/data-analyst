# HITL 闸门测试：自动批准、fail-closed、交互分支。
import sys

import pytest

from hitl import gate


class _FakeStdin:
    def __init__(self, tty: bool):
        self._tty = tty

    def isatty(self):
        return self._tty


def test_auto_flag_approves(monkeypatch):
    monkeypatch.delenv("HITL", raising=False)
    assert gate.require_approval("x", auto=True, verbose=False) is True


def test_env_auto_approves(monkeypatch):
    monkeypatch.setenv("HITL", "auto")
    assert gate.require_approval("x", verbose=False) is True


def test_non_interactive_denied(monkeypatch):
    monkeypatch.delenv("HITL", raising=False)
    monkeypatch.setattr(sys, "stdin", _FakeStdin(False))
    with pytest.raises(gate.ApprovalDenied):
        gate.require_approval("x", verbose=False)


def test_interactive_yes(monkeypatch):
    monkeypatch.delenv("HITL", raising=False)
    monkeypatch.setattr(sys, "stdin", _FakeStdin(True))
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert gate.require_approval("x", verbose=False) is True


def test_interactive_no_denied(monkeypatch):
    monkeypatch.delenv("HITL", raising=False)
    monkeypatch.setattr(sys, "stdin", _FakeStdin(True))
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    with pytest.raises(gate.ApprovalDenied):
        gate.require_approval("x", verbose=False)
