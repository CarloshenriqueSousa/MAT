"""Host-side secure text editor tool.

Enforces:
- Path traversal prevention (rejects '..' or symlinks escaping worktree)
- No access to ``.git`` metadata (D70)
- Exact single-occurrence requirement for str_replace
- View with line numbers
- Insert and create operations, keeping the file's line ending (D70)
- Optional read-only mode, used by the Corretor (D12/D70)
"""

from __future__ import annotations

from pathlib import Path


class PathSecurityError(ValueError):
    """Raised when a path attempts to escape the worktree."""


def _is_git_metadata(part: str) -> bool:
    # O Windows ignora ``.``/espaço finais e ``:stream``; ``.resolve()`` só normaliza o que existe.
    return part.split(":")[0].rstrip(". ").lower() == ".git"


def _line_ending(content: str) -> str:
    """Fim de linha dominante do arquivo (``\\n`` no empate ou sem quebra)."""
    crlf = content.count("\r\n")
    return "\r\n" if crlf > content.count("\n") - crlf else "\n"


def _with_line_ending(text: str, eol: str) -> str:
    return text.replace("\r\n", "\n").replace("\n", eol) if eol == "\r\n" else text


def _read(file_path: Path) -> str:
    # ``Path.read_text(newline=...)`` só existe no Python 3.13; os bytes mantêm o ``\r\n``.
    return file_path.read_bytes().decode("utf-8")


def _write(file_path: Path, text: str) -> None:
    file_path.write_text(text, encoding="utf-8", newline="")


class TextEditorHandler:
    def __init__(self, worktree_root: Path, *, allow_write: bool = True) -> None:
        self.worktree_root = worktree_root.resolve()
        self.allow_write = allow_write

    def _require_write(self) -> None:
        if not self.allow_write:
            raise PermissionError("o editor está em modo somente leitura para este agente")

    def _resolve_safe_path(self, rel_path: str) -> Path:
        """Resolve path and ensure it is strictly within worktree_root."""
        raw_path = Path(rel_path)
        if raw_path.is_absolute() or rel_path.startswith(("/", "\\")):
            raise PathSecurityError(
                f"Violação de segurança: caminhos absolutos não são permitidos: '{rel_path}'."
            )

        target = (self.worktree_root / raw_path).resolve()

        try:
            relative = target.relative_to(self.worktree_root)
        except ValueError as exc:
            raise PathSecurityError(
                f"Violação de segurança: o caminho '{rel_path}' escapa do worktree."
            ) from exc
        if any(_is_git_metadata(part) for part in relative.parts):
            raise PathSecurityError(
                "o metadado .git do worktree não pode ser lido nem alterado pelo agente"
            )

        return target

    def view(self, path: str, view_range: list[int] | None = None) -> str:
        """View file content, optionally within line range [start, end] (1-indexed)."""
        file_path = self._resolve_safe_path(path)
        if not file_path.exists():
            return f"Erro: o arquivo '{path}' não existe."
        if not file_path.is_file():
            return f"Erro: '{path}' é um diretório, não um arquivo."

        lines = file_path.read_bytes().decode("utf-8", errors="replace").splitlines()

        if view_range and len(view_range) == 2:
            start, end = view_range
            start = max(1, start)
            end = min(len(lines), end)
            selected = lines[start - 1 : end]
            start_num = start
        else:
            selected = lines
            start_num = 1

        numbered = [f"{start_num + i:5d}: {line}" for i, line in enumerate(selected)]
        return "\n".join(numbered) if numbered else "(arquivo vazio)"

    def create(self, path: str, file_text: str) -> str:
        """Create a new file with text."""
        self._require_write()
        file_path = self._resolve_safe_path(path)
        if file_path.exists():
            return f"Erro: o arquivo '{path}' já existe. Use str_replace para editá-lo."

        file_path.parent.mkdir(parents=True, exist_ok=True)
        _write(file_path, file_text)
        return f"Arquivo '{path}' criado com sucesso ({len(file_text)} caracteres)."

    def str_replace(self, path: str, old_str: str, new_str: str) -> str:
        """Replace old_str with new_str. old_str must appear EXACTLY once."""
        self._require_write()
        file_path = self._resolve_safe_path(path)
        if not file_path.exists():
            return f"Erro: o arquivo '{path}' não existe."

        content = _read(file_path)
        # O ``view`` mostra as linhas sem ``\r``: o agente manda ``\n`` mesmo num arquivo CRLF.
        eol = _line_ending(content)
        old_str, new_str = _with_line_ending(old_str, eol), _with_line_ending(new_str, eol)
        occurrences = content.count(old_str)

        if occurrences == 0:
            return f"Erro: 'old_str' não foi encontrado no arquivo '{path}'."
        if occurrences > 1:
            return (
                f"Erro: 'old_str' aparece {occurrences} vezes no arquivo '{path}'. "
                "Forneça mais contexto de linhas ao redor para torná-lo único."
            )

        _write(file_path, content.replace(old_str, new_str, 1))
        return f"Arquivo '{path}' atualizado com sucesso."

    def insert(self, path: str, insert_line: int, new_str: str) -> str:
        """Insert new_str after insert_line (0-indexed or 1-indexed; 0 = top of file)."""
        self._require_write()
        file_path = self._resolve_safe_path(path)
        if not file_path.exists():
            return f"Erro: o arquivo '{path}' não existe."

        content = _read(file_path)
        eol = _line_ending(content)
        lines = content.splitlines(keepends=True)
        idx = max(0, min(insert_line, len(lines)))

        insert_content = _with_line_ending(new_str, eol)
        if not insert_content.endswith("\n"):
            insert_content += eol
        lines.insert(idx, insert_content)

        _write(file_path, "".join(lines))
        return f"Texto inserido na linha {idx} do arquivo '{path}' com sucesso."

    def execute(self, command: str, **kwargs) -> str:
        """Dispatch command."""
        path = kwargs.get("path", "")
        if not path:
            return "Erro: parâmetro 'path' é obrigatório."

        try:
            if command == "view":
                return self.view(path, kwargs.get("view_range"))
            elif command == "create":
                return self.create(path, kwargs.get("file_text", ""))
            elif command == "str_replace":
                old_str = kwargs.get("old_str", "")
                new_str = kwargs.get("new_str", "")
                if not old_str:
                    return "Erro: 'old_str' é obrigatório para str_replace."
                return self.str_replace(path, old_str, new_str)
            elif command == "insert":
                insert_line = kwargs.get("insert_line", 0)
                new_str = kwargs.get("new_str", "")
                return self.insert(path, insert_line, new_str)
            else:
                return f"Erro: comando desconhecido '{command}'."
        except PathSecurityError as e:
            return str(e)
        except (OSError, ValueError, TypeError) as e:
            return f"Erro ao executar '{command}' em '{path}': {e}"
