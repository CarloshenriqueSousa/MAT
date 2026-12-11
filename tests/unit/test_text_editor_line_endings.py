"""O editor preserva o fim de linha dos arquivos em qualquer sistema (D70)."""

from __future__ import annotations

import pytest

from mat.tools.text_editor import TextEditorHandler


@pytest.fixture
def editor(tmp_path):
    return TextEditorHandler(tmp_path)


@pytest.fixture
def target(tmp_path):
    return tmp_path / "a.py"


def test_create_writes_the_text_as_given(editor, target):
    editor.create("a.py", "x\ny\r\n")

    assert target.read_bytes() == b"x\ny\r\n"


def test_str_replace_keeps_lf(editor, target):
    target.write_bytes(b"um\ndois\ntres\n")

    assert "atualizado" in editor.str_replace("a.py", "um\ndois", "1\n2")

    assert target.read_bytes() == b"1\n2\ntres\n"


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_str_replace_keeps_crlf_with_multiline_strings(editor, target, eol):
    target.write_bytes(b"um\r\ndois\r\ntres\r\n")

    assert "atualizado" in editor.str_replace("a.py", f"um{eol}dois", f"1{eol}2{eol}2.5")

    assert target.read_bytes() == b"1\r\n2\r\n2.5\r\ntres\r\n"


def test_str_replace_leaves_the_other_lines_of_a_mixed_file_alone(editor, target):
    target.write_bytes(b"um\r\ndois\r\ntres\n")

    editor.str_replace("a.py", "um", "1")

    assert target.read_bytes() == b"1\r\ndois\r\ntres\n"


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (b"um\ntres\n", b"um\n2\n2.5\ntres\n"),
        (b"um\r\ntres\r\n", b"um\r\n2\r\n2.5\r\ntres\r\n"),
    ],
    ids=["lf", "crlf"],
)
@pytest.mark.parametrize("new_str", ["2\n2.5", "2\n2.5\n"])
def test_insert_uses_the_line_ending_of_the_file(editor, target, before, after, new_str):
    target.write_bytes(before)

    editor.insert("a.py", 1, new_str)

    assert target.read_bytes() == after


def test_insert_into_an_empty_file_uses_lf(editor, target):
    target.write_bytes(b"")

    editor.insert("a.py", 0, "x")

    assert target.read_bytes() == b"x\n"
