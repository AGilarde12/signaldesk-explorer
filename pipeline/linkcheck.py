"""Every link a visible row shows (contact, people, reason, Fit, Intent) is fetched; dead ones are recorded so the page
never sends a reader to a 404 or a login wall. build_scores.py reads data/raw/linkcheck.json and swaps a dead link for a
fallback (a deleted GitHub repo -> its owner's profile) or drops it.

  dead     404 / 410, or the request lands on a login wall (Cloudflare Access, /login, sign-in pages)
  unknown  403 / 429 / 999 / timeouts: bot walls we can't see past; the link is kept
Re-run before a send: python3 pipeline/linkcheck.py
"""
import json
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import RAW, SITE, load, save

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
WALL = re.compile(r"cloudflareaccess\.com|/cdn-cgi/access/|/login\b|/signin\b|/sign-in\b|accounts\.google\.com|/auth/", re.I)


def check(u):
    try:
        req = urllib.request.Request(u, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
        with urllib.request.urlopen(req, timeout=15) as r:
            final = r.geturl()
            return u, {"status": r.status, "final": final, "state": "dead" if WALL.search(final) and not WALL.search(u) else "ok"}
    except urllib.error.HTTPError as e:
        return u, {"status": e.code, "state": "dead" if e.code in (404, 410) else "unknown"}
    except Exception as e:
        return u, {"status": None, "state": "unknown", "error": type(e).__name__}


def urls(rows):
    out = set()
    for r in rows:
        if r.get("lane") == "am" or r.get("listed_customer"):
            continue
        for u in [(r.get("contact") or {}).get("url"), r.get("reason_url")] + [p.get("url") for k in ("people", "intent_parts", "fit_parts") for p in r.get(k) or []]:
            if u and u.startswith("http"):
                out.add(u)
    return sorted(out)


def run():
    U = urls(load(SITE / "scores.json")["rows"])
    with ThreadPoolExecutor(16) as ex:
        res = dict(ex.map(check, U))
    retry = [u for u, v in res.items() if v["state"] == "unknown" and v.get("error")]  # connection errors: often a site rate-limiting 16 at once
    with ThreadPoolExecutor(3) as ex:
        res.update(dict(ex.map(check, retry)))
    save(RAW / "linkcheck.json", {"checked": str(date.today()), "links": res})
    dead = [u for u, v in res.items() if v["state"] == "dead"]
    print(f"[links] {len(U)} checked; {len(dead)} dead; {sum(v['state'] == 'unknown' for v in res.values())} behind bot walls (kept)")
    for u in dead[:40]:
        print("  dead", res[u]["status"], u)


if __name__ == "__main__":
    run()
