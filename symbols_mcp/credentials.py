"""Where the server gets its Symbols credential, and how it keeps it out of answers.

The contract (docs/F1B-STDIO-LOGIN.md):

- No tool takes a credential. The server reads it on each call from its own
  environment (`SYMBOLS_TOKEN`, then `SMBLS_TOKEN`; `SYMBOLS_API_KEY` for an
  integration key), else from the Symbols CLI sign-in in `$HOME/.smblsrc` —
  the profile of the API base this server calls, nothing else.
- A CLI profile's token goes only to that profile's own API host.
- Read only: nothing here writes, refreshes or deletes the CLI config.
- On a network transport (SSE) no credential is used: the sign-in belongs to
  the person who runs the server, and a network transport serves other callers.
- Each credential value the server can see is replaced with `[redacted]` in
  every answer, error and log line.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

TOKEN_ENV = ("SYMBOLS_TOKEN", "SMBLS_TOKEN")
API_KEY_ENV = "SYMBOLS_API_KEY"
# Every variable that can hold a Symbols secret: kept out of child processes
# and out of every answer.
SECRET_ENV = TOKEN_ENV + (
    API_KEY_ENV,
    "SYMBOLS_REFRESH_TOKEN",
    "SYMBOLS_CLI_SESSION_KEY",
    "SMBLS_CLI_SESSION_KEY",
    "PLUGIN_CLI_SESSION_KEY",
)
# The CLI's token fields, in the order the CLI reads them.
TOKEN_FIELDS = ("authToken", "token", "accessToken", "jwt")
SECRET_FIELDS = TOKEN_FIELDS + ("refreshToken", "cliSessionKey")
# Argument names a tool call may never carry (compared lower-case).
CREDENTIAL_ARGS = frozenset({
    "password", "token", "api_key", "apikey", "access_token", "accesstoken",
    "refresh_token", "refreshtoken", "jwt", "secret",
})

DEFAULT_API_BASE = "https://api.symbols.app"
RC_FILE = ".smblsrc"
REDACTED = "[redacted]"
_MIN_SECRET_LEN = 8  # shorter strings are not credentials and would mangle text

SETUP_STEPS = (
    "To connect a Symbols account, set it up outside this chat:\n"
    "1. Run `smbls login` in a terminal (the Symbols CLI sign-in), then call `login` again.\n"
    "2. Or set `SYMBOLS_TOKEN` (or `SYMBOLS_API_KEY` for an integration key) in the `env` "
    "block of this server in your MCP client config, then restart the server.\n"
    "Never paste a password, token or key into the chat."
)

NETWORK_TRANSPORT_TEXT = (
    "Project tools and `login` need the stdio server. They use the Symbols sign-in of "
    "the person who runs the server, and a network transport serves other callers, so "
    "this server uses no credential here. Run it over stdio (the default), or use the "
    "Symbols CLI."
)


def refusal_text(names: list[str]) -> str:
    """The answer to a call that still sends a credential argument. Names only."""
    return (
        f"This tool takes no credential argument (sent: {', '.join(sorted(names))}). "
        "The Symbols MCP server reads the credential from its own environment or from "
        "the Symbols CLI sign-in, never from the chat. Treat a value already sent in a "
        "chat as exposed.\n\n" + SETUP_STEPS
    )


@dataclass(frozen=True)
class Credential:
    kind: str  # "token" | "api_key"
    value: str
    source: str  # "environment" | "CLI sign-in"
    api_base: str

    def header(self) -> dict:
        scheme = "ApiKey" if self.kind == "api_key" else "Bearer"
        return {"Authorization": f"{scheme} {self.value}"}

    def __repr__(self) -> str:  # never the value, not even in a traceback
        return f"Credential(kind={self.kind!r}, source={self.source!r}, api_base={self.api_base!r})"

    __str__ = __repr__


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------

_transport: str | None = None


def set_transport(name: str) -> None:
    global _transport
    _transport = name


def on_stdio() -> bool:
    return (_transport or os.getenv("MCP_TRANSPORT", "stdio")) == "stdio"


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


def normalize_base(url: str | None) -> str:
    """scheme://host[:port][/path] — lower-case scheme and host, no trailing `/`."""
    if not url or not isinstance(url, str):
        return ""
    parts = urlsplit(url.strip())
    if not parts.scheme or not parts.netloc:
        return url.strip().rstrip("/")
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}"


def _env(name: str) -> str:
    value = (os.environ.get(name) or "").strip()
    # A desktop host that leaves an unset setting as its placeholder.
    if value.startswith("${") and value.endswith("}"):
        return ""
    return value


def rc_path() -> Path:
    return Path.home() / RC_FILE


def load_cli_config() -> dict:
    """The CLI config as a dict; {} when it is missing or unreadable. Read only."""
    try:
        data = json.loads(rc_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _first_token(record: dict) -> str:
    for field in TOKEN_FIELDS:
        value = record.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _cli_token(state: dict, api_base: str) -> str:
    want = normalize_base(api_base)
    profiles = state.get("profiles")
    if isinstance(profiles, dict):
        for key, record in profiles.items():
            if isinstance(record, dict) and normalize_base(key) == want:
                return _first_token(record)
        return ""
    # Legacy flat shape: one token, for its apiBaseUrl (the CLI's default when unset).
    if normalize_base(state.get("apiBaseUrl") or DEFAULT_API_BASE) == want:
        return _first_token(state)
    return ""


def resolve(api_base: str) -> Credential | None:
    """The credential this server uses for `api_base`, or None. Never on SSE."""
    if not on_stdio():
        return None
    for name in TOKEN_ENV:
        value = _env(name)
        if value:
            return Credential("token", value, "environment", api_base)
    value = _env(API_KEY_ENV)
    if value:
        return Credential("api_key", value, "environment", api_base)
    value = _cli_token(load_cli_config(), api_base)
    if value:
        return Credential("token", value, "CLI sign-in", api_base)
    return None


def cli_active_base() -> str:
    """The CLI's active channel (`currentApiBaseUrl`), or ''."""
    value = load_cli_config().get("currentApiBaseUrl")
    return value if isinstance(value, str) else ""


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------

_cache_key: tuple | None = None
_cache_val: frozenset = frozenset()


def _collect(record, out: set) -> None:
    if not isinstance(record, dict):
        return
    for field in SECRET_FIELDS:
        value = record.get(field)
        if isinstance(value, str):
            out.add(value.strip())


def known_secrets() -> frozenset:
    """Every credential value the server can see: env and every CLI config field."""
    global _cache_key, _cache_val
    env = tuple(os.environ.get(name) or "" for name in SECRET_ENV)
    path = rc_path()
    try:
        st = path.stat()
        stamp = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = (str(path), None, None)
    key = (env, stamp)
    if key == _cache_key:
        return _cache_val
    found: set = {value.strip() for value in env}
    state = load_cli_config()
    _collect(state, found)
    profiles = state.get("profiles")
    if isinstance(profiles, dict):
        for record in profiles.values():
            _collect(record, found)
    keys = state.get("cliSessionKeys")
    if isinstance(keys, dict):
        found.update(v.strip() for v in keys.values() if isinstance(v, str))
    _cache_val = frozenset(v for v in found if len(v) >= _MIN_SECRET_LEN)
    _cache_key = key
    return _cache_val


_SHAPES = (
    (re.compile(r"(?i)\b(bearer|apikey)(\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1\2" + REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"), REDACTED),
    (re.compile(r"\bsk_(?:live|test)_[A-Za-z0-9]{8,}"), REDACTED),
)


def redact(text, secrets: frozenset | None = None, shapes: bool = False):
    """`text` with each known credential value replaced; with `shapes`, also any
    bearer / API-key / JWT shape (for error texts and log lines)."""
    if not isinstance(text, str) or not text:
        return text
    for value in sorted(secrets if secrets is not None else known_secrets(), key=len, reverse=True):
        if value in text:
            text = text.replace(value, REDACTED)
    if shapes:
        for pattern, repl in _SHAPES:
            text = pattern.sub(repl, text)
    return text


def redact_value(value, secrets: frozenset | None = None):
    """Redact every string inside a JSON-like value (structured tool output)."""
    secrets = secrets if secrets is not None else known_secrets()
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, dict):
        return {k: redact_value(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(v, secrets) for v in value]
    if isinstance(value, tuple):
        return tuple(redact_value(v, secrets) for v in value)
    return value


def credential_args(arguments) -> list[str]:
    """The credential argument names a call carries (names, never values)."""
    if not isinstance(arguments, dict):
        return []
    return sorted(name for name in arguments if str(name).lower() in CREDENTIAL_ARGS)


def child_env() -> dict:
    """The environment for a child process: the server's, minus every secret name."""
    return {k: v for k, v in os.environ.items() if k not in SECRET_ENV}
