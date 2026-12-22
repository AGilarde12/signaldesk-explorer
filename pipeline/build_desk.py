"""Builds site/desk.json: the one payload the seller UI reads.

Everything here is derived from site/app.json (scored, routed, verified accounts) and data/raw/* (the scrapes).
Rules that keep it honest:
  - contacts: only named people with a source page, never flagged unverified
  - signals: dated, linked, deduped; competitor outages are never a reason
  - no prospect money figures anywhere
  - market findings are computed here from raw data, never typed by hand
"""
import collections
import json
import re
from datetime import date, datetime

from common import RAW, SITE, load, save

TODAY = date(2026, 11, 8)
MONEY = re.compile(r"(\$|US\$|USD\s?)\s?\d[\d,.]*\s?(k|m|b|bn|million|billion)?\b|\b\d+(\.\d+)?\s?(million|billion) (in )?(revenue|arr|funding|raised)", re.I)

LANE = {"white_glove": "AE, before signup", "sdr_ai_native": "SDR, AI-native", "sdr_enterprise": "SDR, enterprise",
        "partnerships": "Partnerships", "am": "Account team", "self_serve": "Self-serve nurture",
        "lifecycle": "Lifecycle", "devrel": "DevRel",
        "marketing": "Marketing nurture", "activation": "AI Field Engineer, activation", "identity": "Identity review"}
SRC = {"openrouter": "OpenRouter", "github_issues": "GitHub issues", "github_code": "GitHub code", "github_stars": "GitHub",
       "competitor_site": "Competitor case study", "hf": "Hugging Face", "jobs": "Job posting", "jobtext": "Job posting",
       "vendors": "Trust center", "social": "Social", "hn": "Hacker News",
       "hf_upload": "Hugging Face", "gh_repo_activity": "GitHub", "blog_ai_post": "Company blog", "new_ai_role": "Job board", "hn_launch": "Hacker News", "yc": "YC directory", "writeups": "Case study / engineering blog"}


def no_money(t):
    if not isinstance(t, str) or not MONEY.search(t):
        return t
    return " ".join(x for x in re.split(r"(?<=[.;!?])\s+", t) if not MONEY.search(x)).strip()


def pretty_model(slug):
    m = re.sub(r"-\d{8}$|:.*$", "", slug.split("/")[-1])
    caps = {"glm": "GLM", "gpt": "GPT", "oss": "OSS", "deepseek": "DeepSeek", "minimax": "MiniMax", "mimo": "MiMo", "vl": "VL", "hy4": "HY4"}
    out = []
    for w in m.split("-"):
        if re.fullmatch(r"a?\d+b", w.lower()):
            continue  # parameter counts read as noise in a seller's view
        out.append(caps.get(w.lower(), w if any(c.isdigit() for c in w[:1]) or w.isupper() else w.capitalize()))
    return " ".join(out).replace("V4.1 Flash 1017", "V4.1 Flash (1017)")


def days_ago(d):
    try:
        return (TODAY - datetime.fromisoformat(str(d)[:10]).date()).days
    except ValueError:
        return None


def handle_ok(p, a):
    """A one-word public handle (e.g. "Teknium") counts as a person only when the company's own site confirms the role."""
    u = (p.get("role") or {}).get("url") or ""
    host = re.sub(r"^https?://(www\.)?", "", u).split("/")[0].lower()
    dom = (a.get("domain") or "~").lower()
    return bool(re.fullmatch(r"[A-Za-z][\w.'-]{2,30}", p.get("name") or "")) and (host == dom or host.endswith("." + dom))


def is_name(n):
    return bool(n) and " " in n.strip() and not n.startswith("@") and not re.search(r"\d|_", n)


def signals(a, defs):
    seen, out = set(), []
    for play, ev in (a.get("plays") or {}).items():
        for e in ev:
            if e.get("src") == "status" or not e.get("text"):
                continue  # Fireworks logs more incidents than most incumbents: an outage is never a pitch
            t = no_money(e["text"]).strip()
            k = t.lower()[:80]
            if k in seen:
                continue
            seen.add(k)
            snap = (e.get("src") == "openrouter" and not e.get("x")) or not e.get("src")  # monthly snapshots and standing rules are not news
            out.append({"snap": snap, "date": (e.get("date") or "")[:10], "src": SRC.get(e.get("src"), e.get("src") or "Rule"), "text": t,
                        "url": e.get("url"), "signal": (defs.get(e.get("signal")) or {}).get("name"),
                        "weight": (defs.get(e.get("signal")) or {}).get("weight")})
    out.sort(key=lambda s: s["date"] or "0", reverse=True)
    return out[:6]


def contacts(a):
    out, seen = [], set()
    for p in (a.get("way_in") or {}).get("paths") or []:
        # a one-word public handle (e.g. "Teknium") is a person once the verifier tied it to a current role page
        if p.get("unverified") or not p.get("url") or not (is_name(p.get("name")) or handle_ok(p, a)):
            continue
        n1 = (p.get("name") or "").split()[0].lower() if p.get("name") else ""
        if p["name"] in seen or (" " not in p["name"] and any(x.split()[0].lower() == n1 for x in seen)) \
                or any(" " not in x and x.lower() == n1 for x in seen):
            continue  # "Ara" and "Ara Khan" are one person
        seen.add(p["name"])
        out.append({"name": p["name"], "title": (p.get("title") or "").split(":")[0].strip(), "why": no_money(p.get("detail") or ""),
                    "url": p["url"], "current": (p.get("role") or {}).get("url"), "path": p.get("label")})
    return out[:5]


def models(a):
    o = a.get("openrouter") or {}
    ms = [m for m in o.get("models") or [] if m.get("open_weight")]
    tot = sum(m["tokens"] for m in o.get("models") or []) or 1
    return [{"name": pretty_model(m["model"]), "share": round(m["tokens"] / tot, 3), "fw": fw_listed(m["model"])} for m in ms[:4]]


def crm_writes(a, top):
    return [
        ["fw_fit", a["fit"]], ["fw_intent", a["intent"]], ["fw_priority", a["priority"]],
        ["fw_lane", LANE.get(a["team"], a["team"])],
        ["fw_top_signal", top["text"] if top else ""], ["fw_signal_source", top["url"] if top else ""],
        ["fw_inputs_known", f"{sum(1 for v in a['inputs'].values() if v['state'] != 'unknown')} of 4"],
    ]


def account(a, defs):
    sig = signals(a, defs)
    br = a.get("brief") or {}
    dr = a.get("draft") or {}
    people = contacts(a)
    names = {p["name"] for p in people}
    draft = None
    if dr.get("body") and not dr.get("stale") and (dr.get("to") in names or a["team"] == "partnerships"):
        draft = {"to": dr.get("to"), "channel": dr.get("channel"), "subject": dr.get("subject"), "body": no_money(dr["body"])}
    top = sig[0] if sig else None
    return {
        "key": a["key"], "name": a["name"], "domain": a.get("domain"), "segment": a.get("segment"),
        "about": no_money((a.get("description") or "").split(". ")[0].rstrip(".")),
        "lane": a["team"], "fit": a["fit"], "intent": a["intent"], "priority": a["priority"],
        "fresh": min([x for x in (days_ago(s["date"]) for s in sig if not s["snap"]) if x is not None], default=None),
        "inputs": {k: {"state": v["state"], "why": no_money(v.get("evidence") or "")} for k, v in a["inputs"].items()},
        "signals": sig, "reason": no_money(br.get("reason") or ""), "angle": no_money(br.get("angle") or ""),
        "verdict": br.get("verdict"), "people": people, "draft": draft, "models": models(a),
        "crm": crm_writes(a, top),
    }


def inbound(l):
    t = l.get("triage") or {}
    ev = l.get("evidence") or {}
    role = t.get("role")
    if l["kind"] == "post":
        if not l.get("reply") or len(l.get("sub") or "") < 60:
            return None
        return {"id": l["id"], "kind": "post", "name": (t.get("name") if t.get("identified") == "yes" else None) or l["name"],
                "company": t.get("company") or l.get("company"), "title": t.get("title"), "where": l.get("where"),
                "date": l.get("date"), "text": no_money(l.get("sub") or ""), "url": l.get("url"), "reply": no_money(l.get("reply") or ""),
                "workload": no_money(l.get("workload") or ""), "lane": l.get("team") or "devrel", "role": role,
                "what": no_money(t.get("what") or "")}
    if t.get("identified") != "yes" or not is_name(t.get("name")):
        return None
    return {"id": l["id"], "kind": "person", "name": t["name"], "company": t.get("company"), "title": t.get("title"),
            "date": ev.get("date") or l.get("date"), "text": ev.get("text"), "url": ev.get("url"), "proof": t.get("proof_url"),
            "role": role, "what": no_money(t.get("what") or ""), "next": no_money(t.get("next_step") or ""),
            "lane": l.get("team"), "fit": l.get("fit")}


# ---------- market findings, computed from the raw scrapes ----------

CATALOG = None
DROP = {"nvidia", "bf16", "fp8", "nvfp4", "instruct", "a12b", "a55b", "a3b", "120b", "30b", "550b"}


def fw_listed(slug):
    """Exact normalized identifier only. A miss means unknown, never unavailable."""
    global CATALOG
    if CATALOG is None:
        CATALOG = set((load(RAW / "fw_catalog.json", {}) or {}).get("models", []))
    n = slug.split("/")[-1].split(":")[0].lower().replace(".", "p")
    return n if n in CATALOG else None


def market_openrouter():
    OR = load(RAW / "openrouter.json", []) or []
    APP = load(SITE / "app.json")["accounts"]
    match = {}
    tot = op = cn = 0
    bill = collections.Counter()
    mods = collections.Counter()
    for app in OR:
        for m in app["models"]:
            tot += m["tokens"]
            if m.get("open_weight"):
                op += m["tokens"]
                cn += m["tokens"] if m.get("cn_lab") else 0
                bill[app.get("bill_owner") or "unknown"] += m["tokens"]
                mods[m["model"].split(":")[0]] += m["tokens"]
    listed = sum(t for m, t in mods.items() if fw_listed(m))
    # launch lists: which accounts already run a model elsewhere, so a Fireworks launch of it has a named audience on day one
    users = collections.defaultdict(list)
    for a in APP:
        o = a.get("openrouter") or {}
        tt = sum(m["tokens"] for m in o.get("models") or []) or 1
        for m in o.get("models") or []:
            if m.get("open_weight") and m["tokens"] / tt >= 0.1:
                users[m["model"].split(":")[0]].append({"key": a["key"], "name": a["name"], "share": round(m["tokens"] / tt, 2), "lane": a["team"]})
    top = []
    for m, t in mods.most_common(12):
        u = sorted(users.get(m, []), key=lambda x: -x["share"])
        top.append({"name": pretty_model(m), "slug": m, "share": round(t / op, 3), "fw": fw_listed(m), "apps": len(u), "accounts": u[:8]})
    # merge duplicate builds of the same model (dated snapshots) for display
    seen = {}
    for r in top:
        k = re.sub(r" \(\d+\)$| \d{4}$", "", r["name"])
        if k in seen:
            s0 = seen[k]
            s0["share"] = round(s0["share"] + r["share"], 3)
            names = {x["key"] for x in s0["accounts"]}
            s0["accounts"] += [x for x in r["accounts"] if x["key"] not in names]
            s0["apps"] = len(s0["accounts"])
        else:
            r["name"] = k
            seen[k] = r
    return {"apps": len(OR), "tokens_t": round(tot / 1e12, 1), "open_share": round(op / tot, 3), "cn_share_of_open": round(cn / op, 3),
            "listed_share": round(listed / op, 3), "bill": {k: round(v / op, 3) for k, v in bill.items()}, "top_models": list(seen.values())[:9]}


def market_serving():
    g = load(RAW / "github.json", {}) or {}
    sp = g.get("serving_pain") or []
    issues = [(p, i) for p in sp for i in p["issues"]]
    pain = collections.Counter(t for _, i in issues for t in i.get("pain", []))
    repo = collections.Counter(i["repo"].split("/")[-1] for _, i in issues)
    co = collections.Counter(p["company"].strip("@ ").split(",")[0] for p in sp if p.get("company"))
    recent = sorted(issues, key=lambda x: x[1]["created"], reverse=True)
    ex = []
    for p, i in recent:
        if p.get("company") and len(ex) < 6 and p["login"] not in {e.get("login") for e in ex}:
            ex.append({"login": p["login"], "who": p.get("name") or p["login"], "company": p["company"].strip("@ "), "title": i["title"][:120],
                       "url": i["url"], "date": i["created"], "repo": i["repo"].split("/")[-1]})
    first = min(i["created"] for _, i in issues)
    return {"engineers": len(sp), "issues": len(issues), "with_company": sum(1 for p in sp if p.get("company")), "since": first,
            "last_7d": sum(1 for _, i in issues if (days_ago(i["created"]) or 99) <= 7),
            "pain": pain.most_common(7), "repos": repo.most_common(6), "examples": ex, "companies": len(co)}


def market_hiring():
    jt = load(RAW / "jobtext.json", {}) or {}
    jobs = load(RAW / "jobs.json", {}) or {}
    c = collections.Counter()
    ex = {}
    for dom, v in jt.items():
        for grp in ("training", "serving", "providers"):
            for term, hit in (v.get(grp) or {}).items():
                c[(grp, term)] += 1
                ex.setdefault(term, {"domain": dom, "title": hit["title"], "url": hit["url"], "quote": hit.get("quote", "")[:180]})
    rows = [{"group": g, "term": t, "boards": n, "example": ex[t]} for (g, t), n in c.most_common(12)]
    ft = sum(1 for v in jt.values() if v.get("training"))
    return {"boards": len(jobs), "boards_with_terms": len(jt), "train_boards": ft, "rows": rows}


def market_competitors():
    cs = load(RAW / "competitors.json", []) or []
    by = collections.Counter(c["competitor"] for c in cs)
    ex = [{"customer": c["customer"], "competitor": c["competitor"], "workload": no_money(c.get("workload") or "")[:140], "url": c["source"]} for c in cs[:0]]
    return {"named": len(cs), "by": by.most_common(), "examples": ex}


def market_hf():
    hf = load(RAW / "hf.json", {}) or {}
    ft = [v for v in hf.values() if v.get("finetune_count")]
    ft.sort(key=lambda v: -v["finetune_count"])
    return {"orgs": len(hf), "publishing": len(ft),
            "examples": [{"org": v["org_name"], "domain": v["domain"], "n": v["finetune_count"],
                          "latest": max((m.get("modified") or "" for m in v["open_model_finetunes"]), default=""),
                          "url": f"https://huggingface.co/{v['org']}"} for v in ft[:8]]}


def main():
    d = load(SITE / "app.json")
    defs = d["signal_defs"]
    accts = [account(a, defs) for a in d["accounts"]]
    keep = {a["key"] for a in d["accounts"] if a.get("product") or a.get("product_events")}
    accts = [a for a in accts if a["lane"] != "self_serve" or a["people"] or a["key"] in keep]  # product-led accounts stay even without a named contact
    accts.sort(key=lambda a: -a["priority"])
    inb = [x for x in (inbound(l) for l in d["leads"] if l["kind"] in ("person", "post")) if x]
    rank = {"buyer": 0, "champion": 1, "partner": 2}
    inb.sort(key=lambda x: x.get("date") or "", reverse=True)
    inb.sort(key=lambda x: rank.get(x.get("role"), 3))  # buyers first, then newest
    champs = [{"name": c["name"], "was": c.get("story_company"), "story": c.get("story"), "now": c.get("current_company"),
               "domain": c.get("current_domain"), "title": c.get("current_title"), "since": c.get("since"), "source": c.get("source"),
               "evidence": c.get("evidence")} for c in d["champions"] if c.get("moved") and c.get("confidence") == "high"]
    h = d["health"]
    out = {
        "as_of": TODAY.isoformat(), "generated": d["meta"]["generated_at"],
        "accounts": accts, "inbound": inb, "champions": champs,
        "market": {"openrouter": market_openrouter(), "serving": market_serving(), "hiring": market_hiring(),
                   "competitors": market_competitors(), "hf": market_hf(), "icp": d["icp"]},
        "wiring": {"scoring": d["scoring"], "signals": {k: {"name": v["name"], "type": v["type"], "weight": v.get("weight"),
                                                              "accounts": (d["signal_stats"].get(k) or {}).get("accounts")} for k, v in defs.items()},
                   "reconcile": d["reconcile"], "rules_review": d["rules_review"],
                   "health": {"accounts": h["n"], "no_domain": len(h.get("no_domain") or []), "dup_names": len(h.get("dup_names") or []),
                              "dup_domains": len(h.get("dup_domains") or []), "enrich_next": len(h.get("enrich_next") or []),
                              "stale": len(h.get("stale") or []), "coverage": h.get("coverage")}},
    }
    save(SITE / "desk.json", out)
    lanes = collections.Counter(a["lane"] for a in accts)
    print(f"[desk] {len(accts)} accounts {dict(lanes)}, {len(inb)} inbound, {len(champs)} champions moved, "
          f"{sum(1 for a in accts if a['people'])} with a verified contact, {sum(1 for a in accts if a['draft'])} drafts")


if __name__ == "__main__":
    main()
