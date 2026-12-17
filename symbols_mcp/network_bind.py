"""Where the SSE transport listens.

`MCP_TRANSPORT=sse` serves every tool over HTTP with no authentication, so it
listens on the loopback address by default (127.0.0.1, FastMCP's own default,
with its DNS rebinding protection). A non-loopback `MCP_HOST` needs an explicit
opt-in, `MCP_ALLOW_REMOTE_BIND=1`, and then prints a warning line. Without the
opt-in the server refuses to start and names the opt-in.
"""

from __future__ import annotations

import ipaddress

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8080
OPT_IN = "MCP_ALLOW_REMOTE_BIND"


class BindRefused(RuntimeError):
    """A network bind without the opt-in; `str(e)` is the line to print."""


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def sse_bind(environ) -> tuple[str, int, str | None]:
    """(host, port, warning line or None) for the SSE transport, or BindRefused."""
    host = (environ.get("MCP_HOST") or DEFAULT_HOST).strip()
    port = int(environ.get("MCP_PORT") or DEFAULT_PORT)
    if is_loopback(host):
        return host, port, None
    if environ.get(OPT_IN) == "1":
        return host, port, (
            f"symbols-mcp: WARNING: the SSE server listens on {host}:{port} with no "
            "authentication; every host that can reach this address can call every tool. "
            f"Unset MCP_HOST (and {OPT_IN}) to listen on {DEFAULT_HOST} only."
        )
    raise BindRefused(
        f"symbols-mcp: refusing to listen on {host}:{port}: the SSE transport has no "
        f"authentication. Use the default {DEFAULT_HOST}, or set {OPT_IN}=1 to accept "
        "that every host that can reach this address can call every tool."
    )
