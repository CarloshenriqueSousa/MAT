"""AgentLoop: pause_turn, tool_result de erro, truncamento e histórico intacto (D68)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from mat.agents.errors import TruncatedResponseError
from mat.agents.llm import LLMClient, LLMResponse
from mat.agents.loop import AgentLoop
from mat.tools.command_policy import CommandApprovalRequired


def _response(content, stop_reason):
    return LLMResponse(
        content=content, stop_reason=stop_reason, input_tokens=1, output_tokens=1, raw_message=None
    )


def _text(text):
    return SimpleNamespace(type="text", text=text)


def _tool_use(name, tool_id="call_1"):
    return SimpleNamespace(type="tool_use", id=tool_id, name=name, input={})


def _loop(llm, dispatchers=None, **kwargs):
    return AgentLoop(
        llm=llm,
        model="m",
        system_prompt="s",
        tools=[],
        tool_dispatchers=dispatchers or {},
        **kwargs,
    )


async def test_pause_turn_continues_without_new_user_message():
    llm = AsyncMock(spec=LLMClient)
    paused = [_text("pensando")]
    llm.call.side_effect = [_response(paused, "pause_turn"), _response([_text("fim")], "end_turn")]

    result = await _loop(llm).run("faça")

    assert result.turns_executed == 2
    assert [m["role"] for m in result.history] == ["user", "assistant", "assistant"]
    assert result.final_text == "fim"


async def test_effort_and_max_tokens_reach_the_llm():
    llm = AsyncMock(spec=LLMClient)
    llm.call.return_value = _response([_text("ok")], "end_turn")

    await _loop(llm, max_tokens_per_turn=16000, effort="high").run("faça")

    kwargs = llm.call.await_args.kwargs
    assert kwargs["max_tokens"] == 16000
    assert kwargs["effort"] == "high"
    assert "temperature" not in kwargs


async def test_tool_errors_are_flagged_and_success_is_not():
    llm = AsyncMock(spec=LLMClient)
    calls = [_tool_use("inexistente", "c1"), _tool_use("quebra", "c2"), _tool_use("ok", "c3")]
    llm.call.side_effect = [_response(calls, "tool_use"), _response([_text("fim")], "end_turn")]
    dispatchers = {"quebra": MagicMock(side_effect=ValueError("boom")), "ok": lambda: "feito"}

    result = await _loop(llm, dispatchers).run("faça")

    results = {r["tool_use_id"]: r for r in result.history[2]["content"]}
    assert results["c1"]["is_error"] is True
    assert results["c2"]["is_error"] is True
    assert "boom" in results["c2"]["content"]
    assert results["c3"] == {
        "type": "tool_result",
        "tool_use_id": "c3",
        "content": "feito",
        "is_error": False,
    }


async def test_command_approval_still_interrupts_the_agent():
    llm = AsyncMock(spec=LLMClient)
    llm.call.return_value = _response([_tool_use("bash")], "tool_use")
    dispatchers = {
        "bash": MagicMock(side_effect=CommandApprovalRequired("rm -rf /", "fora da política"))
    }

    with pytest.raises(CommandApprovalRequired):
        await _loop(llm, dispatchers).run("faça")


async def test_assistant_content_enters_history_unchanged():
    thinking = SimpleNamespace(type="thinking", thinking="raciocínio", signature="sig")
    content = [thinking, _text("parte 1"), _text("parte 2")]
    llm = AsyncMock(spec=LLMClient)
    llm.call.return_value = _response(content, "end_turn")

    result = await _loop(llm).run("faça")

    assert result.history[1]["content"] is content
    assert result.history[1]["content"] == [thinking, content[1], content[2]]


@pytest.mark.parametrize("stop_reason", ["max_tokens", "model_context_window_exceeded"])
async def test_truncated_tool_use_is_never_executed(stop_reason):
    client = LLMClient(api_key="teste")
    truncated = SimpleNamespace(
        content=[_tool_use("bash")], stop_reason=stop_reason, stop_details=None, usage=None
    )
    client.client.messages.create = AsyncMock(return_value=truncated)
    tool = MagicMock()

    with pytest.raises(TruncatedResponseError):
        await _loop(client, {"bash": tool}).run("faça")

    tool.assert_not_called()
