"""The credential contract of the Node server (docs/F1B-STDIO-LOGIN.md).

The same contract as test_f1b_credential_contract.py, for `bin/symbols-mcp.cjs`
(the npm package and the desktop bundle), driven over stdio JSON-RPC the way an
MCP client talks to it. The child gets an environment built from scratch: PATH,
the test's empty HOME (conftest.py) and the test's own made-up values.
"""

import json
import shutil

import pytest

from f1b_harness import (
    CREDENTIAL_ARG_CALLS,
    FORBIDDEN_INPUTS,
    PROJECT_CALLS,
    StubApi,
    assert_absent,
    canary,
    node_rpc,
    tool_calls,
    with_value,
    write_rc,
)

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


@pytest.fixture
def stub():
    with StubApi() as api:
        yield api


def result_text(reply) -> str:
    return "\n".join(b.get("text", "") for b in reply["result"]["content"])


def run(calls, home, stub, **env):
    replies, out, err = node_rpc(tool_calls(calls), home, SYMBOLS_API_URL=stub.base, **env)
    return [replies[i] for i in range(1, len(calls) + 1)], out, err


# T1
def test_no_tool_takes_a_credential(isolated_home):
    replies, _, _ = node_rpc([("tools/list", {})], isolated_home)
    tools = replies[1]["result"]["tools"]
    for tool in tools:
        props = {name.lower() for name in tool["inputSchema"].get("properties", {})}
        assert not props & FORBIDDEN_INPUTS, (tool["name"], sorted(props & FORBIDDEN_INPUTS))
    login = next(t for t in tools if t["name"] == "login")
    assert not login["inputSchema"].get("properties"), login["inputSchema"]
    assert not login["inputSchema"].get("required"), login["inputSchema"]


# T2
def test_login_without_a_credential_gives_the_setup_steps(isolated_home, stub):
    (reply,), _, _ = run([("login", {})], isolated_home, stub)
    assert not reply["result"].get("isError"), reply
    text = result_text(reply)
    assert "smbls login" in text and "SYMBOLS_TOKEN" in text, text
    assert stub.requests == []


# T3
def test_login_with_an_env_token_names_the_account(isolated_home, stub):
    secret = canary("env")
    (reply,), out, err = run([("login", {})], isolated_home, stub, SYMBOLS_TOKEN=secret)
    text = result_text(reply)
    assert not reply["result"].get("isError"), text
    assert "Stub Person" in text and "stub@example.test" in text and "environment" in text, text
    assert stub.requests == [("GET", "/core/auth/me", f"Bearer {secret}")]
    assert_absent([secret], out, err)


# T4
def test_login_sends_a_cli_profile_token_only_to_its_own_host(isolated_home, stub):
    mine, other = canary("cli"), canary("other-host")
    path, before = write_rc(isolated_home, {
        "currentApiBaseUrl": stub.base + "/",
        "profiles": {
            stub.base + "/": {"authToken": mine, "email": "stub@example.test"},
            "https://other.example.test": {"authToken": other},
        },
    })
    (reply,), out, err = run([("login", {})], isolated_home, stub)
    text = result_text(reply)
    assert "Stub Person" in text and "CLI sign-in" in text, text
    assert [r[2] for r in stub.requests] == [f"Bearer {mine}"]
    assert_absent([mine, other], out, err)
    assert path.read_bytes() == before


# T5
def test_legacy_config_and_env_precedence(isolated_home, stub):
    legacy, env_token, key = canary("legacy"), canary("env"), canary("key")
    path, before = write_rc(isolated_home, {"authToken": legacy, "apiBaseUrl": stub.base})
    (from_file,), out1, err1 = run([("login", {})], isolated_home, stub)
    assert "CLI sign-in" in result_text(from_file), result_text(from_file)
    assert stub.requests[-1][2] == f"Bearer {legacy}"
    (from_env,), out2, err2 = run([("login", {})], isolated_home, stub, SYMBOLS_TOKEN=env_token)
    assert "environment" in result_text(from_env), result_text(from_env)
    assert stub.requests[-1][2] == f"Bearer {env_token}"
    (listed,), out3, err3 = run([("list_projects", {})], isolated_home, stub, SYMBOLS_API_KEY=key)
    assert not listed["result"].get("isError"), listed
    assert stub.requests[-1][2] == f"ApiKey {key}"
    assert_absent([legacy, env_token, key], out1, err1, out2, err2, out3, err3)
    assert path.read_bytes() == before


# T6
def test_project_tools_use_the_server_credential(isolated_home, stub):
    secret = canary("proj")
    replies, out, err = run(list(PROJECT_CALLS.items()), isolated_home, stub, SYMBOLS_TOKEN=secret)
    for (name, _), reply in zip(PROJECT_CALLS.items(), replies):
        assert not reply["result"].get("isError"), (name, reply)
        assert "Authentication required" not in result_text(reply), (name, result_text(reply))
    assert stub.requests, "no tool reached the API"
    assert {r[2] for r in stub.requests} == {f"Bearer {secret}"}
    assert_absent([secret], out, err)


# T7
def test_a_credential_argument_is_refused_and_never_echoed(isolated_home, stub):
    sent = canary("arg")
    calls = [(name, with_value(args, sent)) for name, args in CREDENTIAL_ARG_CALLS]
    replies, out, err = run(calls, isolated_home, stub)
    for (name, _), reply in zip(calls, replies):
        assert reply["result"].get("isError"), (name, reply)
        assert "smbls login" in result_text(reply), (name, result_text(reply))
    assert stub.requests == []
    assert_absent([sent], out, err)


# T8
def test_api_error_text_never_carries_the_credential(isolated_home, stub):
    secret = canary("echo")
    stub.route("GET", "/core/projects", 401,
               {"success": False, "error": f"invalid token {secret}",
                "message": f"Authorization: Bearer {secret}"})
    (json_error,), out1, err1 = run([("list_projects", {})], isolated_home, stub, SYMBOLS_TOKEN=secret)
    stub.route("GET", "/core/projects", 500,
               f"<html>upstream said Bearer {secret} ({secret})</html>", "text/html")
    (raw_error,), out2, err2 = run([("list_projects", {})], isolated_home, stub, SYMBOLS_TOKEN=secret)
    stub.route("POST", "/core/projects", 502, f"gateway echo: {secret}", "text/plain")
    (save_error,), out3, err3 = run([("save_to_project", PROJECT_CALLS["save_to_project"])],
                                    isolated_home, stub, SYMBOLS_TOKEN=secret)
    assert "HTTP 500" in result_text(raw_error), result_text(raw_error)
    assert "HTTP 502" in result_text(save_error), result_text(save_error)
    assert_absent([secret], out1, err1, out2, err2, out3, err3)


# T9
def test_a_thrown_or_echoed_error_never_carries_the_credential(isolated_home, stub):
    secret = canary("throw")
    calls = [(f"no_such_tool_{secret}", {}),
             ("save_to_project", {"project": "stub", "changes": "{" + secret})]
    (unknown, bad_json), out, err = run(calls, isolated_home, stub, SYMBOLS_TOKEN=secret)
    assert unknown["result"].get("isError"), unknown
    assert_absent([secret], out, err, json.dumps(unknown), json.dumps(bad_json))
