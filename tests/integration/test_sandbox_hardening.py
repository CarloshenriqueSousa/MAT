"""Um teste por controle de isolamento do sandbox (threat model §1, D69)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import tracemalloc
from uuid import uuid4

import pytest

from mat.gate.baseline import BaselineMeasurer
from mat.sandbox.docker_runner import MAX_OUTPUT_BYTES, DockerRunner
from tests.integration.test_docker_sandbox import SANDBOX_IMAGE, _sandbox_image_available

pytestmark = pytest.mark.skipif(
    not _sandbox_image_available(),
    reason=f"Docker ou a imagem {SANDBOX_IMAGE} indisponível (rode docker/build.sh).",
)

READ_ONLY_ERROR = "Read-only file system"


def existing_container(name: str) -> str:
    """Id do container com esse nome, em qualquer estado (vazio se não existir)."""
    return subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"name={name}"],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    ).stdout.strip()


# /var/tmp é gravável por qualquer usuário: ali só o rootfs read-only impede a escrita.
@pytest.mark.parametrize("path", ["/usr/x", "/var/tmp/x"])
async def test_root_filesystem_is_read_only(tmp_path, path):
    result = await DockerRunner().run_command(tmp_path, ["touch", path])

    assert not result.passed
    assert READ_ONLY_ERROR in result.stderr


async def test_read_only_mount_blocks_worktree_writes(tmp_path):
    result = await DockerRunner().run_command(
        tmp_path, ["touch", "/workspace/x"], read_only=True
    )

    assert not result.passed
    assert READ_ONLY_ERROR in result.stderr
    assert not (tmp_path / "x").exists()


async def test_verification_cannot_rewrite_tests_and_still_measures(tmp_path):
    (tmp_path / "tests").mkdir()
    target = tmp_path / "tests" / "test_alvo.py"
    source = (
        "from pathlib import Path\n\n"
        "import pytest\n\n\n"
        "def test_rewriting_itself_fails():\n"
        f'    with pytest.raises(OSError, match="{READ_ONLY_ERROR}"):\n'
        '        Path(__file__).write_text("", encoding="utf-8")\n'
    )
    target.write_text(source, encoding="utf-8")
    git_marker = tmp_path / ".git"
    git_marker.write_text("gitdir: /host/.git\n")

    baseline = await BaselineMeasurer(DockerRunner()).measure("run_1", tmp_path)

    assert baseline.pytest_exit_code == 0, baseline.raw_output
    assert baseline.pytest_passed == 1
    assert baseline.coverage_pct > 0
    assert baseline.ruff_clean, baseline.ruff_output
    assert target.read_text(encoding="utf-8") == source
    assert git_marker.read_text() == "gitdir: /host/.git\n"
    assert sorted(path for path in tmp_path.rglob("*") if path.is_file()) == [git_marker, target]


async def test_container_runs_as_the_non_root_host_user(tmp_path):
    result = await DockerRunner().run_command(tmp_path, ["id", "-u"])

    uid = int(result.stdout)
    assert uid != 0
    if hasattr(os, "getuid"):
        assert uid == os.getuid()


async def test_container_has_no_capabilities(tmp_path):
    result = await DockerRunner().run_command(tmp_path, ["grep", "^Cap", "/proc/self/status"])

    capabilities = dict(line.split() for line in result.stdout.splitlines())
    # CapEff já seria zero para um usuário comum; é o CapBnd que prova o --cap-drop ALL.
    assert capabilities["CapEff:"] == "0000000000000000"
    assert capabilities["CapBnd:"] == "0000000000000000"


async def test_container_cannot_gain_privileges(tmp_path):
    result = await DockerRunner().run_command(
        tmp_path, ["grep", "NoNewPrivs", "/proc/self/status"]
    )

    assert result.stdout.split() == ["NoNewPrivs:", "1"]


async def test_pids_limit_refuses_new_processes(tmp_path):
    script = """
import subprocess
children = []
try:
    for _ in range(60):
        children.append(subprocess.Popen(["sleep", "30"]))
except BlockingIOError:
    print("recusado")
finally:
    for child in children:
        child.kill()
        child.wait()
"""
    result = await DockerRunner(pids_limit=20).run_command(tmp_path, ["python", "-c", script])

    assert result.passed, result.stderr
    assert result.stdout.strip() == "recusado"


async def test_memory_limit_stops_the_command(tmp_path):
    # Bytes não nulos: as páginas são tocadas de verdade. 512 MiB passa do limite com swap.
    script = (
        "print('antes', flush=True); data = b'x' * (512 * 1024 * 1024); print('depois', flush=True)"
    )

    result = await DockerRunner(memory_limit="128m").run_command(
        tmp_path, ["python", "-c", script]
    )

    assert result.exit_code != 0
    assert not result.timed_out
    assert result.stdout.strip() == "antes"


async def test_timeout_kills_and_removes_the_container(tmp_path, monkeypatch):
    # Nome conhecido, para não confundir com containers de outras runs no mesmo host.
    container_id = uuid4()
    monkeypatch.setattr("mat.sandbox.docker_runner.uuid4", lambda: container_id)

    # 5 s: folga para o container já estar rodando quando o timeout chegar.
    result = await DockerRunner().run_command(tmp_path, ["sleep", "30"], timeout=5)

    assert result.timed_out
    # O --rm é assíncrono no daemon: espera a remoção por até 10 s.
    name = f"mat-command-{container_id.hex}"
    for _ in range(20):
        if not existing_container(name):
            break
        await asyncio.sleep(0.5)
    assert existing_container(name) == ""


async def test_output_is_limited_without_holding_it_in_memory(tmp_path):
    size = 32 * MAX_OUTPUT_BYTES
    script = f"print('INICIO'); print('x' * {size}); print('FIM')"

    tracemalloc.start()
    try:
        result = await DockerRunner().run_command(tmp_path, ["python", "-c", script])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert result.passed, result.stderr
    assert result.truncated
    assert result.stdout.startswith("INICIO\n")
    assert result.stdout.endswith("x\nFIM\n")
    assert "bytes omitidos pelo MAT" in result.stdout
    assert len(result.stdout) < MAX_OUTPUT_BYTES + 100
    assert peak < size // 4
