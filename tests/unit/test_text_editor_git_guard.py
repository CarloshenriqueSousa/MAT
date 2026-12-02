"""O editor do host não lê nem altera o metadado ``.git`` do worktree (D17/D70)."""

from __future__ import annotations

import pytest

from mat.tools.text_editor import TextEditorHandler

_GITDIR = "gitdir: /host/repo/.git/worktrees/run\n"

_COMMANDS = {
    "view": {},
    "create": {"file_text": "gitdir: evil\n"},
    "str_replace": {"old_str": "gitdir", "new_str": "evil"},
    "insert": {"insert_line": 0, "new_str": "evil"},
}


@pytest.fixture
def worktree(tmp_path):
    (tmp_path / ".git").write_text(_GITDIR, encoding="utf-8", newline="")
    (tmp_path / "sub" / ".git").mkdir(parents=True)
    (tmp_path / "sub" / ".git" / "config").write_text("gitdir\n", encoding="utf-8", newline="")
    return tmp_path


def _snapshot(root):
    return {p.relative_to(root): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


@pytest.mark.parametrize("command", _COMMANDS)
@pytest.mark.parametrize(
    "path",
    [
        ".git",
        ".GIT",
        ".git/hooks/post-commit",
        "sub/.git/config",
        "./.git",
        "sub/../.git",
        ".git.",
        ".git ",
        ".git:x",
        "new/.git::$DATA",
    ],
)
def test_git_metadata_is_refused_by_every_command(worktree, command, path):
    before = _snapshot(worktree)

    result = TextEditorHandler(worktree).execute(command, path=path, **_COMMANDS[command])

    assert "metadado .git" in result
    assert "host/repo" not in result
    assert _snapshot(worktree) == before


@pytest.mark.parametrize("name", [".gitignore", ".gitattributes", ".github/ci.yml", "x.git"])
def test_files_that_only_look_like_git_metadata_stay_editable(worktree, name):
    editor = TextEditorHandler(worktree)

    assert "criado" in editor.execute("create", path=name, file_text="a\n")
    assert "atualizado" in editor.execute("str_replace", path=name, old_str="a", new_str="b")
    assert (worktree / name).read_bytes() == b"b\n"


def test_worktree_under_a_git_directory_is_editable(tmp_path):
    root = tmp_path / ".git" / "wt"
    root.mkdir(parents=True)

    assert "criado" in TextEditorHandler(root).execute("create", path="a.py", file_text="")
