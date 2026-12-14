"""Falha da tentativa com a causa real da parada de um agente (D71, CA4/CA5)."""

from __future__ import annotations

import json

import pytest

from mat.agents.stubs import (
    AnalystStub,
    GateStub,
    ProgrammerStub,
    ReviewerStub,
    TesterHappyStub,
    VerifierStub,
)
from mat.db.connection import Database
from mat.engine.budget import ReservedBudget
from mat.engine.orchestrator import PipelineOrchestrator
from mat.engine.state_machine import RunStatus
from mat.models.contracts import Implementation, ReviewResult
from mat.settings import AppConfig, MatConfig


@pytest.fixture
def config(tmp_path) -> AppConfig:
    mat_cfg = MatConfig()
    mat_cfg.paths.db = str(tmp_path / "stop.db")
    return AppConfig(mat=mat_cfg, agents={})


@pytest.fixture
async def db(config):
    database = Database(config.mat.paths.db)
    await database.init_schema()
    yield database
    await database.close()


class StoppedProgrammer:
    def __init__(self) -> None:
        self.budgets: list = []

    async def implement(self, plan, *, task_description, feedback="", budget=None):
        self.budgets.append(budget)
        return Implementation(
            modified_files=["app.py"], diff="+++ b/app.py\n", exit_reason="budget_tokens"
        )


class CountingReviewer(ReviewerStub):
    def __init__(self, result: ReviewResult | None = None) -> None:
        super().__init__()
        self.calls = 0
        self.result = result

    async def review(self, plan, impl, task_description, *, budget=None):
        self.calls += 1
        if self.result is not None:
            return self.result
        return await super().review(plan, impl, task_description, budget=budget)


def build(config, db, programmer, reviewer) -> PipelineOrchestrator:
    return PipelineOrchestrator(
        config=config,
        db=db,
        analyst=AnalystStub(),
        programmer=programmer,
        reviewer=reviewer,
        tester_happy=TesterHappyStub(),
        verifier=VerifierStub(),
        gate=GateStub(),
    )


async def test_programmer_stopped_by_budget_fails_without_calling_the_reviewer(config, db):
    programmer, reviewer = StoppedProgrammer(), CountingReviewer()

    status = await build(config, db, programmer, reviewer).run("x")

    assert status == RunStatus.FAILED
    assert reviewer.calls == 0
    attempt = await db.fetch_one("SELECT failure_reason FROM attempts;")
    assert attempt["failure_reason"] == (
        "Programador parou por orçamento de tokens antes de concluir"
    )
    row = await db.fetch_one("SELECT content FROM evidence WHERE predicate = 'agent_stopped';")
    content = json.loads(row["content"])
    assert content["agent"] == "programmer"
    assert content["exit_reason"] == "budget_tokens"
    assert content["changed_files"] == ["app.py"]


async def test_programmer_gets_a_view_that_reserves_the_reviewer_share(config, db):
    programmer = StoppedProgrammer()

    await build(config, db, programmer, CountingReviewer()).run("x")

    view = programmer.budgets[0]
    limits = config.mat.limits
    assert isinstance(view, ReservedBudget)
    assert view.reserved_tokens == int(0.25 * limits.token_budget_per_attempt)
    assert view.reserved_seconds == 0.25 * limits.timeout_seconds_per_attempt


async def test_reviewer_out_of_budget_names_the_budget(config, db):
    reviewer = CountingReviewer(
        ReviewResult(
            approved=False,
            issues=["orçamento esgotado antes da revisão"],
            exit_reason="budget_tokens",
        )
    )

    status = await build(config, db, ProgrammerStub(), reviewer).run("x")

    assert status == RunStatus.FAILED
    reason = (await db.fetch_one("SELECT failure_reason FROM attempts;"))["failure_reason"]
    assert "orçamento de tokens" in reason
    assert "não aprovou" not in reason
