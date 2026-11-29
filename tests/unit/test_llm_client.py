"""LLMClient contra o SDK simulado: request sem sampling, stop_reason e erros (D68)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import anthropic
import httpx2  # dependência transitiva do anthropic (transporte do SDK)
import pytest

from mat.agents.errors import (
    AgentExecutionError,
    AgentOutputError,
    ModelRefusalError,
    TruncatedResponseError,
)
from mat.agents.llm import LLMClient

_REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def _message(stop_reason="end_turn", usage=(10, 5), stop_details=None):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text="ok")],
        stop_reason=stop_reason,
        stop_details=stop_details,
        usage=SimpleNamespace(input_tokens=usage[0], output_tokens=usage[1]) if usage else None,
    )


def _client(create: AsyncMock) -> LLMClient:
    client = LLMClient(api_key="teste")
    client.client.messages.create = create
    return client


def _status_error(cls, status: int):
    response = httpx2.Response(status, request=_REQUEST, json={"error": {"message": "x"}})
    return cls(f"erro {status}", response=response, body=None)


async def _call(client: LLMClient, **kwargs):
    return await client.call(model="m", messages=[{"role": "user", "content": "oi"}], **kwargs)


async def test_request_has_no_sampling_and_omits_optional_fields():
    create = AsyncMock(return_value=_message())

    await _call(_client(create))

    kwargs = create.await_args.kwargs
    assert kwargs == {
        "model": "m",
        "messages": [{"role": "user", "content": "oi"}],
        "max_tokens": 16000,
    }


async def test_request_sends_effort_system_and_tools():
    create = AsyncMock(return_value=_message())
    tools = [{"name": "bash"}]

    await _call(_client(create), system="sys", tools=tools, max_tokens=123, effort="high")

    kwargs = create.await_args.kwargs
    assert kwargs["output_config"] == {"effort": "high"}
    assert kwargs["system"] == "sys"
    assert kwargs["tools"] == tools
    assert kwargs["max_tokens"] == 123
    assert not {"temperature", "top_p", "top_k"} & kwargs.keys()


async def test_response_tokens_and_missing_usage():
    client = _client(AsyncMock(side_effect=[_message(), _message(usage=None)]))

    first = await _call(client)
    second = await _call(client)

    assert (first.input_tokens, first.output_tokens, first.stop_reason) == (10, 5, "end_turn")
    assert (second.input_tokens, second.output_tokens) == (0, 0)


@pytest.mark.parametrize("stop_reason", ["end_turn", "tool_use", "pause_turn", "stop_sequence"])
async def test_regular_stop_reasons_are_returned(stop_reason):
    response = await _call(_client(AsyncMock(return_value=_message(stop_reason))))

    assert response.stop_reason == stop_reason


async def test_refusal_raises_without_retry_and_reports_details():
    details = SimpleNamespace(category="cyber", explanation="pedido parece exploit")
    client = _client(AsyncMock(return_value=_message("refusal", stop_details=details)))

    with pytest.raises(ModelRefusalError) as caught:
        await _call(client)

    assert caught.value.retry_recommended is False
    assert "category=cyber" in str(caught.value)
    assert "explanation=pedido parece exploit" in str(caught.value)


async def test_refusal_without_details():
    client = _client(AsyncMock(return_value=_message("refusal")))

    with pytest.raises(ModelRefusalError, match="sem detalhes"):
        await _call(client)


@pytest.mark.parametrize("stop_reason", ["max_tokens", "model_context_window_exceeded"])
async def test_truncation_raises_without_retry(stop_reason):
    client = _client(AsyncMock(return_value=_message(stop_reason)))

    with pytest.raises(TruncatedResponseError, match=stop_reason) as caught:
        await _call(client)

    assert isinstance(caught.value, AgentOutputError)
    assert caught.value.retry_recommended is False


@pytest.mark.parametrize(
    "error",
    [
        _status_error(anthropic.RateLimitError, 429),
        _status_error(anthropic.InternalServerError, 500),
        _status_error(anthropic.InternalServerError, 529),
        anthropic.APIConnectionError(request=_REQUEST),
        anthropic.APITimeoutError(request=_REQUEST),
    ],
    ids=["429", "500", "529", "conexao", "timeout"],
)
async def test_transient_sdk_errors_recommend_retry(error):
    with pytest.raises(AgentExecutionError) as caught:
        await _call(_client(AsyncMock(side_effect=error)))

    assert caught.value.retry_recommended is True
    assert type(caught.value) is AgentExecutionError


@pytest.mark.parametrize(
    ("cls", "status"),
    [
        (anthropic.BadRequestError, 400),
        (anthropic.AuthenticationError, 401),
        (anthropic.NotFoundError, 404),
    ],
)
async def test_other_status_errors_do_not_retry(cls, status):
    with pytest.raises(AgentExecutionError) as caught:
        await _call(_client(AsyncMock(side_effect=_status_error(cls, status))))

    assert caught.value.retry_recommended is False
    assert str(status) in str(caught.value)


async def test_missing_api_key_fails_before_calling(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        await _call(LLMClient())
