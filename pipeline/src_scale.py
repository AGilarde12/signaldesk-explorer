"""Scale finder: the one Fit input most accounts can't answer. OpenRouter measures scale only for apps listed there; for
everyone else scale stays unknown, which is why 30 accounts sit at Fit 65 (right type of buyer, size unproven).

Agent: Sonnet + web looks for a figure the company itself published about its own AI usage: tokens processed, model or API
requests, AI tasks/messages generated, with a period and a date.
Code then decides everything that scores:
  - fetches the page and requires the quote on it (same 6-word check as enrichment),
  - requires the number in the quote, rejects money, funding, users, downloads, training tokens and plan allowances,
  - requires a per-period rate (cumulative totals are context) published in the last 24 months,
  - converts to tokens a month: tokens as stated; requests or AI tasks x a conservative floor from config (default 500
    tokens each), so a request figure can only under-state scale,
  - maps to the same bands as OpenRouter (10B / 100B / 500B tokens a month).
Output: data/raw/scale.json keyed by domain. Targets only accounts where the answer changes the outcome (scale unknown and
Fit + max scale reaches the cut), highest Fit first.
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import llm
from common import RAW, SITE, load, money_url, save
from src_enrich import quote_on_page, page_text

V = "scale_v1"
PER_MONTH = {"day": 30, "week": 30 / 7, "month": 1, "year": 1 / 12}
NOT_SCALE = re.compile(r"\$|€|£|fund|raise|valuation|revenue|\barr\b|users?\b(?! (requests|queries|messages))|download|install|star|"
                       r"\btrain(ing|ed)?\b|fine-?tun|allowance|per seat|free tier|up to|limit", re.I)


def one(a, cfg, max_age_days=None):
    prompt = f"""Company: {a['name']} ({a['domain']}). {(a.get('description') or '')[:200]}
Find a number that {a['name']} itself published (blog, docs, press release, earnings call, conference talk, engineering post)
measuring how much AI model inference ITS OWN PRODUCT runs: tokens processed, LLM/model/API requests, AI queries,
AI-generated messages, summaries or agent tasks, per day, week, month or year.
NOT acceptable: funding, revenue, number of users/customers, downloads, GitHub stars, tokens used to TRAIN a model,
a plan's allowance or rate limit, a forecast, or a third party's estimate.
Open the page and copy the sentence with the number verbatim.
Return JSON only:
{{"found": true|false, "url": "...", "quote": "8-40 words copied exactly, containing the number",
  "quantity": <number as stated, e.g. 2000000000>, "unit": "tokens|requests|ai_tasks",
  "period": "day|week|month|year|cumulative", "published": "YYYY-MM", "what": "what is being counted, 10 words"}}
If you find nothing that meets this bar, return {{"found": false}}."""
    r = llm.ask(f"{V}_{a['domain'].replace('/', '_')}", prompt, timeout=600, max_age_days=max_age_days) or {}
    return a["domain"], check(r, cfg)


def quote_rendered(q, url):
    """Same 6-word check against the page after JavaScript runs (headless Chrome): many product pages are client-rendered."""
    import subprocess
    if not re.match(r"^https?://", url or ""):
        return False
    try:
        dom = subprocess.run(["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "--headless=new", "--disable-gpu",
                              "--virtual-time-budget=8000", "--dump-dom", url], capture_output=True, text=True, timeout=60).stdout
    except Exception:
        return False
    text = " ".join(re.findall(r"[a-z0-9]+", re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", dom)).lower()))
    words = re.findall(r"[a-z0-9]+", q.lower())
    n = min(6, len(words))
    return len(words) >= 4 and any(" ".join(words[i:i + n]) in text for i in range(len(words) - n + 1))


def check(r, cfg):
    """Code decides. Returns the record with checked=True only if every rule passes; otherwise why it failed."""
    if not isinstance(r, dict) or not r.get("found"):
        return {"found": False}
    q, url = (r.get("quote") or "").strip(), r.get("url") or ""
    rec = {k: r.get(k) for k in ("url", "quote", "quantity", "unit", "period", "published", "what")} | {"found": True}
    fail = lambda why: rec | {"checked": False, "why": why}
    try:
        qty = float(r.get("quantity"))
    except (TypeError, ValueError):
        return fail("no number")
    if r.get("unit") not in ("tokens", "requests", "ai_tasks"):
        return fail("unit is not inference volume")
    if money_url(url) or re.search(r"series-[a-f]\b|funding|raises?-|fundrais", url, re.I):
        return fail("source is a funding announcement")
    if r.get("period") not in PER_MONTH:
        return fail("cumulative or no period: context, not a rate")
    if NOT_SCALE.search(q + " " + (r.get("what") or "")):
        return fail("money, users, training or an allowance, not usage")
    if not re.search(r"\d", q):
        return fail("the quote has no number")
    try:
        y, m = map(int, (r.get("published") or "")[:7].split("-"))
        age = (date.today().year - y) * 12 + date.today().month - m
    except ValueError:
        return fail("no publication date")
    if age > 24 or age < 0:
        return fail("older than 24 months")
    if money_url(url):
        return fail("source is a funding or revenue page")
    if not quote_on_page(q, url) and not quote_rendered(q, url):
        return fail("quote not on the page")
    lead = re.findall(r"\d[\d,.]*", q)
    if not lead:
        return fail("number not in the quote")
    per_req = cfg.get("tokens_per_request_floor", 500)
    tok = qty * PER_MONTH[r["period"]] * (1 if r["unit"] == "tokens" else per_req)
    return rec | {"checked": True, "tokens_month": tok, "age_months": age, "tokens_per_request": None if r["unit"] == "tokens" else per_req}


def targets(app, cut):
    mx = app["scoring"]["fit"]["scale"]["points"][-1]
    nb = (load("not_buyers.json", {}) or {}).get("accounts", {})  # reviewed sellers / channels / nonprofits: not a buyer's scale
    out = [a for a in app["accounts"] if a.get("domain") and a["domain"] not in nb and not a.get("existing_customer") and a["inputs"]["scale"]["state"] == "unknown"
           and a["fit"] < cut <= a["fit"] + mx]
    return sorted(out, key=lambda a: -a["fit"])


def run(limit=None):
    app = load(SITE / "app.json")
    cfg = app["scoring"]["fit"]["scale"]
    T = targets(app, app["scoring"]["fit_cut"])
    T = T[:limit] if limit else T
    prev = load(RAW / "scale.json", {}) or {}
    with ThreadPoolExecutor(6) as ex:
        for dom, res in ex.map(lambda a: one(a, cfg), T):
            prev[dom] = res
            save(RAW / "scale.json", prev)
    f = [v for v in prev.values() if v.get("found")]
    print(f"[scale] {len(T)} asked; {len(f)} found a figure; {sum(1 for v in f if v.get('checked'))} passed every code check")


def rebuild():
    """Re-run the code checks on every cached agent answer (after a rule change), without asking the agent again."""
    import glob
    import os
    cfg = load("scoring.json")["fit"]["scale"]
    out = {}
    for fn in glob.glob(str(RAW / "llm" / f"{V}_*.json")):
        out[os.path.basename(fn)[len(V) + 1:-5]] = check(json.loads(open(fn).read() or "{}"), cfg)
    save(RAW / "scale.json", out)
    print(f"[scale] rebuilt: {sum(1 for v in out.values() if v.get('checked'))} of {len(out)} pass")


if __name__ == "__main__":
    if sys.argv[1:] == ["--rebuild"]:
        rebuild()
        sys.exit()
    run(int(sys.argv[1]) if len(sys.argv) > 1 else None)
