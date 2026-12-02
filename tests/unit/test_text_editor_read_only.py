"""Modo somente leitura do editor, usado pelo Corretor (D12/D70)."""

from __future__ import annotations

import pytest

from mat.tools.definitions import TEXT_EDITOR_TOOL_SCHEMA, TEXT_EDITOR_VIEW_ONLY_TOOL_SCHEMA
from mat.tools.text_editor import TextEditorHandler


@pytest.fixture
def worktree(tmp_path):
    (tmp_path / "a.py").write_bytes(b"x = 1\n")
    return tmp_path


@pytest.mark.parametrize(
    ("command", "kwargs"),
    [
        ("create", {"path": "new/b.py", "file_text": "y"}),
        ("str_replace", {"path": "a.py", "old_str": "x", "new_str": "y"}),
        ("insert", {"path": "a.py", "insert_line": 0, "new_str": "y"}),
    ],
)
def test_write_commands_are_refused(worktree, command, kwargs):
    editor = TextEditorHandler(worktree, allow_write=False)

    assert "somente leitura" in editor.execute(command, **kwargs)
    with pytest.raises(PermissionError):
        getattr(editor, command)(**kwargs)
    assert [p.name for p in worktree.iterdir()] == ["a.py"]
    assert (worktree / "a.py").read_bytes() == b"x = 1\n"


def test_view_still_works(worktree):
    assert "x = 1" in TextEditorHandler(worktree, allow_write=False).execute("view", path="a.py")


def test_the_view_only_schema_has_no_write_fields():
    schema = TEXT_EDITOR_VIEW_ONLY_TOOL_SCHEMA["input_schema"]

    assert TEXT_EDITOR_VIEW_ONLY_TOOL_SCHEMA["name"] == TEXT_EDITOR_TOOL_SCHEMA["name"]
    assert schema["properties"]["command"]["enum"] == ["view"]
    assert set(schema["properties"]) == {"command", "path", "view_range"}
