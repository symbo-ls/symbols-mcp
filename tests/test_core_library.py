"""symbols_mcp.core — the tools as a library a script imports.

Code that runs in the agent's own sandbox (Claude Code's shell) imports core,
filters results in code and prints only what matters. core returns data, not
the Markdown the MCP tools answer with, and never loads the MCP server.
"""

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from symbols_mcp import core
from symbols_mcp.core import api, frank

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = sorted((ROOT / "templates" / "skills" / "symbols" / "scripts").glob("*.py"))


def test_core_imports_without_the_mcp_server():
    """CORE-01: importing core loads neither the MCP server nor the MCP SDK."""
    code = "import sys; import symbols_mcp.core; print(sorted(m for m in sys.modules if m == 'mcp' or m.startswith(('mcp.', 'symbols_mcp.server'))))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_audit_returns_frank_findings_as_data(monkeypatch):
    """CORE-02: audit() keeps frank-audit's own findings next to the legacy fields."""
    finding = {"ruleId": "FA301", "severity": "critical", "file": "components/Card.js", "line": 1, "message": "hex"}
    harness = {"ruleId": "FA008", "severity": "structural", "file": "components/index.js", "line": 1, "message": "x"}
    monkeypatch.setattr(frank, "FRANK_AUDIT_URL", None)
    monkeypatch.setattr(frank, "_run_frank_audit", lambda *a, **k: {"findings": [finding, harness]})
    monkeypatch.setattr(frank, "_structural_checks", lambda code: [])
    result = core.audit("export const Card = { color: '#fff' }\n")
    assert result["file"] == "components/Card.js"
    assert result["findings"] == [finding]
    assert result["passed"] is False
    assert result["violations"][0]["message"] == "[FA301] hex"


def test_audit_unavailable_has_no_findings(monkeypatch):
    monkeypatch.setattr(frank, "FRANK_AUDIT_URL", None)
    monkeypatch.setattr(frank, "_run_frank_audit", lambda *a, **k: {"ok": False, "error": {"code": "E_X", "message": "m"}})
    monkeypatch.setattr(frank, "_structural_checks", lambda code: [])
    result = core.audit("export const A = {}")
    assert result["unavailable"] is True
    assert result["findings"] == []


def test_apply_edit_ops_hands_the_ops_to_the_cli_and_removes_the_file(monkeypatch):
    """CORE-03: apply_edit_ops writes the ops for the CLI and deletes the temp file."""
    seen = {}

    def fake(*args, **kwargs):
        ops_path = args[args.index("--ops") + 1]
        seen["path"] = ops_path
        seen["ops"] = json.loads(Path(ops_path).read_text())
        seen["args"] = args
        return {"ok": True, "applied": 1}

    monkeypatch.setattr(frank, "_run_frank_audit", fake)
    ops = {"ops": [{"kind": "skip", "reason": "r"}]}
    assert core.apply_edit_ops("/p/symbols", ops) == {"ok": True, "applied": 1}
    assert seen["ops"] == ops
    assert seen["args"][:2] == ("apply-edits", "/p/symbols")
    assert not os.path.exists(seen["path"])


def test_safe_fix_passes_aggressive(monkeypatch):
    calls = []
    monkeypatch.setattr(frank, "_run_frank_audit", lambda *a, **k: calls.append(a) or {})
    core.safe_fix("/d")
    core.safe_fix("/d", aggressive=True)
    assert calls == [("fix", "/d"), ("fix", "/d", "--aggressive")]


def test_to_platform_json():
    """CORE-04: to_platform_json returns the section dict, or None without exports."""
    assert core.to_platform_json("export const Card = { text: 'hi' }") == {"components": {"Card": {"text": "hi"}}}
    assert core.to_platform_json("export default { color: { primary: 'blue' } }", "designSystem") == {
        "designSystem": {"color": {"primary": "blue"}}
    }
    assert core.to_platform_json("nothing") is None


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("SYMBOLS_TOKEN", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return tmp_path / "home"


def test_project_context_is_data(tmp_path, home):
    """CORE-05: project_context returns symbols.json fields, missing fields and env as data."""
    (tmp_path / "p" / "symbols").mkdir(parents=True)
    (tmp_path / "p" / "symbols.json").write_text(json.dumps({"owner": "o", "dir": "./symbols"}))
    ctx = core.project_context(str(tmp_path / "p" / "symbols"))
    assert ctx["found"] is True
    assert ctx["owner"] == "o"
    assert ctx["missing"] == ["key"]
    assert ctx["symbols_dir"] == str((tmp_path / "p" / "symbols").resolve())
    assert ctx["env_type"] == "local"
    assert ctx["token_present"] is False
    assert core.project_context(str(tmp_path / "nope")) == {"found": False, "error": f"path does not exist: {tmp_path / 'nope'}"}


def test_cached_token_reads_env_then_smblsrc(home, monkeypatch):
    """CORE-06: the token smbls login cached: SYMBOLS_TOKEN, else ~/.smblsrc."""
    assert core.cached_token() == ""
    (home / ".smblsrc").write_text(json.dumps({"token": "rc-token"}))
    assert core.cached_token() == "rc-token"
    monkeypatch.setenv("SYMBOLS_TOKEN", "env-token")
    assert core.cached_token() == "env-token"


def _fake_api(monkeypatch, responses):
    seen = []

    async def fake(method, path, token="", api_key="", body=None):
        seen.append({"method": method, "path": path, "token": token, "api_key": api_key, "body": body})
        for prefix, result in responses:
            if path.startswith(prefix):
                return result
        return {"success": False, "error": "not_found"}

    monkeypatch.setattr(api, "_api_request", fake)
    return seen


def test_platform_calls_use_the_cached_token(home, monkeypatch):
    """CORE-07: with no token or api_key, the platform functions send the cached token."""
    monkeypatch.setenv("SYMBOLS_TOKEN", "cached")
    seen = _fake_api(monkeypatch, [("/core/projects", {"success": True, "data": [{"key": "pr_a"}]})])
    assert asyncio.run(core.list_projects()) == [{"key": "pr_a"}]
    asyncio.run(core.list_projects(api_key="k"))
    assert [(s["token"], s["api_key"]) for s in seen] == [("cached", ""), ("", "k")]


def test_get_project_returns_the_full_data(home, monkeypatch):
    """CORE-08: get_project returns every item; the MCP tool's 8,000-char cut is not applied."""
    big = {f"C{i}": {"text": "x" * 100} for i in range(500)}
    _fake_api(monkeypatch, [("/core/projects/key/pr_a/data", {"success": True, "data": {"components": big}})])
    data = asyncio.run(core.get_project("pr_a", token="t"))
    assert data["components"] == big


def test_failed_calls_raise(home, monkeypatch):
    """CORE-09: a failed call raises SymbolsAPIError; an ambiguous key says which owners."""
    _fake_api(monkeypatch, [
        ("/core/projects/key/pr_amb", {"success": False, "error": "ambiguous_key",
                                       "candidates": [{"owner": "a", "key": "pr_amb"}, {"owner": "b", "key": "pr_amb"}]}),
        ("/core/projects", {"success": False, "error": "forbidden", "message": "no access"}),
    ])
    with pytest.raises(core.SymbolsAPIError) as e:
        asyncio.run(core.get_project("pr_amb", token="t"))
    assert e.value.resolve and "a/pr_amb, b/pr_amb" in str(e.value)
    with pytest.raises(core.SymbolsAPIError) as e:
        asyncio.run(core.publish("pr_amb", token="t"))
    assert e.value.resolve
    with pytest.raises(core.SymbolsAPIError) as e:
        asyncio.run(core.list_projects(token="t"))
    assert (e.value.error, e.value.detail, e.value.resolve) == ("forbidden", "no access", False)


def test_save_changes_builds_the_cli_payload(home, monkeypatch):
    """CORE-10: save_changes posts change tuples and the push source; empty changes raise ValueError."""
    seen = _fake_api(monkeypatch, [
        ("/core/projects/key/pr_a", {"success": True, "data": {"_id": "abc"}}),
        ("/core/projects/abc/changes", {"success": True, "data": {"value": "1.0.1"}}),
    ])
    assert asyncio.run(core.save_changes("pr_a", {"components": {"Card": {"text": "x"}}}, token="t")) == {"value": "1.0.1"}
    body = seen[-1]["body"]
    assert ["update", ["components", "Card"], {"text": "x"}] in body["changes"]
    assert body["source"]["key"] == "pr_a"
    with pytest.raises(ValueError):
        asyncio.run(core.save_changes("pr_a", {"unknown": {}}, token="t"))


def test_docs_list_read_search():
    """CORE-11: the skills bundle as files: list, read by name, search."""
    names = {d["name"] for d in core.list_docs()}
    assert {"SYNTAX", "RULES", "FRANKABILITY"} <= names
    assert core.read_doc("syntax.md") == (core.skills_dir() / "SYNTAX.md").read_text(encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        core.read_doc("NOPE")
    hits = core.search_docs("fetch.early", 2)
    assert hits and {"file", "section", "line", "score", "snippet"} <= set(hits[0])


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_skill_scripts_compile_and_show_help(script):
    """CORE-12: every skill script compiles and runs --help against the installed core."""
    compile(script.read_text(encoding="utf-8"), str(script), "exec")
    out = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "usage:" in out.stdout


def test_skill_scripts_use_only_public_core_names():
    for script in SCRIPTS:
        text = script.read_text()
        for name in re.findall(r"\bcore\.([A-Za-z_]\w*)", text):
            assert name in core.__all__, f"{script.name}: core.{name}"


def test_audit_summary_script_on_a_real_project(tmp_path):
    """CORE-13: audit_summary.py prints counts per rule from the real frank-audit CLI."""
    if not shutil.which(frank.FRANK_AUDIT_BIN):
        pytest.skip("frank-audit CLI not installed")
    sd = tmp_path / "symbols" / "components"
    sd.mkdir(parents=True)
    (sd / "Card.js").write_text("export const Card = { color: '#fff', text: 'hi' }\n")
    (sd / "index.js").write_text("export * from './Card.js'\n")
    (tmp_path / "symbols" / "state.js").write_text("export default {}\n")
    script = next(s for s in SCRIPTS if s.name == "audit_summary.py")
    out = subprocess.run([sys.executable, str(script), str(tmp_path / "symbols"), "--rule", "FA301"],
                         capture_output=True, text=True)
    assert out.returncode == 1, out.stderr
    assert "FA301 x1" in out.stdout
    assert "components/Card.js:1" in out.stdout


def test_init_rules_installs_the_skill_scripts(tmp_path):
    """CORE-14: init-rules copies SKILL.md and scripts/ into .claude/skills/symbols/."""
    if not shutil.which("node"):
        pytest.skip("node not installed")
    out = subprocess.run(
        ["node", str(ROOT / "bin" / "symbols-mcp-init-rules.cjs"), str(tmp_path), "--only=claude", "--no-hooks"],
        capture_output=True, text=True, env={**os.environ, "HOME": str(tmp_path / "home")},
    )
    assert out.returncode == 0, out.stderr
    dest = tmp_path / ".claude" / "skills" / "symbols"
    assert (dest / "SKILL.md").is_file()
    for script in SCRIPTS:
        assert (dest / "scripts" / script.name).read_text() == script.read_text()
    installed = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    assert installed == ["SKILL.md"] + [f"scripts/{s.name}" for s in SCRIPTS]
