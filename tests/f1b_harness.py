"""Harness for the credential-contract tests. Made-up values only.

- `canary()`: a made-up credential string. A test puts it in the server's
  environment or its CLI config and checks it never reaches any exit.
- `StubApi`: a stand-in for the Symbols API on 127.0.0.1. It records each
  request (method, path, Authorization header) and answers per route.
- `write_rc()`: writes a fixture Symbols CLI config into the test's temp HOME.
- `node_rpc()`: runs the Node server over stdio JSON-RPC with an environment
  built from scratch (PATH + the temp HOME + the test's own names).
"""

import json
import os
import secrets
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE_SERVER = ROOT / "bin" / "symbols-mcp.cjs"

# Input names no tool may take (compared lower-case).
FORBIDDEN_INPUTS = {
    "password", "token", "api_key", "apikey", "access_token", "accesstoken",
    "refresh_token", "refreshtoken", "jwt", "secret",
}

# The project tools, with arguments that reach the API.
PROJECT_CALLS = {
    "list_projects": {},
    "create_project": {"name": "Stub"},
    "get_project": {"project": "stub"},
    "save_to_project": {"project": "stub", "changes": '{"components": {"A": {"padding": "A"}}}'},
    "publish": {"project": "stub"},
    "push": {"project": "stub", "environment": "dev"},
}

# One call per tool that still sends a credential argument (an old caller).
CREDENTIAL_ARG_CALLS = [
    ("login", {"email": "someone@example.test", "password": None}),
    ("list_projects", {"token": None}),
    ("create_project", {"name": "Stub", "api_key": None}),
    ("get_project", {"project": "stub", "token": None}),
    ("save_to_project", {"project": "stub", "changes": "{}", "api_key": None}),
    ("publish", {"project": "stub", "token": None}),
    ("push", {"project": "stub", "password": None}),
    ("get_project_rules", {"token": None}),
]

ACCOUNT = {"name": "Stub Person", "email": "stub@example.test", "username": "stub"}
PROJECT_ID = "64b0000000000000000000c1"


def canary(tag: str = "t") -> str:
    return f"f1b-canary-{tag}-{secrets.token_hex(12)}"


def with_value(args: dict, value: str) -> dict:
    """The call's arguments with each None replaced by `value`."""
    return {k: (value if v is None else v) for k, v in args.items()}


def assert_absent(needles, *haystacks):
    for needle in needles:
        for hay in haystacks:
            assert needle not in (hay or ""), f"credential reached an exit: …{(hay or '')[:300]}"


class StubApi:
    """A local stand-in for the Symbols API. Never a Symbols host."""

    def __init__(self):
        self.requests: list[tuple[str, str, str | None]] = []
        self.routes: dict[tuple[str, str], tuple[int, object, str]] = {}
        self.reset_routes()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                stub.requests.append((self.command, self.path, self.headers.get("Authorization")))
                status, body, ctype = stub.match(self.command, self.path)
                payload = body if isinstance(body, bytes) else (
                    body.encode() if isinstance(body, str) else json.dumps(body).encode())
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PATCH = do_DELETE = _answer  # noqa: N815

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def reset_routes(self):
        ok_write = {"success": True, "data": {"_id": PROJECT_ID, "key": "stub", "name": "Stub",
                                              "value": "1.0.1", "config": {"mode": "published"}}}
        self.routes = {
            ("GET", "/core/auth/me"): (200, {"success": True, "data": {"user": dict(ACCOUNT)}}, "application/json"),
            ("GET", "/core/projects/key/"): (200, {"success": True, "data": {"_id": PROJECT_ID, "components": {}}}, "application/json"),
            ("GET", "/core/projects/"): (200, {"success": True, "data": {"_id": PROJECT_ID, "components": {}}}, "application/json"),
            ("GET", "/core/projects"): (200, {"success": True, "data": [{"name": "Stub", "key": "stub", "_id": PROJECT_ID}]}, "application/json"),
            ("POST", "/core/projects"): (200, ok_write, "application/json"),
        }

    def route(self, method, prefix, status, body, ctype="application/json"):
        self.routes[(method, prefix)] = (status, body, ctype)

    def match(self, method, path):
        best = None
        for (m, prefix), answer in self.routes.items():
            if m == method and path.startswith(prefix) and (best is None or len(prefix) > len(best[0])):
                best = (prefix, answer)
        return best[1] if best else (404, {"success": False, "error": "not_found"}, "application/json")

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        return False


def write_rc(home: Path, data: dict) -> tuple[Path, bytes]:
    """Write a fixture CLI config; return its path and bytes (to check no write)."""
    path = Path(home) / ".smblsrc"
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path, path.read_bytes()


def node_rpc(requests, home: Path, **env_names):
    """Run the Node server over stdio. Returns ({id: reply}, stdout, stderr)."""
    lines = [json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                         "params": {"protocolVersion": "2025-03-26"}})]
    for i, (method, params) in enumerate(requests, start=1):
        lines.append(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}))
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home)}
    env.update({k: str(v) for k, v in env_names.items()})
    proc = subprocess.run(["node", str(NODE_SERVER)], input="\n".join(lines) + "\n",
                          capture_output=True, text=True, timeout=60, env=env)
    replies = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            msg = json.loads(line)
            replies[msg.get("id")] = msg
    return replies, proc.stdout, proc.stderr


def tool_calls(calls):
    """[(name, args)] → JSON-RPC tools/call requests for node_rpc."""
    return [("tools/call", {"name": name, "arguments": args}) for name, args in calls]
