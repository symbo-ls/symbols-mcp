"""The tracked desktop bundle (symbols-mcp.mcpb) is current.

The bundle is a build of manifest.json and the Node server (`mcpb pack`).
Its manifest names the package version, takes the token only in a protected
setting with no stored value, and its server's `login` takes no arguments
and no tool takes a credential. A release that changes the version rebuilds
the bundle.
"""

import json
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / "symbols-mcp.mcpb"
CREDENTIAL_PROP = re.compile(
    r"\b(password|token|api_key|apiKey|access_token|refresh_token|jwt|secret)\s*:\s*\{\s*type", re.I)


def _manifest():
    with zipfile.ZipFile(BUNDLE) as z:
        return json.loads(z.read("manifest.json"))


def _server():
    with zipfile.ZipFile(BUNDLE) as z:
        entry = _manifest()["server"]["entry_point"]
        assert entry == "bin/symbols-mcp.cjs", entry
        return z.read(entry).decode("utf-8")


def test_bundle_manifest_matches_the_package_version():
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert _manifest()["version"] == package["version"]


def test_bundle_manifest_holds_no_credential_value():
    manifest = _manifest()
    fields = manifest.get("user_config") or {}
    secret = {k: v for k, v in fields.items() if v.get("sensitive") is True}
    assert secret, "no sensitive user_config field"
    for key, field in secret.items():
        assert "default" not in field and field.get("required") is False, key
    env = manifest["server"]["mcp_config"].get("env") or {}
    assert env == {"SYMBOLS_TOKEN": "${user_config.symbols_token}"}, env


def test_bundle_server_takes_no_credential_argument():
    server = _server()
    assert not CREDENTIAL_PROP.search(server), CREDENTIAL_PROP.search(server).group(0)
    login = re.search(r"name: 'login',[\s\S]{0,600}?inputSchema: (\{[^\n]*\})", server)
    assert login and login.group(1) == "{ type: 'object', properties: {} }", login and login.group(0)


def test_packages_leave_the_docs_folder_in_the_repository():
    """The bundle and the PyPI source file carry the program, its rules and its tests."""
    with zipfile.ZipFile(BUNDLE) as z:
        assert [n for n in z.namelist() if n.startswith("docs/")] == []
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^\[tool\.hatch\.build\.targets\.sdist\]\nexclude = \["/docs"\]$', text, re.M)
