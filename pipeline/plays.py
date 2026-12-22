"""Merge every source into accounts + people, score by plays.json, write site/data.json and the per-play CSV exports.

  python3 pipeline/plays.py           # re-merge and re-score from cached raw data (seconds, no network except cached gh)
"""
import csv
import re
from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import urlsplit

def _half_life():
    import json as _j
    from pathlib import Path as _P
    try:
        return _j.loads((_P(__file__).resolve().parent.parent / "config" / "scoring.json").read_text()).get("half_life_days", 30)
    except Exception:
        return 30


HALF_LIFE = _half_life()

from common import RAW, SITE, load, save

P = load("plays.json")
PL = P["plays"]
CUSTOMERS = {c["domain"]: c for c in load("customers.json")["customers"]}
PERSONAL_HOSTS = re.compile(r"vercel\.app$|netlify\.app$|replit\.(app|dev)$|lovable\.app$|pages\.dev$|web\.app$|herokuapp\.com$|onrender\.com$|fly\.dev$|streamlit\.app$|github\.io$|github\.com$|gitlab|linkedin\.com|(?:^|\.)x\.com$|twitter\.com|medium\.com|substack\.com|"
                            r"bsky|mastodon|discord|(?:^|\.)t\.me$|youtube|blogspot|wordpress\.com|notion\.site|cnblogs|tistory|"
                            r"gmail|protonmail|keybase|about\.me|linktr\.ee|huggingface\.co")
BIGCO = re.compile(r"^(google|meta|facebook|microsoft|amazon|aws|apple|nvidia|openai|anthropic|alibaba|bytedance|"
                   r"tencent|baidu|huawei|ibm|intel|amd|oracle|github|openrouter|huggingface|salesforce|cloudflare|"
                   r"vercel|langchain|llamaindex|mozilla|redhat|databricks|snowflakedb)$")
def pretty_model(mid):
    n = re.sub(r"(-\d{8}|-\d{4})$", "", mid.split("/")[-1].split(":")[0]).replace("-", " ").title()
    for a, b in (("Glm", "GLM"), ("Mimo", "MiMo"), ("Deepseek", "DeepSeek"), ("Minimax", "MiniMax"), ("Gpt", "GPT"),
                 ("Oss", "OSS"), ("Qwen", "Qwen"), ("Vl", "VL")):
        n = n.replace(a, b)
    return n


PROV_NAME = {"together": "Together", "groq": "Groq", "deepinfra": "DeepInfra", "baseten": "Baseten", "fireworks": "Fireworks"}
DOC_PATH = re.compile(r"(\.(md|mdx|rst|txt|ipynb|ya?ml|json)$|(^|/)(docs?|examples?|samples?|tests?|__tests__|cookbook|tutorials?|"
                      r"providers?|plugins?|adapters?|vendors?|integrations?|connectors?|site-packages|venv|node_modules|sdks?)/|"
                      r"[._-](test|spec)\.|test\.[a-z]+$|registry|catalog|compat|example)", re.I)
ACADEMIC = re.compile(r"univ\b|univ\.|universit|college|institute|school|academy|\.edu|\.ac\.|research group|hazyresearch|lab at|chair of", re.I)
INFRA = re.compile(r"akamai|linode|tensorfuse|gpu cloud|inference (platform|provider|cloud)|serverless gpu|compute marketplace|"
                   r"\bgpus?\b.*\bcloud\b|model hosting", re.I)
TWO_LEVEL_TLDS = {"co.uk", "com.au", "co.jp", "com.br", "co.in", "com.cn", "co.kr"}


def root(host):
    host = (host or "").lower().strip().lstrip(".")
    host = re.sub(r"^www\.", "", host)
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in TWO_LEVEL_TLDS:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else None


def host_of(url):
    if not url:
        return None
    if not re.match(r"https?://", url):
        url = "https://" + url
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def norm(name):
    n = re.sub(r"\(.*?\)", "", (name or "").lower())
    n = re.sub(r"^@", "", n.strip())
    n = re.sub(r"[^a-z0-9]", "", n)
    n = re.sub(r"(inc|llc|ltd|gmbh|corp|corporation|company|hq|labs?|ai|technologies|tech)$", "", n)
    return n or None


class Book:
    def __init__(self):
        self.acc = {}
        self.by_name = {}

    def key(self, name=None, domain=None):
        d = root(domain) if domain else None
        if d and (PERSONAL_HOSTS.search(d) or BIGCO.match(norm(d.split(".")[0]) or "")):
            return None
        n = norm(name)
        if d:
            if n and n in self.by_name and self.by_name[n] != d and self.by_name[n] in self.acc:
                # name previously seen without a domain -> adopt the domain
                old = self.by_name[n]
                if old.startswith("name:"):
                    self.acc[d] = self._merge(self.acc.pop(old), self.acc.get(d))
                    self.acc[d]["key"], self.acc[d]["domain"] = d, d  # the promoted record must carry its new identity
            self.by_name[n or d.split(".")[0]] = d
            self.by_name.setdefault(norm(d.split(".")[0]), d)
            return d
        if n and n in self.by_name:
            return self.by_name[n]
        if not n or BIGCO.match(n):
            return None
        self.by_name[n] = f"name:{n}"
        return f"name:{n}"

    @staticmethod
    def _merge(a, b):
        if not b:
            return a
        for k, v in a["plays"].items():
            b["plays"].setdefault(k, []).extend(v)
        b["people"].extend(a["people"])
        for k in ("name", "description", "openrouter"):
            b[k] = b.get(k) or a.get(k)
        return b

    def get(self, name=None, domain=None):
        k = self.key(name, domain)
        if not k:
            return None
        a = self.acc.setdefault(k, {"key": k, "name": name, "domain": None if k.startswith("name:") else k,
                                    "plays": defaultdict(list), "people": [], "description": None, "openrouter": None})
        if not a.get("name") and name:
            a["name"] = name
        return a


def person_record(p, play, evidence, company_label):
    gh = p.get("html_url") or (f"https://github.com/{p['login']}" if p.get("login") else None)
    return {"name": p.get("name") or p.get("login") or p.get("hn_user"), "handle": p.get("login") or p.get("hn_user"),
            "company": company_label, "play": play, "evidence": evidence,
            "github": gh if p.get("login") else None, "twitter": p.get("twitter"),
            "hn": f"https://news.ycombinator.com/user?id={p['hn_user']}" if p.get("hn_user") else None,
            "site": p.get("blog") or (p.get("links") or [None])[0], "bio": (p.get("bio") or p.get("about") or "")[:200],
            "location": p.get("location")}


def company_of_person(p, gh_profile):
    """Resolve a GitHub user's company field -> (label, domain)."""
    c = (p.get("company") or "").strip()
    if not c:
        return None, None
    m = re.search(r"https?://\S+", c)  # a URL first: splitting on "/" would turn https://acme.com into "https:"
    if m:
        return host_of(m.group(0)), host_of(m.group(0))
    first = re.split(r"[,/|]| and ", c)[0].strip()
    if first.startswith("@") and gh_profile:
        org = gh_profile(first[1:], "orgs") or {}
        if org.get("name") or org.get("blog"):
            return org.get("name") or first[1:], host_of(org.get("blog"))
        return first[1:], None
    m = re.search(r"https?://\S+", first)
    if m:
        return host_of(m.group(0)), host_of(m.group(0))
    return first, None


def build():
    from src_github import profile as gh_profile
    book = Book()
    people = []
    orr = load(RAW / "openrouter.json", []) or []
    gh = load(RAW / "github.json", {}) or {}
    hnp = load(RAW / "hn_people.json", []) or []
    comp = load(RAW / "competitors.json", []) or []
    leg = load(RAW / "legislation.json", {}) or {}

    # --- OpenRouter: go_direct / byok_partner
    for app in orr:
        if not app.get("domain") or not app.get("mix_tokens") and app["rank_tokens"] < (5e9 if app.get("bill_owner") == "app" else 5e10):
            continue  # v5: an app that pays its own bill is a real buyer even when its model mix isn't public
        PLATFORMS = ("lovable.dev", "bolt.new", "v0.dev", "replit.com", "glitch.com", "framer.com", "bubble.io", "webflow.com")
        if root(app["domain"]) in PLATFORMS and norm(root(app["domain"]).split(".")[0]) not in norm(app["title"]):
            continue  # an app built on Lovable/Bolt/v0 lists the builder as its URL: that traffic isn't the platform's
        a = book.get(app["title"], app["domain"])
        if not a:
            continue
        a["description"] = a["description"] or app.get("description")
        app = dict(app, models=[{k: v for k, v in m.items() if k != "usd"} for m in app.get("models", [])])
        a["openrouter"] = {k: app.get(k) for k in ("models", "open_share", "cn_share", "open_tokens",
                                                   "rank_tokens", "mix_tokens", "categories", "bill_owner", "source_url")}
        if app["bill_owner"] == "unknown" or app["bill_owner"] == "gateway" and not app["mix_tokens"]:
            continue
        play = "go_direct" if app["bill_owner"] == "app" else "byok_partner"
        def pretty(mid):
            n = re.sub(r"(-\d{8}|-\d{4})$", "", mid.split("/")[-1].split(":")[0])
            return n.replace("-", " ").title().replace("V4.1", "V4.1").replace("Glm", "GLM").replace("Mimo", "MiMo").replace("Deepseek", "DeepSeek").replace("Minimax", "MiniMax").replace("Gpt", "GPT").replace("Oss", "OSS")
        top = pretty_model(app["models"][0]["model"]) if app["models"] else None
        if app["mix_tokens"]:
            txt = f"Open models are {app['open_share']:.0%} of its OpenRouter traffic. Top model: {top}"
            if play == "byok_partner":
                txt = f"Its users run {app['open_share']:.0%} open models through OpenRouter. Top model: {top}"
        else:
            txt = f"Pays for its own OpenRouter traffic: {app['rank_tokens'] / 1e9:,.0f}B tokens this month (model mix not public)"
        if app["mix_tokens"] and app["open_share"] < 0.3 and play == "go_direct":
            # v4: mostly closed models and the app pays. Fireworks' newest wins are exactly this move (closed frontier
            # model -> an open model the customer post-trains), so it's a play, not a skip.
            play = "closed_to_open"
            txt = f"Pays for its own OpenRouter traffic, {1 - app['open_share']:.0%} on closed models. Top model: {top}"
        a["plays"][play].append({"text": txt, "url": app["source_url"], "open_tokens": app.get("open_tokens") or 0, "src": "openrouter"})

    # --- v4 Fireworks footprint: companies whose public code calls Fireworks, or whose engineers build on Fireworks' repos
    for dom, r in ((load(RAW / "fw_footprint.json", {}) or {}).get("accounts") or {}).items():
        code = [e for e in r["events"] if e["kind"] == "code"]
        if not code:
            continue  # repo engagement alone doesn't create an account; route.py adds it to accounts we already have
        a = book.get(r["name"] or dom, dom)
        if not a:
            continue
        for e in code[:3]:
            a["plays"]["upsell"].append({"text": e["text"], "url": e["url"], "src": "github_code", "date": e.get("date")})

    # --- v4 net-new by workload: recent YC companies whose own description matches a workload Fireworks wins
    for c in load(RAW / "yc.json", []) or []:
        if not c.get("checked"):
            continue  # the workload quote has to be on the YC page we fetched
        a = book.get(c["name"], c["domain"])
        if not a:
            continue
        a["description"] = a["description"] or c.get("one_liner")
        a["plays"]["workload_match"].append({"text": f"YC {c['batch']}: \u201c{c['quote'][:140]}\u201d", "url": c["url"], "src": "yc"})

    # --- Production write-ups: a case study (ZenML LLMOps Database) or the company's own engineering blog quotes it running
    # an open model. Code checked the sentence is on the linked page; an agent picked which sentence and resolved the domain.
    for f, label, src in (("zenml.json", "Production case study", "zenml"), ("engblogs.json", "Engineering blog", "engblog"),
                           ("writeups.json", "Production write-up", "writeup"),
                           ("evidently.json", "Production write-up", "evidently"),
                           ("hn_hiring.json", "Hiring post on Hacker News", "hn_hiring")):
        for r in (load(RAW / f, {}) or {}).get("rows") or []:
            a = book.get(r["name"], r["domain"])
            if not a:
                continue
            a["plays"]["workload_match"].append({"text": f"{label}: \u201c{r['quote'][:220]}\u201d", "url": r["url"], "src": src,
                                                 "date": r.get("date"), "source_url": r.get("source"), "kind": "writeup"})

    # --- Competitor customers
    for r in comp:
        a = book.get(r["customer"], r.get("customer_domain"))
        if a:
            pub = r.get("published")
            a["plays"]["displace"].append({"text": f"{r['competitor']} customer story: {(r.get('workload') or 'named customer').rstrip('.')}",
                                           "date": (pub + "-15") if pub and len(pub) == 7 else pub,
                                           "url": r["source"], "kind": "customer", "competitor": r["competitor"],
                                           "src": "competitor_site"})

    # --- GitHub code usage
    org_key = {}
    for o in gh.get("code_usage", []):
        repo_provs = defaultdict(set)
        aff = f"{o.get('name') or ''} {o.get('bio') or ''} {o.get('blog') or ''}"
        if ACADEMIC.search(aff) or INFRA.search(aff):
            continue
        o = dict(o, providers={k: [h for h in v if not DOC_PATH.search(h["path"])] for k, v in o["providers"].items()})
        for prov, hits in o["providers"].items():
            for h in hits:
                repo_provs[h["repo"]].add(prov)
        multi = {r for r, ps in repo_provs.items() if len(ps - {"self_hosted_vllm"}) >= 2}  # SDK/integration repos
        dom = host_of(o.get("blog"))
        if not dom or PERSONAL_HOSTS.search(dom):
            continue  # can't tie the org to a company
        a = book.get(o.get("name") or o["org"], dom)
        if not a:
            continue
        org_key[o["org"]] = (a["key"], multi)
        for prov, hits in o["providers"].items():
            hits = [h for h in hits if h["repo"] not in multi]
            if not hits:
                continue
            if not a["description"]:
                a["description"] = o.get("bio")
            h = hits[0]
            if prov == "fireworks":
                a["plays"]["upsell"].append({"text": f"Calls the Fireworks API in {h['repo']}", "url": h["url"],
                                             "src": "github_code"})
            elif prov == "self_hosted_vllm":
                a["plays"]["serving_pain"].append({"text": f"Self-hosts vLLM in {h['repo']}",
                                                   "url": h["url"], "kind": "code", "src": "github_code"})
            else:
                a["plays"]["displace"].append({"text": f"Calls {PROV_NAME.get(prov, prov)} in {h['repo']}", "url": h["url"],
                                               "kind": "code", "competitor": prov, "src": "github_code"})

    # --- Integration authors: the engineer who committed the file that calls the endpoint
    prov_play = {"fireworks": "upsell", "self_hosted_vllm": "serving_pain"}
    for p in gh.get("code_authors", []):
        f = next((f for f in p["files"] if f["org"] in org_key and f["repo"] not in org_key[f["org"]][1]
                  and not DOC_PATH.search(f["path"])), None)
        if not f:
            continue
        key = org_key[f["org"]][0]
        a = book.acc.get(key)
        if not a:
            continue
        play = prov_play.get(f["provider"], "displace")
        ev = {"text": f"Wrote the {'vLLM deployment' if f['provider'] == 'self_hosted_vllm' else PROV_NAME.get(f['provider'], f['provider']) + ' integration'} in {f['repo']}",
              "url": f["url"], "date": f["date"]}
        rec = person_record(p, play, ev, a["name"])
        rec["account"] = key
        rec["role_hint"] = "integration author"
        people.append(rec)
        a["people"].append(rec)

    # --- Researched people for top OpenRouter spenders (cited, LLM-found, labeled)
    for r in load(RAW / "people_research.json", []) or []:
        a = book.acc.get(r["key"])
        if not a:
            continue
        for x in r.get("people", []):
            if not x.get("name") or not x.get("source"):
                continue
            rec = {"name": x["name"], "handle": None, "company": a["name"], "play": "go_direct",
                   "evidence": {"text": f"{x.get('title') or ''}: {x.get('why') or ''}".strip(": "), "url": x["source"]},
                   "github": x.get("github"), "twitter": None, "hn": None, "site": None, "bio": x.get("title") or "",
                   "location": None, "account": a["key"], "role_hint": "researched (cited)"}
            people.append(rec)
            a["people"].append(rec)

    # --- GitHub people: serving pain + warm
    from src_github import PAIN
    for p in gh.get("serving_pain", []):
        for i in p["issues"]:
            i["pain"] = [c for c, rx in PAIN if re.search(rx, i["title"], re.I)] or ["other"]
        label, dom = company_of_person(p, gh_profile)
        iss = p["issues"][0]
        repo_name = {"vllm": "vLLM", "sglang": "SGLang", "TensorRT-LLM": "TensorRT-LLM"}.get(iss["repo"].split("/")[1], iss["repo"])
        title = re.sub(r"^\s*(\[[^\]]*\]\s*:?\s*)+", "", iss["title"]).strip()
        ev = {"text": f"Filed {'an' if repo_name == 'SGLang' else 'a'} {repo_name} issue on {iss['pain'][0]}: \u201c{title[:110]}\u201d", "url": iss["url"],
              "date": iss["created"]}
        rec = person_record(p, "serving_pain", ev, label)
        a = book.get(label, dom) if label and not ACADEMIC.search(label) else None
        rec["account"] = a["key"] if a else None
        people.append(rec)
        if a:
            a["people"].append(rec)
            a["plays"]["serving_pain"].append({**ev, "text": f"{rec['name']} {ev['text'][0].lower()}{ev['text'][1:]}", "kind": "person",
                                               "src": "github_issues"})
    for p in gh.get("fw_engaged", []):
        label, dom = company_of_person(p, gh_profile)
        e = p["engaged"][0]
        ev = {"text": f"{'Forked' if e.get('fork') else 'Starred'} Fireworks' {e['repo'].split('/')[1]} repo",
              # link to THEIR fork / THEIR star, not to Fireworks' repo
              "url": e.get("url") or f"https://github.com/{p['login']}?tab={'repositories' if e.get('fork') else 'stars'}&q={e['repo'].split('/')[1]}",
              "date": e["at"]}
        rec = person_record(p, "warm", ev, label)
        a = book.get(label, dom) if label and not ACADEMIC.search(label) else None
        rec["account"] = a["key"] if a else None
        people.append(rec)
        if a:
            a["people"].append(rec)
            a["plays"]["warm"].append({**ev, "text": f"{rec['name']} {ev['text'][0].lower()}{ev['text'][1:]}", "kind": "person", "src": "github_stars"})

    # --- HN voices (+ warm if they say they use Fireworks)
    for p in hnp:
        c = p["comments"][0]
        ev = {"text": f"“{c['text'][:220]}”", "url": c["url"], "date": c["date"]}
        play = "warm" if "fireworks" in p["mentions"] else "voices"
        link_dom = next((host_of(l) for l in p.get("links", []) if host_of(l) and not PERSONAL_HOSTS.search(host_of(l) or "")), None)
        rec = person_record(p, play, ev, root(link_dom) if link_dom else None)
        a = book.acc.get(root(link_dom)) if link_dom else None  # HN is people-level; attach only to existing accounts
        rec["account"] = a["key"] if a else None
        people.append(rec)
        if a:
            a["people"].append(rec)
            a["plays"][play].append({**ev, "kind": "person", "src": "hn"})

    # --- Regulatory exposure (amplifier on accounts we already have)
    themes = leg.get("themes", {})
    exposure = defaultdict(list)
    rp = PL["regulatory"]
    for a in book.acc.values():
        o = a.get("openrouter") or {}
        if o.get("cn_share", 0) >= rp["cn_share_threshold"] and o.get("bill_owner") == "app":
            a["plays"]["regulatory"].append({"text": f"Runs mostly Chinese-lab models ({o['cn_share']:.0%} of OpenRouter traffic). "
                                                     "Exposed to DeepSeek and foreign-adversary AI restrictions", "theme": "cn_models"})
            exposure["cn_models"].append(a["key"])
        if set(o.get("categories") or []) & set(rp["companion_categories"]) and o.get("bill_owner") == "app":
            a["plays"]["regulatory"].append({"text": "Companion / roleplay app. Covered by 2026 AI-companion chatbot laws in "
                                                     "WA, OR, TN and RI", "theme": "companion"})
            exposure["companion"].append(a["key"])

    return book, people, leg, exposure


def score(a):
    pts, reasons = 0, []
    plays = {k: v for k, v in a["plays"].items() if v}
    for k, ev in plays.items():
        cfg = PL[k]
        if k in ("go_direct", "closed_to_open"):
            t = max(e.get("open_tokens") or 0 for e in ev)
            p = max([w for lo, w in cfg["weight_bands"] if t >= lo] or [6])
        elif k == "displace":
            p = (cfg["weight_customer"] if any(e.get("kind") == "customer" for e in ev) else 0) + \
                (cfg["weight_code"] if any(e.get("kind") == "code" for e in ev) else 0)
        elif k in ("serving_pain", "warm"):
            n = len({e["text"].split(":")[0] for e in ev})
            p = min(cfg["cap"], n * cfg["weight_per_person"]) if any(e.get("kind") == "person" for e in ev) else 0
            if k == "serving_pain" and any(e.get("kind") == "code" for e in ev):
                p += 8
        else:
            p = cfg["weight"]
        pts += p
        reasons.append({"play": k, "points": p})
    core = [k for k in plays if k != "regulatory"]
    sources = sorted({e.get("src") for k in core for e in plays[k] if e.get("src")})
    a["sources"] = sources
    bonus = max(0, len(sources) - 1) * P["convergence_bonus_per_extra_play"]
    if bonus:
        reasons.append({"play": "convergence", "points": bonus})
    total = pts + bonus
    tier = next(t["tier"] for t in P["tiers"] if total >= t["min"])
    return total, tier, reasons, core


def export_csvs(accounts, people):
    out = SITE / "exports"
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    for pid, cfg in PL.items():
        rows = [a for a in accounts if pid in a["plays"]]
        if not rows:
            continue
        f = out / f"accounts_{pid}.csv"
        with f.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["Company name", "Company domain name", "fw_tier", "fw_score", "fw_play", "fw_play_owner",
                        "fw_next_action", "fw_evidence", "fw_evidence_url", "fw_existing_customer"])
            for a in rows:
                e = a["plays"][pid][0]
                w.writerow([a["name"], a["domain"] or "", a["tier"], a["score"], cfg["name"], cfg["owner"], cfg["action"],
                            e["text"][:300], e.get("url") or "", "yes" if a["existing_customer"] else "no"])
        files[pid] = f"exports/{f.name}"
    f = out / "contacts_all.csv"
    with f.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["First Name", "Last Name", "Company name", "fw_play", "fw_evidence", "fw_evidence_url",
                    "GitHub", "Twitter/X", "HN", "Website", "City"])
        for p in people:
            parts = (p["name"] or "").split(" ", 1)
            w.writerow([parts[0], parts[1] if len(parts) > 1 else "", p["company"] or "", PL[p["play"]]["name"],
                        p["evidence"]["text"][:300], p["evidence"]["url"], p["github"] or "",
                        f"https://x.com/{p['twitter']}" if p.get("twitter") else "", p["hn"] or "", p["site"] or "",
                        p.get("location") or ""])
    files["contacts"] = f"exports/{f.name}"
    return files


def hook(a, play):
    """Fill the play's message template with this account's real numbers. Return None rather than invent anything."""
    cfg, ev, o = PL[play], a["plays"].get(play, []), a.get("openrouter") or {}
    vals = {"name": a["name"]}
    if o.get("models"):
        top = pretty_model(o["models"][0]["model"])
        vals.update(open_share=f"{o['open_share']:.0%}", top_model=top, cn_share=f"{o.get('cn_share', 0):.0%}")
    tok = o.get("open_tokens")
    if tok:
        vals["tokens"] = f"{tok / 1e12:.1f}T" if tok >= 1e12 else f"{tok / 1e9:,.0f}B"
    comp = next((e for e in ev if e.get("kind") == "customer"), None)
    if comp:
        vals["competitor"] = comp["competitor"]
        vals["workload"] = re.sub(r"^[^:]+:\s*", "", comp["text"]).split("(")[0].split(",")[0].strip()[:60].lower()
    code = next((e for e in ev if e.get("kind") == "code" and e.get("competitor")), None)
    if code and "competitor" not in vals:
        vals["competitor"] = PROV_NAME.get(code["competitor"], code["competitor"].title())
        vals["workload"] = "inference"
    person = next((e for e in ev if e.get("kind") == "person"), None)
    if person:
        m = re.search(r"filed an? (vLLM|SGLang|TensorRT-LLM) issue on ([^:]+):", person["text"], re.I)
        if m:
            vals.update(repo=m.group(1), pain=m.group(2))
        m = re.search(r"(?:forked|starred) Fireworks' (\S+) repo", person["text"], re.I)
        if m:
            vals["repo"] = m.group(1)
    if play == "voices" and ev:
        vals["topic"] = "inference providers"
    if play == "displace" and not comp and code:
        m = re.search(r" in (\S+)$", code["text"])
        return (f"Your {m.group(1) if m else 'code'} calls {vals['competitor']}'s API. Here's a side-by-side on the same model "
                f"and a one-line endpoint swap to Fireworks.")
    try:
        return cfg["message"].format(**vals)
    except KeyError:
        return None


def content_engine(gh):
    issues = gh.get("all_issues", [])
    if not issues:
        return {}
    today = datetime.now(timezone.utc).date()
    def age(i):
        try:
            return (today - datetime.strptime(i["created"], "%Y-%m-%d").date()).days
        except ValueError:
            return 999
    clusters = defaultdict(list)
    for i in issues:
        for p in i["pain"]:
            if p != "other":
                clusters[p].append(i)
    out = []
    for pain, items in clusters.items():
        recent = sum(1 for i in items if age(i) <= 30)
        models = defaultdict(int)
        for i in items:
            for m in i["models"]:
                models[m] += 1
        top = sorted(items, key=lambda i: -(i["comments"] + 2 * i["reactions"]))[:4]
        out.append({"pain": pain, "count": len(items), "last30": recent,
                    "models": sorted(models.items(), key=lambda x: -x[1])[:5],
                    "repos": sorted({i["repo"].split("/")[1] for i in items}),
                    "examples": [{"title": i["title"], "url": i["url"], "date": i["created"],
                                  "engagement": i["comments"] + i["reactions"]} for i in top]})
    out.sort(key=lambda c: -c["count"])
    matrix = defaultdict(lambda: defaultdict(int))
    for i in issues:
        for m in i["models"] or []:
            for p in i["pain"]:
                if p != "other":
                    matrix[m][p] += 1
    dates = sorted(i["created"] for i in issues)
    return {"clusters": out, "total": len(issues), "matrix": {m: dict(v) for m, v in matrix.items()},
            "from": dates[0], "to": dates[-1]}


def model_demand(orr):
    agg = defaultdict(lambda: {"tokens": 0, "apps": 0, "open_weight": None, "cn_lab": False})
    for app in orr:
        if app.get("bill_owner") == "unknown":
            continue
        for m in app.get("models", []):
            k = re.sub(r"(-\d{8}|-\d{4})$", "", re.sub(r":.*$", "", m["model"]))
            r = agg[k]
            r["tokens"] += m["tokens"]
            r["apps"] += 1
            r["open_weight"], r["cn_lab"] = m["open_weight"], m["cn_lab"]
    rows = [{"model": k, **v} for k, v in agg.items()]
    rows.sort(key=lambda r: -r["tokens"])
    tot = sum(r["tokens"] for r in rows) or 1
    open_tok = sum(r["tokens"] for r in rows if r["open_weight"])
    return {"top": rows[:20], "open_share": round(open_tok / tot, 3),
            "cn_share_of_open": round(sum(r["tokens"] for r in rows if r["open_weight"] and r["cn_lab"]) / max(open_tok, 1), 3)}


def linkedin_audience(accounts, pid):
    out = SITE / "exports"
    f = out / f"linkedin_audience_{pid}.csv"
    with f.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["companyname", "companywebsite", "companyemaildomain"])
        for a in accounts:
            if pid in a["plays"] and a["domain"] and not a["existing_customer"]:
                w.writerow([a["name"], f"https://{a['domain']}", a["domain"]])
    return f"exports/{f.name}"


def main():
    book, people, leg, exposure = build()
    accounts = []
    for a in book.acc.values():
        if not any(a["plays"].values()):
            continue
        a["plays"] = {k: v for k, v in a["plays"].items() if v}
        a["score"], a["tier"], a["reasons"], a["core_plays"] = score(a)
        a["existing_customer"] = bool(a["domain"] and a["domain"] in CUSTOMERS)
        if not a["name"]:
            a["name"] = a["domain"] or a["key"].replace("name:", "")
        seen, ppl = set(), []
        for p in a["people"]:
            pk = p["handle"] or p["name"]
            if pk not in seen:
                seen.add(pk)
                ppl.append(p)
        a["people"] = ppl
        accounts.append(a)
    accounts.sort(key=lambda a: (-a["score"], a["name"].lower()))
    for a in accounts:
        core = [r for r in a["reasons"] if r["play"] in PL and r["play"] != "regulatory"]
        a["primary_play"] = max(core, key=lambda r: r["points"])["play"] if core else next(iter(a["plays"]))
        a["hooks"] = {k: h for k in a["plays"] for h in [hook(a, k)] if h}
    theme_date = {}
    for r in leg.get("bills", []) + leg.get("federal_register", []):
        d0 = str(r.get("date") or "")
        if len(d0) == 7:
            d0 += "-15"
        if len(d0) >= 10 and d0[:10] > theme_date.get(r.get("theme"), ""):
            theme_date[r.get("theme")] = d0[:10]
    for a in accounts:
        for e in a["plays"].get("regulatory", []):
            e["date"] = theme_date.get(e.get("theme"))
    # --- dates + flat signal feed
    gh_raw0 = load(RAW / "github.json", {}) or {}
    file_dates = {}
    for p in gh_raw0.get("code_authors", []):
        for f in p["files"]:
            if f.get("date"):
                file_dates[f["url"]] = max(file_dates.get(f["url"], ""), f["date"])
    run_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    signals = []
    for a in accounts:
        for play, evs in a["plays"].items():
            for e in evs:
                if not e.get("date"):
                    if e.get("src") == "openrouter":
                        e["date"] = run_date
                    elif e.get("src") == "github_code":
                        e["date"] = file_dates.get(e.get("url"))
                    elif e.get("src") == "competitor_site":
                        m = re.search(r"\((\d{4}-\d{2})\)", e["text"])
                        e["date"] = m.group(1) if m else None
                signals.append({"date": e.get("date"), "account": a["key"], "name": a["name"], "play": play,
                                "src": e.get("src") or ("regulation" if play == "regulatory" else None),
                                "text": e["text"], "url": e.get("url"), "tier": a["tier"]})
        dated = [e["date"] for v in a["plays"].values() for e in v if e.get("date")]
        a["last_signal"] = max(dated) if dated else None
    # --- signal ids, fit / intent scores (Pocus-style), playbook membership by criteria
    import math
    SIG = P["signals"]
    def sig_id(play, e):
        src, kind = e.get("src"), e.get("kind")
        if play == "go_direct":
            return "or_open_heavy" if "Open models are" in e["text"] else None
        if play == "byok_partner":
            return "or_byok_volume"
        if play == "displace":
            return "comp_customer" if kind == "customer" else "comp_code"
        if play == "upsell":
            return "fw_code"
        if play == "serving_pain":
            return "vllm_selfhost" if kind == "code" else "serving_issue"
        if play == "warm":
            return "hn_fireworks_user" if src == "hn" else "fw_repo_engaged"
        if play == "voices":
            return "hn_operator"
        if play == "workload_match" and kind == "writeup":
            return "open_writeup"
        if play == "regulatory":
            return "rule_cn_exposed" if e.get("theme") == "cn_models" else "rule_companion_exposed"
    for a in accounts:
        fired = {}
        for play, evs in a["plays"].items():
            for e in evs:
                sid = sig_id(play, e)
                if sid:
                    e["signal"] = sid
                    fired.setdefault(sid, []).append(e.get("date"))
        o = a.get("openrouter") or {}
        if o.get("bill_owner") == "app":
            fired.setdefault("app_pays_bill", []).append(run_date)
        a["fired"] = {k: sorted([d for d in v if d], reverse=True)[:1] or [None] for k, v in fired.items()}
        # Fit: does this look like an inference buyer?
        fit = 0
        if {"app_pays_bill", "comp_customer", "comp_code", "fw_code"} & set(fired): fit += 40
        if {"or_open_heavy", "vllm_selfhost", "or_byok_volume", "comp_customer", "comp_code", "open_writeup"} & set(fired) or o.get("open_share", 0) >= .5: fit += 25
        if any(p.get("play") in ("serving_pain", "displace", "upsell") for p in a["people"]): fit += 20
        if a["domain"]: fit += 10
        if a["existing_customer"]: fit = max(fit, 60)
        a["fit"] = min(100, fit)
        # Intent: signal weights with the half-life from config/scoring.json
        it = 0.0
        for sid, ds in fired.items():
            w = SIG.get(sid, {}).get("weight", 0)
            days = max(0, (datetime.now(timezone.utc).date() - datetime.strptime(ds[0][:10] if ds[0] and len(ds[0]) >= 10 else (ds[0] + "-15" if ds[0] else "2026-01-01"), "%Y-%m-%d").date()).days) if ds[0] else 120
            it += w * (0.5 ** (days / HALF_LIFE))
        a["intent"] = min(100, round(it * 2.0))
        a["priority"] = round(0.45 * a["fit"] + 0.55 * a["intent"])
        a["tier"] = "A" if a["priority"] >= 60 else "B" if a["priority"] >= 40 else "C"
        a["new_signals_7d"] = sum(1 for v in a["plays"].values() for e in v if e.get("date") and len(e["date"]) >= 10 and
                                  (datetime.now(timezone.utc).date() - datetime.strptime(e["date"][:10], "%Y-%m-%d").date()).days <= 7)
    accounts.sort(key=lambda a: (-a["priority"], -a["score"]))
    for sg in signals:
        pass
    signals = [dict(s, signal=next((e.get("signal") for e in D_ACC[s["account"]]["plays"][s["play"]] if e["text"] == s["text"]), None))
               for s in signals for D_ACC in [{a["key"]: a for a in accounts}]] if signals else signals
    signals.sort(key=lambda x: x["date"] or "", reverse=True)
    sig_stats = {}
    for sid, cfg in P["signals"].items():
        accs = [a for a in accounts if sid in a["fired"]]
        dates = [a["fired"][sid][0] for a in accs if a["fired"][sid][0]]
        sig_stats[sid] = {"accounts": len(accs), "last": max(dates) if dates else None,
                          "new_7d": sum(1 for d in dates if len(d) >= 10 and (datetime.now(timezone.utc).date() - datetime.strptime(d, "%Y-%m-%d").date()).days <= 7)}
    files = export_csvs(accounts, people)
    audiences = {k: linkedin_audience(accounts, k) for k in PL if any(k in a["plays"] for a in accounts)}
    gh_raw = load(RAW / "github.json", {}) or {}
    insights = {"content": content_engine(gh_raw), "models": model_demand(load(RAW / "openrouter.json", []) or [])}
    rows = sorted(leg.get("bills", []) + [dict(d, jurisdiction="US federal", status=d["type"].lower(), summary=d["abstract"][:220], source=d["url"])
                                          for d in leg.get("federal_register", [])],
                  key=lambda r: str(r.get("date") or ""), reverse=True)
    meta = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "version": P["_version"],
        "thesis": P["_thesis"],
        "counts": {
            "accounts": len(accounts), "multi_play": sum(1 for a in accounts if len(a["sources"]) >= 2),
            "people": len(people), "people_linked": sum(1 for p in people if p.get("account")),
            "tiers": {t: sum(1 for a in accounts if a["tier"] == t) for t in "ABC"},
            "per_play": {k: sum(1 for a in accounts if k in a["plays"]) for k in PL},
            "people_per_play": {k: sum(1 for p in people if p["play"] == k) for k in PL},
            "openrouter_apps": len(load(RAW / "openrouter.json", []) or []),
            "legislation": len(rows),
        },
        "exports": files, "audiences": audiences,
    }
    save(SITE / "data.json", {"meta": meta, "plays": PL, "accounts": accounts, "people": people, "insights": insights,
                              "signals": signals, "signal_defs": P["signals"], "signal_stats": sig_stats, "goals": P["goals"],
                              "legislation": {"themes": leg.get("themes", {}), "items": rows,
                                              "exposure": {k: v for k, v in exposure.items()}}})
    c = meta["counts"]
    print(f"[plays] {c['accounts']} accounts (A:{c['tiers']['A']} B:{c['tiers']['B']} C:{c['tiers']['C']}), "
          f"{c['multi_play']} in 2+ plays, {c['people']} people ({c['people_linked']} linked to an account)")
    print("        per play:", c["per_play"])
    return accounts


if __name__ == "__main__":
    for a in main()[:30]:
        print(f"{a['tier']} {a['score']:3} {a['name'][:30]:30} {str(a['domain'])[:24]:24} {a['core_plays']} "
              f"{'CUSTOMER' if a['existing_customer'] else ''} src={a['sources']} people={len(a['people'])}")
