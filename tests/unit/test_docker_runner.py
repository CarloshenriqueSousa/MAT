"""Unit tests for DockerRunner: hardening flags, bounded output and timeout (no Docker)."""

from __future__ import annotations

import asyncio
import sys
import tracemalloc
from itertools import pairwise
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from mat.gate.baseline import BaselineMeasurer
from mat.gate.deterministic import DeterministicGate
from mat.sandbox.docker_runner import DockerRunner
from mat.settings import SandboxConfig

PYTEST_HEAD = "collected 12 items\n"
PYTEST_TAIL = "TOTAL 10 1 90%\n12 passed in 0.05s\n"


@pytest.fixture
def fake_docker(monkeypatch):
    """Troca o ``docker`` por um script Python local e devolve os comandos recebidos."""
    real_exec = asyncio.create_subprocess_exec
    calls: list[tuple[str, ...]] = []

    def install(script: str = "") -> list[tuple[str, ...]]:
        async def fake_exec(*args, **kwargs):
            calls.append(args)
            # ``docker kill`` e ruff saem com 0, sem saída.
            code = script if args[1] == "run" and "ruff" not in args else ""
            return await real_exec(sys.executable, "-c", code, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        return calls

    return install


def option_values(command: tuple[str, ...], option: str) -> list[str]:
    return [value for name, value in pairwise(command) if name == option]


async def test_container_drops_capabilities_and_blocks_privilege_escalation(fake_docker, tmp_path):
    calls = fake_docker()
    runner = DockerRunner.from_config(SandboxConfig())

    result = await runner.run_command(tmp_path, ["true"])

    assert result.passed
    assert not result.truncated
    (command,) = calls
    options = command[: command.index(runner.image)]
    assert option_values(options, "--cap-drop") == ["ALL"]
    assert option_values(options, "--security-opt") == ["no-new-privileges"]
    assert option_values(options, "--network") == ["none"]
    assert option_values(options, "--log-driver") == ["none"]
    assert "--read-only" in options
    assert command[command.index(runner.image) + 1 :] == ("true",)


@pytest.mark.parametrize(
    ("kwargs", "flag"), [({}, "rw"), ({"read_only": False}, "rw"), ({"read_only": True}, "ro")]
)
@pytest.mark.parametrize("method", ["run_pytest", "run_ruff"])
async def test_verification_tools_forward_read_only_to_the_mount(
    fake_docker, tmp_path, method, kwargs, flag
):
    calls = fake_docker()

    await getattr(DockerRunner(), method)(tmp_path, **kwargs)

    assert option_values(calls[0], "-v") == [f"{tmp_path.resolve()}:/workspace:{flag}"]


@pytest.mark.parametrize("kind", ["directory", "file"])
async def test_git_marker_is_masked_and_mask_is_removed(fake_docker, tmp_path, kind):
    calls = fake_docker()
    marker = tmp_path / ".git"
    if kind == "directory":
        marker.mkdir()
    else:
        marker.write_text("gitdir: /host/.git\n", encoding="utf-8")

    await DockerRunner().run_command(tmp_path, ["true"], read_only=True)

    (mount,) = option_values(calls[0], "--mount")
    source = mount.removeprefix("type=bind,source=").removesuffix(
        ",target=/workspace/.git,readonly"
    )
    assert source != mount
    assert Path(source) != marker
    assert not Path(source).exists()


async def test_git_symlink_is_refused_before_docker(fake_docker, monkeypatch, tmp_path):
    calls = fake_docker()
    # Simulado: criar symlink de verdade exige privilégio no Windows.
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == tmp_path / ".git")

    with pytest.raises(ValueError, match="symlink"):
        await DockerRunner().run_command(tmp_path, ["true"])

    assert calls == []


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
async def test_output_over_the_limit_keeps_head_and_tail(fake_docker, tmp_path, stream):
    limit = 4000
    body = "x" * (3 * limit)
    fake_docker(
        f"import sys; sys.{stream}.buffer.write("
        f"{PYTEST_HEAD.encode()!r} + b'x' * {len(body)} + {PYTEST_TAIL.encode()!r})"
    )

    result = await DockerRunner(max_output_bytes=limit).run_command(tmp_path, ["true"])

    total = len(PYTEST_HEAD) + len(body) + len(PYTEST_TAIL)
    marker = f"\n[... {total - limit} bytes omitidos pelo MAT ...]\n"
    output = getattr(result, stream)
    head, tail = output.split(marker)
    assert result.passed
    assert result.truncated
    assert (len(head), len(tail)) == (limit // 4, 3 * limit // 4)
    assert head.startswith(PYTEST_HEAD)
    assert tail.endswith(PYTEST_TAIL)


async def test_output_at_the_limit_is_kept_whole(fake_docker, tmp_path):
    fake_docker("import sys; sys.stdout.write('a' * 10 + 'b' * 90)")

    result = await DockerRunner(max_output_bytes=100).run_command(tmp_path, ["true"])

    assert result.stdout == "a" * 10 + "b" * 90
    assert not result.truncated


async def test_exit_code_and_stderr_are_preserved(fake_docker, tmp_path):
    fake_docker("import sys; sys.stderr.buffer.write(b'caf\\xff'); sys.exit(3)")

    result = await DockerRunner().run_command(tmp_path, ["true"])

    assert result.exit_code == 3
    assert not result.passed
    assert result.stderr == "caf�"


async def test_excess_output_is_discarded_instead_of_held_in_memory(fake_docker, tmp_path):
    size = 16 * 1024 * 1024
    fake_docker(f"import sys; sys.stdout.buffer.write(b'x' * {size})")
    runner = DockerRunner(max_output_bytes=4000)

    tracemalloc.start()
    try:
        result = await runner.run_command(tmp_path, ["true"])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert result.truncated
    assert peak < size // 4


async def test_baseline_and_gate_parse_truncated_pytest_output(fake_docker, tmp_path):
    fake_docker(
        "import sys; sys.stdout.buffer.write("
        f"{PYTEST_HEAD.encode()!r} + b'x' * 20000 + {('\n' + PYTEST_TAIL).encode()!r})"
    )
    runner = DockerRunner(max_output_bytes=4000)

    baseline = await BaselineMeasurer(runner).measure("run_1", tmp_path)
    gate = await DeterministicGate(runner).evaluate(tmp_path, baseline)

    assert "bytes omitidos pelo MAT" in baseline.raw_output
    assert (baseline.pytest_total, baseline.pytest_passed) == (12, 12)
    assert baseline.coverage_pct == 90.0
    assert gate.passed
    assert (gate.pytest_passed, gate.coverage_pct) == (12, 90.0)


@pytest.mark.parametrize(
    "script",
    [
        "import time; time.sleep(60)",
        # Enche o pipe sem parar: o encerramento não pode travar com o pipe cheio.
        "import sys\nwhile True: sys.stdout.buffer.write(b'x' * 65536)",
    ],
    ids=["silent", "flooding"],
)
async def test_timeout_kills_the_container_and_returns(fake_docker, tmp_path, script):
    calls = fake_docker(script)
    runner = DockerRunner(max_output_bytes=4000)

    async with asyncio.timeout(30):
        result = await runner.run_command(tmp_path, ["true"], timeout=1)

    assert result.timed_out
    assert not result.passed
    assert "timeout de 1s" in result.stderr
    (container,) = option_values(calls[0], "--name")
    assert calls[1] == ("docker", "kill", "--signal", "KILL", container)


async def test_timeout_tolerates_a_process_that_already_exited(monkeypatch, tmp_path):
    proc = AsyncMock(spec=asyncio.subprocess.Process)
    proc.kill.side_effect = ProcessLookupError
    proc.stdout, proc.stderr = asyncio.StreamReader(), asyncio.StreamReader()
    killer = AsyncMock(spec=asyncio.subprocess.Process)

    async def finish_streams():
        proc.stdout.feed_eof()
        proc.stderr.feed_eof()

    killer.wait.side_effect = finish_streams
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(side_effect=[proc, killer])
    )

    result = await DockerRunner().run_command(tmp_path, ["true"], timeout=0.05)

    assert result.timed_out
    proc.kill.assert_called_once()
