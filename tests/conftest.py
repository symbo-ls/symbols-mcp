"""Test isolation: no test reads a real sign-in or a real credential.

The servers read a Symbols credential from their own environment and from the
Symbols CLI config in $HOME. Every test runs with HOME set to an empty temp
folder, the credential variables removed, and the API base on a closed local
port. A test that needs a credential writes a made-up one into its own temp
HOME or its own child environment.

A server child process gets an environment built from scratch (PATH + the temp
HOME + the test's own names), never a copy of the runner's environment, and
never one without HOME: with no HOME, Node and Python fall back to the
account's real home folder.
"""

import os
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

CREDENTIAL_ENV = (
    "SYMBOLS_TOKEN",
    "SMBLS_TOKEN",
    "SYMBOLS_API_KEY",
    "SYMBOLS_REFRESH_TOKEN",
    "SYMBOLS_CLI_SESSION_KEY",
    "SMBLS_CLI_SESSION_KEY",
    "PLUGIN_CLI_SESSION_KEY",
)
API_ENV = ("SYMBOLS_API_URL", "SYMBOLS_API_BASE_URL", "SMBLS_API_URL")
CLOSED_PORT_BASE = "http://127.0.0.1:9"

# At import: before any test module imports the server, which reads its API
# base once.
os.environ["HOME"] = tempfile.mkdtemp(prefix="symbols-mcp-test-home-")
for _name in CREDENTIAL_ENV + API_ENV:
    os.environ.pop(_name, None)
os.environ["SYMBOLS_API_URL"] = CLOSED_PORT_BASE
os.environ.pop("MCP_TRANSPORT", None)

import symbols_mcp  # noqa: E402

# The package under test is this checkout's, never an installed copy.
assert Path(symbols_mcp.__file__).resolve().parent.parent == ROOT, symbols_mcp.__file__


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """An empty HOME per test; no credential variable; API base on a closed port."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in CREDENTIAL_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SYMBOLS_API_URL", CLOSED_PORT_BASE)
    monkeypatch.delenv("MCP_TRANSPORT", raising=False)
    return home
