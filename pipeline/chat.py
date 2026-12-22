"""Ask SignalDesk: a chat agent over the lead list. The same tools a Fireworks Slack agent would get.

One turn:
  plan     Sonnet (no tools at all) picks up to 3 tool calls from the menu, as JSON
  tools    code runs them against the scores the page shows. Tools return analysis, not just rows: rank and gap to the
           next lead, the lead's standing in its workload cohort, what would move it (unknown inputs, approvals, ceiling).
           Sonnet never computes a number; every comparison it may state is precomputed here.
  charts   code draws charts from the tool results (score breakdown, comparison, Fit ledger, ranked bars). A chart can
           only show numbers the data has.
  answer   Sonnet (no tools) writes the reply from the tool results: the answer, why, and the so-what
  check    code: every number in the reply must appear in the tool results, every linked lead must be a real row, no
           prospect money. A failing reply is rewritten once with the problems listed; if it still fails, no prose is shown.
"""
import hashlib
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import llm
from common import SITE, load, scrub_money_text

LANES = {"sdr_ai_native": "SDR, AI-native", "sdr_enterprise": "SDR, enterprise", "white_glove": "White glove", "activation": "Activation",
         "partnerships": "Partnerships", "marketing": "Marketing nurture", "self_serve": "Self-serve", "identity": "Identity review",
         "devrel": "DevRel", "lifecycle": "Lifecycle", "am": "Account team"}
W_FIT, W_INT, W_PROD, DEN = 0.5, 0.3, 0.2, 0.8
_DATA = {"at": 0}


def data():
    """The page's own files, reloaded when they change on disk."""
    p = SITE / "scores_list.json"
    if p.stat().st_mtime != _DATA["at"]:
        L = load(p)
        det = load(SITE / "scores_detail.json", {}) or {}
        for r in L["rows"]:
            r.update(det.get(r["id"]) or {})
        _DATA.update(at=p.stat().st_mtime, d=L)
    return _DATA["d"]


def meaning(name):
    """What a dated event means, from the scoring config's own definitions (so the agent never guesses)."""
    if "_sig" not in _DATA:
        _DATA["_sig"] = {x["name"]: x.get("desc") for x in data().get("signals") or [] if isinstance(x, dict)}
    return _DATA["_sig"].get(name)


def visible(r):
    return r.get("lane") != "am" and not r.get("listed_customer")


def ranked():
    return sorted([r for r in data()["rows"] if visible(r) and not r.get("not_buyer")], key=lambda r: -r["score"])


def pending(r):
    return [p for p in r.get("fit_parts") or [] if p.get("state") == "pending"]


def score_of(fit, intent, product=0):
    return round((W_FIT * fit + W_INT * intent + W_PROD * product) / DEN)


def if_approved(r):
    """What approving every pending agent fact would change, computed by code: Fit, the cut, the score and the rank."""
    add = sum(p.get("would_add") or 0 for p in pending(r))
    fit2 = min(100, r["fit"] + add)
    sc2 = score_of(fit2, r["intent"], r.get("product") or 0)
    rank2 = 1 + sum(1 for x in ranked() if x["id"] != r["id"] and x["score"] > sc2)
    return {"approval_would_add_fit": add, "fit_if_approved": fit2, "clears_cut_if_approved": fit2 >= data()["fit_cut"],
            "score_if_approved": sc2, "rank_if_approved": rank2, "pending_inputs": [p["name"] for p in pending(r)]}


def brief(r):
    c = r.get("contact") or {}
    return {"id": r["id"], "name": r["name"], "domain": r.get("domain"), "kind": r["kind"], "score": r["score"], "fit": r["fit"],
            "intent": r["intent"], "product": r.get("product") or 0, "lane": LANES.get(r["lane"], r["lane"]),
            "workload": (r.get("workload") or {}).get("name"), "top_reason": r.get("reason_label") or "", "evidence": (r.get("reason") or "")[:160],
            "contact": f"{c.get('name')}, {c.get('title') or 'title not verified'}" if c.get("name") else None,
            "awaiting_approval": bool(pending(r))}


# ---------------------------------------------------------------- tools (code)
def search_leads(rank_by="score", lane=None, workload=None, min_fit=None, region=None, text=None, kind=None,
                 awaiting_approval=None, has_contact=None, limit=8):
    D = data()
    R = ranked()
    if kind in ("account", "person"):
        R = [r for r in R if r["kind"] == kind]
    if lane:
        k = lane.lower()
        R = [r for r in R if k in r["lane"] or k in LANES.get(r["lane"], "").lower()]
    if workload:
        k = workload.lower()
        R = [r for r in R if k in ((r.get("workload") or {}).get("name") or "").lower() or k in ((r.get("workload") or {}).get("id") or "")]
    if min_fit is not None:
        R = [r for r in R if r["fit"] >= int(min_fit)]
    if region:
        R = [r for r in R if region.lower() in ((r.get("firmo") or {}).get("region") or "").lower()]
    if awaiting_approval:
        R = [r for r in R if pending(r)]
    if has_contact:
        R = [r for r in R if (r.get("contact") or {}).get("name")]
    if text:
        k = text.lower()
        R = [r for r in R if k in json.dumps({x: r.get(x) for x in ("name", "domain", "reason", "workload", "stack", "about")}).lower()]
    if rank_by == "momentum":
        R = sorted([r for r in R if (r.get("momentum") or {}).get("value", 0) > 0 and r["fit"] >= 50], key=lambda r: -r["momentum"]["value"])
    elif rank_by == "this_week":
        day = lambda d: time.mktime(time.strptime(d[:10], "%Y-%m-%d"))
        cut = day(D["as_of"]) - 7 * 86400
        R = sorted([r for r in R if r.get("last_event") and day(r["last_event"]["date"]) >= cut], key=lambda r: r["last_event"]["date"], reverse=True)
    if awaiting_approval or len(R) <= 20:
        limit = max(int(limit or 8), len(R))  # a short answer set is always shown whole: "which" never stops at 12 of 13
    pos = {r["id"]: i + 1 for i, r in enumerate(ranked())}
    out = []
    for r in R[:max(1, min(int(limit or 8), 20))]:
        b = brief(r)
        b["overall_rank"] = pos.get(r["id"])
        if rank_by == "momentum":
            b["momentum"] = r["momentum"]["value"]
            b["momentum_series"] = [p.get("read") for p in r["momentum"].get("parts") or []][:2]
        if rank_by == "this_week" or r.get("last_event"):
            e = r.get("last_event") or {}
            b["latest_event"] = {**{k: e.get(k) for k in ("name", "date", "points")}, "means": meaning(e.get("name"))} if e else None
        if pending(r):
            b.update(if_approved(r))
        out.append(b)
    summary = {"matched": len(R), "shown": len(out), "over_sales_cut": sum(r["fit"] >= D["fit_cut"] for r in R),
               "lanes": dict(Counter(LANES.get(r["lane"], r["lane"]) for r in R).most_common(4))}
    if R:
        summary.update(highest_score=max(r["score"] for r in R), median_score=sorted(r["score"] for r in R)[len(R) // 2])
    return {"filters": {k: v for k, v in dict(rank_by=rank_by, lane=lane, workload=workload, min_fit=min_fit, region=region, text=text, kind=kind,
                                             awaiting_approval=awaiting_approval, has_contact=has_contact).items() if v not in (None, "", False)},
            "summary": summary, "leads": out}


LANE_NAME = {"partnerships": "Partnerships", "marketing": "Marketing", "devrel": "DevRel", "sdr": "SDR", "am": "Account team", "self_serve": "Self-serve"}


def room(r):
    """Where the Fit ceiling's headroom comes from, input by input, so a reply never has to guess."""
    out, parts = [], r.get("fit_parts") or []
    for p in parts:
        if p.get("state") in ("unknown", "pending"):
            out.append({"input": p["name"], "could_add": (p.get("max") or 0) - (p.get("points") or 0),
                        "how": "awaiting a person's approval" if p["state"] == "pending" else "unknown: rises if a checked source confirms it"})
    rest = (r.get("ceiling") or r["fit"]) - r["fit"] - sum(x["could_add"] for x in out)
    if rest > 0:
        out.append({"input": "Runs a workload Fireworks wins", "could_add": rest,
                    "how": "its workload isn't classified yet: rises if a checked source shows a workload Fireworks has proof for"})
    return out


def get_lead(query):
    D, q = data(), (query or "").lower().strip().removeprefix("www.")
    R = [r for r in D["rows"] if r.get("domain") == q or r["name"].lower() == q or r["id"].lower() == q]
    R = R or [r for r in D["rows"] if q and (q in r["name"].lower() or q in (r.get("domain") or ""))]
    if not R:
        return {"found": False, "query": query, "note": "Not on the list. score_company(domain) can research it live."}
    r = sorted(R, key=lambda r: (r["kind"] != "account", -r["score"]))[0]
    b = brief(r)
    if not visible(r):
        b.update(found=True, current_customer=True, owner="Account team (expansion, not new business)",
                 note="A current Fireworks customer: the account team owns it; it is not a lead.",
                 listed_on_fireworks_customers_page=bool(r.get("listed_customer")),
                 fit_ledger=[{"input": p["name"], "state": p["state"], "points": p.get("points"), "of": p.get("max")} for p in r.get("fit_parts") or []],
                 recent_events=[{"event": p["name"], "date": p.get("date")} for p in (r.get("intent_parts") or [])[:3]],
                 momentum=(r.get("momentum") or {}).get("value"),
                 stack=[x.get("what") for x in (r.get("stack") or [])[:6]],
                 expansion_angle=(r.get("play") or {}).get("campaign"))
        return b
    if r.get("not_buyer"):
        nb = r["not_buyer"]
        b.update(found=True, not_a_buyer=True, what_it_is=nb.get("kind"), why_not_a_buyer=nb.get("why"),
                 owner=LANE_NAME.get(nb.get("lane"), nb.get("lane")),
                 note="Classified as not a direct inference buyer (config/not_buyers.json), so it is not ranked as a lead. It stays scored and visible and sinks below the pipeline.",
                 fit_ledger=[{"input": p["name"], "state": p["state"], "points": p.get("points"), "of": p.get("max")} for p in r.get("fit_parts") or []])
        return b
    rk = ranked()
    pos = next((i for i, x in enumerate(rk) if x["id"] == r["id"]), None)
    above = rk[pos - 1] if pos else None
    below = rk[pos + 1] if pos is not None and pos + 1 < len(rk) else None
    cut = D["fit_cut"]
    parts = r.get("fit_parts") or []
    unknown = [{"input": p["name"], "max_points": p.get("max")} for p in parts if p.get("state") == "unknown"]
    b.update(found=True, rank=pos + 1 if pos is not None else None, of=len(rk),
             score_from={"fit": round(W_FIT * r["fit"] / DEN, 1), "intent": round(W_INT * r["intent"] / DEN, 1), "product": round(W_PROD * (r.get("product") or 0) / DEN, 1)},
             fit_ledger=[{"input": p["name"], "state": p["state"], "points": p.get("points"), "of": p.get("max"), "evidence": (p.get("why") or "")[:160],
                          "found_by": p.get("by")} for p in parts],
             intent_events=[{"event": p["name"], "means": meaning(p["name"]), "date": p.get("date"), "points": round(p["points"], 1) if p.get("points") else None}
                            for p in (r.get("intent_parts") or [])[:4]],
             play=(r.get("play") or {}).get("campaign"), next_step=r.get("next"),
             sales_cut=cut, sales_cut_is_on="Fit, not score", clears_sales_cut=r["fit"] >= cut,
             **({"fit_points_short_of_cut": cut - r["fit"]} if r["fit"] < cut else {"fit_points_over_cut": r["fit"] - cut}),
             upside={"fit_ceiling": r.get("ceiling"), "fit_ceiling_means": "the highest Fit the open items below could reach; measured inputs stay as they are",
                     "room": room(r), "unknown_inputs": unknown,
                     "awaiting_approval": [{"input": p["name"], "would_add": p.get("would_add")} for p in pending(r)],
                     **(if_approved(r) if pending(r) else {})},
             neighbors={"above": {"id": above["id"], "name": above["name"], "score": above["score"], "points_ahead": above["score"] - r["score"]} if above else None,
                        "below": {"id": below["id"], "name": below["name"], "score": below["score"], "points_behind": r["score"] - below["score"]} if below else None},
             top5=[{"id": x["id"], "name": x["name"], "score": x["score"], "fit": x["fit"], "intent": x["intent"], "clears_sales_cut": x["fit"] >= cut} for x in rk[:5]])
    def rank_with(wf, wi):
        sc = lambda x: (wf * x["fit"] + wi * x["intent"]) / (wf + wi)
        me = sc(r)
        return 1 + sum(1 for x in rk if x["id"] != r["id"] and sc(x) > me)
    b["rank_if_weights"] = {"fit-heavy (0.6 Fit / 0.2 Intent)": rank_with(.6, .2), "current (0.5 / 0.3)": rank_with(.5, .3),
                            "intent-heavy (0.4 / 0.4)": rank_with(.4, .4)}
    b["has_usage_series"] = bool(r.get("usage"))
    mix = [m for m in r.get("stack") or [] if m.get("kind") == "Model on OpenRouter"]
    if mix:
        b["model_mix_this_month_pct"] = {re.sub(r" \(\d+%\)$", "", m["what"]): int((re.search(r"\((\d+)%\)", m["what"]) or [0, 0])[1]) for m in mix[:5]}
        if 0 < (rest := 100 - sum(b["model_mix_this_month_pct"].values())) < 100:
            b["model_mix_this_month_pct"]["Other models"] = rest  # stated here so a chart's remainder is a tool number
    u = r.get("usage")
    if u and len(u.get("days") or []) >= 14:
        tot = lambda i0, i1: sum(sum(x["vals"][i0:i1]) for x in u["series"])
        a7, b7 = tot(0, 7), tot(-7, None)
        sh = lambda x, i0, i1, t: round(100 * sum(x["vals"][i0:i1]) / t) if t else 0
        b["usage_shift"] = {"window": f"{u['days'][0]} to {u['days'][-1]}", "first_7_days_billion_tokens": round(a7, 1), "last_7_days_billion_tokens": round(b7, 1),
                            "share_first_7_days_pct": {x["name"]: sh(x, 0, 7, a7) for x in u["series"]},
                            "share_last_7_days_pct": {x["name"]: sh(x, -7, None, b7) for x in u["series"]}}
        d = {k: b["usage_shift"]["share_last_7_days_pct"][k] - b["usage_shift"]["share_first_7_days_pct"][k] for k in b["usage_shift"]["share_last_7_days_pct"] if k != "Other"}
        if d:
            up, down = max(d, key=d.get), min(d, key=d.get)
            fam = lambda n: re.split(r"[\s\-]", n)[0].lower()
            b["usage_shift"]["largest_move"] = {"from_model": down, "to_model": up, "points_moved": d[up],
                                                "same_model_family": fam(up) == fam(down),
                                                "reads_as": "an upgrade within the same model family" if fam(up) == fam(down) else "a move to a different model family",
                                                "weekly_tokens_change_pct": round(100 * (b7 - a7) / a7) if a7 else None}
    wl = (r.get("workload") or {}).get("id")
    if wl:
        co = [x for x in rk if (x.get("workload") or {}).get("id") == wl]
        b["workload_cohort"] = {"workload": r["workload"]["name"], "accounts": len(co), "rank_in_cohort": next(i + 1 for i, x in enumerate(co) if x["id"] == r["id"]),
                                "cohort_median_fit": sorted(x["fit"] for x in co)[len(co) // 2], "cohort_top_fit": max(x["fit"] for x in co)}
    return b


def stats():
    D = data()
    A = [r for r in D["rows"] if r["kind"] == "account" and visible(r)]
    rk = ranked()
    return {"as_of": D["as_of"], "prospect_accounts": len(A), "inbound_people": sum(r["kind"] == "person" for r in D["rows"]),
            "over_sales_cut": sum(r["fit"] >= D["fit_cut"] for r in A), "sales_cut": D["fit_cut"], "sales_cut_is_on": "Fit, not score",
            "awaiting_approval_counts": "prospect accounts",
            "awaiting_approval": sum(bool(pending(r)) for r in A),
            "current_customers_hidden": sum(1 for r in D["rows"] if r["kind"] == "account" and not visible(r)),
            "lanes": dict(Counter(LANES.get(r["lane"], r["lane"]) for r in rk).most_common()),
            "score_bands": {"60+": sum(r["score"] >= 60 for r in rk), "40-59": sum(40 <= r["score"] < 60 for r in rk), "under 40": sum(r["score"] < 40 for r in rk)},
            "score_formula": "Score = (0.5 Fit + 0.3 Intent + 0.2 Product) / 0.8 while Product is unmeasured",
            "worked_example": (lambda t: {"lead": t["name"], "id": t["id"], "fit": t["fit"], "intent": t["intent"], "product": t.get("product") or 0,
                                          "fit_part": round(W_FIT * t["fit"], 1), "intent_part": round(W_INT * t["intent"], 1), "product_part": round(W_PROD * (t.get("product") or 0), 1),
                                          "sum": round(W_FIT * t["fit"] + W_INT * t["intent"] + W_PROD * (t.get("product") or 0), 1), "score": t["score"],
                                          "arithmetic": f"(0.5 x {t['fit']} + 0.3 x {t['intent']} + 0.2 x {t.get('product') or 0}) / 0.8 = {t['score']}"})(rk[0]),
            "fit_inputs": {"Runs a workload Fireworks wins": "0 / 8 / 17 / 25 (no AI product / other AI / strong / core workload)",
                           "Pays for inference": "25", "Runs open models": "15", "Workload scale": "0 / 15 / 25 / 35 (10B / 100B / 500B+ tokens a month)"},
            "intent_rule": "each dated event adds its weight, halved every 30 days, x2, capped at 100; only events in the last 90 days count",
            "sales_cut_rule": "Fit 80 or more; agent-found facts that decide the cut wait for a person's approval"}


def score_company(domain):
    """Start (or reuse) a live run. A run that already finished comes back with its result; a new one says it's going."""
    import live
    dom = live.norm(domain)
    if not live.DOMAIN.match(dom):
        return {"started": False, "error": f"{domain} isn't a domain"}
    rid, err = live.start(dom)
    if err:
        return {"started": False, "error": err, "domain": dom}
    time.sleep(1.5)  # a lookup that stops at once (customer, already listed) settles in well under this
    r = json.loads((live.RUNS / f"{rid}.json").read_text())
    out = {"started": True, "run_id": rid, "domain": dom, "status": r["status"]}
    if r.get("existing"):
        out["already_on_list"] = brief(next(x for x in data()["rows"] if x["id"] == r["existing"]))
    elif r["status"] != "running":
        out["steps"] = [{"step": x["label"], "result": x.get("note")} for x in r["steps"] if x.get("note")]
        res = r.get("result") or {}
        out.update({k: res.get(k) for k in ("name", "fit", "lane")}, sales_cut=res.get("cut"))
    else:
        out["note"] = "Running now: the three research agents take about a minute. The live run link shows each step."
    return out


LANE_IDS = {v.lower(): k for k, v in LANES.items()}


def show_on_page(rank_by="score", lane=None, workload=None, region=None, kind=None, has_contact=None):
    """Drive the page: the table behind the chat switches to this view (the page applies it). Returns what it will show."""
    res = search_leads(rank_by=rank_by, lane=lane, workload=workload, region=region, kind=kind, has_contact=has_contact, limit=5)
    lid = next((k for k in LANES if lane and (lane.lower() in k or lane.lower() in LANES[k].lower())), None)
    wid = next(((r.get("workload") or {}).get("id") for r in ranked() if workload and workload.lower() in ((r.get("workload") or {}).get("name") or "").lower()), None)
    view = {"rank": {"momentum": "momentum", "this_week": "week"}.get(rank_by, "score"), "kind": kind if kind in ("account", "person") else "all",
            "lane": lid or "", "wl": wid or "", "rg": region if region in ("North America", "EMEA", "APAC", "LATAM") else "", "contact": bool(has_contact)}
    return {"view": view, "filters": res["filters"], "matched": res["summary"]["matched"], "summary": res["summary"], "leads": res["leads"]}


TOOLS = {"search_leads": search_leads, "get_lead": get_lead, "stats": stats, "score_company": score_company, "show_on_page": show_on_page}
MENU = """search_leads(rank_by="score"|"momentum"|"this_week", lane=None, workload=None, min_fit=None, region=None, text=None,
             kind="account"|"person"|None, awaiting_approval=None, has_contact=None, limit=8)
  lanes: SDR, White glove, Activation, Partnerships, Marketing nurture, Self-serve. Sales cut is Fit 80.
  workloads (substring ok): coding agents, enterprise workflow, consumer chat, voice, search, healthcare, legal, cybersecurity, in-product AI
  regions: North America, EMEA, APAC, LATAM
get_lead(query)          one lead in depth (name, domain or person): its rank, gap to neighbors, Fit ledger, Intent events,
                         workload cohort, and what would move it. Use for "why", "tell me about", "compare", "what would it take"
stats()                  headline numbers, lanes and score bands for the whole list
score_company(domain)    research and score a company by its domain, live. Use whenever the user asks to score, research,
                         check or look up a company by domain (it reuses a recent run, and returns the list row if it's already scored)
show_on_page(rank_by, lane, workload, region, kind, has_contact)
                         switch the table behind the chat to that view. Use when the user says show, filter, list on the page
Tips: "compare A and B" = get_lead(A) + get_lead(B). "why is X ranked" = get_lead(X). Who to call / work = search_leads with a lane
or rank_by. A question about the whole list = stats() plus a search."""


# ---------------------------------------------------------------- visuals (code builds them; the agent chooses)
def _lead_results(results):
    return [r["result"] for r in results if r["tool"] == "get_lead" and r["result"].get("found") and r["result"].get("rank")]


def visuals(results):
    """Every visual the tool results can support, keyed by id, with a one-line description for the agent to choose from.
    Numbers come only from the results; the agent decides which ones answer the question and where they go."""
    V = {}
    leads = _lead_results(results)
    cut = data()["fit_cut"]
    for r in results:
        x = r["result"]
        if r["tool"] == "get_lead" and x.get("current_customer"):
            V[f"customer_{x['id'].replace(':', '_')}"] = {"type": "card", "desc": f"{x['name']} as a current customer: owner, Fit and the expansion angle",
                                                         "lead": {"id": x["id"], "name": x["name"], "score": x["score"], "fit": x["fit"], "intent": x["intent"],
                                                                  "lane": x["owner"], "contact": x.get("contact"), "top_reason": x.get("expansion_angle"), "rank": None, "of": None}}
    for x in leads:
        k = x["id"].replace(":", "_")
        s = x["score_from"]
        V[f"score_{k}"] = {"type": "breakdown", "desc": f"how {x['name']}'s score {x['score']} splits into Fit, Intent and Product",
                           "title": f"{x['name']}: where its {x['score']} points come from",
                           "segments": [{"label": "Fit", "value": s["fit"]}, {"label": "Intent", "value": s["intent"]}, {"label": "Product", "value": s["product"]}]}
        V[f"ledger_{k}"] = {"type": "ledger", "desc": f"{x['name']}'s four Fit inputs, earned vs possible (which input is missing)",
                            "title": f"{x['name']}: Fit {x['fit']} of 100, input by input",
                            "items": [{"label": p["input"], "value": p["points"] or 0, "max": p["of"] or 0, "state": p["state"]} for p in x["fit_ledger"] if p.get("of")]}
        pend = sum(p.get("would_add") or 0 for p in x["upside"]["awaiting_approval"])
        unk = sum(u.get("max_points") or 0 for u in x["upside"]["unknown_inputs"])
        V[f"cut_{k}"] = {"type": "cut", "desc": f"{x['name']}'s Fit against the sales cut of {cut}, with what approval or unknowns could add (use for 'what would it take', 'does it clear')",
                         "title": f"{x['name']}: Fit {x['fit']} vs the sales cut of {cut}", "fit": x["fit"], "cut": cut, "pending": pend, "unknown": unk}
        if x.get("intent_events"):
            V[f"events_{k}"] = {"type": "events", "desc": f"{x['name']}'s dated Intent events and their points (use for 'why now', timing)",
                                "title": f"{x['name']}: what changed recently", "items": [e for e in x["intent_events"] if e.get("date")]}
        V[f"card_{k}"] = {"type": "card", "desc": f"{x['name']} at a glance: score, lane, contact, top reason, with an Open button (use when recommending it)",
                          "lead": {kk: x.get(kk) for kk in ("id", "name", "domain", "score", "fit", "intent", "lane", "contact", "top_reason", "rank", "of", "workload")}}
    if len(leads) >= 2:
        ids = "_".join(x["id"].replace(":", "_") for x in leads[:3])
        names = [x["name"] for x in leads[:3]]
        V[f"compare_{ids}"] = {"type": "compare", "desc": f"side-by-side Fit inputs, Intent and score for {', '.join(names)} (use for comparisons)",
                               "title": "Side by side: " + " vs ".join(names),
                               "leads": [{"id": x["id"], "name": x["name"], "score": x["score"], "fit": x["fit"], "intent": x["intent"],
                                          "inputs": [{"label": p["input"], "value": p["points"] or 0, "max": p["of"] or 0, "state": p["state"]} for p in x["fit_ledger"] if p.get("of")]}
                                         for x in leads[:3]]}
    rows = {r["id"]: r for r in data()["rows"]}
    rk = ranked()
    hl = {x["id"] for x in leads}
    if leads:
        # where they sit among every lead: Fit vs Intent for the whole list, with the cut line
        V["field"] = {"type": "field", "desc": f"every lead on the list as a dot (Fit vs Intent) with {', '.join(x['name'] for x in leads[:3])} highlighted and the sales cut line: shows where it sits in the whole market",
                      "title": f"{' and '.join(x['name'] for x in leads[:3])} among all {len(rk)} leads", "cut": cut,
                      "pts": [[x["fit"], x["intent"]] for x in rk if x["id"] not in hl],
                      "hl": [{"label": x["name"], "id": x["id"], "x": x["fit"], "y": x["intent"]} for x in leads[:3]]}
        V["dist"] = {"type": "hist", "desc": "histogram of every lead's score with these leads marked: how rare a score like this is",
                     "title": f"Score distribution across {len(rk)} leads", "bins": [sum(1 for x in rk if b <= x["score"] < b + 5) for b in range(0, 100, 5)],
                     "marks": [{"label": x["name"], "value": x["score"]} for x in leads[:3]]}
    for x in leads[:3]:
        k = x["id"].replace(":", "_")
        u = (rows.get(x["id"]) or {}).get("usage")
        if u and u.get("days"):
            ev = [{"date": e["date"][:10], "label": e["event"]} for e in x.get("intent_events") or [] if e.get("date") and u["days"][0] <= e["date"][:10] <= u["days"][-1]]
            V[f"usage_{k}"] = {"type": "area", "desc": f"{x['name']}'s daily OpenRouter tokens by model over {len(u['days'])} days, with its dated events marked (shows the model switch or surge itself)",
                               "title": f"{x['name']}: daily OpenRouter tokens by model (billions)", "days": u["days"],
                               "series": [{"name": s_["name"], "vals": s_["vals"]} for s_ in u["series"][:5]], "events": ev}
        mix = [m for m in (rows.get(x["id"]) or {}).get("stack") or [] if m.get("kind") == "Model on OpenRouter"]
        if mix:
            items = [{"label": re.sub(r" \(\d+%\)$", "", m["what"]), "value": int((re.search(r"\((\d+)%\)", m["what"]) or [0, 0])[1])} for m in mix[:5]]
            V[f"mix_{k}"] = {"type": "mix", "desc": f"{x['name']}'s model mix on OpenRouter this month (which models it runs)", "title": f"{x['name']}: model mix this month",
                             "items": items + ([{"label": "Other models", "value": 100 - sum(i["value"] for i in items)}] if sum(i["value"] for i in items) < 100 else [])}
        wl = (rows.get(x["id"]) or {}).get("workload") or {}
        if wl.get("id"):
            co = [y for y in rk if (y.get("workload") or {}).get("id") == wl["id"]]
            V[f"cohort_{k}"] = {"type": "strip", "desc": f"every account in {x['name']}'s workload group ({wl.get('name')}) by Fit, with the cut: how it stands among peers",
                                "title": f"{wl.get('name')}: {len(co)} accounts by Fit", "cut": cut,
                                "pts": [y["fit"] for y in co if y["id"] != x["id"]], "hl": {"label": x["name"], "value": x["fit"]}}
    if leads:
        x = leads[0]
        k = x["id"].replace(":", "_")
        V[f"weights_{k}"] = {"type": "slope", "desc": f"{x['name']}'s rank under three weightings of Fit vs Intent: is #{x['rank']} robust to the weights?",
                             "title": f"{x['name']}: rank if the weights changed", "cols": list(x["rank_if_weights"]),
                             "lines": [{"label": x["name"], "id": x["id"], "ranks": list(x["rank_if_weights"].values()), "hl": True}]
                                      + [{"label": y["name"], "id": y["id"], "ranks": list(get_lead(y["id"])["rank_if_weights"].values())} for y in leads[1:3]]}
    if len(leads) >= 2:
        us = [(x, (rows.get(x["id"]) or {}).get("usage")) for x in leads[:3]]
        us = [(x, u) for x, u in us if u and u.get("days")]
        if len(us) >= 2:
            days = us[0][1]["days"]
            V["usage_compare"] = {"type": "lines", "desc": "daily OpenRouter tokens, total per day, for the compared leads on one chart (who is bigger and who is growing)",
                                  "title": "Daily OpenRouter tokens (billions): " + " vs ".join(x["name"] for x, _ in us), "days": days,
                                  "series": [{"name": x["name"], "vals": [round(sum(s_["vals"][i] for s_ in u["series"] if i < len(s_["vals"])), 1) for i in range(len(days))]} for x, u in us]}
    for x in leads[:1]:
        k = x["id"].replace(":", "_")
        pts = {t["id"]: t for t in x["top5"]}
        pts.setdefault(x["id"], {"id": x["id"], "name": x["name"], "score": x["score"], "fit": x["fit"], "intent": x["intent"]})
        V[f"rank_{k}"] = {"type": "bars", "desc": f"{x['name']}'s score against the top 5 of the list (use for 'why ranked', standing)", "max": 100,
                          "title": f"{x['name']} is #{x['rank']} of {x['of']}: score vs the top of the list",
                          "items": [{"label": t["name"], "id": t["id"], "value": t["score"], "hl": t["id"] == x["id"]} for t in pts.values()]}
    for n, r in enumerate(results):
        x = r["result"]
        if r["tool"] in ("search_leads", "show_on_page") and x.get("leads"):
            key = "momentum" if x["filters"].get("rank_by") == "momentum" else "score"
            V[f"list{n}"] = {"type": "table", "desc": f"table of the {len(x['leads'])} leads from search {x['filters']} (who to work, lists)",
                             "title": f"{x['summary']['matched']} matching leads" + (f" ({', '.join(f'{k}={v}' for k, v in x['filters'].items() if k != 'rank_by')})" if len(x["filters"]) > 1 else ""),
                             "cols": ["Lead", "Momentum" if key == "momentum" else "Score", "Fit", "Intent", "Lane", "Contact"],
                             "rows": [{"id": l["id"], "cells": [l["name"], l.get(key, 0), l["fit"], l["intent"], l["lane"], (l["contact"] or "").split(",")[0] or "–"]} for l in x["leads"]]}
            V[f"bars{n}"] = {"type": "bars", "desc": f"bar chart of {key} for the same {len(x['leads'])} leads", "max": 100,
                             "title": f"{'Momentum' if key == 'momentum' else 'Score'}, top {len(x['leads'])} of {x['summary']['matched']}",
                             "items": [{"label": l["name"], "id": l["id"], "value": l.get(key) or 0} for l in x["leads"]]}
            if len(x["leads"]) >= 3:
                V[f"map{n}"] = {"type": "scatter", "desc": f"Fit vs Intent for the same leads, with the sales cut line", "title": "Fit vs Intent", "cut": cut,
                                "points": [{"label": l["name"], "id": l["id"], "x": l["fit"], "y": l["intent"]} for l in x["leads"]]}
        if r["tool"] == "search_leads" and x.get("leads") and any("fit_if_approved" in l for l in x["leads"]):
            V[f"approve{n}"] = {"type": "table", "desc": "what approving each pending fact would change: Fit, cut, score and rank before and after",
                                "title": "If the pending facts were approved", "cols": ["Lead", "Fit now", "Fit after", "Rank after", "Clears cut", "Pending input"],
                                "rows": [{"id": l["id"], "cells": [l["name"], l["fit"], l["fit_if_approved"], l["rank_if_approved"],
                                                                   "Yes" if l["clears_cut_if_approved"] else "No", ", ".join(l["pending_inputs"])]}
                                         for l in x["leads"] if "fit_if_approved" in l]}
        if r["tool"] == "stats" and x.get("worked_example"):
            w = x["worked_example"]
            V["formula"] = {"type": "breakdown", "desc": f"worked example: how {w['lead']}'s score is built from weighted Fit, Intent and Product",
                            "title": f"{w['lead']}: {w['arithmetic']}", "segments": [{"label": "0.5 x Fit", "value": w["fit_part"]}, {"label": "0.3 x Intent", "value": w["intent_part"]},
                                                                                     {"label": "0.2 x Product", "value": w["product_part"]}]}
        if r["tool"] == "stats":
            V["lanes"] = {"type": "bars", "desc": "how many leads sit in each lane (whole list)", "title": "Leads by lane", "max": max(x["lanes"].values()),
                          "items": [{"label": k, "value": v} for k, v in x["lanes"].items()]}
            V["bands"] = {"type": "bars", "desc": "how many leads fall in each score band (whole list)", "title": "Leads by score band", "max": max(x["score_bands"].values()),
                          "items": [{"label": k, "value": v} for k, v in x["score_bands"].items()]}
    return V


# ---------------------------------------------------------------- one turn
def _history(msgs):
    return "\n".join(f"{m['role'].upper()}: {m['text'][:600]}" for m in msgs[-6:])


def digest(results):
    """What the planner sees of earlier rounds: enough to decide what to look at next, not the whole payload."""
    out = []
    for r in results:
        x = r["result"]
        if "summary" in x:
            out.append({"tool": r["tool"], "args": r["args"], "matched": x["summary"]["matched"], "leads": [(l["name"], l["id"], l["score"]) for l in x["leads"][:8]]})
        elif x.get("rank"):
            out.append({"tool": r["tool"], "args": r["args"], "lead": x["name"], "rank": x["rank"], "neighbors": x["neighbors"],
                        "cohort": x.get("workload_cohort"), "upside": x["upside"]})
        else:
            out.append({"tool": r["tool"], "args": r["args"], "result": json.dumps(x)[:300]})
    return json.dumps(out)[:4000]


def _resolve(name, msgs):
    """A lead from a name in the question; "it"/"them"/"there" means the last lead the conversation linked."""
    n = (name or "").strip(" ?.!'\"").lower()
    if n in ("it", "them", "they", "there", "that one", "this one", "that company", "this company", "it's", "its"):
        for m in reversed(msgs[:-1]):
            ids = re.findall(r"\]\(#([^)]+)\)", m.get("text") or "")
            if ids:
                return ids[0]
        return None
    n = re.sub(r"^(the )", "", n)
    if len(n) < 2:
        return None
    r = get_lead(n)
    return r["id"] if r.get("found") else None


FAST = [(re.compile(r"^(?:so )?why is (.+?) (?:ranked|rank|#|number|first|top|so high|so low|scored|at the top)", re.I), "lead"),
        (re.compile(r"^what would it take for (.+?) to ", re.I), "lead"),
        (re.compile(r"^(?:why now for|why reach out to|why contact|tell me about|what about) (.+?)(?: now| right now)?[?.!]*$", re.I), "lead"),
        (re.compile(r"^(?:how does|how do) (.+?) compare (?:with|to|against) (.+?)[?.!]*$", re.I), "two"),
        (re.compile(r"^compare (.+?)(?:,| and | with | vs\.? | to )(.+?)(?:(?:,| and )(.+?))?(?: side by side)?[?.!]*$", re.I), "two")]


def fast_plan(msgs):
    """Code plans the questions it can recognise: no model call, so the answer starts several seconds sooner."""
    q = msgs[-1]["text"].strip()
    for rx, kind in FAST:
        m = rx.match(q)
        if not m:
            continue
        ids = [_resolve(g, msgs) for g in m.groups() if g]
        if ids and all(ids):
            return [{"tool": "get_lead", "args": {"query": i}} for i in dict.fromkeys(ids)][:3]
    return None


def plan(msgs, done=None):
    """Returns (calls, more): `more` says whether the planner wants to look again after seeing these results."""
    done = done or []
    so_far = f"\nTools already run this turn (don't repeat them):\n{digest(done)}\nCall more tools only if the answer needs them (a comparison, a neighbor, a cohort, a drill-down)." if done else ""
    prompt = f"""You are the planning step of an analyst agent over Fireworks AI's lead-scoring list. Conversation so far:
{_history(msgs)}

Tools:
{MENU}
{so_far}
Pick the tool calls (at most 3) for the last USER message. Resolve "it", "they", "that one" from the conversation. Get
everything you need in this one round when you can: get_lead already includes rank, neighbors, the top 5 and the cohort,
so don't fetch those separately. Set "more" true only if you must see these results before choosing another call.
Return JSON only: {{"calls": [{{"tool": "...", "args": {{...}}}}], "more": false}}."""
    key = "chat_plan_" + hashlib.sha1(prompt.encode()).hexdigest()[:16]
    r = llm.ask(key, prompt, tools=(), timeout=45) or llm.ask(key, prompt, tools=(), timeout=45) or {}
    seen = {json.dumps([d["tool"], d["args"]], sort_keys=True) for d in done}
    calls = [c for c in (r.get("calls") or []) if isinstance(c, dict) and c.get("tool") in TOOLS
             and json.dumps([c["tool"], c.get("args") or {}], sort_keys=True) not in seen][:3]
    return calls, bool(r.get("more"))


def run_tools(calls):
    from concurrent.futures import ThreadPoolExecutor
    def one(c):
        args = c.get("args") if isinstance(c.get("args"), dict) else {}
        try:
            res = TOOLS[c["tool"]](**{k: v for k, v in args.items() if isinstance(k, str)})
        except TypeError as e:
            res = {"error": f"bad arguments: {e}"}
        except Exception as e:  # one tool's bug must never take down the whole reply
            print(f"[chat] tool {c.get('tool')} failed: {type(e).__name__}: {e}", flush=True)
            res = {"error": "This lookup failed; answer from the other results or say it's unavailable."}
        return {"tool": c["tool"], "args": args, "result": res}
    with ThreadPoolExecutor(3) as ex:
        out = list(ex.map(one, calls))
    for r in out:  # the rules every answer may lean on travel with every result
        if isinstance(r["result"], dict):
            r["result"]["rules"] = {"sales_cut": data()["fit_cut"], "sales_cut_is_on": "Fit, not score"}
    return out


def compact(results):
    """The answer and review prompts get the results without bulk: shorter prompts, faster and steadier replies."""
    def trim(o):
        if isinstance(o, dict):
            return {k: trim(v) for k, v in o.items() if v not in (None, [], {}, "")}
        if isinstance(o, list):
            return [trim(v) for v in o]
        if isinstance(o, str) and len(o) > 140:
            return o[:140] + "…"
        return o
    return json.dumps(trim(results), separators=(",", ":"))[:11000]


NUM = re.compile(r"(?<![\w#:.\-/])\d+(?:\.\d+)?(?![\w\-])")


def check(text, results):
    """Code decides whether the reply can be shown. Returns a list of problems (empty = ok)."""
    blob = json.dumps(results)
    nums = set(re.findall(r"\d+(?:\.\d+)?", blob))
    for x in [n for n in nums if "." in n]:  # a real number may be stated rounded (307.4 -> 307 or 307.4), never moved
        nums |= {str(round(float(x))), f"{float(x):.1f}".rstrip("0").rstrip(".")}
    probs = []
    bare = re.sub(r"\[[^\]]*\]\(#[^)]*\)|\[\[v:[^\]]+\]\]", "", text)
    for n in set(NUM.findall(bare)):
        if n not in nums and n not in {"0", "1", "2", "3", "80", "0.5", "0.3", "0.2", "0.8"}:  # small counts, the cut and the weights
            probs.append(f"the number {n} is not in the tool results")
    ids = {r["id"] for r in data()["rows"]}
    for lid in re.findall(r"\]\(#([^)]+)\)", text):
        if not lid.startswith("run:") and lid not in ids:
            probs.append(f"#{lid} is not a lead id")
    for f in set(re.findall(r"\b[a-z]+(?:_[a-z0-9]+)+\b", bare)):
        probs.append(f"it prints the field name {f}; say it in words")
    if scrub_money_text(text) != text or re.search(r"\b(revenue|funding|raised|valuation)\b", text, re.I):
        probs.append("it mentions money (revenue, funding, prices)")
    return probs


ACTIONS = {"open": "open a lead's panel (arg: lead id)", "show": "switch the table to a search's view (arg: the search number, e.g. 0)",
           "score": "start live research on a domain (arg: domain)", "ask": "ask a follow-up (arg: the question)"}


def answer(msgs, results, V, problems=None, draft=None):
    fix = (f"\nYour previous draft is below. Edit it to fix exactly these problems and keep everything else: {'; '.join(problems)}."
           f"\nTo fix a number that isn't in the results, delete it or use one that is; never compute a new one."
           f"\nPrevious draft:\n{draft}" if problems and draft else "")
    menu = "\n".join(f"- {k}: {v['desc']}" for k, v in V.items()) or "(none)"
    prompt = f"""You are SignalDesk, the lead-scoring analyst for Fireworks AI's GTM team (Fireworks sells fast inference and
fine-tuning for open models). You answer in a Slack thread with text, visuals and buttons. Conversation:
{_history(msgs)}

Tool results (the only facts you may use):
{compact(results)}

Visuals you can place (drawn by code from these results):
{menu}

Write the reply to the last USER message like a sharp RevOps analyst.
- First line: the direct answer in one sentence, in **bold**, naming and linking the lead(s) it's about (never just "it").
- Keep the prose under 180 words: the visuals carry the detail, the text says what they mean.
- Include at least one non-obvious finding the computed fields reveal, stated plainly: a rank that changes under other weights,
  a model move (say whether it's within the same family), weekly token growth, the gap to a neighbor, where it sits in its cohort.
- Then 2-4 bullets of evidence and insight: what drives it, how it compares, what's missing or pending, what's surprising.
  The computed fields are the insight; use them: points_ahead / points_behind, rank_in_cohort, fit_points_short_of_cut,
  fit_if_approved / rank_if_approved / clears_cut_if_approved, fit_ceiling, worked_example. Quantify every claim with them.
  Don't restate what a visual you place already shows; interpret it. For a current customer, frame it for the account team.
- Place 1-3 visuals that best answer THIS question by putting [[v:<id>]] on its own line where it belongs. Choose by the
  question, and prefer the visuals that show something the text can't: usage over time, model mix, the whole-market field,
  the distribution, the cohort strip, weight sensitivity. Guide: "why ranked" -> field or weights + ledger; "what would it
  take" -> cut; "compare" -> compare or usage_compare; "why now" -> usage (the switch is visible) or events; "who to call" ->
  table; one lead in depth -> usage, mix, cohort. Use a different visual type for each one you place.
- Last line starts "Next:" with the single most useful action, and it must fit the lead's lane: SDR or White glove -> a rep
  reaches out; Marketing nurture -> a campaign or ABM audience, not a rep; Partnerships -> the partner team; Self-serve ->
  product-led onboarding; awaiting approval -> a person reviews the pending fact; a current customer -> the account team.
- Every number must appear in the tool results exactly; never compute, estimate or round differently. The sales cut (80)
  applies to Fit, not score. Refer to companies as "it". Link leads as [Name](#<id>); a live run as [run](#run:<run_id>).
- No outside knowledge about these companies. No money, revenue, funding or prices. No headers or tables in the text.
- Describe what changed, not why: never infer a motive or cause the results don't state ("re-evaluating models", "not from press").
  A small sample (2 vs 1) is a weak signal; say so if you lean on it.
- If the question asks for something the data doesn't hold (money, a guess), say so in one or two lines and skip visuals.
- Never write field or variable names (like over_sales_cut or fit_if_approved); say it in plain words.
- If a show_on_page result is present, say the table now shows that view.
- A lead marked not_a_buyer (a competitor, model lab, gateway or analyst): say what it is and who owns it. Its Fit and score
  don't make it a lead and aren't the reason it's excluded, so don't argue from them.
- For what it would take to reach the cut, use the room list: each open input and what it could add. Never imply inputs are
  unknown when the list says the gap is an unclassified workload or a pending approval.
- A company that isn't on the list has no score yet; say a live score can research it, nothing more.
Also give 0-3 buttons from: {json.dumps(ACTIONS)}, and 2-3 short follow-up questions answerable with the tools.{fix}
Return JSON only: {{"text": "...", "actions": [{{"type": "open|show|score|ask", "arg": "...", "label": "short button text"}}], "followups": ["..."]}}"""
    key = "chat_answer_" + hashlib.sha1(prompt.encode()).hexdigest()[:16]
    r = llm.ask(key, prompt, tools=(), timeout=60) or llm.ask(key, prompt, tools=(), timeout=60) or {}  # a stalled call is cut off and retried once
    if not isinstance(r, dict):
        return "", [], []
    fu = [re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", f).strip() for f in (r.get("followups") or []) if isinstance(f, str)]
    fu = [f for f in fu if 5 < len(f) < 100 and not NUM.search(f)][:3]
    return (r.get("text") or "").strip(), fu, [a for a in (r.get("actions") or []) if isinstance(a, dict)][:3]


def actions_ok(acts, results):
    """Code validates every button: a real lead, a real search, a domain, a short question."""
    ids = {r["id"] for r in data()["rows"]}
    out = []
    for a in acts:
        t, arg, lab = a.get("type"), str(a.get("arg") or ""), str(a.get("label") or "")[:40]
        if t == "open" and arg in ids:
            out.append({"type": t, "arg": arg, "label": lab or "Open"})
        elif t == "show" and arg.isdigit() and int(arg) < len(results) and results[int(arg)]["tool"] in ("search_leads", "show_on_page"):
            f = results[int(arg)]["result"].get("filters") or results[int(arg)]["args"]
            out.append({"type": t, "view": show_on_page(**{k: v for k, v in f.items() if k in ("rank_by", "lane", "workload", "region", "kind", "has_contact")})["view"],
                        "label": lab or "Show on the page"})
        elif t == "score" and re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", arg.lower()):
            out.append({"type": t, "arg": arg.lower(), "label": lab or f"Score {arg}"})
        elif t == "ask" and 5 < len(arg) < 100 and not NUM.search(arg):
            out.append({"type": t, "arg": arg, "label": lab or arg})
    return out


def review(text, results):
    """A second agent fact-checks the draft against the same tool results. Numbers are checked by code; this catches true
    numbers in false sentences: superlatives ("the only", "all"), wrong comparisons, causes the data doesn't show."""
    prompt = f"""You are a fact-checker for an analyst's reply. Tool results (the only source of truth):
{compact(results)}

Draft reply ([[v:...]] marks are visuals drawn from the same results; ignore them):
{text}

Flag only MATERIAL errors a GTM lead would be misled by:
- a fact about a lead or the list that contradicts the results or isn't in them (a number, a rank, a lane, a contact, an input's state)
- a false superlative or quantifier ("the only", "all", "none", "highest") when the results show otherwise
- a wrong comparison between leads
- facts about a company from outside the results
Do NOT flag: interpretation, recommendations, "Next:" actions, paraphrases of event names, wording, pronouns, or general
statements about how the tools or scoring work that are consistent with the results.
Return JSON only: {{"unsupported": ["<claim>: <what the results actually say>"]}} (empty list if there are no material errors)."""
    key = "chat_review_" + hashlib.sha1(prompt.encode()).hexdigest()[:16]
    r = llm.ask(key, prompt, tools=(), timeout=45) or llm.ask(key, prompt, tools=(), timeout=45) or {}
    return [x for x in (r.get("unsupported") or []) if isinstance(x, str)][:5] if isinstance(r, dict) else ["the fact-check didn't run"]


EARLY = {"field", "lines", "area", "compare", "table", "cut"}


def turn(msgs, step, early=None):
    """step(name, status, note) reports progress to the page; early(visuals) shows code-verified visuals while the text is
    still being written. Returns {"text", "visuals", "actions", "followups", "results", "view", "checked", "secs"}."""
    t0 = time.time()
    results, rnd, more = [], 0, True
    fp = fast_plan(msgs)
    if fp:
        step("plan", "done", "Recognised the question: " + ", ".join(f"{c['tool']}({c['args']['query']!r})" for c in fp))
        step("tools", "running", "Running tools on the lead list")
        results = run_tools(fp)
        step("tools", "done", "; ".join(f"{r['tool']}: rank {r['result'].get('rank')} of {r['result'].get('of')}" if r["result"].get("rank") else f"{r['tool']}: ok" for r in results))
        more = False
    while more and rnd < 2 and len(results) < 6:
        rnd += 1
        name = "plan" if rnd == 1 else "plan2"
        step(name, "running", "Reading the question" if rnd == 1 else "Digging further")
        calls, more = plan(msgs, results)
        calls = calls[: 6 - len(results)]
        step(name, "done", ", ".join(f"{c['tool']}({', '.join(f'{k}={v!r}' for k, v in (c.get('args') or {}).items())})" for c in calls)
             or ("No tool needed" if rnd == 1 else "Enough to answer"))
        if not calls:
            break
        tname = "tools" if rnd == 1 else "tools2"
        step(tname, "running", "Running tools on the lead list")
        new = run_tools(calls)
        results += new
        note = lambda r: (f"{r['result']['summary']['matched']} matched" if "summary" in r["result"] else
                          f"rank {r['result'].get('rank')} of {r['result'].get('of')}" if r["result"].get("rank") else
                          f"table set to {r['result']['matched']} leads" if "view" in r["result"] else
                          "current customer" if r["result"].get("current_customer") else
                          "started run" if r["result"].get("started") else
                          "not on the list" if r["result"].get("found") is False else "ok" if "error" not in r["result"] else r["result"]["error"])
        step(tname, "done", "; ".join(f"{r['tool']}: {note(r)}" for r in new))
    V = visuals(results)
    if early:  # the visuals are verified the moment the tools return: show the most telling ones while the text is written
        pick = {}
        for k, v in V.items():
            if v["type"] in EARLY and v["type"] not in {x["type"] for x in pick.values()}:
                pick[k] = v
        early(dict(list(pick.items())[:2]))
    step("answer", "running", "Writing the analysis and choosing visuals")
    text, fu, acts = answer(msgs, results, V)
    probs = check(text + " " + " ".join(fu), results) if text else ["no reply"]
    step("answer", "done", "Draft written")
    step("check", "running", "Checking numbers and leads (code) and every claim (a second agent)")
    if not probs:
        probs = review(text, results)
    tries = 0
    while probs and tries < 2:
        tries += 1
        step("check", "running", "Correcting the draft against the data")
        text, fu, acts = answer(msgs, results, V, probs, text)
        probs = check(text + " " + " ".join(fu), results) if text else ["no reply"]
        probs = probs or review(text, results)
    ok = not probs
    if not ok:  # never a blank reply and never an unchecked one: code states the facts the tools returned
        text, fu, acts = fallback(results), [], []
    step("check", "done" if ok else "failed", "Numbers and leads match the data; a second agent found no material errors" if ok
         else "The written analysis didn't pass its checks, so this shows the data directly. Flagged: " + "; ".join(p[:120] for p in probs[:2]))
    placed = [m for m in re.findall(r"\[\[v:([^\]]+)\]\]", text) if m in V]
    text = re.sub(r"\[\[v:([^\]]+)\]\]", lambda m: m.group(0) if m.group(1) in V else "", text)
    if not ok:
        placed = list(V)[:2]
    view = next((r["result"]["view"] for r in results if r["tool"] == "show_on_page" and "view" in r["result"]), None)
    if ok:
        text = autolink(text, results)
    return {"text": scrub_money_text(text), "visuals": {k: V[k] for k in dict.fromkeys(placed)}, "actions": actions_ok(acts, results) if ok else [],
            "followups": fu, "results": results, "view": view, "checked": ok, "secs": round(time.time() - t0, 1)}


def autolink(text, results):
    """Every lead the agent looked up is clickable: code links its first plain mention when the draft didn't."""
    for r in results:
        x = r["result"]
        if r["tool"] != "get_lead" or not x.get("found") or not x.get("id") or f"(#{x['id']})" in text:
            continue
        names = [x["name"]] + ([x["name"].split()[0]] if " " in x["name"] and len(x["name"].split()[0]) >= 5 else [])
        m = next((m for n in names for m in [re.search(rf"(?<![\[\w#]){re.escape(n)}(?![\w\]])", text)] if m), None)
        if m:
            text = text[:m.start()] + f"[{m.group(0)}](#{x['id']})" + text[m.end():]
    return text


def fallback(results):
    """The facts, written by code, when no draft passes."""
    lines = []
    for r in results:
        t, x = r["tool"], r["result"]
        if t == "get_lead" and x.get("found") and x.get("rank"):
            lines.append(f"[{x['name']}](#{x['id']}) is #{x['rank']} of {x['of']}: score {x['score']}, Fit {x['fit']}, Intent {x['intent']}, lane {x['lane']}.")
            lines += [f"- {p['input']}: {p['state']}, {p['points'] or 0} of {p['of']}" for p in x["fit_ledger"] if p.get("of")]
        elif t == "get_lead" and x.get("current_customer"):
            lines.append(f"[{x['name']}](#{x['id']}) is a current Fireworks customer; the account team owns it.")
        elif t == "get_lead":
            lines.append(f"{x.get('query')} isn't on the list.")
        elif "summary" in x:
            lines.append(f"{x['summary']['matched']} leads match.")
            lines += [f"- [{l['name']}](#{l['id']}): score {l['score']}, Fit {l['fit']}, {l['lane']}" for l in x["leads"][:6]]
        elif t == "stats":
            lines.append(f"{x['prospect_accounts']} prospect accounts; {x['over_sales_cut']} clear the sales cut (Fit {x['sales_cut']}); {x['awaiting_approval']} await approval. {x['score_formula']}.")
        elif t == "show_on_page":
            lines.append(f"The table now shows {x['matched']} leads.")
        elif t == "score_company":
            lines.append(f"Live run for {x.get('domain')}: {x.get('status') or x.get('error')}" + (f" [run](#run:{x['run_id']})" if x.get("run_id") else ""))
    return "\n".join(lines) or "The list doesn't have data for that question."
