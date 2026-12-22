"""Champion moves: where are the people Fireworks' own case studies quote, today?

A person who already shipped on Fireworks and just joined a new company is the warmest lead there is
(UserGems' whole business). LinkedIn scraping breaks its terms, so this asks Sonnet + web search to find each
champion's CURRENT role from public pages (company team pages, X/GitHub bios, press, talks) with a source and date.
If the current company differs from the story company, the new company becomes a lead with the champion as the way in.
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, load, save


def champions():
    out = []
    for s in load(RAW / "icp_stories.json", []):
        if s.get("vendor") != "Fireworks AI":
            continue
        co = s.get("customer") or ""
        for c in s.get("champion") or []:
            if c.get("name") and len(c["name"].split()) >= 2:
                out.append({"name": c["name"], "title": c.get("title") or "", "story_company": co, "story": s.get("source")})
    return out


def one(c):
    key = "champ_" + re.sub(r"[^a-z0-9]+", "_", c["name"].lower())
    prompt = f"""{c['name']} was quoted in a Fireworks AI customer story as "{c['title']}" at {c['story_company']} ({c['story']}).
Find where {c['name']} works TODAY (as of November 2026) and their current title. Check their personal site, X/GitHub/Hugging Face bio,
company team pages, recent talks, podcasts, press, and search-engine snippets of their LinkedIn headline (do not log in anywhere).
Be careful about namesakes: the person must plausibly be the same one (same field, same history).
Return JSON only: {{"current_company": "...", "current_domain": "example.com or null", "current_title": "...",
"moved": true/false (true only if they left {c['story_company']}), "since": "YYYY-MM or null", "evidence": "<=20 words", "source": "url",
"confidence": "high|medium|low"}}"""
    r = llm.ask(key, prompt, timeout=420, max_age_days=7) or {}  # weekly: moves matter in the first 90 days
    return {**c, **(r if isinstance(r, dict) else {})}


def run(workers=6):
    cs = champions()
    with ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(one, cs))
    save(RAW / "champions.json", res)
    moved = [r for r in res if r.get("moved") and r.get("confidence") in ("high", "medium")]
    print(f"[champions] {len(res)} Fireworks story champions checked, {len(moved)} moved:")
    for r in moved:
        print("  ", r["name"], r["story_company"], "→", r.get("current_company"), r.get("current_title"), r.get("since"))
    return res


if __name__ == "__main__":
    run()
