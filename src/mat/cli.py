"""MAT Command Line Interface."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shlex
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from mat.db.connection import Database
from mat.db.repos import CheckpointsRepo, TasksRepo
from mat.engine.orchestrator import (
    FAILURE_PAUSES,
    MID_ATTEMPT_PAUSES,
    PAUSE_FINAL_REVIEW,
    REMEDIATION_PROPOSED,
    PipelineOrchestrator,
    ResumeError,
    accept_remediation,
    cancel_run,
)
from mat.engine.state_machine import ExecutionMode, RunStatus
from mat.factory import (
    AgentConfigError,
    AgentSet,
    build_implementation_agents,
    build_planning_agents,
    build_simulation_agents,
    build_unwired_agents,
    check_project_config,
    create_llm_client,
)
from mat.models.contracts import Plan, Workspace
from mat.review import DeliveryReview, build_delivery_review
from mat.settings import load_config

console = Console()

if TYPE_CHECKING:
    from mat.agents.llm import LLMClient
    from mat.sandbox.docker_runner import DockerRunner

_BANNERS = {
    ExecutionMode.SIMULATION: (
        "[bold cyan]MAT Engine — SIMULAÇÃO COM STUBS[/bold cyan]\n"
        "[yellow]Os agentes simulados não alteram o código nem executam os gates reais."
        "[/yellow]"
    ),
    ExecutionMode.PLANNING: (
        "[bold cyan]MAT Engine — PLANEJAMENTO[/bold cyan]\n"
        "[yellow]O Analista real lê o worktree e mede o baseline no sandbox. Nenhum "
        "agente edita código; o plano sempre aguarda a sua aprovação.[/yellow]"
    ),
    ExecutionMode.IMPLEMENTATION: (
        "[bold cyan]MAT Engine — IMPLEMENTAÇÃO SUPERVISIONADA[/bold cyan]\n"
        "[yellow]O plano aguarda a sua aprovação; depois o Programador edita só o worktree "
        "(sem commit nem push), o Corretor revisa e o gate roda no sandbox. Tester e "
        "Verificador ainda não estão ligados.[/yellow]"
    ),
}

_PROJECT_BUILDERS = {
    ExecutionMode.PLANNING: build_planning_agents,
    ExecutionMode.IMPLEMENTATION: build_implementation_agents,
}


async def cmd_run(
    task: str,
    supervised: bool = False,
    db_path: str | None = None,
    *,
    repo: str | None = None,
    base: str | None = None,
    base_sha: str | None = None,
    plan_only: bool = False,
    llm: LLMClient | None = None,
    runner: DockerRunner | None = None,
    run_id: str | None = None,
    remediation_of: str | None = None,
) -> int:
    """Inicia uma run: simulada sem projeto; com ``--repo``, ``implementation`` (D61)
    ou, com ``plan_only``, ``planning`` (D59).

    ``remediation_of`` marca uma run que corrige a base de outra (D67): o Analista
    aceita a base quebrada e, criado o worktree, a run de origem é encerrada.
    ``llm`` e ``runner`` permitem injetar dublês nos testes.
    """
    from mat.project import (
        DirtyCheckoutError,
        ProjectError,
        open_project,
        prepare_workspace,
        resolve_selection,
    )
    from mat.sandbox.worktree import WorktreeManager

    project_args = (repo, base, base_sha)
    if any(project_args) and not all(project_args):
        console.print(
            "[bold red]Use --repo, --base e --base-sha juntos[/bold red] "
            "(o `mat open` mostra os valores)."
        )
        return 1

    if plan_only and not all(project_args):
        console.print("[bold red]--plan-only exige --repo, --base e --base-sha.[/bold red]")
        return 1

    config = load_config()
    if not all(project_args):
        mode = ExecutionMode.SIMULATION
    elif plan_only:
        mode = ExecutionMode.PLANNING
    else:
        mode = ExecutionMode.IMPLEMENTATION
    if mode in _PROJECT_BUILDERS:
        # Falha antes de criar branch/worktree se os agentes reais não puderem rodar.
        try:
            check_project_config(config, mode)
            llm = llm or create_llm_client()
        except AgentConfigError as exc:
            console.print(f"[bold red]Configuração incompleta:[/bold red] {escape(str(exc))}")
            return 1
        supervised = True

    db_file = Path(db_path) if db_path else Path(config.mat.paths.db)
    db = Database(db_file)
    await db.init_schema()

    console.print(
        Panel.fit(
            f"{_BANNERS[mode]}\n"
            f"Tarefa: [white]{escape(task)}[/white]\n"
            f"[dim]Modo:[/dim] {'[yellow]Supervisionado[/yellow]' if supervised else '[green]Autônomo[/green]'}",
            title="Multi-Agent Tenant",
            border_style="cyan",
        )
    )

    try:
        run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"

        workspace = None
        if repo and base and base_sha:
            try:
                selection = await resolve_selection(open_project(Path(repo)), base, base_sha)
                workspace = await prepare_workspace(
                    WorktreeManager(Path(config.mat.paths.worktrees)), selection, run_id
                )
            except DirtyCheckoutError as exc:
                # Nenhum agente roda; a pausa fica registrada no modo pedido.
                await PipelineOrchestrator(
                    config=config, db=db, **build_unwired_agents(mode).orchestrator_kwargs()
                ).pause_before_start(
                    task,
                    run_id=run_id,
                    predicate="dirty_checkout",
                    reason=str(exc),
                    details={"files": exc.files[:50], "file_count": len(exc.files)},
                    workspace=Workspace(
                        repo_path=selection.repo_path,
                        base_ref=selection.name,
                        base_sha=selection.sha,
                        branch=WorktreeManager.branch_name(run_id),
                    ),
                )
                shown = "\n".join(f"  {f}" for f in exc.files[:10])
                more = f"\n  ... e mais {len(exc.files) - 10}" if len(exc.files) > 10 else ""
                # Nomes de arquivo vêm do repo-alvo: texto literal, sem markup nem emoji.
                message = Text(f"\n⏸ Run {run_id} pausada: checkout sujo.\n", style="bold yellow")
                message.append(
                    _printable(
                        f"{exc}\n{shown}{more}\nNada foi copiado nem apagado. Faça commit, "
                        "stash ou descarte as alterações e inicie uma nova run."
                    )
                )
                console.print(message)
                return 0
            except ProjectError as exc:
                _print_error("Não foi possível preparar o projeto:", exc)
                return 1
            console.print(
                f"[green]Worktree criado:[/green] {escape(str(workspace.path))}\n"
                f"Branch [b]{escape(workspace.branch)}[/b] a partir de "
                f"{escape(_printable(workspace.base_ref))} @ {workspace.base_sha}"
            )
            assert workspace.path is not None
            try:
                agents = _PROJECT_BUILDERS[mode](
                    config,
                    worktree_path=workspace.path,
                    base_sha=workspace.base_sha,
                    llm=llm,
                    runner=runner,
                    allow_failing_baseline=remediation_of is not None,
                )
            except AgentConfigError as exc:
                console.print(
                    f"[bold red]Configuração incompleta:[/bold red] {escape(str(exc))}"
                )
                return 1
        else:
            agents = build_simulation_agents()

        orchestrator = PipelineOrchestrator(
            config=config,
            db=db,
            supervised=supervised,
            **agents.orchestrator_kwargs(),
        )
        status = await orchestrator.run(task_description=task, run_id=run_id, workspace=workspace)
        if remediation_of is not None:
            await accept_remediation(db, remediation_of, run_id)
            console.print(
                f"[yellow]Run {remediation_of} encerrada:[/yellow] a remediação segue na run "
                f"{run_id}. Depois de publicar a correção, refaça a tarefa original."
            )

        if status == RunStatus.PASSED:
            console.print(
                f"\n[bold yellow]Simulação concluída ({run_id}).[/bold yellow] "
                "Nenhum código foi validado ou aprovado."
            )
            return 0
        elif status == RunStatus.AWAITING_HUMAN:
            pause = await _latest_pause(db, run_id)
            if pause is not None:
                _print_pause(run_id, *pause, mode)
                return 0
            approve = f"mat resume {run_id}{_real_execution_option(mode)}"
            console.print(
                f"\n[bold yellow]⏸ Run {run_id} pausada em checkpoint humano "
                "(`awaiting_human`).[/bold yellow]\n"
                f"Revise com `mat report {run_id}`; aprove com `{approve}` "
                f"ou cancele com `mat resume {run_id} --reject`."
            )
            if mode == ExecutionMode.PLANNING:
                console.print(
                    "[dim]No modo planejamento, aprovar só registra a decisão: a execução "
                    "real ainda não está disponível e nada é alterado no worktree.[/dim]"
                )
            return 0
        else:
            console.print(
                "\n[bold red]Pipeline FALHOU. Limites de retry/replan esgotados.[/bold red] "
                f"Consulte `mat report {run_id}`."
            )
            return 1
    finally:
        await db.close()


def _resume_agents(
    config,
    run,
    *,
    reject: bool,
    pause_reason: str | None,
    llm: LLMClient | None,
    runner: DockerRunner | None,
    remediation: bool = False,
    allow_real_execution: bool = True,
) -> AgentSet:
    """Conjunto para retomar ``run``: o mesmo modo com que ela foi criada (D53).

    Rejeitar ou aprovar um plano ``planning`` não chama agentes, nem rejeitar um plano
    ``implementation``. Aprovar um plano ``implementation`` ou decidir uma pausa no meio
    da tentativa (testes existentes alterados, comando fora da política) liga os agentes
    reais sobre o worktree registrado (D61/D63/D64): a recusa volta ao Programador.
    Isso exige ``allow_real_execution`` (D68/D70), qualquer que seja a data da run.
    """
    mode = ExecutionMode(run["execution_mode"]) if run is not None else None
    rejecting_plan = reject and pause_reason not in MID_ATTEMPT_PAUSES
    deciding_delivery = pause_reason == PAUSE_FINAL_REVIEW  # nenhum agente roda (D65)
    if mode == ExecutionMode.PLANNING and not reject and pause_reason in FAILURE_PAUSES:
        # Refazer a análise de uma run ``planning`` liga só o Analista (D59/D66).
        if not run["worktree_path"] or not run["base_sha"]:
            raise AgentConfigError("A run não registra worktree e commit-base.")
        return build_planning_agents(
            config,
            worktree_path=Path(run["worktree_path"]),
            base_sha=run["base_sha"],
            llm=llm,
            runner=runner,
            allow_failing_baseline=remediation,
        )
    if mode == ExecutionMode.PLANNING or (
        mode == ExecutionMode.IMPLEMENTATION and (rejecting_plan or deciding_delivery)
    ):
        return build_unwired_agents(mode)
    if mode == ExecutionMode.IMPLEMENTATION:
        if not allow_real_execution:
            raise RealExecutionNotAllowed
        if not run["worktree_path"] or not run["base_sha"]:
            raise AgentConfigError("A run não registra worktree e commit-base.")
        return build_implementation_agents(
            config,
            worktree_path=Path(run["worktree_path"]),
            base_sha=run["base_sha"],
            llm=llm,
            runner=runner,
            allow_failing_baseline=remediation,
        )
    return build_simulation_agents()


def _print_delivery_decision(run_id: str, run, *, accepted: bool) -> None:
    """Resultado da revisão final: o worktree fica como está, sem commit/push/PR (D40)."""
    body = Text()
    if accepted:
        body.append("Entrega aceita; a run foi marcada como concluída.\n")
    else:
        body.append("Entrega recusada; a run foi cancelada.\n")
    body.append(
        "As alterações continuam no worktree, sem commit. O MAT não faz commit, push nem PR.\n"
    )
    if run is not None and run["worktree_path"]:
        body.append(f"Worktree: {run['worktree_path']}\n")
        body.append(f"Branch: {run['work_branch'] or '-'}\n")
    body.append(f"Detalhes: mat report {run_id} --diff")
    console.print(
        Panel(
            body,
            title=Text(f"Run {run_id}"),
            border_style="green" if accepted else "yellow",
        )
    )


async def _checkpoint_pause_reason(db: Database, run_id: str) -> str | None:
    """Motivo da pausa gravado no checkpoint mais recente (``None`` se ilegível)."""
    row = await CheckpointsRepo(db).get_latest_checkpoint(run_id)
    if row is None:
        return None
    try:
        snapshot = json.loads(row["state_snapshot"])
    except (TypeError, json.JSONDecodeError):
        return None
    reason = snapshot.get("pause_reason") if isinstance(snapshot, dict) else None
    return reason if isinstance(reason, str) else None


async def cmd_resume(
    run_id: str,
    *,
    reject: bool = False,
    reason: str = "",
    guidance: str = "",
    db_path: str | None = None,
    llm: LLMClient | None = None,
    runner: DockerRunner | None = None,
    allow_real_execution: bool = True,
) -> int:
    """Retoma uma run pausada; ``main`` passa ``allow_real_execution`` da opção (D68)."""
    config = load_config()
    db_file = Path(db_path) if db_path else Path(config.mat.paths.db)
    db = Database(db_file)
    await db.init_schema()

    try:
        run = await db.fetch_one(
            "SELECT execution_mode, worktree_path, base_sha, work_branch FROM runs "
            "WHERE id = ?;",
            (run_id,),
        )
        planning = run is not None and run["execution_mode"] == ExecutionMode.PLANNING.value
        pause_reason = await _checkpoint_pause_reason(db, run_id)
        try:
            agents = _resume_agents(
                config,
                run,
                reject=reject,
                pause_reason=pause_reason,
                llm=llm,
                runner=runner,
                remediation=await _is_remediation(db, run_id),
                allow_real_execution=allow_real_execution,
            )
        except RealExecutionNotAllowed:
            command = ["mat", "resume", run_id, *(["--reject"] if reject else []), _ALLOW_OPTION]
            options = (("reason", reason), ("guidance", guidance), ("db", db_path))
            command += [f"--{name}={value}" for name, value in options if value]
            console.print(
                Text(
                    _printable(f"{_RESUME_REAL_EXECUTION_REQUIRED}\n  {shlex.join(command)}"),
                    style="bold red",
                )
            )
            return 1
        except (AgentConfigError, ValueError) as exc:
            console.print(f"[bold red]Não foi possível retomar:[/bold red] {escape(str(exc))}")
            return 1
        orchestrator = PipelineOrchestrator(config=config, db=db, **agents.orchestrator_kwargs())
        try:
            status = await orchestrator.resume(
                run_id, approve=not reject, reason=reason, guidance=guidance
            )
        except ResumeError as exc:
            _print_error("Não foi possível retomar:", exc)
            return 1

        if pause_reason == PAUSE_FINAL_REVIEW and status in (
            RunStatus.PASSED,
            RunStatus.CANCELLED,
        ):
            _print_delivery_decision(run_id, run, accepted=status == RunStatus.PASSED)
            return 0
        if status == RunStatus.CANCELLED:
            what = "Plano rejeitado" if pause_reason not in FAILURE_PAUSES else "Retomada recusada"
            console.print(f"[yellow]{what}; run {run_id} cancelada.[/yellow]")
            return 0
        if status == RunStatus.PASSED:
            console.print(
                "\n[bold yellow]Simulação concluída.[/bold yellow] "
                "Nenhum código foi validado ou aprovado."
            )
            return 0
        if status == RunStatus.AWAITING_HUMAN and planning:
            console.print(
                "\n[bold green]Plano aprovado e registrado.[/bold green] "
                "A execução real (passo 6 do roadmap) ainda não está disponível; "
                "nada foi alterado no worktree. A run permanece em `awaiting_human`."
            )
            return 0
        if status == RunStatus.AWAITING_HUMAN:
            pause = await _latest_pause(db, run_id)
            if pause is not None:
                _print_pause(run_id, *pause, ExecutionMode(run["execution_mode"]))
                return 0
            console.print(
                "\n[bold yellow]⏸Pipeline pausado novamente (`awaiting_human`).[/bold yellow] "
                f"Consulte `mat report {run_id}`."
            )
            return 0
        console.print(
            "\n[bold red]Pipeline FALHOU. Limites de retry/replan esgotados.[/bold red] "
            f"Consulte `mat report {run_id}`."
        )
        return 1
    finally:
        await db.close()


async def _is_remediation(db: Database, run_id: str) -> bool:
    row = await db.fetch_one(
        "SELECT 1 FROM evidence WHERE run_id = ? AND predicate = 'remediation_of' LIMIT 1;",
        (run_id,),
    )
    return row is not None


async def cmd_remediate(
    run_id: str,
    *,
    db_path: str | None = None,
    llm: LLMClient | None = None,
    runner: DockerRunner | None = None,
) -> int:
    """Aceita a proposta de remediação de uma run com a base quebrada (D67).

    Cria uma run nova, com worktree próprio a partir da mesma branch e commit
    observados; o plano dela também exige aprovação. A run de origem é encerrada.
    """
    config = load_config()
    db = Database(Path(db_path) if db_path else Path(config.mat.paths.db))
    await db.init_schema()
    try:
        run = await db.fetch_one("SELECT status FROM runs WHERE id = ?;", (run_id,))
        pause = await _latest_pause(db, run_id) if run is not None else None
        row = await db.fetch_one(
            "SELECT content FROM evidence WHERE run_id = ? AND predicate = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1;",
            (run_id, REMEDIATION_PROPOSED),
        )
    finally:
        await db.close()
    if (
        run is None
        or run["status"] != RunStatus.AWAITING_HUMAN.value
        or pause is None
        or pause[0] != "baseline_failing"
        or row is None
    ):
        console.print(
            f"[bold red]A run {run_id} não está pausada com uma proposta de remediação."
            "[/bold red]"
        )
        return 1
    proposal = json.loads(row["content"])
    console.print(
        Panel(
            Text(_printable(proposal["task"])),
            title="Proposta de remediação aceita",
            border_style="cyan",
        )
    )
    return await cmd_run(
        proposal["task"],
        db_path=db_path,
        repo=proposal["repo_path"],
        base=proposal["base_ref"],
        base_sha=proposal["base_sha"],
        llm=llm,
        runner=runner,
        remediation_of=run_id,
    )


async def cmd_cancel(run_id: str, *, reason: str = "", db_path: str | None = None) -> int:
    """Cancela uma run pausada ou pendente; o worktree fica como está (D66)."""
    config = load_config()
    db = Database(Path(db_path) if db_path else Path(config.mat.paths.db))
    await db.init_schema()
    try:
        try:
            await cancel_run(db, run_id, reason)
        except ResumeError as exc:
            _print_error("Não foi possível cancelar:", exc)
            return 1
        console.print(
            f"[yellow]Run {run_id} cancelada.[/yellow] O worktree e a branch, se existirem, "
            "ficam como estão."
        )
        return 0
    finally:
        await db.close()


async def cmd_report(run_id: str, db_path: str | None = None, *, show_diff: bool = False) -> int:
    config = load_config()
    db_file = Path(db_path) if db_path else Path(config.mat.paths.db)
    db = Database(db_file)
    await db.init_schema()

    try:
        run = await db.fetch_one("SELECT * FROM runs WHERE id = ?;", (run_id,))
        if not run:
            console.print(f"[bold red]Run '{run_id}' não encontrada no banco.[/bold red]")
            return 1

        attempts = await db.fetch_all(
            "SELECT * FROM attempts WHERE run_id = ? ORDER BY created_at ASC;", (run_id,)
        )
        baseline = await db.fetch_one("SELECT * FROM baselines WHERE run_id = ?;", (run_id,))

        table = Table(title=f"📊 Relatório de Execução — Run: {run_id}", border_style="cyan")
        table.add_column("Métrica", style="bold white")
        table.add_column("Valor", style="green")

        table.add_row("Status Final", str(run["status"]).upper())
        table.add_row("Modo de Execução", str(run["execution_mode"]).upper())
        table.add_row("Fase Atual", str(run["current_phase"]))
        table.add_row("Planos Gerados", str(run["plan_count"]))
        table.add_row("Tentativas Totais", str(run["total_attempts"]))
        if run["repo_path"]:
            table.add_row("Repositório", Text(_printable(run["repo_path"])))
            table.add_row("Base", Text(_printable(f"{run['base_ref']} @ {run['base_sha']}")))
            table.add_row("Branch de trabalho", Text(_printable(run["work_branch"] or "-")))
            table.add_row("Worktree", Text(_printable(run["worktree_path"] or "não criado")))

        if baseline:
            table.add_row(
                "Baseline Inicial",
                f"{baseline['pytest_passed']} testes passados | Cobertura: {baseline['coverage_pct']}%",
            )
        pause = await _latest_pause(db, run_id) if run["status"] == "awaiting_human" else None
        if pause is not None:
            predicate, content = pause
            table.add_row("Pausa", Text(_printable(f"{predicate}: {content.get('reason', '')}")))

        console.print(table)
        if pause is not None and pause[0] == "baseline_failing":
            _print_baseline_outputs(pause[1])

        plan = await TasksRepo(db).get_latest_plan(run_id)
        if plan is not None:
            _print_plan(plan)

        if attempts:
            att_table = Table(title="Detalhe das Tentativas", border_style="magenta")
            att_table.add_column("Attempt ID")
            att_table.add_column("Plano")
            att_table.add_column("Tentativa")
            att_table.add_column("Status")
            att_table.add_column("Tokens Usados")
            att_table.add_column("Motivo Falha")

            for att in attempts:
                att_table.add_row(
                    att["id"],
                    str(att["plan_id"]),
                    str(att["attempt_index"]),
                    att["status"],
                    str(att["tokens_used"]),
                    Text(_printable(att["failure_reason"] or "-")),  # texto do LLM, sem markup
                )
            console.print(att_table)

        if run["worktree_path"]:
            from mat.sandbox.worktree import WorktreeManager

            review = await build_delivery_review(
                db,
                run_id,
                diff_provider=WorktreeManager(Path(config.mat.paths.worktrees)).get_diff,
            )
            if review is not None:
                _print_review(review, show_diff=show_diff)

        return 0
    finally:
        await db.close()


# Pausas mostradas com motivo e próximos passos. `test_change_approval` e
# `command_approval` são retomáveis por `mat resume` (D63/D64); as demais exigem ação
# humana fora do MAT (passo 9).
_BLOCKING_PAUSES = {
    "command_approval": "um agente pediu um comando que exige a sua aprovação",
    "test_change_approval": (
        "o Programador alterou testes que já existiam, e isso exige a sua aprovação"
    ),
    "baseline_failing": "a base já falha antes de qualquer edição",
    "dirty_checkout": "o checkout original tem alterações",
    "plan_ambiguous": "o Analista considerou o pedido ambíguo",
    "analysis_failed": "o Analista não produziu um plano válido",
    "agent_failure_escalated": "um agente falhou após os retries permitidos",
    # Runs anteriores a D62, quando Tester e Verificador ainda não estavam ligados.
    "validation_unavailable": (
        "a implementação passou no Corretor e no gate; Tester e Verificador ainda não "
        "estão ligados, então a revisão é sua"
    ),
    "validation_failed": (
        "a validação continuou falhando após a rodada de correção automática; "
        "a run precisa da sua orientação"
    ),
    "final_review": (
        "Corretor, gate, Tester e Verificador aprovaram; a entrega aguarda a sua revisão final"
    ),
}

# Pausas que deixam alterações no worktree para revisão humana.
_WORKTREE_PAUSES = {
    "validation_unavailable",
    "validation_failed",
    "final_review",
    "test_change_approval",
}


async def _latest_pause(db: Database, run_id: str) -> tuple[str, dict] | None:
    """A pausa bloqueante mais recente da run, se houver (predicado e conteúdo)."""
    placeholders = ", ".join("?" for _ in _BLOCKING_PAUSES)
    row = await db.fetch_one(
        f"SELECT predicate, content FROM evidence WHERE run_id = ? "
        f"AND predicate IN ({placeholders}) ORDER BY created_at DESC, rowid DESC LIMIT 1;",
        (run_id, *_BLOCKING_PAUSES),
    )
    if row is None:
        return None
    try:
        content = json.loads(row["content"])
    except (TypeError, json.JSONDecodeError):
        content = {}
    return row["predicate"], content if isinstance(content, dict) else {}


# Controles C0/C1, mais os bidirecionais e de largura zero, que reordenam ou escondem texto.
_CONTROL_CHARS = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]"
)


def _printable(text: object) -> str:
    """Texto vindo do agente ou do repositório, sem caracteres de controle.

    ``\\r``, sequências ANSI e controles bidirecionais podem reescrever a linha no
    terminal e esconder parte do diff que a pessoa está aprovando; viram ``\\r``/``?``
    visíveis.
    """
    value = str(text).replace("\r\n", "\n").replace("\r", "\\r")
    return _CONTROL_CHARS.sub("?", value)


def _print_error(title: str, detail: object) -> None:
    """Erro com detalhe vindo da run ou do repo-alvo: texto literal, sem markup nem emoji."""
    message = Text(f"{title} ", style="bold red")
    message.append(_printable(detail))
    console.print(message)


def _real_execution_option(mode: ExecutionMode | None) -> str:
    """A opção que a CLI exige para ligar os agentes reais de uma run ``implementation``."""
    return f" {_ALLOW_OPTION}" if mode == ExecutionMode.IMPLEMENTATION else ""


def _print_pause(run_id: str, predicate: str, content: dict, mode: ExecutionMode) -> None:
    body = Text()
    body.append(f"Motivo: {_BLOCKING_PAUSES[predicate]}.\n")
    for reason in content.get("reasons") or [content.get("reason", "")]:
        if reason:
            body.append(f"  • {_printable(reason)}\n")
    if predicate == "baseline_failing":
        body.append(
            "\nNada foi editado e nenhum plano foi gerado. Corrija a base (ou escolha outra) "
            "e inicie uma nova run.\n"
        )
    if predicate in _WORKTREE_PAUSES:
        files = content.get("modified_files") or []
        body.append("\nArquivos alterados no worktree (sem commit):\n")
        for path in files or ["(nenhum)"]:
            body.append(f"  • {_printable(path)}\n")
        body.append(
            "Revise o diff no worktree indicado pelo `mat report`; o MAT não faz commit, "
            "push nem PR.\n"
        )
    if predicate in FAILURE_PAUSES:
        body.append(
            "\nRetomar com orientação: "
            f"mat resume {run_id}{_real_execution_option(mode)} --guidance \"o que fazer\"\n"
            f"Cancelar: mat cancel {run_id}\n"
        )
    elif predicate == "baseline_failing":
        body.append(
            f"\nAceitar a proposta de corrigir a base num worktree separado: "
            f"mat remediate {run_id} --allow-real-execution\n"
            f"Cancelar: mat cancel {run_id}\n"
        )
    elif predicate == "dirty_checkout":
        body.append(f"\nCancelar: mat cancel {run_id}\n")
    if predicate == "final_review":
        body.append(
            f"\nVer diff, testes, alertas e métricas: mat report {run_id} --diff\n"
            f"Aceitar a entrega: mat resume {run_id}\n"
            f"Recusar a entrega: mat resume {run_id} --reject\n"
        )
    if predicate == "command_approval":
        body.append("\nComando pedido (roda no sandbox sem rede, dentro do worktree):\n")
        body.append(f"  {_printable(content.get('command', ''))}\n", style="bold")
        # Aprovar e recusar voltam ao agente: ambos ligam os agentes reais (D68/D70).
        body.append(
            "\nAprovar (vale para este comando exato até o fim da run): "
            f"mat resume {run_id} {_ALLOW_OPTION}\n"
            f"Recusar (o agente segue sem ele): mat resume {run_id} --reject {_ALLOW_OPTION}\n"
            "Para aprovar de forma permanente, inclua o comando em `commands.approved` "
            "no mat.yaml.\n"
        )
    if predicate == "test_change_approval":
        body.append("\nTestes existentes alterados (o diff vem do agente; leia com atenção):\n")
        for change in content.get("test_changes") or []:
            if isinstance(change, dict):
                body.append(f"\n── {_printable(change.get('path', '?'))}\n", style="bold")
                body.append(f"{_printable(change.get('diff', ''))}\n")
        body.append(
            f"\nAprovar (vale só para este conteúdo exato): mat resume {run_id} {_ALLOW_OPTION}\n"
            "Recusar (o Programador reverte e tenta de novo): "
            f"mat resume {run_id} --reject {_ALLOW_OPTION}\n"
        )
    body.append(f"Detalhes: mat report {run_id}")
    console.print(
        Panel(body, title=Text(f"⏸ Run {run_id} pausada"), border_style="yellow")
    )


def _print_review(review: DeliveryReview, *, show_diff: bool) -> None:
    """Revisão da entrega (passo 8): arquivos, testes, alertas, erros e métricas (D65)."""
    files = Table(title="Arquivos alterados no worktree (sem commit)", border_style="blue")
    files.add_column("Arquivo")
    files.add_column("Situação")
    files.add_column("+", justify="right", style="green")
    files.add_column("-", justify="right", style="red")
    for stat in review.files:
        files.add_row(Text(_printable(stat.path)), stat.status, str(stat.added), str(stat.removed))
    if review.files:
        console.print(files)

    tests = review.tests
    body = Text()
    if tests.baseline_passed is not None:
        body.append(
            f"Base: {tests.baseline_passed} testes passando, cobertura "
            f"{tests.baseline_coverage_pct}%\n"
        )
    if tests.gate_passed is not None:
        body.append(
            f"Gate: {'aprovado' if tests.gate_passed else 'reprovado'}, "
            f"{tests.gate_tests_passed} testes, cobertura {tests.coverage_pct}%, "
            f"Ruff {'limpo' if tests.ruff_clean else 'com erros'}\n"
        )
    if tests.tester_passed is not None:
        body.append(
            f"Tester: {tests.tests_passed}/{tests.tests_run} testes passando "
            f"({'aprovado' if tests.tester_passed else 'reprovado'})\n"
        )
    if review.verdict is not None:
        approved = review.verdict.get("approved") is True
        body.append(f"Verificador: {'aprovou' if approved else 'reprovou'}\n")
        rationale = review.verdict.get("rationale")
        if rationale:
            body.append(f"  {_printable(rationale)}\n")
    if body:
        console.print(Panel(body, title="Testes e validação", border_style="cyan"))

    if review.alerts:
        alerts = Text()
        for alert in review.alerts:
            alerts.append(f"• {_printable(alert)}\n")
        console.print(Panel(alerts, title="Alertas", border_style="yellow"))
    if review.errors:
        errors = Text()
        for error in review.errors:
            errors.append(f"• {_printable(error)}\n")
        console.print(Panel(errors, title="Erros registrados", border_style="red"))

    metrics = review.metrics
    console.print(
        Panel(
            Text(
                f"Tentativas: {metrics.attempts} | Tokens: {metrics.tokens_used} | "
                f"Duração: {metrics.duration_ms / 1000:.1f}s | Chamadas de agentes: "
                f"{metrics.dispatches} | Retries: {metrics.dispatch_retries} | "
                f"Rodadas de correção: {metrics.correction_rounds}"
            ),
            title="Métricas",
            border_style="magenta",
        )
    )
    if show_diff and review.diff:
        # O diff vem do agente: sem markup e sem caracteres de controle.
        console.print(Panel(Text(_printable(review.diff)), title="Diff contra a base"))
    elif review.diff:
        console.print("[dim]Diff completo: use --diff.[/dim]")


def _print_baseline_outputs(content: dict) -> None:
    for key, title in (("pytest_output_tail", "pytest"), ("ruff_output_tail", "ruff")):
        output = content.get(key)
        if output:
            console.print(
                Panel(
                    Text(_printable(output)), title=f"Saída do {title} na base", border_style="red"
                )
            )


def _print_plan(plan: Plan) -> None:
    """Mostra o plano para revisão humana; o conteúdo vem do LLM e nunca vira markup."""
    body = Text()
    body.append("Risco: ", style="bold")
    body.append(f"{_printable(plan.risk_level)}\n\n")
    body.append("Abordagem\n", style="bold")
    body.append(f"{_printable(plan.approach)}\n")
    body.append("\nArquivos impactados\n", style="bold")
    for path in plan.impacted_files or ["(nenhum informado)"]:
        body.append(f"  • {_printable(path)}\n")
    body.append("\nCenários de teste\n", style="bold")
    if not plan.test_scenarios:
        body.append("  (nenhum informado)\n")
    for scenario in plan.test_scenarios:
        body.append(f"  • [{_printable(scenario.type)}] {_printable(scenario.name)}")
        body.append(f": {_printable(scenario.description)}\n" if scenario.description else "\n")
    console.print(
        Panel(body, title=Text(f"Plano {plan.plan_index} ({plan.id})"), border_style="yellow")
    )


async def cmd_open(repo: str) -> int:
    """Abre um projeto na TUI e pede a escolha confirmada da branch-base (D56)."""
    from mat.project import ProjectError, list_branches, open_project

    try:
        from mat.tui.base_branch import BaseBranchApp
    except ImportError:
        console.print(
            "[bold red]A TUI requer o Textual.[/bold red] "
            "Instale com: uv run --python 3.12 --extra tui mat open <repo>"
        )
        return 1

    try:
        repo_path = open_project(Path(repo))
        branches = await list_branches(repo_path)
    except ProjectError as exc:
        _print_error("Não foi possível abrir o projeto:", exc)
        return 1
    if not branches:
        console.print("[bold red]O repositório não tem branches.[/bold red]")
        return 1

    selection = await BaseBranchApp(repo_path, branches).run_async()
    if selection is None:
        console.print("[yellow]Nenhuma branch-base escolhida.[/yellow]")
        return 1
    console.print(
        Panel.fit(
            f"Projeto: {escape(str(selection.repo_path))}\n"
            f"Branch-base: {escape(_printable(selection.name))} "
            f"({escape(_printable(selection.refname))})\n"
            f"Commit: {selection.sha}",
            title="Branch-base confirmada",
            border_style="green",
        )
    )
    console.print(
        "Para iniciar uma run nesta base:\n"
        f'  mat run "<pedido>" --repo "{escape(str(selection.repo_path))}" '
        f'--base "{escape(_printable(selection.name))}" --base-sha {selection.sha} --plan-only\n'
        "--plan-only só gera o plano; para a execução real, troque por "
        "--allow-real-execution."
    )
    return 0


_REAL_EXECUTION_REQUIRED = (
    "O modo implementation executa o LLM editando o worktree e roda o código do projeto "
    "no sandbox, que ainda não passou pelo endurecimento da onda 2 (D68). Use --plan-only "
    "para só gerar o plano, ou --allow-real-execution para confirmar a execução real."
)
_ALLOW_REAL_EXECUTION_HELP = (
    "Confirma a execução real: o LLM edita o worktree e o código do projeto roda no sandbox (D68)"
)
_ALLOW_OPTION = "--allow-real-execution"
_RESUME_REAL_EXECUTION_REQUIRED = (
    "Retomar esta run liga os agentes reais: o LLM edita o worktree e o código do projeto "
    "roda no sandbox, que ainda não passou pelo endurecimento da onda 2 (D68). Para "
    "confirmar a execução real, repita com:"
)


class RealExecutionNotAllowed(Exception):
    """A retomada ligaria os agentes reais sem ``--allow-real-execution`` (D68)."""


def _requires_real_execution_consent(args: argparse.Namespace) -> bool:
    """A run seria ``implementation`` sem a confirmação explícita (D68)."""
    if args.command == "run":
        is_implementation = args.repo is not None and not args.plan_only
    else:
        is_implementation = args.command == "remediate"
    return is_implementation and not args.allow_real_execution


def main() -> None:
    parser = argparse.ArgumentParser(description="MAT – Multi-Agent Tenant CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # mat run "..."
    run_parser = subparsers.add_parser("run", help="Executa uma nova task no pipeline")
    run_parser.add_argument("task", type=str, help="Descrição da task / backlog")
    run_parser.add_argument(
        "--supervised", action="store_true", help="Pausa após o plano para aprovação humana"
    )
    run_parser.add_argument("--db", type=str, default=None, help="Caminho do banco SQLite")
    run_parser.add_argument("--repo", type=str, default=None, help="Raiz do repositório-alvo")
    run_parser.add_argument("--base", type=str, default=None, help="Branch-base (do mat open)")
    run_parser.add_argument(
        "--base-sha", type=str, default=None, help="SHA completo da base (do mat open)"
    )
    run_parser.add_argument(
        "--plan-only",
        action="store_true",
        help="Com --repo: só gera o plano para revisão; nenhum agente edita código",
    )
    run_parser.add_argument(
        "--allow-real-execution", action="store_true", help=_ALLOW_REAL_EXECUTION_HELP
    )

    # mat resume <run_id>
    resume_parser = subparsers.add_parser(
        "resume", help="Aprova (ou rejeita) o plano de uma run pausada e a retoma"
    )
    resume_parser.add_argument("run_id", type=str, help="ID da run pausada")
    resume_parser.add_argument(
        "--reject", action="store_true", help="Rejeita o plano e cancela a run"
    )
    resume_parser.add_argument(
        "--reason", type=str, default="", help="Motivo da decisão (fica registrado)"
    )
    resume_parser.add_argument(
        "--guidance",
        type=str,
        default="",
        help="Orientação para retomar uma pausa por falha (vira contexto do agente)",
    )
    resume_parser.add_argument("--db", type=str, default=None, help="Caminho do banco SQLite")
    resume_parser.add_argument(
        "--allow-real-execution", action="store_true", help=_ALLOW_REAL_EXECUTION_HELP
    )

    # mat remediate <run_id>
    remediate_parser = subparsers.add_parser(
        "remediate", help="Aceita a proposta de corrigir a base de uma run"
    )
    remediate_parser.add_argument("run_id", type=str, help="ID da run com a base quebrada")
    remediate_parser.add_argument("--db", type=str, default=None, help="Caminho do banco SQLite")
    remediate_parser.add_argument(
        "--allow-real-execution", action="store_true", help=_ALLOW_REAL_EXECUTION_HELP
    )

    # mat cancel <run_id>
    cancel_parser = subparsers.add_parser("cancel", help="Cancela uma run pausada ou pendente")
    cancel_parser.add_argument("run_id", type=str, help="ID da run")
    cancel_parser.add_argument("--reason", type=str, default="", help="Motivo (fica registrado)")
    cancel_parser.add_argument("--db", type=str, default=None, help="Caminho do banco SQLite")

    # mat open <repo>
    open_parser = subparsers.add_parser("open", help="Abre um projeto e escolhe a branch-base")
    open_parser.add_argument("repo", type=str, help="Caminho da raiz do repositório Git")

    # mat report <run_id>
    report_parser = subparsers.add_parser(
        "report", help="Exibe relatório de custo e métricas de uma run"
    )
    report_parser.add_argument("run_id", type=str, help="ID da run")
    report_parser.add_argument("--db", type=str, default=None, help="Caminho do banco SQLite")
    report_parser.add_argument(
        "--diff", action="store_true", help="Mostra o diff completo do worktree contra a base"
    )

    args = parser.parse_args()

    if _requires_real_execution_consent(args):
        console.print(f"[bold red]{_REAL_EXECUTION_REQUIRED}[/bold red]")
        sys.exit(1)

    if args.command == "run":
        exit_code = asyncio.run(
            cmd_run(
                args.task,
                args.supervised,
                args.db,
                repo=args.repo,
                base=args.base,
                base_sha=args.base_sha,
                plan_only=args.plan_only,
            )
        )
        sys.exit(exit_code)
    elif args.command == "resume":
        exit_code = asyncio.run(
            cmd_resume(
                args.run_id,
                reject=args.reject,
                reason=args.reason,
                guidance=args.guidance,
                db_path=args.db,
                allow_real_execution=args.allow_real_execution,
            )
        )
        sys.exit(exit_code)
    elif args.command == "open":
        sys.exit(asyncio.run(cmd_open(args.repo)))
    elif args.command == "report":
        exit_code = asyncio.run(cmd_report(args.run_id, args.db, show_diff=args.diff))
        sys.exit(exit_code)
    elif args.command == "remediate":
        sys.exit(asyncio.run(cmd_remediate(args.run_id, db_path=args.db)))
    elif args.command == "cancel":
        sys.exit(asyncio.run(cmd_cancel(args.run_id, reason=args.reason, db_path=args.db)))


if __name__ == "__main__":
    main()
