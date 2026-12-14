"""Corretor coerente com o objetivo e com o orçamento (D71, CA3)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from mat.agents.llm import LLMClient, LLMResponse
from mat.agents.reviewer import ReviewerAgent
from mat.engine.budget import AttemptBudget
from mat.models.contracts import Implementation, Plan
from mat.settings import AgentProfile

PLAN = Plan(id="p", run_id="r", plan_index=1, approach="a")


def _reviewer(tmp_path, body: dict) -> tuple[ReviewerAgent, AsyncMock]:
    llm = AsyncMock(spec=LLMClient)
    llm.call.return_value = LLMResponse(
        content=[SimpleNamespace(type="text", text=json.dumps(body))],
        stop_reason="end_turn",
        input_tokens=1,
        output_tokens=1,
        raw_message=None,
    )
    return ReviewerAgent(llm, AgentProfile(model="m", max_tokens=100), tmp_path, MagicMock()), llm


async def test_approval_without_meeting_the_objective_is_rejected(tmp_path):
    reviewer, _ = _reviewer(
        tmp_path, {"approved": True, "issues": [], "meets_task_objective": False}
    )

    result = await reviewer.review(PLAN, Implementation(), "t")

    assert result.approved is False
    assert result.exit_reason == "completed"


async def test_approval_meeting_the_objective_stands(tmp_path):
    reviewer, _ = _reviewer(
        tmp_path, {"approved": True, "issues": [], "meets_task_objective": True}
    )

    assert (await reviewer.review(PLAN, Implementation(), "t")).approved is True


async def test_no_budget_before_the_first_turn_rejects_with_the_cause(tmp_path):
    reviewer, llm = _reviewer(
        tmp_path, {"approved": True, "issues": [], "meets_task_objective": True}
    )
    budget = AttemptBudget(token_budget=10, tokens_used=10)

    result = await reviewer.review(PLAN, Implementation(), "t", budget=budget)

    llm.call.assert_not_awaited()
    assert result.approved is False
    assert result.issues == ["orçamento esgotado antes da revisão"]
    assert result.exit_reason == "budget_tokens"
