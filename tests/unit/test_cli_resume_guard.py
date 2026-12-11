"""``mat resume`` que liga agentes reais exige ``--allow-real-execution`` (D68/D70)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from rich.console import Console

from mat import cli
from mat.cli import cmd_resume, cmd_run
from mat.project import list_branches
from tests.conftest import git, llm_answering
from tests.unit.test_command_policy import ASK_PIP
from tests.unit.test_implementation import (
    CREATE_PING,
    DONE,
    GREEN,
    PLAN,
    RED,
    query,
    review,
    sandbox,
    scripted_llm,
    start,
    verdict,
)
from tests.unit.test_test_change_approval import EDIT_EXISTING_TEST

_ALLOW = "--allow-real-execution"


@pytest.fixture(autouse=True)
def wide_console(monkeypatch):
    """Sem quebra de linha: os comandos sugeridos saem inteiros."""
    monkeypatch.setattr(cli, "console", Console(width=400, color_system=None))


async def _run_id(mat_config: Path) -> str:
    return (await query(mat_config, "SELECT id FROM runs;"))[0]["id"]


async def _state(mat_config: Path) -> tuple:
    """Tudo o que a retomada poderia mudar na run."""
    run = (await query(mat_config, "SELECT * FROM runs;"))[0]
    counts = [
        (await query(mat_config, f"SELECT COUNT(*) AS n FROM {table};"))[0]["n"]
        for table in ("evidence", "checkpoints", "attempts", "dispatches")
    ]
    return tuple(run), counts


async def _assert_refused(mat_config, capsys, llm, runner, **kwargs) -> str:
    """A retomada sem a opção sai com 1, não chama agentes e não muda a run."""
    run_id = await _run_id(mat_config)
    before, calls = await _state(mat_config), llm.call.await_count
    capsys.readouterr()

    code = await cmd_resume(
        run_id, llm=llm, runner=runner, allow_real_execution=False, **kwargs
    )

    assert code == 1
    assert await _state(mat_config) == before
    assert llm.call.await_count == calls
    return capsys.readouterr().out


# ── Aprovar o plano ──────────────────────────────────────────────────────────


async def test_approving_the_plan_without_the_option_is_refused(
    repo, mat_config, capsys, monkeypatch
):
    llm, runner = scripted_llm(PLAN), sandbox()
    await start(repo, llm, runner)
    run_id = await _run_id(mat_config)
    assert f"mat resume {run_id} {_ALLOW}" in capsys.readouterr().out

    def never(*_args, **_kwargs):
        raise AssertionError("os agentes não podem ser montados")

    monkeypatch.setattr(cli, "build_implementation_agents", never)
    out = await _assert_refused(mat_config, capsys, llm, runner)

    assert "(D68)" in out
    assert f"mat resume {run_id} {_ALLOW}" in out
    assert "--plan-only" not in out  # o resume não tem essa opção


async def test_the_refusal_shows_the_exact_command_to_repeat(repo, mat_config, capsys):
    llm, runner = scripted_llm(PLAN), sandbox()
    await start(repo, llm, runner)
    db_path = str(mat_config / "mat.db")

    out = await _assert_refused(
        mat_config, capsys, llm, runner, reason="ok", guidance="rode o ruff", db_path=db_path
    )

    command = out[out.index("mat resume") :]
    for part in (_ALLOW, "--reason=ok", "'--guidance=rode o ruff'", "--db="):
        assert part in command
    assert db_path in command
    assert "--reject" not in command


async def test_approving_the_plan_with_the_option_runs_the_agents(repo, mat_config):
    llm = scripted_llm(PLAN, CREATE_PING, DONE, review(True), verdict(True))
    runner = sandbox()
    await start(repo, llm, runner)

    assert await cmd_resume(
        await _run_id(mat_config), llm=llm, runner=runner, allow_real_execution=True
    ) == 0

    assert llm.call.await_count == 5


# ── Decisões que não ligam agentes ───────────────────────────────────────────


async def test_rejecting_the_plan_needs_no_option(repo, mat_config, capsys):
    await start(repo, scripted_llm(PLAN), sandbox())
    run_id = await _run_id(mat_config)
    assert f"mat resume {run_id} --reject`" in capsys.readouterr().out

    assert await cmd_resume(run_id, reject=True, allow_real_execution=False) == 0

    assert (await query(mat_config, "SELECT status FROM runs;"))[0]["status"] == "cancelled"


async def test_failure_pause_suggests_the_option_and_only_the_rejection_is_free(
    repo, mat_config, capsys
):
    llm = scripted_llm(PLAN, CREATE_PING, DONE, review(True), DONE, review(True))
    runner = sandbox(RED, RED)
    await start(repo, llm, runner)
    run_id = await _run_id(mat_config)
    capsys.readouterr()
    await cmd_resume(run_id, llm=llm, runner=runner)
    assert f"mat resume {run_id} {_ALLOW} --guidance" in capsys.readouterr().out

    await _assert_refused(mat_config, capsys, llm, runner, guidance="rode o ruff")
    assert await cmd_resume(run_id, reject=True, allow_real_execution=False) == 0

    assert (await query(mat_config, "SELECT status FROM runs;"))[0]["status"] == "cancelled"


@pytest.mark.parametrize(("reject", "status"), [(False, "passed"), (True, "cancelled")])
async def test_deciding_the_delivery_needs_no_option(repo, mat_config, capsys, reject, status):
    llm = scripted_llm(PLAN, CREATE_PING, DONE, review(True), verdict(True))
    runner = sandbox()
    await start(repo, llm, runner)
    run_id = await _run_id(mat_config)
    capsys.readouterr()
    await cmd_resume(run_id, llm=llm, runner=runner)
    out = capsys.readouterr().out
    assert f"mat resume {run_id} --reject" in out
    assert _ALLOW not in out

    assert await cmd_resume(run_id, reject=reject, allow_real_execution=False) == 0

    assert (await query(mat_config, "SELECT status FROM runs;"))[0]["status"] == status


async def test_planning_runs_need_no_option(repo, mat_config, fake_llm, fake_runner, capsys):
    sha = (await list_branches(repo))[0].sha
    await cmd_run(
        "x",
        repo=str(repo),
        base="main",
        base_sha=sha,
        plan_only=True,
        llm=fake_llm,
        runner=fake_runner,
    )
    run_id = await _run_id(mat_config)
    out = capsys.readouterr().out
    assert f"mat resume {run_id}`" in out
    assert _ALLOW not in out

    assert await cmd_resume(run_id, allow_real_execution=False) == 0


async def test_failure_pause_of_a_planning_run_does_not_suggest_the_option(
    repo, mat_config, fake_runner, capsys
):
    sha = (await list_branches(repo))[0].sha
    await cmd_run(
        "x",
        repo=str(repo),
        base="main",
        base_sha=sha,
        plan_only=True,
        llm=llm_answering({"is_ambiguous": True, "ambiguity_reason": "GET ou POST?"}),
        runner=fake_runner,
    )

    out = capsys.readouterr().out
    assert f"mat resume {await _run_id(mat_config)} --guidance" in out
    assert _ALLOW not in out


async def test_simulation_runs_need_no_option(mat_config, capsys):
    await cmd_run("x", supervised=True)
    run_id = await _run_id(mat_config)
    assert _ALLOW not in capsys.readouterr().out

    assert await cmd_resume(run_id, allow_real_execution=False) == 0


# ── Pausas no meio da tentativa: a recusa também volta ao Programador ────────


def _assert_mid_attempt_suggestions(out: str, run_id: str) -> None:
    assert f"mat resume {run_id} {_ALLOW}" in out
    assert f"mat resume {run_id} --reject {_ALLOW}" in out


@pytest.mark.parametrize("reject", [False, True])
async def test_command_approval_needs_the_option(repo, mat_config, capsys, reject):
    llm, runner = scripted_llm(PLAN, ASK_PIP), sandbox()
    await start(repo, llm, runner)
    run_id = await _run_id(mat_config)
    capsys.readouterr()
    await cmd_resume(run_id, llm=llm, runner=runner)
    _assert_mid_attempt_suggestions(capsys.readouterr().out, run_id)

    out = await _assert_refused(mat_config, capsys, llm, runner, reject=reject)

    assert ("--reject" in out) is reject


@pytest.mark.parametrize("reject", [False, True])
async def test_test_change_approval_needs_the_option(repo, mat_config, capsys, reject):
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text(
        "def test_app():\n    assert 1 == 1\n", encoding="utf-8", newline="\n"
    )
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "-m", "testes")
    llm = scripted_llm(PLAN, EDIT_EXISTING_TEST, DONE, review(True))
    runner = sandbox(GREEN, GREEN)
    await start(repo, llm, runner)
    run_id = await _run_id(mat_config)
    capsys.readouterr()
    await cmd_resume(run_id, llm=llm, runner=runner)
    _assert_mid_attempt_suggestions(capsys.readouterr().out, run_id)

    await _assert_refused(mat_config, capsys, llm, runner, reject=reject)


# ── Entrada da CLI ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(("extra", "allowed"), [([], False), ([_ALLOW], True)])
def test_main_passes_the_option_to_the_command(monkeypatch, extra, allowed):
    command = AsyncMock(return_value=0)
    monkeypatch.setattr(cli, "cmd_resume", command)
    monkeypatch.setattr(sys, "argv", ["mat", "resume", "run_1", *extra])

    with pytest.raises(SystemExit) as exit_info:
        cli.main()

    assert exit_info.value.code == 0
    assert command.await_args.kwargs["allow_real_execution"] is allowed
