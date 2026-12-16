"""symbols.json lookup, environment classification and the cached CLI token."""

import json
import os
from pathlib import Path

# ---------------------------------------------------------------------------
# Project context — read symbols.json from cwd or a given path
# ---------------------------------------------------------------------------

def _find_symbols_json(start: Path) -> Path | None:
    """Walk up from start looking for symbols.json. Stops at filesystem root."""
    cur = start.resolve()
    seen = set()
    while cur not in seen:
        seen.add(cur)
        candidate = cur / "symbols.json"
        if candidate.is_file():
            return candidate
        parent = cur.parent
        if parent == cur:
            return None
        cur = parent
    return None


def _detect_env_type(project_root: Path, symbols_dir: Path | None) -> dict:
    """Classify a project as local | cdn | json_runtime | remote_server | unknown.

    Cheap filesystem inspection — no network, no expensive walks.
    """
    evidence: list[str] = []

    has_symbols_dir = symbols_dir is not None and symbols_dir.exists() and symbols_dir.is_dir()
    if has_symbols_dir:
        evidence.append("symbols/ directory exists")

    pkg_json = project_root / "package.json"
    has_smbls_dep = False
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
            deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
            if "smbls" in deps or any(k.startswith("@symbo.ls/") for k in deps):
                has_smbls_dep = True
                evidence.append("package.json depends on smbls / @symbo.ls/*")
        except Exception:
            pass

    has_cdn_marker = False
    has_iife_marker = False
    has_mermaid_marker = False
    for html in list(project_root.glob("*.html"))[:8]:
        try:
            text = html.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if "esm.sh/smbls" in text or "esm.sh/@symbo.ls" in text:
            has_cdn_marker = True
        if "/smbls.iife" in text or 'window.smbls' in text:
            has_iife_marker = True

    wrangler = project_root / "wrangler.toml"
    if wrangler.is_file():
        try:
            wt = wrangler.read_text(encoding="utf-8", errors="ignore")
            if "GATEWAY_URL" in wt or "JSON_PATH" in wt or "mermaid" in wt.lower():
                has_mermaid_marker = True
                evidence.append("wrangler.toml configures mermaid gateway")
        except Exception:
            pass

    if has_cdn_marker:
        evidence.append("HTML imports from esm.sh/smbls")
    if has_iife_marker:
        evidence.append("HTML loads smbls IIFE bundle")

    has_json_data = any((project_root / "data").glob("*.json")) if (project_root / "data").is_dir() else False
    if not has_json_data:
        sj = project_root / "symbols.json"
        if sj.is_file():
            try:
                blob = json.loads(sj.read_text(encoding="utf-8"))
                if "components" in blob or "pages" in blob:
                    has_json_data = True
                    evidence.append("symbols.json contains compiled components/pages JSON")
            except Exception:
                pass

    if has_mermaid_marker:
        env_type = "remote_server"
    elif has_json_data:
        env_type = "json_runtime"
    elif has_symbols_dir and has_smbls_dep:
        env_type = "local"
    elif has_cdn_marker or has_iife_marker:
        env_type = "cdn"
    elif has_symbols_dir:
        env_type = "local"
    else:
        env_type = "unknown"

    guidance = {
        "local": "Local Symbols project. Run with `smbls start` (parcel/vite/esbuild/webpack — see bundler field). Push with `smbls push <env>`.",
        "cdn": "CDN-loaded Symbols. Edit components in your HTML/JS — no build step. See symbols://skills/running-apps for hosted CDN setup.",
        "json_runtime": "Pre-compiled JSON runtime (frank-built). Components/pages are statically generated. Modify source then re-run frank.",
        "remote_server": "Remote Symbols server (mermaid). Routing via {project}.{owner}.preview.symbols.app. Edits propagate via `smbls push`.",
        "unknown": "Could not classify the environment. Inspect file_list manually or ask the user.",
    }[env_type]

    return {
        "env_type": env_type,
        "env_evidence": evidence,
        "env_guidance": guidance,
    }


def cached_token() -> str:
    """The token `smbls login` left: SYMBOLS_TOKEN, else `token` in ~/.smblsrc. Empty when neither."""
    token = os.getenv("SYMBOLS_TOKEN", "")
    if token:
        return token
    smblsrc = Path.home() / ".smblsrc"
    if smblsrc.is_file():
        try:
            return str(json.loads(smblsrc.read_text(encoding="utf-8")).get("token") or "")
        except Exception:
            pass
    return ""


def project_context(cwd: str = "") -> dict:
    """The Symbols project around `cwd` (default: the process cwd), as data.

    Keys: found, and when found: resolved_path, project_root, symbols_dir (None
    when the folder is missing), owner, key, dir, bundler, sharedLibraries,
    brender, token_present, missing (required symbols.json fields that are
    empty), env_type, env_evidence, env_guidance. Not found: searched_from and
    env_type 'unknown', or `error` for a path that does not exist or a
    symbols.json that does not parse.
    """
    start = Path(cwd) if cwd else Path.cwd()
    if not start.exists():
        return {"found": False, "error": f"path does not exist: {start}"}
    found = _find_symbols_json(start)
    if not found:
        return {"found": False, "searched_from": str(start.resolve()), "env_type": "unknown"}
    try:
        data = json.loads(found.read_text(encoding="utf-8"))
    except Exception as e:
        return {"found": True, "resolved_path": str(found), "error": f"failed to parse symbols.json: {e}"}

    project_root = found.parent
    raw_dir = data.get("dir", "./symbols")
    symbols_dir = (project_root / raw_dir).resolve()
    return {
        "found": True,
        "resolved_path": str(found),
        "project_root": str(project_root),
        "symbols_dir": str(symbols_dir) if symbols_dir.exists() else None,
        "owner": data.get("owner"),
        "key": data.get("key"),
        "dir": raw_dir,
        "bundler": data.get("bundler"),
        "sharedLibraries": data.get("sharedLibraries", []),
        "brender": bool(data.get("brender")),
        "token_present": bool(cached_token()),
        "missing": [f for f in ("owner", "key") if not data.get(f)],
        **_detect_env_type(project_root, symbols_dir),
    }
