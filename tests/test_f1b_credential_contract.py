"""The credential contract of the Python server (docs/F1B-STDIO-LOGIN.md).

No tool takes a credential, and no tool result, error, stderr line or log
record carries one. The server reads the credential only from its own
environment (SYMBOLS_TOKEN / SMBLS_TOKEN, SYMBOLS_API_KEY) or from the Symbols
CLI config in its HOME, and sends a CLI profile's token only to that profile's
own API host. `login` takes no arguments: it names the account, or gives the
setup steps. On the SSE transport no credential is used.

Every credential here is a made-up canary in a temp HOME or a monkeypatched
environment (conftest.py). The API is a local stand-in (f1b_harness.StubApi).
"""

import asyncio
import importlib
import json
import logging

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from f1b_harness import (
    CREDENTIAL_ARG_CALLS,
    FORBIDDEN_INPUTS,
    PROJECT_CALLS,
    StubApi,
    assert_absent,
    canary,
    with_value,
    write_rc,
)

server = importlib.import_module("symbols_mcp.server")


@pytest.fixture
def stub(monkeypatch):
    with StubApi() as api:
        monkeypatch.setattr(server, "API_BASE", api.base)
        yield api


async def _calls(calls):
    async with create_connected_server_and_client_session(server.mcp) as client:
        return [await client.call_tool(name, args) for name, args in calls]


def call(*calls):
    return asyncio.run(_calls(list(calls)))


def text_of(result) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


def dump(result) -> str:
    return result.model_dump_json()


@pytest.fixture
def exits(caplog, capfd):
    """Everything a credential could leak into, besides the results."""
    caplog.set_level(logging.DEBUG)

    def collect():
        out, err = capfd.readouterr()
        return [caplog.text, out, err] + [r.getMessage() for r in caplog.records]

    return collect


# T1
def test_no_tool_takes_a_credential():
    tools = asyncio.run(server.mcp.list_tools())
    for tool in tools:
        props = {name.lower() for name in (tool.inputSchema or {}).get("properties", {})}
        assert not props & FORBIDDEN_INPUTS, (tool.name, sorted(props & FORBIDDEN_INPUTS))
    login = next(t for t in tools if t.name == "login")
    assert not login.inputSchema.get("properties"), login.inputSchema
    assert not login.inputSchema.get("required"), login.inputSchema


# T2
def test_login_without_a_credential_gives_the_setup_steps(stub):
    (result,) = call(("login", {}))
    assert not result.isError, text_of(result)
    text = text_of(result)
    assert "smbls login" in text and "SYMBOLS_TOKEN" in text, text
    assert stub.requests == []


# T3
def test_login_with_an_env_token_names_the_account(stub, monkeypatch, exits):
    secret = canary("env")
    monkeypatch.setenv("SYMBOLS_TOKEN", secret)
    (result,) = call(("login", {}))
    text = text_of(result)
    assert not result.isError, text
    assert "Stub Person" in text and "stub@example.test" in text, text
    assert "environment" in text, text
    assert stub.requests == [("GET", "/core/auth/me", f"Bearer {secret}")]
    assert_absent([secret], dump(result), *exits())


# T4
def test_login_sends_a_cli_profile_token_only_to_its_own_host(stub, isolated_home, exits):
    mine, other = canary("cli"), canary("other-host")
    path, before = write_rc(isolated_home, {
        "currentApiBaseUrl": stub.base + "/",
        "profiles": {
            stub.base + "/": {"authToken": mine, "email": "stub@example.test"},
            "https://other.example.test": {"authToken": other},
        },
    })
    (result,) = call(("login", {}))
    text = text_of(result)
    assert not result.isError, text
    assert "Stub Person" in text and "CLI sign-in" in text, text
    assert [r[2] for r in stub.requests] == [f"Bearer {mine}"]
    assert_absent([mine, other], dump(result), *exits())
    assert path.read_bytes() == before  # read only


# T5
def test_legacy_config_and_env_precedence(stub, isolated_home, monkeypatch):
    legacy, env_token, key = canary("legacy"), canary("env"), canary("key")
    path, before = write_rc(isolated_home, {"authToken": legacy, "apiBaseUrl": stub.base})
    (from_file,) = call(("login", {}))
    assert "CLI sign-in" in text_of(from_file), text_of(from_file)
    assert stub.requests[-1][2] == f"Bearer {legacy}"

    monkeypatch.setenv("SYMBOLS_TOKEN", env_token)
    (from_env,) = call(("login", {}))
    assert "environment" in text_of(from_env), text_of(from_env)
    assert stub.requests[-1][2] == f"Bearer {env_token}"

    monkeypatch.delenv("SYMBOLS_TOKEN")
    monkeypatch.setenv("SYMBOLS_API_KEY", key)
    (listed,) = call(("list_projects", {}))
    assert not listed.isError, text_of(listed)
    assert stub.requests[-1][2] == f"ApiKey {key}"
    assert_absent([legacy, env_token, key], dump(from_file), dump(from_env), dump(listed))
    assert path.read_bytes() == before


# T6
def test_project_tools_use_the_server_credential(stub, monkeypatch, exits):
    secret = canary("proj")
    monkeypatch.setenv("SYMBOLS_TOKEN", secret)
    results = call(*PROJECT_CALLS.items())
    for (name, _), result in zip(PROJECT_CALLS.items(), results):
        assert not result.isError, (name, text_of(result))
        assert "Authentication required" not in text_of(result), (name, text_of(result))
    assert stub.requests, "no tool reached the API"
    assert {r[2] for r in stub.requests} == {f"Bearer {secret}"}
    assert_absent([secret], *(dump(r) for r in results), *exits())


# T7
def test_a_credential_argument_is_refused_and_never_echoed(stub, monkeypatch, exits):
    sent = canary("arg")
    results = call(*[(name, with_value(args, sent)) for name, args in CREDENTIAL_ARG_CALLS])
    for (name, _), result in zip(CREDENTIAL_ARG_CALLS, results):
        assert result.isError, (name, text_of(result))
        assert "smbls login" in text_of(result), (name, text_of(result))
    assert stub.requests == []
    assert_absent([sent], *(dump(r) for r in results), *exits())


# T8
def test_api_error_text_never_carries_the_credential(stub, monkeypatch, exits):
    secret = canary("echo")
    monkeypatch.setenv("SYMBOLS_TOKEN", secret)
    stub.route("GET", "/core/projects", 401,
               {"success": False, "error": f"invalid token {secret}",
                "message": f"Authorization: Bearer {secret}"})
    (json_error,) = call(("list_projects", {}))
    stub.route("GET", "/core/projects", 500,
               f"<html>upstream said Bearer {secret} ({secret})</html>", "text/html")
    (raw_error,) = call(("list_projects", {}))
    stub.route("POST", "/core/projects", 502, f"gateway echo: {secret}", "text/plain")
    (save_error,) = call(("save_to_project", PROJECT_CALLS["save_to_project"]))
    assert "HTTP 500" in text_of(raw_error), text_of(raw_error)
    assert "HTTP 502" in text_of(save_error), text_of(save_error)
    assert_absent([secret], dump(json_error), dump(raw_error), dump(save_error), *exits())


# T9
def test_a_thrown_error_never_carries_the_credential(stub, monkeypatch, exits):
    secret = canary("throw")
    monkeypatch.setenv("SYMBOLS_TOKEN", secret)

    async def boom(*args, **kwargs):
        raise RuntimeError(f"boom while sending Bearer {secret}")

    monkeypatch.setattr(server, "_api_request", boom)
    thrown, unknown = call(("list_projects", {}), (f"no_such_tool_{secret}", {}))
    assert thrown.isError and unknown.isError
    assert_absent([secret], dump(thrown), dump(unknown), *exits())


# T10
def test_get_project_context_sees_a_current_cli_sign_in(monkeypatch, isolated_home, tmp_path):
    base = "https://api.example.test"
    monkeypatch.setattr(server, "API_BASE", base)
    secret = canary("ctx")
    write_rc(isolated_home, {"currentApiBaseUrl": base, "profiles": {base: {"authToken": secret}}})
    project = tmp_path / "project"
    project.mkdir()
    (project / "symbols.json").write_text('{"owner": "o", "key": "k"}')
    (result,) = call(("get_project_context", {"cwd": str(project)}))
    data = json.loads(result.structuredContent["result"])
    assert data["token_present"] is True, data
    assert_absent([secret], dump(result))


# T11
def test_the_sse_transport_uses_no_credential(stub, monkeypatch, tmp_path):
    secret = canary("sse")
    monkeypatch.setenv("SYMBOLS_TOKEN", secret)
    monkeypatch.setenv("MCP_TRANSPORT", "sse")
    project = tmp_path / "project"
    project.mkdir()
    (project / "symbols.json").write_text('{"owner": "o", "key": "k"}')
    login, listed, ctx = call(("login", {}), ("list_projects", {}),
                              ("get_project_context", {"cwd": str(project)}))
    for result in (login, listed):
        assert "stdio" in text_of(result), text_of(result)
    assert json.loads(ctx.structuredContent["result"])["token_present"] is False
    assert stub.requests == []
    assert_absent([secret], dump(login), dump(listed), dump(ctx))


# T12
def test_child_processes_get_no_credential(monkeypatch):
    names = ("SYMBOLS_TOKEN", "SMBLS_TOKEN", "SYMBOLS_API_KEY", "SYMBOLS_REFRESH_TOKEN",
             "SYMBOLS_CLI_SESSION_KEY", "SMBLS_CLI_SESSION_KEY", "PLUGIN_CLI_SESSION_KEY")
    for name in names:
        monkeypatch.setenv(name, canary(name.lower()))
    seen = []

    class Done:
        returncode, stdout, stderr = 0, "[]", ""

    def fake_run(cmd, **kwargs):
        seen.append(kwargs.get("env", "INHERITED"))
        return Done()

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/" + name)
    server._run_frank_audit("audit", "/nonexistent")
    server._structural_checks("export const A = { padding: 'A' }")
    assert len(seen) == 2
    for env in seen:
        assert isinstance(env, dict), "a child inherited the whole server environment"
        assert not set(names) & set(env), sorted(set(names) & set(env))
        assert env.get("PATH"), "a child lost PATH"
