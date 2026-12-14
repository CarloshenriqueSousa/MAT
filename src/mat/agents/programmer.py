"""Programmer Agent implementation with autonomous tool-use."""

from __future__ import annotations

import re
from pathlib import Path

from mat.agents.llm import LLMClient
from mat.agents.loop import AgentLoop
from mat.engine.budget import AttemptBudget, ReservedBudget
from mat.models.contracts import Implementation, Plan
from mat.sandbox.docker_runner import DockerRunner
from mat.sandbox.worktree import WorktreeManager
from mat.settings import AgentProfile
from mat.tools.bash_executor import BashHandler
from mat.tools.command_policy import CommandPolicy
from mat.tools.definitions import BASH_TOOL_SCHEMA, TEXT_EDITOR_TOOL_SCHEMA
from mat.tools.text_editor import TextEditorHandler

# Captures the new path ("+++ b/x") or, for deletions, the old path ("--- a/x" + "+++ /dev/null").
_DIFF_TARGET = re.compile(r"^\+\+\+ b/(.+)$|^--- a/(.+)\n\+\+\+ /dev/null$", re.MULTILINE)

DEFAULT_PROGRAMMER_SYSTEM_PROMPT = """Você é um Engenheiro de Software Sênior autônomo do pipeline MAT.
Seu papel é implementar o código de produção e escrever os testes automatizados da feature.

Regras Estritas:
1. Você recebe a especificação da task, o plano arquitetural do Analista e eventuais feedbacks de revisões anteriores.
2. Você possui duas ferramentas:
   - `text_editor`: para visualizar (view), criar (create) e editar (str_replace / insert) arquivos no repositório.
   - `bash`: para rodar comandos como `pytest` e `ruff` dentro do sandbox isolado.
3. Você DEVE escrever os testes da feature que comprovem que ela funciona, dentro do diretório de testes apropriado.
4. Antes de concluir, você DEVE rodar `pytest` e `ruff` via `bash` para garantir que todos os testes passem e não haja erros de linting.
5. Quando tudo estiver funcionando e verificado, explique brevemente as mudanças que você realizou e finalize seu turno.
"""


class ProgrammerAgent:
    def __init__(
        self,
        llm: LLMClient,
        profile: AgentProfile,
        worktree_path: Path,
        docker_runner: DockerRunner,
        worktree_manager: WorktreeManager,
        base_sha: str,
        system_prompt: str = DEFAULT_PROGRAMMER_SYSTEM_PROMPT,
        command_policy: CommandPolicy | None = None,
    ) -> None:
        self.llm = llm
        self.profile = profile
        self.worktree_path = worktree_path
        self.runner = docker_runner
        self.worktree_manager = worktree_manager
        self.base_sha = base_sha
        self.system_prompt = system_prompt

        self.editor = TextEditorHandler(worktree_path)
        self.bash = BashHandler(worktree_path, docker_runner, command_policy)

    async def implement(
        self,
        plan: Plan,
        *,
        task_description: str,
        feedback: str = "",
        budget: AttemptBudget | ReservedBudget | None = None,
    ) -> Implementation:
        """Executa o loop autônomo de implementação e testes."""
        tools = [TEXT_EDITOR_TOOL_SCHEMA, BASH_TOOL_SCHEMA]
        dispatchers = {
            "text_editor": self.editor.execute,
            "bash": self.bash.execute,
        }

        agent_loop = AgentLoop(
            llm=self.llm,
            model=self.profile.model,
            system_prompt=self.system_prompt,
            tools=tools,
            tool_dispatchers=dispatchers,
            max_tokens_per_turn=self.profile.max_tokens,
            effort=self.profile.effort,
        )

        user_prompt_parts = [
            f"# Tarefa a ser implementada:\n{task_description or plan.approach}\n",
            f"# Plano de Execução do Analista:\nAbordagem: {plan.approach}\nArquivos impactados: {plan.impacted_files}\n",
        ]
        partial_work = changed_files(
            await self.worktree_manager.get_diff(self.worktree_path, self.base_sha)
        )
        if partial_work:
            user_prompt_parts.append(_partial_work_section(partial_work))
        if feedback:
            user_prompt_parts.append(
                f"# ATENÇÃO - Feedback da tentativa anterior a ser corrigido:\n{feedback}\n"
            )
        user_prompt_parts.append(
            "Inicie inspecionando os arquivos necessários, implemente o código e os testes, e valide com pytest e ruff."
        )

        user_prompt = "\n".join(user_prompt_parts)

        # Roda o loop ReAct
        result = await agent_loop.run(user_prompt=user_prompt, budget=budget)

        # Captura diff do worktree
        diff = await self.worktree_manager.get_diff(self.worktree_path, self.base_sha)

        return Implementation(
            modified_files=changed_files(diff),
            diff=diff,
            exit_reason=result.exit_reason,
        )


def _partial_work_section(files: list[str]) -> str:
    # Só os caminhos, delimitados: os nomes vêm do repositório-alvo (D71).
    listing = "\n".join(files)
    return (
        "# Trabalho parcial já presente no worktree\n"
        "O worktree já contém alterações (de uma rodada anterior ou de uma execução "
        f"interrompida):\n<arquivos>\n{listing}\n</arquivos>\n"
        "Revise-as com view antes de editar; não recrie esses arquivos (create falha se "
        "já existem); use str_replace.\n"
    )


def changed_files(diff: str) -> list[str]:
    """Return the paths touched by a unified diff, in order of appearance."""
    files: list[str] = []
    for match in _DIFF_TARGET.finditer(diff):
        path = match.group(1) or match.group(2)
        if path and path not in files:
            files.append(path)
    return files
