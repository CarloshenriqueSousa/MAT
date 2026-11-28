"""Smoke opt-in contra a API real da Anthropic (D68).

Pulado sem ``ANTHROPIC_API_KEY``. Rodar com:
``uv run --python 3.12 --extra dev pytest tests/smoke -m api -q``.
"""

from __future__ import annotations

import os

import pytest

from mat.agents.llm import LLMClient
from mat.settings import load_config
from mat.tools.definitions import BASH_TOOL_SCHEMA, TEXT_EDITOR_TOOL_SCHEMA

pytestmark = [
    pytest.mark.api,
    pytest.mark.skipif(not os.getenv("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY não definida"),
]

# Teto, não custo: 1024 truncaria com thinking adaptativo.
_MAX_TOKENS = 4096


def _model() -> str:
    return load_config().agents["analyst"].model


async def test_minimal_question_ends_turn():
    response = await LLMClient().call(
        model=_model(),
        messages=[{"role": "user", "content": "Responda só: ok"}],
        max_tokens=_MAX_TOKENS,
        effort="low",
    )

    assert response.stop_reason == "end_turn"
    assert "".join(getattr(b, "text", "") for b in response.content).strip()
    assert response.input_tokens > 0


async def test_api_accepts_the_tool_schemas():
    response = await LLMClient().call(
        model=_model(),
        messages=[{"role": "user", "content": "Liste os arquivos do diretório atual."}],
        tools=[TEXT_EDITOR_TOOL_SCHEMA, BASH_TOOL_SCHEMA],
        max_tokens=_MAX_TOKENS,
        effort="low",
    )

    assert response.stop_reason in {"tool_use", "end_turn"}
