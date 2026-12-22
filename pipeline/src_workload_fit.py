"""Workload fit: what does the account actually run, and is it a workload where Fireworks has a proven win?
"Ships an AI product" scored a GPT wrapper the same as a coding agent doing 1,000 tok/s fast-apply. This replaces it.

Sonnet + web reads the company's own pages and picks its main production AI workload from config/fireworks_workloads.json
(built from Fireworks' own case studies and docs), with a URL and a verbatim quote. Code fetches the page and keeps the
answer only if the quote is on it. Unchecked -> the input stays at whatever weaker evidence we had.
Output: data/raw/workload_fit.json keyed by domain: {"workload", "url", "quote", "checked"}.
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, SITE, load, save
from src_enrich import quote_on_page

V = "workload_fit_v1"


def one(a, W):
    menu = "\n".join(f"- {w['id']}: {w['name']} (e.g. {', '.join(w['detect']['keywords'][:6])})" for w in W)
    o = a.get("openrouter") or {}
    hint = f" Its OpenRouter listing: {o.get('source_url')}." if o.get("source_url") else ""
    prompt = f"""Company: {a['name']} ({a['domain']}). {(a.get('description') or '')[:200]}{hint}
What is the main AI workload this company runs IN PRODUCTION, in its own product? Pick exactly one id:
{menu}
- other_ai: ships an AI feature, but none of the above
- unknown: no public evidence of an AI product
Read the company's own pages (product, docs, blog, changelog) or its OpenRouter listing. Give the page URL and a verbatim quote
(8-30 words, copied exactly) that shows the workload. Prefer the company's own words over press.
The quote must describe the product. Never quote funding, revenue, valuation or a founder's biography.
Return JSON only: {{"workload": "<id>", "url": "...", "quote": "...", "also": ["<other ids it clearly runs>"]}}"""
    r = llm.ask(f"{V}_{a['domain'].replace('/', '_')}", prompt, timeout=480) or {}
    if not isinstance(r, dict) or r.get("workload") in (None, "unknown") or not r.get("url") or not r.get("quote"):
        return a["domain"], {"workload": "unknown", "checked": False}
    ids = {w["id"] for w in W} | {"other_ai"}
    wl = r["workload"] if r["workload"] in ids else "other_ai"
    return a["domain"], {"workload": wl, "also": [x for x in r.get("also") or [] if x in ids and x != wl][:2],
                         "url": r["url"], "quote": r["quote"][:240], "checked": quote_on_page(r["quote"], r["url"])}


def run(limit=None):
    W = load("fireworks_workloads.json")["workloads"]
    app = load(SITE / "app.json")
    targets = [a for a in app["accounts"] if a.get("domain")]
    targets.sort(key=lambda a: -a["priority"])
    targets = targets[:limit] if limit else targets
    prev = load(RAW / "workload_fit.json", {}) or {}
    with ThreadPoolExecutor(8) as ex:
        for dom, res in ex.map(lambda a: one(a, W), targets):
            prev[dom] = res
            save(RAW / "workload_fit.json", prev)
    from collections import Counter
    c = Counter(v["workload"] for v in prev.values() if v.get("checked"))
    print(f"[workload-fit] {len(targets)} accounts; {sum(c.values())} page-checked: {dict(c)}")


if __name__ == "__main__":
    run(int(sys.argv[1]) if len(sys.argv) > 1 else None)
