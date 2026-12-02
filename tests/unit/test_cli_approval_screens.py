"""Telas de decisão: texto de agente e do repo-alvo sem controles nem markup (D63/D70)."""

from __future__ import annotations

import hashlib
import json

import pytest
from rich.console import Console

from mat import cli
from mat.cli import cmd_cancel, cmd_report, cmd_resume, cmd_run
from mat.db.connection import Database
from mat.engine.state_machine import ExecutionMode
from mat.gate.deterministic import find_existing_test_changes
from mat.models.contracts import Plan, TestScenario
from mat.project import DirtyCheckoutError
from tests.conftest import git

# Apaga a linha, volta ao início, inverte a direção, largura zero e markup do Rich.
_HOSTILE = "antes\x1b[2K\rmeio\u202e\u200b\u2066[/bold][red]:warning:"
_SHOWN = "antes?[2K\\rmeio???[/bold][red]:warning:"


@pytest.fixture(autouse=True)
def wide_console(monkeypatch):
    monkeypatch.setattr(cli, "console", Console(width=400, color_system=None))


def _assert_literal(out: str, times: int = 1) -> None:
    assert out.count(_SHOWN) == times
    for raw in ("\x1b", "\r", "\u202e", "\u200b", "\u2066"):
        assert raw not in out


def _pause(predicate: str, content: dict) -> None:
    cli._print_pause("run_1", predicate, content, ExecutionMode.IMPLEMENTATION)


# ── Pausas ───────────────────────────────────────────────────────────────────


def test_pause_reasons_and_files_are_literal(capsys):
    _pause("validation_failed", {"reason": _HOSTILE, "modified_files": [_HOSTILE]})

    _assert_literal(capsys.readouterr().out, times=2)


def test_pause_list_of_reasons_is_literal(capsys):
    _pause("baseline_failing", {"reasons": [_HOSTILE, _HOSTILE]})

    _assert_literal(capsys.readouterr().out, times=2)


def test_requested_command_is_literal(capsys):
    _pause("command_approval", {"command": _HOSTILE})

    _assert_literal(capsys.readouterr().out)


def test_changed_tests_are_literal(capsys):
    _pause("test_change_approval", {"test_changes": [{"path": _HOSTILE, "diff": _HOSTILE}]})

    _assert_literal(capsys.readouterr().out, times=2)


@pytest.mark.parametrize(
    "char", ["\u061c", "\u200b", "\u200f", "\u2028", "\u202a", "\u202e", "\u2066", "\u2069", "\ufeff"]
)
def test_invisible_and_bidirectional_controls_become_visible(char):
    assert cli._printable(f"a{char}b") == "a?b"


def test_ordinary_text_is_kept():
    assert cli._printable("ação → “ok” 日本\n\tx") == "ação → “ok” 日本\n\tx"


# ── Diff completo dos testes (CA10) ──────────────────────────────────────────


def test_the_whole_test_diff_is_shown_and_matches_the_approved_hash(capsys):
    added = [f"+    assert {i} == {i}  # {'x' * 40}" for i in range(200)]
    diff = "\n".join(
        [
            "diff --git a/tests/test_app.py b/tests/test_app.py",
            "index 1111111..2222222 100644",
            "--- a/tests/test_app.py",
            "+++ b/tests/test_app.py",
            f"@@ -1 +1,{len(added)} @@",
            *added,
            "",
        ]
    )
    assert len(diff) > 4000

    change = find_existing_test_changes(diff)[0]

    assert change.diff == diff
    assert hashlib.sha256(change.diff.encode("utf-8")).hexdigest() == change.sha256
    _pause("test_change_approval", {"test_changes": [change.model_dump()]})
    shown = [line.strip("│ ") for line in capsys.readouterr().out.splitlines()]
    start = shown.index(diff.splitlines()[0])
    assert shown[start : start + len(diff.splitlines())] == diff.splitlines()


# ── Plano e base ─────────────────────────────────────────────────────────────


def test_plan_is_literal(capsys):
    cli._print_plan(
        Plan(
            id="p",
            run_id="r",
            plan_index=1,
            approach=_HOSTILE,
            risk_level=_HOSTILE,
            impacted_files=[_HOSTILE],
            test_scenarios=[TestScenario(name=_HOSTILE, type=_HOSTILE, description=_HOSTILE)],
        )
    )

    _assert_literal(capsys.readouterr().out, times=6)


def test_baseline_outputs_are_literal(capsys):
    cli._print_baseline_outputs({"pytest_output_tail": _HOSTILE, "ruff_output_tail": _HOSTILE})

    _assert_literal(capsys.readouterr().out, times=2)


# ── Relatório, checkout sujo e erros ─────────────────────────────────────────


async def test_report_shows_pause_and_failure_reason_as_text(mat_config, capsys):
    db = Database(mat_config / "mat.db")
    await db.init_schema()
    await db.execute(
        "INSERT INTO runs (id, status, execution_mode, repo_path, base_ref, base_sha, "
        "work_branch) VALUES ('r', 'awaiting_human', 'implementation', ?, ?, 'sha', ?);",
        (_HOSTILE, _HOSTILE, _HOSTILE),
    )
    await db.execute(
        "INSERT INTO evidence (evidence_id, run_id, agent_type, predicate, content) "
        "VALUES ('e', 'r', 'programmer', 'agent_failure_escalated', ?);",
        (json.dumps({"reason": _HOSTILE}),),
    )
    await db.execute("INSERT INTO plans (id, run_id, plan_index) VALUES ('p', 'r', 1);")
    await db.execute(
        "INSERT INTO attempts (id, run_id, plan_id, attempt_index, status, failure_reason) "
        "VALUES ('a', 'r', 'p', 1, 'failed', ?);",
        (_HOSTILE,),
    )
    await db.close()

    assert await cmd_report("r") == 0

    # Repositório, base, branch, pausa e motivo da falha.
    _assert_literal(capsys.readouterr().out, times=5)


async def test_dirty_checkout_files_are_literal(repo, mat_config, capsys, monkeypatch):
    async def dirty(*_args):
        raise DirtyCheckoutError(repo, [_HOSTILE])

    monkeypatch.setattr("mat.project.prepare_workspace", dirty)
    sha = git(repo, "rev-parse", "HEAD")

    assert await cmd_run(
        "x", repo=str(repo), base="main", base_sha=sha, llm=object(), runner=object()
    ) == 0

    _assert_literal(capsys.readouterr().out)


@pytest.mark.parametrize("command", [cmd_resume, cmd_cancel])
async def test_errors_about_the_run_are_literal(mat_config, capsys, command):
    assert await command(_HOSTILE) == 1

    _assert_literal(capsys.readouterr().out)
