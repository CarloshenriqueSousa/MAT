"""Comandos "de leitura" que gravam, executam ou escondem o que roda pedem aprovação (D64/D70)."""

from __future__ import annotations

import pytest

from mat.tools.command_policy import CommandPolicy

_OPERATOR = "operador não reconhecido"
_REDIRECT = "redireciona"
_SHELL = "expansão, agrupamento ou operador escapado"
_FIND = "find com ação"
_PATH = "sem caminho"


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("echo x >& out.txt", _REDIRECT),
        ("ls 2>&out", _REDIRECT),
        ("ls >&", _REDIRECT),
        ("ls >&1x", _REDIRECT),
        ("sort -o out f", "`sort`"),
        ("sort -oout f", "`sort`"),
        ("sort -ro out f", "`sort`"),
        ("sort f -o out", "`sort`"),
        ("sort --output=out f", "`sort`"),
        ("sort --outp=out f", "`sort`"),
        ("sort --o out f", "`sort`"),
        ("sort --compress-program=./e f", "`sort`"),
        ("sort --co=./e f", "`sort`"),
        ("sort '-o' out f", "`sort`"),
        ("uniq f out", "`uniq`"),
        ("uniq -c f out", "`uniq`"),
        ("uniq - OUT", "`uniq`"),
        ("uniq -- -a -b", "`uniq`"),
        ("uniq '>&' 2", "`uniq`"),
        ("uniq f > /dev/null", "`uniq`"),
        ("tree -o out", "`tree`"),
        ("tree -ao out", "`tree`"),
        ("tree -R -L 1", "`tree`"),
        ("file -C -m x", "`file`"),
        ("file -bC -m x", "`file`"),
        ("file --compile -m x", "`file`"),
        ("file --comp -m x", "`file`"),
        ("find . -fprint0 out", _FIND),
        ("find . -fprintf out x", _FIND),
        ("./sub/pytest", _PATH),
        ("/usr/bin/cat f", _PATH),
        ("ls; sub/pytest", _PATH),
        ("./python -m pytest", _PATH),
        ('ls |& python -c "x"', _OPERATOR),
        ("ls |& tee out", _OPERATOR),
        ("echo a;>out", _OPERATOR),
        ("true&&>out", _OPERATOR),
        ("ls;;rm x", _OPERATOR),
        ("sort {-o,out} f", _SHELL),
        ("find . {-delete,-print}", _SHELL),
        ("find . {{a},-delete}", _SHELL),
        ('find . {"}",-delete}', _SHELL),
        ("find . {},-delete}", _SHELL),
        ("echo {a..b}", _SHELL),
        ("find . $x-delete", _SHELL),
        ("find . $'-delete'", _SHELL),
        ('find . "$x"-delete', _SHELL),
        ('pytest "$DIR"', _SHELL),
        ('echo "${x:=a}"', _SHELL),
        (r'echo "\\$x"', _SHELL),
        (r"echo \\$x", _SHELL),
        ("echo 'a'$x", _SHELL),
        ("echo $HOME", _SHELL),
        ("ls () ( printf PWNED ); ls", _SHELL),
        (r"echo $'\'' ; printf PWNED #'", _SHELL),
        ("echo ${x:='$''(printf PWNED >&2)'} ${x@P}", _SHELL),
        ("echo ${x:='a[$''(printf PWNED >&2)]'} $[x]", _SHELL),
        ("find . ';' ls -delete", _SHELL),
        (r"find . \; ls -delete", _SHELL),
        ("find . '|' ls -delete", _SHELL),
        (r'find . ""\; ls -delete', _SHELL),
        ("find . '&'\"&\" ls -delete", _SHELL),
        ("find . -name x\\\n-delete", "interpretar"),
        ("find .\tls -name ';'", _SHELL),
        ("uniq ';' ls", _SHELL),
        ("sort g ';' cat -oOUT", _SHELL),
        ("cat\r/x", _SHELL),
        ("cat a\\\rb", _SHELL),
        ("cat '\x1b[2K'", _SHELL),
        ("cat \x7f", _SHELL),
        ("cat\\\r/x", _PATH),
    ],
)
def test_writes_and_hidden_programs_need_approval(command, reason):
    check = CommandPolicy().check(command)

    assert not check.allowed
    assert reason in check.reason


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q 2>&1",
        "pytest -q 2>&1 | tail -5",
        "ls >&2",
        "ls 2>&-",
        "ls >/dev/null",
        "ls >& /dev/null",
        "sort f",
        "sort -rn f",
        "sort --reverse f",
        "sort --check f",
        "uniq f",
        "uniq -c f",
        "sort f | uniq -c",
        "tree",
        "tree -L 2",
        "file f",
        "file --brief f",
        "find . -name x",
        "grep 'foo$' f",
        'grep "foo$" f',
        r"grep \$x f",
        r'grep "\$x" f',
        "grep -E '(a|b){2}' f",
        'grep "a(b" f',
        "grep 'a;b' f",
        r"find . \( -name a -o -name b \)",
        "pytest -k 'a or b' t.py::test_x[1]",
        "ls\tsrc\ncat f",
        "echo ''",
    ],
)
def test_reading_and_validation_stay_free(command):
    assert CommandPolicy().check(command).allowed


def test_a_command_approved_by_the_person_still_runs():
    assert CommandPolicy(approved={"sort -o out f"}).check("sort -o out f").allowed
