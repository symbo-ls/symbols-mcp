"""Read a platform project and print its shape, not its data.

    uv run --with symbols-mcp python project_summary.py <owner/key | pr_key | id> [--branch main] [--grep Button]

Uses the token `smbls login` cached (SYMBOLS_TOKEN or ~/.smblsrc). Prints item
counts per section and, with --grep, the component and page names containing
the text. Full data stays in this process.
"""

import argparse
import asyncio
import json
import sys

from symbols_mcp import core


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--grep", default="")
    args = ap.parse_args()

    if not core.cached_token():
        print("No cached token: run `smbls login` (or set SYMBOLS_TOKEN) first.")
        return 2
    try:
        data = await core.get_project(args.project, branch=args.branch)
    except core.SymbolsAPIError as e:
        print(f"get_project failed: {e}")
        return 2

    for section, value in data.items():
        if isinstance(value, dict):
            print(f"{section}: {len(value)} items, {len(json.dumps(value, default=str))} bytes")
    if args.grep:
        for section in ("components", "pages"):
            hits = [k for k in (data.get(section) or {}) if args.grep.lower() in k.lower()]
            print(f"{section} matching {args.grep!r}: {', '.join(hits) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
