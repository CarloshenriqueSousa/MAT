"""O Git do host só confia num ``.git`` que aponte para o gitdir do próprio worktree (D70)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mat.project import ProjectError, open_project
from mat.sandbox.worktree import WorktreeManager, _git, _git_context
from tests.conftest import git


@pytest.fixture
async def worktree(repo, tmp_path) -> Path:
    return await WorktreeManager(tmp_path / "worktrees").create(repo, "run-a")


def _git_dir(worktree: Path) -> Path:
    marker = (worktree / ".git").read_text(encoding="utf-8")
    return Path(marker.removeprefix("gitdir: ").strip())


def _point_to(worktree: Path, git_dir: Path) -> None:
    marker = worktree / ".git"
    marker.unlink()  # o Git para Windows marca o arquivo como oculto, e "w" não abre oculto
    marker.write_text(f"gitdir: {git_dir.as_posix()}\n", encoding="utf-8")


def _copy_back_pointer(worktree: Path, target: Path) -> None:
    """Gitdir falso que, como o verdadeiro, aponta de volta para o worktree."""
    target.mkdir(parents=True)
    (target / "gitdir").write_bytes((_git_dir(worktree) / "gitdir").read_bytes())


def test_a_valid_worktree_is_accepted(worktree):
    assert _git_context(worktree)[1] == str(_git_dir(worktree).resolve())


def test_a_main_repository_is_accepted(repo):
    assert _git_context(repo)[1] == str((repo / ".git").resolve())


def test_a_git_dir_inside_the_worktree_is_refused(worktree):
    evil = worktree / "worktrees" / "evil"
    _copy_back_pointer(worktree, evil)
    _point_to(worktree, evil)

    with pytest.raises(RuntimeError, match="run-a"):
        _git_context(worktree)


def test_a_git_dir_outside_a_worktrees_directory_is_refused(worktree, tmp_path):
    evil = tmp_path / "modules" / "evil"
    _copy_back_pointer(worktree, evil)
    _point_to(worktree, evil)

    with pytest.raises(RuntimeError, match="run-a"):
        _git_context(worktree)


async def test_the_git_dir_of_another_worktree_is_refused(worktree, repo, tmp_path):
    other = await WorktreeManager(tmp_path / "worktrees").create(repo, "run-b")
    _point_to(worktree, _git_dir(other))

    with pytest.raises(RuntimeError, match="run-a"):
        _git_context(worktree)


@pytest.mark.parametrize(
    "pointer", [None, "", "nao/existe/.git", "\0"], ids=["missing", "empty", "dangling", "nul"]
)
def test_a_missing_or_broken_back_pointer_is_refused(worktree, pointer):
    back_pointer = _git_dir(worktree) / "gitdir"
    if pointer is None:
        back_pointer.unlink()
    else:
        back_pointer.write_text(pointer, encoding="utf-8")

    with pytest.raises(RuntimeError, match="run-a"):
        _git_context(worktree)


def test_a_valid_relative_back_pointer_is_accepted(worktree):
    git_dir = _git_dir(worktree).resolve()
    relative = os.path.relpath((worktree / ".git").resolve(), git_dir)
    (git_dir / "gitdir").write_text(relative + "\n", encoding="utf-8")

    assert _git_context(worktree)[1] == str(git_dir)


async def test_the_diff_stops_on_a_swapped_git_dir(worktree, repo, tmp_path):
    manager = WorktreeManager(tmp_path / "worktrees")
    other = await manager.create(repo, "run-b")
    sha = git(repo, "rev-parse", "HEAD")
    _point_to(worktree, _git_dir(other))

    with pytest.raises(RuntimeError, match="run-a"):
        await manager.get_diff(worktree, sha)


def test_a_submodule_as_the_project_is_refused_with_a_clear_message(repo, tmp_path):
    separate = tmp_path / "modules" / "alvo"
    separate.parent.mkdir()
    git(repo, "init", "--quiet", f"--separate-git-dir={separate}")

    with pytest.raises(ProjectError, match="submódulo"):
        open_project(repo)


# ── Filtros fora da config local ─────────────────────────────────────────────


@pytest.mark.parametrize("action", ["clean", "smudge", "process"])
def test_included_filters_are_neutralized(repo, worktree, tmp_path, action):
    included = tmp_path / "included.cfg"
    included.write_text(f'[filter "x"]\n\t{action} = evil\n', encoding="utf-8")
    git(repo, "config", "include.path", included.as_posix())

    for path in (repo, worktree):
        assert f"filter.x.{action}=" in _git("status", repository_path=path)


def test_filters_of_the_worktree_config_are_neutralized(repo, worktree):
    git(repo, "config", "extensions.worktreeConfig", "true")
    git(worktree, "config", "--worktree", "filter.x.clean", "evil")

    assert "filter.x.clean=" in _git("status", repository_path=worktree)
