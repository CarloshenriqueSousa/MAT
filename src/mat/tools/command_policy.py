"""Política de comandos do sandbox (D42/D64).

Os agentes só executam sem pedir aprovação os comandos de validação conhecidos
(pytest, Ruff) e comandos de leitura do worktree. Qualquer outro comando, ou uma
construção de shell que esconda o que vai rodar (substituição de comando,
redirecionamento para arquivo, here-doc, ``eval``, operador desconhecido, expansão ou
agrupamento do shell, opção de leitura que grava), precisa de aprovação humana (D70).

A política não substitui o sandbox: tudo continua rodando no container sem rede
(D16/D17). Ela limita o que o agente faz *dentro* do container sem que a pessoa veja.
"""

from __future__ import annotations

import re
import shlex
import unicodedata
from dataclasses import dataclass, field

# Programas liberados por padrão: validação conhecida e leitura do worktree.
DEFAULT_ALLOWED_PROGRAMS: tuple[str, ...] = (
    "pytest",
    "ruff",
    "ls",
    "cat",
    "head",
    "tail",
    "grep",
    "find",
    "wc",
    "diff",
    "echo",
    "pwd",
    "sort",
    "uniq",
    "tree",
    "file",
    "stat",
    "true",
)
# ``python``/``python3`` só como ``-m pytest`` ou ``-m ruff``: ``-c`` e scripts rodam qualquer coisa.
_PYTHON = {"python", "python3"}
_PYTHON_MODULES = {"pytest", "ruff"}
_FIND_ACTIONS = {
    "-exec",
    "-execdir",
    "-ok",
    "-okdir",
    "-delete",
    "-fprint",
    "-fprint0",
    "-fprintf",
    "-fls",
}
_SEPARATORS = {";", "&&", "||", "|", "&", "\n"}
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDIRECTS = {">", ">>", ">|", "&>", "&>>", "<", "<>"}
_FD_DUPLICATION = re.compile(r"\d*[<>]&")
_FD_TARGET = re.compile(r"\d+|-")
_OPERATOR_CHARS = frozenset(";&|<>")
_SHELL_SYNTAX = "usa expansão, agrupamento ou operador escapado do shell"
# Depois de ``$`` dentro de aspas duplas, o bash expande variável, parâmetro ou comando.
_QUOTED_EXPANSION = re.compile(r"[A-Za-z0-9_{(\[@*#?$!-]")
# Construções que o parser não consegue avaliar com segurança.
_OPAQUE = (
    ("$(", "substituição de comando"),
    ("`", "substituição de comando"),
    ("<(", "substituição de processo"),
    (">(", "substituição de processo"),
    ("<<", "here-doc"),
)


class CommandApprovalRequired(Exception):
    """O agente pediu um comando fora da política; a pessoa precisa decidir (D64).

    Interrompe a chamada do agente (sem retry) para que o orquestrador pause a run.
    Fica aqui, e não em ``mat.agents.errors``, para não criar ciclo de import.
    """

    def __init__(self, command: str, reason: str) -> None:
        self.command = command
        self.reason = reason
        super().__init__(f"Comando requer aprovação humana ({reason}): {command}")


@dataclass(frozen=True)
class CommandCheck:
    allowed: bool
    reason: str = ""


@dataclass
class CommandPolicy:
    """Decide se um comando roda sem aprovação; guarda as decisões humanas da run."""

    allowed_programs: frozenset[str] = frozenset(DEFAULT_ALLOWED_PROGRAMS)
    # Comandos exatos aprovados (configuração ou decisão humana na run).
    approved: set[str] = field(default_factory=set)
    # Comandos exatos recusados pela pessoa nesta run: não rodam e não pausam de novo.
    denied: set[str] = field(default_factory=set)

    def check(self, command: str) -> CommandCheck:
        normalized = command.strip()
        if normalized in self.approved:
            return CommandCheck(True, "aprovado pela pessoa")
        if not normalized:
            return CommandCheck(False, "comando vazio")
        for marker, label in _OPAQUE:
            if marker in normalized:
                return CommandCheck(False, f"usa {label}")
        try:
            tokens = _tokenize(normalized)
        except ValueError as exc:
            return CommandCheck(False, f"não foi possível interpretar o comando ({exc})")

        for segment in _segments(tokens):
            reason = self._check_segment(segment)
            if reason:
                return CommandCheck(False, reason)
        # Depois das regras por segmento, para manter os motivos mais específicos.
        if _hides_shell_syntax(normalized):
            return CommandCheck(False, _SHELL_SYNTAX)
        return CommandCheck(True)

    def _check_segment(self, segment: list[str]) -> str | None:
        if not segment:
            return "segmento vazio entre operadores"
        if _ENV_ASSIGNMENT.match(segment[0]):
            return f"define variável de ambiente ({segment[0].split('=', 1)[0]})"
        for index, token in enumerate(segment):
            reason = _check_operator(token, segment[index + 1] if index + 1 < len(segment) else "")
            if reason:
                return reason
        program = segment[0]
        if "/" in program:
            return f"use o nome do programa sem caminho (`{program}`)"
        if program in _PYTHON:
            if len(segment) >= 3 and segment[1] == "-m" and segment[2] in _PYTHON_MODULES:
                return None
            return "python só é liberado como `python -m pytest` ou `python -m ruff`"
        if program not in self.allowed_programs:
            return f"`{program}` não está entre os comandos conhecidos"
        if program == "find" and _FIND_ACTIONS.intersection(segment):
            return "find com ação que executa, grava ou apaga"
        if _writes_or_runs(program, segment[1:]):
            return f"`{program}` com opção ou operando que grava arquivo ou executa programa"
        return None


def _check_operator(token: str, target: str) -> str | None:
    """Redirecionamento só para ``/dev/null`` ou outro descritor; operador desconhecido não passa."""
    if _FD_DUPLICATION.fullmatch(token):
        if _FD_TARGET.fullmatch(target) or (token.startswith(">") and target == "/dev/null"):
            return None
        return "redireciona para arquivo"
    if token in _REDIRECTS or re.fullmatch(r"\d*[<>]", token):
        if token.startswith(">") and target == "/dev/null":
            return None
        return "redireciona para arquivo"
    if token and set(token) <= _OPERATOR_CHARS:
        # Operadores colados (``|&``, ``;>``, ``&&>``, ``;;``) que o bash executa.
        return f"operador não reconhecido ({token})"
    return None


def _writes_or_runs(program: str, args: list[str]) -> bool:
    """Opções de programas "de leitura" que gravam arquivo ou executam outro programa.

    As opções longas do GNU aceitam abreviação: ``--outp`` é ``--output``.
    """
    short = "".join(arg[1:] for arg in args if len(arg) > 1 and arg[0] == "-" and arg[1] != "-")
    long = [arg for arg in args if arg.startswith("--")]
    if program == "sort":
        return "o" in short or any(arg.startswith(("--o", "--co")) for arg in long)
    if program == "tree":
        return "o" in short or "R" in short  # ``-R`` grava 00Tree.html
    if program == "file":
        return "C" in short or any(arg.startswith("--co") for arg in long)
    if program == "uniq":
        return _operand_count(args) > 1  # o segundo operando é o arquivo de saída
    return False


def _operand_count(args: list[str]) -> int:
    """Operandos, com ``-`` e tudo depois de ``--``; redirecionamentos contam (lado seguro)."""
    count, options_ended = 0, False
    for arg in args:
        if arg == "--" and not options_ended:
            options_ended = True
        elif options_ended or arg == "-" or not arg.startswith("-"):
            count += 1
    return count


def _hides_shell_syntax(command: str) -> bool:
    """Varredura ciente de aspas do que o ``shlex`` não vê como o bash vê.

    Recusa caractere de controle (o ``shlex`` trata ``\\r`` como espaço, o bash não),
    expansão e agrupamento fora de aspas (``$``, ``( )``, ``{ }``), expansão dentro de
    aspas duplas e palavra entre aspas ou escapada que vira operador para o ``_segments``
    (``find . ';' ls -delete``).
    """
    if any(char not in "\n\t" and unicodedata.category(char) == "Cc" for char in command):
        return True
    quote: str | None = None
    word: list[str] = []
    protected = False
    index = 0
    while index < len(command):
        char = command[index]
        if quote == "'":
            if char == "'":
                quote = None
            else:
                word.append(char)
        elif quote == '"':
            if char == '"':
                quote = None
            elif char == "\\":
                index += 1
                word.append(command[index : index + 1])
            elif char == "$" and _QUOTED_EXPANSION.match(command, index + 1):
                return True
            else:
                word.append(char)
        elif char in "$(){}":
            return True
        elif char == "\\":
            protected = True
            index += 1
            word.append(command[index : index + 1])
        elif char in "'\"":
            quote, protected = char, True
        elif char in " \t\n" or char in _OPERATOR_CHARS:
            if _is_disguised_operator(word, protected):
                return True
            word, protected = [], False
        else:
            word.append(char)
        index += 1
    return _is_disguised_operator(word, protected)


def _is_disguised_operator(word: list[str], protected: bool) -> bool:
    text = "".join(word)
    return protected and bool(text) and set(text) <= _OPERATOR_CHARS


def _tokenize(command: str) -> list[str]:
    """Tokens do comando, com operadores separados e quebras de linha como separador."""
    tokens: list[str] = []
    for line_index, line in enumerate(command.split("\n")):
        if line_index:
            tokens.append("\n")
        lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens.extend(lexer)
    return tokens


def _segments(tokens: list[str]) -> list[list[str]]:
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token in _SEPARATORS:
            segments.append([])
        else:
            segments[-1].append(token)
    # Um separador final (``cmd;``) não cria comando novo.
    if len(segments) > 1 and not segments[-1]:
        segments.pop()
    return segments
