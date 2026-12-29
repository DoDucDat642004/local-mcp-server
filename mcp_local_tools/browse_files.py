"""List shared directories and search UTF-8 text."""

import os
from contextlib import contextmanager

from mcp.types import ToolAnnotations

from .limits import MAX_BYTES

_IGNORED_DIRS = frozenset({"node_modules", "vendor", "dist", "build", "__pycache__", "venv"})
_MAX_DIRECTORY_ITEMS = 200
_MAX_VISITED_ENTRIES = 2000
_MAX_MATCHES = 100


@contextmanager
def _open_directory_entries(target, windows: bool, path: str, root: str):
    # Append a dummy final leaf so target() opens and pins the requested directory handle.
    marker = ".mcp-directory" if path == "." else f"{path}/.mcp-directory"
    with target(marker, root) as (parent_fd, name):
        source = name.parent if windows else parent_fd
        with os.scandir(source) as entries:
            yield entries


def _partition_directory(
    entries,
    folder: str,
    pending: list[str],
    visited: int,
) -> tuple[list[str], int, bool]:
    files: list[str] = []
    for entry in entries:
        visited += 1
        if visited > _MAX_VISITED_ENTRIES:
            return files, visited, True
        if entry.name.startswith(".") or entry.name in _IGNORED_DIRS:
            continue
        relative = entry.name if folder == "." else f"{folder}/{entry.name}"
        if entry.is_dir(follow_symlinks=False):
            pending.append(relative)
        elif entry.is_file(follow_symlinks=False):
            files.append(relative)
    return files, visited, False


def _scan_file_for_query(
    content: str,
    relative: str,
    needle: str,
    case_sensitive: bool,
    matches: list[str],
) -> bool:
    for number, line in enumerate(content.splitlines(), start=1):
        haystack = line if case_sensitive else line.casefold()
        if needle in haystack:
            matches.append(f"{relative}:{number}: {line[:300]}")
            if len(matches) == _MAX_MATCHES:
                return True
    return False


def _execute_text_search(
    target,
    read_file,
    windows: bool,
    query: str,
    path: str,
    root: str,
    case_sensitive: bool,
) -> dict[str, list[str] | bool]:
    if not query or len(query) > 1024 or "\n" in query or "\r" in query:
        raise ValueError("Enter a single-line query of 1 to 1024 characters.")
    needle = query if case_sensitive else query.casefold()
    pending = [path]
    matches: list[str] = []
    visited = 0
    bytes_scanned = 0

    while pending:
        folder = pending.pop()
        with _open_directory_entries(target, windows, folder, root) as entries:
            files, visited, limit_hit = _partition_directory(entries, folder, pending, visited)
        if limit_hit:
            return {"matches": matches, "truncated": True}

        for relative in files:
            try:
                content = read_file(relative, root)
            except (OSError, ValueError):
                # Skip binary, oversized, or non-regular files rejected by read_file.
                continue
            bytes_scanned += len(content.encode("utf-8"))
            if bytes_scanned > 16 * MAX_BYTES:
                return {"matches": matches, "truncated": True}
            if _scan_file_for_query(content, relative, needle, case_sensitive, matches):
                return {"matches": matches, "truncated": True}

    return {"matches": matches, "truncated": False}


def register(server, target, read_file):
    windows = os.name == "nt"

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def list_directory(path: str = ".", root: str = "default") -> dict[str, list[str] | bool]:
        """List one shared directory. Use '.' for the root. Return up to 200 entries."""
        items: list[str] = []
        truncated = False
        with _open_directory_entries(target, windows, path, root) as entries:
            for index, entry in enumerate(entries, start=1):
                if index > _MAX_VISITED_ENTRIES:
                    truncated = True
                    break
                kind = "dir" if entry.is_dir(follow_symlinks=False) else "entry"
                items.append(f"[{kind}] {entry.name}")
        items.sort()
        if len(items) > _MAX_DIRECTORY_ITEMS:
            return {"entries": items[:_MAX_DIRECTORY_ITEMS], "truncated": True}
        return {"entries": items, "truncated": truncated}

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def search_text(
        query: str, path: str = ".", root: str = "default", case_sensitive: bool = True
    ) -> dict[str, list[str] | bool]:
        """Find literal text in UTF-8 files. Skip hidden entries and common build directories."""
        return _execute_text_search(target, read_file, windows, query, path, root, case_sensitive)
