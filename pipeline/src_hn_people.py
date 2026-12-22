"""HN practitioners: people who say "we run / we switched / our inference bill" in comments about inference providers
and self-hosting. Kept only if (a) the comment is first-person-plural about their own stack and (b) their HN profile
ties them to a company or site. These are opinionated operators, the best people to invite to a roundtable."""
import html
import re
import time
from concurrent.futures import ThreadPoolExecutor

from common import RAW, fetch, save, strip_html

QUERIES = ["fireworks.ai", "together.ai inference", "groq inference", "baseten", "deepinfra", "openrouter costs",
           "vllm production", "self-host llm", "inference costs", "open weight models production", "fine-tune open model",
           "deepseek api latency", "kimi k3", "tokens per second"]
WE = re.compile(r"\b(we|our|we're|we've|we've|us)\b[^.]{0,80}\b(use|run|serve|host|switched|moved|migrated|pay|spend|"
                r"deploy|tried|benchmark|fine-?tun|self-host|built|bill)", re.I)
PROVIDERS = {"fireworks": r"fireworks", "together": r"together\.ai|together ai|togetherai", "groq": r"\bgroq\b",
             "baseten": r"baseten", "deepinfra": r"deepinfra", "openrouter": r"openrouter", "vllm": r"\bvllm\b",
             "sglang": r"sglang", "self_hosting": r"self-?host", "bedrock": r"bedrock", "openai": r"\bopenai\b"}
URL = re.compile(r"https?://[^\s<>\"']+")


def search(q, since):
    d = fetch("https://hn.algolia.com/api/v1/search_by_date?" +
              f"query={q.replace(' ', '%20')}&tags=comment&hitsPerPage=200&numericFilters=created_at_i>{since}",
              ttl_hours=24) or {}
    return d.get("hits", [])


def user(u):
    d = fetch(f"https://hacker-news.firebaseio.com/v0/user/{u}.json", ttl_hours=168) or {}
    about = strip_html(html.unescape(d.get("about") or ""))
    return {"hn_user": u, "about": about[:400], "karma": d.get("karma"), "links": URL.findall(about)[:3]}


def run(days=365):
    since = int(time.time()) - days * 86400
    by_author = {}
    for q in QUERIES:
        for h in search(q, since):
            text = strip_html(html.unescape(h.get("comment_text") or ""))
            if not WE.search(text):
                continue
            mentions = [k for k, rx in PROVIDERS.items() if re.search(rx, text, re.I)]
            if not mentions:
                continue
            a = by_author.setdefault(h["author"], {"comments": {}})
            a["comments"][h["objectID"]] = {"text": text[:500], "url": f"https://news.ycombinator.com/item?id={h['objectID']}",
                                            "date": h["created_at"][:10], "story": h.get("story_title"), "mentions": mentions}
    with ThreadPoolExecutor(max_workers=10) as ex:
        profiles = dict(zip(by_author, ex.map(user, by_author)))
    out = []
    for u, a in by_author.items():
        p = profiles[u]
        if not (p["links"] or re.search(r"\b(founder|cto|engineer|work(ing)? at|@|head of|vp)\b", p["about"], re.I)):
            continue
        cs = sorted(a["comments"].values(), key=lambda c: c["date"], reverse=True)
        out.append({**p, "comments": cs[:4], "comment_count": len(cs),
                    "mentions": sorted({m for c in cs for m in c["mentions"]})})
    out.sort(key=lambda x: (-x["comment_count"], -(x["karma"] or 0)))
    save(RAW / "hn_people.json", out)
    print(f"[hn-people] {len(by_author)} practitioners talking about their own inference stack -> "
          f"{len(out)} tied to a company/site")
    return out


if __name__ == "__main__":
    for x in run()[:25]:
        print(f"{x['hn_user'][:16]:16} {x['mentions']} | {x['about'][:70]} | {x['comments'][0]['text'][:90]}")
