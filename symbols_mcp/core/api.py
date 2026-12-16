"""Symbols platform API: projects, saves, publish and environment pushes.

The public functions take `token` or `api_key`; with neither they use the
token `smbls login` cached (SYMBOLS_TOKEN, else ~/.smblsrc). They return the
API's `data` and raise SymbolsAPIError on a failed call.
"""

import json
import os
from pathlib import Path

import httpx

from ._version import PACKAGE_VERSION
from .convert import _build_changes_and_schema
from .project import _find_symbols_json, cached_token

# ---------------------------------------------------------------------------
# API helpers
# ---------------------------------------------------------------------------

API_BASE = os.getenv("SYMBOLS_API_URL", "https://api.symbols.app")

_AUTH_HELP = """To authenticate, provide one of:
- **token**: JWT from `smbls login` (stored in ~/.smblsrc) or env var SYMBOLS_TOKEN
- **api_key**: API key (sk_live_...) from your project's integration settings

To get a token:
1. Run `smbls login` in your terminal, or
2. Use the `login` tool with your email and password

Your project can be identified by either:
- **project_id**: MongoDB ObjectId (from project settings or symbols.json)
- **project_key**: Project key (pr_xxxx, found in symbols.json or project URL)"""


def _auth_header(token: str = "", api_key: str = "") -> dict:
    """Build Authorization header from token or API key."""
    if api_key:
        return {"Authorization": f"ApiKey {api_key}", "Content-Type": "application/json"}
    if token:
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    return {}


async def _api_request(method: str, path: str, token: str = "", api_key: str = "", body: dict | None = None) -> dict:
    """Make an authenticated request to the Symbols API.

    All SDK endpoints use /core prefix (e.g. /core/projects, /core/auth/login).
    """
    headers = _auth_header(token, api_key)
    if not headers:
        return {"success": False, "error": "No credentials provided", "message": _AUTH_HELP}
    async with httpx.AsyncClient(timeout=30) as client:
        url = f"{API_BASE}{path}"
        if method == "POST":
            resp = await client.post(url, headers=headers, json=body or {})
        elif method == "GET":
            resp = await client.get(url, headers=headers)
        elif method == "PATCH":
            resp = await client.patch(url, headers=headers, json=body or {})
        elif method == "DELETE":
            resp = await client.delete(url, headers=headers)
        else:
            raise ValueError(f"Unsupported method: {method}")
    try:
        return resp.json()
    except Exception:
        return {"success": False, "error": f"HTTP {resp.status_code}", "message": resp.text}


def _looks_like_project_key(project: str) -> bool:
    """True when the identifier is a key (pr_xxxx / slug / owner-slash-key),
    False when it looks like a raw MongoDB ObjectId. ONE heuristic, shared by
    `_resolve_project_id` and `_build_push_source` so the two can never
    disagree about what the caller declared."""
    return project.startswith("pr_") or not all(c in "0123456789abcdef" for c in project)


def _mcp_client_string() -> str:
    return f"symbols-mcp@{PACKAGE_VERSION}"


def _read_cwd_lock_project_id() -> str | None:
    """The projectId this process's working tree legitimately carries in its
    `.symbols_local/lock.json` (next to the nearest symbols.json above cwd).
    Used as proof-of-possession by the server's shared-library push gate —
    never resolved from the server, only read from disk."""
    try:
        found = _find_symbols_json(Path.cwd())
        if not found:
            return None
        lock_path = found.parent / ".symbols_local" / "lock.json"
        data = json.loads(lock_path.read_text())
        pid = data.get("projectId")
        return pid if isinstance(pid, str) and pid.strip() else None
    except Exception:
        return None


def _build_push_source(project: str) -> dict:
    """The client half of the server's PushSourceGuard contract
    (`POST /core/projects/:id/changes` → `body.source`): declare what the
    CALLER named (never what the server resolved), plus this tree's lock id
    and a versioned client string. A declared owner/key that mismatches the
    record is refused server-side (409 push_owner_mismatch/push_key_mismatch);
    an `isSharedLibrary` record additionally requires the lock id to equal the
    record's own id, or an explicit forceSharedLibrary (403 otherwise)."""
    src: dict = {"client": _mcp_client_string()}
    if project and _looks_like_project_key(project):
        if "/" in project:
            owner, _, key = project.partition("/")
            if owner.strip():
                src["owner"] = owner.strip()
            if key.strip():
                src["key"] = key.strip()
        else:
            src["key"] = project.strip()
    lock_pid = _read_cwd_lock_project_id()
    if lock_pid:
        src["lockProjectId"] = lock_pid
    return src


def _ambiguous_key_message(project: str, result: dict) -> str | None:
    """The answer to a bare key the API finds under more than one owner.

    The by-key routes answer such a key 409 `ambiguous_key` with the owner/key
    pairs the caller may address, and never pick one. Say so and list them —
    the assistant names one (`owner/key`) and calls again. None for any other
    result."""
    if not isinstance(result, dict) or result.get("error") != "ambiguous_key":
        return None
    names = [
        f"{c['owner']}/{c['key']}"
        for c in (result.get("candidates") or [])
        if isinstance(c, dict) and c.get("owner") and c.get("key")
    ]
    if names:
        return (
            f"Project key '{project}' names more than one project: {', '.join(names)}. "
            f"Pass the owner too, e.g. '{names[0]}'."
        )
    return f"Project key '{project}' names more than one project. Pass it as 'owner/key'."


async def _resolve_project_id(project: str, token: str = "", api_key: str = "") -> tuple[str, str | None]:
    """Resolve a project key (pr_xxxx) or ID to (project_id, error).

    Returns (project_id, None) on success or ("", error_message) on failure.
    """
    if not project:
        return "", "Project identifier is required."
    # If it looks like a key (starts with pr_ or contains non-hex chars), resolve via API
    is_key = _looks_like_project_key(project)
    if is_key:
        result = await _api_request("GET", f"/core/projects/key/{project}", token=token, api_key=api_key)
        if result.get("success"):
            data = result.get("data", {})
            return data.get("_id", ""), None
        ambiguous = _ambiguous_key_message(project, result)
        if ambiguous:
            return "", ambiguous
        return "", f"Project '{project}' not found: {result.get('error', 'unknown error')}"
    return project, None


class SymbolsAPIError(Exception):
    """A failed platform call. `error` and `detail` are the API's `error` and
    `message`; `resolve` is True when the project identifier did not resolve
    (unknown, or a key under more than one owner), and str(e) then says why."""

    def __init__(self, error: str, detail: str = "", result: dict | None = None, resolve: bool = False):
        super().__init__(error if resolve else f"{error}: {detail}" if detail else error)
        self.error = error
        self.detail = detail
        self.result = result or {}
        self.resolve = resolve


def _credentials(token: str, api_key: str) -> tuple[str, str]:
    if token or api_key:
        return token, api_key
    return cached_token(), ""


def _data(result: dict):
    if result.get("success"):
        return result.get("data", {})
    raise SymbolsAPIError(result.get("error", "Unknown error"), result.get("message", ""), result)


async def _project_id(project: str, token: str, api_key: str) -> str:
    project_id, err = await _resolve_project_id(project, token=token, api_key=api_key)
    if err:
        raise SymbolsAPIError(err, resolve=True)
    return project_id


async def list_projects(token: str = "", api_key: str = "") -> list[dict]:
    """The caller's projects: each with name, key, _id, visibility, ..."""
    token, api_key = _credentials(token, api_key)
    return _data(await _api_request("GET", "/core/projects", token=token, api_key=api_key))


async def create_project(name: str, key: str = "", visibility: str = "private", language: str = "javascript",
                         token: str = "", api_key: str = "") -> dict:
    """Create a project; returns its record (name, key, _id)."""
    token, api_key = _credentials(token, api_key)
    body: dict = {"name": name, "visibility": visibility, "language": language}
    if key:
        body["key"] = key
    return _data(await _api_request("POST", "/core/projects", token=token, api_key=api_key, body=body))


async def get_project(project: str, branch: str = "main", token: str = "", api_key: str = "") -> dict:
    """The project's full data on `branch` (components, pages, designSystem, state, functions, ...)."""
    token, api_key = _credentials(token, api_key)
    base = "/core/projects/key" if _looks_like_project_key(project) else "/core/projects"
    result = await _api_request("GET", f"{base}/{project}/data?branch={branch}&version=latest",
                                token=token, api_key=api_key)
    ambiguous = _ambiguous_key_message(project, result)
    if ambiguous:
        raise SymbolsAPIError(ambiguous, result=result, resolve=True)
    return _data(result)


async def save_changes(project: str, changes: dict, message: str = "", branch: str = "main",
                       force_shared_library: bool = False, token: str = "", api_key: str = "") -> dict:
    """Merge `changes` ({components: {...}, pages: {...}, ...}) into the project as a new version.

    Returns the API's data (the new version in `value`). Raises ValueError when
    `changes` holds no data section.
    """
    if not isinstance(changes, dict):
        raise ValueError("Changes must be a JSON object with keys like components, pages, designSystem, state, functions.")
    token, api_key = _credentials(token, api_key)
    project_id = await _project_id(project, token, api_key)
    changes_tuples, granular_changes, orders = _build_changes_and_schema(changes)
    if not changes_tuples:
        raise ValueError("No valid changes found. Include at least one data section (components, pages, designSystem, state, functions, etc.).")
    body: dict = {
        "changes": changes_tuples,
        "granularChanges": granular_changes,
        "orders": orders,
        "message": message or "Updated via Symbols MCP",
        "branch": branch,
        "type": "patch",
        # PushSourceGuard contract: the caller's identity + this tree's lock id.
        "source": _build_push_source(project),
    }
    if force_shared_library:
        body["forceSharedLibrary"] = True
    return _data(await _api_request("POST", f"/core/projects/{project_id}/changes",
                                    token=token, api_key=api_key, body=body))


async def publish(project: str, version: str = "", branch: str = "main", token: str = "", api_key: str = "") -> dict:
    """Make `version` (default: the latest on `branch`) the published version."""
    token, api_key = _credentials(token, api_key)
    project_id = await _project_id(project, token, api_key)
    body = {"branch": branch}
    if version:
        body["version"] = version
    return _data(await _api_request("POST", f"/core/projects/{project_id}/publish",
                                    token=token, api_key=api_key, body=body))


async def push(project: str, environment: str = "production", mode: str = "published", version: str = "",
               branch: str = "main", token: str = "", api_key: str = "") -> dict:
    """Deploy to an environment. mode: latest | published | version | branch."""
    token, api_key = _credentials(token, api_key)
    project_id = await _project_id(project, token, api_key)
    body: dict = {"mode": mode, "branch": branch}
    if version:
        body["version"] = version
    return _data(await _api_request("POST", f"/core/projects/{project_id}/environments/{environment}/publish",
                                    token=token, api_key=api_key, body=body))
