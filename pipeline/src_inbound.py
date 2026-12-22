"""Inbound triage agent: someone engaged with Fireworks (forked a repo, posted about it, signed up). Who are they, and
what should happen next?

The agent reads (Sonnet + web): who the person is, where they work, what that company does with AI, whether this person
can buy or champion, and if not, who at the company can. It returns FACTS, not a route. Code turns the facts into Fit
with the same weights as every other lead, then routes (route.py). That is the whole POV in one loop.

Input: the inbound (repo engagers, HN) and social (Reddit/HN/Bluesky) leads route.py already built.
Output: data/raw/inbound.json keyed by lead id.
"""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, SITE, load, save

V = "inbound_v3"
ASK = """An inbound lead engaged with Fireworks AI (an inference platform for open models: serverless + dedicated GPUs, fine-tuning).
Research this person on the public web and return what a Fireworks SDR needs to decide the next step.

Lead:
{lead}

Return ONE JSON object:
{{"person": {{"name": str|null, "title": str|null, "company": str|null, "domain": "root domain of their employer"|null,
             "proof_url": "URL that shows their current role"|null}},
 "identified": "yes" | "partial" | "no",
 "company": {{"what": "one line: what the company sells"|null,
              "ai_product": bool, "pays_inference": bool, "open_models": bool,
              "scale": "none" | "small" | "growing" | "large",
              "evidence": ["short fact with URL", ...]}},
 "role": "buyer" | "champion" | "partner" | "user" | "not_a_fit",
 "role_why": "one line",
 "decision_maker": {{"name": str, "title": str, "url": str}} | null,
 "signal": "one line: what they actually did or said, in plain words",
 "hand_raise": bool,
 "next_step": "one line, concrete"}}

Rules:
- buyer = founder, CTO, VP/Head of eng, ML or AI at a company that ships AI. champion = engineer who builds on inference there.
  partner = gateway, agent platform or tool that routes OTHER people's traffic to model providers (integration/co-sell, not a buyer).
  user = hobbyist, student, solo dev or someone with no company. not_a_fit = vendor, competitor employee, recruiter, academic only.
- pays_inference = evidence the company calls a model API or runs GPUs in production. open_models = they use or ship open-weight models.
- decision_maker only if the lead is NOT the buyer and you found a named, current person with a URL. Else null.
- hand_raise = they asked for sales, pricing at scale, capacity, a BAA/SOC 2, or dedicated deployment.
- If you cannot identify the person, say "no" and keep everything else null/false. Never guess a name, title or employer.
- next_step: the next action as ONE imperative sentence, at most 18 words. Not instructions for composing outreach.
- signal: what they did, at most 25 words, observation only. role_why: at most 20 words.
- Keep observed engagement separate from inferred buying relevance. A senior title means a potential buyer, not confirmed budget.
- Never claim Fireworks serves a specific model unless a cited fireworks.ai source shows that exact model.
- Don't write "This looks like", "points to interest in", "low-pressure", "light note".
- No dollar figures, revenue or funding amounts anywhere."""


def lead_text(l):
    parts = [f"Name or handle: {l.get('name')}", f"Company (as we have it): {l.get('company') or 'unknown'}",
             f"Bio: {(l.get('sub') or '')[:300]}" if l["kind"] == "person" else f"Their post ({l.get('where')}): {(l.get('sub') or '')[:500]}",
             f"Engagement: {(l.get('evidence') or {}).get('text') or l.get('why') or ''} ({l.get('date')})",
             f"Links: {', '.join(x for x in [l.get('github'), l.get('site'), l.get('url'), l.get('author_url')] if x)}",
             f"X/Twitter: {l['twitter']}" if l.get("twitter") else ""]
    return "\n".join(p for p in parts if p)


def one(l):
    t = lead_text(l)
    key = f"{V}_{hashlib.sha1(t.encode()).hexdigest()[:12]}"
    r = llm.ask(key, ASK.format(lead=t), timeout=420)
    return l["id"], r


def run(n=60):
    d = load(SITE / "data.json")
    pool = [l for l in d["leads"] if l["motion"] in ("inbound", "social")]
    pool.sort(key=lambda l: -l["priority"])
    pool = pool[:n]
    out = load(RAW / "inbound.json", {}) or {}
    with ThreadPoolExecutor(6) as ex:
        for lid, r in ex.map(one, pool):
            if r:
                out[lid] = r
    save(RAW / "inbound.json", out)
    from collections import Counter
    print(f"[inbound] {len(pool)} leads triaged: {Counter((r or {}).get('role') for r in out.values())}")
    return out


if __name__ == "__main__":
    import sys
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 60)
