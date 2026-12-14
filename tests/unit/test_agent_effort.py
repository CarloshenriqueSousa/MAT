"""O ``effort`` do perfil do Analista e do Verificador chega a ``call()`` (D68, CA9)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from mat.agents.analyst import AnalystAgent
from mat.agents.llm import LLMClient, LLMResponse
from mat.agents.verifier import REQUIRED_CRITERIA, VerifierAgent
from mat.gate.baseline import BaselineMeasurer
from mat.models.contracts import (
    Baseline,
    DeterministicGateResult,
    Implementation,
    Plan,
    TestResult,
)
from mat.settings import AgentProfile

PROFILE = AgentProfile(model="m", max_tokens=16000, effort="xhigh")


def _llm(body: dict) -> AsyncMock:
    llm = AsyncMock(spec=LLMClient)
    llm.call.return_value = LLMResponse(
        content=[SimpleNamespace(type="text", text=json.dumps(body))],
        stop_reason="end_turn",
        input_tokens=1,
        output_tokens=1,
        raw_message=None,
    )
    return llm


async def test_analyst_sends_the_profile_effort(tmp_path):
    llm = _llm({"approach": "a", "risk_level": "low", "impacted_files": [], "is_ambiguous": False})
    measurer = AsyncMock(spec=BaselineMeasurer)
    measurer.measure.return_value = Baseline(id="b", run_id="r", pytest_passed=1, pytest_total=1)
    analyst = AnalystAgent(
        llm=llm, profile=PROFILE, worktree_path=tmp_path, baseline_measurer=measurer
    )

    await analyst.analyze("r", 1, "t")

    assert llm.call.await_args.kwargs["effort"] == "xhigh"


async def test_verifier_sends_the_profile_effort():
    llm = _llm({"approved": True, "criteria": dict.fromkeys(REQUIRED_CRITERIA, True)})
    verifier = VerifierAgent(llm=llm, profile=PROFILE)

    await verifier.verify(
        Plan(id="p", run_id="r", plan_index=1, approach="a"),
        Implementation(),
        DeterministicGateResult(passed=True),
        TestResult(agent_type="tester_happy", passed=True),
        "t",
    )

    assert llm.call.await_args.kwargs["effort"] == "xhigh"
