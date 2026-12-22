"""Time series per account, for the side panel. Free public sources, cached, matched by domain. No LLM.

  tranco   daily global web rank, last 30 days (tranco-list.eu API): audience trend
  hn       Hacker News stories linking the company's own site, per month, last 12 months (Algolia): attention trend
  roles    open roles by the week they were posted, all vs AI / ML (Ashby / Lever posting dates): hiring trend
  commits  weekly commits over 52 weeks across the GitHub org's most recently pushed repos (GitHub stats API): build activity

Output: data/raw/series.json keyed by domain.
"""
import re
import time
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from common import RAW, SITE, fetch, load, save
from src_events import ROLE, NOT_ROLE, gh, gh_org

TODAY = date(2026, 11, 9)
AIROLE = re.compile(r"machine learning|\bml\b|\bai\b|llm|inference|model|research engineer|applied scien|gpu|data scien", re.I)


def tranco(dom):
    r = fetch(f"https://tranco-list.eu/api/ranks/domain/{dom}", ttl_hours=72) or {}
    pts = sorted((x["date"], x["rank"]) for x in r.get("ranks") or [])
    return pts if len(pts) >= 7 else None


def hn(dom):
    start = TODAY.replace(day=1) - timedelta(days=335)
    ts = int(datetime(start.year, start.month, 1, tzinfo=timezone.utc).timestamp())
    r = fetch(f"https://hn.algolia.com/api/v1/search_by_date?query={urllib.parse.quote(dom)}&tags=story&restrictSearchableAttributes=url"
              f"&numericFilters=created_at_i>{ts}&hitsPerPage=1000", ttl_hours=72) or {}
    c = Counter()
    for h in r.get("hits") or []:
        host = urllib.parse.urlparse(h.get("url") or "").netloc.lower().removeprefix("www.")
        if host == dom or host.endswith("." + dom):
            c[h["created_at"][:7]] += 1
    months, d = [], date(start.year, start.month, 1)
    while d <= TODAY:
        months.append(d.strftime("%Y-%m"))
        d = (d + timedelta(days=32)).replace(day=1)
    return [(m, c[m]) for m in months] if sum(c.values()) >= 3 else None


def roles(dom, j):
    rows = []
    if j.get("ats") == "ashby":
        d = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{j['slug']}", ttl_hours=72) or {}
        rows = [(x.get("title") or "", (x.get("publishedAt") or "")[:10]) for x in d.get("jobs") or []]
    elif j.get("ats") == "lever":
        d = fetch(f"https://api.lever.co/v0/postings/{j['slug']}?mode=json", ttl_hours=72) or []
        rows = [(x.get("text") or "", datetime.fromtimestamp(x["createdAt"] / 1000, timezone.utc).date().isoformat()) for x in d if x.get("createdAt")]
    start = TODAY - timedelta(weeks=26)
    start -= timedelta(days=start.weekday())
    weeks = [(start + timedelta(weeks=i)).isoformat() for i in range(27)]
    allc, aic = Counter(), Counter()
    for t, d in rows:
        if not d or d < weeks[0]:
            continue
        dd = date.fromisoformat(d)
        wk = (dd - timedelta(days=dd.weekday())).isoformat()
        allc[wk] += 1
        if AIROLE.search(t):
            aic[wk] += 1
    return [(w, allc[w], aic[w]) for w in weeks] if sum(allc.values()) >= 3 else None


def commits(a):
    org = gh_org(a)
    if not org:
        return None
    repos = [r for r in gh(f"orgs/{org}/repos?sort=pushed&per_page=10") or [] if not r.get("fork") and not r.get("archived")][:5]
    tot, names = Counter(), []
    for r in repos:
        for _ in range(3):  # GitHub computes stats lazily and answers 202 / empty the first time
            s = gh(f"repos/{org}/{r['name']}/stats/commit_activity")
            if isinstance(s, list) and s:
                break
            time.sleep(2)
        if isinstance(s, list) and s:
            names.append(r["name"])
            for w in s:
                tot[datetime.fromtimestamp(w["week"], timezone.utc).date().isoformat()] += w["total"]
    if not tot or sum(tot.values()) < 10:
        return None
    return {"org": org, "repos": names, "weeks": sorted(tot.items())}


def one(a, jobs):
    dom, out = a["domain"], {}
    for k, f in (("tranco", lambda: tranco(dom)), ("hn", lambda: hn(dom)), ("roles", lambda: roles(dom, jobs.get(dom) or {})), ("commits", lambda: commits(a))):
        try:
            v = f()
        except Exception as e:
            print(f"  {k} {dom}: {e}")
            v = None
        if v:
            out[k] = v
    return dom, out


def run():
    app = load(SITE / "app.json")
    jobs = load(RAW / "jobs.json", {}) or {}
    accts = [a for a in app["accounts"] if a.get("domain")]
    with ThreadPoolExecutor(4) as ex:
        out = {d: s for d, s in ex.map(lambda a: one(a, jobs), accts) if s}
    save(RAW / "series.json", out)
    c = Counter(k for s in out.values() for k in s)
    print(f"[series] {len(accts)} accounts; {len(out)} with at least one series: {dict(c)}")


if __name__ == "__main__":
    run()
