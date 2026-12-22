"""Social / inbound proxy: who is talking about Fireworks or shopping for an inference provider in public, right now.

LinkedIn and X don't expose engagers without an API contract, so this uses what's open:
  - Reddit search RSS (site-wide for Fireworks; r/LocalLLaMA, r/LLMDevs, r/SaaS for provider shopping)
  - HN Algolia (stories + comments that mention Fireworks)
  - Bluesky public search (bots and outage feeds filtered)
Then one Sonnet pass (no tools) labels each post: is it about Fireworks AI the company, what the author is trying to do,
and whether it's a lead. In production, the LinkedIn page-engagement export and X mentions drop into the same labeler.
"""
import html
import json
import re
import time
import urllib.parse
from datetime import datetime, timezone

import llm
from common import RAW, fetch, save, strip_html

REDDIT = [
    ("all", '"fireworks.ai" OR "fireworks ai" OR fireworksai', "mention"),
    ("LocalLLaMA", "inference provider", "shopping"),
    ("LocalLLaMA", "together ai OR deepinfra OR groq OR openrouter alternative", "shopping"),
    ("LLMDevs", "inference provider OR serverless inference OR hosting open model", "shopping"),
    ("LLMDevs", "fireworks OR together ai OR deepinfra", "shopping"),
    ("SaaS", "llm inference cost OR openai bill", "shopping"),
]
BOTS = re.compile(r"outage|status|monitor|telescope|news|bot|feed|alerts", re.I)
INTENTS = ["evaluating providers", "switching off a competitor", "cost pain", "self-hosting pain",
           "Fireworks user: positive", "Fireworks user: problem", "question about Fireworks", "news / not a lead", "unrelated"]


def reddit(sub, q):
    path = "search.rss" if sub == "all" else f"r/{sub}/search.rss"
    url = f"https://www.reddit.com/{path}?" + urllib.parse.urlencode(
        {"q": q, "sort": "new", "limit": 50, "t": "year", **({"restrict_sr": 1} if sub != "all" else {})})
    body = fetch(url, ttl_hours=12, as_json=False) or ""
    time.sleep(2)
    out = []
    for e in re.findall(r"<entry>(.*?)</entry>", body, re.S):
        g = lambda rx: (re.search(rx, e, re.S) or [None, None])[1]
        title, author, link, upd = g(r"<title>(.*?)</title>"), g(r"<name>(.*?)</name>"), g(r'<link href="(.*?)"'), g(r"<updated>(.*?)</updated>")
        content = strip_html(html.unescape(g(r"<content[^>]*>(.*?)</content>") or ""))
        cat = g(r'<category term="(.*?)"')
        if title and author:
            out.append({"src": "reddit", "where": f"r/{cat}" if cat else "reddit", "author": author.replace("/u/", ""),
                        "author_url": f"https://www.reddit.com/user/{author.replace('/u/', '')}",
                        "date": (upd or "")[:10], "title": html.unescape(title), "text": content[:600], "url": link})
    return out


def hn():
    out = []
    for q in ('"fireworks ai"', '"fireworks.ai"'):
        d = fetch("https://hn.algolia.com/api/v1/search_by_date?" + urllib.parse.urlencode(
            {"query": q, "hitsPerPage": 100, "numericFilters": "created_at_i>%d" % (time.time() - 200 * 86400)}), ttl_hours=12) or {}
        for h in d.get("hits", []):
            txt = strip_html(html.unescape(h.get("comment_text") or h.get("story_text") or ""))
            out.append({"src": "hn", "where": "Hacker News", "author": h.get("author"),
                        "author_url": f"https://news.ycombinator.com/user?id={h.get('author')}",
                        "date": (h.get("created_at") or "")[:10], "title": h.get("title") or h.get("story_title") or "",
                        "text": txt[:600], "url": f"https://news.ycombinator.com/item?id={h['objectID']}"})
    return out


def bsky():
    out = []
    for q in ('"fireworks.ai"', '"fireworks ai"'):
        d = fetch("https://api.bsky.app/xrpc/app.bsky.feed.searchPosts?" + urllib.parse.urlencode(
            {"q": q, "limit": 100, "sort": "latest"}), ttl_hours=12) or {}
        for p in d.get("posts", []):
            h = p["author"]["handle"]
            if BOTS.search(h) or BOTS.search(p["author"].get("displayName") or ""):
                continue
            rkey = p["uri"].rsplit("/", 1)[-1]
            out.append({"src": "bluesky", "where": "Bluesky", "author": h, "author_url": f"https://bsky.app/profile/{h}",
                        "author_name": p["author"].get("displayName"), "date": p.get("indexedAt", "")[:10], "title": "",
                        "text": (p["record"].get("text") or "")[:600], "url": f"https://bsky.app/profile/{h}/post/{rkey}"})
    return out


def label(posts):
    out = []
    for i in range(0, len(posts), 40):
        chunk = posts[i:i + 40]
        lines = "\n".join(f"[{j}] ({p['where']}, {p['date']}, by {p['author']}) {p['title']} :: {p['text'][:400]}"
                          for j, p in enumerate(chunk))
        prompt = f"""You are triaging public posts for Fireworks AI (fireworks.ai), an inference + fine-tuning platform for
open-weight models. Many posts are about literal fireworks or unrelated. For each post decide:
- about: "fireworks_ai" | "competitor_or_category" (talks about inference providers / hosting open models but not Fireworks) | "unrelated"
- intent: one of {json.dumps(INTENTS)}
- lead: 0-3 (3 = a builder with a live workload choosing or leaving a provider; 0 = not a lead)
- company: the author's company/product if the post states it, else null
- workload: what they are running (model + use), short, else null
- reply: one sentence a Fireworks DevRel person could post in reply that is genuinely useful (no pitch if lead<2), else null

Posts:
{lines}

Return a JSON array only, one object per post in order: [{{"i": 0, "about": "...", "intent": "...", "lead": 0, "company": null, "workload": null, "reply": null}}]"""
        # keyed by the posts' URLs, not their position: a new batch must never inherit an old batch's labels
        import hashlib
        key = hashlib.sha1("|".join(p["url"] for p in chunk).encode()).hexdigest()[:16]
        res = llm.ask(f"social_label_v2_{key}", prompt, tools=(), timeout=600) or []
        by = {r.get("i"): r for r in res if isinstance(r, dict)}
        for j, p in enumerate(chunk):
            out.append(dict(p, **{k: v for k, v in (by.get(j) or {}).items() if k != "i"}))
    return out


def run():
    posts = []
    for sub, q, kind in REDDIT:
        posts += [dict(p, query=kind) for p in reddit(sub, q)]
    posts += [dict(p, query="mention") for p in hn() + bsky()]
    seen, uniq = set(), []
    for p in sorted(posts, key=lambda p: p["date"], reverse=True):
        if p["url"] in seen or not (p["text"] or p["title"]):
            continue
        seen.add(p["url"])
        uniq.append(p)
    labeled = label(uniq)
    keep = [p for p in labeled if p.get("about") in ("fireworks_ai", "competitor_or_category")]
    save(RAW / "social.json", {"generated_at": datetime.now(timezone.utc).isoformat(), "scanned": len(uniq), "posts": keep})
    print(f"[social] scanned {len(uniq)} posts → {len(keep)} relevant, {sum(1 for p in keep if (p.get('lead') or 0) >= 2)} leads")
    return keep


if __name__ == "__main__":
    for p in run():
        if (p.get("lead") or 0) >= 2:
            print(p["date"], p["where"], p["author"], p.get("intent"), "|", (p["title"] or p["text"])[:80])
