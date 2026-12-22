"""Score one company live: type a domain on the page, watch the agents research it and code decide the score.

Same pieces as the nightly pipeline, run for one account and saved step by step (the durable-run pattern of workflow.py):
  receive    normalize the domain
  lookup     already on the list -> open its row. Fireworks itself, a current customer or a reviewed non-buyer -> stop
  site       code: the homepage must load; name and description come from it
  openrouter code: measured tokens and open-weight share, if the app is listed (same thresholds as route.features)
  workload   agent (Sonnet + web): its main production AI workload, with a quote; code checks the quote is on the page
  enrich     agent: does it pay for inference, does it run open models; quote checked by code
  scale      agent: a usage figure it published itself; code checks quote, number, period and date (src_scale.check)
  score      code: route.fit_of on checked facts only. An agent fact that decides the cut waits for a person (route.gate)
  route      code: route.route_of + route.team_of, the same lane rules as every account

The three agent steps run in parallel. Each step's status, timing and note are saved the moment it changes, so the page
can poll the run and a finished run can be replayed with its real timings.

  python3 pipeline/live.py score anthropic.com     # one run in the terminal
  python3 pipeline/live.py serve                    # the page's API on 127.0.0.1:8787 (behind nginx basic auth)
"""
import hashlib
import html
import json
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import llm
import route
import src_enrich
import src_scale
import src_workload_fit
from common import DATA, RAW, SITE, load, money_url, save, scrub_money_text

RUNS = DATA / "live"
RUNS.mkdir(parents=True, exist_ok=True)
STEPS = [("receive", "Domain received"), ("lookup", "Already on the list?"), ("site", "Homepage loads"),
         ("openrouter", "OpenRouter usage (measured)"), ("workload", "Workload agent"), ("enrich", "Pays and open-models agent"),
         ("scale", "Scale agent"), ("score", "Score (code)"), ("route", "Lane (code)")]
DAILY_LIMIT, KEEP_DAYS = 25, 7
LOCK, ACTIVE = threading.Lock(), {}
now = lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z"
DOMAIN = re.compile(r"^(?=.{4,80}$)([a-z0-9-]+\.)+[a-z]{2,}$")


def norm(d):
    d = (d or "").strip().lower()
    d = re.sub(r"^[a-z]+://", "", d).split("/")[0].split("?")[0].split("#")[0]
    return d.removeprefix("www.")


class Stop(Exception):
    pass


class _Redirect308(urllib.request.HTTPRedirectHandler):
    def http_error_308(self, req, fp, code, msg, headers):  # Python 3.9's urllib doesn't follow 308 (suno.ai -> suno.com)
        return self.http_error_302(req, fp, 302, msg, headers)


_OPENER = urllib.request.build_opener(_Redirect308())


def homepage(dom, deadline=25):
    """The homepage and where it really lives: one overall deadline (a slow site can't hold a run slot) and a 2 MB cap."""
    for url in (f"https://{dom}", f"https://www.{dom}"):
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 Chrome/130 Safari/537.36"})
            with _OPENER.open(req, timeout=10) as r:
                final, chunks = r.geturl(), []
                while sum(map(len, chunks)) < 2_000_000 and time.time() - t0 < deadline:
                    c = r.read(65536)
                    if not c:
                        break
                    chunks.append(c)
                body = b"".join(chunks).decode("utf-8", "replace")
                if body.strip():
                    return body, norm(final)
        except Exception:
            continue
    return None, None


def big(x):
    return next((f"{x / d:,.3g}{u}" for d, u in ((1e12, "T"), (1e9, "B"), (1e6, "M")) if x >= d), f"{x:,.0f}")


def find_existing(d):
    """A company already handled: Fireworks itself, a customer, a reviewed non-buyer, or a row on the list (accounts first)."""
    if d in ("fireworks.ai", "fireworks.com") or d.endswith(".fireworks.ai"):
        return "Fireworks itself: never a lead", None
    cust = {c["domain"] for c in load("customers.json")["customers"] if c.get("domain")}
    if d in cust:
        return "A current Fireworks customer: goes to the account team, not the lead list", None
    nb = route.NOT_BUYERS.get(d)
    if nb:
        return f"Reviewed earlier: {nb.get('kind', 'not a buyer')}", None
    rows = [r for r in (load(SITE / "scores_list.json", {}) or {}).get("rows", []) if r.get("domain") == d]
    row = next((r for r in rows if r.get("kind") == "account"), None)
    if row:
        return f"Already scored: {row['name']}, score {row['score']}", row["id"]
    return None, None


def agent_failed(key):
    """llm.ask returns None both for 'found nothing' and for a failed call. The call log tells them apart, so a failed
    agent shows as Failed on the page instead of passing for an empty answer."""
    try:
        lines = (RAW / "llm_calls.jsonl").read_text().splitlines()[-200:]
    except OSError:
        return False
    last = next((json.loads(x) for x in reversed(lines) if f'"key": "{key}"' in x), None)
    return bool(last and not last.get("ok"))


READY = {"at": 0, "ok": False, "why": ""}


def agents_ready():
    """Last heartbeat result; never blocks a request (a slow API made the inline probe hold chats for 90s+).
    Before the first heartbeat lands, assume ready: a real failure still surfaces as a failed step."""
    if not READY["at"]:
        return True, ""
    return READY["ok"], READY["why"]


def heartbeat():
    """One cheap Sonnet call every 10 minutes, in the background: is the CLI on this host installed and logged in?"""
    while True:
        probe()
        time.sleep(600)


def probe():
    import subprocess
    try:
        p = subprocess.run([llm.CLAUDE, "-p", "Reply with ok", "--model", "sonnet", "--output-format", "json"],
                           capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
        out = json.loads(p.stdout or "{}")
        ok, why = not out.get("is_error") and bool(out.get("result")), out.get("result") or p.stderr[:120]
    except Exception as e:
        ok, why = False, f"{type(e).__name__}"
    READY.update(at=time.time(), ok=ok, why="" if ok else str(why)[:120])
    if not ok:
        print(f"[live] agents not ready: {READY['why']}", flush=True)  # lands in ~/Library/Logs/signaldesk-live.log
    return ok, READY["why"]


# ---------------------------------------------------------------- one run, saved as it goes
def new_run(dom):
    rid = hashlib.sha1(f"{dom}@{time.time()}".encode()).hexdigest()[:10]
    run = {"id": rid, "domain": dom, "created": now(), "status": "running",
           "steps": [{"name": n, "label": l, "status": "pending"} for n, l in STEPS], "result": None}
    save(RUNS / f"{rid}.json", run)
    return run


def _s(run, name):
    return next(s for s in run["steps"] if s["name"] == name)


def mark(run, name, status, note="", **kw):
    with LOCK:
        s = _s(run, name)
        if status == "running":
            s["started"] = now()
        else:
            s["finished"] = now()
        if kw.get("url") and money_url(kw["url"]):
            kw["url"] = None  # a funding or valuation page is never a source link
        s.update(status=status, note=scrub_money_text(note or ""), **kw)  # agent quotes never show a prospect's money
        save(RUNS / f"{run['id']}.json", run)


def step(run, name, fn):
    mark(run, name, "running")
    try:
        out = fn()
    except Stop as e:
        mark(run, name, "stopped", str(e))
        raise
    except Exception as e:
        mark(run, name, "failed", f"{type(e).__name__}: {str(e)[:160]}")
        raise
    note, extra = out if isinstance(out, tuple) else (out, {})
    mark(run, name, "done", note, **extra)


def execute(run):
    dom, ctx = run["domain"], {}
    try:
        W = load("fireworks_workloads.json")["workloads"]
        cfg = load("scoring.json")["fit"]["scale"]
        step(run, "receive", lambda: f"{dom}")

        def lookup():
            why, rid = find_existing(dom)
            if why:
                run["existing"] = rid
                raise Stop(why)
            return "New company"
        step(run, "lookup", lookup)

        def site():
            body, final = homepage(dom)
            if not body:
                raise Stop("Homepage didn't load: can't verify anything about it")
            if final and final != dom:  # letta.ai -> letta.com: the company it lands on is the one we check
                why, rid = find_existing(final)
                if why:
                    run["existing"] = rid
                    raise Stop(f"{dom} redirects to {final}. {why}")
            ctx["final"] = final or dom
            t = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
            m = re.search(r'<meta[^>]+(?:name|property)=["\'](?:og:)?description["\'][^>]+content=["\']([^"\']+)', body, re.I)
            title = re.sub(r"\s+", " ", (t.group(1) if t else "")).strip()
            # the company name: og:site_name, else the title segment that matches the domain, else the domain itself
            sn = re.search(r'<meta[^>]+property=["\']og:site_name["\'][^>]+content=["\']([^"\']+)', body, re.I)
            segs = [x.strip() for x in re.split(r"\s*[|–—:·]\s+|\s+-\s+", html.unescape(title)) if x.strip()]
            stem = re.sub(r"[^a-z0-9]", "", dom.split(".")[0])
            hit = next((x for x in segs if stem and stem in re.sub(r"[^a-z0-9]", "", x.lower())), None)
            name = html.unescape(sn.group(1)).strip() if sn and len(sn.group(1)) < 40 else hit or dom.split(".")[0].capitalize()
            ctx["a"] = {"name": name[:60], "domain": dom, "description": html.unescape(m.group(1) if m else title)[:240]}
            run["name"] = ctx["a"]["name"]
            return ctx["a"]["name"] + (f" (redirects to {final})" if final and final != dom else "")
        step(run, "site", site)

        def openrouter():
            apps = load(RAW / "openrouter.json", []) or []
            o = next((x for x in apps if x.get("domain") and norm(x["domain"]) in (dom, ctx["final"])), None)  # the app's own domain only, as nightly
            ctx["o"] = o or {}
            if not o:
                return "Not listed on OpenRouter"
            paid = o.get("bill_owner") == "app" and (o.get("mix_tokens") or o.get("rank_tokens"))
            tok = ((o.get("mix_tokens") or o.get("rank_tokens")) if paid else o.get("open_tokens")) or 0
            ctx["tok"], ctx["paid"] = tok, paid
            return (f"{big(tok)} tokens this month" + (" it pays for" if paid else " on open models")
                    + f", {round((o.get('open_share') or 0) * 100)}% open-weight"), {"url": o.get("source_url")}
        step(run, "openrouter", openrouter)

        a = ctx["a"]

        def workload():
            _, r = src_workload_fit.one(a, W)
            if agent_failed(f"{src_workload_fit.V}_{dom}"):
                raise RuntimeError("the agent call failed; this input stays unknown")
            ctx["wf"] = r
            w = next((x for x in W if x["id"] == r["workload"]), None)
            if r.get("workload") == "unknown":
                return "No public AI product found"
            if not r.get("checked"):  # show the claim code threw out: this is the check working
                host = urllib.parse.urlparse(r.get("url") or "").netloc.removeprefix("www.")
                return (f"Proposed “{w['name'] if w else 'an AI product'}”, but its quote isn't on {host or 'the page'}: dropped"), {"url": r.get("url"), "by": "agent", "rejected": True}
            return (f"{w['name'] if w else 'Another AI product'}: “{r['quote'][:110]}”"), {"url": r["url"], "by": "agent"}

        def enrich():
            _, r = src_enrich.one(a, ["pays_inference", "open_models"])
            if agent_failed(f"{src_enrich.V}_{dom}"):
                raise RuntimeError("the agent call failed; these inputs stay unknown")
            ctx["en"] = r
            ok = [k for k, x in r.items() if x.get("checked")]
            bad = [k for k, x in r.items() if not x.get("checked")]
            lab = {"pays_inference": "pays for inference", "open_models": "runs open models"}
            note = ("Checked: " + ", ".join(lab[k] for k in ok) if ok else "Nothing proven")
            return note + (f". Quote not on the page, dropped: {', '.join(lab[k] for k in bad)}" if bad else ""), {"by": "agent"}

        def scale():
            _, r = src_scale.one(a, cfg)
            if agent_failed(f"{src_scale.V}_{dom}"):
                raise RuntimeError("the agent call failed; scale stays unknown")
            ctx["sc"] = r
            if not r.get("found"):
                return "No published usage figure"
            if not r.get("checked"):
                return f"Proposed a figure, rejected by code: {r.get('why')}", {"url": r.get("url"), "by": "agent"}
            return f"{big(r['tokens_month'])} tokens a month from its own figure", {"url": r["url"], "by": "agent"}

        ok, _ = agents_ready()
        if not ok:
            for n in ("workload", "enrich", "scale"):
                mark(run, n, "stopped", "Research agents are offline on the server; try again later")
            run["error"] = "The research agents are offline on the server right now, so this company wasn't researched"
            raise Stop("agents offline")
        run["agents"] = True  # counts toward the daily limit
        with ThreadPoolExecutor(3) as ex:  # the three agents work at once; each step saves its own result as it lands
            fs = [ex.submit(step, run, n, f) for n, f in (("workload", workload), ("enrich", enrich), ("scale", scale))]
            for f in fs:
                try:
                    f.result()
                except Exception:
                    pass  # a failed agent leaves its input unknown; the score is still computed from what was checked

        def score():
            o, wf, en, sc = ctx["o"], ctx.get("wf") or {}, ctx.get("en") or {}, ctx.get("sc") or {}
            ft = {"ai_product": bool(o), "workload_band": 1 if o else 0, "pays_inference": bool(ctx.get("paid")),
                  "open_models": (o.get("open_share") or 0) >= .5, "scale_band": 0}
            tok = ctx.get("tok") or 0
            ft["scale_band"] = 3 if tok >= 5e11 else 2 if tok >= 1e11 else 1 if tok >= 1e10 else 0
            inputs = {k: {"state": "yes" if v else "unknown", "by": "code"} for k, v in
                      (("ai_product", ft["ai_product"]), ("pays_inference", ft["pays_inference"]), ("open_models", ft["open_models"]), ("scale", ft["scale_band"]))}
            src = {k: o.get("source_url") for k in inputs if inputs[k]["state"] == "yes"}
            ai_pre = ft["ai_product"]
            if wf.get("checked"):
                w = route.WORKLOADS.get(wf["workload"])
                band = route.BAND[w["tier"]] if w else 1
                if band > ft["workload_band"]:
                    ft.update(ai_product=True, workload_band=band)
                    inputs["ai_product"] = {"state": "yes", "by": "agent"}; src["ai_product"] = wf["url"]
            for k in ("pays_inference", "open_models"):
                if not ft[k] and (en.get(k) or {}).get("checked"):
                    ft[k] = True
                    inputs[k] = {"state": "yes", "by": "agent"}; src[k] = en[k]["url"]
            if not ft["scale_band"] and sc.get("checked"):
                t = sc["tokens_month"]
                b = 3 if t >= 5e11 else 2 if t >= 1e11 else 1 if t >= 1e10 else 0
                if b:
                    ft["scale_band"] = b
                    inputs["scale"] = {"state": "yes", "by": "agent"}; src["scale"] = sc["url"]
            acc = {"domain": dom, "inputs": inputs, "fit": route.fit_of(ft)}
            route.gate(acc, ft, ai_pre)  # a decisive agent fact scores nothing until a person approves it
            F = route.S["fit"]
            pts = {"ai_product": route.ai_points(ft), "pays_inference": F["pays_inference"]["points"] * ft["pays_inference"],
                   "open_models": F["open_models"]["points"] * ft["open_models"], "scale": F["scale"]["points"][ft["scale_band"]]}
            mx = {"ai_product": F["ai_product"]["points"][-1], "pays_inference": F["pays_inference"]["points"],
                  "open_models": F["open_models"]["points"], "scale": F["scale"]["points"][-1]}
            names = {"ai_product": "Runs a workload Fireworks wins", "pays_inference": "Pays for inference", "open_models": "Runs open models", "scale": "Workload scale"}
            ctx["fit"] = acc["fit"]
            run["result"] = {"name": a["name"], "domain": dom, "fit": acc["fit"], "cut": route.S["fit_cut"],
                             "parts": [{"key": k, "name": names[k], "state": x["state"], "by": x.get("by"), "points": pts[k] if x["state"] in ("yes", "pending") else 0,
                                        "max": mx[k], "would_add": x.get("would_add"), "url": src.get(k)} for k, x in inputs.items()]}
            pend = [p for p in run["result"]["parts"] if p["state"] == "pending"]
            return f"Fit {acc['fit']} of 100" + (f"; {len(pend)} agent fact{'s wait' if len(pend) > 1 else ' waits'} for a person (+{sum(p['would_add'] for p in pend)})" if pend else "")
        step(run, "score", score)

        def lane():
            rt = route.route_of(ctx["fit"], 0, 0)
            team = route.team_of({"kind": "account", "route": rt}, {"domain": dom, "fit": ctx["fit"], "segment": "AI-native", "plays": {"workload_match": [1]} if (ctx.get("wf") or {}).get("checked") else {}})
            labels = {l["id"]: l["label"] for l in route.S.get("capacity", {}).get("lanes", [])}
            lab = labels.get(team) or {"marketing": "Marketing nurture", "self_serve": "Self-serve"}.get(team, team)
            run["result"]["lane"] = lab
            return lab
        step(run, "route", lane)
        run["status"] = "done"
    except Stop:
        run["status"] = "stopped"
    except Exception as e:
        run["status"] = "failed"
        run["error"] = f"{type(e).__name__}: {str(e)[:200]}"
    run["finished"] = now()
    with LOCK:
        save(RUNS / f"{run['id']}.json", run)
    return run


# ---------------------------------------------------------------- the API the page polls
def recent(n=10):
    """Finished scorings for the page's replay list (lookups that stopped early aren't worth replaying)."""
    out = []
    for f in sorted(RUNS.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        r = json.loads(f.read_text())
        if r.get("status") == "done" and r.get("result"):
            out.append({k: r.get(k) for k in ("id", "domain", "name", "status", "created", "finished")} | {"fit": r["result"].get("fit")})
        if len(out) >= n:
            break
    return out


def runs_today():
    """Runs that reached the agents today (free lookups don't count toward the limit)."""
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    n = 0
    for f in RUNS.glob("*.json"):
        r = json.loads(f.read_text())
        n += r.get("created", "").startswith(day) and bool(r.get("agents"))
    return n


def reusable(r):
    """A saved run is reused for a week only if it's settled: a clean finish, or a stop at the lookup (deterministic).
    A homepage that didn't load or an agent call that failed may work next time, so those runs are not reused."""
    st = {x["name"]: x["status"] for x in r["steps"]}
    if r["status"] == "done":
        return "failed" not in st.values()
    return r["status"] == "stopped" and st.get("lookup") == "stopped"


def start(dom):
    """One run per domain at a time; a settled run from the last week is returned instead of spending agent time again."""
    def cached():
        if dom in ACTIVE:
            return ACTIVE[dom]
        cut = time.time() - KEEP_DAYS * 86400
        for f in sorted(RUNS.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            r = json.loads(f.read_text())
            if r["domain"] == dom and f.stat().st_mtime > cut and reusable(r):
                return r["id"]
    with LOCK:
        hit = cached()
        if hit:
            return hit, None
        if len(ACTIVE) >= 2:
            return None, "Two companies are being scored right now. Try again in a few minutes."
        if runs_today() >= DAILY_LIMIT:
            return None, f"Daily limit of {DAILY_LIMIT} live runs reached."
        run = new_run(dom)
        ACTIVE[dom] = run["id"]

    def go():
        try:
            execute(run)
        finally:
            with LOCK:
                ACTIVE.pop(dom, None)
    threading.Thread(target=go, daemon=True).start()
    return run["id"], None


CHATS, CHAT_LIMIT = {}, 300


def start_chat(msgs):
    import chat
    cid = hashlib.sha1(f"{time.time()}{msgs[-1]['text']}".encode()).hexdigest()[:10]
    c = {"id": cid, "status": "running", "steps": [], "reply": None, "created": now()}
    CHATS[cid] = c

    def step(name, status, note):
        with LOCK:
            s = next((x for x in c["steps"] if x["name"] == name), None)
            if not s:
                s = {"name": name}
                c["steps"].append(s)
            s.update(status=status, note=scrub_money_text(note), **({"started": now()} if status == "running" else {"finished": now()}))

    def go():
        try:
            out = chat.turn(msgs, step, early=lambda v: c.update(early=v))
            c.update(status="done", reply=out["text"], checked=out["checked"], followups=out["followups"], visuals=out["visuals"],
                     actions=out["actions"], view=out["view"], secs=out["secs"])
        except Exception as e:
            c.update(status="failed", error=str(e)[:200])
        c["finished"] = now()
    threading.Thread(target=go, daemon=True).start()
    return cid


class H(BaseHTTPRequestHandler):
    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        p = urllib.parse.urlparse(self.path).path
        if p == "/api/runs":
            return self._json(200, {"runs": recent()})
        mc = re.match(r"^/api/chat/([a-f0-9]{10})$", p)
        if mc:
            c = CHATS.get(mc.group(1))
            return self._json(200, c) if c else self._json(404, {"error": "not found"})
        m = re.match(r"^/api/run/([a-f0-9]{10})$", p)
        if m and (RUNS / f"{m.group(1)}.json").exists():
            return self._json(200, json.loads((RUNS / f"{m.group(1)}.json").read_text()))
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/chat":
            try:
                body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 20000)) or b"{}")
                msgs = [{"role": m["role"], "text": str(m["text"])[:800]} for m in (body.get("messages") or [])[-8:]
                        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("text")]
            except (ValueError, TypeError, AttributeError):
                return self._json(400, {"error": "Send JSON like {\"messages\": [{\"role\": \"user\", \"text\": \"...\"}]}"})
            if not msgs or msgs[-1]["role"] != "user":
                return self._json(400, {"error": "Ask a question."})
            day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            if sum(1 for c in CHATS.values() if c["created"].startswith(day)) >= CHAT_LIMIT:
                return self._json(429, {"error": "Daily question limit reached."})
            return self._json(202, {"id": start_chat(msgs)})
        if path != "/api/score":
            return self._json(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 2000)) or b"{}")
            raw = body.get("domain") if isinstance(body, dict) else None
            dom = norm(raw) if isinstance(raw, str) else ""
        except (ValueError, TypeError):
            return self._json(400, {"error": "Send JSON like {\"domain\": \"example.com\"}"})
        if not DOMAIN.match(dom):
            return self._json(400, {"error": f"“{str(raw)[:60]}” isn't a domain. Try one like example.com." if raw else "Type a domain like example.com."})
        try:
            rid, err = start(dom)
        except Exception as e:  # never drop the connection: nginx would mark the API down for everyone for a few seconds
            print(f"[live] start failed: {type(e).__name__}: {e}", flush=True)
            return self._json(500, {"error": "Couldn't start the run. Try again in a moment."})
        return self._json(429 if err else 202, {"error": err} if err else {"id": rid})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        for f in RUNS.glob("*.json"):  # a restart mid-run leaves it unfinished: say so instead of spinning forever
            r = json.loads(f.read_text())
            if r.get("status") == "running":
                r.update(status="failed", error="The service restarted during this run")
                save(f, r)
        threading.Thread(target=heartbeat, daemon=True).start()
        ThreadingHTTPServer(("127.0.0.1", 8787), H).serve_forever()
    elif sys.argv[1:2] == ["score"]:
        r = execute(new_run(norm(sys.argv[2])))
        for s in r["steps"]:
            print(f"{s['status']:8} {s['label']:32} {s.get('note', '')}")
        print(json.dumps(r.get("result"), indent=1))
