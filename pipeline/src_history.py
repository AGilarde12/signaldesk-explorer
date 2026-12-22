"""Twelve months of dated history per account, for the panel's timeline. Context only: none of it moves the score
(Intent keeps its own 90-day sources in src_events.py and decays them).

Reuses the event readers with a 365-day window (Hugging Face uploads on open models, AI blog posts, AI roles,
Show / Launch HN, AI repos on its GitHub org) and adds:
  yc_launch     the day it launched on Y Combinator, and its batch
  hn_story      any Hacker News story linking its own site with real attention (25+ points)
  launch_post   blog / changelog posts that announce a product launch ("Introducing", "now available", "GA")
Output: data/raw/history.json keyed by domain: [{"sid", "date", "text", "url"}], newest first.
"""
import html
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import src_events as E
from common import RAW, SITE, fetch, load, save

E.SINCE = E.TODAY - timedelta(days=365)
LAUNCH = re.compile(r"\bintroduc|\blaunch|now (available|live|in beta|generally available)|general availability|\bGA\b|announc|\bv\d+(\.\d+)?\b|\bnew:", re.I)
MONEY = re.compile(r"rais|funding|series [a-e]\b|seed round|valuation|\$\d|acquir", re.I)


def yc_launch(dom, yc):
    c = yc.get(dom)
    if not c or not c.get("launched_at"):
        return []
    d = datetime.fromtimestamp(c["launched_at"], timezone.utc).date().isoformat()
    return [{"sid": "yc_launch", "date": d, "url": c["url"], "text": f"Launched on Y Combinator ({c.get('batch')})"}]


def hn_story(dom):
    ts = int(datetime(E.SINCE.year, E.SINCE.month, E.SINCE.day, tzinfo=timezone.utc).timestamp())
    r = fetch(f"https://hn.algolia.com/api/v1/search?query={urllib.parse.quote(dom)}&tags=story&restrictSearchableAttributes=url"
              f"&numericFilters=created_at_i>{ts},points>=25&hitsPerPage=30", ttl_hours=72) or {}
    out = []
    for h in r.get("hits") or []:
        host = urllib.parse.urlparse(h.get("url") or "").netloc.lower().removeprefix("www.")
        if host == dom and not MONEY.search(h.get("title") or ""):
            out.append({"sid": "hn_story", "date": h["created_at"][:10], "url": f"https://news.ycombinator.com/item?id={h['objectID']}",
                        "text": f"On Hacker News: “{h['title'][:100]}” ({h.get('points') or 0} points)"})
    return sorted(out, key=lambda e: -int(re.search(r"\((\d+) points", e["text"]).group(1)))[:3]


def launch_post(dom):
    for path in E.FEEDS:
        body = fetch(f"https://{dom}{path}", as_json=False, ttl_hours=72, timeout=10) or ""
        if "<item" not in body and "<entry" not in body:
            continue
        out = []
        for it in re.findall(r"(?is)<(?:item|entry)\b.*?</(?:item|entry)>", body)[:60]:
            g = lambda tag: html.unescape(re.sub(r"<!\[CDATA\[|\]\]>|<[^>]+>", " ", (re.search(rf"(?is)<{tag}\b[^>]*>(.*?)</{tag}>", it) or [None, ""])[1])).strip()
            title = " ".join(g("title").split())
            d = E.iso(g("pubDate") or g("published") or g("updated") or g("dc:date"))
            link = g("link") or (re.search(r'<link[^>]+href="([^"]+)"', it) or [None, ""])[1]
            if E.recent(d) and title and LAUNCH.search(title) and not MONEY.search(title):
                out.append({"sid": "launch_post", "date": d, "url": link or f"https://{dom}{path}", "text": f"Shipped: “{title[:110]}”"})
        return sorted(out, key=lambda e: e["date"], reverse=True)[:4]
    return []


def one(a, hf, jobs, yc):
    dom = a["domain"]
    ev = []
    jobs_for = jobs.get(dom) or {}
    calls = [(yc_launch, (dom, yc)), (hn_story, (dom,)), (launch_post, (dom,)), (E.blog_ai_post, (dom,)), (E.hn_launch, (dom,)),
             (E.new_ai_role, (dom, jobs_for))]
    if (hf.get(dom) or {}).get("org"):
        calls.append((E.hf_upload, (dom, hf[dom]["org"])))
    for f, args in calls:
        try:
            ev += f(*args)
        except Exception as e:  # one bad source never stops the run
            print(f"  {f.__name__} {dom}: {e}")
    try:
        org = E.gh_org(a)
        if org:
            ev += E.gh_repo_activity(dom, org)
    except Exception as e:
        print(f"  github {dom}: {e}")
    seen, out = set(), []
    for e in sorted(ev, key=lambda e: e["date"], reverse=True):
        if e["url"] not in seen and e["date"] <= E.TODAY.isoformat():
            seen.add(e["url"])
            out.append(e)
    return dom, out[:12]


def run():
    app = load(SITE / "app.json")
    hf, jobs = load(RAW / "hf.json", {}) or {}, load(RAW / "jobs.json", {}) or {}
    from src_yc import domain_of
    yc = {}
    for c in fetch("https://yc-oss.github.io/api/companies/all.json", ttl_hours=168) or []:
        d = domain_of(c.get("website") or "") if c.get("website") else None
        if d:
            yc[d] = c
    accts = [a for a in app["accounts"] if a.get("domain")]
    with ThreadPoolExecutor(4) as ex:
        out = {d: e for d, e in ex.map(lambda a: one(a, hf, jobs, yc), accts) if e}
    save(RAW / "history.json", out)
    from collections import Counter
    c = Counter(e["sid"] for v in out.values() for e in v)
    print(f"[history] {len(accts)} accounts; {len(out)} with dated history: {dict(c)}")


if __name__ == "__main__":
    run()
