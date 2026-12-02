"""Programador avisado do trabalho parcial já presente no worktree (D71, CA6)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from mat.agents.llm import LLMClient, LLMResponse
from mat.agents.programmer import ProgrammerAgent
from mat.models.contracts import Plan
from mat.settings import AgentProfile

DIFF = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1 +1 @@
-print('v1')
+print('v2')
diff --git a/ping.py b/ping.py
new file mode 100644
--- /dev/null
+++ b/ping.py
@@ -0,0 +1 @@
+def ping(): ...
"""
SECTION = "Trabalho parcial já presente no worktree"


async def _prompt_sent(tmp_path, diff: str) -> str:
    llm = AsyncMock(spec=LLMClient)
    llm.call.return_value = LLMResponse(
        content=[SimpleNamespace(type="text", text="ok")],
        stop_reason="end_turn",
        input_tokens=1,
        output_tokens=1,
        raw_message=None,
    )
    worktrees = MagicMock(get_diff=AsyncMock(return_value=diff))
    agent = ProgrammerAgent(
        llm, AgentProfile(model="m", max_tokens=100), tmp_path, MagicMock(), worktrees, "a" * 40
    )

    await agent.implement(Plan(id="p", run_id="r", plan_index=1, approach="a"), task_description="t")

    return llm.call.await_args.kwargs["messages"][0]["content"]


async def test_prompt_lists_the_files_already_changed(tmp_path):
    prompt = await _prompt_sent(tmp_path, DIFF)

    assert SECTION in prompt
    assert "<arquivos>\napp.py\nping.py\n</arquivos>" in prompt
    assert "print('v2')" not in prompt  # só os caminhos, sem o conteúdo do diff


async def test_clean_worktree_has_no_partial_work_section(tmp_path):
    prompt = await _prompt_sent(tmp_path, "")

    assert SECTION not in prompt
