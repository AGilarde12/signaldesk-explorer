"""Company engineering blogs as a discovery source. The public engineering-blogs list (about 420 company feeds) is read
for posts since 2025 whose title or summary names an open model or a self-hosted serving engine. Code fetches each post
and keeps the sentences that name one, then the same judge as the ZenML source (src_zenml.judge) picks the sentence
that shows the company itself runs it, resolves the domain and drops vendors, clouds, labs and non-buyers. The feed list
is cached; blogs that no longer answer are skipped.

  python3 pipeline/src_engblogs.py   # writes data/raw/engblogs.json
"""
import html as H
import re
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import RAW, fetch, save
from src_zenml import OPEN, judge, text_of

OPML = "https://raw.githubusercontent.com/kilimchoi/engineering-blogs/master/engineering_blogs.opml"
SINCE = "2025-01-01"
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def feeds():
    x = fetch(OPML, as_json=False, ttl_hours=24 * 7) or ""
    out = []
    for m in re.finditer(r"<outline[^>]*>", x):
        a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(0)))
        if a.get("xmlUrl"):
            out.append({"company": H.unescape(a.get("title") or ""), "feed": H.unescape(a["xmlUrl"]), "site": H.unescape(a.get("htmlUrl") or "")})
    return out


def day(s):
    s = (s or "").strip()
    if m := re.match(r"(\d{4})-(\d{2})-(\d{2})", s):
        return m.group(0)
    if m := re.search(r"(\d{1,2}) (\w{3})\w* (\d{4})", s):
        return f"{m.group(3)}-{MONTHS.get(m.group(2).lower(), 1):02d}-{int(m.group(1)):02d}"
    return None


def items(f):
    x = fetch(f["feed"], as_json=False, ttl_hours=24, timeout=15) or ""
    out = []
    for it in re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", x, flags=re.S | re.I):
        g = lambda tag: (re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", it, flags=re.S | re.I) or [None, ""])[1]
        link = re.sub(r"<!\[CDATA\[|\]\]>", "", g("link")).strip() or (re.search(r'<link[^>]*href="([^"]+)"', it) or [None, ""])[1]
        d = day(g("pubDate") or g("published") or g("updated") or g("dc:date"))
        txt = text_of(re.sub(r"<!\[CDATA\[|\]\]>", "", g("title") + " . " + (g("description") or g("summary") or g("content"))[:3000]))
        if link and d and d >= SINCE:
            out.append({"url": H.unescape(link), "date": d, "title": text_of(re.sub(r"<!\[CDATA\[|\]\]>", "", g("title")))[:160], "text": txt})
    return out


def post(f, it):
    h = fetch(it["url"], as_json=False, ttl_hours=24 * 30, timeout=20) or ""
    t = text_of(h)
    sents = [s[:320] for s in re.split(r"(?<=[.!?])\s+", t) if OPEN.search(s) and 30 < len(s) < 600]
    if not sents:
        return None
    return {"company": f["company"], "topic": it["title"], "year": int(it["date"][:4]), "date": it["date"], "url": it["url"],
            "source": it["url"], "summary": f"{f['company']} engineering blog ({urllib.parse.urlparse(f['site'] or it['url']).netloc}): {it['title']}",
            "sentences": sents[:5]}


def run():
    F = feeds()
    with ThreadPoolExecutor(16) as ex:
        per = list(ex.map(items, F))
    AI = re.compile(r"\b(llms?|ai|genai|gen ai|gpt|language models?|inference|fine-?tun\w*|agents?|agentic|rag|embeddings?|transformers?|copilot|assistant|chatbot)\b", re.I)
    cand = [(f, it) for f, its in zip(F, per) for it in its if OPEN.search(it["text"]) or AI.search(it["title"])]
    with ThreadPoolExecutor(12) as ex:
        rows = [r for r in ex.map(lambda p: post(*p), cand) if r]
    keep, why = judge(rows, key="engblogs_resolve_v1")
    save(RAW / "engblogs.json", {"rows": keep, "dropped": why, "feeds": len(F), "live_feeds": sum(1 for p in per if p),
                                 "posts": sum(map(len, per)), "matched": len(rows)})
    print(f"[engblogs] {len(F)} feeds, {sum(1 for p in per if p)} with posts since {SINCE} ({sum(map(len, per))} posts); "
          f"{len(cand)} about AI, {len(rows)} name an open model; {len(keep)} companies kept")
    return keep


if __name__ == "__main__":
    for r in run():
        print(f"{r['name'][:28]:28} {r['domain']:24} {r['date']} {r['quote'][:80]}")
