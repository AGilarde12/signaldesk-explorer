"""OpenRouter trends: each app page carries 30 days of daily tokens per model. That turns a snapshot into a why-now:
  surge   last 7 days vs the 7 before, total tokens up >= 50%
  switch  a model that was < 5% of the app's tokens in the prior 14 days and >= 15% in the last 7 (they just moved to it)
  drop    a model that was >= 15% and fell under 5% (they just left it: the incumbent model or provider lost them)
Also keeps a dated copy of every run under data/raw/or_hist/ so week-over-week history accumulates from here on.
Output: data/raw/or_trends.json keyed by account domain.
"""
import json
import re
from datetime import date

from common import RAW, SITE, fetch, load, save


def daily(slug):
    s = (fetch(f"https://openrouter.ai/apps/{slug}", as_json=False, ttl_hours=24) or "").replace('\\"', '"')
    m = re.search(r'"daily":(\[\{"x":.*?\}\}\])', s)
    if not m:
        return []
    try:
        return json.loads(m.group(1))
    except ValueError:
        return []


def window(rows, a, b):
    tot, by = 0, {}
    for r in rows[a:b]:
        for k, v in (r.get("ys") or {}).items():
            by[k] = by.get(k, 0) + v
            tot += v
    return tot, by


def run():
    d = load(SITE / "data.json")
    out, hist = {}, {}
    for a in d["accounts"]:
        o = a.get("openrouter") or {}
        slug = (o.get("source_url") or "").rstrip("/").split("/apps/")[-1] if "/apps/" in (o.get("source_url") or "") else None
        if not slug or not a.get("domain"):
            continue
        rows = sorted(daily(slug), key=lambda r: r["x"])
        if len(rows) < 21:
            continue
        hist[a["domain"]] = rows
        t7, b7 = window(rows, -7, None)
        t14, b14 = window(rows, -21, -7)
        p7 = t14 / 2 if t14 else 0
        share = lambda by, t: {k: v / t for k, v in by.items() if t and k != "Others"}
        s_now, s_before = share(b7, t7), share(b14, t14)
        switch = sorted([k for k, v in s_now.items() if v >= .15 and s_before.get(k, 0) < .05], key=lambda k: -s_now[k])
        drop = sorted([k for k, v in s_before.items() if v >= .15 and s_now.get(k, 0) < .05], key=lambda k: -s_before[k])
        growth = (t7 - p7) / p7 if p7 else None
        out[a["domain"]] = {"slug": slug, "last_day": rows[-1]["x"][:10], "tokens_7d": t7, "growth_7d": round(growth, 2) if growth is not None else None,
                            "switch_to": [{"model": k, "share_7d": round(s_now[k], 3), "share_before": round(s_before.get(k, 0), 3)} for k in switch[:3]],
                            "dropped": [{"model": k, "share_before": round(s_before[k], 3), "share_7d": round(s_now.get(k, 0), 3)} for k in drop[:3]],
                            "source_url": f"https://openrouter.ai/apps/{slug}"}
    save(RAW / "or_trends.json", out)
    (RAW / "or_hist").mkdir(exist_ok=True)
    save(RAW / "or_hist" / f"{date.today().isoformat()}.json", hist, compact=True)
    n = lambda f: sum(1 for v in out.values() if f(v))
    print(f"[or_trends] {len(out)} apps with 30-day series: {n(lambda v: (v['growth_7d'] or 0) >= .5)} surging, "
          f"{n(lambda v: v['switch_to'])} switched models, {n(lambda v: v['dropped'])} dropped a model")
    return out


if __name__ == "__main__":
    run()
