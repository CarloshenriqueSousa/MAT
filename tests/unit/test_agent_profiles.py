"""Perfis de agente sem sampling: effort e max_tokens do perfil chegam ao LLM (D68)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from mat.agents.llm import LLMClient, LLMResponse
from mat.agents.programmer import ProgrammerAgent
from mat.agents.reviewer import ReviewerAgent
from mat.models.contracts import Implementation, Plan
from mat.settings import AgentProfile, load_config

_CONFIGS = Path(__file__).resolve().parents[2] / "configs"
_LLM_ROLES = ("analyst", "programmer", "reviewer", "verifier")


def test_real_agents_yaml_has_effort_and_room_for_thinking():
    agents = load_config(
        mat_path=_CONFIGS / "mat.yaml", agents_path=_CONFIGS / "agents.yaml"
    ).agents

    for role in _LLM_ROLES:
        assert agents[role].effort in {"low", "medium", "high", "xhigh", "max"}, role
        assert agents[role].max_tokens >= 16000, role
    assert agents["tester_happy"].effort is None
    assert "temperature" not in AgentProfile.model_fields


def test_invalid_effort_fails_to_load():
    with pytest.raises(ValidationError):
        AgentProfile.model_validate({"model": "m", "max_tokens": 10, "effort": "turbo"})


def test_legacy_sampling_field_is_ignored():
    profile = AgentProfile.model_validate({"model": "m", "max_tokens": 10, "temperature": 0.2})

    assert not hasattr(profile, "temperature")
    assert profile.effort is None


def _llm() -> AsyncMock:
    llm = AsyncMock(spec=LLMClient)
    llm.call.return_value = LLMResponse(
        content=[SimpleNamespace(type="text", text="{}")],
        stop_reason="end_turn",
        input_tokens=1,
        output_tokens=1,
        raw_message=None,
    )
    return llm


_PROFILE = AgentProfile(model="m", max_tokens=16000, effort="high")
_PLAN = Plan(id="p", run_id="r", plan_index=1, approach="a")


async def test_programmer_uses_profile_max_tokens(tmp_path):
    llm = _llm()
    worktrees = MagicMock(get_diff=AsyncMock(return_value=""))
    agent = ProgrammerAgent(llm, _PROFILE, tmp_path, MagicMock(), worktrees, "a" * 40)

    await agent.implement(_PLAN, task_description="t")

    kwargs = llm.call.await_args.kwargs
    assert (kwargs["max_tokens"], kwargs["effort"]) == (16000, "high")


async def test_reviewer_uses_profile_max_tokens(tmp_path):
    llm = _llm()
    agent = ReviewerAgent(llm, _PROFILE, tmp_path, MagicMock())

    await agent.review(_PLAN, Implementation(), "t")

    kwargs = llm.call.await_args.kwargs
    assert (kwargs["max_tokens"], kwargs["effort"]) == (16000, "high")
