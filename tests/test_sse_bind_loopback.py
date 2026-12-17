"""The SSE transport binds the loopback address unless the operator opts in.

`MCP_TRANSPORT=sse` serves the tools over HTTP with no authentication, so by
default it listens on 127.0.0.1 only (the FastMCP default, with its DNS
rebinding protection). A non-loopback `MCP_HOST` starts only with an explicit
opt-in, `MCP_ALLOW_REMOTE_BIND=1`, and then prints a warning line; without the
opt-in the server refuses to start and names it.

The host and port go into `mcp.settings` before `mcp.run(transport="sse")`:
FastMCP's `run()` takes no host or port arguments.

`main()` runs with `mcp.run` replaced, so no socket is opened.
"""

import importlib

import pytest

server = importlib.import_module("symbols_mcp.server")
credentials = importlib.import_module("symbols_mcp.credentials")


@pytest.fixture
def ran(monkeypatch):
    calls = []
    monkeypatch.setattr(server.mcp, "run", lambda *a, **kw: calls.append((a, kw)))
    monkeypatch.setattr(server.mcp.settings, "host", server.mcp.settings.host)
    monkeypatch.setattr(server.mcp.settings, "port", server.mcp.settings.port)
    monkeypatch.setattr(server.mcp.settings, "transport_security", server.mcp.settings.transport_security)
    monkeypatch.setattr(credentials, "_transport", None)
    for name in ("MCP_HOST", "MCP_PORT", "MCP_ALLOW_REMOTE_BIND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MCP_TRANSPORT", "sse")
    return calls


def _run_transport(calls):
    assert len(calls) == 1, calls
    args, kwargs = calls[0]
    return kwargs.get("transport", args[0] if args else None), kwargs


def test_sse_binds_loopback_by_default(ran, capsys):
    server.main()
    transport, kwargs = _run_transport(ran)
    assert transport == "sse"
    assert set(kwargs) <= {"transport", "mount_path"}, kwargs  # run() takes no host/port
    assert server.mcp.settings.host == "127.0.0.1"
    assert server.mcp.settings.port == 8080
    assert server.mcp.settings.transport_security is not None
    assert server.mcp.settings.transport_security.enable_dns_rebinding_protection
    assert "WARNING" not in capsys.readouterr().err


@pytest.mark.parametrize("host", ["localhost", "::1", "127.0.0.1"])
def test_other_loopback_names_need_no_opt_in(ran, monkeypatch, host):
    monkeypatch.setenv("MCP_HOST", host)
    server.main()
    _run_transport(ran)
    assert server.mcp.settings.host == host


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.20", "::"])
def test_a_network_bind_without_opt_in_refuses_to_start(ran, monkeypatch, capsys, host):
    monkeypatch.setenv("MCP_HOST", host)
    with pytest.raises(SystemExit) as stop:
        server.main()
    assert stop.value.code not in (0, None)
    assert ran == []
    assert "MCP_ALLOW_REMOTE_BIND=1" in capsys.readouterr().err


def test_a_network_bind_with_opt_in_starts_with_a_warning(ran, monkeypatch, capsys):
    monkeypatch.setenv("MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("MCP_PORT", "9123")
    monkeypatch.setenv("MCP_ALLOW_REMOTE_BIND", "1")
    server.main()
    _run_transport(ran)
    assert server.mcp.settings.host == "0.0.0.0"
    assert server.mcp.settings.port == 9123
    err = capsys.readouterr().err
    assert "WARNING" in err and "0.0.0.0" in err and "no authentication" in err, err


def test_sse_main_turns_the_credential_off(ran):
    server.main()
    assert credentials.on_stdio() is False
