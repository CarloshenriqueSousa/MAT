"""Trava da execução real na entrada da CLI (D68): sem a opção, nada é criado."""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock

import pytest

from mat import cli

_SHA = "a" * 40
_REPO_RUN = ["run", "x", "--repo", ".", "--base", "main", "--base-sha", _SHA]


@pytest.fixture
def commands(monkeypatch) -> dict[str, AsyncMock]:
    mocks = {"run": AsyncMock(return_value=0), "remediate": AsyncMock(return_value=0)}
    monkeypatch.setattr(cli, "cmd_run", mocks["run"])
    monkeypatch.setattr(cli, "cmd_remediate", mocks["remediate"])
    return mocks


def _main(monkeypatch, argv: list[str]) -> int:
    monkeypatch.setattr(sys, "argv", ["mat", *argv])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    return exit_info.value.code


def test_implementation_run_without_consent_exits_before_running(monkeypatch, commands, capsys):
    assert _main(monkeypatch, _REPO_RUN) == 1

    commands["run"].assert_not_called()
    assert "--allow-real-execution" in capsys.readouterr().out


@pytest.mark.parametrize(
    "extra", [["--plan-only"], ["--allow-real-execution"]], ids=["plan-only", "allow"]
)
def test_plan_only_or_consent_runs(monkeypatch, commands, extra):
    assert _main(monkeypatch, [*_REPO_RUN, *extra]) == 0

    commands["run"].assert_awaited_once()


def test_simulation_run_needs_no_consent(monkeypatch, commands):
    assert _main(monkeypatch, ["run", "x"]) == 0

    commands["run"].assert_awaited_once()


def test_remediate_without_consent_exits(monkeypatch, commands):
    assert _main(monkeypatch, ["remediate", "run_1"]) == 1

    commands["remediate"].assert_not_called()


def test_remediate_with_consent_runs(monkeypatch, commands):
    assert _main(monkeypatch, ["remediate", "run_1", "--allow-real-execution"]) == 0

    commands["remediate"].assert_awaited_once_with("run_1", db_path=None)


def test_run_help_shows_the_option(monkeypatch, capsys):
    assert _main(monkeypatch, ["run", "--help"]) == 0

    assert "--allow-real-execution" in capsys.readouterr().out
