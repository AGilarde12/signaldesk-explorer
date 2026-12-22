"""Source discovery: learn which public data streams reveal open-model inference buyers, from the customers Fireworks
already won. For each customer, an agent (Sonnet + web) finds public pages that showed it ran open-weight models in
production or paid a provider for inference. Fireworks' own pages don't count: they show the win, not the signal.
Code keeps a page only if it fetches and names the company, then ranks source types by how many customers they revealed
and marks which ones SignalDesk already reads. The types it doesn't read yet are the next streams to build.

  python3 pipeline/source_discovery.py        # writes data/review/source_discovery.json and prints the ranking
"""
import json
import re
import sys
import urllib.parse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import llm
from common import DATA, load, save
from src_enrich import page_text

TYPES = {
    "job_post": "a job post naming the models, provider or serving stack",
    "eng_blog": "the company's own engineering blog or changelog",
    "podcast": "a podcast episode or its transcript",
    "talk": "a conference or meetup talk, or its slides or video page",
    "github": "public code, an issue or a discussion on GitHub",
    "provider_story": "another inference provider's customer story or press release (Together, Modal, Baseten, Groq, DeepInfra, Cerebras...)",
    "press": "a press release or news article",
    "forum": "a forum or community thread (Hacker News, Reddit, Hugging Face forums, Discourse)",
    "docs": "the company's product docs naming the models users can pick",
    "social": "a public post on X, Bluesky or Threads",
    "hf": "a Hugging Face model card, org or Space",
    "app_listing": "an app directory listing with usage (OpenRouter rankings, app store, extension store)",
    "investor": "an investor or accelerator page (YC, a16z portfolio write-up)",
    "other": "anything else",
}
COVERED = {"job_post": "src_jobs, src_jobtext", "eng_blog": "src_events (blog feeds), src_site", "talk": "src_stage",
           "github": "src_github", "provider_story": "src_competitors (Modal, Together, Baseten, Groq)", "forum": "src_hn_people, src_social (HN, Reddit)",
           "docs": "src_offers", "social": "src_social (Bluesky)", "hf": "src_hf", "app_listing": "src_openrouter", "investor": "src_yc",
           "press": "partial (press found by agents)"}


def one(c):
    menu = "\n".join(f"- {k}: {v}" for k, v in TYPES.items())
    prompt = f"""{c['name']} ({c['domain']}) is a Fireworks AI customer ({c.get('story', '')}).
Find up to 5 PUBLIC pages, not on fireworks.ai, that showed {c['name']} runs open-weight models (Llama, Qwen, DeepSeek, Mistral,
Gemma, GLM, Kimi, gpt-oss...) in production, fine-tunes them, or pays an inference provider. Prefer pages from before or
around the time it became a Fireworks customer. Each page must name {c['name']}. Classify each by type:
{menu}
Return JSON only: {{"pages": [{{"url": "...", "type": "<type>", "date": "YYYY-MM or unknown", "shows": "<=15 words"}}]}}
No page, no entry. An empty list is a fine answer."""
    r = llm.ask(f"source_discovery_v1_{c['domain']}", prompt, timeout=600) or {}
    out = []
    for p in (r.get("pages") or [])[:5] if isinstance(r, dict) else []:
        u = p.get("url") or ""
        host = urllib.parse.urlparse(u).netloc.lower()
        if not u.startswith("http") or "fireworks.ai" in host or p.get("type") not in TYPES:
            continue
        text = page_text(u)
        stem = c["domain"].split(".")[0].lower()
        named = bool(text) and any(re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text) for t in {c["name"].lower(), stem} if len(t) >= 3)
        out.append({**p, "host": host.removeprefix("www."), "checked": named})
    return c, out


def main():
    C = (load("customers.json", {}) or {}).get("customers", [])
    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(one, C))
    by_type, hosts, rows = defaultdict(set), defaultdict(Counter), []
    for c, pages in res:
        for p in pages:
            if p["checked"]:
                by_type[p["type"]].add(c["name"])
                hosts[p["type"]][p["host"]] += 1
        rows.append({"customer": c["name"], "domain": c["domain"], "pages": pages})
    rank = sorted(by_type.items(), key=lambda x: -len(x[1]))
    save(DATA / "review" / "source_discovery.json", {"customers": len(C), "rows": rows,
         "ranking": [{"type": t, "customers": len(s), "covered_by": COVERED.get(t), "top_hosts": hosts[t].most_common(5)} for t, s in rank]})
    found = sum(1 for _, pages in res if any(p["checked"] for p in pages))
    print(f"[sources] {len(C)} customers; {found} with at least one checked page")
    for t, s in rank:
        print(f"  {t:15} {len(s):>3} customers  {'covered: ' + COVERED[t] if t in COVERED else 'NOT READ YET'}   e.g. {', '.join(h for h, _ in hosts[t].most_common(3))}")


if __name__ == "__main__":
    main()
