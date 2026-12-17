"""The mcp floor carries FastMCP's loopback Host / Origin check.

The SSE transport listens on loopback by default and relies on FastMCP's DNS
rebinding protection (Host / Origin allow lists), which the FastMCP
constructor turns on for a loopback host in the pinned 1.30.0 line
(symbols_mcp/network_bind.py). The floor in pyproject.toml and the uv.lock
metadata is >=1.30.0, so an existing environment cannot keep an older mcp;
the upper bound <2 stays (the 2.x SDK has no `mcp.server.fastmcp`).
"""

import re
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FLOOR = (1, 30, 0)


def _tuple(text):
    return tuple(int(x) for x in text.split(".")[:3])


def test_pyproject_floor_is_at_least_1_30():
    spec = re.search(r'"mcp\[cli\]>=([0-9.]+),<2"', (ROOT / "pyproject.toml").read_text())
    assert spec and _tuple(spec.group(1)) >= FLOOR, spec and spec.group(0)


def test_lock_metadata_matches_the_floor():
    spec = re.search(r'\{ name = "mcp", extras = \["cli"\], specifier = ">=([0-9.]+),<2" \}',
                     (ROOT / "uv.lock").read_text())
    assert spec and _tuple(spec.group(1)) >= FLOOR, spec and spec.group(0)


def test_installed_mcp_meets_the_floor():
    assert _tuple(version("mcp")) >= FLOOR
