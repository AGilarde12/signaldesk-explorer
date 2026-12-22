"""Agent evals: how often is each research agent right, measured against answers we already know, before its facts are
trusted on new accounts. Writes data/review/evals.json; the page shows the summary next to the scoring model.

  workload   Workload classifier vs Fireworks' own case studies (customer -> workload). Exact match on the primary id or one
             of the "also" ids counts. Gold comes from fireworks.ai customer stories.
  enrichment Enrichment agent on public Fireworks customers: every one pays for inference and runs open models (they run
             them on Fireworks), so a checked "yes" is a hit and "unknown" a miss. Measures recall; it can never say "no".
  reviewed   Precision from the review log: of the agent's quote-checked claims, how many a reviewer later rejected.
             Only part of the claims were reviewed, so this is an upper bound and says so.
  inbound    Triage agent vs employers confirmed independently from each person's own profile (2026-11-10 QA).
  scale      The code gate on the scale agent's proposals: how many it passed, and why it rejected the rest.

  python3 pipeline/evals.py            # uses cached agent answers where they exist; asks the agent for the rest
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import src_enrich
import src_workload_fit
from common import DATA, RAW, SITE, load, save

APP = load(SITE / "app.json")
BY_NAME = {a["name"].lower(): a for a in APP["accounts"]}
# employers confirmed from each person's own GitHub profile / personal page in the 2026-11-10 review (data/review/v13/inbound.json)
INBOUND_GOLD = {"Caleb Alexander": "snowflake.com", "Dave Voutila": "servicenow.com", "Chris Parmer": "plotly.com", "Siddharth Sambharia": "portkey.ai"}


def find(name):
    n = name.lower()
    return BY_NAME.get(n) or next((a for k, a in BY_NAME.items() if k.startswith(n) or n.startswith(k)), None)


def workload():
    W = load("fireworks_workloads.json")["workloads"]
    reg = {c["name"].lower(): c["domain"] for c in load("customers.json")["customers"]}  # exact names from fireworks.ai/customers
    by_dom = {a["domain"]: a for a in APP["accounts"] if a.get("domain")}
    gold = {}
    for w in W:
        for p in w["proof"]:
            dom = reg.get(p["customer"].lower())
            if dom:
                a = by_dom.get(dom) or {"name": p["customer"], "domain": dom, "description": ""}
                gold.setdefault(dom, (a, set()))[1].add(w["id"])
    with ThreadPoolExecutor(6) as ex:
        res = dict(ex.map(lambda t: src_workload_fit.one(t[0], W), gold.values()))
    rows = [{"domain": d, "gold": sorted(g), "agent": res[d]["workload"], "also": res[d].get("also", []), "checked": res[d].get("checked"),
             "hit": res[d].get("checked") and bool(({res[d]["workload"]} | set(res[d].get("also") or [])) & g)} for d, (_, g) in gold.items()]
    answered = [r for r in rows if r["checked"]]
    return {"cases": len(rows), "answered": len(answered), "accuracy_when_answered": round(sum(r["hit"] for r in answered) / max(1, len(answered)), 2),
            "coverage": round(len(answered) / max(1, len(rows)), 2), "misses": [r for r in rows if r["checked"] and not r["hit"]]}


def enrichment():
    pos = [a for a in APP["accounts"] if a.get("existing_customer") and a.get("domain")]
    with ThreadPoolExecutor(6) as ex:
        res = dict(ex.map(lambda a: src_enrich.one(a, ["pays_inference", "open_models"]), pos))
    k = lambda key: [d for d, r in res.items() if (r.get(key) or {}).get("checked")]
    return {"cases": len(pos), "recall_pays_inference": round(len(k("pays_inference")) / max(1, len(pos)), 2),
            "recall_open_models": round(len(k("open_models")) / max(1, len(pos)), 2),
            "note": "Recall only: every case is a known yes. The agent can't answer no, so a miss leaves the input unknown."}


def reviewed():
    e = load(RAW / "enrich.json", {}) or {}
    wf = load(RAW / "workload_fit.json", {}) or {}
    rej = (load("enrich_review.json", {}) or {}).get("rejected", {})
    claims = [f"{d}|{k}" for d, v in e.items() for k, x in v.items() if x.get("checked")] + [f"{d}|ai_product" for d, x in wf.items() if x.get("checked")]
    bad = [c for c in claims if c in rej]
    return {"checked_claims": len(claims), "rejected_on_review": len(bad), "precision_upper_bound": round(1 - len(bad) / max(1, len(claims)), 3),
            "note": "Only a sample of claims was reviewed; unreviewed claims count as correct here, so this is an upper bound."}


def inbound():
    T = load(RAW / "inbound.json", {}) or {}
    out = []
    for name, dom in INBOUND_GOLD.items():
        r = next((r for r in T.values() if ((r or {}).get("person") or {}).get("name") == name), None)
        got = ((r or {}).get("person") or {}).get("domain")
        out.append({"person": name, "gold": dom, "agent": got, "hit": (got or "").lower().removeprefix("www.") == dom})
    return {"cases": len(out), "accuracy": round(sum(x["hit"] for x in out) / len(out), 2), "rows": out}


def scale():
    s = load(RAW / "scale.json", {}) or {}
    found = [v for v in s.values() if v.get("found")]
    from collections import Counter
    return {"asked": len(s), "proposed": len(found), "passed_code_gate": sum(1 for v in found if v.get("checked")),
            "rejections": dict(Counter(v.get("why") for v in found if not v.get("checked")))}


if __name__ == "__main__":
    out = {"as_of": load(SITE / "scores.json")["as_of"], "workload": workload(), "enrichment": enrichment(), "reviewed": reviewed(), "inbound": inbound(), "scale": scale()}
    save(DATA / "review" / "evals.json", out)
    print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk not in ("misses", "rows")} if isinstance(v, dict) else v for k, v in out.items()}, indent=1))
