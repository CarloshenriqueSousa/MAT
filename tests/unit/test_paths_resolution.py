"""``paths.*`` não depende do diretório atual e o worktree fica fora do repo-alvo (D58/D70)."""

from __future__ import annotations

from pathlib import Path

import pytest

import mat
from mat.project import ProjectError, prepare_workspace, resolve_selection
from mat.sandbox.worktree import WorktreeManager
from mat.settings import load_config
from tests.conftest import git

_MAT_ROOT = Path(mat.__file__).resolve().parents[2]


@pytest.fixture
def mat_yaml(tmp_path) -> Path:
    return tmp_path / "mat.yaml"


def test_relative_paths_are_resolved_under_the_mat_root(tmp_path, monkeypatch, mat_yaml):
    mat_yaml.write_text("paths:\n  worktrees: data/worktrees\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    paths = load_config(mat_path=mat_yaml).mat.paths

    assert Path(paths.worktrees) == _MAT_ROOT / "data" / "worktrees"
    # Os padrões seguem a mesma regra.
    assert Path(paths.db) == _MAT_ROOT / "data" / "mat.db"
    assert Path(paths.artifacts) == _MAT_ROOT / "data" / "artifacts"


def test_absolute_paths_do_not_change(tmp_path, mat_yaml):
    target = tmp_path / "wt"
    mat_yaml.write_text(f"paths:\n  worktrees: '{target.as_posix()}'\n", encoding="utf-8")

    assert Path(load_config(mat_path=mat_yaml).mat.paths.worktrees) == target


@pytest.mark.parametrize("inside", [".", "data/worktrees", "src/../data"])
async def test_worktrees_inside_the_target_repository_are_refused(repo, inside):
    (repo / "src").mkdir()
    manager = WorktreeManager(repo / inside)

    with pytest.raises(ValueError, match="paths.worktrees"):
        await manager.create(repo, "run-a")

    assert git(repo, "branch", "--list", "mat/*") == ""
    assert not list(repo.rglob("run-a"))


async def test_prepare_workspace_reports_it_as_a_project_error(repo):
    selection = await resolve_selection(repo, "main", git(repo, "rev-parse", "HEAD"))

    with pytest.raises(ProjectError, match="paths.worktrees"):
        await prepare_workspace(WorktreeManager(repo / "wt"), selection, "run-a")


async def test_a_sibling_directory_with_the_same_prefix_is_accepted(repo):
    sibling = repo.with_name(repo.name + "-worktrees")

    assert (await WorktreeManager(sibling).create(repo, "run-a")).is_dir()
