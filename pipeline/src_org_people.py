"""Who builds the product: for accounts with no checked contact, the people on the company's own GitHub org.
Public org members and the top contributors to its most recently pushed repos are the engineers (often the founders) who
ship the product. Code decides: the person's own GitHub profile ties them to the company (src_fw_commits.tie == "team":
the employer field, bio or website names the company), bots skipped, Fireworks staff skipped, at least 3 commits unless
they are a public member, and recent: a repo pushed since 2025-11.
Output: data/raw/org_people.json keyed by account key: [{login, name, profile, company, bio, org, repo, n, member}].
"""
import re
import sys

from common import RAW, SITE, load, save
from src_fw_commits import orgs_of, tie
from src_github import gh

BOT = re.compile(r"bot\b|\[bot\]|robo|overlord|automation|\bci\b|actions|dependabot|renovate", re.I)
BOTNAME = re.compile(r"bot\b|robo|overlord|\bagent$|copilot|claude|devin", re.I)


def one(a):
    people = {}
    for org in orgs_of(a):
        members = {m["login"] for m in (gh(f"orgs/{org}/public_members", {"per_page": 100}, cache="168h") or []) if isinstance(m, dict)}
        rs = gh(f"orgs/{org}/repos", {"per_page": 100, "sort": "pushed"}, cache="168h") or []
        rs = [r for r in rs if isinstance(r, dict) and not r.get("fork") and not r.get("archived") and (r.get("pushed_at") or "") >= "2025-11"][:5]
        cand = {m: {"n": 0, "repo": None} for m in members}
        for r in rs:
            for c in (gh(f"repos/{r['full_name']}/contributors", {"per_page": 10}, cache="168h") or [])[:10]:
                if not isinstance(c, dict) or c.get("type") != "User" or BOT.search(c["login"]):
                    continue
                x = cand.setdefault(c["login"], {"n": 0, "repo": None})
                if c.get("contributions", 0) > x["n"]:
                    x.update(n=c["contributions"], repo=r["full_name"])
        for login, x in cand.items():
            if login in people or (x["n"] < 3 and login not in members):
                continue
            kind, p = tie(login, org, a, max(x["n"], 1))
            own = f"{p.get('company') or ''} {p.get('bio') or ''} {p.get('blog') or ''}".lower()
            stems = {org.lower(), (a.get("domain") or "~").lower(), re.sub(r"\W", "", a["name"].split()[0].lower())}
            if kind != "team" or BOTNAME.search(p.get("name") or "") or not (login in members or any(len(x) >= 4 and x in own for x in stems)):
                continue  # a public member, or their own profile names the company: a mirror of someone else's repo lists the upstream authors
            people[login] = {"login": login, "name": p.get("name") or login, "profile": p.get("html_url") or f"https://github.com/{login}",
                             "company": p.get("company"), "bio": p.get("bio"), "org": org, "repo": x["repo"], "n": x["n"], "member": login in members}
    return sorted(people.values(), key=lambda p: (-p["n"], not p["member"]))[:3]


def run(keys):
    app = load(SITE / "app.json")
    entry = load(RAW / "entry.json", {}) or {}
    big = lambda a: (entry.get(a["key"]) or {}).get("stage") in ("200-2000", "enterprise") or ((entry.get(a["key"]) or {}).get("team_size") or 0) > 200  # one open-source contributor at a big company doesn't pick inference
    acc = [a for a in app["accounts"] if a["key"] in keys and not big(a)]
    out = {}
    for a in acc:
        r = one(a)
        if r:
            out[a["key"]] = r
            print(f"  {a['name']}: " + ", ".join(f"{p['name']} ({p['n']} in {p['repo']})" for p in r), flush=True)
    save(RAW / "org_people.json", out)
    print(f"[org-people] {len(acc)} accounts; {sum(1 for a in acc if out.get(a['key']))} with engineers on the company's own GitHub")


if __name__ == "__main__":
    run(set(open(sys.argv[1]).read().split()))
