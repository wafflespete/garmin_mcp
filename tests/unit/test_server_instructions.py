"""Tests for GARMIN_MCP_INSTRUCTIONS_FILE (server instructions sent at initialize)."""

from unittest.mock import Mock

import pytest
from mcp.server.fastmcp import FastMCP

import garmin_mcp
from garmin_mcp import _resolve_instructions


def test_unset_means_no_instructions(monkeypatch):
    monkeypatch.delenv("GARMIN_MCP_INSTRUCTIONS_FILE", raising=False)
    assert _resolve_instructions() is None


def test_blank_value_means_no_instructions(monkeypatch):
    monkeypatch.setenv("GARMIN_MCP_INSTRUCTIONS_FILE", "   ")
    assert _resolve_instructions() is None


def test_file_text_is_read_and_stripped(monkeypatch, tmp_path):
    path = tmp_path / "instructions.md"
    path.write_text("\n  Use miles. Runs are planned by pace.  \n", encoding="utf-8")
    monkeypatch.setenv("GARMIN_MCP_INSTRUCTIONS_FILE", str(path))
    assert _resolve_instructions() == "Use miles. Runs are planned by pace."


def test_empty_file_means_no_instructions(monkeypatch, tmp_path):
    path = tmp_path / "empty.md"
    path.write_text("\n\n", encoding="utf-8")
    monkeypatch.setenv("GARMIN_MCP_INSTRUCTIONS_FILE", str(path))
    assert _resolve_instructions() is None


def test_missing_file_raises_with_the_path(monkeypatch, tmp_path):
    missing = tmp_path / "nope.md"
    monkeypatch.setenv("GARMIN_MCP_INSTRUCTIONS_FILE", str(missing))
    with pytest.raises(ValueError, match="Cannot read GARMIN_MCP_INSTRUCTIONS_FILE") as exc_info:
        _resolve_instructions()
    assert str(missing) in str(exc_info.value)


def test_main_passes_instructions_to_the_server(monkeypatch, tmp_path):
    path = tmp_path / "instructions.md"
    path.write_text("Coach the athlete in miles.", encoding="utf-8")
    monkeypatch.setenv("GARMIN_MCP_INSTRUCTIONS_FILE", str(path))
    monkeypatch.setattr(garmin_mcp, "init_api", lambda _email, _password: Mock())
    seen = []
    monkeypatch.setattr(FastMCP, "run", lambda self, **_kwargs: seen.append(self.instructions))

    garmin_mcp.main()

    assert seen == ["Coach the athlete in miles."]


def test_main_exits_before_garmin_login_when_file_is_missing(monkeypatch, tmp_path, capsys):
    init_api = Mock()
    monkeypatch.setenv("GARMIN_MCP_INSTRUCTIONS_FILE", str(tmp_path / "missing.md"))
    monkeypatch.setattr(garmin_mcp, "init_api", init_api)
    monkeypatch.setattr(FastMCP, "run", lambda _self, **_kwargs: None)

    with pytest.raises(SystemExit) as exc_info:
        garmin_mcp.main()

    assert exc_info.value.code == 1
    assert "GARMIN_MCP_INSTRUCTIONS_FILE" in capsys.readouterr().err
    init_api.assert_not_called()
