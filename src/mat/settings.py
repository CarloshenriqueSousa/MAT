"""Pydantic-based configuration loader for MAT.

Reads configs/mat.yaml and configs/agents.yaml and exposes typed config objects.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


# ── mat.yaml models ──────────────────────────────────────────────────────────


class PathsConfig(BaseModel):
    """Filesystem paths used by the engine."""

    db: str = "data/mat.db"
    worktrees: str = "data/worktrees"
    artifacts: str = "data/artifacts"


class LimitsConfig(BaseModel):
    """Execution-budget limits."""

    # D55: o padrão do MVP segue D43 (1 plano × 1 tentativa, depois pede orientação).
    # Ampliar é opt-in por configuração, até o teto de D11/D28 (3 tentativas × 3 planos).
    max_attempts_per_plan: int = Field(default=1, ge=1, le=3)
    max_replans: int = Field(default=0, ge=0, le=2)
    max_dispatch_retries: int = Field(default=2, ge=0)
    # D68: espera antes do retry N da dispatch = backoff * 2 ** (N - 1); 0 desliga.
    dispatch_retry_backoff_seconds: float = Field(default=5.0, ge=0)
    # D43: no máximo uma rodada automática de correção Programador <- Corretor.
    max_review_rounds: int = Field(default=1, ge=0)
    token_budget_per_attempt: int = 80_000
    # D71: ao menos 2x ``sandbox.timeout_seconds`` (validado em ``MatConfig``).
    timeout_seconds_per_attempt: int = 1800
    # D71: fatia do orçamento da tentativa reservada ao Corretor; o Programador para antes.
    reviewer_budget_share: float = Field(default=0.25, ge=0, le=0.9)


class SandboxConfig(BaseModel):
    """Docker sandbox settings (the runner always uses ``--network none``)."""

    image: str = "mat-sandbox:latest"
    memory_limit: str = "512m"
    cpu_limit: float = Field(default=1.0, gt=0)
    pids_limit: int = Field(default=100, gt=0)
    timeout_seconds: int = Field(default=300, gt=0)


class GateConfig(BaseModel):
    """Quality-gate requirements."""

    require_zero_exit_code: bool = True
    require_ruff_clean: bool = True
    require_no_coverage_drop: bool = True


class CommandsConfig(BaseModel):
    """Política de comandos dos agentes no sandbox (D42/D64)."""

    # Programas que rodam sem aprovação; ``None`` usa o padrão (validação + leitura).
    allowed_programs: list[str] | None = None
    # Comandos exatos aprovados de forma permanente (ex.: scripts do projeto).
    approved: list[str] = Field(default_factory=list)


class MatConfig(BaseModel):
    """Top-level config loaded from configs/mat.yaml."""

    paths: PathsConfig = Field(default_factory=PathsConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    gate: GateConfig = Field(default_factory=GateConfig)
    commands: CommandsConfig = Field(default_factory=CommandsConfig)

    @model_validator(mode="after")
    def _attempt_fits_commands(self) -> MatConfig:
        """A tentativa precisa caber comandos do sandbox, inclusive na fatia do Corretor (D71)."""
        attempt = self.limits.timeout_seconds_per_attempt
        command = self.sandbox.timeout_seconds
        if attempt < 2 * command:
            raise ValueError(
                f"limits.timeout_seconds_per_attempt ({attempt}) precisa ser ao menos 2x "
                f"sandbox.timeout_seconds ({command}): um só comando lento consumiria a "
                "tentativa inteira"
            )
        if self.limits.reviewer_budget_share * attempt < command:
            raise ValueError(
                f"limits.reviewer_budget_share x limits.timeout_seconds_per_attempt "
                f"({self.limits.reviewer_budget_share} x {attempt}) precisa ser ao menos "
                f"sandbox.timeout_seconds ({command}): o Corretor precisa rodar ao menos "
                "um pytest"
            )
        return self


# ── agents.yaml models ──────────────────────────────────────────────────────


class AgentProfile(BaseModel):
    """Configuration for a single agent role.

    Models are loaded from agents.yaml and NEVER hardcoded.
    """

    model: str
    max_tokens: int
    # D68: substitui o sampling (o claude-opus-5-5 o rejeita com 400); um campo de sampling
    # que sobre num agents.yaml antigo é ignorado pelo Pydantic, sem efeito.
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None


# ── combined config ──────────────────────────────────────────────────────────


class AppConfig(BaseModel):
    """Application configuration combining mat.yaml and agents.yaml."""

    mat: MatConfig = Field(default_factory=MatConfig)
    agents: dict[str, AgentProfile] = Field(default_factory=dict)


# ── loader ───────────────────────────────────────────────────────────────────


def _load_yaml(path: Path) -> dict[str, Any]:
    """Read a YAML file and return its contents as a dict."""
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data if isinstance(data, dict) else {}


def load_config(
    *,
    mat_path: Path | None = None,
    agents_path: Path | None = None,
) -> AppConfig:
    """Load and validate the full application configuration.

    Parameters
    ----------
    mat_path:
        Override path to mat.yaml (defaults to ``$MAT_CONFIG_DIR/mat.yaml`` or
        ``<project>/configs/mat.yaml``).
    agents_path:
        Override path to agents.yaml (defaults to ``<project>/configs/agents.yaml``).
    """
    config_dir = Path(os.environ.get("MAT_CONFIG_DIR", _PROJECT_ROOT / "configs"))
    mat_file = mat_path or config_dir / "mat.yaml"
    agents_file = agents_path or config_dir / "agents.yaml"

    mat_data = _load_yaml(mat_file) if mat_file.exists() else {}
    agents_data = _load_yaml(agents_file) if agents_file.exists() else {}

    mat_cfg = MatConfig.model_validate(mat_data)
    # D70: relativos valem a partir da raiz do MAT, não do diretório atual.
    for name in PathsConfig.model_fields:
        value = Path(getattr(mat_cfg.paths, name))
        if not value.is_absolute():
            setattr(mat_cfg.paths, name, str(_PROJECT_ROOT / value))

    raw_agents: dict[str, Any] = agents_data.get("agents", {})
    agent_profiles: dict[str, AgentProfile] = {
        name: AgentProfile.model_validate(profile) for name, profile in raw_agents.items()
    }

    return AppConfig(mat=mat_cfg, agents=agent_profiles)
