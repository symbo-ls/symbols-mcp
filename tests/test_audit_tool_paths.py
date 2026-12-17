"""The audit tools use only folders inside a Symbols project or the start folder.

Every folder or file path given to the frankability tools (`symbols_dir`, and
the `file` / `from` / `to` / `dir` paths inside edit ops) must resolve, with
symlinks followed, inside a folder that holds symbols.json, or below the folder
the server was started in. Anything else gets a clear refusal
(`E_PATH_REFUSED`) before frank-audit runs. A start folder that is the
filesystem root or the home folder allows nothing by itself. An op id is a
name, never a path, and reaches frank-audit after the folder
(`frank-audit rollback <dir> <opId>`).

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


@pytest.fixture
def lay(tmp_path, monkeypatch):
    above = [p for p in tmp_path.parents if (p / "symbols.json").exists()]
    assert not above, f"a symbols.json above the temp folder makes every path a project path: {above}"
    start = tmp_path / "start"
    (start / "work").mkdir(parents=True)
    # The project lives below the start folder: fix / verify / apply-edits work
    # only there (tests/test_code_running_tools.py). `other` is a project
    # outside it, for the read-only tools.
    project = start / "project"
    other = tmp_path / "other"
    (other / "symbols").mkdir(parents=True)
    (other / "symbols.json").write_text('{"owner": "o", "key": "other"}')
    components = project / "symbols" / "components"
    components.mkdir(parents=True)
    (project / "symbols.json").write_text('{"owner": "o", "key": "k"}')
    (components / "A.js").write_text("export const A = {}\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "target.js").write_text("export const T = {}\n")
    (components / "Link.js").symlink_to(outside / "target.js")
    (project / "symbols" / "out").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(server, "_START_DIR", start, raising=False)
    monkeypatch.chdir(start)  # relative paths resolve against the server's folder
    calls = []

    def recorder(*args, **kwargs):
        calls.append(args)
        return dict(OK)

    monkeypatch.setattr(server, "_run_frank_audit", recorder)
    return SimpleNamespace(start=start, project=project, symbols=project / "symbols",
                           components=components, outside=outside, other=other, calls=calls)


def call(name, args):
    async def go():
        async with create_connected_server_and_client_session(server.mcp) as client:
            return await client.call_tool(name, args)
    result = asyncio.run(go())
    assert not result.isError, result.content
    return json.loads(result.content[0].text)


def refused(answer):
    return answer.get("ok") is False and answer.get("error", {}).get("code") == "E_PATH_REFUSED"


def dir_tools(symbols_dir):
    return [
        ("verify_frankability", {"symbols_dir": symbols_dir}),
        ("prescribe_frankability_fixes", {"symbols_dir": symbols_dir}),
        ("snapshots_frankability", {"symbols_dir": symbols_dir}),
        ("frankability_log", {"symbols_dir": symbols_dir}),
        ("audit_and_fix_frankability", {"symbols_dir": symbols_dir, "mode": "report"}),
        ("apply_frankability_edit_ops", {"symbols_dir": symbols_dir, "ops_json": "[]"}),
        ("rollback_frankability", {"symbols_dir": symbols_dir, "op_id": "edit-20261217-a1"}),
    ]


@pytest.mark.parametrize("shape", ["dotdot", "symlink-out", "absolute-outside", "relative-up"])
def test_a_folder_outside_is_refused_by_every_audit_tool(lay, shape):
    symbols_dir = {
        "dotdot": f"{lay.symbols}/../../../outside",
        "symlink-out": str(lay.symbols / "out"),
        "absolute-outside": str(lay.outside),
        "relative-up": "../outside",
    }[shape]
    for name, args in dir_tools(symbols_dir):
        answer = call(name, args)
        assert refused(answer), (name, answer)
        assert "symbols.json" in answer["error"]["message"], answer
    assert lay.calls == []


def test_an_op_path_outside_is_refused(lay):
    cases = [
        {"kind": "removeImport", "file": f"{lay.symbols}/../../../outside/target.js",
         "specifier": "x", "source": "y"},
        {"kind": "removeImport", "file": str(lay.components / "Link.js"),
         "specifier": "x", "source": "y"},
        {"kind": "moveFile", "from": str(lay.components / "A.js"),
         "to": str(lay.outside / "moved.js")},
        {"kind": "addToIndexFile", "dir": str(lay.outside), "filename": "x"},
        {"kind": "removeImport", "file": "../outside/target.js", "specifier": "x", "source": "y"},
    ]
    for op in cases:
        answer = call("apply_frankability_edit_ops",
                      {"symbols_dir": str(lay.symbols), "ops_json": json.dumps({"ops": [op]})})
        assert refused(answer), (op, answer)
    assert lay.calls == []


def test_an_op_id_is_a_name_and_follows_the_folder(lay):
    for op_id in ("../../outside", str(lay.outside), "a/b", ""):
        answer = call("rollback_frankability", {"symbols_dir": str(lay.symbols), "op_id": op_id})
        assert refused(answer), (op_id, answer)
    assert lay.calls == []
    call("rollback_frankability", {"symbols_dir": str(lay.symbols), "op_id": "edit-20261217-a1"})
    assert lay.calls == [("rollback", str(lay.symbols), "edit-20261217-a1")]


def test_llm_ops_outside_are_refused_in_full_mode(lay):
    class Session:
        async def create_message(self, **kwargs):
            op = {"kind": "moveFile", "from": str(lay.components / "A.js"),
                  "to": str(lay.outside / "moved.js")}
            return SimpleNamespace(content=SimpleNamespace(text=json.dumps({"ops": [op]})))

    ctx = SimpleNamespace(session=Session())
    result = asyncio.run(server._run_llm_prescription_round(str(lay.symbols), {"id": "rx1"}, ctx))
    assert result["status"] == "error", result
    assert "symbols.json" in result["reason"], result
    assert lay.calls == []


def test_a_project_path_keeps_working(lay):
    inside_op = {"kind": "removeImport", "file": str(lay.components / "A.js"),
                 "specifier": "x", "source": "y"}
    applied = call("apply_frankability_edit_ops",
                   {"symbols_dir": str(lay.symbols), "ops_json": json.dumps({"ops": [inside_op]})})
    assert applied.get("ok") is not False, applied
    assert lay.calls and lay.calls[0][:2] == ("apply-edits", str(lay.symbols))
    for name, args in dir_tools(str(lay.symbols)):
        answer = call(name, args)
        assert not refused(answer), (name, answer)
    # The read-only tools also take a project outside the start folder.
    for name, args in dir_tools(str(lay.other / "symbols")):
        if name in ("verify_frankability", "apply_frankability_edit_ops"):
            continue  # these run the project's code: start folder only
        assert not refused(call(name, args)), name
    # A folder below the start folder needs no symbols.json; a relative one too.
    for symbols_dir in (str(lay.start / "work"), "work"):
        assert not refused(call("verify_frankability", {"symbols_dir": symbols_dir}))
    assert ("verify", "work") in lay.calls


def test_a_start_folder_of_root_or_home_allows_nothing_by_itself(lay, monkeypatch):
    home = Path(os.environ["HOME"])
    (home / "notes").mkdir()
    for start, target in ((Path("/"), str(lay.outside)), (home, str(home / "notes"))):
        monkeypatch.setattr(server, "_START_DIR", start, raising=False)
        assert refused(call("verify_frankability", {"symbols_dir": target})), (start, target)
    assert lay.calls == []
