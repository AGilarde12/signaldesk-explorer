"""Account briefs: the thing a seller actually reads. Modeled on Vercel's open-source lead agent
(github.com/vercel-labs/lead-agent): deterministic rules decide the route, a research agent writes the brief, the model
returns a verdict + one-line reason, a human approves or rejects the draft before anything is sent.

- Every routed account gets an evidence packet (signals, OpenRouter model mix, website map, hiring, known people, social).
- Top accounts (white glove + highest priority) get a research pass with WebSearch/WebFetch, capped, to fill gaps
  (e.g. sites that block scrapers, missing champion). The rest get an evidence-only pass (no tools).
- The model may disagree with the rules. That disagreement is shown, not hidden: it's how the weights get fixed.
Output: data/raw/briefs.json keyed by account key.
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor

import llm
import src_fwcatalog as fwc
from common import RAW, SITE, load, save

V = "brief_v2"
FIREWORKS = """Fireworks AI sells inference for open-weight models: serverless per-token APIs for popular open models,
dedicated (on-demand / reserved) GPU deployments of any supported open model including custom weights, fine-tuning
(supervised and reinforcement fine-tuning) with LoRA adapters served on shared deployments, and an enterprise tier.
Its pitch vs alternatives is speed (latency, throughput) at production scale, then cost. Don't claim specific prices,
benchmarks or certifications. 'on_fireworks_catalog' comes from fireworks.ai's public model list: exact = same model
is listed, variant = same model in another build, family = an earlier/sibling version is listed, none = not listed."""

SCHEMA = """{
 "verdict": "pursue" | "nurture" | "partner" | "skip",
 "reason": "one sentence: the deciding fact",
 "read": "2-3 plain sentences: what they are, what they run today (models, providers, volume if known), why Fireworks matters or doesn't",
 "why_now": [{"date": "YYYY-MM-DD or null", "fact": "...", "url": "..."}],
 "angle": "the one Fireworks offer to lead with and the specific reason, e.g. 'dedicated deployment of MiMo V2.6 Pro: 585B tokens/mo on it via OpenRouter'",
 "who": [{"name": "person name or null", "title": "title or persona to find", "why": "why this person", "url": "source or null"}],
 "opener": {"channel": "email | linkedin | x | github | reply", "subject": "short, lowercase ok, no clickbait", "body": "<=90 words"},
 "risks": ["what would make this a waste of time"],
 "new_facts": [{"fact": "anything you found that wasn't in the packet", "url": "..."}],
 "confidence": "high | medium | low"
}"""

RULES = """Rules for the brief:
- Use only facts from the packet or pages you actually opened. Every why_now / new_facts item needs a URL.
- reason: one deciding fact, at most 25 words. Don't repeat the metric strip (tokens, shares) the rep already sees.
- why_now: at most 2 dated changes, each at most 22 words with a source. If nothing changed recently, return an empty list.
  A traffic snapshot is context, not a recent change. A sitemap update is not a product launch.
- angle: one proposed evaluation, at most 15 words. Never promise a deployment or model compatibility that isn't established.
- who: at most 2. Prefer named people from the packet. Founder/CTO at AI-native startups (champion in 24 of 49 public
  inference case studies); Head of AI / AI platform lead at software companies adding AI (8 of 17).
- opener: write like an engineer, not a marketer. Open with their specific fact, one sentence on what Fireworks would
  change for that exact workload, then a low-effort ask. No flattery, no "I hope", no "quick question", no em dashes,
  no exclamation marks, no "leverage/unlock/seamless/supercharge". Under 90 words.
- verdict 'skip' if they're a BYOK tool whose users pay, a vendor/competitor, a hobby project, or a big lab that trains
  its own models. 'partner' if their users are the audience (gateways, agent frameworks). Say so plainly in reason.
- No dollar estimates of their spend. Never mention 'the packet'; say what the source is (OpenRouter, their site, GitHub)."""


def packet(a, site, jobs, social):
    or_ = a.get("openrouter") or {}
    models = or_.get("models") or []
    tot = sum(m.get("tokens") or 0 for m in models) or 1
    sigs = []
    for play, evs in (a.get("plays") or {}).items():
        for e in evs:
            sigs.append({"date": e.get("date"), "play": play, "text": e.get("text"), "url": e.get("url")})
    sigs.sort(key=lambda s: s["date"] or "", reverse=True)
    s = site or {}
    j = jobs or {}
    return {
        "name": a["name"], "domain": a.get("domain"), "description": a.get("description"), "segment": a.get("segment"),
        "existing_fireworks_customer": a.get("existing_customer"), "partner_flag": a.get("partner"),
        "rule_route": a.get("route"), "fit": a.get("fit"), "intent": a.get("intent"), "fit_evidence": a.get("fit_evidence"),
        "signals": sigs[:10],
        "openrouter_top_models_this_month": [
            {"model": m["model"], "share": round((m.get("tokens") or 0) / tot, 3), "tokens_b": round((m.get("tokens") or 0) / 1e9, 1),
             "open_weight": m.get("open_weight"), "on_fireworks_catalog": "%s: %s" % fwc.match(m["model"]) if m.get("open_weight") else "closed model"} for m in models[:6]],
        "openrouter_url": or_.get("url"),
        "website": {**{k: s.get(k) for k in ("pages", "sections", "open_models", "compliance", "contact_sales", "paid_plans", "llms_txt", "last_ship")}, **{
            "provider_mentions": {p: v["quote"][:160] for p, v in (s.get("providers") or {}).items()},
            "homepage_excerpt": ((s.get("excerpt") or {}).get("home") or "")[:700],
            "llms_txt_excerpt": ((s.get("excerpt") or {}).get("llms.txt") or "")[:900]}} if s else None,
        "hiring": {"open_jobs": j.get("total_jobs"), "ai_roles": [r["title"] for r in (j.get("ai_roles") or [])[:8]], "board": j.get("ats")} if j else None,
        "known_people": [{"name": p["name"], "persona": p.get("persona"), "why": (p.get("why") or "")[:200], "url": p.get("url")}
                         for p in ((a.get("contacts") or {}).get("known") or [])[:5]],
        "social": [{"date": p.get("date"), "where": p.get("where"), "text": (p.get("title") or p.get("text") or "")[:200], "url": p.get("url")}
                   for p in (a.get("social") or [])[:3]],
    }


def one(a, site, jobs, social, research):
    pk = packet(a, site, jobs, social)
    tools = ("WebSearch", "WebFetch") if research else ()
    extra = ("You may open up to 6 pages (their site, docs, careers, LinkedIn/X/GitHub of named people, news) to fill gaps: "
             "who the technical decision-maker is, what models/providers they use, anything new in the last 60 days."
             if research else "Do not browse. Work from the packet only.")
    prompt = f"""You are a GTM engineer at Fireworks AI writing a one-screen account brief for the person who owns this account.
{FIREWORKS}

{RULES}
{extra}

Evidence packet (from public sources, collected today 2026-11-07):
{json.dumps(pk, ensure_ascii=False, indent=1)}

Return JSON only, exactly this shape:
{SCHEMA}"""
    key = f"{V}_{'r' if research else 'e'}_{a['key'].replace('/', '_')}"
    res = llm.ask(key, prompt, tools=tools, timeout=900 if research else 300)
    if isinstance(res, dict):
        res["mode"] = "researched" if research else "evidence-only"
        res["packet_sources"] = sorted({k for k, v in pk.items() if v and k in ("website", "hiring", "known_people", "social", "openrouter_top_models_this_month", "signals")})
    return a["key"], res


def run(n_research=40, workers=6):
    d = json.loads((SITE / "data.json").read_text())
    site = load(RAW / "site.json", {}) or {}
    jobs = load(RAW / "jobs.json", {}) or {}
    accts = [a for a in d["accounts"] if a.get("route") not in ("self_serve",)]
    accts.sort(key=lambda a: (a.get("route") != "white_glove_pre", -(a.get("priority") or 0)))
    out = load(RAW / "briefs.json", {}) or {}
    jobs_ = [(a, i < n_research) for i, a in enumerate(accts)]
    with ThreadPoolExecutor(workers) as ex:
        for k, res in ex.map(lambda t: one(t[0], site.get(t[0].get("domain") or ""), jobs.get(t[0].get("domain") or ""), None, t[1]), jobs_):
            if res:
                out[k] = res
    save(RAW / "briefs.json", out)
    from collections import Counter
    print(f"[brief] {len(out)} briefs; verdicts {Counter(b.get('verdict') for b in out.values())}")
    return out


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    run(n_research=n)
