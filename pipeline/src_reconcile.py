"""Reconcile agent: the nightly HubSpot <-> Salesforce check, with an agent on the cases a rule can't settle.

The writer (route.py -> fw_* fields) removes most drift by being the only writer. What's left is judgment:
is "Anysphere" in Salesforce the same company as "Cursor" in HubSpot? Did the SDR's disqualification still hold after
new signals? Is the contact who bounced the champion who moved? The agent reads both records plus our evidence and says
what is true. CODE decides what gets applied: owner changes, opportunity changes and re-opening a disqualified lead
always become a task for a person; identity merges, lead-to-account matches and field corrections apply on their own
when the agent is confident.

The records below are SAMPLES built on real accounts from this run (we don't have Fireworks' CRMs). The breakages are
common two-CRM failures: two systems, two owners, two scores, a sync that fights itself.
Output: data/raw/reconcile.json
"""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, SITE, load, save

V = "reconcile_v2"
AUTO = {"merge", "match_lead_to_account", "fix_field", "mark_partner", "suppress_score_property"}  # safe to apply
NEVER_AUTO = {"change_owner", "reopen_disqualified", "change_opportunity", "new_contact"}  # always a task for a person

ASK = """You reconcile HubSpot and Salesforce for Fireworks AI's GTM team. Fireworks' rules:
- One writer: a score service writes fw_* fields (fw_fit, fw_route, fw_owner...) to both CRMs. Neither CRM computes them.
- Salesforce is the authority on ownership, opportunities and sales dispositions. HubSpot is where marketing works.
- Accounts are keyed on root domain, people on lowercased email.

These are simulated CRM snapshots. Identify the observed mismatch and propose the next action. No action has executed.
{case}

Decide what is actually true and what should change. Return ONE JSON object:
{{"what_broke": "at most 25 words, plain",
 "truth": "at most 25 words: what is true and the deciding fact",
 "actions": [{{"system": "hubspot" | "salesforce" | "both", "type": "merge" | "match_lead_to_account" | "fix_field" | "mark_partner" |
             "suppress_score_property" | "change_owner" | "reopen_disqualified" | "change_opportunity" | "new_contact" | "none",
             "write": "the exact change, at most 30 words, naming the object and the change"}}],
 "notify": "who would be told, at most 20 words" | null,
 "confidence": 0.0-1.0,
 "root_cause": "a possible upstream cause ONLY if the records support it, else 'Cause not established from these snapshots.'"}}
Use only the facts given. No dollar figures."""


def cases(d):
    A = {a["key"]: a for a in d["accounts"]}
    ch = {c["name"]: c for c in d.get("champions") or []}
    g = lambda k: A.get(k) or {}
    out = []
    if g("cursor.com"):
        out.append({"id": "identity", "label": "Same company, two names", "account": "cursor.com",
                    "hubspot": {"company": "Cursor", "domain": "cursor.com", "lifecycle": "lead", "owner": "SDR AI Native (round robin)"},
                    "salesforce": {"account": "Anysphere, Inc.", "website": "anysphere.inc", "type": "Customer", "owner": "Account management"},
                    "evidence": "Cursor is listed as an existing Fireworks customer in our customer-story list. Anysphere, Inc. is the company that makes Cursor."})
    if g("janitorai.com"):
        a = g("janitorai.com")
        out.append({"id": "disposition", "label": "HubSpot re-MQL'd a lead sales disqualified", "account": "janitorai.com",
                    "hubspot": {"contact": "cto@janitorai.com (sample)", "lifecycle": "MQL", "set_by": "workflow 'Webinar attendee -> MQL', 2026-11-02"},
                    "salesforce": {"lead_status": "Disqualified", "reason": "No budget / not now", "set_by": "SDR, 2026-06-10"},
                    "evidence": f"Since June our scrapers found: fw_fit {a.get('fit')}, route {a.get('route')}. " + "; ".join(list((a.get('fit_evidence') or {}).values())[:3])})
    if ch.get("Beyang Liu"):
        c = ch["Beyang Liu"]
        out.append({"id": "moved", "label": "A champion's email bounced", "account": "sourcegraph.com",
                    "hubspot": {"contact": "Beyang Liu", "company": "Sourcegraph", "email_status": "hard bounce 2026-10-28"},
                    "salesforce": {"contact": "Beyang Liu", "account": "Sourcegraph", "title": "CTO", "role": "Champion on closed-won opp"},
                    "evidence": f"Champion check: Beyang Liu is now {c.get('current_title') or ''} at {c.get('current_company')} ({c.get('current_domain')}), since {c.get('since')}. Source: {c.get('source')}"})
    if g("letta.com"):
        out.append({"id": "owner", "label": "Two owners for one account", "account": "letta.com",
                    "hubspot": {"company": "Letta", "owner": "SDR AI Native rep (round robin, 2026-11-05)"},
                    "salesforce": {"account": "Letta", "owner": "AE", "open_opportunity": "Letta - dedicated deployment eval, stage Discovery, created 2026-10-30"},
                    "evidence": f"fw_route {g('letta.com').get('route')}, fw_owner {g('letta.com').get('owner')}."})
    if g("portkey.ai"):
        out.append({"id": "partner", "label": "Partner counted as a customer", "account": "portkey.ai",
                    "hubspot": {"company": "Portkey AI", "lifecycle": "customer", "set_by": "integration partner form"},
                    "salesforce": {"account": "Portkey AI", "type": "Technology Partner"},
                    "evidence": "Portkey is an AI gateway with a published Fireworks integration. It routes its customers' traffic to Fireworks; it is not itself an inference buyer. fw_route partner."})
    if g("sakana.ai"):
        out.append({"id": "score", "label": "Two scores that disagree", "account": "sakana.ai",
                    "hubspot": {"company": "Sakana AI", "hubspot_score": 12, "lifecycle": "subscriber", "basis": "email opens and page views"},
                    "salesforce": {"account": "Sakana AI", "fw_fit": g("sakana.ai").get("fit"), "fw_route": g("sakana.ai").get("route")},
                    "evidence": "Marketing's MQL report filters on hubspot_score > 50, so this account is invisible to it. " + "; ".join(list((g('sakana.ai').get('fit_evidence') or {}).values())[:2])})
    if g("cartesia.ai"):
        out.append({"id": "lead_match", "label": "Lead never attached to its account", "account": "cartesia.ai",
                    "hubspot": {"contact": "ml-eng@cartesia.ai (sample)", "company": "Cartesia AI Inc"},
                    "salesforce": {"lead": "ml-eng@cartesia.ai", "company": "Cartesia AI Inc", "status": "Open, unconverted 41 days",
                                   "existing_account": "Cartesia (cartesia.ai), owner SDR AI Native"},
                    "evidence": "Same root domain cartesia.ai. The lead sat in the unassigned queue because the company string didn't match the account name."})
    out.append({"id": "free_email", "label": "Big usage on a personal email", "account": None,
                "hubspot": {"contact": "jordan.m@gmail.com (sample)", "company": None, "lifecycle": "subscriber"},
                "salesforce": {"lead": None},
                "evidence": "Product events: moved to an on-demand (dedicated) deployment; invited 3 teammates whose emails end in @northwind-labs.ai (sample domain, not in our graph)."})
    return out


def one(c):
    txt = json.dumps({k: c[k] for k in ("label", "hubspot", "salesforce", "evidence")}, indent=1)
    r = llm.ask(f"{V}_{c['id']}_{hashlib.sha1(txt.encode()).hexdigest()[:10]}", ASK.format(case=txt), tools=(), timeout=240)
    if not r:
        return None
    acts = r.get("actions") or []
    conf = float(r.get("confidence") or 0)
    for x in acts:  # code, not the agent, decides what is applied
        t = x.get("type")
        x["applied"] = "auto" if t in AUTO and conf >= 0.8 else "none" if t == "none" else "task"
    return {**c, **r, "auto": sum(x["applied"] == "auto" for x in acts), "tasks": sum(x["applied"] == "task" for x in acts)}


def run():
    d = load(SITE / "data.json")
    with ThreadPoolExecutor(8) as ex:
        res = [r for r in ex.map(one, cases(d)) if r]
    save(RAW / "reconcile.json", res)
    print(f"[reconcile] {len(res)} cases: {sum(r['auto'] for r in res)} auto-applied actions, {sum(r['tasks'] for r in res)} tasks for a person")
    return res


if __name__ == "__main__":
    run()
