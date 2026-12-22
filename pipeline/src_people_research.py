"""For top go-direct / partner accounts that have no GitHub trail: find the engineers who own the LLM backend.
Sonnet + web, cited, cached. Labeled 'researched' in the UI so it's never confused with scraped evidence."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, SITE, load, save


def one(a):
    o = a.get("openrouter") or {}
    models = ", ".join(m["model"] for m in (o.get("models") or [])[:4])
    prompt = f"""Find up to 3 real people at {a['name']} ({a['domain']}) who own or build its LLM / inference backend:
founding engineer, head of AI/ML, infra/platform lead, or CTO at a small company. Their public traffic runs on: {models or 'open-weight models'}.
Look at GitHub (org members, top contributors), the company's engineering blog, team page, podcasts and conference talks, and X.
Only include people you found on a page that ties them to {a['name']}. Prefer hands-on engineers over CEOs.
Return JSON only: {{"people": [{{"name": "...", "title": "...", "why": "<=15 words: what they work on", "github": "url or null", "source": "url"}}]}}"""
    r = llm.ask(f"people_{a['key'].replace('/', '_').replace(':', '_')}", prompt) or {}
    return {"key": a["key"], "people": r.get("people", []) if isinstance(r, dict) else []}


def one_v2(a):
    """Second pass for white-glove accounts still without a name: widen to founders and any public operator identity."""
    prompt = f"""{a['name']} ({a['domain']}) is a consumer AI app. Find who runs it: founder, CEO, CTO, or lead developer.
Check: the site's about/terms/privacy pages (the legal entity and its officers), App Store / Google Play developer listing,
Crunchbase, LinkedIn company page, Product Hunt makers, X/Twitter account bios, Discord announcements, press interviews,
and business registries for the legal entity. A pseudonymous public handle (e.g. an X account) counts if it clearly speaks for {a['name']}.
Only include people or handles you found on a page that ties them to {a['name']}.
Return JSON only: {{"entity": "legal entity name or null", "people": [{{"name": "...", "title": "...", "why": "<=15 words", "github": null, "source": "url"}}]}}"""
    r = llm.ask(f"people_v2_{a['key'].replace('/', '_').replace(':', '_')}", prompt, timeout=900) or {}
    return {"key": a["key"], "people": r.get("people", []) if isinstance(r, dict) else []}


def run_white_glove():
    d = load(SITE / "data.json")
    targets = [a for a in d["accounts"] if a.get("route") == "white_glove_pre" and not a["contacts"]["known"] and a["domain"]]
    with ThreadPoolExecutor(max_workers=6) as ex:
        res = list(ex.map(one_v2, targets))
    prev = {r["key"]: r for r in load(RAW / "people_research.json", []) or []}
    for r in res:
        if r["people"]:
            prev[r["key"]] = r
    save(RAW / "people_research.json", list(prev.values()))
    print(f"[people-research v2] {sum(len(r['people']) for r in res)} people across {len(res)} white-glove accounts")


def run(n=15):
    d = load(SITE / "data.json")
    targets = [a for a in d["accounts"] if a["domain"] and not a["people"] and not a["existing_customer"]
               and ({"go_direct", "byok_partner"} & set(a["plays"]))][:n]
    with ThreadPoolExecutor(max_workers=4) as ex:
        res = list(ex.map(one, targets))
    save(RAW / "people_research.json", res)
    print(f"[people-research] {sum(len(r['people']) for r in res)} people across {len(res)} accounts")


if __name__ == "__main__":
    if sys.argv[1:] == ["--white-glove"]:
        run_white_glove()
    else:
        run(int(sys.argv[1]) if len(sys.argv) > 1 else 15)
