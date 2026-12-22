"""Evidently AI's 'ML and LLM system design' database: ~800 write-ups in which companies describe their own ML and LLM
systems, each row linking the company's own post (https://www.evidentlyai.com/ml-system-design). The table is an Airtable
embed; the public share view is read through the same request the embed page makes and saved to
data/raw/evidently_table.json (re-used if the request fails). Rows from 2024 on tagged LLM, agents, RAG or NLP are kept;
each linked post is fetched and its sentences naming an open model or serving engine go to the same judge as the ZenML
source (src_zenml.judge): the agent picks the sentence showing the company itself runs one, code checks it is on the page.

  python3 pipeline/src_evidently.py   # writes data/raw/evidently.json
"""
import json
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import RAW, fetch, load, save
from src_zenml import OPEN, judge, text_of

EMBED = "https://airtable.com/embed/shrZeywfF21lfSjci"
TECH = {"Generative AI & LLM", "AI agents", "RAG", "NLP"}


def table():
    try:
        h = fetch(EMBED, as_json=False, ttl_hours=24 * 7) or ""
        u = re.search(r'urlWithParams:\s*"([^"]+)"', h).group(1).encode().decode("unicode_escape")
        app = re.search(r"app[A-Za-z0-9]{14}", h).group(0)
        req = urllib.request.Request("https://airtable.com" + u, headers={"User-Agent": "Mozilla/5.0", "x-airtable-application-id": app,
                                                                          "x-time-zone": "UTC", "x-user-locale": "en", "X-Requested-With": "XMLHttpRequest"})
        t = json.loads(urllib.request.urlopen(req, timeout=60).read())["data"]["table"]
        ch = {k: v["name"] for c in t["columns"] for k, v in ((c.get("typeOptions") or {}).get("choices") or {}).items()}
        cols = {c["id"]: c["name"] for c in t["columns"]}
        dec = lambda v: [ch.get(x, x) for x in v] if isinstance(v, list) else ch.get(v, v) if isinstance(v, str) else v
        rows = [{cols[k]: dec(v) for k, v in r["cellValuesByColumnId"].items()} for r in t["rows"]]
        save(RAW / "evidently_table.json", rows)
        return rows
    except Exception as e:
        print(f"[evidently] table request failed ({e}); using the saved copy")
        return load(RAW / "evidently_table.json", []) or []


def one(r):
    u = r.get("Link") or ""
    if not u.startswith("http") or re.search(r"youtube\.com|youtu\.be|vimeo\.com", u):
        return None
    t = text_of(fetch(u, as_json=False, ttl_hours=24 * 30, timeout=20) or "")
    sents = [s[:320] for s in re.split(r"(?<=[.!?])\s+", t) if OPEN.search(s) and 30 < len(s) < 600]
    if not sents:
        return None
    return {"company": r["Company"][:80], "topic": r.get("Title") or "", "year": r.get("Year"), "url": u, "source": u,
            "summary": f"{r['Company']}: {r.get('Title', '')[:140]} ({r.get('Short Description (< 5 words)', '')})", "sentences": sents[:5]}


def run():
    T = table()
    cand = [r for r in T if r.get("Company") and (r.get("Year") or 0) >= 2024 and r.get("Technology") in TECH]
    with ThreadPoolExecutor(12) as ex:
        rows = [x for x in ex.map(one, cand) if x]
    keep, why = judge(rows, key="evidently_resolve_v1")
    save(RAW / "evidently.json", {"rows": keep, "dropped": why, "table": len(T), "candidates": len(cand), "matched": len(rows)})
    print(f"[evidently] {len(T)} rows; {len(cand)} LLM write-ups since 2024; {len(rows)} name an open model; {len(keep)} companies kept")
    return keep


if __name__ == "__main__":
    for r in run():
        print(f"{r['name'][:28]:28} {r['domain']:24} {r['quote'][:80]}")
