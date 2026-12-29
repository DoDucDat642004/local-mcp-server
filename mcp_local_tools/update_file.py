"""Replace the content of an existing UTF-8 text file at a relative path."""

import os
from uuid import uuid4

from mcp.types import ToolAnnotations


def register(server, target, regular_file, file_bytes, write_new):
    windows = os.name == "nt"

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
    def update_file(path: str, content: str, root: str = "default") -> str:
        """Replace the content of an existing UTF-8 text file at a relative path."""
        data = file_bytes(content)
        with target(path, root) as (parent_fd, name):
            info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            regular_file(info)
            temp_name = f".mcp-update-{uuid4().hex}"
            if windows:
                temp_name = name.with_name(temp_name)
            write_new(parent_fd, temp_name, data, info.st_mode & 0o777)
            try:
                # Stage in the pinned parent directory so os.replace swaps atomically on the same filesystem.
                os.replace(temp_name, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            except BaseException:
                os.unlink(temp_name, dir_fd=parent_fd)
                raise
        return f"Updated {path}"

    return update_file
