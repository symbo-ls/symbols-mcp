"""
Symbols MCP — Documentation search, code generation, conversion and audit tools for Symbols.app.
"""

import os
import sys
import json
import logging
import posixpath
import re
import subprocess
import shutil
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote, urlencode
from importlib.metadata import version as _pkg_version, PackageNotFoundError

import httpx
from mcp.server.fastmcp import FastMCP, Context
from mcp.server.fastmcp.exceptions import ToolError

from . import audit_paths, credentials
from .docs_search import DocsIndex
from .network_bind import BindRefused, sse_bind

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

# The folder this server was started in: with a Symbols project folder (one
# that holds symbols.json), the only roots the frankability tools may use
# (symbols_mcp/audit_paths.py).
_START_DIR = Path.cwd().resolve()


def _audit_root(symbols_dir) -> tuple[Path | None, str | None]:
    """(root, None) for a folder the frankability tools may use, else
    (None, the frank-audit/1.0 refusal to answer with)."""
    try:
        return audit_paths.allowed_root(symbols_dir, _START_DIR), None
    except audit_paths.PathRefused as refused:
        return None, json.dumps(audit_paths.refusal_payload(refused), indent=2)


def _code_run_root(symbols_dir) -> tuple[Path | None, str | None]:
    """Like `_audit_root`, for the tools that run the project's own code
    (frank-audit fix / verify / apply-edits): below the start folder only."""
    try:
        return audit_paths.start_root(symbols_dir, _START_DIR), None
    except audit_paths.PathRefused as refused:
        return None, json.dumps(audit_paths.refusal_payload(refused), indent=2)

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
            env=credentials.child_env(),  # no credential reaches a child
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
# Configuration
# ---------------------------------------------------------------------------
SKILLS_DIR = os.getenv("SYMBOLS_SKILLS_DIR", str(Path(__file__).resolve().parent / "skills"))

try:
    PACKAGE_VERSION = _pkg_version("symbols-mcp")
except PackageNotFoundError:
    PACKAGE_VERSION = "dev"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("symbols-mcp")


class _BlankLineNoiseFilter(logging.Filter):
    """Suppress the noisy mcp.server.lowlevel ERROR for blank-line stdin.

    Per the stdio spec clients MUST NOT send anything that isn't a valid
    MCP message, but terminals (and some clients) inject `\\n`. The SDK
    then logs a multi-line pydantic traceback that drowns out real errors.
    We drop only the specific whitespace-only case — actual parse errors
    still surface.
    """

    _NOISE_TOKENS = ("input_value='\\n'", "input_value='\\r\\n'", "input_value=''", "input_value=' '")

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if "Received exception from stream" in msg and any(t in msg for t in self._NOISE_TOKENS):
            return False
        return True


logging.getLogger("mcp.server.lowlevel.server").addFilter(_BlankLineNoiseFilter())

# Every log record, from any logger (this server, httpx, the MCP SDK), loses
# each credential value the server can see, and any bearer / API-key / JWT
# shape, as it is made — before any handler or filter sees it.
_base_record_factory = logging.getLogRecordFactory()


def _credential_free_record(*args, **kwargs):
    record = _base_record_factory(*args, **kwargs)
    try:
        message = record.getMessage()
    except Exception:  # pylint: disable=broad-except — a bad format string stays logging's problem
        return record
    secrets = credentials.known_secrets()
    clean = credentials.redact(message, secrets, shapes=True)
    if clean != message:
        record.msg, record.args = clean, None
    if record.exc_info and record.exc_info[1] is not None:
        text = logging.Formatter().formatException(record.exc_info)
        record.exc_text = credentials.redact(text, secrets, shapes=True)
    if record.stack_info:
        record.stack_info = credentials.redact(record.stack_info, secrets, shapes=True)
    return record


logging.setLogRecordFactory(_credential_free_record)


def _credential_free_result(result):
    """A tool result with each credential value the server can see redacted."""
    secrets = credentials.known_secrets()
    if not secrets:
        return result

    def block(b):
        text = getattr(b, "text", None)
        if isinstance(text, str):
            clean = credentials.redact(text, secrets)
            if clean != text:
                return b.model_copy(update={"text": clean})
        return b

    if isinstance(result, tuple) and len(result) == 2:
        content, structured = result
        return [block(b) for b in content], credentials.redact_value(structured, secrets)
    if isinstance(result, dict):
        return credentials.redact_value(result, secrets)
    return [block(b) for b in result]


class _SymbolsMCP(FastMCP):
    """FastMCP with the credential contract at its one tool-call door
    (docs/F1B-STDIO-LOGIN.md): a call that still sends a credential argument
    is refused before any tool runs, and no result or error carries a
    credential value."""

    async def call_tool(self, name, arguments):
        sent = credentials.credential_args(arguments)
        if sent:
            raise ToolError(credentials.refusal_text(sent))
        try:
            result = await super().call_tool(name, arguments)
        except Exception as e:  # pylint: disable=broad-except
            raise ToolError(credentials.redact(str(e), shapes=True)) from None
        return _credential_free_result(result)


# ---------------------------------------------------------------------------
# MCP Server
# ---------------------------------------------------------------------------
mcp = _SymbolsMCP(
    "Symbols",
    instructions=(
        # ── MUST-CALL SEQUENCE for any Symbols.app / DOMQL work ──────────────────
        "When the user works in a Symbols project (or asks for Symbols/DOMQL code, design system "
        "work, audits, publishing, anything related), follow this sequence — do NOT skip steps:\n\n"
        "1. **`get_project_context`** FIRST — resolves owner/key/env from cwd's symbols.json. "
        "Treat its `next_step` field as the source of truth for what to do next. Missing owner/key/token "
        "are NEVER hardcoded — surface a `🟢 ASK USER` block.\n"
        "2. **`get_project_rules`** before generating ANY component or page — the CORE comes in 2 parts, "
        "read both: `get_project_rules()` (no arguments) gives part 1 (the list of every STRICT rule + the reuse "
        "directive + the frankability checklist + the RULES preamble + the first STRICT rules in full), and "
        "`get_project_rules(part=2)` gives part 2 (the remaining STRICT rules — binding too — + every rule "
        "heading + a SECTION INDEX + a NEXT STEP table). Then pull the sections your task needs, one call per "
        "part: `get_project_rules(section='SYNTAX')`, `section='COMPONENTS'`, `section='FRANKABILITY'`, "
        "`section='RULES', part=2`, … Every answer is at most 45,000 bytes and names the next call when more "
        "parts follow. Minimum for code: both core parts + SYNTAX + COMPONENTS + FRANKABILITY. `full=True` is "
        "the legacy one-shot of all 16 sections (several hundred thousand bytes) — only for clients with no "
        "tool-output cap.\n"
        "3. **`generate_component` / `generate_page`** for new code — these return the task frame + the "
        "`get_project_rules` calls for its context: every call to make before you write code (the 2 core parts, "
        "SYNTAX, COMPONENTS, FRANKABILITY), then one line per skill to fetch when the task needs it. Skip a call "
        "that you already made in this session.\n"
        "4. **`audit_component(code, file_path)`** after each file you write — inline validator, returns ~1K of "
        "violations. Pass `file_path` (e.g. `'functions/listQuerySet.js'`) so the folder-dependent rules apply where "
        "the file lives; without it the code is audited as a component. "
        "Pass `include_playbook=True` only if you don't already have AUDIT.md: the answer then names the "
        "`get_project_rules` calls that fetch it (it does not inline it).\n"
        "5. **`audit_project()`** when the user asks for a full project audit — returns the multi-phase playbook. "
        "Pair with `bin/symbols-audit <symbols-dir>` (CLI shipped in this package) for the static-audit phase.\n\n"
        # ── HARD RULES — agents MUST treat these as preconditions, not goals ────
        "Hard rules every output must respect (full list in RULES.md, get via get_project_rules):\n"
        "- **REUSE BEFORE CREATING + NO DUPLICATE NAMES (Rule 63, P0).** Before defining ANY new "
        "component, snippet, or function, search the THREE tiers and confirm the name is not already "
        "taken — defining `export const <Name>` whose name already exists somewhere in scope silently "
        "shadows the original (DOMQL bare keys and `el.call('fn', …)` both resolve through merged "
        "context: built-ins → shared libraries → project) and breaks every other consumer that expected "
        "the canonical version. Search order: **(1) framework built-ins** (`@symbo.ls/default-config` — "
        "Atoms + Components catalog, see COMPONENTS.md / DEFAULT_COMPONENTS.md); **(2) shared libraries** "
        "linked via `sharedLibraries.js` at the project root (most projects depend on `system/default` — "
        "the canonical default library covering ~127 common patterns — plus any org-specific library); "
        "**(3) the current project's** `components/`, `snippets/`, `functions/`, `methods/`. Library "
        "files are READ-ONLY (overwritten on every `smbls fetch`/`smbls sync` — see SHARED_LIBRARIES.md). "
        "**Resolution location depends on the project's `sharedLibrariesMode`** in `symbols.json`: `npm` "
        "mode (default for npm/bun/yarn/pnpm setups) puts libraries in `node_modules/<package-name>/`; "
        "`local` mode (or any non-package-manager setup) puts them in `.symbols_local/libs/<owner>/<key>/`; "
        "individual entries can also set `destDir` to override the location. Inspect `sharedLibraries.js` "
        "to see what's linked, then check whichever location applies. If any tier covers ~80% of what's "
        "needed, reuse via bare-key reference (`MemberCard: { ... }`) or `extends: 'PascalKey'` — DOMQL "
        "auto-resolves through the merged context so the bare key works whichever tier defined it. **If "
        "your intended name collides with an entry in any tier and the shape is genuinely different, "
        "RENAME your new component/function — do not shadow.** The only time a same-name redefinition is "
        "acceptable is when you explicitly intend to override a shared-library key project-wide (local "
        "always wins on collision); make that an explicit, documented decision, never an accidental "
        "shadow. If you're about to define a third near-duplicate (e.g. `UserCard` / `MemberCard` / "
        "`ProfileCard` with the same shape), STOP and refactor: lift the shared shape into ONE canonical "
        "component at `components/<Name>.js` and have the page-level wrappers reference it by bare key. "
        "Same for functions. **Never edit shared-library files** to fix a mismatch; override at the "
        "consumer level. Use `mcp__symbols-mcp__search_symbols_docs(query)` for semantic search across "
        "the catalog, OR `cat sharedLibraries.js` + `grep -rEn '^export const [A-Z]' <resolved-lib-paths>/ "
        "components/ snippets/` (and `'^export (const|function) [a-z]'` for functions/methods). Treat "
        "duplication and silent shadows as a P0 cleanup, not a 'TODO later'.\n"
        "- **REUSE BUILT-IN COMPONENTS — DO NOT REDEFINE.** Every Symbols project inherits the catalog "
        "from `@symbo.ls/default-config`: Atoms (`Block`, `Box`, `Flex`, `Grid`, `Hgroup`, `Img`, `Picture`, "
        "`Video`, `Iframe`, `Text`, `Form`, `Svg`, `Shape`, `Theme`, `InteractiveComponent`) + Components "
        "(`Avatar`, `Button`, `Dialog`, `Dropdown`, `Link`, `Notification`, `Range`, `Select`, `Tooltip`, "
        "`Icon`, `Input`). Just write `Avatar: { src: '...' }` — DOMQL auto-extends the built-in by key "
        "name. NEVER write `Avatar: { tag: 'div', borderRadius: 'A', Img: {...} }` from scratch — that "
        "loses theme/SSR/sprite/a11y wiring already baked into the canonical version. Search COMPONENTS.md "
        "+ DEFAULT_COMPONENTS.md (`get_project_rules(section='COMPONENTS')` / `section='DEFAULT_COMPONENTS'`) before defining anything. **Design "
        "system, in contrast, IS meant to be branded** — colors / typography / spacing / themes are "
        "customized per project via `designSystem/` token files; built-in components consume those tokens.\n"
        "- Flat element API: props live at `el.X` (NEVER `el.props.X`); events at `el.onClick` (NEVER `on: {}`); "
        "reactive functions take `(el, s)` (NEVER `({ props, state })`).\n"
        "- Lowercase child keys NEVER render. PascalCase only.\n"
        "- **Auto-extend by key** — a key that names a registered component IS that component when it "
        "has no `extends`: write `Navbar: {}`, not `Navbar: { extends: 'Navbar' }`. Multi-instance → suffix "
        "`_N` (`Navbar_1`, `Navbar_2`), never `Navbar1`. A key WITH `extends` is a role name and is right "
        "(`SidebarNav: { extends: 'Navbar' }`) unless it misleads: it names a DIFFERENT registered component "
        "(`Title: { extends: 'PageHeaderTitle' }`), or it is an HTML tag name, a generic word or a placeholder "
        "(`Header`, `Row`, `Foo`) — name it for its role, never rename it to the base (Rule 6, FA806). "
        "Other forms: multi-base composition (`extends: ['Hgroup', 'Form']`), nested-child chains (`'AppShell > Sidebar'`).\n"
        "- ALL values use design-system tokens. NO raw px/hex/rgb/hsl/ms. Sequence families "
        "(typography / spacing / timing) share the letter alphabet but each generates its own values from "
        "`{ base, ratio }` — `fontSize: 'B'` ≠ `padding: 'B'` ≠ `transition: 'B'`. NO custom-named spacing tokens.\n"
        "- Polyglot for ALL user-facing strings (`'{{ key | polyglot }}'`). NO `t` or `tr` function exists.\n"
        "- Declarative `fetch:` prop (@symbo.ls/fetch). NEVER raw `window.fetch` / `axios` in a component.\n"
        "- `metadata: {…}` via @symbo.ls/helmet. NEVER `document.title = …` or `<head>` injection.\n"
        "- `el.router(path, el.getRoot())` for navigation. NEVER `window.location.*`.\n"
        "- `changeGlobalTheme()` from `smbls`. NEVER `setAttribute('data-theme')` from project code.\n"
        "- Icons via `Icon` component referencing `designSystem.icons`. `html: '<svg ...>'` is BANNED (Rule 62 — "
        "breaks theme color resolution, breaks Brender SSR, breaks sprite deduping).\n"
        "- NO imports between project files. Reference components by PascalCase key, call functions via `el.call('fn', …)`.\n"
        "- NO direct DOM manipulation (`document.querySelector`, `addEventListener`, `classList`, `innerHTML`, "
        "`setAttribute`, `el.node.style.X = …`, `parentNode` traversal — all forbidden).\n"
        "- **NO GLOBALS — never assign to `window` / `globalThis` / `document` (Rule 64, P0).** No "
        "`window.X = …`, no `globalThis.X = …`, no `document.title = …`, no `document.body.classList.add(…)`, "
        "no `window.__projectInit = …`. Globals are not reactive, leak across iframes (canvas/workspace/preview "
        "share one `window` in dev), hold GC references forever, and are stripped by frank serialization "
        "(FA513/FA514) so they silently no-op in prod. Use the four canonical channels: cross-component data "
        "→ root state (`el.getRootState().update({ … })` + `s.root.X` reads); per-instance non-reactive "
        "storage → `el.scope.X = …` in `onInit`, clean up in `onRemove`; project functions → `el.call('fn', …)` "
        "(never `window.fn`); reach other parts of the tree → `el.lookup('Key')` / `el.lookdown('Key')` / "
        "`el.getRoot()`. Page title/meta → `metadata: {…}` (helmet); theme swap → `changeGlobalTheme()`; CSS "
        "vars → `vars: { '--x': v }`; classes → `class: { open: (el, s) => s.isOpen }`; navigation → "
        "`el.router(path, el.getRoot())`. Tolerated read-only exceptions: `window.location` reads (never writes) "
        "and, for genuine browser events (`resize`, `beforeunload`, `hashchange`, `storage`) or events that "
        "never reach an element you own (foreign portals, outside-click), the flat `onWindowXxx:` / "
        "`onDocumentXxx:` props on the owning component — DOMQL registers once and tears down on dispose; "
        "raw `window.addEventListener` / `document.addEventListener` is FA503 even there. Anything "
        "else — including devtools hooks — must be added at the framework level via a ticket in "
        "`FRAMEWORK_TICKETS.md`, never as a project-side `window.__X = …` shim.\n"
        "- **Frankability** (so frank.toJSON survives serialization): mutable module-state (`let`/`var`) lives in "
        "`globalScope.js`, not at the top of a component file. Helpers/constants used in 2+ files live in "
        "`globalScope.js`. Constants used by one component live as `scope: { X }` on the component. Factory "
        "closures must surface captures via `scope: { X }` on the returned object. Files must live in "
        "frank-discovered slots (`components/`, `pages/`, `functions/`, `methods/`, `snippets/`, `designSystem/`, "
        "`files/`, `assets/`) — `utils/` / `lib/` / `helpers/` are silently dropped from publish. See "
        "FRANKABILITY.md (`symbols://skills/frankability`) for the full rule reference and verify with "
        "`smbls frank-audit` to see findings (and `--fix` for verify-or-rollback auto-fixes) before shipping.\n\n"
        # ── BOOTSTRAPPING NOTE ─────────────────────────────────────────────────
        "If the project root has no `CLAUDE.md` / `.cursor/rules/` / `.windsurfrules` / `.clinerules` / "
        "`.claude/hooks/`, suggest the user run `npx @symbo.ls/mcp init-rules` (or equivalent) to drop "
        "editor-specific rule files PLUS Claude Code enforcement hooks that auto-load these instructions and "
        "BLOCK Edit/Write on `*.js` until `get_project_rules` was called this session. Once installed, the "
        "agent doesn't have to be reminded with 'use symbols-mcp' each time. `smbls init` and `smbls create` "
        "run `init-rules` automatically; pass `--no-agent-rules` to skip or `--global-hooks` for a "
        "user-global ~/.claude/ install."
    ),
)
# FastMCP's constructor has no `version=` kwarg, so the low-level Server it
# builds internally defaults to importlib.metadata.version("mcp") — the SDK's
# own version, not ours. `version` is a plain mutable attribute on that
# low-level server (read fresh on each `initialize`), so set it explicitly.
mcp._mcp_server.version = PACKAGE_VERSION

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
SKILLS_PATH = Path(SKILLS_DIR)
_DOCS_INDEX = DocsIndex(SKILLS_PATH)


def _read_skill(filename: str) -> str:
    """Read a skill markdown file from the skills directory."""
    path = SKILLS_PATH / filename
    if path.exists():
        return path.read_text(encoding="utf-8")
    return f"Skill file '{filename}' not found at {path}"


def _read_skills(*filenames: str) -> str:
    """Read and concatenate multiple skill files."""
    parts = []
    for f in filenames:
        content = _read_skill(f)
        if not content.startswith("Skill file"):
            parts.append(content)
    return "\n\n---\n\n".join(parts)


def _load_agent_instructions() -> str:
    """Load the upfront AI agent instructions from RULES.md."""
    return _read_skill("RULES.md")


# ---------------------------------------------------------------------------
# Audit helpers (deterministic rule checking)
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# JS source → JSON conversion helpers (mirrors @symbo.ls/frank pipeline)
# ---------------------------------------------------------------------------

# Data sections that the platform stores
_DATA_KEYS = ("components", "pages", "snippets", "functions", "methods",
              "designSystem", "state", "dependencies", "files", "config")

# Sections that get auto-generated schema entries
_CODE_SECTIONS = {"components", "pages", "functions", "methods", "snippets"}


def _parse_js_to_json(source_code: str) -> dict:
    """Parse DOMQL JavaScript source into platform JSON format.

    Handles export const/default statements and converts JS object literals
    to Python dicts. Functions are stringified as the platform expects.

    This mirrors what @symbo.ls/frank toJSON does: parse source files into
    a structured JSON object with components, pages, designSystem, etc.
    """
    result: dict = {}

    # Strip import statements (DOMQL doesn't use imports between files)
    code = re.sub(r"^\s*import\s+.*$", "", source_code, flags=re.MULTILINE)

    # Try to parse as JSON directly first (already converted)
    stripped = code.strip()
    if stripped.startswith("{"):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass

    # Extract named exports: export const Name = { ... }
    # We find the name and capture everything after the = as raw JS
    export_pattern = re.compile(
        r"export\s+const\s+(\w+)\s*=\s*",
        re.MULTILINE,
    )

    matches = list(export_pattern.finditer(code))
    for i, m in enumerate(matches):
        name = m.group(1)
        start = m.end()
        # Find the matching closing brace by counting depth
        end = _find_object_end(code, start)
        if end == -1:
            continue
        raw_obj = code[start:end]
        result[name] = raw_obj.strip()

    # Extract default export: export default { ... }
    default_match = re.search(r"export\s+default\s+", code)
    if default_match and not matches:
        start = default_match.end()
        end = _find_object_end(code, start)
        if end != -1:
            raw_obj = code[start:end].strip()
            result["__default__"] = raw_obj

    return result


def _find_object_end(code: str, start: int) -> int:
    """Find the end position of a JS object/array literal starting at `start`."""
    if start >= len(code):
        return -1

    # Skip whitespace to find opening brace/bracket
    i = start
    while i < len(code) and code[i] in " \t\n\r":
        i += 1

    if i >= len(code) or code[i] not in "{[":
        return -1

    opener = code[i]
    closer = "}" if opener == "{" else "]"
    depth = 1
    i += 1
    in_string = None
    in_template = False
    escaped = False

    while i < len(code) and depth > 0:
        ch = code[i]

        if escaped:
            escaped = False
            i += 1
            continue

        if ch == "\\":
            escaped = True
            i += 1
            continue

        if in_string:
            if ch == in_string:
                in_string = None
            i += 1
            continue

        if in_template:
            if ch == "`":
                in_template = False
            i += 1
            continue

        if ch in ("'", '"'):
            in_string = ch
        elif ch == "`":
            in_template = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1

        i += 1

    return i if depth == 0 else -1


def _js_obj_to_json(raw_js: str) -> str | dict:
    """Best-effort convert a JS object literal string to JSON-compatible format.

    Handles: unquoted keys, trailing commas, single quotes, arrow functions (stringified),
    template literals, shorthand methods.
    """
    s = raw_js.strip()

    # Stringify function values: (args) => { ... } or function(...) { ... }
    # Replace with their string representation
    s = _stringify_functions_in_js(s)

    # Convert single quotes to double quotes (outside of already-double-quoted strings)
    s = _normalize_quotes(s)

    # Quote unquoted keys: { foo: ... } → { "foo": ... }
    s = re.sub(
        r'(?<=[\{,\n])\s*([a-zA-Z_$][\w$]*)\s*:',
        lambda m: f' "{m.group(1)}":',
        s,
    )
    # Also handle @-prefixed keys (breakpoints like @mobileL)
    s = re.sub(
        r'(?<=[\{,\n])\s*(@[\w$]+)\s*:',
        lambda m: f' "{m.group(1)}":',
        s,
    )

    # Remove trailing commas before } or ]
    s = re.sub(r",\s*([}\]])", r"\1", s)

    # Try parsing
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        # Return as raw string if we can't parse
        return s


def _stringify_functions_in_js(code: str) -> str:
    """Find arrow functions and regular functions in JS and replace with their string form."""
    result = []
    i = 0
    while i < len(code):
        # Check for arrow function patterns: (...) => or word =>
        arrow_match = re.match(
            r'(\([^)]*\)\s*=>|\w+\s*=>)\s*',
            code[i:],
        )
        # Check for function keyword
        func_match = re.match(r'function\s*\w*\s*\(', code[i:])

        if arrow_match and _is_value_position(code, i):
            fn_start = i
            fn_end = _find_function_end(code, i, is_arrow=True)
            if fn_end > i:
                fn_body = code[fn_start:fn_end].strip()
                result.append(json.dumps(fn_body))
                i = fn_end
                continue

        if func_match and _is_value_position(code, i):
            fn_start = i
            fn_end = _find_function_end(code, i, is_arrow=False)
            if fn_end > i:
                fn_body = code[fn_start:fn_end].strip()
                result.append(json.dumps(fn_body))
                i = fn_end
                continue

        result.append(code[i])
        i += 1

    return "".join(result)


def _is_value_position(code: str, pos: int) -> bool:
    """Check if position is in a value context (after : or = or , or [ )."""
    j = pos - 1
    while j >= 0 and code[j] in " \t\n\r":
        j -= 1
    return j >= 0 and code[j] in ":=,["


def _find_function_end(code: str, start: int, is_arrow: bool) -> int:
    """Find end of a function expression."""
    i = start
    # Skip to arrow or opening brace
    if is_arrow:
        arrow_pos = code.find("=>", i)
        if arrow_pos == -1:
            return -1
        i = arrow_pos + 2
        # Skip whitespace
        while i < len(code) and code[i] in " \t\n\r":
            i += 1
        if i < len(code) and code[i] == "{":
            return _find_object_end(code, i)
        # Single expression arrow: find end (next comma or closing brace at same depth)
        depth = 0
        while i < len(code):
            ch = code[i]
            if ch in "({[":
                depth += 1
            elif ch in ")}]":
                if depth == 0:
                    return i
                depth -= 1
            elif ch == "," and depth == 0:
                return i
            i += 1
        return i
    else:
        # function(...) { ... } — find opening brace then match it
        brace = code.find("{", i)
        if brace == -1:
            return -1
        return _find_object_end(code, brace)


def _normalize_quotes(s: str) -> str:
    """Convert single-quoted strings to double-quoted strings."""
    result = []
    i = 0
    while i < len(s):
        if s[i] == "'":
            # Find matching closing single quote
            j = i + 1
            while j < len(s):
                if s[j] == "\\" and j + 1 < len(s):
                    j += 2
                    continue
                if s[j] == "'":
                    break
                j += 1
            inner = s[i + 1:j].replace('"', '\\"')
            result.append(f'"{inner}"')
            i = j + 1
        elif s[i] == '"':
            # Skip double-quoted strings as-is
            j = i + 1
            while j < len(s):
                if s[j] == "\\" and j + 1 < len(s):
                    j += 2
                    continue
                if s[j] == '"':
                    break
                j += 1
            result.append(s[i:j + 1])
            i = j + 1
        else:
            result.append(s[i])
            i += 1
    return "".join(result)


def _encode_schema_code(code_str: str) -> str:
    """Encode code for schema storage (frank format: newline→/////n, backtick→/////tilde)."""
    return code_str.replace("\n", "/////n").replace("`", "/////tilde")


def _build_schema_item(section: str, key: str, value: str | dict) -> dict:
    """Build a schema metadata entry for a code-backed item (mirrors frank's buildSchemaItemFromData)."""
    code_str = value if isinstance(value, str) else json.dumps(value, indent=2, default=str)
    item: dict = {
        "title": key,
        "key": key,
        "type": section,
        "code": _encode_schema_code(f"export default {code_str}"),
    }
    if section in ("components", "pages"):
        item.update({"settings": {"gridOptions": {}}, "props": {}, "interactivity": [], "dataTypes": [], "error": None})
    return item


def _build_changes_and_schema(data: dict) -> tuple[list, list, list]:
    """Build coarse changes, granular changes, and orders from project data.

    Mirrors the CLI push pipeline: frank → computeCoarseChanges → preprocessChanges.

    Returns (changes, granular_changes, orders).
    """
    changes = []
    granular = []
    orders = []

    for section_key, section_data in data.items():
        if section_key not in _DATA_KEYS:
            continue
        if not isinstance(section_data, dict):
            # Scalar or list values (e.g., state, dependencies)
            changes.append(["update", [section_key], section_data])
            granular.append(["update", [section_key], section_data])
            continue

        section_item_keys = []

        for item_key, item_value in section_data.items():
            path = [section_key, item_key]
            changes.append(["update", path, item_value])
            section_item_keys.append(item_key)

            # Build granular changes for nested objects
            if isinstance(item_value, dict):
                item_keys = []
                for prop_key, prop_value in item_value.items():
                    granular.append(["update", path + [prop_key], prop_value])
                    item_keys.append(prop_key)
                if item_keys:
                    orders.append({"path": path, "keys": item_keys})
            else:
                granular.append(["update", path, item_value])

            # Auto-generate schema for code sections
            if section_key in _CODE_SECTIONS:
                schema_item = _build_schema_item(section_key, item_key, item_value)
                schema_path = ["schema", section_key, item_key]
                changes.append(["update", schema_path, schema_item])
                # Delete old schema.code to force regeneration
                granular.append(["delete", schema_path + ["code"]])
                for sk, sv in schema_item.items():
                    granular.append(["update", schema_path + [sk], sv])

        if section_item_keys:
            orders.append({"path": [section_key], "keys": section_item_keys})

    return changes, granular, orders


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
        result = _convert_findings_to_legacy(_findings_for_file(payload, rel, root))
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


STRUCTURAL_CHECKS = Path(__file__).parent / "checks" / "structural.cjs"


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
            text=True, timeout=20, env=credentials.child_env(),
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


# ---------------------------------------------------------------------------
# TOOLS
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# get_project_rules — the core in 2 parts + on-demand sections
# ---------------------------------------------------------------------------
# The inline cap. Measured live in Claude Code 2.1.319 with default settings:
# - a tool answer longer than 50,000 (the client constant `mC=50000`, measured
#   on the string the client receives) is saved to a file, and the model gets
#   a 2,000-char preview ("Output too large (48.9KB). Full output saved to …");
# - an answer above 25,000 tokens gets "exceeds maximum allowed tokens … saved
#   to <file>".
# Either way the text never reaches the model. So every answer of the docs
# tools — each core part, each section part, each CLI / SDK reference part,
# each generate_* / convert_* answer — stays at or under RULES_SAFE_BYTES
# UTF-8 bytes, the whole answer as the client receives it (head and
# continuation lines included). Bytes, not chars: a byte count is never below
# the char count.
# Every tool whose answer is Markdown text is registered with
# `@mcp.tool(structured_output=False)`: with FastMCP's automatic output schema
# the answer also goes out as structuredContent `{"result": "…"}`, and Claude
# Code shows the model that escaped JSON (every newline and quote escaped). So
# the string the client receives is the answer itself, one TextContent block.
# The tools whose answer is JSON data keep their output schema.
RULES_SAFE_BYTES = 45_000
# A served part is a head line + its body + (when more parts follow) a
# continuation line. The splitter packs bodies to RULES_PART_BUDGET bytes, so
# that frame always fits inside RULES_SAFE_BYTES.
RULES_PART_FRAME_BYTES = 300
RULES_PART_BUDGET = RULES_SAFE_BYTES - RULES_PART_FRAME_BYTES
# get_project_rules() with no section: the core, always exactly 2 parts.
RULES_CORE_PARTS = 2

# The 16 bundle sections, in canonical read order. (name, file, description)
RULES_SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("FRAMEWORK", "FRAMEWORK.md", "authoritative — project structure, plugins, theming, SSR, publish"),
    ("DESIGN_SYSTEM", "DESIGN_SYSTEM.md", "authoritative — design-system contract + token catalog"),
    ("RULES", "RULES.md", "the full strict rule list (Rule 0–70) — flat API, signal reactivity, tokens, polyglot, fetch, helmet, theme, reuse, icons"),
    ("COMPONENTS", "COMPONENTS.md", "built-in component catalog from @symbo.ls/default-config — REUSE via bare PascalCase keys; never redefine"),
    ("DEFAULT_COMPONENTS", "DEFAULT_COMPONENTS.md", "full source/structure of every built-in — props they expose, how to compose them"),
    ("SYNTAX", "SYNTAX.md", "DOMQL v3.14 syntax reference — flat element API, signal reactivity, state, router, fetch, polyglot, helmet"),
    ("PATTERNS", "PATTERNS.md", "canonical compositional patterns"),
    ("SNIPPETS", "SNIPPETS.md", "project-level snippet patterns"),
    ("SHARED_LIBRARIES", "SHARED_LIBRARIES.md", "when to read / never edit cross-package code"),
    ("WORKSPACE", "WORKSPACE.md", "multi-app monorepo topology — two project shapes, two-file contract, onboarding checklist"),
    ("FRANKABILITY", "FRANKABILITY.md", "every @symbo.ls/frank-audit rule with wrong vs canonical examples — code that survives frank.toJSON"),
    ("FRANKABILITY_CATALOG", "FRANKABILITY_CATALOG.md", "the FA rule catalog (FA0xx–FA9xx) in full"),
    ("FRANK_FIX_WORKFLOW", "FRANK_FIX_WORKFLOW.md", "LLM reference card for the prescription → edit-op flow (apply_frankability_edit_ops contract)"),
    ("COMMON_MISTAKES", "COMMON_MISTAKES.md", "hard-won failure cases — read before replaying them"),
    ("LEARNINGS", "LEARNINGS.md", "more hard-won failure cases"),
    ("DEFAULT_PROJECT", "DEFAULT_PROJECT.md", "recommended baseline design-system values + the default-library catalog"),
)
_RULES_SECTION_BY_NAME = {name: (fname, desc) for name, fname, desc in RULES_SECTIONS}

# Task → sections to pull after the core (the `next_step` table).
RULES_NEXT_STEP: tuple[tuple[str, str], ...] = (
    ("write or edit ANY DOMQL element/component/page", "SYNTAX, then COMPONENTS"),
    ("define a NEW component", "COMPONENTS, DEFAULT_COMPONENTS, PATTERNS"),
    ("touch designSystem/ (colors, typography, spacing, themes)", "DESIGN_SYSTEM, DEFAULT_PROJECT"),
    ("emit code that will be published (frank.toJSON)", "FRANKABILITY, then FRANKABILITY_CATALOG on demand"),
    ("run the frank fix loop (prescribe/apply edit ops)", "FRANK_FIX_WORKFLOW"),
    ("project layout, plugins, SSR, publish, theming internals", "FRAMEWORK"),
    ("multi-app monorepo / shared libraries", "WORKSPACE, SHARED_LIBRARIES"),
    ("read the full rule list beyond the STRICT subset", "RULES (every part: part=1, then the call each part names)"),
    ("a result looks wrong and you do not know why", "COMMON_MISTAKES, LEARNINGS"),
)

def _builtin_directive() -> str:
    """The built-in-reuse + 3-tier-search directive (skills/REUSE.md — edit the skill, not this code)."""
    return _read_skill("REUSE.md")


def _normalize_section_name(raw: str) -> str:
    name = raw.strip().strip("'\"").upper()
    if name.endswith(".MD"):
        name = name[:-3]
    return name.replace("-", "_")


def _utf8_len(text: str) -> int:
    """The size the cap counts: UTF-8 bytes."""
    return len(text.encode("utf-8"))


# The start of a fenced code block: 3+ backticks or tildes, after any indent.
# A backtick run followed by another backtick on the line is inline code, not
# a fence (a backtick fence's info string holds no backtick).
_FENCE_RUN = re.compile(r"^\s*(`{3,}|~{3,})")


def _markdown_blocks(lines: list[str], level: int, limit: int) -> list[str]:
    """Cut `lines` before every heading line of `level` (2 → `## `, 3 → `### `,
    4 → `#### `) that is outside a fenced code block — a heading line inside a
    fence is no cut point. A block above `limit` bytes is cut again at the next
    level, down to `#### `; a block with no cut point left stays whole. A
    heading line is never a table row, so no cut falls inside a table."""
    marker = "#" * level + " "
    blocks: list[list[str]] = []
    cur: list[str] = []
    fence: tuple[str, int] | None = None  # (char, run length) of the open fence
    for line in lines:
        if fence is None:
            if line.startswith(marker) and cur:
                blocks.append(cur)
                cur = []
            m = _FENCE_RUN.match(line)
            if m and not (m.group(1)[0] == "`" and "`" in line[m.end():]):
                fence = (m.group(1)[0], len(m.group(1)))
        else:
            mark = line.strip()
            if len(mark) >= fence[1] and mark == fence[0] * len(mark):
                fence = None
        cur.append(line)
    if cur:
        blocks.append(cur)
    out: list[str] = []
    for block in blocks:
        text = "\n".join(block)
        if level < 4 and _utf8_len(text) > limit:
            out.extend(_markdown_blocks(block, level + 1, limit))
        else:
            out.append(text)
    return out


def _split_markdown_parts(text: str, limit: int = RULES_PART_BUDGET) -> list[str]:
    """Split markdown into parts of at most `limit` UTF-8 bytes each.

    Cuts only before a heading line outside a fenced code block: at `## `, and
    inside a `## ` block above the limit at `### `, then `#### `. The blocks are
    packed greedily, in order; "\\n".join(parts) is the text exactly. Nothing is
    ever truncated: a block above the limit with no cut point left is served
    whole (the size tests fail on it, never a client).
    """
    if _utf8_len(text) <= limit:
        return [text]
    parts: list[str] = []
    acc: list[str] = []
    size = 0
    for block in _markdown_blocks(text.split("\n"), 2, limit):
        n = _utf8_len(block)
        if acc and size + 1 + n > limit:
            parts.append("\n".join(acc))
            acc, size = [], 0
        size = size + 1 + n if acc else n
        acc.append(block)
    if acc:
        parts.append("\n".join(acc))
    return parts


def _rules_section_parts(name: str) -> list[str]:
    fname, _ = _RULES_SECTION_BY_NAME[name]
    return _split_markdown_parts(_read_skill(fname))


def _part_head(name: str, body: str, part: int, total: int) -> str:
    if total == 1:
        return f"<!-- section {name} ({_utf8_len(body):,} bytes) -->\n"
    return f"<!-- section {name} part {part} of {total} ({_utf8_len(body):,} bytes) -->\n"


def _skill_part_response(name: str, parts: list[str], part: int, call: Callable[[int], str]) -> str:
    """One part of a skill split by _split_markdown_parts: a head line, the body
    and, when more parts follow, a continuation line naming `call(part + 1)` —
    the exact next call in the tool the caller used (get_project_rules,
    get_cli_reference, get_sdk_reference). An out-of-range part raises a
    ValueError naming the valid range."""
    total = len(parts)
    if part < 1 or part > total:
        raise ValueError(
            f"Section '{name}' has {total} part(s); part={part} is out of range. "
            f"Use part=1..{total}."
        )
    body = parts[part - 1]
    tail = ""
    if part < total:
        tail = f"\n\n<!-- continues: {call(part + 1)} (part {part + 1} of {total}) -->\n"
    return _part_head(name, body, part, total) + body + tail


def _rules_section_index() -> str:
    rows = []
    for name, fname, desc in RULES_SECTIONS:
        text = _read_skill(fname)
        parts = len(_split_markdown_parts(text))
        how = f"section='{name}'" + (f", part=1..{parts}" if parts > 1 else "")
        rows.append(f"| {name} | {_utf8_len(text):,} | {parts} | {desc} | `get_project_rules({how})` |")
    others = sorted(
        p.stem for p in SKILLS_PATH.glob("*.md")
        if p.stem not in _RULES_SECTION_BY_NAME
    )
    return (
        "# SECTION INDEX — fetch on demand\n\n"
        f"Every answer of this tool stays at or under {RULES_SAFE_BYTES:,} UTF-8 bytes, head and "
        "continuation lines included, so it reaches the model inline (Claude Code saves an answer "
        "above 50,000 chars or 25,000 tokens to a file instead). Fetch one section per call; a "
        "section with more than one part needs one call per part, and each part names the next call.\n\n"
        "| Section | Bytes | Parts | What it holds | How to fetch |\n|---|---:|---:|---|---|\n"
        + "\n".join(rows)
        + "\n\nAlso fetchable by name (not one of the 16 sections): "
        + ", ".join(f"`{o}`" for o in others)
        + ".\n\n`get_project_rules(full=True)` returns the legacy one-shot concatenation of the 16 "
        f"sections ({_utf8_len(_rules_full_bundle()):,} bytes) — only for clients with no "
        "tool-output cap.\n"
    )


def _rules_next_step() -> str:
    rows = "\n".join(f"| {task} | {secs} |" for task, secs in RULES_NEXT_STEP)
    return (
        "# NEXT STEP — which sections to pull for your task\n\n"
        "The 2 core parts are NOT the full ruleset. Before you write code, pull the sections "
        "your task needs (one call per part):\n\n"
        "| Your task | Call `get_project_rules(section=...)` for |\n|---|---|\n"
        + rows
        + "\n\nMinimum for any code-writing task: `SYNTAX` + `COMPONENTS` + `FRANKABILITY`.\n"
    )


def _rules_md_split() -> tuple[str, list[tuple[str, str]], list[str]]:
    """RULES.md cut for the core, at call time — the skill file stays the single
    source of truth; nothing is hand-copied here. Returns the preamble, every
    STRICT rule as (heading, full text) in file order, and one index row per
    rule heading (STRICT ones in bold)."""
    text = _read_skill("RULES.md")
    lines = text.split("\n")
    heads = [i for i, l in enumerate(lines) if l.startswith("## Rule ")]
    if not heads:
        return text.rstrip(), [], []
    preamble = "\n".join(lines[: heads[0]]).rstrip()
    bounds = heads + [len(lines)]
    strict: list[tuple[str, str]] = []
    index_rows: list[str] = []
    for n, start in enumerate(heads):
        body_lines = lines[start: bounds[n + 1]]
        heading = body_lines[0][3:].strip()
        if "STRICT" in heading:
            index_rows.append(f"- **{heading}**")
            strict.append((heading, "\n".join(body_lines).rstrip()))
        else:
            index_rows.append(f"- {heading} — full text: `section='RULES'`")
    return preamble, strict, index_rows


def _frankability_checklist() -> str:
    """The tail of FRANKABILITY.md: placement quick-reference + generation checklists."""
    text = _read_skill("FRANKABILITY.md")
    marker = "\n## Quick reference"
    i = text.find(marker)
    tail = text[i + 1:] if i >= 0 else text
    return (
        "# FRANKABILITY — HARD CHECKLIST (from FRANKABILITY.md; full rule text: "
        "`section='FRANKABILITY'`)\n\n" + tail.rstrip()
    )


def _runtime_checked_line() -> str:
    """One line naming the smbls build the documented examples ran against.

    Read from skills/runtime-checked.json, which scripts/check-runtime-examples.sh
    writes only after the examples pass on a built smbls.
    """
    try:
        stamp = json.loads((SKILLS_PATH / "runtime-checked.json").read_text(encoding="utf-8"))
        version, checked = stamp["smbls"], stamp["checked"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return (
        f"Runtime: these rules were checked against smbls {version} ({checked}) by running "
        "their key examples on that build. On another smbls version, behaviour can differ.\n\n"
    )


_CORE_SEP = "\n\n---\n\n"
_CORE_CONTINUES = "\n\n<!-- continues: get_project_rules(part=2) (part 2 of 2) -->\n"


def _rules_core_parts() -> list[str]:
    """The core of the ruleset as exactly RULES_CORE_PARTS (2) answers, binding first.

    Part 1: a short header, the list of every STRICT rule heading (each marked
    with the part that holds its full text), the reuse directive, the
    frankability checklist, the RULES preamble, then the STRICT rules in
    RULES.md order, each whole, as many as fit in RULES_SAFE_BYTES; it ends with
    the call for part 2. Part 2: the remaining STRICT rules (binding too), then
    the reference: all rule headings, the SECTION INDEX and the NEXT STEP table.
    """
    preamble, strict, index_rows = _rules_md_split()
    fixed = [
        _builtin_directive(),
        _frankability_checklist(),
        "# RULES — PREAMBLE (from RULES.md)\n\n" + preamble,
    ]
    runtime = _runtime_checked_line()

    def part1(k: int) -> str:
        # k = how many STRICT rules part 1 holds in full. "(part 1)" and
        # "(part 2)" are the same length, so k does not change the list's size.
        holds = (
            'carries binding rules too — the STRICT rules marked "(part 2)" in the list below — '
            "and then the reference"
            if k < len(strict) else "holds the reference"
        )
        header = (
            "# SYMBOLS / DOMQL RULES — CORE, PART 1 OF 2\n\n"
            "The core of the mandatory ruleset comes in 2 parts; read both before you write code. "
            f"Part 2 (`get_project_rules(part=2)`) {holds}: all rule headings, the SECTION INDEX "
            "(every section, its size and parts) and the NEXT STEP table (which sections your task "
            "needs).\n\n"
            + runtime
            + "---\n\n"
        )
        listing = (
            f"# STRICT RULES — all {len(strict)} (from RULES.md; each in full in the part named)\n\n"
            + "\n".join(f"- (part {1 if i < k else 2}) {h}" for i, (h, _) in enumerate(strict))
        )
        blocks = [listing, *fixed]
        if k:
            blocks.append(
                "# RULES — STRICT RULES IN FULL (part 1 of 2)\n\n"
                + "\n\n".join(body for _, body in strict[:k])
            )
        return header + _CORE_SEP.join(blocks) + _CORE_CONTINUES

    k = 0
    while k < len(strict) and _utf8_len(part1(k + 1)) <= RULES_SAFE_BYTES:
        k += 1
    rest = strict[k:]
    header2 = (
        "# SYMBOLS / DOMQL RULES — CORE, PART 2 OF 2\n\n"
        + (
            "Binding: the STRICT rules below are as mandatory as those in part 1 "
            "(`get_project_rules()`). Then the reference: all rule headings, the SECTION INDEX "
            "and the NEXT STEP table.\n\n"
            if rest else
            "The reference: all rule headings, the SECTION INDEX and the NEXT STEP table. Part 1 "
            "(`get_project_rules()`) holds every STRICT rule in full.\n\n"
        )
        + "---\n\n"
    )
    blocks2 = []
    if rest:
        blocks2.append(
            "# RULES — STRICT RULES IN FULL (part 2 of 2)\n\n"
            + "\n\n".join(body for _, body in rest)
        )
    blocks2 += [
        "# RULES — ALL RULE HEADINGS (STRICT ones in bold: their full text is in the 2 core "
        "parts; the rest are in `section='RULES'`)\n\n" + "\n".join(index_rows),
        _rules_section_index(),
        _rules_next_step(),
    ]
    return [part1(k), header2 + _CORE_SEP.join(blocks2)]


def _rules_core_response(part: int) -> str:
    if part < 1 or part > RULES_CORE_PARTS:
        raise ValueError(
            f"The core has {RULES_CORE_PARTS} parts; part={part} is out of range. Use "
            "get_project_rules() for part 1 and get_project_rules(part=2) for part 2."
        )
    return _rules_core_parts()[part - 1]


def _rules_full_bundle() -> str:
    """Legacy one-shot concatenation of all 16 sections (several hundred thousand bytes,
    far above RULES_SAFE_BYTES — only for clients with no tool-output cap)."""
    return _builtin_directive() + "\n\n---\n\n" + "\n\n---\n\n".join(
        _read_skill(fname) for _, fname, _ in RULES_SECTIONS
    )


def _rules_section_response(raw_sections: str, part: int) -> str:
    names = [_normalize_section_name(s) for s in re.split(r"[,\s]+", raw_sections) if s.strip()]
    other_skills = {p.stem.upper(): p.name for p in SKILLS_PATH.glob("*.md")}
    resolved: list[tuple[str, list[str]]] = []
    for name in names:
        if name in _RULES_SECTION_BY_NAME:
            resolved.append((name, _rules_section_parts(name)))
        elif name in other_skills:
            resolved.append((name, _split_markdown_parts(_read_skill(other_skills[name]))))
        else:
            valid = ", ".join(n for n, _, _ in RULES_SECTIONS)
            extra = ", ".join(sorted(k for k in other_skills if k not in _RULES_SECTION_BY_NAME))
            raise ValueError(
                f"Unknown section '{name}'. Valid bundle sections: {valid}. "
                f"Other fetchable skills: {extra}. Call get_project_rules() with no "
                "arguments for part 1 of the core; part 2 (get_project_rules(part=2)) "
                "holds the section index."
            )
    if len(resolved) > 1:
        multi = [n for n, parts in resolved if len(parts) > 1]
        if multi:
            raise ValueError(
                f"Section(s) {', '.join(multi)} have more than one part and must be fetched "
                "alone: get_project_rules(section='<name>', part=N)."
            )
        out = _CORE_SEP.join(_part_head(n, parts[0], 1, 1) + parts[0] for n, parts in resolved)
        if _utf8_len(out) > RULES_SAFE_BYTES:
            sizes = ", ".join(f"{n}={_utf8_len(parts[0]):,}" for n, parts in resolved)
            raise ValueError(
                f"Requested sections total {_utf8_len(out):,} bytes, above the "
                f"{RULES_SAFE_BYTES:,}-byte cap ({sizes}). Fetch them one call at a time."
            )
        return out
    name, parts = resolved[0]
    return _skill_part_response(
        name, parts, part, lambda n: f"get_project_rules(section='{name}', part={n})"
    )


@mcp.tool(structured_output=False)
def get_project_rules(section: str = "", part: int = 1, full: bool = False) -> str:
    """ALWAYS call this first before any generate_* tool — the mandatory Symbols.app rules.

    The CORE comes in 2 parts. Read both before you write code:
      get_project_rules()        → part 1: the list of every STRICT rule (each marked
                                   with the part that holds its full text), the
                                   built-in-reuse directive, the FRANKABILITY hard
                                   checklist, the RULES.md preamble (canonical-syntax
                                   table, flat API) and the first STRICT rules in full
      get_project_rules(part=2)  → part 2: the remaining STRICT rules in full (binding
                                   too), every rule heading, a SECTION INDEX (all 16
                                   sections, sizes, parts, how to fetch) and a NEXT
                                   STEP table (which sections your task needs)
    Every answer of this tool is at most 45,000 UTF-8 bytes, head and continuation
    lines included: Claude Code saves a longer answer (over 50,000 chars or 25,000
    tokens) to a file, and the text never reaches the model. An answer with a next
    part ends with the exact call for it.

    Then fetch sections on demand, one call per part:
      get_project_rules(section="SYNTAX")              → DOMQL v3.14 syntax reference, part 1
      get_project_rules(section="COMPONENTS")          → built-in component catalog
      get_project_rules(section="RULES", part=2)       → large sections come in parts
      get_project_rules(section="FRANKABILITY_CATALOG")
    Sections: FRAMEWORK, DESIGN_SYSTEM, RULES, COMPONENTS, DEFAULT_COMPONENTS, SYNTAX,
    PATTERNS, SNIPPETS, SHARED_LIBRARIES, WORKSPACE, FRANKABILITY, FRANKABILITY_CATALOG,
    FRANK_FIX_WORKFLOW, COMMON_MISTAKES, LEARNINGS, DEFAULT_PROJECT (case-insensitive,
    `.md` optional; several one-part sections may be comma-separated if they fit the cap
    together). Unknown section names and parts out of range raise a clear error.

    full=True returns the legacy one-shot concatenation of all 16 sections (several
    hundred thousand bytes). Use it ONLY on a client with no tool-output cap — Claude
    Code saves it to a file and the rules never reach the model.

    Minimum for any code-writing task: both core parts + SYNTAX + COMPONENTS + FRANKABILITY.
    Violations cause silent failures — black page, nothing renders, or a working app
    with degraded UX you'll later have to rebuild. The single most-violated rule is
    reusing built-in components: a bare `Avatar: {}` renders the canonical built-in.
    """
    if full:
        return _rules_full_bundle()
    if section and section.strip():
        return _rules_section_response(section, part)
    return _rules_core_response(part)


@mcp.tool()
async def search_symbols_docs(
    query: str,
    max_results: int = 3,
) -> str:
    """Search the Symbols documentation knowledge base for relevant information.

    Ranked by section: every skill file is split at its headings, and the
    sections that hold the most of the query — option names (`camelCase`,
    `dotted.paths`, `snake_case`) weigh most and must be present, headings
    count again, words found in every file weigh little — come back first,
    at most two per file. Each result: file, section heading path, line,
    score, snippet.

    Args:
        query: Natural language search query about Symbols/DOMQL. Name the
            option exactly (`prepareDesignSystem`, `fetch.early`) for the
            best match.
        max_results: Maximum number of results to return (1-5).
    """
    results = _DOCS_INDEX.search(query, max_results)
    if results:
        return json.dumps(results, indent=2, ensure_ascii=False)
    return f"No results found for '{query}'. Try a different search term."


# The skills each generate_* / convert_* tool gives as its context, in read
# order. Inlined, each set is several hundred thousand bytes — far above
# RULES_SAFE_BYTES — so the default answer names the get_project_rules calls
# that serve them (_context_section); full=True inlines them in one answer.
# bin/symbols-mcp.cjs uses the same lists (this server is canonical).
GENERATE_COMPONENT_SKILLS = (
    "FRAMEWORK.md", "DESIGN_SYSTEM.md", "RULES.md", "COMMON_MISTAKES.md", "COMPONENTS.md",
    "SYNTAX.md", "MODERN_STACK.md", "FRANKABILITY.md", "COOKBOOK.md", "DEFAULT_PROJECT.md",
)
GENERATE_PAGE_SKILLS = (
    "FRAMEWORK.md", "DESIGN_SYSTEM.md",
    "RULES.md", "COMMON_MISTAKES.md", "PROJECT_STRUCTURE.md", "SHARED_LIBRARIES.md", "WORKSPACE.md",
    "MODERN_STACK.md", "FRANKABILITY.md",
    "PATTERNS.md", "SNIPPETS.md", "COMPONENTS.md", "DEFAULT_PROJECT.md",
)
CONVERT_REACT_SKILLS = (
    "FRAMEWORK.md", "DESIGN_SYSTEM.md", "RULES.md", "MIGRATION.md", "SYNTAX.md",
    "MODERN_STACK.md", "FRANKABILITY.md", "COMPONENTS.md", "LEARNINGS.md", "DEFAULT_PROJECT.md",
)
CONVERT_HTML_SKILLS = (
    "FRAMEWORK.md", "DESIGN_SYSTEM.md", "RULES.md", "SYNTAX.md", "MODERN_STACK.md",
    "FRANKABILITY.md", "COMPONENTS.md", "SNIPPETS.md", "LEARNINGS.md", "DEFAULT_PROJECT.md",
)
# What every generate_* / convert_* answer lists under "Before you write code",
# after the 2 core parts: the NEXT STEP table's minimum for any code-writing
# task. convert_react adds the migration guide. Every other skill of the tool's
# list goes under "When the task needs it", one line each.
BEFORE_CODE_SKILLS = ("SYNTAX.md", "COMPONENTS.md", "FRANKABILITY.md")
CONVERT_REACT_BEFORE_CODE = BEFORE_CODE_SKILLS + ("MIGRATION.md",)
# The line every answer that names calls carries, word for word.
SKIP_CALL_LINE = "Skip a call that you already made in this session."


def _part_calls(fname: str) -> list[tuple[str, str]]:
    """(call, what it serves) for every part of one skill, from the splitter at
    call time. A missing skill file has no calls."""
    if not (SKILLS_PATH / fname).exists():
        return []
    name = fname[:-3]
    total = len(_split_markdown_parts(_read_skill(fname)))
    if total == 1:
        return [(f"get_project_rules(section='{name}')", fname)]
    return [
        (f"get_project_rules(section='{name}', part={i})", f"{fname}, part {i} of {total}")
        for i in range(1, total + 1)
    ]


def _context_calls(skills: tuple[str, ...]) -> list[tuple[str, str]]:
    """(call, what it serves): the 2 core parts, then every part of each skill
    in `skills`, in order — the "Before you write code" calls."""
    calls = [
        ("get_project_rules()", f"the core, part 1 of {RULES_CORE_PARTS}"),
        ("get_project_rules(part=2)", f"the core, part 2 of {RULES_CORE_PARTS}"),
    ]
    for fname in skills:
        calls.extend(_part_calls(fname))
    return calls


def _numbered_calls(calls: list[tuple[str, str]]) -> str:
    return "\n".join(f"{i}. `{call}` — {what}" for i, (call, what) in enumerate(calls, 1))


def _skill_desc(fname: str) -> str:
    """One line on what a skill holds: its RULES_SECTIONS description, else the
    skill file's own `# ` title (the skill file stays the source of truth)."""
    entry = _RULES_SECTION_BY_NAME.get(fname[:-3])
    if entry:
        return entry[1]
    for line in _read_skill(fname).split("\n"):
        if line.startswith("# "):
            return line[2:].strip()
    return fname


def _skill_line(fname: str) -> str:
    """One line per skill: its name, its parts and bytes, what it holds, and its
    first exact call (each part names the next)."""
    name = fname[:-3]
    text = _read_skill(fname)
    total = len(_split_markdown_parts(text))
    size = f"{total} part{'s' if total > 1 else ''}, {_utf8_len(text):,} bytes"
    call = (
        f"Call: `get_project_rules(section='{name}')`." if total == 1
        else f"First call: `get_project_rules(section='{name}', part=1)`."
    )
    return f"- `{name}` ({size}): {_skill_desc(fname)}. {call}"


def _skill_lines(skills: tuple[str, ...]) -> str:
    return "\n".join(_skill_line(f) for f in skills if (SKILLS_PATH / f).exists())


def _context_section(title: str, before: tuple[str, ...], skills: tuple[str, ...]) -> str:
    """The Context section of a generate_* / convert_* answer, instead of the
    context itself: "Before you write code" — every call for the 2 core parts
    and every part of `before`; "When the task needs it" — one line per other
    skill of `skills`, in their order."""
    later = tuple(f for f in skills if f not in before)
    return (
        f"## Context — {title}\n\n"
        f"{SKIP_CALL_LINE}\n\n"
        "The context is not inlined: in one answer it is far above what a client passes to the "
        "model inline. On a client with no tool-output cap, call this tool again with `full=True` "
        "to get it in one answer.\n\n"
        "### Before you write code\n\n"
        f"{_numbered_calls(_context_calls(before))}\n\n"
        "### When the task needs it\n\n"
        "Fetch a skill when the task needs it. Each part names the next call.\n\n"
        f"{_skill_lines(later)}\n"
    )


# The reference skills detect_environment names for each environment it
# detects (it inlined them before: up to 61,071 bytes per answer).
DETECT_ENVIRONMENT_SKILLS = {
    "local_project": ("PROJECT_STRUCTURE.md", "SHARED_LIBRARIES.md"),
    "cdn": ("RUNNING_APPS.md",),
    "json_runtime": ("RUNNING_APPS.md",),
    "remote_server": ("RUNNING_APPS.md",),
    "unknown": ("RUNNING_APPS.md",),
}


def _references_block(skills: tuple[str, ...]) -> str:
    """The reference skills of an answer, named instead of inlined: one line
    each (its parts and bytes, what it holds, its first call)."""
    return (
        "### References\n\n"
        f"{SKIP_CALL_LINE}\n\n"
        "The reference files are not inlined. Fetch the ones the task needs. Each part names the "
        "next call.\n\n"
        f"{_skill_lines(skills)}\n"
    )


def _playbook_block() -> str:
    """audit_component(include_playbook=True): the AUDIT.md playbook, named
    instead of inlined: every get_project_rules call for it, in order.
    AUDIT.md alone is close to RULES_SAFE_BYTES, so a report with a few
    findings put the inlined answer over it."""
    return (
        "\n---\n\n## Audit Playbook (AUDIT.md)\n\n"
        f"{SKIP_CALL_LINE}\n\n"
        "The playbook is not inlined. Make these calls, in this order:\n\n"
        f"{_numbered_calls(_part_calls('AUDIT.md'))}\n"
    )


@mcp.tool(structured_output=False)
def generate_component(
    description: str,
    component_name: str = "MyComponent",
    full: bool = False,
) -> str:
    """Generate a Symbols.app DOMQL component from a description.

    Returns the task frame (description, name, the STRICT requirements) and a
    Context section that names the `get_project_rules` calls for the rules,
    syntax reference, component catalog, cookbook examples and default library
    reference, in two groups. "Before you write code": every call for the 2
    core parts, SYNTAX, COMPONENTS and FRANKABILITY. "When the task needs it":
    one line per other skill (its parts and bytes, what it holds, its first
    call; each part names the next). Inlined, that context is several hundred
    thousand bytes, above what a client passes to the model inline (Claude Code
    saves an answer over 50,000 chars to a file). Skip a call that you already
    made in this session. The calling LLM uses this context to generate a
    correct, compliant component.

    Args:
        description: What the component should do and look like.
        component_name: PascalCase name for the component.
        full: Inline the whole context in this one answer instead of the calls.
            Only for a client with no tool-output cap. Default False.
    """
    frame = f"""# Generate Component: {component_name}

## Description
{description}

## Requirements (STRICT — read FRAMEWORK.md and DESIGN_SYSTEM.md before generating)

### Identity & syntax
- Named export: `export const {component_name} = {{ ... }}`. Plain object — never function/class.
- Flat element API: props on the element (no `props: {{}}` wrapper). Event handlers flat top-level (`onClick`, `onInit`, NEVER `on: {{}}`). Reactive prop functions take `(el, s)` — NEVER `({{ props, state }})`.
- ⚠️ **PascalCase child keys ONLY** — lowercase keys (`h1:`, `nav:`, `form:`, `hgroup:`) NEVER render. #1 cause of "missing content" (Rule 6).
- NO imports between project files — PascalCase keys auto-extend registered components, functions called via `el.call('fnName', …)` (Rule 2/8/33).

### Reusability — MANDATORY (Rule 6 / Rule 61)
- **Auto-extend by key.** A key that names a registered component IS that component when it has no `extends`: `Navbar: {{}}`, not `Navbar: {{ extends: 'Navbar' }}`. Multi-instance → `Navbar_1`, `Navbar_2` (the part before `_` auto-extends; never `Navbar1`). A key WITH `extends` is a role name, and that is right (`SidebarNav: {{ extends: 'Navbar' }}`, `TabHome: {{ extends: 'Button' }}`) — unless the name misleads: it names a DIFFERENT registered component (`Title: {{ extends: 'PageHeaderTitle' }}`), or it is an HTML tag name, a generic word or a placeholder (`Header`, `Row`, `Foo`). Name it for its role; never rename it to the base. Other forms: multi-base composition (`extends: ['Hgroup', 'Form']`) and nested-child chains (`extends: 'AppShell > Sidebar'`).
- **Extract every duplicated shape** to `components/<Name>.js`. Repeated PascalCase blocks = candidates for extraction.
- For lists/groups of similar children → `childExtends: 'Name'` (+ `childrenAs: 'state'` if data-driven; preferred for reusability).
- For shared per-child overrides → `childProps: {{ … }}` on the parent.
- NEVER inline-object `childExtends: {{ tag: 'button', ... }}` — must be a quoted string referencing a registered component (frank serialization breaks otherwise).

### Design system — STRICT (Rules 27/28)
- ALL values MUST use design system tokens. ZERO px, ZERO hex/rgb/hsl, ZERO raw ms.
- **Sequence families share letter alphabets but NOT values.** Typography (`fontSize`), spacing (`padding`/`margin`/`gap`/`width`/`height`/etc.), and timing (`transition` duration) each generate their own sequence from `{{ base, ratio }}`. `fontSize: 'B'` ≈ 25px, `padding: 'B'` ≈ 26px, `transition: 'B'` ≈ 200ms — same letter, different values per family. There are NO custom-named spacing/typography/timing tokens — only the generated sequence + sub-tokens (`A1`, `A2`, `B1`, etc.).
- Name-based families: colors (`'primary'`, `'surface'`, `'gray.5'`, `'blue.7'`, `'gray+20'`), themes, gradients, shadows, icons.
- Color modifiers: `.N` is alpha (`'white.5'` = 50% opacity), `+N` lightens, `-N` darkens (both lightness, NOT raw RGB), `=N` absolute lightness %.
- **Icons (Rule 29 / Rule 62 — CRITICAL):** ALWAYS render via the `Icon` component referencing `designSystem.icons` by name (`{{ extends: 'Icon', icon: 'name' }}`). NEVER `html: '<svg ...>'` (BANNED — bypasses design system, breaks Brender SSR, breaks theme color resolution, breaks sprite deduping). NEVER `tag: 'svg'`, NEVER `tag: 'path'` / `tag: 'circle'` / `tag: 'rect'`. NEVER `extends: 'Svg'` for an icon (`Svg` is reserved for non-icon backgrounds). Every SVG, no exceptions, lives in `designSystem/icons.js`.

### Modern stack — MANDATORY
- **Polyglot (Rule 48):** All user-facing text via `'{{{{ key | polyglot }}}}'` template (reactive). Imperative: `(el) => el.call('polyglot', 'key')`. **NO `t` or `tr` function exists** — only `polyglot`. No exceptions for short strings (Submit/OK/Cancel/Loading).
- **Fetch (Rule 47):** Declarative `fetch:` prop (`@symbo.ls/fetch`). NEVER `window.fetch`/`axios` in components.
- **Helmet (Rule 49):** Page-level `metadata: {{ title, description, ... }}`. NEVER `document.title = …`.
- **Router (Rule 42):** `el.router(path, el.getRoot())`. NEVER `window.location.*`.
- **Theme (Rule 50):** `changeGlobalTheme(theme, targetConfig?)` imported from `smbls`. NEVER `setAttribute('data-theme', …)`.

### DOM manipulation — BANNED (Rules 30/32/40)
- NEVER: `document.querySelector`, `getElementById`, `addEventListener`, `classList.toggle`, `innerHTML =`, `setAttribute`, `parentNode` traversal, `el.node.style.X = …`, `XMLHttpRequest`, `EventSource`/`WebSocket` at top level.
- Element traversal: `el.lookdown('Key')`, `el.lookup('Key')`, `el.lookdownAll('Key')`, `el.getRoot()` — NEVER browser DOM queries.

### Conditional rendering / animation
- For tabs/views use `show:`/`hide:` (keeps in DOM). For conditional content use `if:` (removes from DOM, **destructive — kills CSS transitions, focus, scroll, video playback**).
- Use `.isX` + `'.isX'` block for grouped conditional CSS (fully reactive — block re-applies when `isX` state changes).

### Layout
- `flow:` / `align:` are valid shorthands (`flow: 'y'` ≡ `flexFlow: 'column'`).
- Built-in atoms (Box, Flex, Grid, Hgroup, Form, Text, Img, Iframe, Svg, Picture, Video, Link, Button, Input, etc.) auto-apply when key matches — NEVER `extends: 'Flex'` / `'Box'` / `'Text'` (just name the key `Flex: {{...}}` etc.).
- Include responsive breakpoints (`@tabletS`, `@mobileL`, `@dark`, `@light`).

### Aesthetics
- Follow modern UI/UX: visual hierarchy, confident typography, minimal cognitive load.

"""
    title = "Rules, Syntax & Examples"
    if full:
        return frame + f"## Context — {title}\n\n" + _read_skills(*GENERATE_COMPONENT_SKILLS)
    return frame + _context_section(title, BEFORE_CODE_SKILLS, GENERATE_COMPONENT_SKILLS)


@mcp.tool(structured_output=False)
def generate_page(
    description: str,
    page_name: str = "home",
    full: bool = False,
) -> str:
    """Generate a Symbols.app DOMQL page with routing + helmet metadata + fetch integration.

    Returns the task frame (description, name, the STRICT requirements) and a
    Context section that names the `get_project_rules` calls for the rules,
    project structure, patterns, snippets and default library reference, in two
    groups. "Before you write code": every call for the 2 core parts, SYNTAX,
    COMPONENTS and FRANKABILITY. "When the task needs it": one line per other
    skill (its parts and bytes, what it holds, its first call). Inlined, that
    context is several hundred thousand bytes, above what a client passes to
    the model inline. Skip a call that you already made in this session.

    Args:
        description: What the page should contain and do.
        page_name: camelCase name for the page (used in route map).
        full: Inline the whole context in this one answer instead of the calls.
            Only for a client with no tool-output cap. Default False.
    """
    frame = f"""# Generate Page: {page_name}

## Description
{description}

## Requirements (STRICT — read FRAMEWORK.md and DESIGN_SYSTEM.md before generating)

### Identity & registration
- Export: `export const {page_name} = {{ ... }}`, extending `'Page'` (NEVER `'Flex'` / `'Box'`).
- Add to `pages/index.js` route map: `'/{page_name}': {page_name}`. (`pages/index.js` is the ONLY file allowed to import siblings.)
- Page is a plain object composing components by PascalCase key — no imports between project files.

### Syntax (same rules as components)
- Flat element API; reactive prop functions `(el, s)`; flat `onX` events; lowercase child keys NEVER render.
- NO `props: {{}}` / `on: {{}}` / `({{ props, state }})` destructured signatures.

### Reusability — MANDATORY (Rule 6 / Rule 61)
- **Auto-extend by key.** A key that names a registered component IS that component when it has no `extends` (`Navbar: {{}}`). Multi-instance → `Navbar_1`, `Navbar_2`. A key WITH `extends` is a role name (`SidebarNav: {{ extends: 'Navbar' }}`) — right unless it names a different registered component or is a tag name, a generic word or a placeholder (`Header`, `Row`, `Foo`): name it for its role, never rename it to the base.
- Extract every duplicated shape across pages to `components/<Name>.js`. NEVER duplicate inline.
- `childExtends: 'Name'` for lists/groups; `childProps: {{ … }}` for shared per-child overrides.

### Design system — STRICT
- ALL values from design system tokens. ZERO px, hex, rgb, hsl, raw durations.
- **Icons (Rule 29 / Rule 62 — CRITICAL):** every SVG goes in `designSystem/icons.js` and is rendered via `{{ extends: 'Icon', icon: 'name' }}`. NEVER `html: '<svg ...>'`, NEVER `tag: 'svg'` / `tag: 'path'`, NEVER `extends: 'Svg'` for an icon.

### Modern stack — MANDATORY
- **Helmet (Rule 49):** `metadata: {{ title, description, 'og:image', ... }}` (or `metadata: (el, s) => ({{ ... }})` for dynamic). NEVER `document.title = …`.
- **Fetch (Rule 47):** Declarative `fetch: {{ from: 'table', cache: '5m', ... }}` (or array for parallel). Configure adapter once in `config.js`: `db: {{ adapter: 'supabase', url, key }}`. NEVER `window.fetch`/`axios`.
- **Polyglot (Rule 48):** ALL user-facing text via `'{{{{ heading | polyglot }}}}'` template. Imperative: `el.call('polyglot', 'key')`. NO `t` or `tr` function — only `polyglot`.
- **Router (Rule 42):** `el.router(path, el.getRoot())`. NEVER `window.location`. Param routes (`/blog/:id`) populate `state.params`.
- **Theme (Rule 50):** `changeGlobalTheme(theme, targetConfig?)` imported from `smbls`. NEVER `setAttribute('data-theme')`.

### DOM bans (Rules 30/40/42)
- NEVER `document.*`, `addEventListener`, `classList`, `innerHTML`, `setAttribute`, `parentNode`, `el.node.style.X = …`, `XMLHttpRequest`, raw `EventSource`/`WebSocket`.

### Conditional rendering
- Tabs/views: `show:` / `hide:` (keeps in DOM). Conditional content: `if:` (removes from DOM — destructive: kills CSS transitions, focus, scroll, video).
- Grouped reactive CSS: `isX: (el, s) => …` + `'.isX': {{ … }}` block (re-applies when state changes).

### Layout / responsive
- `flow:` / `align:` valid; built-in atoms auto-apply by key. Responsive breakpoints `@tabletS`, `@mobileL`, `@dark`, `@light`.

"""
    title = "Rules, Structure, Patterns & Snippets"
    if full:
        return frame + f"## Context — {title}\n\n" + _read_skills(*GENERATE_PAGE_SKILLS)
    return frame + _context_section(title, BEFORE_CODE_SKILLS, GENERATE_PAGE_SKILLS)


@mcp.tool(structured_output=False)
def convert_react(source_code: str, full: bool = False) -> str:
    """Convert React/JSX code to Symbols.app DOMQL.

    Provide React component code and receive the conversion frame (the source,
    the STRICT conversion rules) and a Context section that names the
    `get_project_rules` calls for the migration guide, syntax reference, rules
    and examples, in two groups. "Before you write code": every call for the 2
    core parts, SYNTAX, COMPONENTS, FRANKABILITY and MIGRATION. "When the task
    needs it": one line per other skill (its parts and bytes, what it holds, its
    first call). Inlined, that context is several hundred thousand bytes, above
    what a client passes to the model inline. Skip a call that you already made
    in this session.

    Args:
        source_code: The React/JSX source code to convert.
        full: Inline the whole context in this one answer instead of the calls.
            Only for a client with no tool-output cap. Default False.
    """
    frame = f"""# Convert React → Symbols DOMQL

## Source Code to Convert
```jsx
{source_code}
```

## Conversion Rules (DOMQL — STRICT)
- Function/class components → plain object exports (`export const X = {{ ... }}`)
- JSX → nested object children (PascalCase keys auto-extend registered components)
- import/export between project files → REMOVE (reference by string key, call functions via `el.call('fn', …)`)
- useState → `state: {{ key: val }}`; updates via `s.update({{ key: newVal }})`
- useReducer → `s.apply(fn)` / `s.applyFunction(fn)`
- useEffect mount → `onInit` (before DOM) or `onRender` (after DOM). For data-loading effects, prefer the declarative `fetch:` prop (Rule 47).
- useEffect deps → `onStateUpdate(changes, el, s, ctx)` or signal-based reactive prop functions (the framework auto-tracks reads).
- useMemo / useCallback → not needed; reactive prop functions are memoized by signal subscription.
- props → flat on the component (NO `props: {{}}` wrapper — FORBIDDEN)
- onClick={{handler}} → `onClick: (e, el, s) => {{ … }}` (flat top-level, NEVER `on: {{ click }}`)
- className / styled-components → DOMQL CSS-in-props with **design system tokens only** (Rule 27/28). ZERO px, hex, rgb, hsl.
- .map() → `children: (el, s) => s.items, childExtends: 'ItemName', childrenAs: 'state'`
- conditional rendering → `if: (el, s) => boolean` (removes from DOM) or `show:`/`hide:` (keeps in DOM, for tabs)
- React.Fragment / `<>...</>` → not needed; just nest object keys.
- React Router `<Link>` / `useNavigate()` → `extends: 'Link'` with `href`; programmatic navigation via `el.router(path, el.getRoot())` (Rule 41/42)
- React Helmet / Next `<Head>` → page-level `metadata: {{ title, description, ... }}` via @symbo.ls/helmet (Rule 49)
- fetch / axios / SWR / TanStack Query → declarative `fetch: {{ from, cache, transform, … }}` via @symbo.ls/fetch (Rule 47). Caching/dedup/retry/refetch-on-focus are built in — DO NOT reimplement them.
- i18next / react-intl → `@symbo.ls/polyglot` with `'{{{{ key | polyglot }}}}'` template, `el.call('polyglot', 'key')`, `el.call('setLang', 'ka')` (Rule 48)
- localStorage state → state + fetch plugin's `local` adapter, or polyglot's `setLang` for language. NEVER raw `localStorage.setItem` in components.
- Theme switcher / dark mode → `changeGlobalTheme()` from @symbo.ls/scratch (Rule 50). NEVER `setAttribute('data-theme', …)` directly.
- **MANDATORY: ALL values MUST use design system tokens** — ZERO px values, ZERO hex colors, ZERO rgb/hsl
- Use `Icon` component for SVGs — never inline SVG markup, never `tag: 'svg'` (Rule 29)
- NO direct DOM manipulation — banned: `document.*`, `addEventListener`, `classList`, `innerHTML`, `setAttribute`, `el.node.style.X = …`, `parentNode`/`children` traversal (Rule 30/32/40)

"""
    title = "Migration Guide, Syntax & Rules"
    if full:
        return frame + f"## Context — {title}\n\n" + _read_skills(*CONVERT_REACT_SKILLS)
    return frame + _context_section(title, CONVERT_REACT_BEFORE_CODE, CONVERT_REACT_SKILLS)


@mcp.tool(structured_output=False)
def convert_html(source_code: str, full: bool = False) -> str:
    """Convert raw HTML/CSS to Symbols.app DOMQL components.

    Provide HTML code and receive the conversion frame (the source, the STRICT
    conversion rules) and a Context section that names the `get_project_rules`
    calls for the component catalog, syntax reference and design system tokens,
    in two groups. "Before you write code": every call for the 2 core parts,
    SYNTAX, COMPONENTS and FRANKABILITY. "When the task needs it": one line per
    other skill (its parts and bytes, what it holds, its first call). Inlined,
    that context is several hundred thousand bytes, above what a client passes
    to the model inline. Skip a call that you already made in this session.

    Args:
        source_code: The HTML/CSS source code to convert.
        full: Inline the whole context in this one answer instead of the calls.
            Only for a client with no tool-output cap. Default False.
    """
    frame = f"""# Convert HTML → Symbols DOMQL

## Source Code to Convert
```html
{source_code}
```

## Conversion Rules (DOMQL — STRICT)
- `<div>` with flex/grid → drop the wrapper; use `flow: 'x'`/`flow: 'y'` (replaces `extends: 'Flex'`) or `display: 'grid'` directly. Plain wrappers don't need `extends: 'Box'`.
- `<span>`, `<p>`, `<h1>`-`<h6>` → keep semantic via `tag` (`P`, `H1`–`H6` exist as default-library components).
- `<a>` → `extends: 'Link'` with `href` at root (NEVER inside `attr: {{}}`). For SPA navigation: `onClick: (e, el) => {{ e.preventDefault(); el.router(href, el.getRoot()) }}`.
- `<button>` → `extends: 'Button'` (supports `icon` + `text`).
- `<input>` → `Input`, `Radio`, `Checkbox` based on type. Standard HTML attrs (placeholder, type, name, value, disabled) flat at root — NOT inside `attr: {{}}`.
- `<img>` → `Img` (or `Picture` containing `Img`; `<picture>` does NOT support `src`).
- `<form>` → `Form` (or `tag: 'form'`).
- `<ul>`/`<ol>` + `<li>` → `children` array + `childExtends: 'ItemName'`.
- CSS classes → flatten as CSS-in-props on the component (no className prop).
- CSS px values → design-system sequence tokens. **`fontSize` uses the typography sequence; `padding`/`margin`/`gap`/`width`/`height`/etc. use the spacing sequence; `transition` duration uses the timing sequence — same letters, DIFFERENT values per family.** Default mappings: spacing `A`≈16px, `B`≈26px, `C`≈42px (golden ratio); typography `A`≈16px, `B`≈20px, `C`≈25px (major-third). Sub-tokens (`Z1`, `Z2`, `A1`, `A2`, etc.) are minor increments within each family. NO custom-named spacing tokens.
- CSS colors → theme color tokens (`primary`, `surface`, `gray.5`, `blue+20`, `white.7`). NEVER hex/rgb/hsl.
- Durations → `designSystem.timing` tokens.
- Media queries → `@tabletS`, `@mobileL`, `@screenS`, `@dark`, `@light` (NEVER chain selectors — Rule 44).
- id/class attributes → not needed (PascalCase keys serve as identifiers; cases.js handles conditional classes).
- inline styles → flatten as component properties (or `style: {{…}}` only for raw CSS escape hatches).
- `<style>` blocks → distribute to component-level CSS-in-props.
- `<svg>` icons → `Icon` component + `designSystem/icons` — NEVER `tag: 'svg'`, NEVER inline SVG markup, NEVER nest `<path>` (Rule 29).
- Hardcoded user-facing text → polyglot `'{{{{ key | polyglot }}}}'` template (Rule 48).
- jQuery / vanilla JS event listeners → flat `onClick`/`onInput`/`onSubmit` props on the element. NO `addEventListener`.
- Hardcoded data fetches → declarative `fetch:` prop via @symbo.ls/fetch (Rule 47).
- `<head>` `<title>`, `<meta>` → page/app-level `metadata: {{…}}` via @symbo.ls/helmet (Rule 49).
- **MANDATORY: ALL values MUST use design system tokens** — ZERO px values, ZERO hex colors, ZERO rgb/hsl, ZERO raw durations.
- NO direct DOM manipulation — all structure via DOMQL declarative syntax (Rule 30/32/40).

"""
    title = "Syntax, Components & Design System"
    if full:
        return frame + f"## Context — {title}\n\n" + _read_skills(*CONVERT_HTML_SKILLS)
    return frame + _context_section(title, BEFORE_CODE_SKILLS, CONVERT_HTML_SKILLS)


@mcp.tool(structured_output=False)
def audit_component(component_code: str, include_playbook: bool = False, file_path: str = "") -> str:
    """Inline VALIDATOR for a single Symbols/DOMQL file (component, page, function, …).

    Runs the @symbo.ls/frank-audit rules (flat element API, signal reactivity, design
    system tokens, declarative fetch/polyglot/helmet/router, no DOM manipulation, Rule 62
    icon ban, …) against an in-memory string of code. Returns a tight report with
    violations + warnings. It also warns on four STRICT shape rules: one condition
    repeated across 3+ CSS props (Rule 19 — use isX + '.isX'), an interactive element
    with ':hover' but no ':active' (Rule 65), a state-driven `if:` on an element in
    flow beside siblings (Rule 66 — keep it mounted, toggle visibility), a built-in
    Button call site overriding padding / height (Rule 68).

    Pass `file_path` so the rules that depend on the file's folder apply where the file
    really lives: a `functions/` file is not a component (no FA903 "exported as a
    function", no FA009 file-name check), `pages/` files get the page rules, a file
    outside every frank folder gets FA006. Without it the code is audited as a component,
    `components/<FirstExport>.js`. Project-level checks (the folder's `index.js`
    re-exports the file, `context.js` exists) need the whole project and are not reported
    here — run `bin/symbols-audit <symbols-dir>` for those.

    Use this:
    - During generation, to verify a freshly-generated file before saving
    - In any client without shell access (claude.ai web, hosted MCP) where the CLI
      is unreachable
    - On a single file's contents, not a whole project

    Adjacent tools — call these for different scopes:
    - `audit_project()` — returns the MULTI-PHASE PROJECT AUDIT PLAYBOOK (instructions
      for the agent to follow). Use when the user asks for a full project audit.
    - `bin/symbols-audit <symbols-dir>` (CLI, ships with this package) — the same rules
      across an entire project. Use during the playbook's static-audit phase.

    By default returns ONLY the findings (≈1–2K chars). Pass `include_playbook=True`
    when you don't already have the AUDIT.md playbook: the answer then also names the
    `get_project_rules` calls that fetch it (every part, in order). It does not inline it.

    Args:
        component_code: The JavaScript/DOMQL source string to validate.
        include_playbook: Append the `get_project_rules` calls for the audit playbook
                          (AUDIT.md, every part, in order) to the response; the playbook
                          itself is not inlined. Default False. Default agents should NOT
                          set this — call `audit_project()` separately if the playbook is
                          needed.
        file_path: Where the file lives, relative to the project's symbols folder:
                   'functions/listQuerySet.js', 'components/SiteCover.js',
                   'pages/main.js', 'designSystem/color.js', 'app.js', 'state.js'.
                   A folder ('functions/') names the kind and the file takes the
                   name of its first export. An absolute path works too (read
                   against the project's symbols.json `dir`). A file in a lazy
                   route group's folder ('admin/components/AdminTable.js') is
                   audited by its path inside the group. Empty → a component.
    """
    result = _add_structural_findings(_audit_code(component_code, file_path), component_code)
    audited = result.get("file") or "components/Inline.js"

    output = f"""# Audit Report

Audited as: `{audited}` (frank slot: {_frank_slot(audited)})
"""
    if result.get("note"):
        output += f"{result['note']}\n"
    if result.get("structural_note"):
        output += f"{result['structural_note']}\n"
    if not (file_path or "").strip():
        output += (
            "No `file_path` given, so the code was audited as a component. Pass "
            "`file_path` (e.g. 'functions/listQuerySet.js') when it lives elsewhere.\n"
        )
    output += f"""
## Summary
{result['summary']}
Passed: {'Yes' if result['passed'] else 'No'}

## Violations (Errors)
"""
    if result["violations"]:
        for v in result["violations"]:
            output += f"- **Line {v['line']}**: {v['message']}\n"
    else:
        output += "No violations found.\n"

    output += "\n## Warnings\n"
    if result["warnings"]:
        for w in result["warnings"]:
            output += f"- **Line {w['line']}**: {w['message']}\n"
    else:
        output += "No warnings.\n"

    if result["violations"]:
        output += """
## MANDATORY ACTION

**Every violation above MUST be fixed to 100%. There is NO concept of "known debt", "accepted violations", or "95% fixed" in Symbols. ALL violations must reach 100% resolution — zero exceptions. Do NOT label any violation as "known debt" or defer it. Rewrite every occurrence using proper DOMQL syntax.**

"""

    output += "\n## Next steps\n"
    output += "- Project-level checks (each folder's `index.js` re-exports its files, `context.js` exists, lazy group folders) need the whole project: run `bin/symbols-audit <symbols-dir>`.\n"
    output += "- For a full project audit (filesystem-wide regex + chrome-mcp UI tests + iteration to convergence), call `audit_project()` to get the playbook.\n"
    output += "- For the framework rules in detail, call `get_project_rules()`.\n"

    if include_playbook:
        output += _playbook_block()

    return output


@mcp.tool()
async def audit_and_fix_frankability(
    symbols_dir: str,
    mode: str = "report",
    aggressive: bool = False,
    max_iterations: int = 20,
    ctx: Context = None,
) -> str:
    """Run frank-audit and optionally apply fixes — supports a sampling-driven
    LLM loop that resolves findings the mechanical fixer can't safely handle.

    Modes:
      'report'    — run audit, list findings, do not modify files
      'safe-fix'  — apply mechanical fixes with verify-or-rollback safety
                    (every applied fix is verified against frank.toJSON; regressions roll back)
      'full'      — run safe-fix first, THEN drive an LLM loop via MCP sampling
                    over the remaining prescriptions:
                      1. prescribe_frankability_fixes(dir) → JSON prescriptions
                      2. for each prescription (capped by max_iterations):
                         a. ctx.session.create_message() with the strict
                            edit-op contract prompt
                         b. parse the LLM's JSON response
                         c. apply_frankability_edit_ops with verify-or-rollback
                         d. one retry on malformed JSON
                      3. report aggregate (mechanical + LLM fixes)
                    Requires the host to support MCP sampling (Claude Code does;
                    some hosts don't — falls back gracefully to safe-fix mode
                    with a warning when ctx.session is unavailable).

    Args:
        symbols_dir: Absolute path to the symbols/ directory.
        mode: 'report' | 'safe-fix' | 'full'
        aggressive: With safe-fix or full, also apply medium-confidence fixes.
        max_iterations: Cap on LLM-driven prescriptions in 'full' mode (default 20).

    Returns: JSON-stringified result with schema, opId, findings, applied/skipped,
             rolledBack, baseline, finalState, and (in 'full' mode) llmRounds[].
    """
    if mode not in ("report", "safe-fix", "full"):
        return json.dumps({"ok": False, "error": {"code": "E_BAD_MODE", "message": "mode must be 'report' | 'safe-fix' | 'full'"}})
    # 'report' only reads; 'safe-fix' / 'full' run the project's own code.
    _, refused = _audit_root(symbols_dir) if mode == "report" else _code_run_root(symbols_dir)
    if refused:
        return refused

    audit_result = _run_frank_audit("audit", symbols_dir)
    if audit_result.get("ok") is False:
        return json.dumps(audit_result, indent=2)

    if mode == "report":
        return json.dumps(audit_result, indent=2)

    # safe-fix and full both run the mechanical fix first
    fix_args = ["fix", symbols_dir]
    if aggressive:
        fix_args.append("--aggressive")
    fix_result = _run_frank_audit(*fix_args)
    if fix_result.get("ok") is False:
        return json.dumps(fix_result, indent=2)

    if mode == "safe-fix":
        return json.dumps(fix_result, indent=2)

    # mode == "full": LLM-driven prescription loop via MCP sampling
    if ctx is None or not hasattr(ctx, "session") or ctx.session is None:
        # Sampling unavailable — return safe-fix result with a note
        fix_result["llmLoopSkipped"] = "MCP sampling not available in this host; call prescribe_frankability_fixes + apply_frankability_edit_ops manually"
        return json.dumps(fix_result, indent=2)

    rx_payload = _run_frank_audit("prescriptions", symbols_dir)
    if rx_payload.get("ok") is False:
        return json.dumps({**fix_result, "prescriptionsError": rx_payload.get("error")}, indent=2)

    prescriptions = rx_payload.get("prescriptions", [])[:max_iterations]
    llm_rounds = []
    llm_applied = 0
    llm_skipped = 0
    llm_errors = 0

    for rx in prescriptions:
        round_result = await _run_llm_prescription_round(symbols_dir, rx, ctx)
        llm_rounds.append(round_result)
        if round_result.get("status") == "applied":
            llm_applied += 1
        elif round_result.get("status") == "skipped":
            llm_skipped += 1
        else:
            llm_errors += 1

    return json.dumps({
        **fix_result,
        "llmRounds": llm_rounds,
        "llmSummary": {
            "prescriptionsConsidered": len(prescriptions),
            "applied": llm_applied,
            "skipped": llm_skipped,
            "errors": llm_errors,
        },
    }, indent=2)


def _build_prescription_prompt(rx: dict) -> str:
    """The LLM-facing prompt for one prescription. Strict JSON output expected."""
    finding = rx.get("finding", {})
    src = rx.get("sourceContext") or []
    related = rx.get("relatedFiles") or []

    src_lines = "\n".join(
        f"{l['line']:>5}  {'> ' if l.get('isFinding') else '  '}{l['text']}"
        for l in src
    ) if src else "(no source context available)"

    related_lines = "\n".join(
        f"  - {r['file']}:{r['line']} ({r['role']})"
        for r in related[:8]
    ) if related else "  (none)"

    return f"""You are applying ONE Symbols-project fix. Return JSON only.

# Finding
Rule: {finding.get('ruleId')} ({finding.get('ruleName', '')})
File: {finding.get('file')}:{finding.get('line')}
Severity: {finding.get('severity')} · Confidence: {finding.get('confidence')} · Risk: {finding.get('risk')}
Message: {finding.get('message')}
Refusal reason: {finding.get('refusalReason') or '(automated fixer refused — needs LLM judgment)'}

# Source context
{src_lines}

# Related files
{related_lines}

# Edit-op contract (STRICT — return ONLY this shape)
{{
  "ops": [
    // one or more of these op kinds:
    {{ "kind": "removeImport",       "file": "...", "specifier": "...", "source": "..." }},
    {{ "kind": "moveFile",           "from": "...", "to": "..." }},
    {{ "kind": "addToIndexFile",     "dir": "...", "filename": "..." }},
    {{ "kind": "addToGlobalScope",   "name": "...", "value": <json>, "valueIsCode": false }},
    {{ "kind": "removeTopLevelDecl", "file": "...", "name": "..." }},
    {{ "kind": "addElementScope",    "file": "...", "componentName": "...", "key": "...", "value": <json>, "valueIsCode": false }},
    {{ "kind": "replaceTokenValue",  "file": "...", "line": <n>, "oldValue": "...", "newValue": "..." }},
    {{ "kind": "skip",               "reason": "..." }}
  ],
  "reasoning": "one sentence on what you decided and why"
}}

Decision protocol:
- If you can determine a safe fix → emit ops that resolve the finding.
- If intent is unclear or context is insufficient → emit a single skip op with a reason.
- NEVER return prose outside the JSON. NEVER invent op kinds. NEVER embed JS in `value` unless you also set `valueIsCode: true`.

Frank-audit will validate every op before applying. Verify-or-rollback runs after — you don't need to verify yourself."""


async def _run_llm_prescription_round(symbols_dir: str, rx: dict, ctx) -> dict:
    """One sampling round: prompt the LLM, parse, validate, apply. Returns
    a structured round-result for the caller's report."""
    from mcp.types import SamplingMessage, TextContent

    prompt = _build_prescription_prompt(rx)
    rx_id = rx.get("id", "unknown")

    # Sampling call. One retry on malformed JSON (max 2 attempts total).
    parsed_ops = None
    last_error = None
    raw_response = None
    for attempt in range(2):
        try:
            msg = SamplingMessage(role="user", content=TextContent(type="text", text=prompt))
            result = await ctx.session.create_message(
                messages=[msg],
                max_tokens=2000,
                system_prompt="You are a focused codemod. Output only the JSON object specified. No prose.",
            )
            raw_response = result.content.text if hasattr(result.content, "text") else str(result.content)
            try:
                parsed_ops = json.loads(raw_response)
                break
            except json.JSONDecodeError as e:
                last_error = f"malformed JSON: {e}"
                if attempt == 0:
                    # Re-prompt with the validator error
                    prompt = prompt + f"\n\n# Your previous output was invalid JSON: {e}. Return JSON only."
                    continue
        except Exception as e:  # pylint: disable=broad-except
            last_error = f"sampling failed: {e}"
            break

    if parsed_ops is None:
        return {"prescriptionId": rx_id, "status": "error", "reason": last_error or "sampling produced no ops"}

    ops = parsed_ops.get("ops") if isinstance(parsed_ops, dict) else parsed_ops
    if not isinstance(ops, list) or not ops:
        return {"prescriptionId": rx_id, "status": "error", "reason": "LLM emitted no ops"}

    # apply-edits runs the project's own code: below the start folder only, and
    # every op path inside it (symbols_mcp/audit_paths.py).
    root, refused = _code_run_root(symbols_dir)
    if refused:
        return {"prescriptionId": rx_id, "status": "error", "reason": json.loads(refused)["error"]["message"]}
    try:
        audit_paths.check_ops(ops, root)
    except audit_paths.PathRefused as outside:
        return {"prescriptionId": rx_id, "status": "error", "reason": str(outside)}

    # Special case: single skip op
    if len(ops) == 1 and ops[0].get("kind") == "skip":
        return {
            "prescriptionId": rx_id,
            "status": "skipped",
            "reason": ops[0].get("reason", "LLM declined to fix"),
            "llmReasoning": parsed_ops.get("reasoning"),
        }

    # Apply via subprocess. Write to temp file.
    import tempfile
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmp:
        json.dump({"ops": ops}, tmp)
        ops_path = tmp.name
    try:
        apply_result = _run_frank_audit("apply-edits", symbols_dir, "--ops", ops_path)
    finally:
        try: os.unlink(ops_path)
        except OSError: pass

    if apply_result.get("ok") is False:
        return {
            "prescriptionId": rx_id,
            "status": "error",
            "reason": apply_result.get("error", {}).get("message", "apply-edits failed"),
            "llmReasoning": parsed_ops.get("reasoning"),
        }
    if apply_result.get("rolledBack"):
        return {
            "prescriptionId": rx_id,
            "status": "skipped",
            "reason": "applied edit ops would have regressed against baseline — rolled back",
            "llmReasoning": parsed_ops.get("reasoning"),
            "baseline": apply_result.get("baseline"),
            "finalState": apply_result.get("finalState"),
        }
    return {
        "prescriptionId": rx_id,
        "status": "applied",
        "applied": apply_result.get("applied"),
        "skipped": len(apply_result.get("skipped", [])),
        "llmReasoning": parsed_ops.get("reasoning"),
        "opCount": len(ops),
    }


@mcp.tool()
def prescribe_frankability_fixes(symbols_dir: str) -> str:
    """Generate LLM-ready prescriptions for frank-audit findings that can't be auto-fixed.

    Each prescription contains:
      - finding (rule, file, line, refusal reason)
      - sourceContext (~30 lines around the finding)
      - relatedFiles (other places that mention the same symbol)
      - **proposedOps** — array of edit ops the rule's helper logic produced
        (e.g. FA304 already mapped 36px → 'C2' from the project's spacing
        scale; FA301 already matched the closest palette token). The agent
        can submit these verbatim to apply_frankability_edit_ops, or modify
        before submitting.
      - explanation (the rule's docs)
      - safetyCheck (verify command run after apply)

    Workflow for the agent:
      1. Call this tool to get prescriptions.
      2. Inspect each `proposedOps` array. Either submit verbatim or modify.
         For findings with no proposedOps (structural refactors like FA2xx
         multifile-helpers, FA5xx DOM bans), construct your own ops from
         the 12 strict op kinds:
           removeImport | moveFile | addToIndexFile | addToGlobalScope |
           removeTopLevelDecl | addElementScope | replaceTokenValue |
           renameObjectKey | removeObjectKey | setObjectProperty |
           addDesignToken | skip
      3. Call apply_frankability_edit_ops(symbols_dir, ops) — frank-audit
         validates every op, snapshots, applies, runs verify, rolls back on
         regression. Failed ops return structured details (E_OLDVALUE_NOT_FOUND
         with actualLine, E_KEY_NOT_FOUND with availableKeys, etc.) so you
         can retry intelligently.
      4. Repeat until prescriptions are exhausted or no progress.

    Args:
        symbols_dir: Absolute path to the symbols/ directory.

    Returns: JSON with schema version, opId, list of prescriptions.
    """
    _, refused = _audit_root(symbols_dir)
    if refused:
        return refused
    return json.dumps(_run_frank_audit("prescriptions", symbols_dir), indent=2)


@mcp.tool()
def apply_frankability_edit_ops(symbols_dir: str, ops_json: str) -> str:
    """Apply LLM-generated edit ops to a Symbols project with verify-or-rollback.

    Pass `ops_json` as a JSON string of either:
      - { "ops": [...] }
      - or just an array of op objects.

    Each op must be one of the 8 strict kinds (see prescribe_frankability_fixes).
    The applier validates every op, snapshots affected files, applies, runs
    frank.toJSON to verify, and rolls back if the result regresses against
    the pre-apply state.

    Args:
        symbols_dir: Absolute path to the symbols/ directory.
        ops_json: JSON string containing the edit ops.

    Returns: JSON with applied/skipped/rolledBack/baseline/finalState.
    """
    import tempfile
    # apply-edits runs the project's own code: below the start folder only.
    root, refused = _code_run_root(symbols_dir)
    if refused:
        return refused
    try:
        ops = json.loads(ops_json)
    except json.JSONDecodeError as e:
        return json.dumps({"ok": False, "error": {"code": "E_BAD_JSON", "message": f"ops_json is not valid JSON: {e}"}})
    # Every op path must stay inside the project root (symbols_mcp/audit_paths.py).
    try:
        audit_paths.check_ops(ops, root)
    except audit_paths.PathRefused as outside:
        return json.dumps(audit_paths.refusal_payload(outside), indent=2)
    # Write to temp file for the CLI
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmp:
        json.dump(ops, tmp)
        ops_path = tmp.name
    try:
        return json.dumps(_run_frank_audit("apply-edits", symbols_dir, "--ops", ops_path), indent=2)
    finally:
        try: os.unlink(ops_path)
        except OSError: pass


@mcp.tool()
def verify_frankability(symbols_dir: str) -> str:
    """Check what a push ships: frank.toJSON as `smbls push` runs it.

    Runs `frank-audit verify`: frank.toJSON({ scanAndFix: true }), the call
    `smbls push` / sync / collab make, then scans the EMITTED project for
    names still unresolved. Independent of audit/fix — use it to confirm a
    project is in a known-good state before a fix loop, or after a series of
    manual edits.

    Not the check apply-edits runs after each batch: verify-or-rollback
    measures the SOURCE scan (frank.toJSON({ scanAndFix: false }), the project
    before frank's fix pass), so a name the fix pass would repair still counts
    as a regression there. frank-audit before <r36 version> ran that source
    scan here too and returned no fixedIssues.

    Returns: JSON { schema, isFrankable, residualIssues, fixedIssues,
    projectSize } — no `ok` key on success:
      - residualIssues: what the emitted project leaves unresolved, one
        { path, fnString, freeVars, params } per function; globalScope
        entries left out. isFrankable is true when it is empty.
      - fixedIssues: what frank's fix pass repaired on the way out (same
        shape), never a failure.
      - projectSize: the emitted project's JSON length.
      - frank.toJSON threw (its emission gate refused the output):
        isFrankable false, bundleError, projectSize 0, one residualIssues
        entry { kind: 'toJSON-failed', error }, no fixedIssues.
      - The CLI could not run: { schema, ok: false, error: { code, message, ... } }.

    verify runs the project's own code (frank bundles and loads it), so it
    works only below the folder this server was started in.
    """
    _, refused = _code_run_root(symbols_dir)
    if refused:
        return refused
    return json.dumps(_run_frank_audit("verify", symbols_dir), indent=2)


@mcp.tool()
def rollback_frankability(symbols_dir: str, op_id: str) -> str:
    """Restore a Symbols project to its state before a specific op ran.

    Every apply-edits run snapshots affected files under
    `<symbols_dir>/.frank-audit/snapshots/<opId>/` before mutating. Use this
    to undo a specific op (or a chain by walking backwards through opIds
    listed by `snapshots_frankability`).

    Args:
        symbols_dir: Absolute path to the symbols/ directory.
        op_id: The opId to roll back to (from a prior apply-edits result).

    Returns: JSON with { ok, restored: [...filePaths], opId }.
    """
    _, refused = _audit_root(symbols_dir)
    if refused:
        return refused
    try:
        audit_paths.check_op_id(op_id)  # a name, never a path
    except audit_paths.PathRefused as bad_id:
        return json.dumps(audit_paths.refusal_payload(bad_id), indent=2)
    # `frank-audit rollback <dir> <opId>`: the CLI reads the folder first.
    return json.dumps(_run_frank_audit("rollback", symbols_dir, op_id), indent=2)


@mcp.tool()
def snapshots_frankability(symbols_dir: str) -> str:
    """List recent snapshotted opIds for a Symbols project.

    Each entry corresponds to a frank-audit op that wrote files. Pass an
    opId to `rollback_frankability` to restore that op's pre-state.

    Returns: JSON with { ok, opIds: [{ opId, timestamp, files }] }.
    """
    _, refused = _audit_root(symbols_dir)
    if refused:
        return refused
    return json.dumps(_run_frank_audit("snapshots", symbols_dir), indent=2)


@mcp.tool()
def frankability_log(symbols_dir: str, limit: int = 50) -> str:
    """Tail the audit log for a Symbols project.

    Returns the most recent NDJSON entries from `<symbols_dir>/.frank-audit/log`.
    Each entry records audit/fix/apply-edits/rollback events with opId,
    timestamp, and outcome — useful for understanding history without
    re-running ops.

    Args:
        symbols_dir: Absolute path to the symbols/ directory.
        limit: Maximum number of entries to return (default 50).

    Returns: JSON with { ok, entries: [...] }.
    """
    _, refused = _audit_root(symbols_dir)
    if refused:
        return refused
    return json.dumps(_run_frank_audit("log", "--limit", str(limit), symbols_dir), indent=2)


@mcp.tool()
def explain_frankability_rule(rule_id: str) -> str:
    """Return the documentation block for a specific frank-audit rule.

    Each rule (FA001 through FA902) has an `explain()` method that returns a
    human-readable description, examples of the bad/good patterns, and the
    rationale. Use this when an agent encounters an unfamiliar finding and
    needs context before deciding on a fix.

    Args:
        rule_id: The rule ID (e.g. 'FA301', 'FA806').

    Returns: JSON with { ok, ruleId, name, severity, description, explanation }.
    """
    return json.dumps(_run_frank_audit("explain", rule_id), indent=2)


@mcp.tool(structured_output=False)
def get_cli_reference(part: int = 1) -> str:
    """Returns the complete `smbls` CLI reference (`@symbo.ls/cli`), in parts.

    The whole reference is larger than one tool result can carry inline: Claude
    Code saves an answer over 50,000 chars (or 25,000 tokens) to a file, and the
    text never reaches the model. So it comes in parts of at most 45,000 UTF-8
    bytes each, head and continuation lines included, cut at `## ` headings (at
    `### `, then `#### `, inside a larger block), never inside a code block.
    Call with no arguments for part 1. Every part except the last ends with the
    call for the next one: `get_cli_reference(part=2)`, and so on. The same
    parts also come from `get_project_rules(section="CLI", part=N)`.

    Mirrors `smbls/CLI_FOR_MCP.md`. Covers: configuration files (symbols.json, .symbols_local/),
    API URL resolution order + env-var overrides, common flag conventions, full command map
    (project lifecycle, auth, sync, project mgmt, workspace ops, files & assets, integrations,
    GitHub, Frank JSON↔FS, dev/build/deploy, code transformation, SDK proxy, ask),
    publish flow (one-shot + granular), MCP/agent usage rules (--non-interactive + --yes
    + NODE_ENV + SYMBOLS_TOKEN), error-handling contracts (AUTH_REQUIRED,
    ECONNREFUSED, missing app key), source-file map, and CLI-specific anti-patterns.

    Args:
        part: The part to return, from 1. Default 1. A part out of range raises
            an error that names the valid range.
    """
    return _skill_part_response(
        "CLI", _split_markdown_parts(_read_skill("CLI.md")), part,
        lambda n: f"get_cli_reference(part={n})",
    )


@mcp.tool(structured_output=False)
def get_sdk_reference(part: int = 1) -> str:
    """Returns the complete `@symbo.ls/sdk` API reference (3.14.0), in parts.

    The whole reference is larger than one tool result can carry inline: Claude
    Code saves an answer over 50,000 chars (or 25,000 tokens) to a file, and the
    text never reaches the model. So it comes in parts of at most 45,000 UTF-8
    bytes each, head and continuation lines included, cut at `## ` headings (at
    `### `, then `#### `, inside a larger block), never inside a code block.
    Call with no arguments for part 1. Every part except the last ends with the
    call for the next one: `get_sdk_reference(part=2)`, and so on. The same
    parts also come from `get_project_rules(section="SDK", part=N)`.

    Mirrors `sdk/SDK_FOR_MCP.md`. Covers all 24 services with full method lists:
    auth, collab, project, plan, subscription, file, payment, dns, branch, pullRequest,
    admin, screenshot, tracking, waitlist, metrics, integration, featureFlag, organization,
    workspace, workspaceData (typed wrapper for /workspace/*), kv, allocationRule,
    sharedAsset, credits. Plus: SDK class lifecycle, BaseService contract, TokenManager
    (singleton, auto-refresh), environment matrix (channel URLs), root event bus
    (sdk.rootBus with last-payload replay), validation surface, federation primitive
    (multi-Supabase registry), permissions reference (ROLE_PERMISSIONS,
    PROJECT_ROLE_PERMISSIONS, TIER_FEATURES), error handling contract, and MCP integration notes.

    Args:
        part: The part to return, from 1. Default 1. A part out of range raises
            an error that names the valid range.
    """
    return _skill_part_response(
        "SDK", _split_markdown_parts(_read_skill("SDK.md")), part,
        lambda n: f"get_sdk_reference(part={n})",
    )


@mcp.tool(structured_output=False)
def audit_project(phase: str = "all") -> str:
    """Returns the multi-phase PROJECT AUDIT PLAYBOOK (instructions for the agent).

    Strict mode is the default. Strict means EXHAUSTIVE — the agent does not stop
    until every finding is `resolved`, `framework_bug` (in framework_audit_results.md),
    or an active `🟢 ASK USER` block awaiting user input. No finding stays `open`.

    Two CLI flags (default ON in strict mode, both opt-out via --no-...):
    - `--deep-fix`: agent does NOT stop at first blocker (missing project key,
      auth-protected route, missing CLI subcommand). Surfaces ASK-USER blocks or
      runs documented fallbacks (e.g. publish blocked → local frank+brender preview).
    - `--deep-framework-audit`: every framework_bug entry includes a Read+Grep trace
      into smbls/ source identifying the suspected function, plus a suggested patch.

    Two report files the CLI emits + the agent appends to:
    - `audit/symbols_audit_results.md` — PROJECT findings + resolutions
    - `audit/framework_audit_results.md` — FRAMEWORK bugs + repro + smbls/ trace +
      suggested patch (each entry must be debuggable by someone who's never seen
      the code; vague "doesn't work" entries are not acceptable in strict mode)

    Findings have an `origin` field (project | framework | shared) classified by
    `bin/symbols-audit` heuristically, then refined by the agent during Phase 2.

    This tool is a **playbook getter**, not an executor. The agent runs the playbook
    itself using:
    - `get_project_context` — call FIRST to resolve owner/key/env. Missing values
      surface as `🟢 ASK USER` blocks (NEVER hardcoded).
    - `bin/symbols-audit <symbols-dir>` — deterministic regex sweep + dual-report
      template emission. Strict + deep modes default ON.
    - `audit_component(code, file_path)` — inline single-file validator (no filesystem).
    - chrome-mcp tools — for the Phase 3c local-vs-remote UI testing protocol.

    Phase summary:
    - Phase 0: setup + baseline metrics + project-context resolution. Missing
      owner/key resolved here via ASK-USER (not deferred).
    - Phase 1: static audit via `bin/symbols-audit` (creates findings.json +
      symbols_audit_results.md + framework_audit_results.md templates).
    - Phase 2: fix loop with self-test. 3 failed fix attempts → finding becomes
      framework_bug with deep-audit trace. Continue, never stop on first bug.
    - Phase 3a: build gates with fallbacks for missing CLI subcommands.
    - Phase 3b: publish to staging WITH FALLBACK LADDER. If publish is blocked
      (missing key, AUTH_REQUIRED, env doesn't exist), agent surfaces ASK-USER
      AND/OR falls back to local `frank to-json` + `brender` + http.server preview
      so Phase 3c still has a viewable artifact. NEVER silently skip publish.
    - Phase 3c: STRICT UI testing — local-vs-(remote OR localfallback) side-by-side,
      click every clickable, icon rendering verification per Rule 62, theme/lang/
      active-nav/forms/responsive.
    - Phase 4: iterate until two consecutive runs converge — zero open findings,
      zero pending ASK-USER, viewable artifact exists. Deep-fix loop re-visits
      framework_bug entries to strengthen them and retries blockers.
    - Phase 5: report = record of resolutions, NOT a TODO list. Strict mode
      forbids "Recommended follow-up tasks" as a terminal state.

    Transport awareness: this playbook assumes stdio MCP transport (filesystem
    access). For SSE/HTTPS/CDN, the agent surfaces filesystem-dependent steps as
    shell commands the user runs locally, then resumes Phase 2/3 with pasted
    output. `audit_component` and `audit_project` are stateless and work over
    any transport; `get_project_context` and `bin/symbols-audit` are stdio-only.

    Output artifacts created in <project>/audit/: findings.json, symbols_audit_results.md (framework bugs), runs/, report.md.

    Use this when the user asks to audit, validate, refactor for compliance, or 'make my project publish-ready in one shot'. Returns the entire playbook so the agent has the full context. Pair with the bundled `bin/symbols-audit` CLI for the deterministic regex pass.

    Args:
        phase: 'all' (full playbook — default) | '0' | '1' | '2' | '3' | '4' | '5' (just one phase's section)
    """
    full = _read_skill("AUDIT.md")
    if phase == "all":
        return full
    # Extract a specific phase by header
    phase_headers = {
        "0": "## Phase 0",
        "1": "## Phase 1",
        "2": "## Phase 2",
        "3": "## Phase 3",
        "4": "## Phase 4",
        "5": "## Phase 5",
    }
    header = phase_headers.get(phase)
    if not header:
        return f"Unknown phase: {phase}. Use 'all' or 0-5.\n\n{full[:500]}..."
    start = full.find(header)
    if start == -1:
        return f"Phase {phase} not found in playbook. Returning full playbook.\n\n{full}"
    # Find the next ## or end
    next_header = full.find("\n## ", start + 1)
    section = full[start:next_header] if next_header > 0 else full[start:]
    return f"# Symbols Project Audit — Phase {phase}\n\n{section}\n\n---\n\n> For the full playbook, call audit_project() with phase='all'."


@mcp.tool(structured_output=False)
def convert_to_json(
    source_code: str,
    section: str = "components",
) -> str:
    """Convert DOMQL JavaScript source code to platform JSON format.

    Parses export statements from generated component/page code and converts
    them into the structured JSON the Symbols platform expects. Functions are
    automatically stringified (as the platform stores them as strings).

    Use this after generate_component or generate_page to get JSON that can
    be passed directly to save_to_project.

    Mirrors the @symbo.ls/frank toJSON + stringifyFunctions pipeline that the
    CLI uses when running `smbls push`.

    Args:
        source_code: JavaScript source code with export const/default statements.
        section: Target section — "components", "pages", "functions", "snippets",
                 "designSystem", "state". Determines how exports are categorized.
    """
    parsed = _parse_js_to_json(source_code)

    if not parsed:
        return "Could not parse any exports from the source code. Make sure it contains `export const Name = { ... }` or `export default { ... }`."

    # Build the project data structure
    result: dict = {}

    for name, raw_value in parsed.items():
        # Convert raw JS object literal to JSON
        if isinstance(raw_value, str):
            converted = _js_obj_to_json(raw_value)
        else:
            converted = raw_value

        if name == "__default__":
            # Default export — use as the entire section value
            if section in ("designSystem", "state", "dependencies", "config"):
                result[section] = converted
            else:
                result.setdefault(section, {})["default"] = converted
        else:
            result.setdefault(section, {})[name] = converted

    # Return as formatted JSON ready for save_to_project
    output = json.dumps(result, indent=2, default=str)

    sections = list(result.keys())
    items = []
    for sec in sections:
        if isinstance(result[sec], dict):
            items.extend(result[sec].keys())

    return f"""# Converted to Platform JSON

**Section:** {', '.join(sections)}
**Items:** {', '.join(items) if items else 'default export'}

```json
{output}
```

This JSON is ready to use with `save_to_project`. Pass the JSON object above as the `changes` parameter.

**Full flow:**
1. `convert_to_json` (done) → structured JSON
2. `save_to_project` → push to platform (creates new version)
3. `publish` → make version live
4. `push` → deploy to environment (production/staging/dev)"""


@mcp.tool(structured_output=False)
def detect_environment(
    has_symbols_json: bool = False,
    has_symbols_dir: bool = False,
    has_package_json: bool = False,
    has_cdn_import: bool = False,
    has_iife_script: bool = False,
    has_json_data: bool = False,
    has_mermaid_config: bool = False,
    file_list: str = "",
) -> str:
    """[Legacy] Detect Symbols environment from caller-supplied file flags.

    **Prefer `get_project_context`** — it does the same classification by inspecting
    the filesystem directly (no caller-supplied flags needed) AND returns project
    owner/key/auth state in the same call.

    Kept for backward compatibility with older agent prompts. New code should call
    `get_project_context(cwd)` instead — its response includes `env_type`,
    `env_evidence`, and `env_guidance` fields equivalent to this tool's output,
    plus `owner`, `key`, `token_present`, and `next_step` guidance.

    The answer names the `get_project_rules` calls for the reference skills of
    the detected environment (PROJECT_STRUCTURE and SHARED_LIBRARIES for a
    local project, RUNNING_APPS otherwise), one line each; it inlines none.

    Args:
        has_symbols_json: Whether symbols.json exists in the project root.
        has_symbols_dir: Whether a symbols/ directory exists with components/, pages/, etc.
        has_package_json: Whether package.json exists with smbls dependency.
        has_cdn_import: Whether HTML files contain CDN imports (esm.sh/smbls, etc.).
        has_iife_script: Whether HTML files use script src smbls (IIFE global).
        has_json_data: Whether the project uses frank-generated JSON data files.
        has_mermaid_config: Whether mermaid/wrangler config or GATEWAY_URL/JSON_PATH env vars are present.
        file_list: Comma-separated list of key files in the project root.
    """
    env_type = "unknown"
    confidence = "low"

    if has_mermaid_config:
        env_type = "remote_server"
        confidence = "high"
    elif has_json_data:
        env_type = "json_runtime"
        confidence = "high"
    elif has_symbols_json and has_symbols_dir:
        env_type = "local_project"
        confidence = "high"
    elif has_symbols_dir or (has_package_json and has_symbols_json):
        env_type = "local_project"
        confidence = "medium"
    elif has_cdn_import or has_iife_script:
        env_type = "cdn"
        confidence = "high"
    elif has_package_json:
        env_type = "local_project"
        confidence = "low"
    elif file_list:
        files = file_list.lower()
        if "index.html" in files and "package.json" not in files and "symbols.json" not in files:
            env_type = "cdn"
            confidence = "medium"

    output = f"# Environment Detection\n\n**Detected: {env_type}** (confidence: {confidence})\n\n"

    if env_type == "local_project":
        output += "## Your Environment: Local Project\n\n"
        output += "You're working in a standard Symbols project with file-based structure.\n\n"
        output += "### Code Format\n"
        output += "- Components: `export const Name = { extends: 'Flex', ... }` in `components/`\n"
        output += "- Pages: `export const pageName = { extends: 'Page', ... }` in `pages/`\n"
        output += "- State: `export default { key: value }` in `state.js`\n"
        output += "- Functions: `export const fn = function() {}` in `functions/`\n"
        output += "- No imports between files (except pages/index.js)\n\n"
        output += "### Commands\n"
        output += "```bash\nnpm start          # dev server\nsmbls build        # production build\nsmbls push         # deploy to platform\nsmbls deploy       # deploy to provider\n```\n\n"
    elif env_type == "cdn":
        output += "## Your Environment: CDN (Browser-Only)\n\n"
        output += "You're running Symbols directly in the browser via CDN import.\n\n"
        output += "### Code Format\n"
        output += "- Single HTML file with `<script type=\"module\">`\n"
        output += "- Import: `import { create } from 'https://esm.sh/smbls'`\n"
        output += "- Define app as inline object tree\n"
        output += "- Mount: `create(App, { designSystem, components, functions, state })`\n"
        output += "- Components defined as JS variables (no file-based registry)\n\n"
        output += "### Limitations\n"
        output += "- No file-based routing (use tab/view switching)\n"
        output += "- No SSR\n"
        output += "- `childExtends: 'Name'` needs components passed to `create()`\n\n"
    elif env_type == "json_runtime":
        output += "## Your Environment: JSON Runtime (Frank)\n\n"
        output += "You're running Symbols from serialized JSON project data.\n\n"
        output += "### Code Format\n"
        output += "- Project data is a JSON object with components, pages, designSystem, state, functions\n"
        output += "- Functions are serialized as strings\n"
        output += "- Convert with: `smbls frank to-json ./symbols` or `toJSON({ entry: './symbols' })`\n"
        output += "- Reverse with: `smbls frank to-fs data.json -o ./output` or `toFS(data, './output')`\n"
        output += "- Can be loaded by Mermaid server via JSON_PATH env var\n\n"
    elif env_type == "remote_server":
        output += "## Your Environment: Remote Symbols Server (Mermaid)\n\n"
        output += "You're working with the Mermaid rendering server for hosted Symbols apps.\n\n"
        output += "### URL Patterns\n"
        output += "- Production: `https://app.user.preview.symbols.app/`\n"
        output += "- Development: `https://app.user.preview.dev.symbols.app/`\n"
        output += "- Staging: `https://app.user.preview.staging.symbols.app/`\n"
        output += "- Legacy: `https://app.symbo.ls/`\n"
        output += "- Custom domains supported\n\n"
        output += "### Deployment\n"
        output += "```bash\nsmbls push    # deploy to Symbols platform\n```\n\n"
    else:
        output += "## Could Not Determine Environment\n\n"
        output += "Provide more details about your project files to get specific guidance.\n\n"

    return output + _references_block(DETECT_ENVIRONMENT_SKILLS[env_type])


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


@mcp.tool()
def get_project_context(cwd: str = "") -> str:
    """Read the current Symbols project context — START HERE for any Symbols task.

    Walks up from `cwd` (or the MCP process's working directory) looking for `symbols.json`,
    parses it, classifies the environment from filesystem signals, and returns a single
    JSON payload with everything an agent needs to begin work.

    Returns:
    - **owner**, **key**, **dir**, **bundler**, **sharedLibraries**, **brender** — from symbols.json
    - **project_root** — absolute path of the project root
    - **symbols_dir** — absolute path of the symbols/ source dir (or null)
    - **env_type** — `local | cdn | json_runtime | remote_server | unknown`
    - **env_evidence** — the filesystem signals that produced the classification
    - **env_guidance** — one-line guidance for that env type
    - **token_present** — whether this server has a Symbols credential (`SYMBOLS_TOKEN` /
      `SYMBOLS_API_KEY` in its env, or the Symbols CLI sign-in for its API base); a boolean,
      never the value
    - **api_base** — the Symbols API base URL (defaults to https://api.symbols.app)
    - **next_step** — what the agent should do next (ask user / log in / proceed)

    **ALWAYS call this first** for any Symbols-project task. It replaces the older
    `detect_environment` tool (which required the caller to pre-compute file flags).

    Use this BEFORE calling any auth-required tool (save_to_project, publish, push,
    get_project) — combine with `token_present` to know whether the user must connect an
    account first (outside the chat: `smbls login` in a terminal, or SYMBOLS_TOKEN in this
    server's env; `login` then names the account).

    Never hardcode owner/key/credentials. If `next_step` says "ask the user", ASK.

    Args:
        cwd: Directory to start searching from. Defaults to the MCP server's process cwd.
             Pass an absolute path when the agent's cwd differs from the project root.
    """
    start = Path(cwd) if cwd else Path.cwd()
    if not start.exists():
        return json.dumps({
            "found": False,
            "error": f"path does not exist: {start}",
            "next_step": "Confirm the project path with the user.",
        }, indent=2)

    found = _find_symbols_json(start)
    if not found:
        return json.dumps({
            "found": False,
            "searched_from": str(start.resolve()),
            "env_type": "unknown",
            "next_step": (
                "No symbols.json found in or above this directory. Either: "
                "(a) the user is not inside a Symbols project — ask them to navigate to one or run `smbls init`; "
                "(b) the user wants to scaffold a new project — run `smbls init` or call `create_project`; "
                "(c) for auth-required tools, ask the user for the project owner+key, then call `list_projects` "
                "(the user connects an account outside this chat first: `smbls login` in a terminal; `login` checks it)."
            ),
        }, indent=2)

    try:
        data = json.loads(found.read_text(encoding="utf-8"))
    except Exception as e:
        return json.dumps({
            "found": True,
            "resolved_path": str(found),
            "error": f"failed to parse symbols.json: {e}",
            "next_step": "Inspect symbols.json manually — it is malformed JSON.",
        }, indent=2)

    owner = data.get("owner")
    key = data.get("key")
    # The credential the project tools would use (env, else the CLI sign-in for
    # this server's API base). A boolean only — never the value.
    token_present = credentials.resolve(API_BASE) is not None

    project_root = found.parent
    raw_dir = data.get("dir", "./symbols")
    symbols_dir = (project_root / raw_dir).resolve()
    env = _detect_env_type(project_root, symbols_dir)

    result: dict = {
        "found": True,
        "resolved_path": str(found),
        "project_root": str(project_root),
        "symbols_dir": str(symbols_dir) if symbols_dir.exists() else None,
        "owner": owner,
        "key": key,
        "dir": raw_dir,
        "bundler": data.get("bundler"),
        "sharedLibraries": data.get("sharedLibraries", []),
        "brender": bool(data.get("brender")),
        "api_base": API_BASE,
        "token_present": token_present,
        **env,
    }

    missing = []
    if not owner:
        missing.append("owner")
    if not key:
        missing.append("key")

    if missing:
        result["next_step"] = (
            f"symbols.json is missing required field(s): {', '.join(missing)}. "
            "Ask the user for the missing value(s) — never invent or hardcode them. "
            "If the project is new, suggest `smbls init` or `create_project`."
        )
    elif not token_present:
        result["next_step"] = (
            "Project context found, but this server has no Symbols credential. For any tool "
            "that requires authentication (save_to_project, publish, push, get_project), ask "
            "the user to connect outside this chat: run `smbls login` in a terminal, or set "
            "SYMBOLS_TOKEN in this MCP server's env. Then call `login` to check the account. "
            "Never ask for a password, token or key in the chat; never hardcode or assume credentials."
        )
    else:
        result["next_step"] = (
            "Project context resolved AND this server has a Symbols credential. You can call "
            "auth-required tools directly — pass owner/key from this context (no credential "
            "argument: the server uses its own)."
        )
    result["next_step"] += (
        " Before writing ANY DOMQL code: call `get_project_rules()` (no arguments — part 1 of the "
        "2-part core) and `get_project_rules(part=2)` (the rest of the STRICT rules + the NEXT STEP "
        "table), then follow the NEXT STEP table to pull the sections your task needs "
        "(`get_project_rules(section='SYNTAX')`, `section='COMPONENTS'`, `section='FRANKABILITY'`, …)."
    )

    return json.dumps(result, indent=2)


# ---------------------------------------------------------------------------
# API helpers
# ---------------------------------------------------------------------------

API_BASE = os.getenv("SYMBOLS_API_URL", "https://api.symbols.app")

_AUTH_HELP = credentials.SETUP_STEPS + """

Your project can be identified by either:
- **project_id**: MongoDB ObjectId (from project settings or symbols.json)
- **project_key**: Project key (pr_xxxx, found in symbols.json or project URL)"""


# Every tool argument that goes into an API URL path is ONE path part:
# letters, digits, '-', '_' and '.', never '..'. It is checked, then encoded,
# so no value can add a segment, a query or a fragment to the route.
_PATH_PART = re.compile(r"^[A-Za-z0-9_.-]+$")


class _BadPathPart(ValueError):
    """A tool argument that cannot be an API path part; `str(e)` is the answer."""


def _path_part(value, what: str) -> str:
    if not isinstance(value, str) or not _PATH_PART.match(value) or value == "." or ".." in value:
        raise _BadPathPart(
            f"Invalid {what}: use letters, digits, '-', '_' and '.' only "
            "(no '..', '/', '?', '#' or '%')."
        )
    return quote(value, safe="")


def _project_path(project) -> str:
    """A project `key`, `owner/key` or id as encoded path parts."""
    parts = project.split("/") if isinstance(project, str) else [project]
    if len(parts) > 2:
        raise _BadPathPart("Invalid project: use `key`, `owner/key` or a project id.")
    return "/".join(_path_part(part, "project") for part in parts)


def _project_credential() -> tuple[credentials.Credential | None, str | None]:
    """(credential, None), or (None, the answer to give) when there is none.

    The project tools take no credential argument: the server uses its own
    (docs/F1B-STDIO-LOGIN.md), and none at all on a network transport."""
    if not credentials.on_stdio():
        return None, credentials.NETWORK_TRANSPORT_TEXT
    cred = credentials.resolve(API_BASE)
    if cred is None:
        return None, f"Authentication required.\n\n{_AUTH_HELP}"
    return cred, None


async def _api_request(method: str, path: str, cred: credentials.Credential | None = None,
                       body: dict | None = None) -> dict:
    """Make an authenticated request to the Symbols API with the server's credential.

    All SDK endpoints use /core prefix (e.g. /core/projects, /core/auth/me).
    A failure answers with the API's own `error` / `message` only, each with
    any credential removed; a non-JSON answer becomes `HTTP <status>`, its
    body never passed on.
    """
    if cred is None:
        return {"success": False, "error": "No credentials provided", "message": _AUTH_HELP}
    headers = {**cred.header(), "Content-Type": "application/json"}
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
        data = resp.json()
    except Exception:  # pylint: disable=broad-except
        return {"success": False, "error": f"HTTP {resp.status_code}"}
    if isinstance(data, dict) and not data.get("success"):
        secrets = credentials.known_secrets() | {cred.value}
        for field in ("error", "message"):
            if isinstance(data.get(field), str):
                data[field] = credentials.redact(data[field], secrets, shapes=True)
    return data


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


async def _resolve_project_id(project: str, cred: credentials.Credential | None) -> tuple[str, str | None]:
    """Resolve a project key (pr_xxxx) or ID to (project_id, error).

    Returns (project_id, None) on success or ("", error_message) on failure.
    """
    if not project:
        return "", "Project identifier is required."
    try:
        project_path = _project_path(project)
    except _BadPathPart as bad:
        return "", str(bad)
    # If it looks like a key (starts with pr_ or contains non-hex chars), resolve via API
    is_key = _looks_like_project_key(project)
    if is_key:
        result = await _api_request("GET", f"/core/projects/key/{project_path}", cred)
        if result.get("success"):
            data = result.get("data", {})
            return data.get("_id", ""), None
        ambiguous = _ambiguous_key_message(project, result)
        if ambiguous:
            return "", ambiguous
        return "", f"Project '{project}' not found: {result.get('error', 'unknown error')}"
    return project, None


# ---------------------------------------------------------------------------
# TOOLS — Auth, Projects, Save, Publish & Push
# ---------------------------------------------------------------------------


def _channel_note() -> str:
    """A line when the Symbols CLI's active channel is another API than this server's."""
    active = credentials.cli_active_base()
    if active and credentials.normalize_base(active) != credentials.normalize_base(API_BASE):
        return (f"\n\nThe Symbols CLI's active channel is {active}; this server uses {API_BASE} "
                "(set SYMBOLS_API_URL in this server's env to change it).")
    return ""


@mcp.tool(structured_output=False)
async def login() -> str:
    """Show which Symbols account this server uses, or how to connect one.

    Takes no arguments and never asks for a password, token or key. The server
    reads its credential outside the chat: from its own environment
    (SYMBOLS_TOKEN, or SYMBOLS_API_KEY for an integration key) or from the
    Symbols CLI sign-in (`smbls login` in a terminal). With a sign-in it names
    the account; without one it gives the setup steps. Call it again after the
    user has connected.
    """
    if not credentials.on_stdio():
        return credentials.NETWORK_TRANSPORT_TEXT
    note = _channel_note()
    cred = credentials.resolve(API_BASE)
    if cred is None:
        return (f"Not connected: this server has no Symbols credential for {API_BASE}.\n\n"
                f"{credentials.SETUP_STEPS}{note}")
    if cred.kind == "api_key":
        return (f"Using an integration API key from the {cred.source}. Project tools send it "
                f"to {API_BASE}. `login` names an account only for a sign-in token.{note}")
    result = await _api_request("GET", "/core/auth/me", cred)
    if result.get("success"):
        data = result.get("data") or {}
        user = data.get("user") if isinstance(data.get("user"), dict) else data
        who = user.get("name") or user.get("username") or "an account with no name"
        email = f" ({user['email']})" if user.get("email") else ""
        return (f"Connected as {who}{email}.\nCredential source: {cred.source}.\n"
                f"API: {API_BASE}{note}")
    return (f"The Symbols API did not accept the credential from the {cred.source} "
            f"({result.get('error', 'unknown error')}).\n\n{credentials.SETUP_STEPS}{note}")


@mcp.tool(structured_output=False)
async def list_projects() -> str:
    """List the user's Symbols projects.

    Returns project names, keys, and IDs so the user can choose which project
    to save to or publish. Uses this server's Symbols credential (see `login`);
    takes no credential argument.
    """
    cred, answer = _project_credential()
    if answer:
        return answer

    result = await _api_request("GET", "/core/projects", cred)

    if result.get("success"):
        projects = result.get("data", [])
        if not projects:
            return "No projects found. Use `create_project` to create one."
        lines = ["# Your Projects\n"]
        for p in projects:
            name = p.get("name", "Untitled")
            key = p.get("key", "—")
            pid = p.get("_id", "")
            visibility = p.get("visibility", "private")
            lines.append(f"- **{name}** — key: `{key}`, id: `{pid}`, visibility: {visibility}")
        return "\n".join(lines)
    else:
        error = result.get("error", "Unknown error")
        return f"Failed to list projects: {error}"


@mcp.tool(structured_output=False)
async def create_project(
    name: str,
    key: str = "",
    visibility: str = "private",
    language: str = "javascript",
) -> str:
    """Create a new Symbols project on the platform.

    Use this when the user wants to save generated components to a new project.
    Returns the project ID and key for use with save_to_project and publish.
    Uses this server's Symbols credential (see `login`); takes no credential argument.

    Args:
        name: Project display name.
        key: Project key (pr_xxxx format). Auto-generated from name if empty.
        visibility: Project visibility — "private", "public", or "password-protected".
        language: Project language (default: "javascript").
    """
    cred, answer = _project_credential()
    if answer:
        return answer

    body: dict = {"name": name, "visibility": visibility, "language": language}
    if key:
        body["key"] = key

    result = await _api_request("POST", "/core/projects", cred, body)

    if result.get("success"):
        data = result.get("data", {})
        return (
            f"Project created successfully.\n"
            f"Name: {data.get('name', name)}\n"
            f"Key: `{data.get('key', 'unknown')}`\n"
            f"ID: `{data.get('_id', 'unknown')}`\n\n"
            f"Use this project key/ID with `save_to_project` to push your components."
        )
    else:
        error = result.get("error", "Unknown error")
        message = result.get("message", "")
        return f"Create failed: {error}\n{message}"


@mcp.tool(structured_output=False)
async def get_project(
    project: str,
    branch: str = "main",
) -> str:
    """Get a Symbols project's current data (components, pages, designSystem, state).

    Use this to inspect what's already in a project before saving changes.
    Uses this server's Symbols credential (see `login`); takes no credential argument.

    Args:
        project: Project key (pr_xxxx) or project ID.
        branch: Branch to read from (default: "main").
    """
    cred, answer = _project_credential()
    if answer:
        return answer

    try:
        project_path = _project_path(project)
    except _BadPathPart as bad:
        return str(bad)
    query = urlencode({"branch": branch, "version": "latest"}, quote_via=quote)
    is_key = project.startswith("pr_") or not all(c in "0123456789abcdef" for c in project)
    if is_key:
        path = f"/core/projects/key/{project_path}/data?{query}"
    else:
        path = f"/core/projects/{project_path}/data?{query}"

    result = await _api_request("GET", path, cred)

    if result.get("success"):
        data = result.get("data", {})
        # Summarize the project data
        components = data.get("components", {})
        pages = data.get("pages", {})
        ds = data.get("designSystem", {})
        state = data.get("state", {})
        functions = data.get("functions", {})

        lines = [f"# Project Data (branch: {branch})\n"]
        lines.append(f"**Components ({len(components)}):** {', '.join(list(components.keys())[:20]) or 'none'}")
        lines.append(f"**Pages ({len(pages)}):** {', '.join(list(pages.keys())[:20]) or 'none'}")
        lines.append(f"**Design System keys:** {', '.join(list(ds.keys())[:15]) or 'none'}")
        lines.append(f"**State keys:** {', '.join(list(state.keys())[:15]) or 'none'}")
        lines.append(f"**Functions ({len(functions)}):** {', '.join(list(functions.keys())[:15]) or 'none'}")
        lines.append(f"\n---\n\nFull data:\n```json\n{json.dumps(data, indent=2, default=str)[:8000]}\n```")
        return "\n".join(lines)
    else:
        ambiguous = _ambiguous_key_message(project, result)
        if ambiguous:
            return ambiguous
        error = result.get("error", "Unknown error")
        return f"Failed to get project data: {error}"


@mcp.tool(structured_output=False)
async def save_to_project(
    project: str,
    changes: str,
    message: str = "",
    branch: str = "main",
    force_shared_library: bool = False,
) -> str:
    """Save components, pages, or design system data to a Symbols project.

    This applies changes to the project and creates a new version.
    Use after generate_component/generate_page to persist the output.

    The changes parameter is a JSON string with the data to merge into the project.
    Structure mirrors the project data format:

    ```json
    {
      "components": {
        "Header": {
          "extends": "Flex",
          "props": { "flow": "x", "gap": "B", "padding": "A B" },
          "Logo": { "extends": "Icon", "props": { "name": "logo" } },
          "Nav": { "extends": "Flex", "gap": "A" }
        }
      },
      "pages": {
        "home": {
          "extends": "Page",
          "Header": {},
          "Hero": { "extends": "Flex" }
        }
      },
      "designSystem": { ... },
      "state": { ... },
      "functions": { ... }
    }
    ```

    Only include the sections you want to update — omitted sections are left unchanged.
    Uses this server's Symbols credential (see `login`); takes no credential argument.

    Args:
        project: Project key (pr_xxxx) or project ID.
        changes: JSON string with project data to save (components, pages, designSystem, state, functions).
        message: Version commit message describing the changes.
        branch: Branch to save to (default: "main").
        force_shared_library: Explicitly allow writing to a project flagged
            isSharedLibrary when this tree's .symbols_local/lock.json does not
            carry that record's id. Without it the server refuses such saves
            (403 shared_library_lock_required) — shared libraries feed every
            consumer project, so an accidental write is an incident.
    """
    cred, answer = _project_credential()
    if answer:
        return answer

    # Parse the changes JSON
    try:
        changes_data = json.loads(changes)
    except json.JSONDecodeError as e:
        return f"Invalid JSON in changes: {e}"

    if not isinstance(changes_data, dict):
        return "Changes must be a JSON object with keys like components, pages, designSystem, state, functions."

    # Resolve project ID
    project_id, err = await _resolve_project_id(project, cred)
    if err:
        return err

    # Build change tuples, granular changes, and orders (mirrors CLI push pipeline)
    changes_tuples, granular_changes, orders = _build_changes_and_schema(changes_data)

    if not changes_tuples:
        return "No valid changes found. Include at least one data section (components, pages, designSystem, state, functions, etc.)."

    body: dict = {
        "changes": changes_tuples,
        "granularChanges": granular_changes,
        "orders": orders,
        "message": message or "Updated via Symbols MCP",
        "branch": branch,
        "type": "patch",
        # PushSourceGuard contract (server PushSourceGuard.js / smbls CLI
        # pushSync.js): declare the caller's identity + this tree's lock id
        # so the server can refuse cross-owner replays and unproven
        # shared-library writes instead of trusting the URL id.
        "source": _build_push_source(project),
    }
    if force_shared_library:
        body["forceSharedLibrary"] = True

    try:
        id_part = _path_part(project_id, "project id")
    except _BadPathPart as bad:
        return str(bad)
    result = await _api_request("POST", f"/core/projects/{id_part}/changes", cred, body)

    if result.get("success"):
        data = result.get("data", {})
        version = data.get("value", data.get("version", data.get("id", "unknown")))
        saved_sections = list(changes_data.keys())
        return (
            f"Saved to project `{project}` successfully.\n"
            f"Version: {version}\n"
            f"Branch: {branch}\n"
            f"Sections updated: {', '.join(saved_sections)}\n\n"
            f"Use `publish` to make this version live, or `push` to deploy to an environment."
        )
    else:
        error = result.get("error", "Unknown error")
        message_text = result.get("message", "")
        return f"Save failed: {error}\n{message_text}"


@mcp.tool(structured_output=False)
async def publish(
    project: str,
    version: str = "",
    branch: str = "main",
) -> str:
    """Publish a version of a Symbols project to the platform.

    Makes the specified version (or latest) the published/live version.
    Call save_to_project first to save your changes, then publish to make them live.

    Uses this server's Symbols credential (see `login`); takes no credential argument.

    Args:
        project: Project ID (MongoDB ObjectId) or project key (pr_xxxx).
        version: Version string or version ID to publish. Leave empty for latest.
        branch: Branch to publish from (default: "main").
    """
    cred, answer = _project_credential()
    if answer:
        return answer

    project_id, err = await _resolve_project_id(project, cred)
    if err:
        return err

    body = {"branch": branch}
    if version:
        body["version"] = version

    try:
        id_part = _path_part(project_id, "project id")
    except _BadPathPart as bad:
        return str(bad)
    result = await _api_request("POST", f"/core/projects/{id_part}/publish", cred, body)

    if result.get("success"):
        data = result.get("data", {})
        return f"Published successfully.\nVersion: {data.get('value', data.get('id', 'unknown'))}"
    else:
        error = result.get("error", "Unknown error")
        message = result.get("message", "")
        return f"Publish failed: {error}\n{message}"


@mcp.tool(structured_output=False)
async def push(
    project: str,
    environment: str = "production",
    mode: str = "published",
    version: str = "",
    branch: str = "main",
) -> str:
    """Push/deploy a Symbols project to a specific environment.

    Deploys the project to a target environment (production, staging, dev).
    Call publish first to set the live version, then push to deploy.

    Uses this server's Symbols credential (see `login`); takes no credential argument.

    Args:
        project: Project ID (MongoDB ObjectId) or project key (pr_xxxx).
        environment: Target environment key (e.g. "production", "staging", "dev").
        mode: Deploy mode — "latest" (newest from branch), "published" (current published version), "version" (specific version), or "branch" (track a branch).
        version: Required when mode is "version" — the version string or ID to deploy.
        branch: Branch to deploy from when mode is "latest" or "branch" (default: "main").
    """
    cred, answer = _project_credential()
    if answer:
        return answer
    try:
        env_part = _path_part(environment, "environment")
    except _BadPathPart as bad:
        return str(bad)

    project_id, err = await _resolve_project_id(project, cred)
    if err:
        return err

    body: dict = {"mode": mode, "branch": branch}
    if version:
        body["version"] = version

    try:
        id_part = _path_part(project_id, "project id")
    except _BadPathPart as bad:
        return str(bad)
    result = await _api_request(
        "POST", f"/core/projects/{id_part}/environments/{env_part}/publish", cred, body,
    )

    if result.get("success"):
        data = result.get("data", {})
        config = data.get("config", {})
        return (
            f"Pushed to {data.get('key', environment)} successfully.\n"
            f"Mode: {config.get('mode', mode)}\n"
            f"Version: {config.get('version', 'latest')}\n"
            f"Branch: {config.get('branch', branch)}"
        )
    else:
        error = result.get("error", "Unknown error")
        message = result.get("message", "")
        return f"Push failed: {error}\n{message}"


# ---------------------------------------------------------------------------
# RESOURCES — Expose skills documentation as browsable resources
# ---------------------------------------------------------------------------


@mcp.resource("symbols://skills/rules")
def get_rules() -> str:
    """Strict rules for AI agents working in Symbols/DOMQL projects (modern smbls stack: signal reactivity, design system tokens, declarative fetch, polyglot, helmet, router)."""
    return _read_skill("RULES.md")


@mcp.resource("symbols://skills/syntax")
def get_syntax() -> str:
    """Complete DOMQL syntax language reference — flat element API, signal reactivity, (el, s) prop functions, flat onX events."""
    return _read_skill("SYNTAX.md")


@mcp.resource("symbols://skills/components")
def get_components() -> str:
    """DOMQL component reference — flat props on the element, flat onX events (NEVER on: {} or props: {} wrappers)."""
    return _read_skill("COMPONENTS.md")


@mcp.resource("symbols://skills/project-structure")
def get_project_structure() -> str:
    """Symbols project folder structure and file conventions."""
    return _read_skill("PROJECT_STRUCTURE.md")


@mcp.resource("symbols://skills/design-system")
def get_design_system() -> str:
    """**AUTHORITATIVE DESIGN-SYSTEM REFERENCE** — single canonical doc covering: (1) the runtime contract — theming pipeline (resolveAndApplyTheme, prepareDesignSystem, createElement), multi-app isolation (createConfig({cleanBase:true}), pushConfig/popConfig, cssPrefix derivation, themeRoot), `changeGlobalTheme(theme, targetConfig?)`, async boundaries, project rules. (2) The token catalog — color (full grammar `<name>(.alpha)?(<+N|-N|=N>)?` where `.N` is ALPHA not shade, `+N`/`-N` are lightness modifiers, `=N` is absolute lightness %), gradient, theme (surface/priority/state), typography (ratio scale), spacing (golden-ratio), timing, animation, media (breakpoints), icons (Icon component required — `html: '<svg ...>'` for icons is BANNED), cases, vars, fonts. (3) CSS-in-props shorthands. (4) Full configuration reference. (5) Common mistakes. Includes branded-core-token caveat. Read this FIRST for any design-system, theming, or token-related work."""
    return _read_skill("DESIGN_SYSTEM.md")


@mcp.resource("symbols://skills/design")
def get_design() -> str:
    """Consolidated design discipline — three parts: (1) UI/UX direction (perceptual goals, hierarchy, motion, accessibility), (2) design-to-code translator role (visual specs → DOMQL), (3) seven design personas (brand identity, critique, trend, system architect, Figma, marketing, presentation). Use Part 1 to evaluate every UI; Part 2 when given visual input; Part 3 when explicitly asked for specialist design work."""
    return _read_skill("DESIGN.md")


@mcp.resource("symbols://skills/patterns")
def get_patterns() -> str:
    """UI patterns, accessibility and AI optimization."""
    return _read_skill("PATTERNS.md")


@mcp.resource("symbols://skills/migration")
def get_migration() -> str:
    """Migration guide for legacy projects and React/Angular/Vue → Symbols (modern smbls stack)."""
    return _read_skill("MIGRATION.md")


@mcp.resource("symbols://skills/audit")
def get_audit() -> str:
    """**EXECUTABLE PROJECT AUDIT PLAYBOOK.** Phased plan agent can run end-to-end on any Symbols project: static audit (bin/symbols-audit CLI, strict-by-default), fix loop with self-test, build/publish/STRICT UI testing via chrome-mcp (local-vs-remote side-by-side, click every clickable, icon rendering verification per Rule 62, theme/lang/active-nav/forms/responsive), triple-iterate to convergence. Logs framework bugs to audit/symbols_audit_results.md. Final output: audit/report.md. Includes severity classification, common publish-time failures table, pre-publish checklist."""
    return _read_skill("AUDIT.md")


@mcp.resource("symbols://skills/cookbook")
def get_cookbook() -> str:
    """Interactive DOMQL cookbook with runnable recipes (uses fetch:, polyglot, helmet, router from the modern smbls stack)."""
    return _read_skill("COOKBOOK.md")


@mcp.resource("symbols://skills/snippets")
def get_snippets() -> str:
    """Production-ready component snippets (headers, heroes, cards, forms, layouts)."""
    return _read_skill("SNIPPETS.md")


@mcp.resource("symbols://skills/default-project")
def get_default_project() -> str:
    """Default Symbols project template — 127+ pre-built components catalog AND the recommended pre-configured design system tokens (typography, spacing, color, theme, font_family, timing, animation, cases)."""
    return _read_skill("DEFAULT_PROJECT.md")


@mcp.resource("symbols://skills/default-components")
def get_default_components() -> str:
    """Complete source code of all 130+ default project template components (heavy — load on demand only when looking up a specific component's implementation)."""
    return _read_skill("DEFAULT_COMPONENTS.md")


@mcp.resource("symbols://skills/learnings")
def get_learnings() -> str:
    """Framework internals, technical gotchas, and deep runtime knowledge."""
    return _read_skill("LEARNINGS.md")


@mcp.resource("symbols://skills/running-apps")
def get_running_apps() -> str:
    """4 ways to run Symbols apps — local project, CDN, JSON runtime (Frank), remote server."""
    return _read_skill("RUNNING_APPS.md")


@mcp.resource("symbols://skills/cli")
def get_cli() -> str:
    """`smbls` CLI (`@symbo.ls/cli`) — full command surface, configuration, MCP/agent usage rules, error contracts. Authoritative; mirrors smbls/CLI_FOR_MCP.md."""
    return _read_skill("CLI.md")


@mcp.resource("symbols://skills/sdk")
def get_sdk() -> str:
    """`@symbo.ls/sdk` (3.14.0) — all 24 services + lifecycle, BaseService contract, TokenManager, environment matrix, rootBus, validation surface, federation primitive, permissions reference. Authoritative; mirrors sdk/SDK_FOR_MCP.md."""
    return _read_skill("SDK.md")


@mcp.resource("symbols://skills/modern-stack")
def get_modern_stack() -> str:
    """Modern smbls stack — the canonical declarative APIs for fetch (@symbo.ls/fetch), polyglot (@symbo.ls/polyglot), helmet (@symbo.ls/helmet), router (@symbo.ls/router), theme via @symbo.ls/scratch, and SSR via @symbo.ls/brender. Includes wiring, usage, and forbidden alternatives. Read this when generating any non-trivial Symbols project."""
    return _read_skill("MODERN_STACK.md")


@mcp.resource("symbols://skills/framework")
def get_framework() -> str:
    """**AUTHORITATIVE FRAMEWORK REFERENCE.** Single source of truth for project structure, plugin usage, theming, SSR, JSON↔FS compilation, publishing pipeline, three router patterns (A preferred, B/C legacy), common publish-time failures table, legacy-project migration. Mirrors smbls/FOR_MCP.md from the smbls repo. Read this FIRST for any non-trivial Symbols work; cross-reference DESIGN_SYSTEM.md for the design-system contract + token catalog."""
    return _read_skill("FRAMEWORK.md")


@mcp.resource("symbols://skills/shared-libraries")
def get_shared_libraries() -> str:
    """sharedLibraries — how shared libraries work in Symbols: configuration, runtime merge, precedence, CLI integration."""
    return _read_skill("SHARED_LIBRARIES.md")


@mcp.resource("symbols://skills/workspace")
def get_workspace() -> str:
    """Workspace — multi-app monorepos powered by sharedLibraries: layout, the two project shapes (flat library vs full app), the symbols.json + sharedLibraries.js two-file contract, no-transitive-resolution rule, new-app onboarding checklist. Tightly coupled to SHARED_LIBRARIES.md (the merge engine) but covers the workspace topology as its own concept."""
    return _read_skill("WORKSPACE.md")


@mcp.resource("symbols://skills/common-mistakes")
def get_common_mistakes() -> str:
    """Common mistakes reference — wrong vs correct DOMQL patterns (flat el.X, flat onX, design tokens, polyglot, fetch, helmet) with zero tolerance."""
    return _read_skill("COMMON_MISTAKES.md")


@mcp.resource("symbols://skills/frankability")
def get_frankability() -> str:
    """**FRANKABILITY CONTRACT** — patterns that survive `frank.toJSON` serialization. Lists every rule from `@symbo.ls/frank-audit` (sibling-imports, module-scope state, factory closures, flat-syntax, scope movers) with the wrong pattern and the canonical replacement. Read this before generating any component or page so the output starts frankable. Frank's bundle-time fixer recovers many violations automatically; frank-audit (`smbls frank-audit` / `--fix`) cleans the source so what you commit matches what ships."""
    return _read_skill("FRANKABILITY.md")


@mcp.resource("symbols://skills/frank-fix-workflow")
def get_frank_fix_workflow() -> str:
    """**LLM REFERENCE CARD** for the frank-audit prescription → edit-op flow. Documents the 3-tool sequence (`audit_and_fix_frankability` → `prescribe_frankability_fixes` → `apply_frankability_edit_ops`), the strict 8-kind edit-op JSON contract (`removeImport`, `moveFile`, `addToIndexFile`, `addToGlobalScope`, `removeTopLevelDecl`, `addElementScope`, `replaceTokenValue`, `skip`), the decision protocol per prescription, validation feedback codes, the verify-or-rollback safety guarantee, and a worked FA205 factory-closure example. Read this when answering frank-audit prescriptions — the orchestrator parses your reply as a single JSON object."""
    return _read_skill("FRANK_FIX_WORKFLOW.md")


@mcp.resource("symbols://reference/spacing-tokens")
def get_spacing_tokens() -> str:
    """Spacing token reference for the Symbols design system."""
    return """# Symbols Spacing Tokens

Ratio-based system (base 16px, ratio 1.618 golden ratio).

Each sub-step (A → A1 → A2 → A3 → B) is one smooth tone increase.
To increase slightly: go up one sub-step. To increase moderately: go up one letter.

Scale: ... X < X1 < X2 < Z < Z1 < Z2 < A < A1 < A2 < A3 < B < B1 < B2 < B3 < C ...

| Token | ~px  | Token | ~px  | Token | ~px  |
|-------|------|-------|------|-------|------|
| X     | 3    | A     | 16   | C     | 42   |
| X1    | 4    | A1    | 20   | C1    | 52   |
| X2    | 5    | A2    | 22   | C2    | 55   |
| Z     | 10   | A3    | 24   | D     | 67   |
| Z1    | 12   | B     | 26   | E     | 109  |
| Z2    | 14   | B1    | 32   | F     | 177  |
|       |      | B2    | 36   |       |      |
|       |      | B3    | 39   |       |      |

Usage: padding: 'A B', gap: 'C', borderRadius: 'Z', fontSize: 'B1'
Tokens work with padding, margin, gap, width, height, borderRadius, position, and any spacing property.
Negative values: margin: '-Y1 -Z2 - auto'
Math: padding: 'A+Z2'
"""


@mcp.resource("symbols://reference/atom-components")
def get_atom_components() -> str:
    """Built-in primitive atom components in Symbols."""
    return """# Symbols Atom Components (Primitives)

| Atom       | HTML Tag   | Description                   |
|------------|------------|-------------------------------|
| Text       | <span>     | Text content                  |
| Box        | <div>      | Generic container             |
| Flex       | <div>      | Flexbox container             |
| Grid       | <div>      | CSS Grid container            |
| Link       | <a>        | Anchor with built-in router   |
| Input      | <input>    | Form input                    |
| Radio      | <input>    | Radio button                  |
| Checkbox   | <input>    | Checkbox                      |
| Svg        | <svg>      | SVG container                 |
| Icon       | <svg>      | Icon from icon sprite         |
| IconText   | <div>      | Icon + text combination       |
| Button     | <button>   | Button with icon/text support |
| Img        | <img>      | Image element                 |
| Iframe     | <iframe>   | Embedded frame                |
| Video      | <video>    | Video element                 |

Usage examples:
  { Box: { padding: 'A', background: 'surface' } }
  { Flex: { flow: 'y', gap: 'B', align: 'center center' } }
  { Grid: { columns: 'repeat(3, 1fr)', gap: 'A' } }
  { Link: { text: 'Click here', href: '/dashboard' } }
  { Button: { text: 'Submit', theme: 'primary', icon: 'check' } }
  { Icon: { name: 'chevronLeft' } }
  { Img: { src: 'photo.png', boxSize: 'D D' } }
"""


@mcp.resource("symbols://reference/event-handlers")
def get_event_handlers() -> str:
    """Event handler reference for Symbols.app."""
    return """# Symbols Event Handlers (DOMQL)

All event handlers are flat top-level keys (`onClick`, `onInit`, …). NEVER use `on: {}` wrapper (FORBIDDEN). NEVER read `el.on.X` at runtime (FORBIDDEN) — read `el.onClick` flat.

## Lifecycle Events — signature: (el, state, context, options?)
  onInit:           (el, s, ctx) => {}     // Before DOM creation
  onAttachNode:     (el, s, ctx) => {}     // DOM created, not yet attached
  onCreate:         (el, s, ctx) => {}     // Full setup done (children, events, effects)
  onComplete:       (el, s, ctx) => {}     // Alias of onCreate
  onRender:         (el, s, ctx) => {}     // After initial render
  onRenderRouter:   (el, s, ctx) => {}     // Router-specific post-render
  onUpdate:         (el, s, ctx) => {}     // After el.update()
  onBeforeUpdate:   (changes, el, s, ctx) => {}   // Return false to cancel
  onStateUpdate:    (changes, el, s, ctx) => {}
  onBeforeStateUpdate: (changes, el, s, ctx) => {}// Return false to cancel
  onFrame:          (el, s, ctx) => {}     // requestAnimationFrame loop

## DOM Events — signature: (event, el, state)
  onClick:     (e, el, s) => {}
  onInput:     (e, el, s) => {}
  onChange:    (e, el, s) => {}
  onKeydown:   (e, el, s) => {}
  onKeyup:     (e, el, s) => {}
  onDblclick:  (e, el, s) => {}
  onMouseover: (e, el, s) => {}
  onMouseout:  (e, el, s) => {}
  onWheel:     (e, el, s) => {}
  onSubmit:    (e, el, s) => {}
  onBlur:      (e, el, s) => {}
  onFocus:     (e, el, s) => {}
  onScroll:    (e, el, s) => {}
  onLoad:      (e, el, s) => {}
  // any onCustomEvent — detected structurally

## Calling Functions — el.call lookup: methods → functions → utils → element prototype
  onClick: (e, el)    => el.call('saveDraft', payload)    // registered function
  onClick: (e, el, s) => el.call('findUser', s).save()    // chained
  onInit:  (el)       => { this.call('warmup') }           // inside lifecycle, this-bound

## State Updates (signal-based, batched)
  onClick: (e, el, s) => s.update({ count: s.count + 1 })
  onClick: (e, el, s) => s.toggle('isActive')
  onClick: (e, el, s) => s.rootUpdate({ modal: '/add-item' })
  onClick: (e, el, s) => s.setByPath('user.profile.name', 'Nika')

## Navigation
  onClick: (e, el)    => { e.preventDefault(); el.router('/dashboard', el.getRoot()) }

## Cleanup Pattern (return cleanup from lifecycle)
  onRender: (el, s) => {
    const interval = setInterval(() => { /* ... */ }, 1000)
    return () => clearInterval(interval)   // called on element removal
  }

## Polyglot
  onClick: (e, el) => el.call('setLang', 'ka')
  text:    '{{ hello | polyglot }}'                    // reactive (template re-evaluates on lang change)

## Theme (NEVER setAttribute('data-theme', ...) directly)
  import { changeGlobalTheme } from 'smbls'                // import path is `smbls`, NOT `@symbo.ls/scratch`
  // Wrap in a registered project function so it's import-safe across frank serialization:
  // functions/switchTheme.js → export function switchTheme () {{ changeGlobalTheme(next, this.context.designSystem) }}
  onClick: (e, el) => el.call('switchTheme')
"""


# ---------------------------------------------------------------------------
# PROMPTS — Reusable prompt templates for common tasks
# ---------------------------------------------------------------------------


@mcp.prompt()
def symbols_component_prompt(description: str, component_name: str = "MyComponent") -> str:
    """Prompt template for generating a Symbols.app DOMQL component."""
    return f"""Generate a Symbols.app DOMQL component with these requirements:

Component Name: {component_name}
Description: {description}

Follow these strict rules:
- Use DOMQL syntax ONLY — flat element API, no `props: {{}}` wrapper, no `on: {{}}` wrapper, reactive prop functions are `(el, s)` (NEVER `({{ props, state }})`).
- Components are plain objects with named exports: `export const {component_name} = {{ ... }}`
- **MANDATORY: ALL values MUST use design system tokens.** ZERO px, ZERO hex/rgb/hsl, ZERO raw ms. Sequence families (typography, spacing, timing) share the letter alphabet but each generates its own values from base × ratio — `fontSize: 'B'` ≠ `padding: 'B'` ≠ `transition: 'B'`. NO custom-named spacing tokens — only the generated sequence + sub-tokens (`A1`, `A2`, …). Name-based families: colors (`primary`, `surface`, `gray.5`, `blue.7`, `gray+20`), themes, gradients, shadows.
- **MANDATORY: All user-facing text via polyglot** — `'{{{{ key | polyglot }}}}'` template or `(el) => el.call('polyglot', 'key')`. NEVER hardcode user-facing strings.
- **MANDATORY: All data fetching via declarative `fetch:` prop** (@symbo.ls/fetch). NEVER `window.fetch` / `axios` in components.
- **MANDATORY: All metadata via `metadata: {{...}}`** (@symbo.ls/helmet). NEVER `document.title = …` or `<head>` injection.
- **MANDATORY: All navigation via `el.router(path, el.getRoot())`**. NEVER `window.location`.
- NO imports between project files — reference components by PascalCase key, call functions via `el.call('fnName', …)`.
- All folders flat — no subfolders.
- Use the default library — Button, Avatar, Icon, Field, Modal, etc. via `extends: 'Name'`.
- Include responsive breakpoints (`@tabletS`, `@mobileL`).
- Follow modern UI/UX: visual hierarchy, minimal cognitive load, confident typography.
- NO direct DOM manipulation — banned: `document.*`, `el.node.style.X = …`, `addEventListener`, `classList`, `innerHTML`, `setAttribute`, `parentNode`/`children` traversal.

Output ONLY the JavaScript code."""


@mcp.prompt()
def symbols_migration_prompt(source_framework: str = "React") -> str:
    """Prompt template for migrating code to Symbols.app DOMQL."""
    return f"""You are migrating {source_framework} code to Symbols.app DOMQL (modern smbls stack).

Key conversion rules for {source_framework}:
- Components become plain objects (never functions / classes)
- NO imports between project files (only `pages/index.js` imports page modules)
- All folders are flat — no subfolders
- Use `extends`/`childExtends` (always plural — singular forms are forbidden)
- Flat element API: props are flat on the element (no `props: {{}}` wrapper, no `el.props.X` reads)
- Events use flat `onX` (no `on: {{}}` wrapper, no `el.on.X` reads). DOM events: `(e, el, s)`. Lifecycle: `(el, s, ctx)`.
- Reactive prop functions are `(el, s)` — NEVER `({{ props, state }})` (FORBIDDEN)
- **MANDATORY: ALL values MUST use design system tokens** — ZERO px, hex, rgb, hsl, ZERO raw durations
- State: `state: {{ key: val }}` + `s.update({{ key: newVal }})`. Signal-backed reactive store.
- Effects: prefer signal-driven reactive prop functions over imperative `onRender`. For initial setup use `onInit`. For state-driven side effects use `onStateUpdate(changes, el, s, ctx)`.
- Lists: `children: (el, s) => s.items, childrenAs: 'state', childExtends: 'Item'`
- Data fetching: use the declarative `fetch:` prop (@symbo.ls/fetch). Caching, dedup, retry, refetch-on-focus are built in. NEVER reimplement them with `window.fetch`/`axios`.
- Translations: use polyglot — `'{{{{ key | polyglot }}}}'` or `el.call('polyglot', 'key')`. NEVER hardcoded English.
- SEO/metadata: `metadata: {{...}}` per page (@symbo.ls/helmet) — NEVER `document.title` writes or `<head>` injection.
- Routing: `el.router(path, el.getRoot())` — NEVER `window.location.*`.
- Theme: `changeGlobalTheme()` from @symbo.ls/scratch — NEVER `setAttribute('data-theme', …)`.
- The default library provides Button, Avatar, Field, Modal, etc. — use them via `extends: 'Name'`.

Provide the {source_framework} code to convert and I will output clean DOMQL."""


@mcp.prompt()
def symbols_project_prompt(description: str) -> str:
    """Prompt template for scaffolding a complete Symbols project."""
    return f"""Create a complete Symbols.app project (DOMQL + modern smbls stack):

Project Description: {description}

Required structure (symbols/ folder):
- index.js (entry: import create from 'smbls', import context, create(app, context))
- app.js (root app with routes: (pages) => pages, app-level metadata via @symbo.ls/helmet)
- config.js (theme defaults, router config, db adapter for @symbo.ls/fetch)
- context.js (re-exports: state, pages, designSystem, components, functions, methods, snippets, polyglot)
- state.js (app state — defaults like {{ lang: 'en', theme: 'auto' }})
- dependencies.js (external npm packages for the runtime importmap only — never the framework plugins: fetch, polyglot, helmet and router register themselves from context)
- components/ (PascalCase files, named exports — flat, no subfolders)
- pages/ (dash-case files, camelCase exports, route mapping in pages/index.js — only file allowed to import siblings)
- functions/ (camelCase, called via el.call() — NEVER imported into components)
- methods/ (camelCase, called via this.call() / el.call() in lifecycle methods)
- designSystem/ (color, theme, typography, spacing, font, icons, svg_data — ALWAYS lowercase keys)
- snippets/ (reusable snippets)
- cases.js (root-level — global conditional cases for `.isX` / `$isX` patterns)

The project uses the default library (default.symbo.ls) which provides Button, Avatar, Icon, Field, Modal, Badge, Progress, TabSet, and 120+ more components — reference by PascalCase key, no imports needed.

Modern stack (configure in context):
- @symbo.ls/router for SPA routing — `el.router(path, el.getRoot())` (Rule 42)
- @symbo.ls/fetch for declarative data — `db: {{ adapter: 'supabase'|'rest'|'local', ... }}` + `fetch:` prop on elements (Rule 47)
- @symbo.ls/polyglot for translations — `'{{{{ key | polyglot }}}}'` template (reactive) + `el.call('polyglot', 'key')` (imperative). NO `t` or `tr` function exists. (Rule 48)
- @symbo.ls/helmet for SEO — page-level `metadata: {{...}}` (Rule 49)
- @symbo.ls/scratch + `changeGlobalTheme()` for theme (Rule 50)

Rules:
- DOMQL syntax only — flat element API, flat onX events, reactive functions `(el, s)`. NO `props: {{}}`, NO `on: {{}}`, NO `({{ props }})`.
- Design tokens for ALL values — `padding: 'A'` not `'16px'`. NO hex, NO rgb, NO hsl. Each ratio family (typography, spacing, timing) has its own sequence: same letter resolves to different values (`fontSize: 'B'` ≠ `padding: 'B'` ≠ `transition: 'B'`). No custom-named spacing tokens.
- Components are plain objects, never functions / classes.
- No imports between project files (only `pages/index.js`).
- All folders completely flat — no subfolders.
- All user-facing text wrapped in polyglot.
- All data fetching via declarative `fetch:` prop.
- All metadata via @symbo.ls/helmet.
- All navigation via `el.router()`.
- NO direct DOM manipulation (banned: `document.*`, `addEventListener`, `classList`, `innerHTML`, `setAttribute`, etc.).

Generate all files with complete, production-ready code."""


@mcp.prompt()
def symbols_review_prompt() -> str:
    """Prompt template for reviewing Symbols/DOMQL code."""
    return """Review this Symbols/DOMQL code for compliance and best practices.

Check for these violations:
1. Forbidden syntax leftovers: `extend` → `extends`, `childExtend` → `childExtends`, `props: {}` wrapper, `on: {}` wrapper, `el.props.X` reads, `el.on.X` reads, reactive prop signature `({ props, state })` instead of `(el, s)`
2. Imports between project files (FORBIDDEN — only `pages/index.js` may import sibling pages)
3. Function-based / class-based components (must be plain objects)
4. Subfolders inside components/, pages/, functions/, methods/, designSystem/, snippets/
5. Hardcoded values: pixels, hex/rgb/hsl colors, raw durations (must be design system tokens)
6. Wrong event signatures — DOM events: `(e, el, s)`, lifecycle: `(el, s, ctx)`, before/state-update: `(changes, el, s, ctx)`
7. Default exports for components (must be named: `export const X = {...}`)
8. Standard HTML attrs wrapped in `attr: {}` (must be flat at root; `attr: {}` only for non-standard / custom attrs)
9. Hardcoded user-facing strings (must use polyglot — `'{{ key | polyglot }}'` or `el.call('polyglot', 'key')`)
10. Raw `window.fetch` / `axios` in components (must use declarative `fetch:` prop via @symbo.ls/fetch)
11. `document.title = …` / `<head>` injection (must use @symbo.ls/helmet `metadata: {...}`)
12. `window.location.*` for navigation (must use `el.router(path, el.getRoot())`)
13. `setAttribute('data-theme', ...)` / `matchMedia('(prefers-color-scheme: dark)')` (must use `changeGlobalTheme()` from @symbo.ls/scratch)
14. Direct DOM manipulation: `document.querySelector`, `getElementById`, `addEventListener`, `classList.toggle`, `innerHTML`, `appendChild`, `parentNode`/`children` traversal, `style.X = …`
15. Module-level helper variables / functions outside the export (lost during platform serialization — move to functions/ + el.call)
16. Inline `<svg>` markup in components (must use Icon component + designSystem/icons)
17. `extends: 'Flex'` / `extends: 'Box'` / `extends: 'Text'` (replace with `flow:`/`align:`)
18. Pages extending `'Flex'` instead of `'Page'`
19. Chained CSS selectors `'@dark :hover'` (must nest separately)
20. UPPERCASE design system keys (`COLOR`, `THEME`) (must be lowercase)

Provide:
- Issues found with line references and rule numbers (RULES.md Rule N)
- Corrected code for each issue
- Overall compliance score (1-10)
- Improvement suggestions

Paste your code below:"""


@mcp.prompt()
def symbols_convert_html_prompt() -> str:
    """Prompt template for converting HTML to Symbols.app DOMQL components."""
    return """Convert the provided HTML/CSS to Symbols.app DOMQL components.

Conversion rules:
- `<div>` with flex → drop wrapper, add `flow: 'x'`/`flow: 'y'` (NEVER `extends: 'Flex'`); `<div>` with grid → `display: 'grid'`. Plain wrappers don't need any extends.
- `<span>` / `<p>` / `<h1>`-`<h6>` → keep semantic via `tag` (P, H1–H6 exist).
- `<a>` → `extends: 'Link'`, `href` flat at root (NEVER `attr: { href }`).
- `<button>` → `extends: 'Button'` (supports `icon`/`text`).
- `<input>` → `Input` / `Radio` / `Checkbox` based on type. Standard HTML attrs (placeholder, type, value, disabled, required) flat at root, NOT in `attr: {}`.
- `<img>` → `Img`.
- `<form>` → `Form` (or `tag: 'form'`).
- `<ul>` / `<ol>` + `<li>` → `children` array + `childExtends: 'ItemName'`.
- CSS px → design-system sequence tokens. **Each family (typography, spacing, timing) generates its own values from `{ base, ratio }`** — same letter resolves to different values across families. Default spacing scale (`base:16, ratio:1.618`): `A`≈16px, `B`≈26px, `C`≈42px. Default typography (`base:16, ratio:1.25`): `A`≈16px, `B`≈20px, `C`≈25px. Sub-tokens (`A1`, `A2`, etc.) for in-between within each family. Pick the sequence that matches the prop, NOT a custom-named token.
- CSS colors → theme tokens (`primary`, `surface`, `gray.5`, `blue+20`). NEVER hex / rgb / hsl.
- Durations → timing-sequence tokens (`transition: 'B'` ≈ 200ms, NOT raw `200ms`).
- Media queries → `@tabletS`, `@mobileL`, `@dark`, `@light` (NEVER chain selectors).
- CSS classes → flatten as component properties (no className prop).
- id/class attrs → not needed (PascalCase keys + cases.js handle it).
- Hardcoded user-facing text → polyglot template `'{{ key | polyglot }}'`.
- Raw event handlers (`onclick="..."`, `addEventListener`) → flat `onClick`/`onInput` props on the element.
- `<head>` `<title>` / `<meta>` → page-level `metadata: {...}` via @symbo.ls/helmet.
- Hardcoded data fetches / `<script>` tags doing API calls → declarative `fetch:` prop via @symbo.ls/fetch.
- `<svg>` icons → `Icon` component + `designSystem/icons` (NEVER inline SVG, NEVER `tag: 'svg'`).

Output clean DOMQL with named exports — flat element API, no `props: {}` / `on: {}` / `({ props })`. Named exports only.

Paste the HTML below:"""


@mcp.prompt()
def symbols_design_review_prompt() -> str:
    """Prompt template for visual/design audit against the design system."""
    return """Review this Symbols component for design system compliance.

Check:
1. Spacing/typography/timing use the **right sequence per family** — `padding`/`margin`/`gap`/`width` etc. from spacing scale; `fontSize`/`lineHeight` from typography scale; `transition` duration from timing scale. Same letter (e.g. `'B'`) resolves to different values per family — that's expected. NO raw px / ms / hex / rgb / hsl. NO custom-named spacing tokens (only the generated sequence + sub-tokens).
2. Colors come from theme, not hardcoded hex/rgb
3. Typography uses design system scale (fontSize tokens)
4. Responsive breakpoints present (@tabletS, @mobileL)
5. Visual hierarchy is clear (heading sizes, spacing rhythm)
6. Interactive elements have hover/focus/active states
7. Accessibility: focus-visible, ARIA attributes where needed
8. Consistent use of theme variants (primary, secondary, card, dialog)
9. Layout uses Flex/Grid with proper alignment tokens

Provide design improvement suggestions with corrected code.

Paste your component code below:"""


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def _print_banner(transport: str, host: str | None = None, port: int | None = None) -> None:
    """Write a startup banner to stderr.

    stderr is safe — stdio MCP only uses stdout for JSON-RPC frames.
    """
    where = f"http://{host}:{port}" if transport == "sse" else "stdio (waiting for JSON-RPC client on stdin)"
    print(f"symbols-mcp {PACKAGE_VERSION} → {where}", file=sys.stderr, flush=True)
    if transport != "sse":
        print("  (running in a terminal? this server expects a JSON-RPC client — Ctrl-C to exit)", file=sys.stderr, flush=True)


def main():
    """Run the Symbols MCP server."""
    transport = os.getenv("MCP_TRANSPORT", "stdio")
    # The Symbols credential is used on stdio only (docs/F1B-STDIO-LOGIN.md, C8).
    credentials.set_transport(transport)

    try:
        if transport == "sse":
            # Loopback by default; a network bind needs MCP_ALLOW_REMOTE_BIND=1
            # and prints a warning (symbols_mcp/network_bind.py). FastMCP's
            # run() takes no host/port: they go into its settings.
            try:
                host, port, warning = sse_bind(os.environ)
            except BindRefused as refused:
                print(refused, file=sys.stderr, flush=True)
                sys.exit(2)
            mcp.settings.host, mcp.settings.port = host, port
            if warning:
                # FastMCP's DNS rebinding protection allows loopback Host
                # headers only; the operator chose a network bind.
                mcp.settings.transport_security = None
                print(warning, file=sys.stderr, flush=True)
            _print_banner(transport, host, port)
            mcp.run(transport="sse")
        else:
            _print_banner(transport)
            mcp.run(transport="stdio")
    except KeyboardInterrupt:
        # Ctrl-C — asyncio.Runner injects this into run_until_complete on
        # Python 3.11+. Swallow it so the user gets a clean exit instead of
        # a 40-line traceback ending in `raise KeyboardInterrupt()`.
        print("symbols-mcp: interrupted, shutting down", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
