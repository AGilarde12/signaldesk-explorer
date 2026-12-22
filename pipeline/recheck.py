"""Scheduled re-checks, one account at a time on its own clock (the batch re-scores everything nightly but never re-reads
a source). Two schedules, kept in data/raw/recheck.json:
  quotes  every 30 days: each quoted Fit fact's page is fetched again (plain, then rendered in headless Chrome) and the
          quote must still be there. A fact whose quote is gone is withheld from the score (stale) until a later check
          finds it again; a failed check is retried in 7 days.
  scale   every 14 days: accounts whose scale is unknown and would decide the cut are asked again (src_scale agent,
          cache older than 14 days is refreshed). Code checks the answer exactly as on the first pass.
Production: run daily from cron or a scheduled job, then rescore:
  0 6 * * *  cd /path/to/POC_Fireworks && python3 pipeline/recheck.py && python3 pipeline/run_all.py --rescore
  python3 pipeline/recheck.py [--limit N] [--no-scale]
"""
import argparse
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import src_scale
from common import RAW, SITE, load, save
from src_enrich import quote_on_page

QUOTE_DAYS, SCALE_DAYS, RETRY_DAYS = 30, 14, 7
KEY = {"Runs a workload Fireworks wins": "ai_product", "Pays for inference": "pays_inference", "Runs open models": "open_models", "Workload scale": "scale"}


def due(x, today):
    return not x or x.get("next", "") <= today.isoformat()


def check_quotes(r):
    out = []
    for p in r["fit_parts"]:
        m = re.search(r"“(.+?)”", p.get("why") or "")
        if p["state"] in ("yes", "pending") and m and p.get("url"):
            q = m.group(1).rstrip(".…")
            ok = quote_on_page(q, p["url"]) or src_scale.quote_rendered(q, p["url"])
            out.append((KEY[p["name"]], ok))
    return r["domain"], out


def run(limit=None, scale=True):
    today = date.today()
    s = load(SITE / "scores.json")
    app = load(SITE / "app.json")
    rc = load(RAW / "recheck.json", {}) or {}
    rows = [r for r in s["rows"] if r["kind"] == "account" and r.get("domain") and r["fit"] >= 50 and not r.get("listed_customer") and r["lane"] != "am"]
    todo = [r for r in rows if due((rc.get(r["domain"]) or {}).get("quotes"), today)][: limit or None]
    with ThreadPoolExecutor(6) as ex:
        for dom, res in ex.map(check_quotes, todo):
            failed = [k for k, ok in res if not ok]
            rc.setdefault(dom, {})["quotes"] = {"checked": today.isoformat(), "facts": len(res), "stale": failed,
                                                "next": (today + timedelta(days=RETRY_DAYS if failed else QUOTE_DAYS)).isoformat()}
            save(RAW / "recheck.json", rc)
    asked = 0
    if scale:
        cfg = app["scoring"]["fit"]["scale"]
        T = [a for a in src_scale.targets(app, app["scoring"]["fit_cut"]) if a["fit"] >= 65 and due((rc.get(a["domain"]) or {}).get("scale"), today)]
        T = T[: limit or None]
        prev = load(RAW / "scale.json", {}) or {}
        with ThreadPoolExecutor(6) as ex:
            for dom, res in ex.map(lambda a: src_scale.one(a, cfg, max_age_days=SCALE_DAYS), T):
                prev[dom] = res
                rc.setdefault(dom, {})["scale"] = {"checked": today.isoformat(), "found": bool(res.get("checked")),
                                                   "next": (today + timedelta(days=SCALE_DAYS)).isoformat()}
                save(RAW / "scale.json", prev)
                save(RAW / "recheck.json", rc)
        asked = len(T)
    stale = sum(len((v.get("quotes") or {}).get("stale") or []) for v in rc.values())
    print(f"[recheck] quotes re-read for {len(todo)} accounts; {stale} facts stale; scale re-asked for {asked}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int)
    ap.add_argument("--no-scale", action="store_true")
    a = ap.parse_args()
    run(a.limit, not a.no_scale)
