"""Approval queue for decisive agent-found facts (the human gate). In production this is a Slack message with Approve /
Reject buttons; here it is a CLI that writes config/approvals.json, which scoring reads on the next run.

  python3 pipeline/approve.py                         # list what's waiting, with the evidence
  python3 pipeline/approve.py approve perplexity.ai ai_product --by "Alec"
  python3 pipeline/approve.py reject paddle.com ai_product --by "Alec" --note "billing tool for customers"
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import CONFIG, SITE, load

INPUT = {"ai_product": "Runs a workload Fireworks wins", "pays_inference": "Pays for inference", "open_models": "Runs open models", "scale": "Workload scale"}


def queue():
    s = load(SITE / "scores.json")
    return [(r, k, p) for r in s["rows"] if r["kind"] == "account" for k, n in INPUT.items()
            for p in r["fit_parts"] if p["name"] == n and p["state"] == "pending"]


def decide(dom, k, status, by, note=""):
    p = CONFIG / "approvals.json"
    d = json.loads(p.read_text())
    d[f"{dom}|{k}"] = {"status": status, "by": by, "at": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "note": note}
    p.write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n")
    if status == "rejected":  # a rejection also joins the review list every source respects
        r = CONFIG / "enrich_review.json"
        e = json.loads(r.read_text())
        e["rejected"][f"{dom}|{k}"] = f"Rejected in approval queue by {by}: {note}".strip(": ")
        r.write_text(json.dumps(e, indent=1, ensure_ascii=False) + "\n")
    print(f"{status}: {dom}|{k}. Run `python3 pipeline/run_all.py --rescore` to apply.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("action", nargs="?", choices=["approve", "reject"])
    ap.add_argument("domain", nargs="?")
    ap.add_argument("input", nargs="?", choices=list(INPUT))
    ap.add_argument("--by", default=None)
    ap.add_argument("--note", default="")
    a = ap.parse_args()
    if not a.action:
        for r, k, p in queue():
            print(f"{r['domain']}|{k}  Fit {r['fit']} -> {r['fit'] + (p.get('would_add') or 0)}  {r['name']}\n   {p['why'][:160]}\n   {p.get('url')}")
        sys.exit()
    if not a.by:
        sys.exit("--by is required: every approval names the person who made it")
    decide(a.domain, a.input, "approved" if a.action == "approve" else "rejected", a.by, a.note)
