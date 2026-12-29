"""Create a UTF-8 text file at a relative path. Fail if it already exists."""

from mcp.types import ToolAnnotations


def register(server, target, file_bytes, write_new):
    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
    def create_file(path: str, content: str, root: str = "default") -> str:
        """Create a UTF-8 text file at a relative path. Fail if it already exists."""
        data = file_bytes(content)
        with target(path, root) as (parent_fd, name):
            write_new(parent_fd, name, data)
        return f"Created {path}"
