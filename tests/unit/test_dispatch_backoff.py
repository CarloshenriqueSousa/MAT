"""Backoff exponencial entre retries da dispatch e registro de falhas sem retry (D68)."""

from __future__ import annotations

import json

import pytest

from mat.agents.errors import AgentExecutionError, TruncatedResponseError
from mat.agents.stubs import (
    AnalystStub,
    GateStub,
    ReviewerStub,
    TesterHappyStub,
    VerifierStub,
)
from mat.db.connection import Database
from mat.engine import orchestrator as orchestrator_module
from mat.engine.orchestrator import PipelineOrchestrator
from mat.engine.state_machine import RunStatus
from mat.settings import AppConfig, MatConfig


@pytest.fixture
def config(tmp_path) -> AppConfig:
    mat_cfg = MatConfig()
    mat_cfg.paths.db = str(tmp_path / "backoff.db")
    mat_cfg.limits.max_dispatch_retries = 2
    mat_cfg.limits.dispatch_retry_backoff_seconds = 3.0
    return AppConfig(mat=mat_cfg, agents={})


@pytest.fixture
async def db(config):
    database = Database(config.mat.paths.db)
    await database.init_schema()
    yield database
    await database.close()


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    waited: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(orchestrator_module.asyncio, "sleep", fake_sleep)
    return waited


class FailingProgrammer:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    async def implement(self, plan, **kwargs):
        self.calls += 1
        raise self.error


def build(config, db, programmer) -> PipelineOrchestrator:
    return PipelineOrchestrator(
        config=config,
        db=db,
        analyst=AnalystStub(),
        programmer=programmer,
        reviewer=ReviewerStub(),
        tester_happy=TesterHappyStub(),
        verifier=VerifierStub(),
        gate=GateStub(),
    )


async def test_transient_failures_wait_with_exponential_backoff(config, db, sleeps):
    programmer = FailingProgrammer(AgentExecutionError("429", retry_recommended=True))

    status = await build(config, db, programmer).run("x", run_id="run_backoff")

    assert status == RunStatus.AWAITING_HUMAN
    assert programmer.calls == 3
    assert sleeps == [3.0, 6.0]


async def test_truncated_response_fails_dispatch_without_retry(config, db, sleeps):
    programmer = FailingProgrammer(TruncatedResponseError("truncada"))

    await build(config, db, programmer).run("x", run_id="run_truncated")

    assert programmer.calls == 1
    assert sleeps == []
    row = await db.fetch_one(
        "SELECT content FROM evidence WHERE run_id = 'run_truncated' "
        "AND predicate = 'dispatch_failed';"
    )
    assert json.loads(row["content"])["error_type"] == "TruncatedResponseError"
