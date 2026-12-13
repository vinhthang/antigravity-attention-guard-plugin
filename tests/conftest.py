"""Autouse pytest fixture isolating AGY_APP_DATA_DIR per test."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_agy_app_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent tests from writing PRIMARY_TOOL_DENIED events into live attention_guard.db."""
    app_data = tmp_path / "agy_app_data"
    app_data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGY_APP_DATA_DIR", str(app_data))
