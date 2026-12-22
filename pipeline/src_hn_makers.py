"""Who made it: the Hacker News account that posted "Show HN" / "Launch HN" for the company's own site.
For small apps with no team page, no YC listing and no GitHub org, the maker posting their own launch is the most direct
public tie there is, and the thread shows what they said about how it's built.

Code decides: the story's URL is on the account's own domain (or a subdomain), the title starts with Show HN or Launch HN,
it was posted in the last 24 months. Name: the HN profile's "about" when it states one, else the HN handle.
Output: data/raw/hn_makers.json keyed by account key: [{handle, name, title, url, item, date, points, comments}].
"""
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

from common import RAW, SITE, fetch, load, save


def host_ok(u, dom):
    h = (urllib.parse.urlparse(u or "").hostname or "").lower().removeprefix("www.")
    return bool(dom) and (h == dom or h.endswith("." + dom))


def about_name(handle):
    u = fetch(f"https://hn.algolia.com/api/v1/users/{handle}", ttl_hours=168) or {}
    m = re.search(r"(?:i'?m|i am|name:?)\s+([A-Z][a-z]+ [A-Z][a-zA-Z'-]+)", re.sub(r"<[^>]+>", " ", u.get("about") or ""))
    return m.group(1) if m else None


def one(a):
    dom = (a.get("domain") or "").lower().removeprefix("www.")
    if not dom or dom.startswith("name:"):
        return []
    since = int((datetime.now(timezone.utc) - timedelta(days=730)).timestamp())
    q = urllib.parse.quote(dom.split(".")[0] if len(dom.split(".")[0]) >= 4 else dom)
    out = {}
    for tag in ("show_hn", "launch_hn"):
        r = fetch(f"https://hn.algolia.com/api/v1/search?query={q}&tags={tag}&numericFilters=created_at_i>{since}&hitsPerPage=30", ttl_hours=72) or {}
        for h in r.get("hits") or []:
            if not host_ok(h.get("url"), dom) or not re.match(r"(show|launch) hn", h.get("title") or "", re.I):
                continue
            who = h["author"]
            if who in out:
                continue
            out[who] = {"handle": who, "name": about_name(who), "title": h["title"][:140], "url": h["url"],
                        "item": f"https://news.ycombinator.com/item?id={h['objectID']}", "date": h["created_at"][:10],
                        "points": h.get("points") or 0, "comments": h.get("num_comments") or 0, "launch": tag == "launch_hn"}
        time.sleep(0.2)
    return sorted(out.values(), key=lambda x: (-x["launch"], -x["points"]))[:2]


def run(keys=None):
    app = load(SITE / "app.json")
    acc = [a for a in app["accounts"] if (keys is None or a["key"] in keys) and a.get("priority") is not None]
    prev = load(RAW / "hn_makers.json", {}) or {}
    for a in acc:
        r = one(a)
        if r:
            prev[a["key"]] = r
    save(RAW / "hn_makers.json", prev)
    print(f"[hn-makers] {len(acc)} accounts; {sum(1 for a in acc if prev.get(a['key']))} with a maker who posted their own launch")


if __name__ == "__main__":
    run(set(open(sys.argv[1]).read().split()) if len(sys.argv) > 1 else None)
