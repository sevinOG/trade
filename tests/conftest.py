"""Test isolation for standalone Trade tests."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_trade_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADE_HOME", str(tmp_path / "trade_home"))
