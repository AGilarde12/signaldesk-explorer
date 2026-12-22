"""Durable per-lead workflow: one inbound event (a signup, a form, a GitHub issue or fork, a post) gets its own run, step by
step, instead of waiting for the nightly batch. Same shape as Vercel's lead agent (trigger -> research agent -> qualify ->
draft -> human approval -> CRM), with one difference that matters here: the agent only proposes facts. Code verifies them
and the same scoring framework as every account scores and routes the lead.

Steps (each one's output is saved to data/runs/<run>.json the moment it finishes, so a crash or a failed agent call
resumes at that step, never re-running what already succeeded):
  receive   normalize the event, dedupe on event id
  suppress  Fireworks staff, current customers, account-team accounts: stop here, hand to the account team
  research  agent (Sonnet + web via claude -p): who is this, where do they work, what does the company do with AI
  verify    code: the role page loads and names the person; each company fact needs a live source; matched accounts use
            their own verified Fit ledger instead of anything the agent said
  score     code: Fit (verified facts only), Intent, Product -> priority, same formula as the page
  route     code: same route and lane rules as accounts (below the cut without a hand-raise never goes to an SDR)
  draft     agent (no web): a two-sentence opener from verified facts only; code rejects money and unverified claims.
            Only for lanes a person will work
  approval  human gate: a sales lane or a draft waits here (Slack in production; `workflow.py approve` here)
  crm       code: the HubSpot / Salesforce write as a preview (never sent from this POC)

  python3 pipeline/workflow.py run [--limit N] [--all]   # start runs for inbound events (cached research only unless --all)
  python3 pipeline/workflow.py event data/inbox/x.json   # start one run from an external event (form / webhook payload)
  python3 pipeline/workflow.py resume <run> | --failed
  python3 pipeline/workflow.py approve <run> --by NAME   |   reject <run> --by NAME --note "..."
  python3 pipeline/workflow.py show <run>
  python3 pipeline/workflow.py rerun --stale              # runs started on older rules: re-run the code steps on current rules

Patterns taken from Vercel's Workflow SDK (useworkflow.dev) and its lead-agent template:
  durable steps     "use step": a finished step's output is saved and never re-run; agent steps retry with backoff
  FatalError        Stop: leave on purpose (suppressed, rejected) with a reason, no retry
  hooks             Wait: the approval step pauses the run at no cost until a named person decides; deciding on a run
                    that isn't waiting is refused (a hook that doesn't exist can't be resumed)
  run idempotency   the run id is a hash of the event id, so the same event twice resumes one run, never two
  step idempotency  the CRM write carries a stable key (run id + step), so a retried write upserts instead of duplicating
  versioning        each run records the rules version it was decided on (workflow, routing and scoring.json). A run on
                    older rules is flagged stale and its decision is not used until `rerun --stale` re-decides it
"""
import argparse
import hashlib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import llm
import route
import src_inbound
from common import DATA, SITE, fetch, load, save
from src_enrich import page_text

RUNS = DATA / "runs"
STEPS = ["receive", "suppress", "research", "verify", "score", "route", "draft", "approval", "crm"]
SALES = {"sdr_ai_native", "sdr_enterprise", "white_glove"}
now = lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
_ROOT = Path(__file__).resolve().parents[1]
VERSION = hashlib.sha1(b"".join((_ROOT / f).read_bytes() for f in ("pipeline/workflow.py", "pipeline/route.py", "config/scoring.json"))).hexdigest()[:8]
CODE_STEPS = ["suppress", "verify", "score", "route"]  # deterministic: safe to re-run on new rules with no agent spend


class Wait(Exception):
    """A step that can't finish yet (a person has to decide). The run pauses; nothing is lost."""


class Stop(Exception):
    """The lead leaves the workflow here on purpose (suppressed), with a reason."""


# ---------------------------------------------------------------- the engine: durable steps with retries
def path(rid):
    return RUNS / f"{rid}.json"


def load_run(rid):
    return json.loads(path(rid).read_text())


def save_run(run):
    run["updated"] = now()
    save(path(run["id"]), run)


def step(run, name, fn, retries=1):
    """Run `fn` once per run: a finished step returns its saved output. Agent steps retry with backoff."""
    s = run["steps"].setdefault(name, {"status": "pending", "attempts": 0})
    if s["status"] == "done":
        return s["output"]
    for i in range(retries):
        s.update(status="running", started=s.get("started") or now(), attempts=s["attempts"] + 1)
        save_run(run)
        try:
            out = fn()
        except Wait as w:
            s.update(status="waiting", note=str(w))
            run["status"] = "waiting_approval"
            save_run(run)
            raise
        except Stop as x:
            s.update(status="done", output=None, note=str(x), finished=now())
            run.update(status="stopped", stopped_at=name, reason=str(x))
            save_run(run)
            raise
        except Exception as e:
            s.update(status="failed", error=f"{type(e).__name__}: {str(e)[:200]}")
            save_run(run)
            if i + 1 < retries:
                time.sleep(4 ** i)
                continue
            run["status"] = "failed"
            save_run(run)
            raise
        s.update(status="done", output=out, finished=now())
        s.pop("error", None)
        save_run(run)
        return out


# ---------------------------------------------------------------- the steps
CTX = {}


def ctx():
    if not CTX:
        app = load(SITE / "app.json")
        CTX["acc"] = {a["domain"]: a for a in app["accounts"] if a.get("domain")}
        CTX["lead"] = {l["id"]: l for l in app["leads"]}
    return CTX


def receive(run):
    ev = run["event"]
    return {"lead_id": ev["lead"]["id"], "kind": ev["lead"]["kind"], "source": ev.get("source"), "occurred": ev.get("occurred")}


def suppress(run):
    l, research = run["event"]["lead"], None
    if re.search(r"(^|[@\s])fireworks\s?(ai|\.ai)?\b", l.get("company") or "", re.I):
        raise Stop("Fireworks staff: never a lead")
    a = ctx()["acc"].get(l.get("account") or "")
    if a and (a.get("existing_customer") or (a.get("vendors") or {}).get("fireworks")):
        raise Stop(f"{a['name']} is a current customer: goes to the account team as an expansion note, not a lead")
    return {"checked": ["staff", "customer"], "account": a["domain"] if a else None}


def research(run):
    _, r = src_inbound.one(run["event"]["lead"])
    if r is None:
        raise RuntimeError("research agent returned nothing")
    return r


def rendered_text(url):
    import subprocess
    try:
        dom = subprocess.run(["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "--headless=new", "--disable-gpu",
                              "--virtual-time-budget=6000", "--dump-dom", url], capture_output=True, text=True, timeout=60).stdout
    except Exception:
        return ""
    return " ".join(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", dom)).split()).lower()


def verify(run):
    r = run["steps"]["research"]["output"] or {}
    p, c = r.get("person") or {}, r.get("company") or {}
    out = {"identity": "unverified", "facts": {}, "account": None, "notes": []}
    name = (p.get("name") or "").strip()
    if p.get("proof_url") and name:
        last = name.split()[-1].lower()
        body = page_text(p["proof_url"]) or rendered_text(p["proof_url"])
        out["identity"] = "verified" if body and last in body else "unverified"
        out["notes"].append(f"Role page {'names' if out['identity'] == 'verified' else 'does not name' if body else 'did not load, so it cannot confirm'} {name}")
    dom = (p.get("domain") or "").lower().removeprefix("www.") or None
    acct = ctx()["acc"].get(dom) if dom else None
    if acct:
        out["account"] = acct["domain"]
        out["notes"].append(f"Matched {acct['name']}: Fit comes from its own verified ledger ({acct['fit']})")
        return out
    urls = [u for e in (c.get("evidence") or []) for u in re.findall(r"https?://[^\s)\]]+", str(e))]
    live = [u for u in urls[:4] if fetch(u, as_json=False, ttl_hours=72)]
    for k in ("ai_product", "pays_inference", "open_models"):
        out["facts"][k] = bool(c.get(k)) and bool(live)  # an agent fact counts only with a source that loads
    out["notes"].append(f"{len(live)} of {len(urls)} company sources load" if urls else "Agent gave no company sources: facts stay unknown")
    return out


def score(run):
    l, v, r = run["event"]["lead"], run["steps"]["verify"]["output"], run["steps"]["research"]["output"] or {}
    acct = ctx()["acc"].get(v["account"] or "")
    if r.get("role") in ("not_a_fit", "user") or r.get("identified") == "no":
        fit = 0
        why = "Not buying for a company (role: %s)" % r.get("role")
    elif acct:
        fit, why = acct["fit"], f"{acct['name']}'s Fit ledger"
    else:
        f = v["facts"]
        fit = route.fit_of({"ai_product": f.get("ai_product"), "pays_inference": f.get("pays_inference"), "open_models": f.get("open_models"),
                            "scale_band": 0, "workload_band": 1 if f.get("ai_product") else 0})
        why = "Verified agent facts only; scale unknown"
    hand = bool(r.get("hand_raise"))
    pr = route.priority_of(fit, l.get("intent") or 0, l.get("product") or 0) + (30 if hand else 0)
    return {"fit": fit, "intent": l.get("intent") or 0, "product": l.get("product") or 0, "priority": pr, "hand_raise": hand, "fit_from": why}


def route_step(run):
    l, r, sc, v = run["event"]["lead"], run["steps"]["research"]["output"] or {}, run["steps"]["score"]["output"], run["steps"]["verify"]["output"]
    acct = ctx()["acc"].get(v["account"] or "")
    role = r.get("role")
    if role in ("not_a_fit", "user") or r.get("identified") == "no":
        rt = "hand_raise" if sc["hand_raise"] and role == "user" else "self_serve"
    elif role == "partner" or (acct and acct.get("partner")):
        rt = "partner"
    else:
        rt = route.route_of(sc["fit"], sc["intent"], sc["product"], False, False, sc["hand_raise"],
                            signed_up=sc["product"] >= 10 and l["kind"] == "post")  # a person saying they use it, same as batch triage
    lane = route.team_of({"kind": l["kind"], "route": rt, "fit": sc["fit"], "triage": {"role": role}}, acct)
    if lane in SALES and v["identity"] != "verified":
        lane = "identity"  # a rep never works a person we couldn't confirm
    return {"route": rt, "lane": lane}


def draft(run):
    lane = run["steps"]["route"]["output"]["lane"]
    if lane not in SALES and run["steps"]["route"]["output"]["route"] != "hand_raise":
        return None  # nobody will work this lead 1:1, so no draft
    r, v = run["steps"]["research"]["output"] or {}, run["steps"]["verify"]["output"]
    facts = {"person": (r.get("person") or {}).get("name"), "title": (r.get("person") or {}).get("title"),
             "company": (r.get("person") or {}).get("company"), "did": r.get("signal"), "verified": v["notes"]}
    d = llm.ask(f"wf_draft_{run['id']}", "Write a two-sentence first note from a Fireworks AI rep to this person. Use ONLY these facts; "
                "no numbers, prices, funding, or claims about their stack beyond what is listed. Return JSON {\"text\": \"...\"}.\n"
                + json.dumps(facts), tools=(), timeout=180) or {}
    t = (d.get("text") or "").strip()
    if not t or route.MONEY.search(t) or len(t.split()) > 70:
        raise RuntimeError("draft failed the code check (empty, money or too long)")
    return {"text": t}


def approval(run):
    lane = run["steps"]["route"]["output"]["lane"]
    if lane not in SALES and not run["steps"]["draft"]["output"]:
        return {"needed": False}
    d = run.get("decision")
    if not d:
        raise Wait(f"Waiting for a person: {lane} lead{' with a draft' if run['steps']['draft']['output'] else ''}")
    if d["status"] == "rejected":
        raise Stop(f"Rejected by {d['by']}: {d.get('note') or ''}".strip(": "))
    return {"needed": True, **d}


def crm(run):
    l, r = run["event"]["lead"], run["steps"]["research"]["output"] or {}
    sc, rt = run["steps"]["score"]["output"], run["steps"]["route"]["output"]
    p = r.get("person") or {}
    return {"preview_only": True, "idempotency_key": f"{run['id']}:crm",  # HubSpot upsert key: a retried write can't duplicate
            "hubspot.contact": {"firstname": (p.get("name") or "").split(" ")[0] or None, "company": p.get("company"), "jobtitle": p.get("title"),
                                "fw_fit": sc["fit"], "fw_intent": sc["intent"], "fw_product": sc["product"], "fw_route": rt["lane"],
                                "fw_source_event": l.get("evidence", {}).get("url")},
            "task": {"owner_lane": rt["lane"], "due": "1 business day" if rt["lane"] in SALES else None,
                     "body": (run["steps"]["draft"]["output"] or {}).get("text")}}


FNS = {"receive": receive, "suppress": suppress, "research": research, "verify": verify, "score": score,
       "route": route_step, "draft": draft, "approval": approval, "crm": crm}
RETRY = {"research": 3, "draft": 2}


def advance(run):
    """Run every step not yet done, in order. Stops cleanly at a Wait or Stop; a failure is saved for `resume`."""
    if run["status"] in ("done", "stopped"):
        return run
    run["status"] = "running"
    try:
        for name in STEPS:
            step(run, name, lambda name=name: FNS[name](run), RETRY.get(name, 1))
    except (Wait, Stop):
        return run
    except Exception:
        return run
    run["status"] = "done"
    save_run(run)
    return run


def rerun(run):
    """Re-decide a run on the current rules (Vercel's advice for runs pinned to old code: rerun them on the latest version
    with the same inputs). The cached agent research is kept, so this costs nothing; the code steps run again. If the lane
    changes, the draft and any approval are discarded: a person approved a different decision."""
    old = ((run["steps"].get("route") or {}).get("output") or {}).get("lane")
    for n in CODE_STEPS:
        run["steps"].pop(n, None)
    run.update(status="running", version=VERSION, rerun_at=now())
    run.pop("stopped_at", None); run.pop("reason", None)
    try:
        for n in STEPS[:STEPS.index("route") + 1]:
            step(run, n, lambda n=n: FNS[n](run), RETRY.get(n, 1))
    except (Wait, Stop):
        return run
    except Exception:
        return run
    if run["steps"]["route"]["output"]["lane"] != old:
        for n in ("draft", "approval", "crm"):
            run["steps"].pop(n, None)
        run.pop("decision", None)
    return advance(run)


def start(lead, source="pipeline", occurred=None):
    eid = f"{lead['id']}@{(lead.get('evidence') or {}).get('date') or lead.get('date') or ''}"
    rid = hashlib.sha1(eid.encode()).hexdigest()[:10]
    if path(rid).exists():
        return advance(load_run(rid))  # same event again: resume the existing run, never a duplicate
    run = {"id": rid, "event_id": eid, "created": now(), "status": "new", "steps": {}, "version": VERSION,
           "event": {"source": source, "occurred": occurred or (lead.get("evidence") or {}).get("date"), "lead": lead}}
    save_run(run)
    return advance(run)


def trace(n, st):
    """What the page shows for one step: its state and, in a few words, what it found."""
    o, status = st.get("output"), st.get("status", "pending")
    note = st.get("note") or st.get("error")
    if status == "done" and not note:
        if n == "research" and o:
            p = o.get("person") or {}
            note = ", ".join(x for x in [p.get("name"), p.get("title"), p.get("company")] if x) + f" (role: {o.get('role')})"
        elif n == "verify" and o:
            note = "; ".join(o.get("notes") or []) or f"identity {o.get('identity')}"
        elif n == "score" and o:
            note = f"Fit {o['fit']} ({o['fit_from']}), priority {o['priority']}"
        elif n == "route" and o:
            note = f"Lane: {o['lane']}"
        elif n == "draft" and o is None:
            status, note = "skipped", "No one works this lead 1:1, so no draft"
        elif n == "approval" and o and not o.get("needed"):
            status, note = "skipped", "Not a sales lane and no draft: nothing for a person to approve"
        elif n == "approval" and o:
            note = f"{o['status'].capitalize()} by {o['by']}"
        elif n == "crm" and o:
            note = f"Preview: HubSpot contact with fw_route = {o['hubspot.contact']['fw_route']}"
    return {"name": n, "status": status, "note": note}


def index():
    """One line per run for the page: status and each step's state and note."""
    out = {}
    for f in RUNS.glob("*.json"):
        if f.name == "index.json":
            continue
        r = json.loads(f.read_text())
        out[r["event"]["lead"]["id"]] = {"run": r["id"], "status": r["status"], "updated": r.get("updated"),
                                        "steps": [trace(n, r["steps"].get(n) or {}) for n in STEPS],
                                        "result": {k: (r["steps"].get(k) or {}).get("output") for k in ("score", "route")},
                                        "decision": r.get("decision"), "version": r.get("version"),
                                        "current": r.get("version") == VERSION}
    save(RUNS / "index.json", out)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "event", "resume", "approve", "reject", "show", "rerun"])
    ap.add_argument("--stale", action="store_true")
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--failed", action="store_true")
    ap.add_argument("--by")
    ap.add_argument("--note", default="")
    a = ap.parse_args()
    RUNS.mkdir(parents=True, exist_ok=True)
    if a.cmd == "run":
        leads = [l for l in ctx()["lead"].values() if l.get("motion") in ("inbound", "social")]
        if not a.all:  # default: only events whose research is already cached (no new agent spend)
            key = lambda l: llm.CACHE / f"{src_inbound.V}_{hashlib.sha1(src_inbound.lead_text(l).encode()).hexdigest()[:12]}.json"
            leads = [l for l in leads if key(l).exists()]
        leads = sorted(leads, key=lambda l: -l["priority"])[: a.limit or None]
        with ThreadPoolExecutor(4) as ex:
            runs = list(ex.map(start, leads))
    elif a.cmd == "event":
        ev = json.loads(Path(a.arg).read_text())
        runs = [start(ev["lead"], ev.get("source", "webhook"), ev.get("occurred"))]
    elif a.cmd == "resume":
        ids = [f.stem for f in RUNS.glob("*.json") if f.stem != "index" and json.loads(f.read_text())["status"] == "failed"] if a.failed else [a.arg]
        runs = []
        for rid in ids:
            r = load_run(rid)
            for s in r["steps"].values():
                if s["status"] == "failed":
                    s["status"] = "pending"
            runs.append(advance(r))
    elif a.cmd in ("approve", "reject"):
        if not a.by:
            sys.exit("--by is required: every decision names the person")
        r = load_run(a.arg)
        if r["status"] != "waiting_approval":
            sys.exit(f"run {a.arg} is {r['status']}, not waiting for approval: nothing to decide")
        r["decision"] = {"status": "approved" if a.cmd == "approve" else "rejected", "by": a.by, "at": now(), "note": a.note}
        r["steps"]["approval"]["status"] = "pending"
        runs = [advance(r)]
    elif a.cmd == "rerun":
        ids = [f.stem for f in RUNS.glob("*.json") if f.stem != "index" and json.loads(f.read_text()).get("version") != VERSION] if a.stale else [a.arg]
        runs = [rerun(load_run(rid)) for rid in ids]
    else:
        print(json.dumps(load_run(a.arg), indent=1)[:6000])
        sys.exit()
    idx = index()
    from collections import Counter
    print(f"[workflow] {len(runs)} runs this call; all runs: {dict(Counter(v['status'] for v in idx.values()))}")
