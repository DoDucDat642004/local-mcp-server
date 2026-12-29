"""Resolve authorized paths and provide shared filesystem helpers."""

import os
import stat
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import RLock

from .limits import MAX_BYTES

_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"{kind}{digit}" for kind in ("COM", "LPT") for digit in "123456789¹²³"}
)


@contextmanager
def pin_windows_path(path: Path, *, directory: bool):
    if sys.platform != "win32":
        raise OSError("Windows file handles require Windows.")
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_handle = kernel.CreateFileW
    open_handle.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    open_handle.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL

    # Open the entry with OPEN_REPARSE_POINT so symlinks/junctions are inspected rather than followed.
    flags = 0x02000000 | 0x00200000  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
    share = 0x1 | (0x2 if directory else 0)
    handle = open_handle(str(path), 0x80, share, None, 3, flags, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = path.lstat()
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Windows reparse points are not supported.")
        if directory and not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(path)
        if not directory and not stat.S_ISREG(info.st_mode):
            raise ValueError("Expected a regular file.")
        yield
    finally:
        close_handle(handle)


def _split_relative_parts(path: str) -> list[str]:
    parts = path.split("/")
    if "\\" in path or ":" in path or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Use a relative path within the shared directory.")
    return parts


def _is_invalid_windows_part(part: str) -> bool:
    stem = part.split(".", 1)[0].rstrip(" ").upper()
    if part.endswith((" ", ".")) or stem in _WINDOWS_RESERVED_NAMES:
        return True
    return any(char in '<>"|?*' or ord(char) < 32 for char in part)


@contextmanager
def _pin_windows_target(shared_path: Path, parts: list[str], lock: RLock):
    if any(_is_invalid_windows_part(part) for part in parts):
        raise ValueError("Use ordinary Windows file and directory names.")
    with lock, ExitStack() as stack:
        for parent in reversed(shared_path.parents):
            stack.enter_context(pin_windows_path(parent, directory=True))
        stack.enter_context(pin_windows_path(shared_path, directory=True))
        parent = shared_path
        for part in parts[:-1]:
            parent = parent / part
            stack.enter_context(pin_windows_path(parent, directory=True))
        yield None, parent / parts[-1]


@contextmanager
def _open_posix_target(root_fd: int, parts: list[str], directory_flags: int, lock: RLock):
    # Traverse component-by-component with dir_fd + O_NOFOLLOW to prevent TOCTOU symlink escapes.
    with lock:
        parent_fd = os.dup(root_fd)
        try:
            for part in parts[:-1]:
                next_fd = os.open(part, directory_flags, dir_fd=parent_fd)
                os.close(parent_fd)
                parent_fd = next_fd
            yield parent_fd, parts[-1]
        finally:
            os.close(parent_fd)


def make_file_access(roots: dict[str, Path]):
    windows = os.name == "nt"
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    binary_mode = getattr(os, "O_BINARY", 0)
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | no_follow
    root_fds = {} if windows else {
        alias: os.open(path, directory_flags) for alias, path in roots.items()
    }
    lock = RLock()

    @contextmanager
    def target(path: str, root: str):
        if root not in roots:
            raise ValueError("Unknown shared root. Call list_allowed_directories.")
        parts = _split_relative_parts(path)
        if windows:
            with _pin_windows_target(roots[root], parts, lock) as resolved:
                yield resolved
            return
        with _open_posix_target(root_fds[root], parts, directory_flags, lock) as resolved:
            yield resolved

    def regular_file(info: os.stat_result) -> None:
        if sys.platform == "win32" and windows and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Windows reparse points are not supported.")
        # Reject st_nlink != 1 so hard links pointing outside the shared root cannot be read or mutated.
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Expected a regular file without extra hard links.")

    def file_bytes(content: str) -> bytes:
        data = content.encode("utf-8")
        if len(data) > MAX_BYTES:
            raise ValueError("File exceeds the 2 MiB text limit.")
        return data

    def write_new(parent_fd: int | None, name: str | Path, data: bytes, mode: int = 0o600) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow | binary_mode
        fd = os.open(name, flags, 0o600, dir_fd=parent_fd)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(data)
                if not windows:
                    os.fchmod(file.fileno(), mode)
        except BaseException:
            os.unlink(name, dir_fd=parent_fd)
            raise

    return target, regular_file, file_bytes, write_new
