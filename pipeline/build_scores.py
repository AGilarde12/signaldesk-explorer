"""site/scores.json: every scored lead with the arithmetic behind its score, for the one-page scoring UI.

Score = 0.5 * Fit + 0.3 * Intent + 0.2 * Product   (all 0-100; weights and cut-offs live in config/plays.json)
  Fit     sum of four inputs, each yes / no / unknown with evidence. Unknown earns 0 but is never "no":
          the ceiling (what Fit would be if every unknown came back yes) drives the enrichment queue.
  Intent  each dated signal's weight, halved every 30 days, x2, capped at 100, +15 if hiring for AI infra.
  Product Fireworks usage events (public proxies until first-party events are wired).
This script re-derives each score from its parts and refuses to ship if the parts don't add up to the stored score.
"""
import json
import re
from collections import Counter
from datetime import date, datetime

from pathlib import Path

from common import RAW, SITE, load, save, scrub_money_urls

from route import MONEY, TODAY, intent_age, days_ago as _route_days_ago  # one clock for scoring and for the page that re-derives it
INPUT_NAME = {"ai_product": "Runs a workload Fireworks wins", "pays_inference": "Pays for inference", "open_models": "Runs open models", "scale": "Workload scale"}



META = re.compile(r"\(unread, HTTP \d+\)|not opened, so|the path is weak|current status unverified|per podcast bios", re.I)
LEFT = re.compile(r"reportedly left|no longer (CEO|at|with|works)|former (employee|CEO)|has left", re.I)
SKIP_KEYS = {"id", "url", "domain", "key", "reason_url", "proof_url", "gtm", "run", "series", "usage"}


def _clean(t):
    """Visible text reads as text: entities decoded, tags and markdown markers gone, agent working notes cut."""
    import html as _h
    t = _h.unescape(_h.unescape(t))
    t = re.sub(r"<[^>]{1,200}>", " ", t)
    t = re.sub(r"\*\*|`|\s*\):\*\*|^\s*-\s+", "", t)
    t = re.sub(r"\s*\([^()]*(?:per podcast bios|listed under|according to|FAQ:|per (?:a|the|his|her|its) )[^()]*\)", "", t)
    if META.search(t):
        parts = re.split(r"(?<=[.!?])\s+", t)
        t = " ".join(x for x in parts if not META.search(x))
    return _close_quote(re.sub(r"\s{2,}", " ", t).strip())


ROLE = re.compile(r"found|ceo|cto|coo|cfo|cpo|chief|head|lead|director|\bvp\b|vice|president|engineer|scien|research|manager|"
                  r"partner|staff|member|develop|architect|product|design|officer|owner|principal|advis|maintain|contribut|"
                  r"operat|growth|market|sales|community|devrel|editor|professor|phd|student|investor|analyst|consult|"
                  r"specialist|technical|tech lead|ml|ai\b|infra|platform|data|security|team|creator|builder|author|\bpm\b|fundador|gr[uü]nder|fondat", re.I)


def _title_ok(t):
    """A title that names no role ("Ad astra", "JW. AI wrangler.") reads as junk: the person is shown with no title."""
    t = (t or "").strip()
    return bool(t) and bool(ROLE.search(t)) and not re.match(r"^[A-Z]{1,3}\.\s", t) and "wrangler" not in t.lower()


def _close_quote(t):
    """A quote cut mid-way gets an ellipsis and its closing mark, so it reads as an excerpt, not a typo."""
    if t.count("\u201c") > t.count("\u201d"):
        t = t.rstrip(" .,;:") + "\u2026\u201d"
    return t


def clean_visible(r):
    for c in [r.get("contact") or {}] + list(r.get("people") or []):
        if c.get("title") and not _title_ok(c["title"]):
            c["title"] = None
    r["people"] = [p for p in r.get("people") or [] if not LEFT.search(f"{p.get('title') or ''} {p.get('why') or ''}")]
    def walk(o, k=""):
        if isinstance(o, dict):
            return {kk: (v if kk in SKIP_KEYS else walk(v, kk)) for kk, v in o.items()}
        if isinstance(o, list):
            return [walk(v, k) for v in o]
        return _clean(o) if isinstance(o, str) else o
    r.update(walk({k: v for k, v in r.items() if k not in SKIP_KEYS}))


def reason_of(ip, fp, a, top, dk, W):
    """The single part that adds the most to the score once weighted (Fit 0.5, Intent 0.3, Product 0.2, same normalization
    as the score). Points shown are score points, so the row reads "22 of its 68". Ties go to the part with a source link."""
    k = 1 / (W["fit"] + W["intent"]) if W.get("product_measured") is False else 1
    c = [("fit", p["name"], p["why"], p.get("url"), None, p["points"] * W["fit"] * k) for p in fp
         if p.get("state") == "yes" and p.get("points") and p.get("why") and not MONEY.search(p["why"])]
    c += [("intent", p["name"], p["text"], p.get("url"), p.get("date"), (p.get("points") or 0) * W["intent"] * k) for p in ip
          if p.get("text") and not MONEY.search(p["text"])]
    ev = [e for e in (a.get("product_events") or []) if e.get("url")]
    if a.get("product") and (a.get("product_evidence") or ev):
        txt = ev[0].get("text") if ev else a["product_evidence"][0]
        c.append(("product", "Builds on Fireworks (public)", txt, ev[0]["url"] if ev else None, ev[0].get("date") if ev else None, a["product"] * W["product"] * k))
    if c:
        kind, label, text, url, date, pts = max(c, key=lambda x: (round(x[5], 1), bool(x[3])))
        return {"reason": text, "reason_url": url, "reason_kind": kind, "reason_label": label, "reason_date": date, "reason_points": round(pts)}
    return {"reason": top["text"] if top else (dk["reason"] or ""), "reason_url": top["url"] if top else None,
            "reason_kind": None, "reason_label": None, "reason_date": None, "reason_points": None}

CUT_AT = {90, 110, 120, 140, 240}


def _tidy_q(m):
    """A quote as a reader sees it: no markdown link debris, and no word cut in half at either end."""
    q = re.sub(r"\[([^\]]{1,80})\]\([^)]*\)", r"\1", m.group(1))
    q = re.sub(r"\s+", " ", q).strip()
    if re.match(r"^[a-z]{1,4}[.,;:)]?\s", q) and len(q) > 30:
        q = "…" + q.split(" ", 1)[1].lstrip("-– ")             # starts mid-word ("ce. - Models...") -> start at the next word
    if q and q[-1].isalnum() and len(m.group(1).strip()) in CUT_AT:  # the pipeline sliced quotes at these lengths
        q = q.rsplit(" ", 1)[0].rstrip(",;:-–") + "…"            # cut mid-word ("...OpenAI, Anthropic, Met") -> last whole word
    return "“" + q + "”"


def tidy_quotes(o):
    if isinstance(o, dict):
        return {k: (v if k in ("id", "url", "domain") else tidy_quotes(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [tidy_quotes(v) for v in o]
    if isinstance(o, str) and "“" in o:
        return re.sub(r"“([^”]{4,})”", _tidy_q, o)
    return o


def title(t):
    """A contact's title as a rep would read it: the role only. Agent notes, bios and hedges are evidence, not titles."""
    t = (t or "").split("\n")[0]
    m = re.match(r"^[A-Z][\w.'-]+ (?:is|was|works as) (?:an? |the )?(.+?)(?: at | for |, where|\.|$)", t)
    if m:
        t = m.group(1)                                            # "Caleb is a Solution Engineer at Snowflake, where..." -> the role
    if re.match(r"(hi\b|hello\b|i'm\b|i am\b|no (formal )?title|not stated|unknown)", t, re.I):
        return ""                                                 # a greeting or a note that there is no title is not a title
    t = re.split(r"\s+[•·]\s+|;\s*", t)[0]                       # "ML Research • PhD • Building @x" -> the first part
    t = re.sub(r"\s*\([^)]*\)?", "", t)                      # parentheticals are notes ("per the WP...", "page card lists...")
    t = re.sub(r"^@\S+\s*", "", t).split(" | ")[0].strip(" ,;")
    if re.match(r"(filed|author of|forked|starred|contributed|maintains?)\b", t, re.I):
        return ""                                                 # a commit or issue is not a job title: leave it unknown, the artifact is the reason
    t = re.sub(r",?\s*(effective|formerly|also called)\b.*$", "", t, flags=re.I)
    t = t[:1].upper() + t[1:] if t.islower() else t                 # "engineer" -> "Engineer"
    return t if len(t) <= 60 else t[:60].rsplit(" ", 1)[0]


def days_ago(d):
    return _route_days_ago(d) if d else 120


def fit_parts(a, F):
    parts, ceiling = [], 0
    for k in ("ai_product", "pays_inference", "open_models", "scale"):
        st = a["inputs"][k]["state"]
        P = F[k]["points"]
        mx = P[-1] if isinstance(P, list) else P
        if k == "scale":
            pts = P[a["features"]["scale_band"]]
        elif k == "ai_product" and isinstance(P, list):
            pts = P[a["features"].get("workload_band", 1 if a["features"]["ai_product"] else 0)]
        else:
            pts = mx if a["features"][k] else 0
        ceiling += mx if st in ("unknown", "pending") else (mx if k == "ai_product" and isinstance(P, list) and st == "yes" else pts)  # same rule as route.score_inputs
        parts.append({"name": INPUT_NAME[k], "state": st, "points": pts, "max": mx, "why": a["inputs"][k].get("evidence") or "", "url": a["inputs"][k].get("url"), "by": a["inputs"][k].get("by"),
                      "would_add": a["inputs"][k].get("would_add"), "approved": a["inputs"][k].get("approved")})
    return parts, ceiling


ORT = None


def evidence_url(a, sid):
    global ORT
    for ev in (a.get("plays") or {}).values():
        for e in ev:
            if e.get("signal") == sid and e.get("url"):
                return e["url"], e.get("text")
    if sid in ("or_model_switch", "or_model_drop", "or_surge"):  # OpenRouter trend signals: the event is in the 30-day series
        from build_desk import pretty_model
        ORT = ORT if ORT is not None else (load(RAW / "or_trends.json", {}) or {})
        t = ORT.get(a.get("domain") or "") or {}
        if sid == "or_model_switch" and t.get("switch_to"):
            m = t["switch_to"][0]
            return t.get("source_url"), f"Moved to {pretty_model(m['model'])}: {round(m['share_before'] * 100)}% of its tokens to {round(m['share_7d'] * 100)}% in a week"
        if sid == "or_model_drop" and t.get("dropped"):
            m = t["dropped"][0]
            return t.get("source_url"), f"Dropped {pretty_model(m['model'] if isinstance(m, dict) else m)} on OpenRouter"
        if sid == "or_surge" and t.get("growth_7d"):
            return t.get("source_url"), f"OpenRouter tokens up {round(t['growth_7d'] * 100)}% week over week ({t['tokens_7d'] / 1e9:,.0f}B in 7 days)"
    return None, None


def intent_parts(a, defs, S):
    half = S["intent"].get("half_life_days", 30)
    parts, raw = [], 0.0
    fam = {sid: f for f, ids in S["intent"].get("families", {}).items() for sid in ids}
    best = {}
    win = S["intent"].get("window_days", 90)
    for sid, ds in (a.get("fired") or {}).items():
        if sid in fam and (ag := intent_age(ds, win)):
            w = ((defs.get(sid) or {}).get("weight") or 0) * 0.5 ** (ag[0] / half)
            if w > best.get(fam[sid], (None, -1))[1]:
                best[fam[sid]] = (sid, w)
    keep = {v[0] for v in best.values()}
    for sid, ds in (a.get("fired") or {}).items():
        if sid in fam and sid not in keep:
            continue  # same change as a stronger signal in its family
        if sid == "hiring_ai_infra" or sid in set(S["intent"].get("context_only", [])) | set(S["intent"].get("product_only", [])):
            continue  # standing facts are Fit or context, never Intent
        w = (defs.get(sid) or {}).get("weight") or 0
        if not w:
            continue
        ag = intent_age(ds, win)
        if not ag:
            continue  # undated, future or older than the window: no Intent points
        d = ag[1]
        decay = 0.5 ** (ag[0] / half)
        raw += w * decay
        url, text = evidence_url(a, sid)
        parts.append({"name": defs[sid]["name"], "weight": w, "date": d, "decay": round(decay, 2), "points": round(2 * w * decay, 1), "url": url, "text": text})
    total = min(100, round(raw * 2))
    if "hiring_ai_infra" in (a.get("fired") or {}) and S["intent"].get("hiring_weight"):
        hw = S["intent"].get("hiring_weight", 15)
        parts.append({"name": "Hiring for AI infrastructure", "weight": hw, "date": (a["fired"]["hiring_ai_infra"] or [None])[0], "decay": 1, "points": hw, "url": None, "text": None})
        total = min(100, total + hw)
    parts.sort(key=lambda p: -p["points"])
    return parts, total


def usage(dom, hist, pretty):
    """30 days of daily OpenRouter tokens by model: top 4 models by volume, the rest folded into Other."""
    rows = hist.get(dom or "")
    if not rows:
        return None
    tot = {}
    for r in rows:
        for k, v in r["ys"].items():
            if k != "Others":
                tot[k] = tot.get(k, 0) + v
    top = sorted(tot, key=lambda k: -tot[k])[:4]
    series = [{"name": pretty(k), "vals": [round(r["ys"].get(k, 0) / 1e9, 2) for r in rows]} for k in top]
    series.append({"name": "Other", "vals": [round(sum(v for k, v in r["ys"].items() if k not in top) / 1e9, 2) for r in rows]})
    return {"days": [r["x"][:10] for r in rows], "series": series}


def _part(name, now, before, unit, read, url=None):
    """One momentum input: change of 'now' vs 'before' (same units, +1 smoothed), as -100..100 where doubling = +50."""
    import math
    r = (now + 1) / (before + 1)
    return {"name": name, "now": now, "before": before, "unit": unit, "read": read, "url": url,
            "points": max(-100, min(100, round(50 * math.log2(r))))}


def momentum(u, ser, trend):
    """Is the account accelerating? Each available series compares its recent window with the one before."""
    parts = []
    if u:
        tot = [sum(s["vals"][i] for s in u["series"]) for i in range(len(u["days"]))]
        a, b = sum(tot[-7:]), sum(tot[-14:-7])
        parts.append(_part("OpenRouter tokens", round(a, 1), round(b, 1), "B tokens", f"{a:.1f}B tokens last 7 days vs {b:.1f}B the 7 before", (trend or {}).get("source_url")))
    ser = ser or {}
    if ser.get("commits"):
        w = [x[1] for x in ser["commits"]["weeks"]]
        a, b = sum(w[-12:]), sum(w[-24:-12])
        parts.append(_part("Commits", a, b, "commits", f"{a:,} commits last 12 weeks vs {b:,} the 12 before", f"https://github.com/{ser['commits']['org']}"))
    if ser.get("roles"):
        ai = [x[2] for x in ser["roles"]]
        a, b = sum(ai[-8:]), sum(ai[-26:-8])
        p = _part("AI / ML hiring", a, round(b * 8 / 18, 1), "roles per 8 weeks", f"{a} AI / ML roles posted in the last 8 weeks vs {b} in the 18 before")
        parts.append(p)
    if ser.get("tranco"):
        rk = [x[1] for x in ser["tranco"]]
        a, b = sum(rk[-7:]) / 7, sum(rk[:7]) / 7
        if min(a, b) <= 200000:  # below the top 200K the daily rank is mostly noise
            parts.append(_part("Web traffic rank", round(b), round(a), "rank", f"#{round(a):,} worldwide now vs #{round(b):,} a month earlier"))  # lower rank is better: before/after swapped
    if ser.get("hn") and sum(x[1] for x in ser["hn"]) < 150:  # above that, links to a news or platform site aren't attention to the company
        h = [x[1] for x in ser["hn"]]
        a, b = sum(h[-3:]), sum(h[:-3])
        parts.append(_part("Hacker News attention", a, round(b / 3, 1), "stories per quarter", f"{a} stories in the last 3 months vs {b} in the 9 before"))
    if not parts:
        return None
    # shrink toward 0 when evidence is thin: one source can say at most +/-50, agreement across sources says more
    return {"value": round(sum(p["points"] for p in parts) / (len(parts) + 1)), "parts": parts}


def fw_ready(a):
    """Share of an OpenRouter app's tokens on models Fireworks serves today: how much could move with a base-URL change."""
    from build_desk import fw_listed, pretty_model
    ms = (a.get("openrouter") or {}).get("models") or []
    tot = sum(m.get("tokens") or 0 for m in ms)
    if not tot:
        return None
    on = [m for m in ms if fw_listed(m["model"])]
    return {"share": round(sum(m["tokens"] for m in on) / tot, 3), "models": [pretty_model(m["model"]) for m in on][:4],
            "missing": [pretty_model(m["model"]) for m in ms if not fw_listed(m["model"]) and m.get("open_weight")][:3]}


def backtest(accounts):
    """Do Fireworks' public customers score higher than accounts with comparable evidence? Leakage control: customers whose
    case studies define the workload tiers are excluded (their Fit would be circular), and Product is left out (public
    Fireworks usage is part of what makes them customers). Negatives are accounts with evidence beyond a YC listing."""
    import random
    n = lambda x: re.sub(r"[^a-z0-9]", "", (x or "").lower())
    W = load("fireworks_workloads.json")["workloads"]
    proof = {n(p["customer"]) for w in W for p in w["proof"]}
    nb = (load("not_buyers.json", {}) or {}).get("accounts", {})
    A = [a for a in accounts if a.get("domain") and a["domain"] not in nb]
    pos = [a for a in A if a.get("existing_customer") and not ({n(a["name"]), n(a["domain"].split(".")[0])} & proof)
           and not any(n(a["name"]).startswith(x) for x in proof if len(x) > 4)]
    neg = [a for a in A if not a.get("existing_customer") and set(a.get("plays") or {}) - {"workload_match"}]
    if len(pos) < 3 or not neg:
        return None
    f = lambda a: .5 * a["fit"] + .3 * a["intent"]
    auc = lambda P, N: sum((f(p) > f(q)) + .5 * (f(p) == f(q)) for p in P for q in N) / (len(P) * len(N))
    random.seed(0)
    bs = sorted(auc([random.choice(pos) for _ in pos], [random.choice(neg) for _ in neg]) for _ in range(1000))
    return {"auc": round(auc(pos, neg), 2), "lo": round(bs[25], 2), "hi": round(bs[975], 2), "n_pos": len(pos), "n_neg": len(neg),
            "positives": [a["name"] for a in pos]}


PROVIDERS = r"OpenAI|Azure OpenAI|Anthropic|Claude|Gemini|Vertex|Bedrock|Together|Groq|Baseten|DeepInfra|Replicate|Modal|Mistral|Cohere|OpenRouter|Fireworks|Deepgram|AssemblyAI|ElevenLabs"


ALIAS = {"Claude": "Anthropic", "Gemini": "Google (Gemini)", "Vertex": "Google (Gemini)", "Azure OpenAI": "OpenAI (Azure)"}


def stack(a, ip=()):
    """What the account runs today, each line with the page it came from. Pulled together from every source we hold."""
    out, seen = [], set()

    def add(kind, what, src, url=None):
        k = (kind, what.lower())
        if what and k not in seen:
            seen.add(k)
            out.append({"kind": kind, "what": what, "src": src, "url": url})
    v = a.get("vendors") or {}
    for n in v.get("direct") or []:
        q = (v.get("quotes") or {}).get(n) or {}
        add("Model provider", n, f"its {q.get('page') or 'legal page'}", q.get("url"))
    for n in (a.get("status_page") or {}).get("ai_vendors") or []:
        add("Model provider", n, "its status page", (a.get("status_page") or {}).get("page"))
    for grp, terms in (a.get("stack") or {}).items():
        kind = {"serving": "Serving engine", "providers": "Model provider", "open_models": "Open model", "training": "Training"}.get(grp, grp)
        for n, j in list(terms.items())[:3]:
            add(kind, n, f"job post: {j['title'][:50]}", j.get("url"))
    for e in (a.get("plays") or {}).get("displace") or []:
        if e.get("kind") == "customer" and e.get("competitor"):
            add("Competitor customer", e["competitor"], "competitor case study", e.get("url"))
    cl = a.get("cloud") or {}
    if cl.get("cloud"):
        add("Cloud", cl["cloud"], f"{cl['source']}: {cl['evidence'][:80]}" if cl["source"] == "DNS" else f"its {cl['source']}", cl.get("url"))
    of = a.get("offers") or {}
    for grp in ("open", "closed"):  # the models its own users can pick (its docs)
        for n, q in (of.get(grp) or {}).items():
            add("Offered to users" if grp == "closed" else "Offered to users (open)", n, f"its docs: “{q['quote'][:90]}”", q["url"])
    o = a.get("openrouter") or {}
    tot = sum(m.get("tokens") or 0 for m in o.get("models") or []) or 1
    from build_desk import pretty_model
    for m in (o.get("models") or [])[:3]:
        add("Model on OpenRouter", f"{pretty_model(m['model'])} ({round(100 * (m.get('tokens') or 0) / tot)}%)", "OpenRouter app page", o.get("source_url"))
    for k, x in (a.get("inputs") or {}).items():
        if x.get("url") and x.get("evidence", "").startswith("\u201c"):
            for n in sorted({ALIAS.get(m, m) for m in re.findall(PROVIDERS, x["evidence"])}):
                add("Model provider", n, "its own page (quote checked)", x["url"])
    for p in ip:  # its engineers file issues on a serving engine: they self-host it (the same evidence Fit counts)
        m = re.search(r"filed an? (vLLM|SGLang|TensorRT-LLM|llama\.cpp|Ollama) issue", p.get("text") or "")
        if m:
            add("Serving engine", m.group(1), f"its engineers file {m.group(1)} issues", p.get("url"))
    own = lambda x: x["kind"].startswith("Offered") or x["kind"] == "Model on OpenRouter"  # drawn as their own rows, not capped with the rest
    return [x for x in out if not own(x)][:10] + [x for x in out if x["kind"] == "Model on OpenRouter"][:3] + [x for x in out if x["kind"].startswith("Offered")][:10]


def marketing_play(r):
    """Turn a score into a marketing action: the campaign, the proof asset, the channel and why now. Rules, not prose."""
    wl, lane = r.get("workload") or {}, r["lane"]
    name = wl.get("name") or "AI product"
    P = wl.get("proof") or []
    story = lambda p: bool(re.search(r"/(customers|blog|case-stud)", p.get("url") or ""))
    proof = next((p for p in P if story(p)), (P or [{}])[0])  # a real case study first; a page that only names them second
    asset = ({"label": f"{proof['customer']} story", "url": proof["url"]} if story(proof) else
             {"label": "Fireworks for startups", "url": proof.get("url")} if proof.get("url") else
             {"label": "Fireworks docs: getting started", "url": "https://docs.fireworks.ai"})
    ev = (r.get("intent_parts") or [{}])[0]
    why = f"{ev['name']} ({fmt_day(ev.get('date'))})" if ev.get("name") and ev.get("date") else None
    pe = (r.get("product_events") or [None])[0]
    if not why and pe and pe.get("date") and pe["kind"] != "code":
        why = f"{pe['text'][:90]} ({fmt_day(pe['date'])})"
    if (r.get("momentum") or {}).get("value", 0) >= 25:
        why = why or "Accelerating: " + max(r["momentum"]["parts"], key=lambda p: p["points"])["read"]
    closed = any("closed models" in (s.get("text") or "") for s in r.get("timeline") or [])
    P = {
        "white_glove": ("AE outreach", f"{name}: eval on their workload", "AE 1:1 email + exec invite"),
        "activation": ("AI Field Engineer activation", f"{name}: activation session", "AFE office hours + Slack connect"),
        "sdr_ai_native": ("SDR sequence", f"{name} outbound", "Email + LinkedIn, 3 steps"),
        "sdr_enterprise": ("SDR sequence", f"{name} outbound (enterprise)", "Email + LinkedIn, 4 steps"),
        "am": ("Expansion", f"{name}: next use case or fine-tune", "Account team"),
        "partnerships": ("Partner program", "Integration and co-marketing", "Partner manager"),
        "devrel": ("Community", "Research and launch partner", "DevRel"),
        "self_serve": ("Lifecycle", f"{name}: onboarding to a production workload", "Product email + in-app"),
        "identity": ("Hold", "Confirm the domain first", "Ops"),
    }
    kind, campaign, channel = P.get(lane, ("ABM", f"{name} audience", "LinkedIn company-list ads + workload newsletter"))
    if lane == "marketing":
        kind, campaign, channel = ("ABM", f"{name} audience", "LinkedIn company-list ads + workload newsletter")
        if closed:
            kind, campaign = "ABM", "Closed to open: eval offer"
        elif (r.get("momentum") or {}).get("value", 0) >= 25:
            kind, campaign, channel = "Event", f"{name}: invite to office hours", "Founder email + event invite"
    if lane == "self_serve" and r.get("product_events"):
        campaign = "Upgrade nudge: dedicated deployment or fine-tuning"
    c = r.get("contact") or {}
    t = (c.get("title") or "").lower()
    persona = ("Technical champion" if re.search(r"cto|chief technology|engineer|ml|machine learning|\bai\b|infra|platform|research|scientist|architect|head of (eng|ai|data)|vp.*eng|developer", t)
               else "Executive buyer" if re.search(r"ceo|chief executive|founder|president|owner|managing director|coo|general manager", t)
               else None) if c else None
    talk = {"name": c.get("name"), "title": c.get("title"), "persona": persona,
            "angle": "Lead with latency, quality and the eval: they own the stack." if persona == "Technical champion"
            else "Lead with cost, control and owning the model: they own the budget." if persona == "Executive buyer" else None} if c else None
    if lane in ("partnerships", "devrel", "identity"):
        asset = {"label": "Fireworks partner program", "url": "https://fireworks.ai/partners"} if lane == "partnerships" else {"label": None, "url": None}
    cl = (r.get("cloud") or {}).get("cloud")
    buy = {"AWS": {"route": "AWS Marketplace", "why": "Runs on AWS: buy Fireworks through AWS Marketplace, on the AWS bill it already pays",
                   "url": "https://aws.amazon.com/marketplace/search/results?searchTerms=Fireworks+AI"},
           "Azure": {"route": "Microsoft Foundry", "why": "Runs on Azure: Fireworks models in Microsoft Foundry, billed by Azure",
                     "url": "https://fireworks.ai/partners/microsoft"}}.get(cl) if lane not in ("partnerships", "devrel", "identity") else None
    g = r.get("gtm") or {}
    pr, comp, mo = g.get("pricing") or {}, g.get("compliance") or {}, (g.get("motion") or {}).get("kind")
    hooks = []  # what the account's own go-to-market says the pitch must lead with
    if lane not in ("partnerships", "devrel", "identity"):
        if pr.get("kind", "").startswith("Metered"):
            unit = {"credits": "AI credits", "usage": "usage", "outcome": "outcomes"}[pr["units"][0]]
            hooks.append({"name": "Margin", "text": f"It charges customers in {unit}, so every model call is cost of goods. Lead with cost per token at the same quality.",
                          "url": pr["evidence"][0]["url"]})
        if "HIPAA" in comp:
            hooks.append({"name": "Compliance", "text": "It sells to healthcare under HIPAA. Fireworks signs a BAA and keeps zero data retention on open models.",
                          "url": comp["HIPAA"]["url"]})
        elif "SOC 2" in comp:
            hooks.append({"name": "Compliance", "text": "It is SOC 2 audited and will ask the same of a model provider. Fireworks is SOC 2 Type II.",
                          "url": comp["SOC 2"]["url"]})
        if mo in ("Self-serve", "Self-serve + sales"):
            hooks.append({"name": "How they buy", "text": "Product-led: engineers try tools themselves. Lead with docs, a migration guide and free credits, not a meeting.", "url": None})
        elif mo == "Sales-led":
            hooks.append({"name": "How they buy", "text": "Sales-led: they buy the way they sell. An account-based sequence and a named contact beat self-serve nudges.", "url": None})
        com = g.get("community") or {}
        reach = [k for k in ("Discord", "Slack community", "YouTube", "X") if k in com]
        if reach:
            hooks.append({"name": "Where users are", "text": "Its users gather on " + ", ".join(reach) + ": co-marketing or a launch post there reaches its builders.",
                          "url": com[reach[0]]})
    return {"kind": kind, "campaign": campaign, "channel": channel, "asset": asset, "why_now": why, "talk": talk, "buy": buy, "hooks": hooks,
            "opener": wl.get("opener") if lane not in ("partnerships", "devrel", "identity", "am") else None}


HIST = load(RAW / "history.json", {}) or {}
HSRC = {"yc_launch": "Y Combinator", "hn_story": "Hacker News", "hn_launch": "Hacker News", "launch_post": "Its blog", "blog_ai_post": "Its blog",
        "new_ai_role": "Job board", "hf_upload": "Hugging Face", "gh_repo_activity": "GitHub", "talk": "AI Engineer"}


def history_merge(tl, hist):
    """Scored evidence plus 12 months of dated context (src_history.py). History never counts toward Intent."""
    seen = {x["url"] for x in tl}
    for e in hist or []:
        if e["url"] not in seen and _route_days_ago(e["date"]) <= 365 and e["date"] <= str(TODAY)[:10]:
            seen.add(e["url"])
            tl.append({"date": e["date"], "text": e["text"], "url": e["url"], "src": HSRC.get(e["sid"], e["sid"]), "counts": False})
    return sorted(tl, key=lambda x: x["date"], reverse=True)[:14]


def stage_row(st):
    """Talks by the account's own people at AI Engineer, newest first, with what they said (context only)."""
    if not st:
        return None
    # talks where they named models, providers or practices first, then newest
    ranked = sorted(st["talks"], key=lambda t: (not any(q["kind"] != "pain" for q in t.get("said") or []), [-ord(c) for c in t.get("date") or ""]))
    talks = [{k: t.get(k) for k in ("title", "event", "date", "url", "speakers", "said")} for t in ranked[:4]]
    return {"orgs": st["orgs"], "speakers": st["speakers"][:6], "talks": talks, "n_talks": len(st["talks"])}


def stage_hist(st):
    return [{"sid": "talk", "date": t["date"], "url": t["url"], "text": f"Talk: “{t['title'][:90]}” ({', '.join(t['speakers'][:2])})"}
            for t in (st or {}).get("talks") or [] if t.get("date")]


def fmt_day(d):
    try:
        return datetime.fromisoformat(str(d)[:10]).strftime("%b %-d")
    except (TypeError, ValueError):
        return ""


def main():
    app = load(SITE / "app.json")
    desk = {a["key"]: a for a in load(SITE / "desk.json")["accounts"]}
    S, defs = app["scoring"], app["signal_defs"]
    F = S["fit"]
    rows, broken = [], []
    import glob
    from build_desk import pretty_model
    hf = sorted(glob.glob(str(SITE.parent / "data/raw/or_hist/*.json")))
    hist = load(Path(hf[-1])) if hf else {}
    series = load(SITE.parent / "data/raw/series.json", {}) or {}
    trends = load(SITE.parent / "data/raw/or_trends.json", {}) or {}
    NB = (load("not_buyers.json", {}) or {}).get("accounts", {})
    FIRMO = load(SITE.parent / "data/raw/firmo.json", {}) or {}
    RECHECK = load(SITE.parent / "data/raw/recheck.json", {}) or {}  # each account's own re-check clock (recheck.py)
    for a in app["accounts"]:
        if a["key"] not in desk or re.search(r"^(unnamed|stealth|unknown)\b", a["name"], re.I):
            continue  # an anonymous case-study customer isn't an account anyone can work
        dk = desk[a["key"]]
        fp, ceiling = fit_parts(a, F)
        ip, itot = intent_parts(a, defs, S)
        fit = sum(p["points"] for p in fp)
        if ceiling != a["fit_ceiling"]:
            broken.append(f"{a['name']}: ceiling {ceiling} vs {a['fit_ceiling']}")
        if fit != a["fit"] or abs(itot - a["intent"]) > 1:
            broken.append(f"{a['name']}: fit {fit} vs {a['fit']}, intent {itot} vs {a['intent']}")
        top = next((s for s in dk["signals"] if not s.get("snap")), dk["signals"][0] if dk["signals"] else None)
        p0 = dk["people"][0] if dk["people"] else None
        rows.append({
            "id": a["key"], "kind": "account", "name": a["name"], "domain": a.get("domain"), "segment": a.get("segment"),
            "score": a["priority"], "fit": a["fit"], "intent": a["intent"], "product": a["product"], "ceiling": ceiling,
            "lane": dk["lane"], "route": a["route"], "fit_parts": fp, "intent_parts": ip,
            "product_parts": [{"name": e, "points": None} for e in (a.get("product_evidence") or [])],
            "product_events": a.get("product_events") or [],
            # the reason is the part that adds the most score points after weighting, across Fit, Intent and Product
            **reason_of(ip, fp, a, top, dk, S["weights"]),
            "listed_customer": bool(a.get("existing_customer")),
            "contact": {"name": p0["name"], "title": title(p0["title"]), "url": p0["url"]} if p0 else None,
            "people": [{"name": p["name"], "title": title(p["title"]), "url": p["url"], "why": p.get("why"), "path": p.get("path")} for p in dk["people"]],
            "about": dk.get("about"), "usage": usage(a.get("domain"), hist, pretty_model), "series": series.get(a.get("domain") or ""),
            "not_buyer": NB.get(a.get("domain") or "") or NB.get(a["key"]), "workload": a.get("workload"), "stack": stack(a, ip),
            "firmo": FIRMO.get(a.get("domain") or ""), "cloud": a.get("cloud"), "gtm": a.get("gtm"), "fw_ready": fw_ready(a),
            "stage": stage_row(a.get("stage")), "fw_moved": a.get("fw_moved"), "company_stage": a.get("company_stage"), "recheck": RECHECK.get(a.get("domain") or ""),
            "timeline": history_merge([{"date": x["date"], "text": x["text"], "url": x["url"], "src": x["src"], "counts": not x["snap"]} for x in dk["signals"] if x.get("date")],
                                      (HIST.get(a.get("domain") or "") or []) + stage_hist(a.get("stage"))),
        })
    if broken:
        raise SystemExit("[scores] parts don't add up:\n  " + "\n  ".join(broken[:10]))

    acc_rows = {r["id"]: r for r in rows}
    RUNIDX = load(SITE.parent / "data" / "runs" / "index.json", {}) or {}  # per-lead workflow runs (workflow.py)
    for l in app["leads"]:
        t = l.get("triage") or {}
        if l["kind"] != "person" or t.get("identified") != "yes" or t.get("role") in (None, "not_a_fit", "user"):
            continue
        ev = l.get("evidence") or {}
        facts = t.get("facts") or {}
        emp = acc_rows.get(l.get("account"))
        emp = emp if emp and emp["fit"] == l["fit"] else None  # a person not buying for their employer (Fit 0) doesn't show its ledger
        # a matched employer: the person shows that account's own Fit ledger, never a second one
        rows.append({
            "id": l["id"], "kind": "person", "name": t["name"], "company": t.get("company"), "domain": t.get("domain"), "title": t.get("title"),
            "score": l["priority"], "fit": l["fit"], "intent": l["intent"], "product": l["product"], "ceiling": None,
            "lane": l.get("team"), "route": l["route"], "role": t.get("role"),
            "fit_parts": emp["fit_parts"] if emp else [{"name": INPUT_NAME[k], "state": "yes" if facts.get(k) is True else ("no" if facts.get(k) is False else "unknown"), "points": None, "max": None, "why": ""}
                          for k in ("ai_product", "pays_inference", "open_models") if k in facts],
            "fit_from": emp["name"] if emp else None,
            "intent_parts": [{"name": ev.get("text") or "Engaged with Fireworks", "weight": None, "date": ev.get("date"), "decay": None, "points": None, "url": ev.get("url"), "text": None}],
            # a person's Product points come from the same event (a fork, an issue on a Fireworks repo): show it as the evidence
            "product_parts": [{"name": ev.get("text") or "Engaged with a Fireworks repo", "url": ev.get("url")}] if l["product"] else [],
            "reason": ev.get("text") or "", "reason_url": ev.get("url"),
            "contact": {"name": t["name"], "title": t.get("title"), "url": t.get("proof_url")},
            "next": t.get("next_step"), "what": t.get("what"), "run": RUNIDX.get(l["id"]),
        })
    for r in rows:
        if r["kind"] == "account":
            r["momentum"] = momentum(r.get("usage"), r.get("series"), trends.get(r.get("domain") or ""))
    for r in rows:
        if r["kind"] == "account":
            r["play"] = marketing_play(r)
    shown = {r["id"] for r in rows if r["kind"] == "account"}
    rows.sort(key=lambda r: (bool(r.get("not_buyer")), -r["score"]))  # pipeline first; reviewed non-buyers sink below it
    out = {"as_of": TODAY.isoformat(), "version": S.get("_version"), "fit_cut": S["fit_cut"], "wg_intent": S["white_glove_intent"],
           "weights": S.get("weights") or {"fit": 0.5, "intent": 0.3, "product": 0.2, "product_measured": True},
           "fit_model": {k: v for k, v in F.items() if not k.startswith("_")},
           "signals": sorted([{"name": v["name"], "type": v["type"], "weight": v.get("weight"), "desc": v.get("desc"),
                               "accounts": (app["signal_stats"].get(k) or {}).get("accounts")} for k, v in defs.items() if v.get("weight") and k not in S["intent"].get("context_only", []) and k not in S["intent"].get("product_only", [])], key=lambda s: -s["weight"]),
           "context": [defs[k]["name"] for k in S["intent"].get("context_only", []) if k in defs],
           "product_model": S["product"], "routes": S["routes"], "review": app["rules_review"],
           # coverage counts the accounts this page shows (same population as the header), not every account the pipeline saw
           "health": {k: dict(Counter(a["inputs"][k]["state"] for a in app["accounts"] if a["key"] in shown)) for k in ("ai_product", "pays_inference", "open_models", "scale")},
           "enrich_next": len(app["health"].get("enrich_next") or []), "no_domain": len(app["health"].get("no_domain") or []),
           "lanes": {l["id"]: l for l in S.get("capacity", {}).get("lanes", [])},
           "rows": rows, "backtest": backtest(app["accounts"]),
           "evals": load(SITE.parent / "data" / "review" / "evals.json", None)}  # agent evals (evals.py)
    LC = (load(RAW / "linkcheck.json", {}) or {}).get("links", {})
    def relink(u):
        if not u or (LC.get(u) or {}).get("state") != "dead":
            return u
        m = re.match(r"^(https://github\.com/[^/]+)/", u)
        return m.group(1) if m else None  # a deleted GitHub repo or commit -> its owner's profile; anything else -> no link
    def walk_links(o):
        if isinstance(o, dict):
            return {k: (relink(v) if k in ("url", "reason_url", "proof_url") and isinstance(v, str) else walk_links(v)) for k, v in o.items()}
        if isinstance(o, list):
            return [walk_links(v) for v in o]
        return o
    rows[:] = [walk_links(r) for r in rows]
    for r in rows:  # a contact whose only page went dead gives way to the next person we can still show a page for
        c = r.get("contact") or {}
        if r["kind"] == "account" and c.get("name") and not c.get("url"):
            alt = next((p for p in r.get("people") or [] if p.get("url")), None)
            if alt:
                r["contact"] = {"name": alt["name"], "title": alt.get("title"), "url": alt["url"]}
    FIX = load("row_fixes.json", {}) or {}
    rows[:] = [r for r in rows if r["id"] not in FIX.get("hide", {})]
    for r in rows:
        if r["id"] in FIX.get("drop_contact", {}) and r.get("contact"):
            gone = r["contact"]["name"]
            r["people"] = [p for p in r.get("people") or [] if p["name"] != gone]
            alt = next((p for p in r["people"] if p.get("url")), None)
            r["contact"] = {"name": alt["name"], "title": alt.get("title"), "url": alt["url"]} if alt else None
    for r in rows:
        clean_visible(r)
    NAMES = {k: v for k, v in (load("names.json", {}) or {}).items() if not k.startswith("_")}
    for r in rows:
        if r.get("domain") in NAMES and r["kind"] == "account":
            r["name"] = NAMES[r["domain"]]
    out = tidy_quotes(scrub_money_urls(out))
    rows = out["rows"]  # the list and evidence files below are cut from these cleaned rows, not the raw ones
    for r in out["rows"]:  # a go-to-market finding whose only quote was about money has nothing left to show: drop it
        g = r.get("gtm") or {}
        for k in ("motion", "pricing"):
            if g.get(k):
                g[k]["evidence"] = [e for e in g[k].get("evidence") or [] if e.get("quote") and e.get("url")]
                if not g[k]["evidence"]:
                    g.pop(k)
        if g.get("compliance"):
            g["compliance"] = {k: e for k, e in g["compliance"].items() if e.get("quote") and e.get("url")} or None
            if not g["compliance"]:
                g.pop("compliance")
    save(SITE / "scores.json", out)
    # The page loads a light list first (the table draws in a second over a slow tunnel), then the evidence in the background.
    HEAVY = {"people", "gtm", "series", "timeline", "stack", "usage", "intent_parts", "recheck", "about", "fw_ready", "run", "fw_moved", "company_stage"}
    def light(r):
        o = {k: v for k, v in r.items() if k not in HEAVY}
        if r.get("fit_parts"):
            o["fit_parts"] = [{"state": p["state"]} for p in r["fit_parts"]]
        if isinstance(r.get("workload"), dict):
            o["workload"] = {k: v for k, v in r["workload"].items() if k not in ("proof", "why")}
        if isinstance(r.get("stage"), dict):
            o["stage"] = {k: v for k, v in r["stage"].items() if k != "talks"}
        dated = sorted((p for p in r.get("intent_parts") or [] if p.get("date") and p.get("points")), key=lambda p: p["date"], reverse=True)
        if dated:  # the newest scored event, for the "This week" view
            o["last_event"] = {k: dated[0].get(k) for k in ("name", "date", "url", "points")}
        if isinstance(r.get("play"), dict):
            P = r["play"]
            o["play"] = {k: v for k, v in P.items() if k not in ("opener", "talk", "hooks")}
            o["play"]["hooks"] = [h for h in P.get("hooks") or [] if h.get("name") in ("Margin", "Compliance")]
        return o
    KEEP_FULL = HEAVY | {"fit_parts", "workload", "stage", "play"}
    save(SITE / "scores_list.json", dict(out, rows=[light(r) for r in rows]), compact=True)
    det = {r["id"]: {k: r[k] for k in KEEP_FULL if k in r} for r in rows}
    save(SITE / "scores_detail.json", det, compact=True)
    import hashlib, shutil  # one small file per account: the panel opens from it without waiting for the whole detail file
    shutil.rmtree(SITE / "d", ignore_errors=True)
    (SITE / "d").mkdir()
    for k, v in det.items():
        (SITE / "d" / f"{hashlib.sha1(k.encode()).hexdigest()[:12]}.json").write_text(json.dumps(v, separators=(",", ":")))
    print(f"[scores] {sum(r['kind'] == 'account' for r in rows)} accounts + {sum(r['kind'] == 'person' for r in rows)} people; every account score re-derived from its parts")


if __name__ == "__main__":
    main()
