"""A tentativa precisa caber comandos do sandbox, inclusive na fatia do Corretor (D71, CA8)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from mat.settings import MatConfig, load_config

_CONFIGS = Path(__file__).resolve().parents[2] / "configs"


def _write(tmp_path: Path, limits: str) -> Path:
    path = tmp_path / "mat.yaml"
    path.write_text(f"limits:\n{limits}sandbox:\n  timeout_seconds: 300\n", encoding="utf-8")
    return path


def test_attempt_shorter_than_two_commands_fails_to_load(tmp_path):
    path = _write(tmp_path, "  timeout_seconds_per_attempt: 599\n")

    with pytest.raises(ValidationError, match="2x"):
        load_config(mat_path=path, agents_path=tmp_path / "nada.yaml")


def test_reviewer_share_that_does_not_fit_a_command_fails_to_load(tmp_path):
    path = _write(
        tmp_path, "  timeout_seconds_per_attempt: 1000\n  reviewer_budget_share: 0.25\n"
    )

    with pytest.raises(ValidationError, match="Corretor"):
        load_config(mat_path=path, agents_path=tmp_path / "nada.yaml")


def test_reviewer_share_is_bounded():
    with pytest.raises(ValidationError):
        MatConfig.model_validate({"limits": {"reviewer_budget_share": 0.95}})


def test_defaults_and_repo_config_load():
    defaults = MatConfig()
    assert defaults.limits.timeout_seconds_per_attempt >= 2 * defaults.sandbox.timeout_seconds

    config = load_config(mat_path=_CONFIGS / "mat.yaml", agents_path=_CONFIGS / "agents.yaml")
    limits = config.mat.limits
    assert limits.timeout_seconds_per_attempt == 1800
    assert limits.reviewer_budget_share == 0.25
