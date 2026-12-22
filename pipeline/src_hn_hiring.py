"""Hacker News 'Who is hiring?' threads (last 12 months) as a discovery source. A company post that asks for vLLM, SGLang,
TensorRT-LLM or work on Llama / Qwen / DeepSeek / open models says what the company serves. Only top-level posts in the
'Company | Role | Location' form count (not people looking for work). The same judge as the ZenML source picks the
sentence that shows the company itself runs an open model and resolves the domain; code checks the sentence is in the
post. The poster is never used as a contact: the post is about the company.

  python3 pipeline/src_hn_hiring.py   # writes data/raw/hn_hiring.json
"""
import html as H
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import RAW, fetch, save
from src_zenml import OPEN, judge

API = "https://hn.algolia.com/api/v1/"
TERMS = ["vllm", "sglang", "tensorrt", "llama", "qwen", "deepseek", "mistral", "gemma", "\"open-source models\"", "\"open models\"",
         "\"open-weight\"", "\"self-host\"", "fine-tuning"]


def threads(n=12):
    r = fetch(API + "search_by_date?tags=story,author_whoishiring&hitsPerPage=60", ttl_hours=24) or {"hits": []}
    return [h["objectID"] for h in r["hits"] if "Who is hiring" in h["title"]][:n]


def posts():
    seen = {}
    for sid in threads():
        for q in TERMS:
            r = fetch(API + "search?" + urllib.parse.urlencode({"query": q, "tags": f"comment,story_{sid}", "hitsPerPage": 200}), ttl_hours=24) or {"hits": []}
            for h in r["hits"]:
                if str(h.get("parent_id")) == sid:  # top-level: a company's post, not a reply
                    seen[h["objectID"]] = h
    return list(seen.values())


def one(h):
    raw = h.get("comment_text") or ""
    t = re.sub(r"\s+", " ", H.unescape(re.sub(r"<[^>]+>", " ", raw.replace("<p>", " . ")))).strip()
    head = t.split(" . ")[0]
    if head.count("|") < 2:
        return None  # not 'Company | Role | Location'
    company = head.split("|")[0].strip()[:80]
    if not company or len(company) < 2:
        return None
    sents = [s[:320] for s in re.split(r"(?<=[.!?])\s+| \. ", t) if OPEN.search(s) and len(s) > 25]
    if not sents:
        return None
    d = datetime.fromtimestamp(h["created_at_i"], timezone.utc).strftime("%Y-%m-%d")
    site = re.search(r'href="(https?://[^"]+)"', raw)
    return {"company": company, "topic": head[:160], "year": int(d[:4]), "date": d, "url": f"https://news.ycombinator.com/item?id={h['objectID']}",
            "source": H.unescape(site.group(1)) if site else None, "summary": f"Hiring post on Hacker News: {head[:140]}", "sentences": sents[:5]}


def run():
    P = posts()
    rows = [r for r in map(one, P) if r]
    keep, why = judge(rows, key="hnhiring_resolve_v1")
    save(RAW / "hn_hiring.json", {"rows": keep, "dropped": why, "posts": len(P), "matched": len(rows)})
    print(f"[hn-hiring] {len(P)} top-level posts name an open-model term; {len(rows)} company posts; {len(keep)} companies kept")
    return keep


if __name__ == "__main__":
    for r in run():
        print(f"{r['name'][:28]:28} {r['domain']:24} {r['date']} {r['quote'][:80]}")
