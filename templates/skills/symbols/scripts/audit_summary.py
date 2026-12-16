"""Audit a whole symbols/ folder and print a short summary, not every finding.

    uv run --with symbols-mcp python audit_summary.py <symbols-dir> [--rule FA3] [--show 3]

Prints the finding count per rule (most frequent first) and the first --show
findings of each rule. --rule keeps the rules whose id starts with it.
"""

import argparse
import json
import sys
from collections import defaultdict

from symbols_mcp import core


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("symbols_dir")
    ap.add_argument("--rule", default="", help="rule id prefix, e.g. FA3")
    ap.add_argument("--show", type=int, default=3, help="findings to print per rule")
    args = ap.parse_args()

    result = core.audit_project(args.symbols_dir)
    if result.get("ok") is False:
        print(json.dumps(result["error"], indent=2))
        return 2

    by_rule = defaultdict(list)
    for f in result.get("findings", []):
        if str(f.get("ruleId", "")).startswith(args.rule):
            by_rule[f.get("ruleId")].append(f)

    total = sum(len(v) for v in by_rule.values())
    print(f"{total} findings in {len(by_rule)} rules ({result.get('scannedFiles', '?')} files scanned)")
    for rule, found in sorted(by_rule.items(), key=lambda kv: -len(kv[1])):
        print(f"\n{rule} x{len(found)} [{found[0].get('severity')}]")
        for f in found[: args.show]:
            print(f"  {f.get('file')}:{f.get('line')}  {f.get('message')}")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
