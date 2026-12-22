"""Verifier: nothing reaches a rep as "unverified". For every way-in path code flagged as unsure (old paper as the only proof,
a hedge in the agent's own words, a press mention), Sonnet + web checks two things:
  1. the person holds this role at this company NOW, on a page dated or clearly current (team page, company blog, their own site)
  2. the cited artifact exists and is theirs
Pass -> the path keeps its artifact and gains the role source. Fail -> route.py drops the path.
Output: data/raw/verify.json keyed by "<account>|<name>".
"""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, SITE, load, save

V = "verify_v2"
ASK = """Verify this contact before a Fireworks AI rep uses it. Open real pages; don't rely on memory.

Company: {company} ({domain})
Person: {name}, {title}
Claimed path: {detail}
Claimed source: {url}

Check:
1. Does {name} work at {company} NOW in this role? Find a current page: the company's team/about page, a recent company
   blog post or announcement (last 12 months), or the person's own site/profile that says so. Old papers, old commits and
   old talks don't count. Search for news of them leaving or joining another company (e.g. "{name} joins").
2. Does the claimed source exist and is it about this person?

Return ONE JSON object:
{{"current_role": true | false, "role_title": "title as the page states it" | null, "role_url": "URL" | null,
 "role_as_of": "YYYY-MM or 'current page'" | null,
 "artifact_ok": true | false,
 "detail": "what this person did that makes them the right contact, at most 18 words, no commentary about their buying power" | null,
 "now_at": "company they work at now if it isn't {company}" | null, "now_at_url": "URL saying so" | null,
 "why_not": "if either check fails, one short reason" | null}}
Never guess. If you can't find a current page, current_role is false."""


DIRECTORY = r"/authors?/|/speakers?/|/person/|/people/[^/]+/?$|signalhire|theorg\.com|rocketreach|crunchbase|zoominfo|apollo\.io|contactout"
DATED = """
The role page must be dated within the last 6 months (a post they wrote or are named in, a release, a talk this year) or be
the company's current team page. Author index pages, speaker bios and directories don't count: they stay up after people leave."""


def role_checked(r, name, company=None, domain=None):
    """Code check on the agent's answer. A GitHub profile is read through the API: its company or bio must name the
    company (the person's own current statement). Any other page must load and carry the person's surname."""
    import re
    from src_enrich import page_text
    from src_github import profile
    u = (r or {}).get("role_url") or ""
    from common import money_url
    if money_url(u) or re.search(r"rais|funding|series-[a-f]\b", u, re.I):
        return False  # funding news never reaches the UI, so it can't be the role source either
    if re.search(DIRECTORY, u, re.I):
        return False  # author, speaker and directory pages outlive the job; they don't show it today
    m = re.match(r"https?://github\.com/([A-Za-z0-9-]+)/?$", u)
    if m:
        p = profile(m.group(1))
        t = f"{p.get('company') or ''} {p.get('bio') or ''}".lower()
        stems = {s for s in ((company or "").lower().split()[:1] + [(domain or "").split(".")[0].lower()]) if len(s) >= 3}
        if domain:  # the company's GitHub org logins (e.g. ppl-ai for perplexity.ai): orgs whose website is the domain
            from src_github import gh
            stems |= {o["login"].lower() for o in (gh("search/users", {"q": f"{domain} in:blog type:org", "per_page": 3}, cache="168h") or {}).get("items") or []
                      if domain in (profile(o["login"]).get("blog") or "").lower()}
        for o in re.findall(r"@([A-Za-z0-9-]+)", f"{p.get('company') or ''} {p.get('bio') or ''}"):  # "@ppl-ai": an org whose site is the domain
            if domain and domain in (profile(o).get("blog") or "").lower():
                stems.add(o.lower())
        co = (p.get("company") or "").lower()
        if co.strip() and not any(s in co for s in stems):
            return False  # the profile's employer field names someone else; a bio mention of the project isn't a job
        return any(s in t for s in stems)
    last = (name or "").split()[-1].lower() if name else ""
    if not (u and last and len(last) > 1):
        return False
    t = page_text(u)
    if not t:  # client-rendered or bot-walled to a plain GET: read it the way a browser renders it
        import subprocess
        try:
            dom = subprocess.run(["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "--headless=new", "--disable-gpu",
                                  "--virtual-time-budget=8000", "--dump-dom", u], capture_output=True, text=True, timeout=60).stdout
        except Exception:
            return False
        t = re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", dom)).lower()
    if len(last) <= 3:  # "Fu" or "So" alone matches anything: a short surname needs the first name beside it ("Will Liu" for William Liu)
        return bool(re.search(r"\b" + re.escape(name.lower().split()[0][:3]) + r"\w*\s+" + re.escape(last) + r"\b", t))
    return last in t


def run(top=60):
    """Unsure paths everywhere, plus EVERY path on the top accounts: a commit or a talk proves the work, not the job today."""
    d = load(SITE / "data.json")
    tops = {a["key"] for a in sorted([a for a in d["accounts"] if a.get("priority") is not None], key=lambda a: -a["priority"])[:top]}
    todo = [(a, p) for a in d["accounts"] for p in (a.get("way_in") or {}).get("paths", []) if p.get("unverified") or a["key"] in tops]
    todo += [(a, p) for a in d["accounts"] if a["key"] in tops for p in (a.get("way_in") or {}).get("pending", [])]
    out = load(RAW / "verify.json", {}) or {}
    import re
    redo = lambda r: r.get("current_role") and not r.get("role_checked") and re.search(DIRECTORY, r.get("role_url") or "", re.I) and not r.get("dated")
    todo = [(a, p) for a, p in todo if "role_checked" not in out.get(f"{a['key']}|{p['name']}", {})]
    acc0 = {a["key"]: a for a in d["accounts"]}
    todo += [(acc0[k.split("|", 1)[0]], {"name": k.split("|", 1)[1], "title": r.get("role_title") or "", "detail": r.get("detail") or "", "url": r.get("role_url")})
             for k, r in out.items() if redo(r) and k.split("|", 1)[0] in acc0 and k.split("|", 1)[0] in tops]

    def one(ap):
        a, p = ap
        k = f"{a['key']}|{p['name']}"
        q = ("" if not out.get(k) else DATED) + ASK.format(company=a["name"], domain=a.get("domain"), name=p["name"], title=p.get("title", ""),
                       detail=p.get("detail", ""), url=p.get("url") or "none")
        return k, llm.ask(f"{V}_{hashlib.sha1(q.encode()).hexdigest()[:12]}", q, timeout=420)

    acc = {a["key"]: a for a in d["accounts"]}
    pri = {a["key"]: -(a.get("priority") or 0) for a in d["accounts"]}
    todo = sorted({(a["key"], p["name"]): (a, p) for a, p in todo}.values(), key=lambda ap: pri[ap[0]["key"]])  # best accounts first
    print(f"[verify] {len(todo)} to check", flush=True)
    with ThreadPoolExecutor(14) as ex:
        for i, (k, r) in enumerate(ex.map(one, todo)):
            if i % 25 == 24:
                save(RAW / "verify.json", out)  # partial results usable while the rest runs
                print(f"[verify] {i + 1}/{len(todo)}", flush=True)
            if r:
                a = acc[k.split("|", 1)[0]]
                out[k] = r | {"dated": k in out, "role_checked": role_checked(r, k.split("|", 1)[1], a["name"], a.get("domain")) if r.get("current_role") else False}
    from_profiles(out, acc)
    save(RAW / "verify.json", out)
    ok = sum(1 for r in out.values() if r.get("current_role") and r.get("artifact_ok") and r.get("role_checked"))
    print(f"[verify] {len(todo)} unsure paths checked: {ok} verified, {len(out) - ok} dropped")
    return out


FOUNDER = """{name} is listed as a founder/creator of {company} ({domain}). Open real pages; don't rely on memory.
Founders rarely leave their own company without news, so an UNDATED page counts here: the company's own site, its GitHub
org or README, an app-store developer page, a podcast/interview, or the person's own site or GitHub profile naming them as
founder, creator or owner of {company}. Then search for news that they left, sold, or joined another company.
Author index pages, speaker bios, people directories and funding articles don't count as the page.
Return ONE JSON object:
{{"current_role": true | false, "role_title": "title as the page states it" | null, "role_url": "URL" | null,
 "role_as_of": "YYYY-MM or 'undated'" | null, "artifact_ok": true,
 "now_at": "company they work at now if they left {company}" | null, "now_at_url": "URL" | null,
 "why_not": "if false, one short reason" | null}}"""
LEFT = r"\bleft\b|former|formerly|joined|no longer|past tense|\bwas (a|the)\b|stepped down|departed|acquired by"


def founders(top=900):
    """Founders the dated-page rule dropped: re-asked with the founder rule, still code-checked."""
    import re
    d = load(SITE / "data.json")
    acc = {a["key"]: a for a in d["accounts"]}
    out = load(RAW / "verify.json", {}) or {}
    todo = []
    for k, r in out.items():
        ak, name = k.split("|", 1)
        if ak not in acc or r.get("current_role") or r.get("now_at") or r.get("founder_v1"):
            continue
        t = f"{r.get('role_title') or ''} {r.get('detail') or ''} {r.get('why_not') or ''}"
        if re.search(r"found|creator|\bceo\b|owner", t, re.I) and not re.search(LEFT, r.get("why_not") or "", re.I):
            todo.append((acc[ak], name))
    print(f"[verify-founders] {len(todo)} founders to re-check", flush=True)

    def one(an):
        a, name = an
        q = FOUNDER.format(name=name, company=a["name"], domain=a.get("domain"))
        return f"{a['key']}|{name}", llm.ask(f"verify_founder_v1_{hashlib.sha1(q.encode()).hexdigest()[:12]}", q, timeout=420)

    ok = 0
    with ThreadPoolExecutor(14) as ex:
        for k, r in ex.map(one, todo):
            if not isinstance(r, dict):
                continue
            a = acc[k.split("|", 1)[0]]
            chk = role_checked(r, k.split("|", 1)[1], a["name"], a.get("domain")) if r.get("current_role") and not r.get("now_at") else False
            if chk:
                out[k] = out[k] | r | {"role_checked": True, "artifact_ok": out[k].get("artifact_ok", True), "founder_v1": True, "why_not": None}
                ok += 1
            else:
                out[k]["founder_v1"] = True
    save(RAW / "verify.json", out)
    print(f"[verify-founders] {ok} of {len(todo)} confirmed as founder today")


def from_profiles(out, acc):
    """Commit authors: their own GitHub profile naming the company is a current-role statement, checked by code."""
    src = [(k, r.get("fireworks") or []) for k, r in (load(RAW / "fw_commits.json", {}) or {}).items()]
    src += [(k, [c | {"tie": "team"} for c in r]) for k, r in (load(RAW / "code_owners.json", {}) or {}).items()]  # tie checked there
    src += [(k, [c | {"tie": "team"} for c in r]) for k, r in (load(RAW / "org_people.json", {}) or {}).items()]  # member or own profile, checked there
    for k, cs in src:
        a = acc.get(k)
        for c in cs:
            key = f"{k}|{c['name']}"
            if not a or c.get("tie") != "team" or (out.get(key) or {}).get("role_checked") or (out.get(key) or {}).get("now_at"):
                continue
            rec = {"current_role": True, "role_url": c.get("profile") or f"https://github.com/{c['login']}", "artifact_ok": True,
                   "role_as_of": "current profile", "role_title": None, "by": "code"}
            if c.get("member"):  # public org membership: the person shows it themselves and removes it when they leave
                rec |= {"role_url": f"https://github.com/orgs/{c['org']}/people", "role_as_of": "public org member"}
            if c.get("member") or role_checked(rec, c["name"], a["name"], a.get("domain")):
                out[key] = (out.get(key) or {}) | rec | {"role_checked": True}


def recheck():
    """Re-run the code check on every cached v2 answer after a rule change, without asking the agent again."""
    d = load(SITE / "data.json")
    acc = {a["key"]: a for a in d["accounts"]}
    out = load(RAW / "verify.json", {}) or {}
    for k, r in out.items():
        a = acc.get(k.split("|", 1)[0])
        if "role_checked" in r and a:
            r["role_checked"] = role_checked(r, k.split("|", 1)[1], a["name"], a.get("domain")) if r.get("current_role") else False
    from_profiles(out, acc)
    save(RAW / "verify.json", out)
    print(f"[verify] rechecked: {sum(1 for r in out.values() if r.get('role_checked'))} pass the role check")


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--founders"]:
        founders()
        sys.exit()
    if sys.argv[1:] == ["--recheck"]:
        recheck()
        sys.exit()
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 60)
