"""O Corretor inspeciona sem escrever: editor só ``view`` e bash com o worktree ``ro`` (D70)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from mat.agents.programmer import ProgrammerAgent
from mat.agents.reviewer import ReviewerAgent
from mat.models.contracts import Implementation, Plan
from mat.sandbox.docker_runner import CommandResult
from mat.settings import AgentProfile
from mat.tools.definitions import BASH_TOOL_SCHEMA, TEXT_EDITOR_VIEW_ONLY_TOOL_SCHEMA
from tests.unit.test_implementation import Block, answer, review, scripted_llm

_PROFILE = AgentProfile(model="m", max_tokens=100)


@pytest.fixture
def runner():
    mock = AsyncMock()
    mock.run_command.return_value = CommandResult(exit_code=0, stdout="1 passed", stderr="")
    return mock


async def _review(tmp_path, runner, *calls):
    llm = scripted_llm(*calls, review(True))
    agent = ReviewerAgent(llm, _PROFILE, tmp_path, runner)
    result = await agent.review(
        Plan(id="p", run_id="r", plan_index=1, approach="x"), Implementation(), "tarefa"
    )
    return llm, result


def _tool(name, **tool_input):
    return answer(Block("tool_use", id="t1", name=name, input=tool_input), stop="tool_use")


async def test_the_reviewer_only_gets_the_view_schema(tmp_path, runner):
    llm, result = await _review(tmp_path, runner)

    assert result.approved
    assert llm.call.await_args.kwargs["tools"] == [
        TEXT_EDITOR_VIEW_ONLY_TOOL_SCHEMA,
        BASH_TOOL_SCHEMA,
    ]


async def test_a_write_asked_by_the_reviewer_changes_nothing(tmp_path, runner):
    llm, _ = await _review(
        tmp_path, runner, _tool("text_editor", command="create", path="a.py", file_text="x")
    )

    assert list(tmp_path.iterdir()) == []
    assert "somente leitura" in str(llm.call.await_args.kwargs["messages"])


async def test_the_reviewer_bash_mounts_the_worktree_read_only(tmp_path, runner):
    await _review(tmp_path, runner, _tool("bash", command="pytest -q"))

    runner.run_command.assert_awaited_once_with(
        tmp_path, ["bash", "-c", "pytest -q"], read_only=True
    )


async def test_the_programmer_keeps_write_access(tmp_path, runner):
    agent = ProgrammerAgent(AsyncMock(), _PROFILE, tmp_path, runner, AsyncMock(), "a" * 40)

    await agent.bash.execute("pytest -q")

    assert "criado" in agent.editor.execute("create", path="a.py", file_text="x")
    runner.run_command.assert_awaited_once_with(tmp_path, ["bash", "-c", "pytest -q"])
