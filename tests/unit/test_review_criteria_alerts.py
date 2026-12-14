"""A revisão final separa critérios não atendidos de não avaliados (D71, CA7)."""

from __future__ import annotations

import json

from mat.review import build_delivery_review
from tests.unit.test_delivery_review import paused_for_review


async def test_unmet_and_unevaluated_criteria_are_separate_alerts(tmp_db, tmp_path):
    await paused_for_review(tmp_db, tmp_path)
    verdict = {
        "approved": False,
        "criteria": {
            "meets_objective": None,
            "test_coverage_valid": None,
            "no_unintended_changes": True,
            "gate_and_tests_passed": False,
        },
    }
    await tmp_db.execute(
        "INSERT INTO evidence (evidence_id, run_id, agent_type, predicate, content) "
        "VALUES ('ev_v', 'r', 'orchestrator', 'final_review', ?);",
        (json.dumps({"verdict": verdict}),),
    )

    result = await build_delivery_review(tmp_db, "r")

    assert result is not None
    assert "Critérios do Verificador não atendidos: gate_and_tests_passed" in result.alerts
    assert (
        "Critérios do Verificador não avaliados: meets_objective, test_coverage_valid"
        in result.alerts
    )
