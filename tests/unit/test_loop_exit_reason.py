"""Todo loop de agente devolve o motivo de parada (D71, CA5)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from mat.agents.llm import LLMClient, LLMResponse
from mat.agents.loop import AgentLoop
from mat.engine.budget import AttemptBudget


def _response(*blocks: SimpleNamespace, stop: str = "end_turn") -> LLMResponse:
    return LLMResponse(
        content=list(blocks), stop_reason=stop, input_tokens=6, output_tokens=4, raw_message=None
    )


TOOL_CALL = _response(
    SimpleNamespace(type="tool_use", id="t1", name="ferramenta", input={}), stop="tool_use"
)
DONE = _response(SimpleNamespace(type="text", text="pronto"))


def _loop(*responses: LLMResponse, repeat: LLMResponse | None = None) -> tuple[AgentLoop, AsyncMock]:
    llm = AsyncMock(spec=LLMClient)
    if repeat is not None:
        llm.call.return_value = repeat
    else:
        llm.call.side_effect = list(responses)
    loop = AgentLoop(
        llm=llm,
        model="m",
        system_prompt="s",
        tools=[{"name": "ferramenta"}],
        tool_dispatchers={"ferramenta": lambda: "ok"},
    )
    return loop, llm


async def test_normal_end_is_completed():
    loop, _ = _loop(TOOL_CALL, DONE)

    result = await loop.run("x")

    assert result.exit_reason == "completed"


async def test_running_out_of_turns_is_max_turns():
    loop, llm = _loop(repeat=TOOL_CALL)

    result = await loop.run("x", max_turns=3)

    assert result.exit_reason == "max_turns"
    assert llm.call.await_count == 3


async def test_small_token_budget_is_budget_tokens():
    loop, llm = _loop(repeat=TOOL_CALL)

    result = await loop.run("x", budget=AttemptBudget(token_budget=15))

    assert result.exit_reason == "budget_tokens"
    assert llm.call.await_count == 2


async def test_no_time_left_is_budget_time():
    loop, llm = _loop(repeat=TOOL_CALL)

    result = await loop.run("x", budget=AttemptBudget(timeout_seconds=0))

    assert result.exit_reason == "budget_time"
    llm.call.assert_not_awaited()
