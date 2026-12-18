"""Shipped text teaches the credential contract only (docs/F1B-STDIO-LOGIN.md).

No README, setup guide, skill, agent-rules template, bundle manifest, tool
description or help text tells an assistant to sign in with an email and a
password in the chat, or to pass a token or key to a tool. The setup it names
is `smbls login` in a terminal, or SYMBOLS_TOKEN in the server's own config.

The desktop bundle asks for the token in its own settings (a `sensitive`
user_config field the host keeps in the OS keychain) and passes it to the
server as SYMBOLS_TOKEN, never through the chat.
"""

import asyncio
import importlib
import json
import re
import shutil
from pathlib import Path

import pytest

from f1b_harness import node_rpc

server = importlib.import_module("symbols_mcp.server")

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN = [
    re.compile(r"login\(\s*email\s*,\s*password\s*\)", re.I),
    re.compile(r"\bemail and password\b", re.I),
    re.compile(r"returns a JWT", re.I),
    re.compile(r"JWT access token from login", re.I),
    re.compile(r"Use this token with", re.I),
    re.compile(r"get an access token", re.I),
    re.compile(r"login` tool with", re.I),
    re.compile(r"via `login` tool", re.I),
    # A command line an agent would fill in with a credential from the chat
    # (the CLI reference, CLI.md, is served by get_cli_reference).
    re.compile(r"--password <", re.I),
    re.compile(r"--token <", re.I),
    re.compile(r"TOKEN=<", re.I),
    # A line that tells an agent to get, print or pass the sign-in token or
    # the refresh token, or a table that offers them as fields to use: the
    # value would land in the chat. (A line that warns against it, such as
    # "Don't pass auth tokens via --token", is not an instruction to do it.)
    re.compile(r"^\s*(?:[-*#>]+\s*|\d+\.\s*)?(?:get|fetch|print|copy|pass|paste)\b[^.\n|]{0,40}?"
               r"\b(?:auth ?token|authtoken|refresh ?token|refreshtoken)\b", re.I | re.M),
    re.compile(r"`(?:authToken|refreshToken)`\s*\|", re.I),
    re.compile(r"\bneeds? an? auth ?token\b", re.I),
]

SHIPPED = sorted(
    list((ROOT / "symbols_mcp" / "skills").glob("*.md"))
    + [ROOT / "README.md", ROOT / "SETUP.md", ROOT / "manifest.json"]
    + [p for p in (ROOT / "templates").rglob("*") if p.is_file() and p.suffix in {".md", ".sh", ""}]
)


def _hits(text: str):
    return [m.group(0) for rx in FORBIDDEN for m in rx.finditer(text)]


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: str(p.relative_to(ROOT)))
def test_shipped_files_teach_no_credential_in_the_chat(path):
    assert not _hits(path.read_text(encoding="utf-8", errors="ignore"))


def test_python_tool_descriptions_and_help_teach_no_credential_in_the_chat(tmp_path):
    tools = asyncio.run(server.mcp.list_tools())
    for tool in tools:
        assert not _hits(tool.description or ""), tool.name
    assert not _hits(server._AUTH_HELP)
    project = tmp_path / "project"
    project.mkdir()
    (project / "symbols.json").write_text('{"owner": "o", "key": "k"}')
    next_step = json.loads(server.get_project_context(str(project)))["next_step"]
    assert not _hits(next_step), next_step
    assert "smbls login" in next_step, next_step


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_node_tool_descriptions_teach_no_credential_in_the_chat(isolated_home):
    replies, _, _ = node_rpc([("tools/list", {})], isolated_home)
    for tool in replies[1]["result"]["tools"]:
        text = json.dumps(tool)
        assert not _hits(text), (tool["name"], _hits(text))


def test_setup_names_the_cli_sign_in_and_the_env_variable():
    for name in ("README.md", "SETUP.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "smbls login" in text and "SYMBOLS_TOKEN" in text, name


def test_desktop_bundle_takes_the_token_in_its_own_protected_setting():
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    fields = manifest.get("user_config") or {}
    secret_fields = [k for k, v in fields.items() if v.get("sensitive") is True]
    assert secret_fields, "no sensitive user_config field"
    env = manifest["server"]["mcp_config"].get("env") or {}
    assert env.get("SYMBOLS_TOKEN") in {f"${{user_config.{k}}}" for k in secret_fields}, env
    for k in secret_fields:
        assert fields[k].get("required") is False, k
