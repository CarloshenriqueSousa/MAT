"""Docker sandbox runner for executing pytest, ruff, and bash securely.

Enforces:
- --network none
- read-only root filesystem with writable /tmp
- CPU, memory, and PID limits
- host user UID:GID mapping
- no Linux capabilities and no privilege escalation
- command timeouts
- bounded output (head + tail of each stream), not logged to the host disk
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from mat.settings import SandboxConfig

MAX_OUTPUT_BYTES = 2 * 1024 * 1024  # por stream
_READ_CHUNK_BYTES = 64 * 1024


@dataclass
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False

    @property
    def passed(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


async def _read_limited(stream: asyncio.StreamReader, max_bytes: int) -> tuple[str, bool]:
    """Lê o stream até o fim guardando só o começo e o final; informa se houve corte."""
    head_limit = max_bytes // 4
    tail_limit = max_bytes - head_limit
    head, tail = bytearray(), bytearray()
    omitted = 0
    # Passado o teto, segue lendo e descartando: um pipe cheio travaria o processo.
    while chunk := await stream.read(_READ_CHUNK_BYTES):
        room = head_limit - len(head)
        head += chunk[:room]
        tail += chunk[room:]
        excess = len(tail) - tail_limit
        if excess > 0:
            del tail[:excess]
            omitted += excess
    if not omitted:
        return (head + tail).decode("utf-8", errors="replace"), False
    marker = f"\n[... {omitted} bytes omitidos pelo MAT ...]\n"
    return (
        head.decode("utf-8", errors="replace") + marker + tail.decode("utf-8", errors="replace"),
        True,
    )


class DockerRunner:
    def __init__(
        self,
        image: str = "mat-sandbox:latest",
        memory_limit: str = "2g",
        cpu_limit: float = 2.0,
        timeout_seconds: int = 60,
        pids_limit: int = 100,
        max_output_bytes: int = MAX_OUTPUT_BYTES,
    ) -> None:
        self.image = image
        self.memory_limit = memory_limit
        self.cpu_limit = cpu_limit
        self.timeout_seconds = timeout_seconds
        self.pids_limit = pids_limit
        self.max_output_bytes = max_output_bytes

    @classmethod
    def from_config(cls, config: SandboxConfig) -> DockerRunner:
        """Build a runner from the validated ``sandbox:`` section of mat.yaml."""
        return cls(
            image=config.image,
            memory_limit=config.memory_limit,
            cpu_limit=config.cpu_limit,
            timeout_seconds=config.timeout_seconds,
            pids_limit=config.pids_limit,
        )

    async def run_command(
        self,
        worktree_path: Path,
        command: list[str],
        read_only: bool = False,
        timeout: int | None = None,
    ) -> CommandResult:
        """Executa um comando dentro do container sandbox com isolamento estrito."""
        uid = os.getuid() if hasattr(os, "getuid") else 1000
        gid = os.getgid() if hasattr(os, "getgid") else 1000
        effective_timeout = timeout or self.timeout_seconds
        container_name = f"mat-command-{uuid4().hex}"

        mount_flag = "ro" if read_only else "rw"
        git_marker = worktree_path / ".git"
        mask_root: tempfile.TemporaryDirectory[str] | None = None
        git_mask: Path | None = None
        if git_marker.is_symlink():
            raise ValueError("O marcador .git do worktree não pode ser um symlink.")
        if git_marker.exists():
            mask_root = tempfile.TemporaryDirectory(prefix="mat-git-mask-")
            git_mask = Path(mask_root.name) / ".git"
            if git_marker.is_dir():
                git_mask.mkdir()
            else:
                git_mask.touch()

        docker_cmd = [
            "docker",
            "run",
            "--rm",
            "--name",
            container_name,
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=512m",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--log-driver",
            "none",
            "--memory",
            self.memory_limit,
            "--cpus",
            str(self.cpu_limit),
            "--pids-limit",
            str(self.pids_limit),
            "--user",
            f"{uid}:{gid}",
            "-v",
            f"{worktree_path.resolve()}:/workspace:{mount_flag}",
            "-w",
            "/workspace",
            "-e",
            "PYTHONPATH=/workspace",
        ]
        if git_mask is not None:
            docker_cmd.extend(
                [
                    "--mount",
                    f"type=bind,source={git_mask},target=/workspace/.git,readonly",
                ]
            )
        docker_cmd.extend([self.image, *command])

        try:
            proc = await asyncio.create_subprocess_exec(
                *docker_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            collecting = asyncio.gather(
                _read_limited(proc.stdout, self.max_output_bytes),
                _read_limited(proc.stderr, self.max_output_bytes),
                proc.wait(),
            )
            # O shield mantém a leitura após o timeout: sem ela, proc.wait() pode travar.
            (stdout, stdout_cut), (stderr, stderr_cut), exit_code = await asyncio.wait_for(
                asyncio.shield(collecting), timeout=effective_timeout
            )
            return CommandResult(
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                truncated=stdout_cut or stderr_cut,
            )
        except TimeoutError:
            # Killing the docker CLI alone may leave the container running.
            killer = await asyncio.create_subprocess_exec(
                "docker",
                "kill",
                "--signal",
                "KILL",
                container_name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await collecting
            return CommandResult(
                exit_code=-1,
                stdout="",
                stderr=f"Comando excedeu o timeout de {effective_timeout}s",
                timed_out=True,
            )
        finally:
            if mask_root is not None:
                mask_root.cleanup()

    async def run_pytest(
        self,
        worktree_path: Path,
        extra_args: list[str] | None = None,
        read_only: bool = False,
    ) -> CommandResult:
        args = extra_args or []
        return await self.run_command(worktree_path, ["pytest", *args], read_only=read_only)

    async def run_ruff(self, worktree_path: Path, read_only: bool = False) -> CommandResult:
        return await self.run_command(
            worktree_path, ["ruff", "check", "."], read_only=read_only
        )
