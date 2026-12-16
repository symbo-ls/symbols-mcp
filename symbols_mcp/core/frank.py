"""frank-audit bridge: audit one source string, and the frankability fix loop.

Every rule lives in @symbo.ls/frank-audit (Node CLI, or FRANK_AUDIT_URL's HTTP
server). These functions run it and return its JSON as Python data.
"""

import json
import logging
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import httpx

from .project import _find_symbols_json

logger = logging.getLogger("symbols-mcp")

# ---------------------------------------------------------------------------
# frank-audit subprocess bridge
# ---------------------------------------------------------------------------
# All audit / fix / verify / prescription work delegates to the
# @symbo.ls/frank-audit Node CLI. Single source of truth for Symbols
# project audit rules across stdio (this server) and HTTPS (the Node
# proxy). When the CLI is unreachable, audit_component / audit_project
# return a structured error rather than silently downgrading to the old
# regex path.

FRANK_AUDIT_BIN = os.getenv("FRANK_AUDIT_BIN", "frank-audit")
FRANK_AUDIT_URL = os.getenv("FRANK_AUDIT_URL")  # optional HTTP fallback

def _run_frank_audit(*args, stdin_data=None, timeout=120):
    """Shell out to frank-audit CLI. Returns parsed JSON dict.

    On error, returns { "ok": False, "error": {...} } in the same envelope
    shape frank-audit emits — callers can treat success and failure
    uniformly.
    """
    cmd = [FRANK_AUDIT_BIN, *args]
    if "--json" not in args:
        cmd.append("--json")
    try:
        result = subprocess.run(
            cmd,
            input=stdin_data,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return {
            "schema": "frank-audit/1.0",
            "ok": False,
            "error": {
                "code": "E_FRANK_AUDIT_NOT_FOUND",
                "message": f"frank-audit CLI not found (looked for: {FRANK_AUDIT_BIN}). Install with: npm i -g @symbo.ls/frank-audit",
                "category": "user-error",
                "retryable": False,
            },
        }
    except subprocess.TimeoutExpired:
        return {
            "schema": "frank-audit/1.0",
            "ok": False,
            "error": {
                "code": "E_FRANK_AUDIT_TIMEOUT",
                "message": f"frank-audit timed out after {timeout}s",
                "category": "transient",
                "retryable": True,
            },
        }
    if result.returncode != 0 and not result.stdout:
        return {
            "schema": "frank-audit/1.0",
            "ok": False,
            "error": {
                "code": "E_FRANK_AUDIT_FAILED",
                "message": f"frank-audit exited {result.returncode}: {result.stderr[:500]}",
                "category": "permanent",
                "retryable": False,
            },
        }
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as e:
        return {
            "schema": "frank-audit/1.0",
            "ok": False,
            "error": {
                "code": "E_FRANK_AUDIT_BAD_OUTPUT",
                "message": f"frank-audit emitted invalid JSON: {e}",
                "category": "internal",
                "retryable": False,
                "details": {"stdout": result.stdout[:500], "stderr": result.stderr[:500]},
            },
        }


# ---------------------------------------------------------------------------
# audit_component — the one file, where it lives in the project
# ---------------------------------------------------------------------------
# audit_component writes the code into a throwaway project and runs
# frank-audit over it. Several rules depend on the file's folder (FA903 and
# FA009 apply to components/ and snippets/, FA801 to pages/, FA006 to a file
# outside every frank slot), so the code is written where the caller says it
# lives. Rules about the PROJECT (FA008: the folder's index.js re-exports it,
# FA010: context.js exists) cannot be answered by one file: their findings land
# on the throwaway project's other files and are dropped.
#
# frank's discovery slots — mirror of @symbo.ls/frank-audit
# src/core/constants.js FRANK_DIRS / FRANK_FILES. The HTTP /audit-content
# endpoint is told the slot itself; the CLI derives it from the path.
_FRANK_SLOT_DIRS = frozenset({
    "components", "snippets", "pages", "functions", "methods",
    "designSystem", "files", "assets",
})
_FRANK_ROOT_FILES = frozenset({
    "state.js", "dependencies.js", "sharedLibraries.js", "globalScope.js",
    "config.js", "envs.js", "lang.js", "cases.js", "index.js", "context.js",
    "app.js", "schema.js",
})
# The sections a lazy route group's folder carries (@symbo.ls/frank
# lazyGroups.js): `admin/components/X.js` ships as a component.
_LAZY_GROUP_SLOTS = frozenset({"components", "pages", "functions", "methods", "snippets"})
_FIRST_EXPORT_NAME = re.compile(
    r"^[ \t]*export\s+(?:const|let|var|class|(?:async\s+)?function\*?)\s+([A-Za-z_$][\w$]*)",
    re.M,
)


def _frank_slot(rel: str) -> str:
    """The frank slot of a project-relative path (frank-audit classifySlot)."""
    parts = rel.split("/")
    if len(parts) == 1:
        return parts[0][: -len(".js")] if parts[0] in _FRANK_ROOT_FILES else "orphan"
    return parts[0] if parts[0] in _FRANK_SLOT_DIRS else "orphan"


def _path_below_symbols_dir(path: str) -> str | None:
    """A path relative to the project's symbols folder, read from the
    project's own symbols.json (`dir`) when the path sits in a project on disk."""
    try:
        target = Path(path)
        if not target.is_absolute():
            target = Path.cwd() / target
        found = _find_symbols_json(target.parent)
        if not found:
            return None
        data = json.loads(found.read_text(encoding="utf-8"))
        symbols_dir = (found.parent / str(data.get("dir") or "./symbols")).resolve()
        return target.resolve().relative_to(symbols_dir).as_posix()
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def _inline_audit_path(code: str, file_path: str = "") -> tuple[str, str | None]:
    """Where audit_component writes the code inside its throwaway project.

    Returns (path relative to the symbols folder, note). The note says how a
    given `file_path` was read when it was not used as given; None otherwise.
    Without `file_path` the code is a component named after its first export.
    """
    match = _FIRST_EXPORT_NAME.search(code or "")
    name = match.group(1) if match else "Inline"
    default = f"components/{name}.js"
    raw = (file_path or "").strip().replace("\\", "/")
    if not raw:
        return default, None

    is_folder = raw.endswith("/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:/", raw):
        rel = _path_below_symbols_dir(raw)
        if rel is None:
            segments = [s for s in raw.split("/") if s]
            if "symbols" in segments[:-1]:
                last = len(segments) - 1 - segments[::-1].index("symbols")
                rel = "/".join(segments[last + 1:])
            else:
                slot_at = [i for i, s in enumerate(segments[:-1]) if s in _FRANK_SLOT_DIRS]
                rel = "/".join(segments[slot_at[-1]:]) if slot_at else segments[-1]
    else:
        rel = raw
        while rel.startswith("./"):
            rel = rel[2:]
        if rel.startswith("symbols/"):
            rel = rel[len("symbols/"):]

    rel = posixpath.normpath(rel) if rel else "."
    if rel in (".", "..") or rel.startswith("../") or rel.startswith("/") or "\x00" in rel:
        return default, (
            f"`file_path` {file_path!r} points outside the project; audited as `{default}`. "
            "Pass the path relative to the project's symbols folder, e.g. 'functions/listQuerySet.js'."
        )

    note = None
    parts = rel.split("/")
    if is_folder or (len(parts) == 1 and parts[0] in _FRANK_SLOT_DIRS):
        rel = f"{rel}/{name}.js"
        parts = rel.split("/")
    stem, ext = posixpath.splitext(parts[-1])
    if ext not in (".js", ".mjs"):
        if ext:
            note = f"frank discovers `.js` files only; `{parts[-1]}` was audited as `{stem}.js`."
        parts[-1] = f"{stem}.js"
        rel = "/".join(parts)
    if len(parts) > 2 and parts[0] not in _FRANK_SLOT_DIRS and parts[1] in _LAZY_GROUP_SLOTS:
        in_group = "/".join(parts[1:])
        note = (
            f"`{rel}` sits in the folder of a lazy route group; audited as `{in_group}` "
            "(a group's sections ship like the project's own). Whether the folder is a "
            "declared group is a project check: run `symbols-audit <symbols-dir>`."
        )
        rel = in_group
    return rel, note


def _findings_for_file(payload: dict, rel: str, root: str | None = None) -> dict:
    """The payload with only the findings about the audited file.

    Every other file of the throwaway project (its index.js, context.js,
    state.js) is scaffolding: a finding there is about the harness. A finding
    a rule could not attribute (`<rule>`: the rule threw) is kept.
    """
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return payload
    kept = []
    for f in payload.get("findings", []) or []:
        file = str(f.get("file") or "").replace("\\", "/")
        if root and os.path.isabs(file):
            try:
                file = Path(file).resolve().relative_to(Path(root).resolve()).as_posix()
            except ValueError:
                pass
        if file in (rel, "", "<rule>"):
            kept.append(f)
    return {**payload, "findings": kept}


def _audit_code(code: str, file_path: str = "") -> dict:
    """Run frank-audit over one source string, placed where it lives.

    Delegates to @symbo.ls/frank-audit (Node CLI) — single source of truth
    for Symbols audit rules. Falls back to an empty-result structure if
    frank-audit is unreachable, with a clear `unavailable` flag so callers
    can warn the user rather than silently passing.

    `file_path` (relative to the project's symbols folder; see
    `_inline_audit_path`) decides the file's folder and name. The result
    carries `file` (where it was audited) and `note` (how `file_path` was read).
    """
    import tempfile
    rel, note = _inline_audit_path(code, file_path)

    def _done(payload: dict, root: str | None = None) -> dict:
        kept = _findings_for_file(payload, rel, root)
        result = _convert_findings_to_legacy(kept)
        result["findings"] = list(kept.get("findings") or []) if isinstance(kept, dict) else []
        result["file"] = rel
        result["note"] = note
        return result

    # Preferred when FRANK_AUDIT_URL is set: the HTTP server's pure
    # /audit-content endpoint (no fs). Otherwise the fs CLI on a temp project.
    if FRANK_AUDIT_URL:
        try:
            r = httpx.post(
                f"{FRANK_AUDIT_URL}/audit-content",
                json={"code": code, "file": rel, "slot": _frank_slot(rel)},
                timeout=15,
            )
            r.raise_for_status()
            return _done(r.json())
        except Exception as e:  # pylint: disable=broad-except
            logger.warning("frank-audit HTTP audit-content failed: %s", e)
            # fall through to CLI

    with tempfile.TemporaryDirectory(prefix="frank-audit-") as tmp:
        target = Path(tmp) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(code, encoding="utf-8")
        if rel != "state.js":
            (Path(tmp) / "state.js").write_text("export default {}", encoding="utf-8")
        result = _run_frank_audit("audit", str(tmp))
        return _done(result, tmp)


STRUCTURAL_CHECKS = Path(__file__).resolve().parent.parent / "checks" / "structural.cjs"


def _structural_checks(code: str) -> list[dict] | None:
    """Shape checks for the STRICT rules a regex cannot see (Rules 19, 65, 66, 68).

    One implementation, `checks/structural.cjs`, serves this server and the
    Node one (bin/symbols-mcp.cjs). Returns warning entries, or None when
    `node` is not available.
    """
    node = shutil.which("node")
    if not node or not STRUCTURAL_CHECKS.exists():
        return None
    try:
        proc = subprocess.run(
            [node, str(STRUCTURAL_CHECKS)], input=code, capture_output=True,
            text=True, timeout=20,
        )
        found = json.loads(proc.stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return [
        {"line": f.get("line", 0), "severity": "warning", "message": f.get("message", "")}
        for f in found
    ]


def _add_structural_findings(result: dict, code: str) -> dict:
    found = _structural_checks(code)
    if found is None:
        result["structural_note"] = "Structural checks (Rules 19, 65, 66, 68) need `node`; they did not run."
        return result
    if not found:
        return result
    result["warnings"] = list(result.get("warnings", [])) + found
    total = len(result.get("violations", [])) + len(result["warnings"])
    result["score"] = max(1, 10 - total)
    if not result.get("unavailable"):
        result["summary"] = (
            f"{len(result.get('violations', []))} errors, {len(result['warnings'])} warnings "
            f"— compliance score: {result['score']}/10"
        )
    return result


def _convert_findings_to_legacy(payload: dict) -> dict:
    """Convert frank-audit JSON payload to the legacy {violations,warnings,score}
    shape audit_component callers expect."""
    if payload.get("ok") is False:
        err = payload.get("error", {})
        return {
            "passed": False,
            "score": 0,
            "violations": [{
                "line": 0,
                "severity": "error",
                "message": f"[frank-audit unavailable: {err.get('code', 'unknown')}] {err.get('message', '')}",
            }],
            "warnings": [],
            "summary": f"frank-audit unavailable: {err.get('code', 'unknown')}",
            "unavailable": True,
        }
    findings = payload.get("findings", [])
    violations = []
    warnings = []
    for f in findings:
        sev = f.get("severity")
        entry = {
            "line": f.get("line", 0),
            "severity": "error" if sev == "critical" else "warning",
            "message": f"[{f.get('ruleId')}] {f.get('message')}",
        }
        if sev == "critical":
            violations.append(entry)
        else:
            warnings.append(entry)
    total_issues = len(violations) + len(warnings)
    score = max(1, 10 - total_issues)
    return {
        "passed": len(violations) == 0,
        "score": score,
        "violations": violations,
        "warnings": warnings,
        "summary": f"{len(violations)} errors, {len(warnings)} warnings — compliance score: {score}/10",
    }


def audit(code: str, file_path: str = "") -> dict:
    """Audit one DOMQL source string where it lives in a project.

    `file_path` is relative to the symbols folder ('functions/x.js',
    'pages/main.js'); empty → a component named after its first export.
    Returns passed, score, summary, violations and warnings ({line, severity,
    message}), findings (frank-audit's own entries: ruleId, severity, file,
    line, message, ...), file (where it was audited), note, and `unavailable`
    when frank-audit could not run. Structural shape checks (Rules 19, 65, 66,
    68) are added to warnings; `structural_note` says when node was missing.
    """
    return _add_structural_findings(_audit_code(code, file_path), code)


def audit_project(symbols_dir: str) -> dict:
    """frank-audit over a whole symbols/ folder: {schema, findings: [{ruleId, severity, file, line, message, ...}], ...}."""
    return _run_frank_audit("audit", symbols_dir)


def safe_fix(symbols_dir: str, aggressive: bool = False) -> dict:
    """Apply frank-audit's mechanical fixes (aggressive: medium-confidence ones too), with verify-or-rollback."""
    return _run_frank_audit("fix", symbols_dir, *(["--aggressive"] if aggressive else []))


def prescribe(symbols_dir: str) -> dict:
    """frank-audit prescriptions for findings no safe fix covers, each with proposedOps."""
    return _run_frank_audit("prescriptions", symbols_dir)


def apply_edit_ops(symbols_dir: str, ops: list | dict) -> dict:
    """Apply edit ops (a list, or {"ops": [...]}) with snapshot, verify and rollback on regression."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmp:
        json.dump(ops, tmp)
        ops_path = tmp.name
    try:
        return _run_frank_audit("apply-edits", symbols_dir, "--ops", ops_path)
    finally:
        try:
            os.unlink(ops_path)
        except OSError:
            pass


def verify(symbols_dir: str) -> dict:
    """What a push ships: frank.toJSON as `smbls push` runs it, then the residual unresolved names."""
    return _run_frank_audit("verify", symbols_dir)


def rollback(symbols_dir: str, op_id: str) -> dict:
    """Restore the files an apply-edits op changed to their state before it."""
    return _run_frank_audit("rollback", op_id, symbols_dir)


def snapshots(symbols_dir: str) -> dict:
    """The snapshotted opIds of a project, newest first."""
    return _run_frank_audit("snapshots", symbols_dir)


def log(symbols_dir: str, limit: int = 50) -> dict:
    """The newest `limit` entries of the project's frank-audit log."""
    return _run_frank_audit("log", "--limit", str(limit), symbols_dir)


def explain_rule(rule_id: str) -> dict:
    """Documentation of one frank-audit rule ('FA301')."""
    return _run_frank_audit("explain", rule_id)
