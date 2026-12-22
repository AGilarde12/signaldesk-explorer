"""Dated account events from free public sources. No LLM: each event is a dated record with a URL, matched by domain.
Intent v2 counts only things an account did, with a date, so more event sources are how Intent gets real coverage.

  hf_upload     Hugging Face: a model the company's org published in the last 90 days that is built on an open base model
  blog_ai_post  The company's own blog / changelog feed: a post in the last 90 days about inference, fine-tuning or open models
  new_ai_role   Its ATS board (Ashby / Greenhouse / Lever): an inference / ML-infra role first posted in the last 90 days
  hn_launch     Hacker News: a Show HN / Launch HN by the company (links its own domain) in the last 90 days

Output: data/raw/events.json keyed by domain: [{"sid", "date", "text", "url"}].
"""
import html
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from common import RAW, SITE, fetch, load, save

TODAY = date(2026, 11, 9)
SINCE = TODAY - timedelta(days=90)
OPEN = r"llama|qwen|deepseek|mistral|mixtral|gemma|glm-?\d|kimi|gpt-oss|phi-?\d|whisper|nemotron|minimax|olmo|smollm"
INFRA = r"inference|fine-?tun|model serving|self-?host(ed)? (llm|model)|open[- ]weight|open[- ]source (llm|model)|vllm|sglang|tensorrt|tok/s|tokens per second|distill|post-?train|reinforcement learning"
ROLE = re.compile(r"inference|ml (infra|infrastructure|platform|systems)|ai (infra|infrastructure|platform)|model serving|llm|language model|training infra|acceleration|gpu|generative|applied ai|post-?training|fine-?tun", re.I)
NOT_ROLE = re.compile(r"secur|safety|robot|climate|gtm|marketing|recommend|ranking|new grad|intern|3d|sales|recruit|evals?\b|benchmark", re.I)


def iso(s):
    try:
        if re.match(r"\d{4}-\d{2}-\d{2}", s or ""):
            return s[:10]
        return parsedate_to_datetime(s).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return None


def recent(d):
    return bool(d) and SINCE.isoformat() <= d <= TODAY.isoformat()


def hf_upload(dom, org):
    ms = fetch(f"https://huggingface.co/api/models?author={urllib.parse.quote(org)}&sort=createdAt&direction=-1&limit=30&full=true", ttl_hours=72) or []
    out = []
    for m in ms if isinstance(ms, list) else []:
        d = iso(m.get("createdAt"))
        base = next((t.split(":", 2)[-1] for t in m.get("tags") or [] if t.startswith("base_model:")), "")
        if recent(d) and re.search(OPEN, base + " " + m.get("id", ""), re.I):
            out.append({"sid": "hf_upload", "date": d, "url": f"https://huggingface.co/{m['id']}",
                        "text": f"Published {m['id'].split('/')[-1]} on Hugging Face" + (f", built on {base.split('/')[-1]}" if base else "")})
    return out[:3]


FEEDS = ["/blog/rss.xml", "/feed", "/rss", "/rss.xml", "/feed.xml", "/blog/feed", "/blog/rss", "/atom.xml", "/blog/atom.xml", "/index.xml", "/blog/index.xml", "/changelog/rss.xml"]


def blog_ai_post(dom):
    for path in FEEDS:
        body = fetch(f"https://{dom}{path}", as_json=False, ttl_hours=72, timeout=10) or ""
        if "<item" not in body and "<entry" not in body:
            continue
        out = []
        for it in re.findall(r"(?is)<(?:item|entry)\b.*?</(?:item|entry)>", body)[:40]:
            g = lambda tag: html.unescape(re.sub(r"<!\[CDATA\[|\]\]>|<[^>]+>", " ", (re.search(rf"(?is)<{tag}\b[^>]*>(.*?)</{tag}>", it) or [None, ""])[1])).strip()
            title = " ".join(g("title").split())
            d = iso(g("pubDate") or g("published") or g("updated") or g("dc:date"))
            link = g("link") or (re.search(r'<link[^>]+href="([^"]+)"', it) or [None, ""])[1]
            text = title + " " + g("description")[:400] + " " + g("summary")[:400]
            if recent(d) and title and (re.search(OPEN, title, re.I) or re.search(INFRA, title, re.I)):
                out.append({"sid": "blog_ai_post", "date": d, "url": link or f"https://{dom}{path}", "text": f"Blog post: “{title[:110]}”"})
        return sorted(out, key=lambda e: e["date"], reverse=True)[:3]
    return []


def new_ai_role(dom, j):
    ats, slug, out = j.get("ats"), j.get("slug"), []
    if ats == "ashby":
        d = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", ttl_hours=72) or {}
        rows = [(x.get("title"), iso(x.get("publishedAt")), x.get("jobUrl")) for x in d.get("jobs") or []]
    elif ats == "greenhouse":
        d = fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", ttl_hours=72) or {}
        rows = [(x.get("title"), iso(x.get("first_published") or x.get("updated_at")), x.get("absolute_url")) for x in d.get("jobs") or []]
    elif ats == "lever":
        d = fetch(f"https://api.lever.co/v0/postings/{slug}?mode=json", ttl_hours=72) or []
        rows = [(x.get("text"), datetime.fromtimestamp(x["createdAt"] / 1000, timezone.utc).date().isoformat() if x.get("createdAt") else None, x.get("hostedUrl")) for x in d]
    else:
        rows = []
    for t, d, u in rows:
        if t and recent(d) and ROLE.search(t) and not NOT_ROLE.search(t):
            out.append({"sid": "new_ai_role", "date": d, "url": u, "text": f"Posted a new role: {t[:80]}"})
    return sorted(out, key=lambda e: e["date"], reverse=True)[:3]


def hn_launch(dom):
    ts = int(datetime(SINCE.year, SINCE.month, SINCE.day, tzinfo=timezone.utc).timestamp())
    r = fetch(f"https://hn.algolia.com/api/v1/search_by_date?query={urllib.parse.quote(dom)}&tags=story&restrictSearchableAttributes=url&numericFilters=created_at_i>{ts}&hitsPerPage=50", ttl_hours=24) or {}
    out = []
    for h in r.get("hits") or []:
        host = urllib.parse.urlparse(h.get("url") or "").netloc.lower().removeprefix("www.")
        if host == dom and re.match(r"(show|launch) hn", h.get("title") or "", re.I):
            out.append({"sid": "hn_launch", "date": h["created_at"][:10], "url": f"https://news.ycombinator.com/item?id={h['objectID']}", "text": f"{h['title'][:110]} ({h.get('points') or 0} points)"})
    return out[:2]


_LOCK = threading.Lock()


def gh(path):
    import json as _j
    import subprocess
    from common import CACHE
    import hashlib
    f = CACHE / ("gh_" + hashlib.sha1(path.encode()).hexdigest())
    if f.exists():
        return _j.loads(f.read_text() or "null")
    if path.startswith("search/"):
        with _LOCK:  # search API: 30 requests a minute
            time.sleep(2.2)
            p = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    else:
        p = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    if p.returncode != 0:
        return None if "Not Found" in (p.stdout + p.stderr) else None  # never cache a failure: a rate limit would look like "no org"
    out = _j.loads(p.stdout) if p.stdout.strip() else None
    f.write_text(_j.dumps(out))
    return out


def gh_org(a):
    """The company's GitHub org, accepted only if the org's own profile links the account's domain."""
    dom = a["domain"]
    q = urllib.parse.quote(f"{dom} type:org")
    cands = [(gh(f"search/users?q={q}&per_page=5") or {}).get("items") or []]
    stem = re.sub(r"[^a-z0-9]", "", dom.split(".")[0].lower())
    cands.append([{"login": stem}])
    for items in cands:
        for it in items:
            o = gh(f"orgs/{it['login']}")
            if o and dom in (o.get("blog") or "").lower():
                return o["login"]
    return None


def gh_repo_activity(dom, org):
    out = []
    for r in gh(f"orgs/{org}/repos?sort=pushed&per_page=50") or []:
        d = (r.get("created_at") or "")[:10] if recent((r.get("created_at") or "")[:10]) else (r.get("pushed_at") or "")[:10]
        txt = " ".join([r.get("name") or "", r.get("description") or "", " ".join(r.get("topics") or [])])
        if r.get("fork") or r.get("archived") or not recent(d):
            continue
        txt = re.sub(r"(causal|statistical|bayesian|type|variational) inference", "", txt, flags=re.I)
        if re.search(OPEN, txt, re.I) or re.search(INFRA, txt, re.I):
            verb = "Created" if recent((r.get("created_at") or "")[:10]) else "Pushed to"
            out.append({"sid": "gh_repo_activity", "date": d, "url": r["html_url"], "text": f"{verb} {org}/{r['name']} on GitHub: {(r.get('description') or '')[:80]}".rstrip(": ")})
    return sorted(out, key=lambda e: e["date"], reverse=True)[:3]


def one(a, hf, jobs):
    dom = a["domain"]
    ev = []
    for f, args in ((hf_upload, (dom, (hf.get(dom) or {}).get("org"))), (blog_ai_post, (dom,)), (new_ai_role, (dom, jobs.get(dom) or {})), (hn_launch, (dom,))):
        if f is hf_upload and not args[1]:
            continue
        try:
            ev += f(*args)
        except Exception as e:  # one bad feed never stops the run
            print(f"  {f.__name__} {dom}: {e}")
    try:
        org = gh_org(a)
        if org:
            ev += gh_repo_activity(dom, org)
    except Exception as e:
        print(f"  github {dom}: {e}")
    ev.sort(key=lambda e: e["date"], reverse=True)
    return dom, ev


def run():
    app = load(SITE / "app.json")
    hf, jobs = load(RAW / "hf.json", {}) or {}, load(RAW / "jobs.json", {}) or {}
    accts = [a for a in app["accounts"] if a.get("domain")]
    with ThreadPoolExecutor(4) as ex:  # GitHub search allows 30 requests a minute
        out = {d: e for d, e in ex.map(lambda a: one(a, hf, jobs), accts) if e}
    save(RAW / "events.json", out)
    from collections import Counter
    c = Counter(e["sid"] for v in out.values() for e in v)
    print(f"[events] {len(accts)} accounts scanned; {len(out)} with a dated event: {dict(c)}")


if __name__ == "__main__":
    run()
