"""Anthropic LLM wrapper with token tracking and error handling."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import anthropic

from mat.agents.errors import AgentExecutionError, ModelRefusalError, TruncatedResponseError

# Falhas transitórias da API: a dispatch pode repetir a chamada (D68).
_TRANSIENT_ERRORS = (
    anthropic.RateLimitError,
    anthropic.InternalServerError,
    anthropic.APIConnectionError,
)

# A resposta foi cortada: um tool_use nela pode estar incompleto (D68).
_TRUNCATED_STOP_REASONS = frozenset({"max_tokens", "model_context_window_exceeded"})


@dataclass
class LLMResponse:
    content: list[Any]
    stop_reason: str | None
    input_tokens: int
    output_tokens: int
    raw_message: Any


class LLMClient:
    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or os.getenv("ANTHROPIC_API_KEY", "")
        self.client = anthropic.AsyncAnthropic(api_key=key) if key else None

    async def call(
        self,
        model: str,
        messages: list[dict[str, Any]],
        system: str = "",
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 16000,
        effort: str | None = None,
    ) -> LLMResponse:
        """Call Anthropic messages API and track token usage."""
        if self.client is None:
            raise RuntimeError(
                "ANTHROPIC_API_KEY não configurada. Defina a chave no arquivo .env ou no ambiente."
            )

        # D68: o claude-opus-5-5 rejeita parâmetros de sampling; a profundidade vem do effort.
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        if effort is not None:
            kwargs["output_config"] = {"effort": effort}

        try:
            response = await self.client.messages.create(**kwargs)
        except _TRANSIENT_ERRORS as exc:
            raise AgentExecutionError(
                f"Falha transitória da API Anthropic: {_describe(exc)}", retry_recommended=True
            ) from exc
        except anthropic.APIStatusError as exc:
            raise AgentExecutionError(
                f"API Anthropic rejeitou a chamada: {_describe(exc)}"
            ) from exc

        _check_stop_reason(response)

        input_tokens = response.usage.input_tokens if response.usage else 0
        output_tokens = response.usage.output_tokens if response.usage else 0

        return LLMResponse(
            content=response.content,
            stop_reason=response.stop_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            raw_message=response,
        )


def _describe(exc: anthropic.APIError) -> str:
    """Status e mensagem do erro, sem headers (podem carregar a chave)."""
    status = getattr(exc, "status_code", None)
    return f"{status} {exc.message}" if status else exc.message


def _check_stop_reason(response: Any) -> None:
    """Recusa e truncamento são falhas, sem retry; os demais motivos seguem (D68)."""
    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        category = getattr(details, "category", None)
        explanation = getattr(details, "explanation", None)
        info = ", ".join(
            f"{name}={value}"
            for name, value in (("category", category), ("explanation", explanation))
            if value
        )
        raise ModelRefusalError(f"O modelo recusou a tarefa ({info or 'sem detalhes'}).")
    if response.stop_reason in _TRUNCATED_STOP_REASONS:
        raise TruncatedResponseError(
            f"Resposta do modelo truncada ({response.stop_reason}); "
            "ferramentas não foram executadas."
        )
