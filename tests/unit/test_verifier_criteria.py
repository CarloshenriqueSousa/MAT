"""Verificador só aprova com os quatro critérios presentes e verdadeiros (D71, CA1/CA2)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from mat.agents.llm import LLMClient, LLMResponse
from mat.agents.verifier import REQUIRED_CRITERIA, VerifierAgent
from mat.models.contracts import DeterministicGateResult, Implementation, Plan, TestResult
from mat.settings import AgentProfile

PLAN = Plan(id="p", run_id="r", plan_index=1, approach="a")
GATE_OK = DeterministicGateResult(passed=True)
TESTS_OK = TestResult(agent_type="tester_happy", passed=True)
ALL_TRUE = dict.fromkeys(REQUIRED_CRITERIA, True)


def _verifier(body: dict | None = None) -> tuple[VerifierAgent, AsyncMock]:
    llm = AsyncMock(spec=LLMClient)
    llm.call.return_value = LLMResponse(
        content=[SimpleNamespace(type="text", text=json.dumps(body or {}))],
        stop_reason="end_turn",
        input_tokens=1,
        output_tokens=1,
        raw_message=None,
    )
    return VerifierAgent(llm, AgentProfile(model="m", max_tokens=100)), llm


async def _verify(body: dict, gate=GATE_OK, tests=TESTS_OK):
    verifier, _ = _verifier(body)
    return await verifier.verify(PLAN, Implementation(), gate, tests, "t")


async def test_approval_without_criteria_is_rejected():
    assert not (await _verify({"approved": True})).approved


async def test_approval_with_three_of_four_criteria_is_rejected():
    criteria = dict(ALL_TRUE)
    del criteria["no_unintended_changes"]

    assert not (await _verify({"approved": True, "criteria": criteria})).approved


async def test_approval_with_all_four_true_stands():
    assert (await _verify({"approved": True, "criteria": ALL_TRUE})).approved


async def test_string_true_counts_as_not_met():
    verdict = await _verify(
        {"approved": True, "criteria": {**ALL_TRUE, "test_coverage_valid": "true"}}
    )

    assert not verdict.approved
    assert verdict.criteria["test_coverage_valid"] is False


@pytest.mark.parametrize(
    ("gate", "tests", "cited"),
    [
        (DeterministicGateResult(passed=False), TESTS_OK, ["gate_failure"]),
        (GATE_OK, TestResult(agent_type="tester_happy", passed=False), ["test_failure"]),
        (
            DeterministicGateResult(passed=False),
            TestResult(agent_type="tester_happy", passed=False),
            ["gate_failure", "test_failure"],
        ),
    ],
)
async def test_automatic_rejection_claims_only_what_it_evaluated(gate, tests, cited):
    verifier, llm = _verifier()

    verdict = await verifier.verify(PLAN, Implementation(), gate, tests, "t")

    llm.call.assert_not_awaited()
    assert not verdict.approved
    assert verdict.evidence_cited == cited
    assert verdict.criteria["gate_and_tests_passed"] is False
    assert verdict.criteria["meets_objective"] is None
    assert verdict.criteria["test_coverage_valid"] is None
    assert verdict.criteria["no_unintended_changes"] is None
