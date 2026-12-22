"""Fireworks in an account's own git history: the engineers who wired Fireworks into the product, and whether a later
commit moved that work to another provider. This is the warmest public entry there is: the person who wrote
"feat: add fireworks provider" has already evaluated Fireworks, and if a later commit switched the default to a
competitor, they know why it lost.

For each top account with a GitHub organization (from links already on the account), GitHub commit search finds
commits whose message names Fireworks, then commits after the last of those that name a competitor with a switch verb.
Code decides everything: the commit exists, its message says so, bots are skipped, Fireworks staff are skipped (profile
company or public fw-ai membership), and the author is tied to the company by public org membership, their profile's
company or website, or at least 3 commits in the org. Others are listed as outside contributors.
Output: data/raw/fw_commits.json keyed by account key.
"""
import json
import re
import sys

from common import RAW, SITE, load, save
from src_github import gh, profile

# search term -> how the provider must appear in the message (plain "together" and "modal" are ordinary words)
COMPETITORS = {"baseten": r"baseten", "together": r"together ?ai|togetherai|together (provider|inference|api)", "groq": r"\bgroq\b",
               "cerebras": r"cerebras", "deepinfra": r"deepinfra", "sambanova": r"sambanova", "modal": r"modal (labs|inference|serverless|llm)",
               "novita": r"novita"}
SWITCH = re.compile(r"switch|replac|migrat|\bmove|primary|instead of|swap", re.I)  # "remove X" leaves X; it isn't a move to X
FW_STAFF = re.compile(r"fireworks|fw-ai|fw_ai", re.I)


def orgs_of(a):
    s = json.dumps(a)
    found = re.findall(r"github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})(?=[/\"?#])", s)
    if a.get("domain"):  # the org whose profile website is the company's domain
        found += [u["login"] for u in (gh("search/users", {"q": f"{a['domain']} in:blog type:org", "per_page": 3}, cache="168h") or {}).get("items") or []]
    out = []
    for o in dict.fromkeys(found):
        if o.lower() in ("orgs", "users", "search", "features", "topics", "sponsors", "fw-ai", "fw-ai-external"):
            continue
        p = profile(o)
        dom = (a.get("domain") or "~").lower()
        if p.get("type") == "Organization" and (dom in (p.get("blog") or "").lower() or a["name"].lower().split()[0] in (p.get("name") or o).lower()):
            out.append(o)
    return out[:3]


def commits(q):
    r = gh("search/commits", {"q": q, "per_page": 100, "sort": "committer-date"}, cache="72h") or {}
    out = []
    for c in r.get("items") or []:
        login = (c.get("author") or {}).get("login")
        if not login or login.endswith("[bot]"):
            continue
        out.append({"login": login, "date": c["commit"]["committer"]["date"][:10], "msg": c["commit"]["message"].split("\n")[0][:140],
                    "repo": c["repository"]["full_name"], "url": c["html_url"]})
    return out


def tie(login, org, a, n_in_org):
    p = profile(login)
    if FW_STAFF.search(f"{login} {p.get('company') or ''} {p.get('bio') or ''}") or _member("fw-ai", login):
        return "fireworks", p
    dom = (a.get("domain") or "").split(".")[0].lower()
    names = lambda t: org.lower() in t or (len(dom) >= 3 and dom in t) or a["name"].lower().split()[0] in t
    co = (p.get("company") or "").lower()
    if co.strip() and not names(co):  # their own profile names another employer: they wrote it, then moved on
        return "left", p
    if _member(org, login) or names(f"{co} {p.get('blog') or ''} {(p.get('bio') or '').lower()}"):
        return "team", p
    return ("team" if n_in_org >= 3 else "outside"), p


def _member(org, login):
    import subprocess
    r = subprocess.run(["gh", "api", f"orgs/{org}/members/{login}", "--silent"], capture_output=True, text=True)
    return r.returncode == 0


def one(a):
    rec = {"orgs": [], "fireworks": [], "moved": []}
    for org in orgs_of(a):
        fw = [c for c in commits(f"fireworks org:{org}") if re.search(r"fireworks", c["msg"], re.I)]
        if not fw:
            continue
        rec["orgs"].append(org)
        last = max(c["date"] for c in fw)
        counts = {l: (gh("search/commits", {"q": f"org:{org} author:{l}", "per_page": 1}, cache="168h") or {}).get("total_count", 0)
                  for l in {c["login"] for c in fw}}
        for c in fw:
            kind, p = tie(c["login"], org, a, counts.get(c["login"], 0))
            if kind == "fireworks":
                continue
            rec["fireworks"].append(c | {"tie": kind, "name": p.get("name") or c["login"], "profile": p.get("html_url"), "company": p.get("company")})
        for comp, rx in COMPETITORS.items():
            for c in commits(f"{comp} org:{org}"):
                if c["date"] >= last and re.search(rx, c["msg"], re.I) and SWITCH.search(c["msg"]):
                    rec["moved"].append(c | {"to": comp})
    return a["key"], rec


def run(n=60):
    app = load(SITE / "app.json")
    acc = sorted([a for a in app["accounts"] if a.get("priority") is not None], key=lambda a: -a["priority"])[:n]
    out = {}
    for a in acc:
        k, r = one(a)
        if r["fireworks"] or r["moved"]:
            out[k] = r
    save(RAW / "fw_commits.json", out)
    print(f"[fw-commits] {n} accounts; {len(out)} have Fireworks in their git history; "
          f"{sum(1 for r in out.values() if r['moved'])} later moved work to another provider")


if __name__ == "__main__":
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 60)
