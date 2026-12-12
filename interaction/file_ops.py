"""Safe file operations.

* Every path must resolve (``..`` and symlinks followed) inside ``allowed_directories``, which is
  empty by default, so nothing is allowed until you configure it.
* There is deliberately NO delete operation. ``move_path`` never overwrites an existing file or
  folder. Executables, installers and scripts cannot be opened.
* The same checks run in the validator (to deny early) and again here, right before acting.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from adapters.base import DesktopBackend
from core.errors import ActionError, PermissionDeniedError
from security.permissions import PermissionPolicy

MAX_LISTING = 200


class FileOps:
    """List, create, move and open files inside the allowed directories only."""

    def __init__(self, policy: PermissionPolicy, backend: DesktopBackend) -> None:
        self._policy = policy
        self._backend = backend

    def resolve_allowed(self, raw: str) -> Path:
        """Return the fully resolved path, or raise if it is outside the allowed directories."""
        path = Path(raw).expanduser().resolve(strict=False)
        if not self._policy.allowed_directories:
            raise PermissionDeniedError(
                "No allowed directories are configured, so file actions are disabled "
                "(set OPERATOR_ALLOWED_DIRECTORIES, e.g. ~/operator-workspace)")
        if not self._policy.is_path_allowed(path):
            raise PermissionDeniedError(f"{str(path)!r} is outside the allowed directories")
        return path

    def list_dir(self, raw: str) -> dict[str, Any]:
        path = self.resolve_allowed(raw)
        if not path.is_dir():
            raise ActionError(f"{str(path)!r} is not a folder")
        entries, truncated = [], False
        for i, child in enumerate(sorted(path.iterdir(), key=lambda c: c.name.lower())):
            if i >= MAX_LISTING:
                truncated = True
                break
            try:
                info = child.lstat()
            except OSError:
                continue
            kind = "folder" if child.is_dir() and not child.is_symlink() else ("link" if child.is_symlink() else "file")
            entries.append({"name": child.name, "type": kind, "size": info.st_size if kind == "file" else None})
        text = "\n".join(f"{e['type']:6} {e['name']}" + (f" ({e['size']} bytes)" if e["size"] is not None else "")
                         for e in entries) or "(empty folder)"
        return {"path": str(path), "entries": entries, "count": len(entries), "truncated": truncated,
                "text": text + ("\n... more entries not shown" if truncated else "")}

    def make_folder(self, raw: str) -> dict[str, Any]:
        path = self.resolve_allowed(raw)
        if path.exists() and not path.is_dir():
            raise ActionError(f"{str(path)!r} exists and is not a folder")
        existed = path.is_dir()
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ActionError(f"Could not create the folder: {exc.strerror or exc}") from None
        return {"path": str(path), "created": not existed}

    def move_path(self, raw_src: str, raw_dst: str) -> dict[str, Any]:
        src, dst = self.resolve_allowed(raw_src), self.resolve_allowed(raw_dst)
        if not os.path.lexists(src):
            raise ActionError(f"{str(src)!r} does not exist")
        if os.path.lexists(dst):
            raise ActionError(f"{str(dst)!r} already exists; refusing to overwrite it")
        if src.is_dir() and (dst == src or src in dst.parents):
            raise ActionError("Cannot move a folder into itself")
        if not dst.parent.is_dir():
            raise ActionError(f"The destination folder {str(dst.parent)!r} does not exist; create it first")
        try:
            shutil.move(str(src), str(dst))
        except OSError as exc:
            raise ActionError(f"Could not move: {exc.strerror or exc}") from None
        return {"from": str(src), "to": str(dst)}

    def open_path(self, raw: str) -> dict[str, Any]:
        path = self.resolve_allowed(raw)
        if self._policy.is_executable_path(path):
            raise PermissionDeniedError("Applications, installers and scripts cannot be opened; use open_app for applications")
        if not path.exists():
            raise ActionError(f"{str(path)!r} does not exist")
        self._backend.open_path(str(path))
        return {"path": str(path)}
