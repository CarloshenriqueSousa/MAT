"""Baseline, gate e Tester executam o código-alvo com o worktree somente leitura (D69)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from mat.agents.llm import LLMClient
from mat.agents.testers.happy_path import TesterHappyAgent
from mat.gate.baseline import BaselineMeasurer
from mat.gate.deterministic import DeterministicGate
from mat.models.contracts import Baseline, Implementation, Plan
from mat.sandbox.docker_runner import CommandResult, DockerRunner
from mat.settings import AgentProfile


@pytest.fixture
def runner() -> AsyncMock:
    mock = AsyncMock(spec=DockerRunner)
    mock.run_pytest.return_value = CommandResult(
        exit_code=0, stdout="collected 2 items\nTOTAL 10 0 100%\n2 passed in 0.01s\n", stderr=""
    )
    mock.run_ruff.return_value = CommandResult(exit_code=0, stdout="", stderr="")
    return mock


async def test_baseline_measures_with_read_only_worktree(runner, tmp_path):
    await BaselineMeasurer(runner).measure("run_1", tmp_path)

    runner.run_pytest.assert_awaited_once_with(
        tmp_path, extra_args=["-v", "--cov=."], read_only=True
    )
    runner.run_ruff.assert_awaited_once_with(tmp_path, read_only=True)


async def test_gate_evaluates_with_read_only_worktree(runner, tmp_path):
    baseline = Baseline(id="base_1", run_id="run_1", pytest_passed=2, pytest_total=2)

    result = await DeterministicGate(runner).evaluate(tmp_path, baseline)

    assert result.passed
    runner.run_pytest.assert_awaited_once_with(
        tmp_path, extra_args=["-v", "--cov=."], read_only=True
    )
    runner.run_ruff.assert_awaited_once_with(tmp_path, read_only=True)


async def test_tester_runs_with_read_only_worktree(runner, tmp_path):
    tester = TesterHappyAgent(
        llm=AsyncMock(spec=LLMClient),
        profile=AgentProfile(model="modelo-tester", max_tokens=1000),
        worktree_path=tmp_path,
        docker_runner=runner,
    )

    result = await tester.test(
        AsyncMock(spec=Plan), Implementation(modified_files=["app.py"], diff="")
    )

    assert result.passed
    runner.run_pytest.assert_awaited_once_with(tmp_path, extra_args=["-v"], read_only=True)
