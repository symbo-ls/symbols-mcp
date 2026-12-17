"""Tool arguments that go into an API URL are single, encoded path parts.

`project` (a key, `owner/key` or a project id), `environment` and the project
id are each checked against a strict pattern (letters, digits, '-', '_' and
'.', never '..') and then encoded. `branch` goes into the query, encoded. A
value that does not fit gets a clear answer, and no request is sent.

Both servers. The API is the local stand-in (f1b_harness.StubApi); every value
is invented.
"""

import asyncio
import importlib
import shutil

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from f1b_harness import StubApi, canary, node_rpc, tool_calls

server = importlib.import_module("symbols_mcp.server")

BAD = ["../../auth/me", "%2e%2e%2fauth%2fme", "stub?x=1"]


def bad_calls(value):
    return [
        ("get_project", {"project": value}),
        ("publish", {"project": value}),
        ("save_to_project", {"project": value, "changes": '{"components": {"A": {}}}'}),
        ("push", {"project": value}),
        ("push", {"project": "stub", "environment": value}),
    ]


GOOD = [
    ("get_project", {"project": "acme/fly"}),
    ("get_project", {"project": "stub", "branch": "main&version=1#x"}),
]
GOOD_PATHS = [
    "/core/projects/key/acme/fly/data?branch=main&version=latest",
    "/core/projects/key/stub/data?branch=main%26version%3D1%23x&version=latest",
]


@pytest.fixture
def stub():
    with StubApi() as api:
        yield api


def _py(calls, stub, monkeypatch):
    monkeypatch.setattr(server, "API_BASE", stub.base)
    monkeypatch.setenv("SYMBOLS_TOKEN", canary("path"))

    async def go():
        async with create_connected_server_and_client_session(server.mcp) as client:
            return [await client.call_tool(name, args) for name, args in calls]

    results = asyncio.run(go())
    return ["\n".join(getattr(b, "text", "") for b in r.content) for r in results]


def _node(calls, stub, home):
    replies, _, _ = node_rpc(tool_calls(calls), home, SYMBOLS_API_URL=stub.base,
                             SYMBOLS_TOKEN=canary("path"))
    return ["\n".join(b.get("text", "") for b in replies[i]["result"]["content"])
            for i in range(1, len(calls) + 1)]


@pytest.mark.parametrize("value", BAD, ids=["dotdot", "encoded", "query"])
def test_python_refuses_a_bad_path_part_before_any_request(stub, monkeypatch, value):
    calls = bad_calls(value)
    for (name, args), text in zip(calls, _py(calls, stub, monkeypatch)):
        assert "Invalid" in text, (name, args, text)
    assert stub.requests == []


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("value", BAD, ids=["dotdot", "encoded", "query"])
def test_node_refuses_a_bad_path_part_before_any_request(stub, isolated_home, value):
    calls = bad_calls(value)
    for (name, args), text in zip(calls, _node(calls, stub, isolated_home)):
        assert "Invalid" in text, (name, args, text)
    assert stub.requests == []


def test_python_keeps_owner_key_and_encodes_the_branch(stub, monkeypatch):
    texts = _py(GOOD, stub, monkeypatch)
    assert not any("Invalid" in t for t in texts), texts
    assert [r[1] for r in stub.requests] == GOOD_PATHS


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_node_keeps_owner_key_and_encodes_the_branch(stub, isolated_home):
    texts = _node(GOOD, stub, isolated_home)
    assert not any("Invalid" in t for t in texts), texts
    assert [r[1] for r in stub.requests] == GOOD_PATHS
