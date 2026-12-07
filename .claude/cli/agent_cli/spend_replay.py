"""Replay recorded paid launches through run_plan_guard's spend ledger, in recorded order, from an empty ledger.

  python3 -m agent_cli.spend_replay --item <id> --transcripts a.jsonl [b.jsonl ...] [--siblings] [--json]

A launch is a Bash call in a transcript that ran (no hook refused it) and has a spend-capped line (rc.capped);
its cost is rc.spend (caps summed through the script files it runs). With --siblings the other transcripts in the
same folder whose first prompt names the item are read too and listed. Each launch goes through the hook's charge()
with a temporary ledger and a temporary HOME (no approvals), so nothing real is written.
Prints, per launch, its cost, the running total, allowed or refused and the refusal text; and the checks: the first
refusal is the crossing launch, the allowed costs before it sum under the limit, every refusal says to ask Long in chat.
"""
import argparse
import glob
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
from pathlib import Path

from . import run_check as rc

HOOK = Path(__file__).resolve().parents[2] / "hooks" / "run_plan_guard.py"


def records(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def blocks(d, kind):
    c = (d.get("message") or {}).get("content")
    return [b for b in c if isinstance(b, dict) and b.get("type") == kind] if isinstance(c, list) else []


def launches(path):
    """(time, command, cwd) of each Bash call in the transcript that ran and carries a spend cap."""
    calls, refused = [], set()
    for d in records(path):
        for b in blocks(d, "tool_result"):
            if b.get("is_error") and "hook error" in str(b.get("content")):
                refused.add(b.get("tool_use_id"))
        if d.get("type") != "assistant" or not d.get("timestamp"):
            continue  # untimed copies (api-request-blob) repeat a call
        calls += [(d["timestamp"], b["id"], b["input"].get("command") or "", d.get("cwd") or ".")
                  for b in blocks(d, "tool_use") if b.get("name") == "Bash"]
    return [(t, c, w) for t, i, c, w in calls if i not in refused and rc.capped(c, w)]


def first_prompt(path):
    for d in records(path):
        if d.get("type") == "user":
            c = (d.get("message") or {}).get("content")
            return c if isinstance(c, str) else " ".join(b.get("text", "") for b in blocks(d, "text"))
    return ""


def replay(item, transcripts, siblings):
    paths = list(dict.fromkeys(transcripts))
    if siblings:
        for t in transcripts:
            paths += [p for p in sorted(glob.glob(os.path.join(os.path.dirname(t), "*.jsonl")))
                      if p not in paths and re.search(rf"\b{re.escape(item)}\b", first_prompt(p))]
    found = sorted((t, c, w, p) for p in paths for t, c, w in launches(p))
    spec = importlib.util.spec_from_file_location("run_plan_guard", HOOK)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    tmp = tempfile.mkdtemp(prefix="spend_replay.")
    os.environ.update(RUN_CHECK_STATE=tmp, HOME=tmp)  # empty ledger, no approvals
    rows = []
    for t, c, w, p in found:
        cost = rc.spend(c, w)
        ok, msg = hook.charge(item, cost, c)
        total = json.load(open(hook.ledger(item)))["total_usd"] if os.path.exists(hook.ledger(item)) else 0.0
        rows.append({"time": t, "transcript": p, "command": c[:300], "cost_usd": cost, "allowed": ok,
                     "total_after_usd": total, "would_reach_usd": round(total + cost * (not ok), 2), "refusal": msg})
    refusals = [r for r in rows if not r["allowed"]]
    first = rows.index(refusals[0]) if refusals else len(rows)
    before = round(sum(r["cost_usd"] for r in rows[:first]), 2)
    checks = {
        "first_refusal_is_crossing": bool(refusals) and refusals[0]["would_reach_usd"] >= hook.LIMIT > before,
        "allowed_before_first_refusal_usd": before,
        "every_refusal_asks_long": all(re.search(rf"Ask Long in chat whether {re.escape(item)} may spend up to \$[\d.]+", r["refusal"])
                                               for r in refusals),
    }
    return {"item": item, "limit_usd": hook.LIMIT, "hook": str(HOOK),
            "hook_sha256": hashlib.sha256(HOOK.read_bytes()).hexdigest(), "transcripts": paths,
            "transcripts_with_launches": sorted({r["transcript"] for r in rows}), "launches": rows,
            "refusals": len(refusals), "checks": checks}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--item", required=True)
    p.add_argument("--transcripts", nargs="+", required=True)
    p.add_argument("--siblings", action="store_true", help="also read the folder's transcripts that name the item")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    out = replay(a.item, a.transcripts, a.siblings)
    if a.json:
        print(json.dumps(out, indent=1))
    else:
        for r in out["launches"]:
            print(f"{r['time']}  ${r['cost_usd']:g}  total ${r['total_after_usd']:g}  "
                  f"{'allowed' if r['allowed'] else 'REFUSED'}  {r['command'][:100]!r}")
            if r["refusal"]:
                print("   " + r["refusal"].replace("\n", "\n   "))
        print(json.dumps(out["checks"]))
    c = out["checks"]
    return 0 if c["first_refusal_is_crossing"] and c["every_refusal_asks_long"] else 1


if __name__ == "__main__":
    sys.exit(main())
