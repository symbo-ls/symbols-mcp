"""Run the frankability fix loop in one go and print only the outcome.

    uv run --with symbols-mcp python fix_loop.py <symbols-dir>            # dry run
    uv run --with symbols-mcp python fix_loop.py <symbols-dir> --apply

Dry run: lists the prescriptions and whether frank-audit proposed ops for each.
--apply: runs the safe mechanical fixes, applies every prescription's
proposedOps (frank-audit snapshots, verifies and rolls back a regressing
batch), then verifies. Prescriptions without proposedOps are listed for you
to write ops by hand (see FRANK_FIX_WORKFLOW). Undo with core.rollback(dir, opId).
"""

import argparse
import json
import sys

from symbols_mcp import core


def fail(result: dict) -> bool:
    if result.get("ok") is False:
        print(json.dumps(result.get("error"), indent=2))
        return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("symbols_dir")
    ap.add_argument("--apply", action="store_true", help="write the fixes (default: dry run)")
    ap.add_argument("--aggressive", action="store_true", help="also apply medium-confidence safe fixes")
    args = ap.parse_args()
    d = args.symbols_dir

    if args.apply:
        fixed = core.safe_fix(d, args.aggressive)
        if fail(fixed):
            return 2
        print(f"safe fixes: opId {fixed.get('opId')}, applied {fixed.get('applied')}, rolled back {fixed.get('rolledBack')}")

    rx = core.prescribe(d)
    if fail(rx):
        return 2
    prescriptions = rx.get("prescriptions", [])
    with_ops = [p for p in prescriptions if p.get("proposedOps")]
    manual = [p for p in prescriptions if not p.get("proposedOps")]
    print(f"{len(prescriptions)} prescriptions: {len(with_ops)} with proposed ops, {len(manual)} need hand-written ops")

    if args.apply and with_ops:
        ops = [op for p in with_ops for op in p["proposedOps"]]
        applied = core.apply_edit_ops(d, {"ops": ops})
        if fail(applied):
            return 2
        print(f"proposed ops: opId {applied.get('opId')}, applied {applied.get('applied')}, "
              f"skipped {len(applied.get('skipped') or [])}, rolled back {applied.get('rolledBack')}")
    elif with_ops:
        for p in with_ops:
            f = p["finding"]
            print(f"  would fix {f['ruleId']} {f['file']}:{f['line']} with {[op['kind'] for op in p['proposedOps']]}")

    for p in manual:
        f = p["finding"]
        print(f"  manual {f['ruleId']} {f['file']}:{f['line']}  {f['message']}")

    if args.apply:
        v = core.verify(d)
        if fail(v):
            return 2
        print(f"verify: isFrankable={v.get('isFrankable')}, residual issues {len(v.get('residualIssues') or [])}")
        return 0 if v.get("isFrankable") else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
