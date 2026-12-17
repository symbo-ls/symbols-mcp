"""rollback_frankability passes the folder first: `frank-audit rollback <dir> <opId>`.

The frank-audit CLI reads the first word after the subcommand as the folder
and the second as the op id. frank-audit itself is replaced by a recorder: no
test runs it.
"""

import importlib

server = importlib.import_module("symbols_mcp.server")


def test_rollback_passes_the_folder_first(monkeypatch, tmp_path):
    calls = []

    def recorder(*args, **kwargs):
        calls.append(args)
        return {"schema": "frank-audit/1.0", "ok": True}

    monkeypatch.setattr(server, "_run_frank_audit", recorder)
    project = tmp_path / "project"
    symbols_dir = project / "symbols"
    symbols_dir.mkdir(parents=True)
    (project / "symbols.json").write_text('{"owner": "o", "key": "k"}')
    server.rollback_frankability(str(symbols_dir), "edit-20261217-a1")
    assert calls == [("rollback", str(symbols_dir), "edit-20261217-a1")]
