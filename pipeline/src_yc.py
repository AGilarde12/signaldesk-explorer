"""Net-new sourcing by workload, not by size: YC companies whose own description says they run a workload where Fireworks
has proven wins (config/fireworks_workloads.json). Free public data (yc-oss mirror of the YC directory + the YC company page).

  workload  matched from the company's own one-liner / description; the quote is checked on its YC page
  founders  name + title from the YC company page (a current page naming them in the role), so contacts are verified by source
  recency   2024-2026 batches only: young teams choosing an inference stack now

Output: data/raw/yc.json: [{name, domain, batch, team_size, one_liner, workload, quote, url, checked, founders}]
"""
import html
import json
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from common import RAW, fetch, load, save
from src_enrich import quote_on_page

BATCH = re.compile(r"(Winter|Spring|Summer|Fall) 202[4-6]")
RX = {  # the company's own words -> a workload id from config/fireworks_workloads.json (most specific first)
    "coding_agents": r"coding agent|code (review|generation|assistant|editor)|ai (software )?engineer\b|\bfor developers\b.*\bai\b|\bai\b.*\bfor developers\b|\bide\b",
    "realtime_voice": r"voice agent|voice ai|ai (phone|calls?|receptionist)|phone agent|call center|contact center",
    "asr_transcription": r"transcri|speech[- ]to[- ]text|\bstt\b",
    "healthcare_clinical": r"clinical|scribe|physicians?|radiolog|clinicians?|patient (care|intake|notes|calls)",
    "legal_knowledge_work": r"\blegal\b|law firms?|lawyers|contracts?\b|compliance (team|workflow)",
    "research_agents": r"research agent|ai search|deep research|search engine",
    "multimodal_vision": r"vision[- ]language|\bvlm\b|computer vision|document (ai|understanding|parsing|extraction)|\bocr\b",
    "security_agents": r"security (agents?|operations|analysts?)|pentest|penetration test|threat (detection|hunting)",
    "per_customer_lora": r"fine-?tun|custom models? for (each|every)|per-customer model",
    "rl_post_training": r"reinforcement learning|\brl\b environments|post-?train",
    "workflow_agents": r"ai agents? (for|that) (automate|handle|run|do)|automat\w+ .{0,30}workflows? (with|using) ai|ai[- ](powered|native) back[- ]office|ai employees?",
}


def domain_of(url):
    h = urllib.parse.urlparse(url if "//" in url else "https://" + url).netloc.lower().removeprefix("www.")
    return h or None


def page(slug):
    """YC rate-limits bursts: never keep an empty page in the cache, back off and retry."""
    import hashlib
    import time
    from common import CACHE
    url = f"https://www.ycombinator.com/companies/{slug}"
    for i in range(4):
        s = fetch(url, as_json=False, ttl_hours=168) or ""
        if len(s) > 5000:
            return s
        (CACHE / hashlib.sha1(url.encode()).hexdigest()).unlink(missing_ok=True)
        time.sleep(3 * (i + 1))
    return ""


def on_page(quote, s):
    """The YC page embeds the description as escaped JSON: decode it twice, then look for a 6-word run of the quote."""
    t = " ".join(re.findall(r"[a-z0-9]+", html.unescape(html.unescape(s)).replace("\\u0026", "&").lower()))
    w = re.findall(r"[a-z0-9]+", (quote or "").lower())
    n = min(6, len(w))
    return len(w) >= 4 and any(" ".join(w[i:i + n]) in t for i in range(len(w) - n + 1))


def founders(slug, s=None):
    s = s if s is not None else page(slug)
    out, seen = [], set()
    for name, title in re.findall(r'&quot;full_name&quot;:&quot;([^&]+)&quot;.{0,400}?&quot;title&quot;:&quot;([^&]*)&quot;', s):
        name, title = html.unescape(name).strip(), html.unescape(title).strip()
        if name in seen or not title or not re.search(r"founder|ceo|cto|chief|head|engineer|president", title, re.I):
            continue  # the group partner block has no title; skip it and anything that isn't a company role
        seen.add(name)
        out.append({"name": name, "title": title})
    return out[:3]


def run():
    W = {w["id"]: w for w in load("fireworks_workloads.json")["workloads"]}
    d = fetch("https://yc-oss.github.io/api/companies/all.json", ttl_hours=168) or []
    picked = []
    for c in d:
        if c.get("status") != "Active" or not c.get("website") or not BATCH.search(c.get("batch") or ""):
            continue
        text = f"{c.get('one_liner') or ''}. {c.get('long_description') or ''}"
        if not re.search(r"\bAI\b|LLM|agent|model", text) and "Artificial Intelligence" not in (c.get("industries") or []):
            continue
        wl = next((k for k, r in RX.items() if k in W and re.search(r, text, re.I)), None)
        if not wl:
            continue
        sent = next((x.strip() for x in re.split(r"(?<=[.!?])\s+", text) if re.search(RX[wl], x, re.I)), c.get("one_liner") or "")
        picked.append({"name": c["name"], "slug": c["slug"], "domain": domain_of(c["website"]), "batch": c.get("batch"),
                       "team_size": c.get("team_size"), "one_liner": c.get("one_liner"), "workload": wl, "tier": W[wl]["tier"],
                       "quote": sent[:240], "url": f"https://www.ycombinator.com/companies/{c['slug']}"})
    picked = [p for p in picked if p["domain"]]

    def enrich(p):
        s = page(p["slug"])
        p["founders"] = founders(p["slug"], s)
        p["checked"] = on_page(p["quote"], s)
        return p

    with ThreadPoolExecutor(3) as ex:
        picked = list(ex.map(enrich, picked))
    save(RAW / "yc.json", picked)
    from collections import Counter
    print(f"[yc] {len(picked)} recent YC companies in Fireworks workloads; {sum(p['checked'] for p in picked)} quote-checked; "
          f"{sum(1 for p in picked if p['founders'])} with named founders; {dict(Counter(p['workload'] for p in picked))}")


if __name__ == "__main__":
    run()
