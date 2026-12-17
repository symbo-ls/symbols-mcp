"""fix, verify and apply-edits run the project's own code: start folder only.

frank-audit's `fix`, `verify` and `apply-edits` bundle the project and load
it, so the project's own code runs as the user. The tools that call them
(`verify_frankability`, `apply_frankability_edit_ops`,
`audit_and_fix_frankability` in 'safe-fix' / 'full', and the full-mode edit
round) work only on a folder below the folder this server was started in
(realpath), never on another folder just because it holds symbols.json. The
read-only tools keep the project rule (tests/test_audit_tool_paths.py). A start
folder that is the filesystem root or the home folder allows none of them.

frank-audit itself is replaced by a recorder: no test runs it.
"""

import asyncio
import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

server = importlib.import_module("symbols_mcp.server")

OK = {"schema": "frank-audit/1.0", "ok": True, "findings": [], "prescriptions": [],
      "applied": 1, "skipped": [], "rolledBack": False}


def _project(folder: Path) -> Path:
    (folder / "symbols" / "components").mkdir(parents=True)
    (folder / "symbols.json").write_text('{"owner": "o", "key": "k"}')
    return folder / "symbols"


@pytest.fixture
def lay(tmp_path, monkeypatch):
    above = [p for p in tmp_path.parents if (p / "symbols.json").exists()]
    assert not above, f"a symbols.json above the temp folder makes every path a project path: {above}"
    start = tmp_path / "start"
    inner = _project(start / "inner")
    other = _project(tmp_path / "other")
    (start / "linked").symlink_to(other.parent, target_is_directory=True)
    monkeypatch.setattr(server, "_START_DIR", start, raising=False)
    monkeypatch.chdir(start)
    calls = []

    def recorder(*args, **kwargs):
        calls.append(args)
        return dict(OK)

    monkeypatch.setattr(server, "_run_frank_audit", recorder)
    return SimpleNamespace(start=start, inner=inner, other=other, calls=calls)


def call(name, args):
    async def go():
        async with create_connected_server_and_client_session(server.mcp) as client:
            return await client.call_tool(name, args)
    result = asyncio.run(go())
    assert not result.isError, result.content
    return json.loads(result.content[0].text)


def refused(answer):
    return answer.get("ok") is False and answer.get("error", {}).get("code") == "E_PATH_REFUSED"


def code_running(symbols_dir):
    return [
        ("verify_frankability", {"symbols_dir": symbols_dir}),
        ("apply_frankability_edit_ops", {"symbols_dir": symbols_dir, "ops_json": "[]"}),
        ("audit_and_fix_frankability", {"symbols_dir": symbols_dir, "mode": "safe-fix"}),
        ("audit_and_fix_frankability", {"symbols_dir": symbols_dir, "mode": "full"}),
    ]


def read_only(symbols_dir):
    return [
        ("prescribe_frankability_fixes", {"symbols_dir": symbols_dir}),
        ("snapshots_frankability", {"symbols_dir": symbols_dir}),
        ("frankability_log", {"symbols_dir": symbols_dir}),
        ("audit_and_fix_frankability", {"symbols_dir": symbols_dir, "mode": "report"}),
        ("rollback_frankability", {"symbols_dir": symbols_dir, "op_id": "edit-20261217-a1"}),
    ]


@pytest.mark.parametrize("where", ["other-project", "symlink-out-of-start"])
def test_code_running_tools_refuse_a_project_outside_the_start_folder(lay, where):
    symbols_dir = str(lay.other) if where == "other-project" else str(lay.start / "linked" / "symbols")
    for name, args in code_running(symbols_dir):
        answer = call(name, args)
        assert refused(answer), (name, args, answer)
    assert lay.calls == []


def test_the_full_mode_edit_round_refuses_a_project_outside_the_start_folder(lay):
    class Session:
        async def create_message(self, **kwargs):
            op = {"kind": "removeImport", "file": str(lay.other / "components" / "A.js"),
                  "specifier": "x", "source": "y"}
            return SimpleNamespace(content=SimpleNamespace(text=json.dumps({"ops": [op]})))

    result = asyncio.run(server._run_llm_prescription_round(
        str(lay.other), {"id": "rx1"}, SimpleNamespace(session=Session())))
    assert result["status"] == "error", result
    assert lay.calls == []


def test_read_only_tools_still_take_a_project_outside_the_start_folder(lay):
    for name, args in read_only(str(lay.other)):
        assert not refused(call(name, args)), name
    assert lay.calls


def test_code_running_tools_work_below_the_start_folder(lay):
    for name, args in code_running(str(lay.inner))[:3]:
        assert not refused(call(name, args)), name
    assert [c[0] for c in lay.calls] == ["verify", "apply-edits", "audit", "fix"]


def test_a_start_folder_of_root_or_home_allows_no_code_run(lay, monkeypatch):
    home = Path(os.environ["HOME"])
    home_project = _project(home / "proj")
    for start, target in ((Path("/"), lay.other), (home, home_project)):
        monkeypatch.setattr(server, "_START_DIR", start, raising=False)
        assert refused(call("verify_frankability", {"symbols_dir": str(target)})), (start, target)
    assert lay.calls == []
