from urllib.parse import urlparse
"""Scoring + routing, the part marketing owns. Runs after plays.py and rewrites site/data.json with:

  icp      : segments, champion titles and buying triggers aggregated from 84 public customer stories
  accounts : + features, fit, product, route, contact plan (who to talk to, who to find)
  leads    : one queue across outbound accounts, inbound (Fireworks repo engagers) and social posts
  scoring  : the model itself (config/scoring.json) so the app can re-score live

Fit / Intent / Product → route is the mixed-motion rule: marketing owns an account until Fit and Product cross the
line where sales takes over. The JS in site/index.html implements the same formulas for the simulator and sliders.
"""
import csv
from pathlib import Path
import json
import re
import urllib.parse
from collections import Counter, defaultdict
from datetime import datetime, timezone

from common import DATA, CONFIG, RAW, SITE, load, save, scrub_money_text

S = load("scoring.json")
TODAY = datetime.now(timezone.utc).date()
OPEN_FAMILIES = re.compile(r"llama|deepseek|qwen|mistral|mixtral|kimi|glm|gemma|nemotron|gpt-oss|phi|whisper|flux|"
                           r"stable diffusion|open|fine-tuned|in-house|custom", re.I)
PERSONA_ORDER = ["vendor", "student_academic", "founder_cto", "ai_leader", "product", "infra_eng"]
SEG_SHORT = {"AI-native startup (<200 people)": "AI-native startup", "AI-native scaleup (200+ people)": "AI-native scaleup",
             "Software company adding AI": "Software co. adding AI", "Enterprise / non-tech": "Enterprise"}


def persona(text, role_hint=None, skip=()):
    t = (text or "").lower()
    for k in PERSONA_ORDER:
        if k in skip:
            continue
        if re.search(S["personas"][k]["rx"], t, re.I):
            return k
    if role_hint in ("integration author", "issue filer"):
        return "infra_eng"
    return None


def intent_age(ds, window=90):
    """Intent's clock: the latest valid date of an event, as days ago. Undated, future-dated or older-than-window events earn nothing."""
    ages = []
    for d in ds or []:
        if not d:
            continue
        d = d if len(d) >= 10 else d + "-15"
        try:
            age = (TODAY - datetime.strptime(d[:10], "%Y-%m-%d").date()).days
        except ValueError:
            continue
        if 0 <= age <= window:
            ages.append((age, d[:10]))
    return min(ages) if ages else None


def days_ago(d):
    if not d:
        return 999
    d = d if len(d) >= 10 else d + "-15"
    try:
        return max(0, (TODAY - datetime.strptime(d[:10], "%Y-%m-%d").date()).days)
    except ValueError:
        return 999


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower().replace(".ai", "").replace("inc", ""))


# ---------------------------------------------------------------- ICP from closed-won stories
def build_icp():
    stories = load(RAW / "icp_stories.json", []) or []
    for r in stories:
        r["segment"] = SEG_SHORT.get(r.get("segment"), r.get("segment") or "Unknown")
        for c in r.get("champion") or []:
            c["persona"] = persona(c.get("title")) or "other"
    seg = Counter(r["segment"] for r in stories)
    by_seg = defaultdict(Counter)
    examples = defaultdict(list)
    for r in stories:
        seen = set()
        for c in r.get("champion") or []:
            p = c["persona"]
            if p in ("vendor", "student_academic"):
                p = "ai_leader" if re.search(r"head|vp|director|chief", c.get("title", ""), re.I) else "other"
            if p in seen:
                continue
            seen.add(p)
            by_seg[r["segment"]][p] += 1
            examples[(r["segment"], p)].append({"name": c.get("name"), "title": c.get("title"), "company": r["customer"],
                                                "vendor": r.get("vendor"), "source": r.get("source")})
    trig = Counter(t for r in stories for t in (r.get("triggers") or []))
    use = Counter(r.get("use_case") or "other" for r in stories)
    open_n = sum(1 for r in stories if any(OPEN_FAMILIES.search(m or "") for m in r.get("models") or []))
    plays = []
    for sg, n in seg.most_common():
        ranked = [p for p, _ in by_seg[sg].most_common() if p != "other"]
        plays.append({"segment": sg, "stories": n, "with_champion": sum(by_seg[sg].values()) and sum(
            1 for r in stories if r["segment"] == sg and r.get("champion")),
                      "personas": [{"persona": p, "label": S["personas"].get(p, {}).get("label", p), "n": by_seg[sg][p],
                                    "examples": examples[(sg, p)][:4]} for p in ranked],
                      "triggers": Counter(t for r in stories if r["segment"] == sg for t in r.get("triggers") or []).most_common(3)})
    return {"stories": len(stories), "with_champion": sum(1 for r in stories if r.get("champion")),
            "fireworks": sum(1 for r in stories if r.get("vendor") == "Fireworks AI"),
            "segments": seg.most_common(), "triggers": trig.most_common(), "use_cases": use.most_common(),
            "open_models_share": round(open_n / len(stories), 2) if stories else 0,
            "by_segment": plays, "rows": stories}


# ---------------------------------------------------------------- account features → scores → route
def features(a, story):
    f, o = a.get("fired", {}), a.get("openrouter") or {}
    ev = {}
    ai = bool(o) or bool({"comp_customer", "comp_code", "fw_code", "vllm_selfhost", "serving_issue", "or_byok_volume", "open_writeup"} & set(f)) or bool(story)
    if ai:
        ev["ai_product"] = ("OpenRouter app" if o else "Named in a customer story" if story else
                            "Runs LLMs in production (its case study or engineering blog)" if "open_writeup" in f else
                            "Production code calls an inference API" if {"comp_code", "fw_code"} & set(f) else "Runs its own model serving")
    pays = bool({"app_pays_bill", "comp_customer", "comp_code", "fw_code"} & set(f))
    if pays:
        ev["pays_inference"] = ("OpenRouter traffic billed to the app (classified from its listing)" if "app_pays_bill" in f else
                                "Named customer of " + ", ".join(sorted({e.get("competitor") or "" for e in a["plays"].get("displace", []) if e.get("kind") == "customer"} - {""}) or ["a competitor"])
                                if "comp_customer" in f else "Code calls a paid inference API")
    openm = o.get("open_share", 0) >= .5 or bool({"vllm_selfhost", "serving_issue", "or_byok_volume", "open_writeup"} & set(f)) or \
        bool(story and any(OPEN_FAMILIES.search(m or "") for m in story.get("models") or []))
    if openm:
        ev["open_models"] = (f"{round(o['open_share'] * 100)}% open-weight tokens" if o.get("open_share", 0) >= .5 else
                             "Self-hosts vLLM / files serving issues" if {"vllm_selfhost", "serving_issue"} & set(f) else
                             next((e["text"] for e in a["plays"].get("workload_match", []) if e.get("signal") == "open_writeup"), "") if "open_writeup" in f else
                             "Open models named in its case study: " + ", ".join((story or {}).get("models") or [])[:60])
    # v4: scale is every token the app pays for, open or closed. Closed-model spend is what post-training on Fireworks moves.
    paid = o.get("bill_owner") == "app" and (o.get("mix_tokens") or o.get("rank_tokens"))
    tok = ((o.get("mix_tokens") or o.get("rank_tokens")) if paid else o.get("open_tokens")) or 0
    band = 3 if tok >= 5e11 else 2 if tok >= 1e11 else 1 if tok >= 1e10 else 0
    if band:  # v2: a competitor case study is not a workload measurement, so it no longer sets scale
        ev["scale"] = f"{tok / 1e9:,.0f}B tokens this month it pays for on OpenRouter" if paid else f"{tok / 1e9:,.0f}B open-model tokens this month"
    # every Fit yes links to the page that set it (v13.1 audit: most standing facts had no clickable source)
    def purl(sigs, kind=None):
        for evs in (a.get("plays") or {}).values():
            for e in evs:
                if e.get("signal") in sigs and e.get("url") and (kind is None or e.get("kind") == kind):
                    return e["url"]
        return None
    osrc, ssrc = o.get("source_url"), (story or {}).get("source")
    if ai:
        ev["ai_product_url"] = (osrc if o else ssrc if story else purl({"open_writeup"}) if "open_writeup" in f and not {"comp_code", "fw_code", "vllm_selfhost", "serving_issue", "or_byok_volume"} & set(f) else purl({"comp_code", "fw_code"}) or next((e["url"] for e in a.get("product_events") or [] if e.get("kind") == "code"), None)
                                if {"comp_code", "fw_code"} & set(f) else purl({"vllm_selfhost", "serving_issue", "or_byok_volume"}))
    if pays:
        ev["pays_inference_url"] = (osrc if "app_pays_bill" in f else purl({"comp_customer"}, "customer") or purl({"comp_customer"}) if "comp_customer" in f
                                    else purl({"comp_code", "fw_code"}))
    if openm:
        ev["open_models_url"] = (osrc if o.get("open_share", 0) >= .5 else purl({"vllm_selfhost", "serving_issue"}) if {"vllm_selfhost", "serving_issue"} & set(f)
                                 else purl({"or_byok_volume"}) or osrc if "or_byok_volume" in f else purl({"open_writeup"}) if "open_writeup" in f and not story else ssrc)
    if band:
        ev["scale_url"] = osrc
    return {"ai_product": ai, "pays_inference": pays, "open_models": openm, "scale_band": band}, ev


OPEN_HOSTS = {"Together AI", "Groq", "DeepInfra", "Baseten", "Modal", "Replicate", "Fireworks"}


def resolve_domains(d):
    """Accounts from free-text GitHub company fields get a verified root domain (src_domains). If that domain is already an
    account, merge into it: one company, one record, before either CRM sees it."""
    R = load(RAW / "domains.json", {}) or {}
    by_dom = {a["domain"].lower(): a for a in d["accounts"] if a.get("domain")}
    keep = []
    for a in d["accounts"]:
        r = R.get(a["key"]) if not a.get("domain") else None
        if r:
            a["identity"] = {"kind": r.get("kind"), "source": r.get("source")}
        if r and r.get("domain") == "fireworks.ai":
            continue  # a Fireworks employee's GitHub profile: internal, never a prospect
        if r and r.get("kind") in ("academic", "individual"):
            continue  # a university or a person's free-text 'company' field: not an account anyone can sell to
        if not a.get("domain") and re.search(r"@\w+.*@|follow me|homeless|graduated|^(re|science|security|theta|llm infra|stealth ai|unnamed.*)$", a["name"].strip(), re.I):
            continue  # junk 'company' strings from GitHub profiles
        if r and r.get("domain"):
            t = by_dom.get(r["domain"])
            if t and t is not a:
                for play, evs in a.get("plays", {}).items():
                    t.setdefault("plays", {}).setdefault(play, []).extend(evs)
                for sid, ds in (a.get("fired") or {}).items():
                    t.setdefault("fired", {}).setdefault(sid, []).extend(ds)
                t.setdefault("people", []).extend(a.get("people") or [])
                t.setdefault("merged_from", []).append(a["name"])
                continue
            a["domain"] = r["domain"]
            if r.get("name"):
                a["name"] = r["name"]
            by_dom[r["domain"]] = a
        keep.append(a)
    d["accounts"] = keep


EXTRA_SIGNALS = ("or_surge", "or_model_switch", "or_model_drop", "incumbent_incident", "jobs_name_stack",
                 "hf_upload", "gh_repo_activity", "blog_ai_post", "new_ai_role", "hn_launch")


def priority_of(fit, intent, product):
    """Score = 0.5 Fit + 0.3 Intent + 0.2 Product. Product reads public footprint until first-party events are wired, and
    most accounts have none, so the score is scaled by 1/0.8 instead of capping everyone at 80. Config: scoring.weights."""
    W = S.get("weights") or {"fit": .5, "intent": .3, "product": .2, "product_measured": True}
    raw = W["fit"] * fit + W["intent"] * intent + W["product"] * product
    return min(100, round(raw if W.get("product_measured", True) else raw / (W["fit"] + W["intent"])))


def pretty_model(slug):
    """'minimax/minimax-m3-20260531' -> 'MiniMax M3'"""
    m = re.sub(r"-\d{8}$|:.*$", "", slug.split("/")[-1])
    caps = {"glm": "GLM", "gpt": "GPT", "oss": "OSS", "deepseek": "DeepSeek", "minimax": "MiniMax", "mimo": "MiMo", "vl": "VL"}
    return " ".join(caps.get(w.lower(), w.upper() if re.match(r"^[vkm]\d", w, re.I) else w if w[:1].isdigit() else w.capitalize()) for w in m.split("-"))


def extra_signals(a, X):
    """Signals and evidence from the scrappier sources. Cleared and rebuilt every run, so re-runs never stack."""
    f = a.setdefault("fired", {})
    for sid in EXTRA_SIGNALS:
        f.pop(sid, None)
    for k in ("trend", "stack", "status_page", "audience", "bundle"):
        a.pop(k, None)
    for play in a.get("plays", {}).values():
        play[:] = [e for e in play if not e.get("x")]
    dom = a.get("domain") or ""
    t = X["or_trends"].get(dom)
    if t:
        a["trend"] = t
        day = t["last_day"]
        if (t.get("growth_7d") or 0) >= .5:
            f["or_surge"] = [day]
            a["plays"].setdefault("go_direct", []).append({"x": 1, "src": "openrouter", "date": day, "url": t["source_url"],
                                                           "text": f"OpenRouter tokens up {round(t['growth_7d'] * 100)}% week over week"})
        for sw in t.get("switch_to") or []:
            f["or_model_switch"] = [day]
            a["plays"].setdefault("go_direct", []).append({"x": 1, "src": "openrouter", "date": day, "url": t["source_url"],
                                                           "text": f"Moved to {pretty_model(sw['model'])}: {round(sw['share_before'] * 100)}% → {round(sw['share_7d'] * 100)}% of tokens in a week"})
        for dr in t.get("dropped") or []:
            f["or_model_drop"] = [day]
            a["plays"].setdefault("go_direct", []).append({"x": 1, "src": "openrouter", "date": day, "url": t["source_url"],
                                                           "text": f"Left {pretty_model(dr['model'])}: {round(dr['share_before'] * 100)}% → {round(dr['share_7d'] * 100)}% of tokens in a week"})
    # Competitor incidents are context only, never intent or outreach triggers.
    jt = X["jobtext"].get(dom)
    if jt:
        a["stack"] = {g: {k: {"title": v["title"], "url": v["url"]} for k, v in terms.items()} for g, terms in jt.items()}
        if jt.get("serving") or jt.get("providers") or jt.get("open_models"):
            f["jobs_name_stack"] = [datetime.now(timezone.utc).strftime("%Y-%m-%d")]
    sp = ((X["status"] or {}).get("accounts") or {}).get(dom)
    if sp:
        a["status_page"] = {"page": sp["page"], "ai_vendors": sp["ai_vendors"]}
    b = X["bundles"].get(dom)
    if b:
        a["bundle"] = b
    a.pop("cloud", None)
    cl = (X.get("cloud") or {}).get(dom)
    if cl:  # where the product runs (its legal page, or DNS inside the cloud's published ranges): the procurement route
        a["cloud"] = cl
    a.pop("gtm", None)
    gt = (X.get("gtm") or {}).get(dom)
    if gt:  # how the account itself sells: motion, pricing model, compliance, community (its own pages)
        gt = json.loads(json.dumps(gt))  # list prices in a quote become "[price]": no prospect money on the page
        for e in [x for k in ("motion", "pricing") for x in (gt.get(k) or {}).get("evidence") or []] + list((gt.get("compliance") or {}).values()):
            e["quote"] = MONEY.sub("[price]", e["quote"])
        a["gtm"] = gt
    a.pop("offers", None)
    if (X.get("offers") or {}).get(dom):  # the model picker in its own docs (src_offers.py): context only
        a["offers"] = X["offers"][dom]
    a.pop("stage", None)
    st = (X.get("stage") or {}).get(dom)
    if st:  # its people on the AI Engineer stage (src_stage.py): contacts, a field play, and what they said. Context only.
        st = json.loads(json.dumps(st))
        for t in st["talks"]:
            for q in t.get("said") or []:
                q["quote"] = MONEY.sub("[price]", q["quote"])
        a["stage"] = st
    sc = X["scale"].get(dom)
    if sc:
        a["audience"] = sc
    for e in (X.get("events") or {}).get(dom) or []:  # dated events from src_events.py, newest first
        f.setdefault(e["sid"], [])
        if e["date"] not in f[e["sid"]]:
            f[e["sid"]].append(e["date"])
            f[e["sid"]].sort(reverse=True)
        a["plays"].setdefault("events", []).append({"x": 1, "src": e["sid"], "date": e["date"], "url": e["url"], "text": e["text"], "signal": e["sid"]})


ENRICH, CFILL, WFIT = {}, {}, {}
FOOT = (load(RAW / "fw_footprint.json", {}) or {}).get("accounts", {})
STAGE = load(RAW / "stage.json", {}) or {}
AUTHORS = load(RAW / "authors.json", {}) or {}
HNMAKERS = load(RAW / "hn_makers.json", {}) or {}  # posted Show HN / Launch HN for its own site (src_hn_makers)
WORKLOADS = {w["id"]: w for w in (load("fireworks_workloads.json", {}) or {}).get("workloads", [])}
BAND = {"core": 3, "strong": 2, "supported": 1}
OPEN_NAMED = re.compile(r"llama|qwen|deepseek|mistral|mixtral|gemma|glm|kimi|gpt-oss|phi-?\d|whisper|nemotron|minimax|vllm|sglang|tgi|tensorrt|gguf|unsloth", re.I)



OFFSITE = {"dropped": []}


def about_company(a, url):
    """Agent evidence from a page that isn't on the company's own domain counts only if that page names the company.
    The quote check proves the quote is on the page, not that the page is about this company (an agent once credited
    Ensera with a workload quoted from taisce.dev). A page that can't be fetched now keeps its earlier verdict."""
    def root(h):
        p = h.lower().removeprefix("www.").split(".")
        return ".".join(p[-3:]) if len(p) > 2 and len(p[-1]) == 2 and p[-2] in ("co", "com") else ".".join(p[-2:])
    dom = a.get("domain") or ""
    host = urllib.parse.urlparse(url or "").netloc
    if not dom or not host or root(host) == root(dom):
        return True
    name = re.sub(r"\s*\(.*?\)", "", a.get("name") or "").strip().lower()
    stem = root(dom).split(".")[0]
    path = re.sub(r"[^a-z0-9]", "", urllib.parse.urlparse(url).path.lower())
    first = (re.findall(r"[a-z0-9]+", name) or [""])[0]
    if any(len(t) >= 4 and t in path for t in {re.sub(r"[^a-z0-9]", "", stem), re.sub(r"[^a-z0-9]", "", name), first}):
        return True  # its own org on GitHub / Hugging Face, or a page about it by name (github.com/diffusionstudio/...)
    from src_enrich import page_text
    text = page_text(url)
    if not text:
        return True
    ok = any(len(t) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text) for t in {name, stem, root(dom)} if t)
    if not ok:
        OFFSITE["dropped"].append((dom, host))
    return ok


def score_inputs(a):
    """Fit inputs are yes / no / unknown, each with the source that set it. Absence of evidence is 'unknown', never 'no'.
    'no' needs an observation (e.g. OpenRouter shows users pay the bill, or the mix is mostly closed models)."""
    ft, ev = a["features"], a["fit_evidence"]
    o, v, hf, hr = a.get("openrouter") or {}, a.get("vendors") or {}, a.get("hf") or {}, a.get("hiring") or {}
    direct = v.get("direct") or []
    if not ft["ai_product"] and hr.get("n_ai"):
        ft["ai_product"], ev["ai_product"] = True, f"Hiring for inference / ML infra ({hr['n_ai']} roles)"
    legal = next((q["url"] for n, q in (v.get("quotes") or {}).items() if n in direct and q.get("url")), None)
    if not ft["ai_product"] and direct:
        ft["ai_product"], ev["ai_product"], ev["ai_product_url"] = True, "Names an AI vendor on its own legal page", legal
    if not ft["pays_inference"] and [x for x in direct if x != "OpenRouter"]:
        ft["pays_inference"], ev["pays_inference"], ev["pays_inference_url"] = True, "Its legal page lists " + ", ".join(x for x in direct if x != "OpenRouter")[:60] + " as a processor", legal
    if not ft["open_models"] and set(direct) & OPEN_HOSTS:
        ft["open_models"], ev["open_models"], ev["open_models_url"] = True, "Its legal page lists " + ", ".join(sorted(set(direct) & OPEN_HOSTS)) + " (open-model hosts)", legal
    if not ft["open_models"] and hf.get("finetunes"):
        ft["open_models"], ev["open_models"], ev["open_models_url"] = True, f"Publishes {hf['finetunes']} open-model fine-tunes on Hugging Face", f"https://huggingface.co/{hf['org']}"
    if not ENRICH:
        ENRICH.update(load(RAW / "enrich.json", {}) or {})
        ENRICH["_rejected"] = (load("enrich_review.json", {}) or {}).get("rejected", {})
    for k, x in (ENRICH.get(a.get("domain") or "") or {}).items():
        if k == "open_models" and not OPEN_NAMED.search(x.get("quote") or ""):
            continue  # an open-models claim has to name the model or the serving engine
        if f"{a.get('domain')}|{k}" in ENRICH["_rejected"]:
            continue  # a person reviewed it and said no
        if not ft[k] and x.get("checked") and about_company(a, x["url"]):  # agent-proposed, accepted only because code found the quote on the page
            host = urllib.parse.urlparse(x["url"]).netloc.removeprefix("www.")
            ft[k], ev[k], ev[k + "_url"], ev[k + "_by"] = True, f"\u201c{x['quote'][:140]}\u201d ({host})", x["url"], "agent"
    ai_pre = ft["ai_product"]  # generic AI evidence before the workload agent classifies it (the approval gate falls back to this)
    if not WFIT:
        WFIT.update(load(RAW / "workload_fit.json", {}) or {})
        WFIT["_yc"] = {c["domain"]: c for c in load(RAW / "yc.json", []) or [] if c.get("checked")}
    wf = WFIT.get(a.get("domain") or "") or {}
    if not wf.get("checked") and a.get("domain") in WFIT["_yc"]:
        wf = WFIT["_yc"][a["domain"]]  # the company's own description on its YC page, quote checked on that page
    if wf.get("checked") and wf.get("url") and not about_company(a, wf["url"]):
        wf = {}  # the quote is real, but on a page about a different company
    if wf.get("checked") and not scrub_money_text(wf.get("quote") or ""):
        wf = {}  # the only quote is about money (a raise, a founder's revenue record): not evidence of what it runs
    a.pop("workload", None)
    if wf.get("checked") and (wf["workload"] in WORKLOADS or wf["workload"] == "other_ai"):
        w = WORKLOADS.get(wf["workload"])
        ft["ai_product"] = True
        ft["workload_band"] = BAND[w["tier"]] if w else 1
        host = urllib.parse.urlparse(wf["url"]).netloc.removeprefix("www.")
        ev["ai_product"] = f"{w['name'] if w else 'An AI product outside the workloads Fireworks has proof for'}: \u201c{wf['quote'][:120]}\u201d ({host})"
        ev["ai_product_url"], ev["ai_product_by"] = wf["url"], "agent"  # Sonnet classified the workload; code checked the quote
        if w:
            a["workload"] = {"id": w["id"], "name": w["name"], "tier": w["tier"], "why": w.get("why_fireworks"), "opener": w.get("opener"),
                             "proof": list({x["customer"]: x for x in w.get("proof", [])}.values())[:4], "also": [WORKLOADS[x]["name"] for x in wf.get("also") or [] if x in WORKLOADS]}
    elif WORKLOADS:
        ft["workload_band"] = 1 if ft["ai_product"] else 0  # generic AI evidence only: the workload is still unknown
    tr = next((e for e in a.get("product_events") or [] if e["kind"] in ("pr", "issue")
               and re.search(r"train|\brl\b|rl-|fine-?tun|\blora\b|\bsft\b|\bgrpo\b|reward", e["text"], re.I)), None)
    if not ft["open_models"] and tr:  # training on Fireworks means training an open model
        ft["open_models"], ev["open_models"], ev["open_models_url"] = True, "Trains open models on Fireworks: " + tr["text"][:110], tr["url"]
    stack, sp, bd, au = a.get("stack") or {}, a.get("status_page") or {}, a.get("bundle") or {}, a.get("audience") or {}
    first = lambda g: next(iter((stack.get(g) or {}).items()), (None, None))
    prov = [p for p in (stack.get("providers") or {}) if p != "OpenRouter"]
    if not ft["pays_inference"] and sp.get("ai_vendors"):
        ft["pays_inference"], ev["pays_inference"] = True, "Its status page lists " + ", ".join(sp["ai_vendors"]) + " as a dependency"
    if not ft["pays_inference"] and bd and not bd.get("byok_picker") and [p for p in bd["providers"] if p != "OpenRouter"]:
        ft["pays_inference"], ev["pays_inference"] = True, "Its web app calls " + ", ".join(p for p in bd["providers"] if p != "OpenRouter")
    if not ft["pays_inference"] and prov:  # v2: a job post naming a provider is a hint, not a bill
        k, j = first("providers")
        ev["pays_hint"] = f"Job post asks for {', '.join(prov[:3])} ({j['title'][:50]})"
    if not ft["open_models"] and (stack.get("serving") or stack.get("open_models")):
        names = list(stack.get("serving") or {}) + list(stack.get("open_models") or {})
        j = (stack.get("serving") or stack.get("open_models"))[names[0]]
        ft["open_models"], ev["open_models"] = True, f"Job post asks for {', '.join(names[:3])} ({j['title'][:50]})"
    if not ft["ai_product"] and (stack.get("serving") or prov or stack.get("training")):
        ft["ai_product"], ev["ai_product"] = True, "Hiring engineers for its own models or inference stack"
    if not SCALEF:
        SCALEF.update(load(RAW / "scale.json", {}) or {})
    sf = SCALEF.get(a.get("domain") or "") or {}
    if not ft["scale_band"] and sf.get("checked") and f"{a.get('domain')}|scale" not in ENRICH["_rejected"] and about_company(a, sf.get("url")):
        tok = sf["tokens_month"]  # the company's own published usage figure, quote and number checked by code (src_scale)
        band = 3 if tok >= 5e11 else 2 if tok >= 1e11 else 1 if tok >= 1e10 else 0
        per = {"day": "a day", "week": "a week", "month": "a month", "year": "a year"}[sf["period"]]
        big = lambda x: next((f"{x / d:,.3g}{u}" for d, u in ((1e12, "T"), (1e9, "B"), (1e6, "M")) if x >= d), f"{x:,.0f}")
        what = (f"Publishes its own usage: {big(sf['quantity'])} {sf['unit'].replace('ai_tasks', 'AI tasks')} {per} ({sf['published']})"
                + ("" if sf["unit"] == "tokens" else f", counted at {sf['tokens_per_request']} tokens each (a floor): {big(tok)} tokens a month"))
        if band:
            ft["scale_band"] = band
            ev["scale"], ev["scale_url"], ev["scale_by"] = what, sf["url"], "agent"
        else:  # measured, but under the first band at the floor conversion: context, scale stays unknown rather than no
            ev["scale_hint"] = what + ". Under the 10B band at that floor"
    if not ft["scale_band"] and not a.get("openrouter") and ((au.get("tranco_rank") or 1e9) <= 50000 or ((au.get("app_store") or {}).get("ratings") or 0) >= 10000):
        # v13.1: an audience is not inference volume. It is shown as context and leaves scale unknown (so the account is
        # queued to find a measured token or request figure); it never earns scale points on its own.
        ev["scale_hint"] = (f"Audience only, not volume: top {au['tranco_rank']:,} site worldwide (Tranco). Needs a measured token or request figure" if (au.get("tranco_rank") or 1e9) <= 50000
                            else f"Audience only, not volume: {au['app_store']['ratings']:,} App Store ratings. Needs a measured token or request figure")
    if "_stale" not in ENRICH:  # quotes a scheduled re-check (recheck.py) could no longer find: withheld until found again
        ENRICH["_stale"] = {f"{d}|{k}" for d, v in (load(RAW / "recheck.json", {}) or {}).items() for k in ((v.get("quotes") or {}).get("stale") or [])}
    for k in ("ai_product", "pays_inference", "open_models"):  # a reviewed rejection overrides every source, code or agent
        if ft[k] and (f"{a.get('domain')}|{k}" in ENRICH["_rejected"] or f"{a.get('domain')}|{k}" in ENRICH["_stale"]):
            ft[k] = False
            ev.pop(k, None), ev.pop(k + "_url", None), ev.pop(k + "_by", None)
            if k == "ai_product":
                ft["workload_band"] = 0
                a.pop("workload", None)
    st = {}
    st["ai_product"] = ("yes", ev.get("ai_product")) if ft["ai_product"] else ("unknown", None)
    if ft["pays_inference"]:
        st["pays_inference"] = ("yes", ev.get("pays_inference"))
    elif o.get("bill_owner") in ("end_users", "gateway"):
        st["pays_inference"] = ("no", "OpenRouter shows its users bring their own keys")
    else:
        st["pays_inference"] = ("unknown", ev.get("pays_hint"))
    if ft["open_models"]:
        st["open_models"] = ("yes", ev.get("open_models"))
    elif o.get("models"):
        st["open_models"] = ("no", f"{round((o.get('open_share') or 0) * 100)}% open-weight tokens on OpenRouter")
    else:
        st["open_models"] = ("unknown", None)
    if ft["scale_band"]:
        st["scale"] = ("yes", ev.get("scale"))
    elif o.get("models"):
        st["scale"] = ("no", "Under 10B tokens a month on OpenRouter")
    else:
        st["scale"] = ("unknown", ev.get("scale_hint"))
    a["inputs"] = {k: {"state": x[0], "evidence": x[1], "url": ev.get(k + "_url") if x[0] == "yes" else None,
                       "by": (ev.get(k + "_by") or "code") if x[0] == "yes" else None} for k, x in st.items()}
    a["fit"] = fit_of(ft)
    gate(a, ft, ai_pre)
    F = S["fit"]
    AP = F["ai_product"]["points"]
    pts = {"ai_product": AP[-1] if isinstance(AP, list) else AP, "pays_inference": F["pays_inference"]["points"],
           "open_models": F["open_models"]["points"], "scale": F["scale"]["points"][-1]}
    a["fit_known"] = sum(1 for x in st.values() if x[0] != "unknown")
    got = {"ai_product": ai_points(ft), "pays_inference": F["pays_inference"]["points"] * ft["pays_inference"],
           "open_models": F["open_models"]["points"] * ft["open_models"], "scale": F["scale"]["points"][ft["scale_band"]]}
    a["fit_ceiling"] = sum(pts[k] if x["state"] in ("unknown", "pending") else got[k] for k, x in a["inputs"].items())
    if WORKLOADS and a["inputs"]["ai_product"]["state"] == "yes" and ft.get("workload_band", 0) < 3:
        a["fit_ceiling"] += pts["ai_product"] - ai_points(ft)  # the workload itself is still unclassified: room to rise


APPROVALS = {}


def _off(ft, k, ai_pre):
    if k == "scale":
        ft["scale_band"] = 0
    elif k == "ai_product":
        ft["ai_product"], ft["workload_band"] = ai_pre, (1 if ai_pre else 0)
    else:
        ft[k] = False


def gate(a, ft, ai_pre):
    """Approval gate. A fact the research agent found (code already checked its quote) is decisive when the account clears
    the Fit cut with it and not without it. A decisive agent fact scores nothing until a person approves it
    (config/approvals.json; Slack in production). It stays on the page as "awaiting approval" with the points it would add."""
    if not APPROVALS:
        APPROVALS.update({k: v for k, v in (load("approvals.json", {}) or {}).items() if not k.startswith("_")} or {"_": {}})
    cut, dom = S["fit_cut"], a.get("domain") or ""
    ag = [k for k, x in a["inputs"].items() if x.get("by") == "agent"]
    if not ag or a["fit"] < cut or a.get("existing_customer") or (a.get("vendors") or {}).get("fireworks"):
        return  # customers aren't leads: nothing to approve
    ft0 = dict(ft)
    for k in ag:
        _off(ft0, k, ai_pre)
    if fit_of(ft0) >= cut:
        return  # clears the cut on code-found facts alone: agent facts add rank, not eligibility
    for k in ag:
        ap = APPROVALS.get(f"{dom}|{k}") or {}
        if ap.get("status") == "approved":
            a["inputs"][k]["approved"] = {"by": ap.get("by"), "at": ap.get("at")}
            continue
        one = dict(ft)
        _off(one, k, ai_pre)
        a["inputs"][k].update(state="pending", would_add=fit_of(ft) - fit_of(one))
        _off(ft, k, ai_pre)
    a["fit"] = fit_of(ft)
    a["pending_approval"] = [f"{dom}|{k}" for k in ag if a["inputs"][k]["state"] == "pending"]


def health(accounts):
    """Data-integrity checks: what would break a CRM write or mislead a score."""
    from collections import Counter as C
    names = C(norm(a["name"]) for a in accounts)
    doms = C((a.get("domain") or "").lower() for a in accounts if a.get("domain"))
    cut = S["fit_cut"]
    return {
        "n": len(accounts),
        "no_domain": [a["key"] for a in accounts if not a.get("domain")],
        "dup_names": sorted(n for n, c in names.items() if c > 1),
        "dup_domains": sorted(d for d, c in doms.items() if c > 1),
        "coverage": {k: dict(C(a["inputs"][k]["state"] for a in accounts)) for k in ("ai_product", "pays_inference", "open_models", "scale")},
        "enrich_next": [a["key"] for a in sorted(accounts, key=lambda a: -a["fit_ceiling"])
                        if a["fit"] < cut <= a["fit_ceiling"] and a.get("domain") and not a.get("existing_customer")][:25],
        "stale": [a["key"] for a in accounts if a["route"] in ("white_glove_pre", "nurture") and not (a.get("openrouter"))
                  and (days_ago(a.get("last_signal")) if a.get("last_signal") else 999) > 180],
    }


def ai_points(ft):
    """'Runs a workload Fireworks wins' is graded by the proof behind the workload: core 30 / strong 20 / any AI product 10."""
    P = S["fit"]["ai_product"]["points"]
    if not isinstance(P, list):
        return P * ft["ai_product"]
    return P[ft.get("workload_band", 1 if ft["ai_product"] else 0)]


def fit_of(ft):
    F = S["fit"]
    return (ai_points(ft) + F["pays_inference"]["points"] * ft["pays_inference"]
            + F["open_models"]["points"] * ft["open_models"] + F["scale"]["points"][ft["scale_band"]])


def route_of(fit, intent, product, partner=False, customer=False, hand_raise=False, signed_up=False, sales_signal=False):
    """Lifecycle state is explicit (signed_up, sales_signal), not inferred from points. Product points still rank."""
    cut, act = S["fit_cut"], S["product"]["activation_threshold"]
    if customer:
        return "expansion"
    if partner:
        return "partner"
    if fit >= cut and (sales_signal or product >= act or hand_raise):
        return "sales_now"
    if hand_raise:
        return "hand_raise"
    if fit >= cut and not signed_up:
        return "white_glove_pre" if intent >= S["white_glove_intent"] else "nurture"
    if fit >= cut:
        return "activate"
    if sales_signal or product >= act:
        return "whale_watch"
    if signed_up:
        return "self_serve"  # already building on Fireworks below the cut: product-led onboarding, sales at the activation threshold
    if fit >= S["nurture_fit"] or intent >= S["nurture_intent"]:
        return "nurture"
    return "self_serve"


def contact_plan(a, icp_seg):
    """Rank known people into champion (hands on the inference stack) / economic buyer; name the titles still missing."""
    known = []
    for p in a["people"]:
        hint = p.get("role_hint") or ("issue filer" if p.get("play") == "serving_pain" else None)
        if p.get("role_hint") == "researched (cited)":  # evidence text describes the person; it can name other companies
            ps = persona((p.get("evidence") or {}).get("text"), hint, skip=("vendor", "student_academic"))
        else:
            ps = persona(p.get("bio"), hint)
        if ps in ("vendor", "student_academic"):
            continue
        role = "economic" if ps in ("founder_cto", "ai_leader") else "champion" if ps in ("infra_eng",) or p.get("role_hint") in ("integration author",) or p.get("play") == "serving_pain" else "other"
        if p.get("role_hint") == "integration author" or p.get("play") == "serving_pain":
            role = "champion" if ps != "founder_cto" else "economic"
        known.append({"name": p["name"], "handle": p.get("handle"), "persona": ps, "role": role,
                      "why": p.get("evidence", {}).get("text"), "url": p.get("evidence", {}).get("url"),
                      "github": p.get("github"), "twitter": p.get("twitter")})
    known.sort(key=lambda k: {"champion": 0, "economic": 1}.get(k["role"], 2))
    have = {k["role"] for k in known}
    seg = next((s for s in icp_seg if s["segment"] == a["segment"]), icp_seg[0] if icp_seg else None)
    find = []
    if seg:
        for p in seg["personas"]:
            role = "economic" if p["persona"] in ("founder_cto", "ai_leader") else "champion"
            if role in have or any(f["role"] == role for f in find):
                continue
            q = f'{ {"founder_cto": "CTO", "ai_leader": "Head of AI", "infra_eng": "ML infrastructure engineer", "product": "Head of Product"}.get(p["persona"], p["label"]) } {a["name"]}'
            find.append({"role": role, "persona": p["persona"], "label": p["label"],
                         "basis": f'{p["n"]} of {seg["stories"]} {seg["segment"]} stories quoted this persona',
                         "search": "https://www.linkedin.com/search/results/people/?" + urllib.parse.urlencode({"keywords": q})})
    return {"known": known[:6], "find": find[:2]}


OPEN_OVERRIDE = ("inclusionai/ling", "microsoft/wizardlm")
CLOSED_LABS = {"openai", "anthropic", "google", "x-ai", "qwen", "inception", "poolside", "meta", "upstage", "aion-labs", "typesafe"}
HIRE_RX = re.compile(r"inference|infra|platform|serving|ml engineer|machine learning|llm|ai engineer|applied ai|gpu|model", re.I)
COMP = ("together", "groq", "deepinfra", "baseten", "replicate", "openrouter", "fireworks")


def enrich(accounts):
    """Website map, hiring, Fireworks catalog match, and the account brief. Hiring for inference/ML infra adds Intent;
    a site that names a competitor inference provider or open models adds Fit evidence."""
    import src_fwcatalog as fwc
    site = load(RAW / "site.json", {}) or {}
    jobs = load(RAW / "jobs.json", {}) or {}
    briefs = load(RAW / "briefs.json", {}) or {}
    import glob as _g, os as _o  # pick up briefs from a run still in progress (researched beats evidence-only)
    for f in sorted(_g.glob(str(RAW / "llm" / "brief_v2_*.json")), key=lambda f: "_r_" in f):
        k = _o.path.basename(f)[len("brief_v2_x_"):-5]
        b = json.loads(Path(f).read_text())
        if isinstance(b, dict) and b.get("verdict"):
            b.setdefault("mode", "researched" if "_r_" in f else "evidence-only")
            briefs[k] = b
    hw = S["intent"].get("hiring_weight", 15)
    for a in accounts:
        a.pop("intent_base", None)
        a["intent"] = intent_of(a)  # recomputed from today's date and the current config every run, not carried over
        a.get("fired", {}).pop("hiring_ai_infra", None)
        for k in ("web", "hiring", "vendors", "hf", "way_in", "brief", "draft"):  # rebuilt below from current raw data only
            a.pop(k, None)
        w = site.get(a.get("domain") or "")
        if w:
            a["web"] = {"pages": w["pages"], "sections": sorted(w["sections"]), "providers": sorted(w["providers"]),
                        "provider_quotes": {p: {"q": v["quote"][:180], "url": v["url"]} for p, v in w["providers"].items() if p in COMP},
                        "open_models": w["open_models"][:6], "compliance": sorted(w["compliance"]), "contact_sales": w["contact_sales"],
                        "paid_plans": w["paid_plans"], "llms_txt": w["llms_txt"], "last_ship": w["last_ship"]}
            # a provider named in nav or a comparison page ("OpenRouter alternatives") is not a bill they pay
            comp = [p for p in w["providers"] if p in COMP and p != "openrouter"
                    and not re.search(r"alternative|\bvs\b|compare", w["providers"][p].get("quote", ""), re.I)]
            if comp and not a["features"].get("pays_inference"):  # v2: naming a provider shows compatibility, not who pays
                a["fit_evidence"]["pays_hint"] = "Website names " + ", ".join(comp)
            oq = w.get("open_model_quotes") or {}
            if oq and not a["features"].get("open_models") and f"{a.get('domain')}|open_models" not in ENRICH.get("_rejected", {}):  # quoted, in product context (src_site filters frameworks and comparisons)
                m0, q0 = next(iter(oq.items()))
                host = urllib.parse.urlparse(q0["url"]).netloc.removeprefix("www.")
                a["fit_evidence"]["open_models"] = f"\u201c{q0['quote'][:140]}\u201d ({host})"
                a["fit_evidence"]["open_models_url"] = q0["url"]
                a["features"]["open_models"] = True
            a["fit"] = fit_of(a["features"])
        j = jobs.get(a.get("domain") or "")
        if j and j.get("total_jobs"):
            roles = [r for r in j.get("ai_roles") or [] if HIRE_RX.search(r["title"])]
            a["hiring"] = {"total": j["total_jobs"], "board": j.get("ats"), "roles": roles[:6], "n_ai": len(roles)}
            if roles:
                a["intent"] = min(100, a["intent"] + hw)
                a.setdefault("fired", {})["hiring_ai_infra"] = [datetime.now(timezone.utc).strftime("%Y-%m-%d")]
        for m in (a.get("openrouter") or {}).get("models") or []:
            # OpenRouter's hugging_face_id is missing for some open releases (Ling, WizardLM): override by known prefix.
            if not m.get("open_weight") and m["model"].startswith(OPEN_OVERRIDE):
                m["open_weight"] = True
            if m.get("open_weight"):
                m["fw"], m["fw_slug"] = fwc.match(m["model"])
            else:
                m["fw"] = "closed" if m["model"].split("/")[0] in CLOSED_LABS else "unknown"
        b = briefs.get(a["key"])
        if b:
            b = json.loads(re.sub(r"\b(the |its |this )?(evidence )?packet('s)?\b", lambda m: "our data" if m.group(1) or m.group(2) else "data", json.dumps(b)))
            a["brief"] = clean_brief(b)
            fix_coverage_claims(a)
        a["route"] = route_of(a["fit"], a["intent"], a["product"], a["partner"], a["existing_customer"], signed_up=signed_up(a))
        a["priority"] = priority_of(a["fit"], a["intent"], a["product"])


SCALE = {"none": 0, "small": 0, "growing": 1, "large": 2}


DOM_INDEX = {}


def triage(leads, acc_by):
    """Inbound triage agent's FACTS -> the same Fit math and the same route rule as every account. The agent never routes."""
    T = load(RAW / "inbound.json", {}) or {}
    DOM_INDEX.clear()
    DOM_INDEX.update({x["domain"]: x for x in acc_by.values() if x.get("domain")})
    for l in leads:
        t = T.get(l["id"])
        if not t:
            continue
        p, c = t.get("person") or {}, t.get("company") or {}
        role, hand = t.get("role"), bool(t.get("hand_raise"))
        dom = (p.get("domain") or "").lower().removeprefix("www.") or None
        acct = (acc_by.get(dom) or DOM_INDEX.get(dom)) if dom else None
        if acct:
            fit = acct["fit"]
        else:
            fit = fit_of({"ai_product": bool(c.get("ai_product")), "pays_inference": bool(c.get("pays_inference")),
                          "open_models": bool(c.get("open_models")), "scale_band": SCALE.get(c.get("scale"), 0)})
        if role in ("not_a_fit", "user") or t.get("identified") == "no":
            r = "hand_raise" if hand and role == "user" else "self_serve"
            fit = 0  # their employer's fit doesn't count when this person isn't buying or building for it
        elif role == "partner" or (acct and acct.get("partner")):
            r = "partner"
        else:
            r = route_of(fit, l["intent"], l["product"], False, bool(acct and acct.get("existing_customer")), hand,
                         signed_up=l["product"] >= 10 and l["kind"] == "post")
        l["triage"] = {"identified": t.get("identified"), "name": p.get("name"), "title": p.get("title"), "company": p.get("company"),
                       "domain": dom, "proof_url": p.get("proof_url"), "what": no_money(c.get("what") or ""),
                       "facts": {k: c.get(k) for k in ("ai_product", "pays_inference", "open_models")} | {"scale": c.get("scale")},
                       "evidence": [no_money(e) for e in (c.get("evidence") or [])[:4]], "role": role, "role_why": no_money(t.get("role_why") or ""),
                       "decision_maker": t.get("decision_maker"), "signal": no_money(t.get("signal") or ""), "hand_raise": hand,
                       "next_step": re.split(r"(?<=[.!?])\s+", no_money(t.get("next_step") or ""))[0]}
        l["fit"], l["route"] = fit, r
        if acct:
            l["account"] = acct["key"]
        if p.get("company"):
            l["company"] = p["company"]
        l["priority"] = priority_of(fit, l["intent"], l["product"]) + (30 if hand else 0)
        l["why"] = {"buyer": "Can buy", "champion": "Builds on inference", "partner": "Partner, not a buyer", "user": "Individual user",
                    "not_a_fit": "Not a fit"}.get(role, l.get("why"))


NOT_BUYERS = (load("not_buyers.json", {}) or {}).get("accounts", {})


def team_of(l, a=None):
    nb = NOT_BUYERS.get((a or {}).get("domain") or "")
    if nb and not (a or {}).get("existing_customer"):
        return nb["lane"]  # reviewed: sells inference, a channel, or a nonprofit. Owned by the relationship team, never AE/SDR pipeline
    if l.get("triage") and l["route"] not in ("self_serve",):
        r = l["route"]
        if r == "partner":
            return "partnerships"
        if r in ("white_glove_pre", "sales_now", "hand_raise"):
            return "white_glove" if r != "hand_raise" else "sdr_ai_native"
        if (a and a.get("existing_customer")) or r == "expansion":
            return "am"
        if (l.get("fit") or 0) < S["fit_cut"]:
            return "marketing"  # below the cut and no hand-raise: same rule as accounts, a person doesn't skip the Fit cut
        return "sdr_ai_native" if not a or "AI-native" in (a.get("segment") or "") else "sdr_enterprise"
    if l["kind"] == "champion":
        return "white_glove" if l.get("fresh") else "sdr_ai_native"
    if l["kind"] == "account" and a is not None and not a.get("domain") and not a.get("existing_customer"):
        return "identity"  # can't match a CRM record or a signup, so no lane (self-serve included) means anything yet
    if l["kind"] == "account" and a is not None and (a.get("vendors") or {}).get("fireworks"):
        return "am"  # already lists Fireworks as a processor (even as a backup): an account-team conversation, not activation
    if l["route"] == "activate":
        return "activation"  # high fit and already building on Fireworks: an AI Field Engineer gets them to the activation event
    if l["route"] == "self_serve" and a is not None and (a.get("plays") or {}).get("workload_match") and not a.get("signed_up"):
        return "marketing"  # net-new by workload: no signup to onboard yet, so it's an ABM workload campaign, not self-serve
    if l["route"] == "self_serve":
        return "self_serve"
    if l["kind"] == "post":
        return "devrel"
    if l["kind"] == "person":
        return "lifecycle"
    if (a and (a.get("existing_customer") or (a.get("vendors") or {}).get("fireworks"))) or l["route"] == "expansion":
        return "am"  # its own legal page lists Fireworks: a relationship to check with the account team, not a cold lead
    if l["route"] == "partner":
        return "partnerships"
    if l["route"] in ("white_glove_pre", "sales_now"):
        return "white_glove"
    # v2 policy, explicit instead of a fallback: SDRs only get outbound accounts that are worth a rep's time and can be worked
    if a is not None and not a.get("domain"):
        return "identity"  # no confirmed domain: can't match a CRM record, so it waits for identity review
    if l["route"] == "nurture" and (a or {}).get("fit", 0) >= S["fit_cut"]:
        return "sdr_ai_native" if "AI-native" in ((a or {}).get("segment") or "") else "sdr_enterprise"
    if l["route"] == "nurture":
        return "marketing"  # Fit below the cut: marketing nurture (ads, content, lifecycle), not SDR work
    return "self_serve"


MONEY = re.compile(r"(\$|US\$|USD\s?)\s?\d[\d,.]*\s?(k|m|b|bn|million|billion)?\b|\b\d+(\.\d+)?\s?(million|billion) (in )?(revenue|arr|funding|raised)", re.I)


def no_money(t):
    """Prospect money talk (revenue, funding sizes, bills) stays out of the app: drop those sentences, keep the rest."""
    if not isinstance(t, str) or not MONEY.search(t):
        return t
    keep = [x for x in re.split(r"(?<=[.;!?])\s+", t) if not MONEY.search(x)]
    return " ".join(keep).strip()


def coverage_share(a):
    """Share of open-weight OpenRouter tokens on models Fireworks lists (exact or another build). Same math as the app."""
    ms = [m for m in (a.get("openrouter") or {}).get("models") or [] if m.get("open_weight")]
    tot = sum(m.get("tokens") or 0 for m in ms)
    return sum(m.get("tokens") or 0 for m in ms if m.get("fw") in ("exact", "variant")) / tot if tot else None


COVER_CLAIM = re.compile(r"[,;]?\s*(and )?(most|the bulk|majority) of (that|the|its|this) [^.;]*?(fireworks)[^.;]*", re.I)


def fix_coverage_claims(a):
    """A brief may not claim 'most of the volume is on Fireworks' when the app's own coverage number says otherwise."""
    b, sh = a.get("brief"), coverage_share(a)
    if not b or sh is None or sh >= 0.5:
        return
    for k in ("reason", "read", "angle"):
        if b.get(k) and COVER_CLAIM.search(b[k]):
            b[k] = COVER_CLAIM.sub("", b[k]).rstrip(" ,;") + f". Fireworks lists models covering {round(sh * 100)}% of its open-model volume."
            b[k] = re.sub(r"\.\.", ".", b[k])


def clean_brief(b):
    for k in ("reason", "read", "angle"):
        if k in b:
            b[k] = no_money(b[k])
    # a traffic snapshot is context, not a change: it isn't a why-now
    snap = lambda n: "openrouter.ai" in (n.get("url") or "") and re.search(r"tokens|traffic|open-weight|share|%", n.get("fact", ""), re.I) and not re.search(r"launch|added|switched|moved|new|grew|doubled", n.get("fact", ""), re.I)
    b["why_now"] = [dict(n, fact=no_money(n.get("fact", ""))) for n in b.get("why_now") or [] if no_money(n.get("fact", "")) and not snap(n)]
    for w in b.get("who") or []:
        w["why"] = no_money(w.get("why", ""))
    b["new_facts"] = [dict(n, fact=no_money(n.get("fact", ""))) for n in b.get("new_facts") or [] if isinstance(n, dict) and no_money(n.get("fact", ""))]
    b["risks"] = [no_money(r) if isinstance(r, str) else r for r in b.get("risks") or [] if not isinstance(r, str) or no_money(r)]
    return b


SIGDEFS = {}


def intent_of(a):
    """v2: only dated account events count. Standing facts (model mix, case studies, regulation, outages) are Fit or context."""
    half = S["intent"]["half_life_days"]
    ctx = set(S["intent"].get("context_only", [])) | set(S["intent"].get("product_only", []))
    it = 0.0
    fam = {sid: f for f, ids in S["intent"].get("families", {}).items() for sid in ids}
    best = {}
    win = S["intent"].get("window_days", 90)
    for sid, ds in (a.get("fired") or {}).items():  # within a family only the strongest decayed signal counts
        if sid in fam and (ag := intent_age(ds, win)):
            w = (SIGDEFS.get(sid) or {}).get("weight", 0) * 0.5 ** (ag[0] / half)
            if w > best.get(fam[sid], (None, -1))[1]:
                best[fam[sid]] = (sid, w)
    keep = {v[0] for v in best.values()}
    for sid, ds in (a.get("fired") or {}).items():
        if sid == "hiring_ai_infra" or sid in ctx or (sid in fam and sid not in keep):
            continue
        ag = intent_age(ds, win)
        if not ag:
            continue  # undated, future or outside the window: context, not Intent
        w = (SIGDEFS.get(sid) or {}).get("weight", 0)
        it += w * 0.5 ** (ag[0] / half)
    return min(100, round(it * 2))


def public_footprint(a):
    """Public signs of building on Fireworks: their code calls it, they filed an issue / PR on a Fireworks repo, or they say so.
    Earns Product points and the "Uses Fireworks, unlisted" view. It is NOT a signup: anyone can push code that names an API."""
    return "fw_code" in (a.get("fired") or {}) or any(e["kind"] in ("pr", "issue") for e in a.get("product_events") or []) or any("Says publicly" in e for e in a.get("product_evidence") or [])


def signed_up(a):
    """v13.1: signup is a first-party state (a Fireworks org record), never inferred from public artifacts. Until the product
    events are wired nothing sets it, so no account is routed to onboarding or activation on public evidence alone."""
    return bool(a.get("fw_org_id"))


# ---------------- ways in: first-party warmth, champion moves, shared investors, and the Pathfinder agent's buying center
# Fireworks' cap table (Series A Benchmark 2024; B Sequoia 2024; C Lightspeed/Index/Evantic 2025-10; D Atreides/Index/TCV 2026-07)
FW_INVESTORS = {"benchmark": "Benchmark", "sequoia": "Sequoia", "lightspeed": "Lightspeed", "index ventures": "Index Ventures",
                "evantic": "Evantic", "nvidia": "NVIDIA", "nventures": "NVIDIA", "amd": "AMD", "mongodb": "MongoDB", "databricks": "Databricks",
                "atreides": "Atreides", "tcv": "TCV", "20vc": "20VC", "bessemer": "Bessemer", "menlo": "Menlo Ventures"}
FW_CUST_RX = re.compile(r"notion|cursor|anysphere|quora|uber|doordash|upwork|sourcegraph|cresta|genspark|factory|gumloop|heidi|vercel|"
                        r"zeta global|trilogy|sentient|radpair|phylo|paper instruments|samsung|verizon", re.I)
INFRA_TITLE = re.compile(r"inference|infra|platform|ml\b|machine learning|\bai\b|cto|chief technology|research|engineer", re.I)  # within a path, the person nearest the models first
PATH_RANK = {"champion": 0, "engaged": 1, "alum": 2, "builder": 3, "hiring": 4, "community": 5, "core": 5.5, "founder": 6, "exec": 7, "find": 8}
PATH_LABEL = {"champion": "Shipped on Fireworks before", "engaged": "Already touched Fireworks", "alum": "Worked at a Fireworks customer",
              "builder": "Owns their inference stack", "hiring": "Hiring manager", "community": "Speaks or maintains in AI infra", "core": "Engineer on its own code",
              "founder": "Founder or CTO, cold", "exec": "Executive: signs, not the first call", "find": "Role to find"}
# Who to call first depends on size (Fireworks' customer stories, data/raw/entry_playbook.json): at <=20 people the
# founder is the user and the buyer, so a founder ranks with the builders; above that the hands-on owner goes first.
ENTRY = load(RAW / "entry.json", {}) or {}
FWC = load(RAW / "fw_commits.json", {}) or {}  # Fireworks in the account's own git history (src_fw_commits)
FIRMO = load(RAW / "firmo.json", {}) or {}
from src_github import profile  # cached GitHub profiles: the title a commit author gives themselves
ORGPPL = load(RAW / "org_people.json", {}) or {}  # engineers on the company's own GitHub org (src_org_people)
CODEOWN = load(RAW / "code_owners.json", {}) or {}  # engineers whose commits touch model/provider code (src_code_owners)
PAPERS = load(RAW / "papers.json", {}) or {}  # in-house model-team authors by paper affiliation (src_papers)
ROLE = re.compile(r"engineer|developer|swe\b|founder|\bcto\b|\bceo\b|chief|research(er)?\b.*\w|scientist|lead\b|head\b|architect|"
                  r"technical staff|\bmts\b|staff\b|manager|director|president|\bvp\b|officer|owner|maintainer|maker|partner|principal|creator|fundador|inhaber|diret|leader|member|\bcio\b|\bcoo\b|insinööri|showrunner", re.I)
ABBR = {"swe": "Software Engineer", "mts": "Member of Technical Staff", "sde": "Software Engineer", "mle": "ML Engineer"}


def bio_title(bio):
    """'SWE @ Letta', 'Head of Post-Training at Nous' -> the title the person gives themselves."""
    m = re.match(r"^\s*([A-Za-z][\w &/+-]{1,40}?)\s*(@|\bat\b)\s*\w", bio or "")
    if not m or re.search(r"\b(i|my|love|building|ex|former|prev)\b", m.group(1), re.I):
        return ""
    t = m.group(1).strip(" ,-")
    return ABBR.get(t.lower(), t)


def clean_role(t):
    """The verifier's role_title carries its notes: 'AI Research Scientist at Zoom ("Since May 2024...")' -> 'AI Research Scientist'."""
    if not t or re.match(r"\s*(no (formal )?(job )?title|joined|now building|building|i'?m)\b", t, re.I):
        return ""
    t = re.split(r"\s[(\[]|;|\. |\s[—–-]\s|\s·\s", t)[0]
    t = re.sub(r"^\s*(currently|now|current)\s+", "", t, flags=re.I)
    t = re.sub(r"\s*(\bat\b|@|,)\s*\S.*$", "", t).strip(" ,.:")
    t = t[:1].upper() + t[1:]
    t = re.sub(r"\s+(of|for|in)$", "", t)
    ok = ROLE.search(t)
    return ABBR.get(t.lower(), t) if ok and len(t) <= 50 else ""


NONTECH = re.compile(r"product|growth|marketing|sales|business|partnership|revenue|operations|people|communications|finance|legal|brand", re.I)
TECHT = re.compile(r"engineer|cto|chief technology|ml\b|machine learning|\bai\b|infra|research|architect|developer|technical", re.I)


VERIFY = {}
SCALEF = {}


def ways(accounts):
    VERIFY.clear()
    VERIFY.update(load(RAW / "verify.json", {}) or {})
    vendors = load(RAW / "vendors.json", {}) or {}
    hf = load(RAW / "hf.json", {}) or {}
    wy = load(RAW / "ways.json", {}) or {}
    drafts = load(RAW / "drafts.json", {}) or {}
    import glob as _g, os as _o  # pick up a Pathfinder run still in progress
    for f in _g.glob(str(RAW / "llm" / "ways_*.json")):
        k = _o.path.basename(f)[5:-5]
        r = json.loads(Path(f).read_text())
        if isinstance(r, dict):
            wy.setdefault(k, r)
    LABS = ("openai.com", "anthropic.com", "google.com", "deepmind.com", "meta.com", "x.ai", "microsoft.com")
    champs = [c for c in load(RAW / "champions.json", []) or [] if c.get("moved") and c.get("confidence") in ("high", "medium")]
    for c in champs:  # a champion who joined a frontier lab or a stealth company is watched, not worked
        dom = (c.get("current_domain") or "").lower()
        c["status"] = "watch" if not dom or dom.endswith(LABS) else "lead"
    DOMAIN_FIX = {"recursivesuperintelligence.com": "recursive.com"}  # Tim Shi's own site links recursive.com; the guess is parked
    for c in champs:
        if c.get("current_domain") in DOMAIN_FIX:
            c["current_domain"] = DOMAIN_FIX[c["current_domain"]]
    by_dom = defaultdict(list)
    for c in champs:
        if c.get("current_domain"):
            by_dom[c["current_domain"].lower().removeprefix("www.")].append(c)
    for a in accounts:
        v = vendors.get(a.get("domain") or "")
        if v:
            a["vendors"] = {"names": sorted(v["vendors"]), "competitors": v["competitors"], "closed": v["closed"], "fireworks": v["fireworks"],
                            "direct": sorted(k for k, x in v["vendors"].items() if x.get("relation") == "direct"),
                            "quotes": {k: {"q": no_money(x["quote"][:200]), "url": x["url"], "page": x["page"], "updated": x.get("updated")} for k, x in v["vendors"].items()}}
        h = hf.get(a.get("domain") or "")
        if h and h.get("finetune_count", 0) >= 2:  # one upload can be a demo; two or more is a practice
            a["hf"] = {"org": h["org"], "finetunes": h["finetune_count"], "top": h["open_model_finetunes"][:3]}
        paths, seen, pending, byk = [], set(), [], {}
        big_co = (ENTRY.get(a["key"]) or {}).get("stage") == "enterprise"
        mid_co = (ENTRY.get(a["key"]) or {}).get("stage") == "200-2000"
        _ts = (ENTRY.get(a["key"]) or {}).get("team_size") or (FIRMO.get(a.get("domain") or "") or {}).get("team_size")
        small_co = (ENTRY.get(a["key"]) or {}).get("stage") == "<=20" or (isinstance(_ts, int) and _ts <= 20) or not (ENTRY.get(a["key"]) or {}).get("stage")

        def add(name, title, path, detail, url=None, date=None, x=None, role0=None):
            k = " ".join(re.sub(r"\(.*?\)", " ", name or "").lower().split())
            k2 = " ".join(k.split()[::max(1, len(k.split()) - 1)])  # first + last token
            k3 = f"{k[:1]}~{k.split()[-1]}" if len(k.split()) > 1 else k  # "Dom Steil" and "Dominic Steil" are one person
            if not k:
                return
            if " " in k and k.split()[0] in byk and " " not in k.split()[0]:  # "Ara" (a commit handle) then "Ara Khan": one person, keep the full name
                hit = byk[k.split()[0]]
                if hit["name"].lower() == k.split()[0]:
                    hit["name"] = name.strip()
                    if title and not hit["title"]:
                        hit["title"] = title
                    seen.update({k, k2, k3})
                    for kk in (k, k2, k3):
                        byk[kk] = hit
                    if url:
                        hit["also"].append(url)
                    return
            if (k in seen or k2 in seen or k3 in seen) and (byk.get(k) or byk.get(k2) or byk.get(k3)) is None \
                    and (lambda v: v.get("current_role") and v.get("role_checked"))(VERIFY.get(f"{a['key']}|{name}") or {}):
                seen.difference_update({k, k2, k3})  # the alias seen first was dropped by its check; this spelling passed
            if k in seen or k2 in seen or k3 in seen:  # a second independent source for the same person: they rank above a one-source name
                hit = byk.get(k) or byk.get(k2) or byk.get(k3)
                ok = lambda n: (lambda v: v.get("current_role") and v.get("role_checked"))(VERIFY.get(f"{a['key']}|{n}") or {})
                if hit is not None and hit["name"] != name and ok(name) and not ok(hit["name"]):  # "Will Liu" failed, "William Liu" passed: same person, keep the checked name
                    hit["name"] = name.strip()
                if hit is not None and url and url not in hit["also"]:
                    hit["also"].append(url)
                return
            seen.update({k, k2, k3})
            keys = (k, k2, k3)
            # drop the agent's notes-to-self ("Already on your list", "fits 'community' loosely")
            detail = no_money(re.sub(r"\s*\((not|no) [^)]*\)", "", detail or ""))
            detail = re.sub(r"\bfirst[- ]author(ed)?( co-writer| of)?\b", "co-author of", detail, flags=re.I)  # author order is never code-checked
            detail = re.sub(r";?,?\s*(which|that) is not a (known|listed) Fireworks customer", "", detail)
            detail = re.sub(r";?\s*\w+ is not a (known|listed) Fireworks customer", "", detail)
            detail = re.sub(r"[;,]?\s*(and )?(the|this|that) [\w ]{0,20}? is the (added|new) path\b", "", detail, flags=re.I)
            detail = " ".join(x for x in re.split(r"(?<=[.;])\s+", detail or "")
                              if not re.search(r"your list|our data|our list|loosely|packet|not a fireworks|aren't fireworks|isn't a fireworks|not on the fireworks|"
                                         r"\bno fireworks|tie found|\bI (did|could|have) not\b|\bI found no\b|builder claim|customer list|no (alum|builder|hiring|community)", x, re.I))
            name = re.sub(r"\s*\((?!pseudonym).*?\)", "", name).strip()
            if re.search(r"unnamed|unknown|hiring manager|\btbd\b|^n/?a$|^(you|me|team|maintainers?|author)$", name.strip(), re.I):  # placeholders are not people
                return
            raw = detail or ""
            # the category is the agent's claim; code checks it before it can rank
            if path == "alum" and (not FW_CUST_RX.search(raw) or re.search(r"neither|not a (known |listed )?fireworks customer|weak", raw, re.I)):
                path = "founder" if re.search(r"founder|ceo|cto", title or "", re.I) else "builder"
            if path == "community" and not re.search(r"vllm|sglang|ai engineer|forge|langchain|maintain|organi[sz]|keynote|speaker|talk|meetup|fireworks", raw, re.I):
                path = "founder" if re.search(r"founder|ceo|cto", title or "", re.I) else "builder"
            # "public work on their stack" needs a technical owner: a product, growth or sales title is a cold exec, not a builder
            if path == "builder" and re.search(r"product|growth|marketing|sales|business|partnership|revenue|operations|people|communications", title or "", re.I) \
                    and not re.search(r"engineer|cto|chief technology|ml\b|machine learning|\bai\b|infra|research|architect|developer", title or "", re.I):
                path = "exec"
            # a paper or a GitHub profile proves the work, not that they still work there
            proof_only = bool(re.search(r"arxiv\.org|scholar\.google|semanticscholar|openreview|openalex|doi\.org|aclanthology|github\.com/.+/(commit|pull)/", url or "", re.I)) or bool(re.match(r"Co-author of “", detail or ""))
            unsure = proof_only or bool(re.search(r"unconfirmed|not (independently )?(confirmed|verified)|couldn't confirm|could not (confirm|verify)|sources vary|per third-party|likely|possibly|may be", raw, re.I))
            role = None
            v = VERIFY.get(f"{a['key']}|{name}")
            if v and "role_checked" in v:  # checked for today's job (src_verify v2): a "no" drops the path wherever it came from
                if not (v.get("current_role") and v.get("role_checked")):
                    return
                role = {"url": v["role_url"], "as_of": v.get("role_as_of")}
                title = clean_role(v.get("role_title")) or title
                if not v.get("artifact_ok"):  # the job checks out, the claimed work doesn't: a founder or leader stays on the job alone
                    if not re.search(r"founder|\bceo\b|\bcto\b|chief|\bvp\b|vice president|head\b|director|owner|inhaber|fundador", title or "", re.I):
                        return
                    path = "founder" if small_co or re.search(r"founder|fundador|inhaber|owner", title or "", re.I) else "exec"
                    host = (urlparse(v["role_url"]).hostname or "").removeprefix("www.")
                    detail, url, date = f"{title}, per {host}" + (f" ({v['role_as_of']})" if re.match(r"\d{4}", v.get("role_as_of") or "") else ""), v["role_url"], None
                unsure = False
            if unsure:  # the verifier agent decides: confirmed paths stay with their role source, the rest never reach a rep
                v = VERIFY.get(f"{a['key']}|{name}")
                if not (v and v.get("current_role") and v.get("artifact_ok") and v.get("role_url")):
                    if not v:  # never checked: queued for src_verify, never shown
                        pending.append({"name": name, "title": title or "", "detail": detail or "", "url": url})
                    return
                if v:
                    unsure = False
                    role = {"url": v["role_url"], "as_of": v.get("role_as_of")}
                    title = clean_role(v.get("role_title")) or title
                    detail = no_money(v.get("detail") or "") or detail
            if NONTECH.search(title or "") and not TECHT.search(title or "") and not re.search(r"founder|ceo|chief executive", title or "", re.I):
                if not re.search(r"\b(vp|vice president|president|chief|head|director|svp|evp|gm|general manager)\b", title or "", re.I):
                    return  # a product manager or designer neither owns the models nor signs
                path = "exec"  # a VP of Product or Growth signs; it is not "founder or CTO"
            if re.search(r"\bdesign", title or "", re.I) and not TECHT.search(title or ""):
                return
            if big_co and re.search(r"(?<!vice )\bpresident\b|chief (product|operating|marketing|revenue|financial|business)|\b(cpo|coo|cmo|cfo)\b", title or "", re.I) \
                    and not re.search(r"\bai\b|machine learning|\bml\b|model", title or "", re.I):
                return  # at an enterprise the product and business chiefs are three levels above whoever picks the inference vendor
            if path == "builder" and not small_co and re.search(r"\bchief\b|\bcto\b|\bvp\b|vice president|head of [\w ]*product|\bpresident\b", title or "", re.I):
                path = "exec"  # a CTO or Head of AI Product above 20 people signs; the engineer under them is the first call
            if (big_co or mid_co) and re.match(r"filed (the|an?) ", detail or "", re.I):
                return  # one engineer's bug report at an enterprise isn't who picks providers
            if title and ":" in title and detail and detail.startswith(title.split(":")[0]):
                title = title.split(":")[0]  # "Member of Technical Staff: hands-on engineer..." -> the title alone
            if title and not ROLE.search(title):
                title = ""  # a bio line ("Lover of life", "agents") is not a job title
            title = re.sub(r"\s*\((GitHub|profile|bio)[^)]*\)?", "", title or "").strip(" ;,")
            paths.append({"name": name, "title": title or "", "path": path, "label": PATH_LABEL[path], "detail": detail or "",
                          "url": url, "date": date, "x": x, "unverified": unsure, "role": role or role0, "also": []})
            for kk in keys:
                byk[kk] = paths[-1]
        for c in by_dom.get((a.get("domain") or "").lower(), []):
            add(c["name"], c.get("current_title"), "champion", f"Quoted in Fireworks' {c['story_company']} story; joined {a['name']} {c.get('since') or ''}".strip(), c.get("story"), c.get("since"))
        for p in a.get("people") or []:
            if p.get("play") in ("warm", "upsell") or "fireworks" in (p.get("evidence") or {}).get("text", "").lower():
                add(p["name"], p.get("bio"), "engaged", (p.get("evidence") or {}).get("text"), (p.get("evidence") or {}).get("url"), (p.get("evidence") or {}).get("date"))
        fc = FWC.get(a["key"]) or {}
        moved = sorted(fc.get("moved") or [], key=lambda c: c["date"])
        fwc = sorted(fc.get("fireworks") or [], key=lambda c: (c["tie"] != "team", c["date"]), reverse=False)
        fwc = [c for c in fwc if c["tie"] == "team"][:3] + [c for c in fwc if c["tie"] != "team"][:1]
        for c in sorted(fwc, key=lambda c: c["date"], reverse=True):  # wrote the Fireworks integration
            sw = next((m for m in moved if m["login"] == c["login"]), None) or (moved[0] if moved else None)
            det = f"Committed “{c['msg']}” to {c['repo']} ({c['date']})" + (f"; later “{sw['msg']}” ({sw['date']})" if sw else "")
            add(c["name"], bio_title(profile(c["login"]).get("bio")) if c["tie"] == "team" else "", "engaged" if c["tie"] == "team" else "community",
                det if c["tie"] == "team" else (f"Now at {c['company'].lstrip('@')}. {det}" if c["tie"] == "left" else f"Outside contributor. {det}"), c["url"], c["date"])
        if moved:
            a["fw_moved"] = [{"to": m["to"], "msg": m["msg"], "date": m["date"], "url": m["url"], "by": m["login"]} for m in moved]
        for c in CODEOWN.get(a["key"]) or []:  # writes the model/provider code: found from the commits, not a title
            s0 = c["sample"][0]
            det = (f"Top contributor to {c['repo']}, the company's own inference code ({c['n']} commits)" if c.get("repo") else
                   f"{c['n']} commits on model and provider code in {c['org']} since {c['first'][:7]}; latest “{s0['msg']}” ({s0['date']})")
            add(c["name"], bio_title(c.get("bio")), "builder", det, s0["url"], s0["date"])
        for c in (ORGPPL.get(a["key"]) or [])[:2] if not (big_co or mid_co or (isinstance(_ts, int) and _ts > 200)) else []:  # ships the product: checked on their own GitHub
            add(c["name"], bio_title(c.get("bio")), "core",
                (f"Public member of github.com/{c['org']}" + (f", {c['n']} commits to {c['repo']}" if c.get("repo") and c["n"] else "")) if c.get("member")
                else f"{c['n']} commits to {c['repo']}, the company's own code", f"https://github.com/{c['repo']}/commits?author={c['login']}" if c.get("repo") else c["profile"])
        en = ENTRY.get(a["key"]) or {}
        for p in en.get("people") or []:  # hands-on inference owner: quote and name checked on the page by src_entry
            fw = bool(re.search(r"fireworks", f"{p.get('quote') or ''} {p.get('owns') or ''}", re.I))
            add(p["name"], re.sub(r"\s*\([^)]*\)", "", p.get("title") or "").strip(), "engaged" if fw else "builder", f"{p.get('owns') or ''}: “{p.get('quote') or ''}”".strip(": "), p["url"], p.get("date"))
        for q in PAPERS.get(a["key"]) or []:  # the in-house model team, from the affiliation printed on their papers
            p0 = q["papers"][0]
            more = f" and {q['n'] - 1} more LLM paper{'s' if q['n'] > 2 else ''}" if q["n"] > 1 else ""
            add(q["name"], "", "builder", f"Co-author of “{p0['title']}” ({(p0['date'] or '')[:7]}) under {a['name']}{more}", p0["url"], p0["date"])
        r = wy.get(a["key"]) or {}
        nk = lambda n: re.sub(r"\s*\(.*?\)", "", n or "").lower().strip()
        whoby = {nk(w.get("name")): w for w in (a.get("brief") or {}).get("who") or []}
        for p in r.get("people") or []:
            pt = p.get("path") if p.get("path") in PATH_RANK else "founder"
            det = no_money(p.get("detail") or "")
            det = re.sub(r"[^.]*(tie found|I found no|not a (known |listed )?fireworks customer)[^.]*\.\s*", "", det, flags=re.I).strip()
            # founders and alumni are proven by the page tying them to the company; builders by their artifact
            url = (p.get("artifact_url") or p.get("source")) if pt in ("builder", "hiring", "community") else (p.get("source") or p.get("artifact_url"))
            w = whoby.get(nk(p.get("name")))
            if w and len(det) < 60 and w.get("why"):  # the claim needs the source that supports it, not a side link
                det, url = w["why"], w.get("url") or url
            add(p.get("name"), p.get("title"), pt, det, url, p.get("artifact_date"), p.get("x"))
        if not CFILL:
            CFILL.update(load(RAW / "contacts_fill.json", {}) or {})
            CFILL["_yc"] = {c["domain"]: c for c in load(RAW / "yc.json", []) or []}
        yc = CFILL["_yc"].get(a.get("domain") or "")
        for q in (FOOT.get(a.get("domain") or "") or {}).get("people") or []:  # committed the file that calls Fireworks
            add(q["name"], "", "builder", f"Wrote the Fireworks integration in {q['repo']} ({q['date']})", q["url"], q.get("date"))
        big = (ENTRY.get(a["key"]) or {}).get("stage") == "enterprise"
        for e in ([] if big or mid_co else ((a.get("plays") or {}).get("serving_pain") or [])[:2]):  # filed a serving-engine issue; one engineer at an enterprise doesn't pick providers
            m = re.match(r"(.+?) filed an? (.+?) issue", e.get("text") or "")
            if e.get("kind") == "person" and m:
                add(m.group(1), "", "builder", f"Filed a {m.group(2)} issue ({e['date']}): {e['text'][m.end():].lstrip(' on')}", e["url"], e.get("date"))
        _hn_ok = lambda h: not (big_co or mid_co or (isinstance(_ts, int) and _ts > 200)) and "@" not in h["url"] \
            and len([x for x in urlparse(h["url"]).path.split("/") if x]) <= 2 and h["handle"].lower() != (a.get("domain") or "").split(".")[0].lower()
        for h in [h for h in HNMAKERS.get(a["key"]) or [] if _hn_ok(h)][:1]:  # posted its own launch: the story links to the company's domain, checked by code
            add(h.get("name") or h["handle"], "Maker" + (" (Launch HN)" if h.get("launch") else ""), "founder",
                f"Posted “{h['title']}” on Hacker News ({h['date']}, {h['points']} points, {h['comments']} comments)", h["item"], h["date"],
                role0={"url": h["url"], "as_of": h["date"]})
        for w in (AUTHORS.get(a.get("domain") or "") or [])[:1]:  # wrote its AI post; name checked on the post page
            add(w["name"], "", "builder", f"Wrote “{w['post']}” on its blog ({w['date']})", w["url"], w["date"])
        st = STAGE.get(a.get("domain") or "") or {}
        sig = lambda n: -max((len([q for q in t.get("said") or [] if q["kind"] != "pain"]) for t in st.get("talks") or [] if n in t["speakers"]), default=0)
        for sp in sorted(st.get("speakers") or [], key=lambda sp: sig(sp["name"]))[:2]:  # named on their own ai.engineer speaker page; two, so founders still show
            t = next((t for t in st.get("talks") or [] if sp["name"] in t["speakers"]), None)
            add(sp["name"], sp.get("title") or "", "community",
                f"{sp.get('event') or 'AI Engineer'} speaker" + ("" if sp.get("event") else f" ({sp['year']})") + (f": “{t['title']}”" if t else ""), sp["url"], (t or {}).get("date"))
        tech = lambda f: 0 if re.search(r"cto|chief technology|technical|engineer|ml|ai|research", f["title"], re.I) else 1
        for f in sorted((yc or {}).get("founders") or [], key=tech):  # named on the YC page; the technical co-founder first
            add(f["name"], f["title"], "founder", f"{f['title']} at {a['name']} (YC {yc['batch']})", yc["url"])
        for p in CFILL.get(a["key"]) or []:  # gap fill: kept only when code found the name on the cited current page
            if p.get("checked"):
                add(p["name"], p.get("title"), "founder" if re.search(r"founder|ceo|cto|chief", p.get("title") or "", re.I) else "builder", p.get("why"), p.get("role_url"))
        for w in (a.get("brief") or {}).get("who") or []:
            if w.get("name"):
                add(w["name"], w.get("title"), "founder" if re.search(r"founder|ceo|cto", w.get("title") or "", re.I) else "builder", w.get("why"), w.get("url"))
        for c in (a.get("contacts") or {}).get("known") or []:
            add(c["name"], c.get("why", "")[:80], "builder" if c.get("persona") == "infra_eng" else "founder", c.get("why"), c.get("url"))
        failed = lambda n: (lambda v: "role_checked" in v and not (v.get("current_role") and v.get("role_checked")))(VERIFY.get(f"{a['key']}|{n}") or {})
        paths = [p for p in paths if not failed(p["name"])]  # however a name got here (a merged handle too), a failed check drops it
        paths.sort(key=lambda p: PATH_RANK[p["path"]])
        inv = []
        for i in r.get("investors") or []:
            n = (i.get("name") or "").lower()
            hit = next((v for k, v in FW_INVESTORS.items() if k in n), None)
            if hit and hit not in [x["fw"] for x in inv]:
                inv.append({"fw": hit, "name": re.sub(r"\s*\(.*?\)|,.*$", "", i["name"]), "url": i.get("source")})
        for p in paths:  # an old star or fork is history, not warmth: older than a year drops below alum
            if p["path"] == "engaged" and p.get("date") and days_ago(p["date"]) > 365:
                p["path"], p["label"] = "community", f"Touched Fireworks in {p['date'][:4]}"
        # within a path: checked before unchecked, recent before old
        ts = en.get("team_size") or (FIRMO.get(a.get("domain") or "") or {}).get("team_size")
        small = en.get("stage") == "<=20" or (isinstance(ts, int) and ts <= 20)
        rank = lambda p: 3 if small and p["path"] == "founder" else PATH_RANK[p["path"]]
        if en.get("stage"):
            a["company_stage"] = {"stage": en["stage"], "team_size": en.get("team_size"), "source": en.get("team_source")}
        ceo_last = lambda p: not small and p["path"] == "builder" and bool(re.search(r"founder|\bceo\b|chief executive", p.get("title") or "", re.I))  # past 20 people the engineer, not the CEO who also commits
        paths.sort(key=lambda p: (rank(p), p.get("unverified", False), ceo_last(p), not re.search(r"inference code|serving|speculative|vllm|sglang|inference", p.get("detail") or "", re.I), -min(len(p.get("also") or []), 3), not INFRA_TITLE.search(p.get("title") or ""), -(int(re.sub(r"\D", "", (p.get("date") or "0000-00"))[:6] or 0))))
        warm = ("fw_code" in a.get("fired", {}) or any(p["path"] in ("champion", "engaged") for p in paths)
                or (a.get("vendors") or {}).get("fireworks"))
        STRATEGIC = {"NVIDIA", "AMD", "MongoDB", "Databricks"}  # corporate investors back hundreds of AI companies: shown, not an intro
        for i in inv:
            i["strategic"] = i["fw"] in STRATEGIC
        dr = drafts.get(a["key"])
        if dr:
            top = (paths[0]["name"] if paths else None) or next((w["name"] for w in (a.get("brief") or {}).get("who") or [] if w.get("name")), None)
            a["draft"] = dict(dr, stale=dr.get("to") != top)  # top person changed since it was written
        a["way_in"] = {"warmth": "warm" if warm else "intro" if any(not i["strategic"] for i in inv) or any(p["path"] == "alum" for p in paths) else "cold",
                       "paths": paths[:6], "investors": inv, "stage": r.get("stage"), "investors_all": [re.sub(r"\s*\(.*?\)|,.*$", "", i.get("name") or "") for i in r.get("investors") or []][:8],
                       "mapped": bool(r), "pending": pending[:8]}
    return champs


def main():
    d = load(SITE / "data.json")
    SIGDEFS.update(d.get("signal_defs") or {})
    SIGDEFS.update((load("plays.json") or {}).get("signals") or {})  # config is the source of truth for weights
    d["signal_defs"] = dict(SIGDEFS)
    icp = build_icp()
    story_by = {}
    for r in icp["rows"]:
        story_by.setdefault(norm(r["customer"]), r)
    social = (load(RAW / "social.json", {}) or {}).get("posts", [])
    soc_by = defaultdict(list)
    for p in social:
        if p.get("company"):
            soc_by[norm(p["company"])].append(p)
    resolve_domains(d)
    known = {c["domain"] for c in (load(CONFIG / "customers.json", {}) or {}).get("customers", [])}
    owned = {c["domain"]: c for c in (load(CONFIG / "customers.json", {}) or {}).get("owned_by_customer", [])}
    alias = {k: v for k, v in (load(CONFIG / "aliases.json", {}) or {}).items() if not k.startswith("_")}
    for a in d["accounts"]:
        if a.get("domain") in alias:
            a.setdefault("aliases", []).append(a["domain"])
            a["domain"] = alias[a["domain"]]  # domains resolved after plays.py: re-check against Fireworks' public customer list
        if a.get("domain") in known:
            a["existing_customer"] = True
        if a.get("domain") in owned:  # bought by a Fireworks customer: the parent's account team owns it, never a lead
            a["existing_customer"] = True
            a["parent_customer"] = owned[a["domain"]]
    INTERNAL = re.compile(r"^fireworks(\.ai| ai)?$|fireworks\.ai$", re.I)  # Fireworks' own staff and company are never prospects
    d["accounts"] = [a for a in d["accounts"] if not INTERNAL.search(a.get("domain") or "") and not INTERNAL.search(a["name"].strip())]
    STAFF = re.compile(r"(^|[@\s])fireworks\s?(ai|\.ai)?\b", re.I)
    d["people"] = [p for p in d["people"] if not STAFF.search(p.get("company") or "") and p.get("account") != "fireworks.ai"]
    for a in d["accounts"]:
        story = story_by.get(norm(a["name"])) or story_by.get(norm((a.get("domain") or "").split(".")[0]))
        a["segment"] = story["segment"] if story else ("AI-native startup" if a.get("openrouter") or any(e.get("src") == "yc" for e in (a.get("plays") or {}).get("workload_match") or []) else "Software co. adding AI")
        ft, ev = features(a, story)
        a["features"], a["fit_evidence"] = ft, ev
        a["fit"] = fit_of(ft)
        prod, pev = 0, []
        P = S["product"]["proxies"]
        if "fw_code" in a["fired"]:
            prod += P["fw_code"]["points"]; pev.append(P["fw_code"]["label"])
        if "fw_repo_engaged" in a["fired"] or any(p["play"] == "warm" for p in a["people"]):
            prod += P["fw_repo_engaged"]["points"]; pev.append(P["fw_repo_engaged"]["label"])
        fp = (FOOT.get(a.get("domain") or "") or {}).get("events") or []
        a["product_events"] = [e for e in fp if e["kind"] in ("code", "pr", "issue", "fork")][:6]
        if any(e["kind"] in ("pr", "issue") for e in fp) and "fw_builder" in P:
            prod += P["fw_builder"]["points"]; pev.append(P["fw_builder"]["label"])
        if any(e["kind"] == "fork" for e in fp) and P["fw_repo_engaged"]["label"] not in pev:
            prod += P["fw_repo_engaged"]["points"]; pev.append(P["fw_repo_engaged"]["label"])
        mentions = soc_by.get(norm(a["name"]), [])
        if any((m.get("intent") or "").startswith("Fireworks user") for m in mentions):
            prod += P["social_user"]["points"]; pev.append(P["social_user"]["label"])
        a["product"], a["product_evidence"] = min(100, prod), pev
        a["social"] = [m for m in mentions if not MONEY.search(m.get("title") or "")][:3]  # no unverified money headlines
        partner = a.get("primary_play") == "byok_partner" or (a.get("openrouter") or {}).get("bill_owner") in ("end_users", "gateway")
        a["partner"] = partner
        a["route"] = route_of(a["fit"], a["intent"], a["product"], partner, a["existing_customer"], signed_up=signed_up(a))
        a["priority"] = priority_of(a["fit"], a["intent"], a["product"])
        a["contacts"] = contact_plan(a, icp["by_segment"])
    enrich(d["accounts"])
    champs = ways(d["accounts"])
    X = {k: load(RAW / f"{k}.json", {}) or {} for k in ("or_trends", "status", "jobtext", "bundles", "scale", "events", "cloud", "gtm", "stage", "offers")}
    hw = S["intent"].get("hiring_weight", 15)
    for a in d["accounts"]:  # second pass: every Fit input gets a state and a source, using everything we collected
        extra_signals(a, X)
        a["intent"] = min(100, intent_of(a) + (hw if "hiring_ai_infra" in a.get("fired", {}) else 0))
        score_inputs(a)
        partner = a["partner"]
        a["route"] = route_of(a["fit"], a["intent"], a["product"], partner, a["existing_customer"], signed_up=signed_up(a))
        a["priority"] = priority_of(a["fit"], a["intent"], a["product"])
    d["health"] = health(d["accounts"])
    st = d.setdefault("signal_stats", {})
    for sid in EXTRA_SIGNALS:
        st[sid] = {"accounts": sum(1 for a in d["accounts"] if sid in (a.get("fired") or {}))}
    d["incumbents"] = (X["status"] or {}).get("incumbents", {})
    acc_by = {a["key"]: a for a in d["accounts"]}
    rank = {r["id"]: i for i, r in enumerate(S["routes"])}

    # ---------------- unified lead queue
    leads = []
    for a in d["accounts"]:
        if a["route"] in ("self_serve",) and not a["new_signals_7d"]:
            continue
        leads.append({"id": "a:" + a["key"], "kind": "account", "motion": "outbound", "account": a["key"], "name": a["name"],
                      "sub": a.get("description") or "", "route": a["route"], "fit": a["fit"], "intent": a["intent"],
                      "product": a["product"], "priority": a["priority"], "date": a.get("last_signal"), "play": a.get("primary_play")})
    for p in d["people"]:
        if p["play"] != "warm":
            continue
        ps = persona(" ".join(filter(None, [p.get("bio"), p.get("company")])))
        acct = acc_by.get(p.get("account")) if p.get("account") else None
        if ps in ("vendor", "student_academic") or (acct and acct.get("existing_customer") is None):
            r, why = "self_serve", S["personas"][ps]["label"] if ps else "No company"
        elif acct and acct["route"] in ("white_glove_pre", "activate", "sales_now", "expansion", "partner"):
            r, why = acct["route"], f"Engaged with Fireworks and works at a {acct['route'].replace('_', ' ')} account"
        elif ps and p.get("company"):
            r, why = "nurture", "Builder with a company, engaged with Fireworks"
        else:
            r, why = "self_serve", "No company / title signal"
        fit = acct["fit"] if acct else (20 if p.get("company") else 0) + (S["personas"][ps]["points"] if ps else 0)
        prod = S["product"]["proxies"]["fw_repo_engaged"]["points"]
        dt = p.get("evidence", {}).get("date")
        intent = round(25 * 0.5 ** (days_ago(dt) / 30))
        leads.append({"id": "p:" + (p.get("handle") or p["name"]), "kind": "person", "motion": "inbound", "name": p["name"],
                      "company": p.get("company"), "account": p.get("account") if acct else None, "persona": ps,
                      "sub": p.get("bio") or "", "route": r, "why": why, "fit": fit, "intent": intent, "product": prod,
                      "priority": priority_of(fit, intent, prod), "date": dt,
                      "evidence": p.get("evidence"), "github": p.get("github"), "twitter": p.get("twitter"), "site": p.get("site")})
    for i, s in enumerate(social):
        if (s.get("lead") or 0) < 1 or days_ago(s["date"]) > 120:
            continue
        intent_txt = s.get("intent") or ""
        r = ("nurture" if s["lead"] >= 2 or intent_txt in ("evaluating providers", "switching off a competitor", "cost pain")
             else "self_serve")
        if intent_txt == "Fireworks user: problem":
            r = "nurture"
        intent = round((15 * s["lead"] + 10) * 0.5 ** (days_ago(s["date"]) / 30))
        import hashlib
        leads.append({"id": "s:" + hashlib.sha1(s["url"].encode()).hexdigest()[:10], "kind": "post", "motion": "social", "name": s["author"], "company": s.get("company"),
                      "sub": (s.get("title") + " — " if s.get("title") else "") + (s.get("text") or ""), "route": r,
                      "why": intent_txt, "fit": 0, "intent": intent, "product": 10 if intent_txt.startswith("Fireworks user") else 0,
                      "priority": intent, "date": s["date"], "where": s["where"], "url": s["url"], "author_url": s.get("author_url"),
                      "reply": s.get("reply"), "workload": s.get("workload"), "lead": s["lead"]})
    doms = {a.get("domain") for a in d["accounts"]}
    grp = defaultdict(list)
    for c in champs:
        if c["status"] == "lead" and (c.get("current_domain") or "").lower() not in doms:
            grp[c["current_domain"].lower()].append(c)
    for dom, cs in grp.items():  # one lead per company, however many champions landed there
        c = cs[0]
        co = re.sub(r"\s*\(.*?\)", "", c.get("current_company") or dom).strip()
        leads.append({"id": "c:" + dom, "kind": "champion", "motion": "outbound", "name": co, "company": co, "domain": dom,
                      "champs": [{"name": x["name"], "title": x.get("current_title"), "story_company": x["story_company"], "story": x.get("story"),
                                  "since": x.get("since"), "evidence": x.get("evidence"), "source": x.get("source")} for x in cs],
                      "fresh": bool(c.get("since")) and days_ago((c.get("since") or "")[:7] + "-01") <= 90,
                      "route": "nurture", "fit": 0, "intent": 0, "product": 0, "priority": 0,
                      "date": (c.get("since") or "")[:7] + "-01" if c.get("since") else None})
    d["champions"] = champs
    triage(leads, acc_by)
    d["reconcile"] = load(RAW / "reconcile.json", []) or []
    d["rules_review"] = load(RAW / "rules_review.json", {}) or {}
    leads.sort(key=lambda l: (rank.get(l["route"], 9), -l["priority"]))
    # ONE decision per lead, computed here and used by the app and the CRM export alike. Rules only: the agent's verdict
    # never moves a lead; a disagreement goes to GTM Eng review, and a person accepting it is an override the app records.
    runs = load(DATA / "runs" / "index.json", {}) or {}
    for l in leads:
        l["team"] = team_of(l, acc_by.get(l.get("account")))
        w = runs.get(l["id"])
        if w and not w.get("current", False):
            l["workflow"], l["workflow_stale"] = w["run"], True  # decided on older rules: the batch decision stands until `workflow.py rerun --stale`
        elif w and w["status"] in ("done", "waiting_approval") and (w["result"].get("route") or {}).get("lane"):
            # an inbound lead processed by its own workflow run: the run's verified result is the decision (workflow.py)
            l["fit"], l["route"], l["team"] = w["result"]["score"]["fit"], w["result"]["route"]["route"], w["result"]["route"]["lane"]
            l["priority"], l["workflow"] = w["result"]["score"]["priority"], w["run"]
        elif w and w["status"] == "stopped":
            l["workflow"] = w["run"]
    lane = {c["id"]: c for c in S["capacity"]["lanes"]}
    for a in d["accounts"]:
        t = team_of({"kind": "account", "route": a["route"]}, a)
        a["team"] = t
        a["signed_up"] = signed_up(a)
        a["public_footprint"] = public_footprint(a)
        a["owner"] = lane[t]["label"] if t in lane else {"am": "Account management", "self_serve": "Self-serve, no human"}.get(t, t)
    d["leads"] = leads
    d["icp"] = {k: v for k, v in icp.items()}
    d["scoring"] = S
    rc = Counter(a["route"] for a in d["accounts"])
    d["meta"]["routes"] = dict(rc)
    d["meta"]["social_scanned"] = (load(RAW / "social.json", {}) or {}).get("scanned", 0)
    d["meta"]["scoring_version"] = S["_version"]
    save(SITE / "data.json", d)  # full snapshot: the pipeline's own input for the next run
    # what the browser loads: only fields the app reads (the full file is ~1.7 MB)
    app = {k: v for k, v in d.items() if k not in ("people", "signals", "insights", "legislation", "goals")}
    app["meta"] = dict(d["meta"], n_signals=len(d.get("signals") or []), n_issues=((d.get("insights") or {}).get("content") or {}).get("total", 0))
    app["accounts"] = [{k: v for k, v in a.items() if k not in ("people", "core_plays", "reasons", "tier", "score", "intent_base")}
                       | ({"brief": {k: v for k, v in a["brief"].items() if k != "read"}} if a.get("brief") else {}) for a in d["accounts"]]
    save(SITE / "app.json", app, compact=True)
    # CRM preview: exactly what the single writer would push
    with open(SITE / "exports" / "crm_sync_preview.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["domain", "fw_match_status", "name", "fw_team", "fw_fit", "fw_intent", "fw_product", "fw_route", "fw_route_reason", "fw_agent_verdict", "fw_agent_reason", "fw_play", "fw_owner",
                    "fw_evidence_url", "fw_model_version", "fw_scored_at"])
        owner = {r["id"]: r["owner"] for r in S["routes"]}
        for a in sorted(d["accounts"], key=lambda a: -a["priority"]):
            ev = next((e for v in a["plays"].values() for e in v if e.get("url")), {})
            w.writerow([a.get("domain") or "", "domain" if a.get("domain") else "quarantine: no domain, needs enrichment before upsert",
                        a["name"], a.get("owner"), a["fit"], a["intent"], a["product"], a["route"],
                        "; ".join(v for k, v in a["fit_evidence"].items() if v and not k.endswith(("_url", "_by")))[:250], (a.get("brief") or {}).get("verdict", ""),
                        (a.get("brief") or {}).get("reason", ""), a.get("primary_play"), a.get("owner"),
                        ev.get("url", ""), S["_version"], datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")])
    print(f"[route] routes: {dict(rc)}")
    print(f"[route] leads queue: {len(leads)} ({Counter(l['motion'] for l in leads)}) · ICP from {icp['stories']} stories")
    return d


if __name__ == "__main__":
    main()
