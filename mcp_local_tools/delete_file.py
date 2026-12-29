"""Permanently delete one regular file at a relative path."""

import os

from mcp.types import ToolAnnotations


def register(server, target, regular_file):
    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False
        )
    )
    def delete_file(path: str, root: str = "default") -> str:
        """Permanently delete one regular file at a relative path."""
        with target(path, root) as (parent_fd, name):
            regular_file(os.stat(name, dir_fd=parent_fd, follow_symlinks=False))
            os.unlink(name, dir_fd=parent_fd)
        return f"Deleted {path}"
