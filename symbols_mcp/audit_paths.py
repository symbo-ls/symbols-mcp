"""Where the frankability (audit / fix / edit) tools may read and write.

Every folder or file path given to those tools — `symbols_dir`, and the
`file` / `from` / `to` / `dir` paths inside edit ops — must resolve, with
symlinks followed (realpath), inside an allowed root:

- the nearest folder at or above it that holds `symbols.json` (a Symbols
  project), or
- the folder this server was started in, unless that folder is the
  filesystem root or the home folder (those would allow everything).

Anything else is refused with a clear message before frank-audit runs. Op
paths must stay inside the same root as `symbols_dir`. An op id is a name,
never a path.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

OP_PATH_FIELDS = ("file", "from", "to", "dir")
_OP_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
REFUSED_CODE = "E_PATH_REFUSED"


class PathRefused(ValueError):
    """A path outside the allowed roots; `str(e)` is the answer to give."""


def _refusal(value, what: str) -> PathRefused:
    return PathRefused(
        f"Refused: the {what} {value!r} is outside the folders the audit tools may use. "
        "They work only inside a Symbols project (a folder that holds symbols.json, or "
        "below it) or below the folder this server was started in. Pass a path inside "
        "the project."
    )


def _real(value: str) -> Path:
    path = Path(os.path.expanduser(value))
    if not path.is_absolute():
        path = Path.cwd() / path  # frank-audit reads a relative path from the same cwd
    return path.resolve(strict=False)


def _is_inside(real: Path, root: Path) -> bool:
    return real == root or root in real.parents


def _start_root(start_dir) -> Path | None:
    if start_dir is None:
        return None
    start = Path(start_dir).resolve()
    if start == Path(start.anchor) or start == Path.home().resolve():
        return None
    return start


def _usable(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\x00" not in value


def allowed_root(symbols_dir, start_dir) -> Path:
    """The root `symbols_dir` lies in, or PathRefused."""
    if not _usable(symbols_dir):
        raise _refusal(symbols_dir, "folder")
    real = _real(symbols_dir)
    for folder in (real, *real.parents):
        if (folder / "symbols.json").is_file():
            return folder
    start = _start_root(start_dir)
    if start is not None and _is_inside(real, start):
        return start
    raise _refusal(symbols_dir, "folder")


def start_root(symbols_dir, start_dir) -> Path:
    """The start folder, when `symbols_dir` lies below it (realpath); else PathRefused.

    For the tools that run the project's own code (frank-audit `fix`,
    `verify`, `apply-edits` bundle the project and load it): a folder that
    holds symbols.json is not enough, the folder must be below the folder this
    server was started in. A start folder that is the filesystem root or the
    home folder allows none.
    """
    start = _start_root(start_dir)
    if _usable(symbols_dir) and start is not None and _is_inside(_real(symbols_dir), start):
        return start
    raise PathRefused(
        f"Refused: the folder {symbols_dir!r} is not below the folder this server was "
        "started in. fix, verify and apply-edits run the project's own code, so they "
        "work only there; start the server from a project you trust. The read-only "
        "audit tools take any folder inside a Symbols project (one that holds symbols.json)."
    )


def check_ops(ops, root: Path) -> None:
    """PathRefused when any op path resolves outside `root`."""
    items = ops.get("ops") if isinstance(ops, dict) else ops
    if not isinstance(items, list):
        return  # frank-audit refuses a malformed batch itself
    for op in items:
        if not isinstance(op, dict):
            continue
        for field in OP_PATH_FIELDS:
            if field not in op or op[field] is None:
                continue
            value = op[field]
            if not _usable(value) or not _is_inside(_real(value), root):
                raise _refusal(value, f"op `{field}` path")


def check_op_id(op_id) -> None:
    """PathRefused unless `op_id` is a plain name (no folder, no `..`)."""
    if not isinstance(op_id, str) or not _OP_ID.match(op_id) or ".." in op_id:
        raise _refusal(op_id, "op id")


def refusal_payload(error: PathRefused) -> dict:
    """The frank-audit/1.0 error envelope the audit tools already answer with."""
    return {
        "schema": "frank-audit/1.0",
        "ok": False,
        "error": {
            "code": REFUSED_CODE,
            "message": str(error),
            "category": "user-error",
            "retryable": False,
        },
    }
