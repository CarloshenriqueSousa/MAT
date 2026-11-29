"""O AgentLoop limita a saída de ferramenta que vai ao LLM (D69)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from mat.agents.llm import LLMClient, LLMResponse
from mat.agents.loop import TOOL_OUTPUT_MAX_CHARS, AgentLoop
from mat.tools.text_editor import TextEditorHandler

HEAD_CHARS, TAIL_CHARS = 4_000, 12_000


def response(block: SimpleNamespace, stop_reason: str) -> LLMResponse:
    return LLMResponse(
        content=[block],
        stop_reason=stop_reason,
        input_tokens=1,
        output_tokens=1,
        raw_message=None,
    )


async def tool_result(dispatcher, tool_name: str = "bash", **tool_input) -> str:
    """Conteúdo do ``tool_result`` que chega ao histórico após uma chamada de ferramenta."""
    llm = AsyncMock(spec=LLMClient)
    llm.call.side_effect = [
        response(
            SimpleNamespace(type="tool_use", id="call_1", name=tool_name, input=tool_input),
            "tool_use",
        ),
        response(SimpleNamespace(type="text", text="fim"), "end_turn"),
    ]
    loop = AgentLoop(
        llm=llm,
        model="modelo",
        system_prompt="Prompt",
        tools=[{"name": tool_name}],
        tool_dispatchers={tool_name: dispatcher},
    )

    result = await loop.run("Faça x")

    (content,) = [
        block["content"]
        for message in result.history
        if message["role"] == "user" and isinstance(message["content"], list)
        for block in message["content"]
    ]
    return content


def marker(omitted: int) -> str:
    return (
        f"\n[... saída truncada pelo MAT: {omitted} caracteres omitidos; "
        "use view_range ou um comando mais específico ...]\n"
    )


async def test_large_output_keeps_head_and_tail_and_warns_the_model():
    output = "A" * 25_000 + "Z" * 25_000

    content = await tool_result(AsyncMock(return_value=output))

    assert content == "A" * HEAD_CHARS + marker(34_000) + "Z" * TAIL_CHARS
    assert len(content) == TOOL_OUTPUT_MAX_CHARS + len(marker(34_000))


@pytest.mark.parametrize("size", [1_000, TOOL_OUTPUT_MAX_CHARS])
async def test_output_up_to_the_limit_arrives_whole(size):
    assert await tool_result(AsyncMock(return_value="x" * size)) == "x" * size


async def test_tool_error_is_limited_too():
    content = await tool_result(AsyncMock(side_effect=RuntimeError("e" * 50_000)))

    assert content.startswith("Erro ao executar 'bash': e")
    assert "saída truncada pelo MAT" in content
    assert len(content) < TOOL_OUTPUT_MAX_CHARS + 200


async def test_viewing_a_large_file_suggests_view_range(tmp_path):
    (tmp_path / "grande.py").write_text("x = 1\n" * 5_000, encoding="utf-8")
    editor = TextEditorHandler(tmp_path)

    whole = await tool_result(editor.execute, "text_editor", command="view", path="grande.py")
    part = await tool_result(
        editor.execute, "text_editor", command="view", path="grande.py", view_range=[2_500, 2_501]
    )

    assert "use view_range" in whole
    assert part == " 2500: x = 1\n 2501: x = 1"
