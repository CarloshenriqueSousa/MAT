"""A visão com reserva para o Programador antes da fatia do Corretor (D71, CA4)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from mat.agents.llm import LLMClient, LLMResponse
from mat.agents.loop import AgentLoop
from mat.engine.budget import AttemptBudget


def test_view_stops_when_only_the_reserve_is_left():
    budget = AttemptBudget(token_budget=100)
    view = budget.reserve(25, 0)

    view.record_tokens(30)
    assert not view.is_exhausted  # 45 acima da reserva cobrem outro turno de 30
    view.record_tokens(30)
    assert view.is_token_exhausted  # 15 acima da reserva não cobrem outro turno de 30


def test_view_with_nothing_above_the_reserve_is_exhausted_before_any_turn():
    budget = AttemptBudget(token_budget=100, tokens_used=75)

    assert budget.reserve(25, 0).is_exhausted
    assert not budget.is_exhausted


def test_record_tokens_adds_to_the_original_and_leaves_the_reserve():
    budget = AttemptBudget(token_budget=100)
    view = budget.reserve(25, 0)

    view.record_tokens(30)
    view.record_tokens(30)

    assert budget.tokens_used == 60
    assert view.is_exhausted
    assert not budget.is_exhausted
    assert budget.remaining_tokens >= 25


def test_view_times_out_before_the_original():
    budget = AttemptBudget(timeout_seconds=100)
    budget.start_time -= 80

    assert budget.reserve(0, 25).is_timed_out
    assert not budget.is_timed_out


async def test_programmer_stops_after_two_turns_of_thirty_not_three():
    llm = AsyncMock(spec=LLMClient)
    llm.call.return_value = LLMResponse(
        content=[SimpleNamespace(type="tool_use", id="t", name="f", input={})],
        stop_reason="tool_use",
        input_tokens=20,
        output_tokens=10,
        raw_message=None,
    )
    loop = AgentLoop(
        llm=llm, model="m", system_prompt="s", tools=[], tool_dispatchers={"f": lambda: "ok"}
    )
    budget = AttemptBudget(token_budget=100)

    result = await loop.run("x", budget=budget.reserve(25, 0))

    assert llm.call.await_count == 2
    assert result.exit_reason == "budget_tokens"
    assert budget.tokens_used == 60
    assert not budget.is_exhausted
