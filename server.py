"""Local File CRUD and workspace MCP server over stdio."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP
else:
    try:
        from mcp.server.fastmcp import FastMCP
    except ModuleNotFoundError as exc:
        if exc.name != "mcp.server.fastmcp":
            raise
        from mcp.server.mcpserver import MCPServer as FastMCP

from mcp_local_tools import (
    browse_files,
    create_file,
    delete_file,
    find_local_files,
    git_diff,
    list_allowed_directories,
    read_file,
    typecheck as typecheck_tool,
    update_file,
    workspace,
)
from mcp_local_tools.filesystem import make_file_access

_ALIAS_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")


def build_server(
    roots: dict[str, Path],
    typecheck: tuple[Path, tuple[str, ...]] | None = None,
    spotlight: bool = False,
    commands=None,
) -> FastMCP:
    """Wire the MCP tools to one shared set of filesystem access checks."""
    server = FastMCP("Local File CRUD")
    target, regular_file, file_bytes, write_new = make_file_access(roots)
    create_file.register(server, target, file_bytes, write_new)
    read = read_file.register(server, target, regular_file)
    update = update_file.register(server, target, regular_file, file_bytes, write_new)
    delete_file.register(server, target, regular_file)
    list_allowed_directories.register(server, roots)
    browse_files.register(server, target, read)
    git_diff.register(server, roots, read)
    workspace.register(server, roots, target, read, update, commands or {})
    if spotlight:
        find_local_files.register(server)
    if typecheck is not None:
        typecheck_tool.register(server, typecheck)
    return server


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Existing directory to share")
    parser.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="ALIAS=FOLDER",
        help="Share another existing folder under a distinct alias. Repeat as needed.",
    )
    parser.add_argument(
        "--typecheck-root",
        default="default",
        metavar="ALIAS",
        help="Run the type checker from this shared folder.",
    )
    parser.add_argument(
        "--typecheck-executable",
        type=Path,
        metavar="ABSOLUTE_PATH",
        help="Enable the typecheck tool with this fixed executable.",
    )
    parser.add_argument(
        "--typecheck-arg",
        action="append",
        default=[],
        metavar="ARG",
        help="Append one fixed argument. Use --typecheck-arg=-m for flags.",
    )
    parser.add_argument(
        "--spotlight",
        action="store_true",
        help="Enable Mac-wide Spotlight name discovery. File access still uses shared roots.",
    )
    parser.add_argument(
        "--commands",
        type=Path,
        help="Local JSON file mapping task names to fixed argument arrays.",
    )
    return parser


def _resolve_shared_directory(path: Path) -> Path:
    # Keep Windows path entries unexpanded via resolve() so reparse-point checks stay visible.
    expanded = path.expanduser()
    resolved = expanded.absolute() if os.name == "nt" else expanded.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError(f"Not a directory: {resolved}")
    return resolved


def _parse_roots(default_root: Path, allow_entries: list[str]) -> dict[str, Path]:
    roots = {"default": _resolve_shared_directory(default_root)}
    for entry in allow_entries:
        alias, separator, directory = entry.partition("=")
        if not separator or not directory or not _ALIAS_PATTERN.fullmatch(alias) or alias in roots:
            raise ValueError(f"Expected a unique ALIAS=FOLDER, got: {entry}")
        roots[alias] = _resolve_shared_directory(Path(directory))
    return roots


def _parse_typecheck(
    args: argparse.Namespace,
    roots: dict[str, Path],
) -> tuple[Path, tuple[str, ...]] | None:
    if not args.typecheck_executable:
        if args.typecheck_arg or args.typecheck_root != "default":
            raise ValueError("Type-check options require --typecheck-executable.")
        return None
    executable = args.typecheck_executable.expanduser()
    if not executable.is_absolute() or not executable.is_file():
        raise ValueError("The type-check executable must be an existing absolute file path.")
    if os.name == "nt" and executable.suffix.lower() != ".exe":
        raise ValueError("Select a Windows .exe, such as a Python or Node interpreter.")
    if args.typecheck_root not in roots:
        raise ValueError("Unknown type-check root alias.")
    return roots[args.typecheck_root], (str(executable), *args.typecheck_arg)


def _is_valid_command_argv(argv: object) -> bool:
    if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv):
        return False
    executable = Path(argv[0])
    return executable.is_absolute() and executable.is_file()


def _load_commands(commands_path: Path | None, roots: dict[str, Path]) -> dict[str, list[str]]:
    if not commands_path:
        return {}
    config = commands_path.expanduser().resolve(strict=True)
    if any(config.is_relative_to(root.resolve()) for root in roots.values()):
        raise ValueError("Store the command configuration outside writable roots.")
    commands = json.loads(config.read_text(encoding="utf-8"))
    if not isinstance(commands, dict) or not all(_is_valid_command_argv(v) for v in commands.values()):
        raise ValueError("Each command needs an absolute executable path and fixed arguments.")
    return commands


def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()
    if args.spotlight and (sys.platform != "darwin" or not os.access("/usr/bin/mdfind", os.X_OK)):
        parser.error("--spotlight requires macOS with /usr/bin/mdfind.")
    if os.name not in {"posix", "nt"}:
        parser.error("This server requires Windows, macOS, or Linux.")

    try:
        roots = _parse_roots(args.root, args.allow)
        typecheck = _parse_typecheck(args, roots)
        commands = _load_commands(args.commands, roots)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    build_server(roots, typecheck, spotlight=args.spotlight, commands=commands).run(transport="stdio")


if __name__ == "__main__":
    main()
