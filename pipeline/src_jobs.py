"""Careers boards: open roles per account from the public Ashby / Greenhouse / Lever job-board APIs (no key).
Board slug is guessed from the domain root, so a board only counts if the account's own domain appears in its postings
(a guess like lemonade.gg -> 'lemonade' otherwise picks up Lemonade Insurance). Unverified boards are dropped.
Hiring inference / ML-infra engineers is an Intent signal (see route.py)."""
import json
import re
from concurrent.futures import ThreadPoolExecutor

from common import RAW, SITE, fetch, save

AI = re.compile(r"\b(ml|machine learning|ai|llm|inference|infra|platform|gpu|model|research engineer|applied)\b", re.I)


ATS_LINK = re.compile(r"(jobs\.ashbyhq\.com|boards\.greenhouse\.io|job-boards\.greenhouse\.io|jobs\.lever\.co|apply\.workable\.com|"
                      r"careers\.smartrecruiters\.com|jobs\.smartrecruiters\.com)/([A-Za-z0-9_.-]+)|([a-z0-9-]+)\.recruitee\.com", re.I)


def discover(domain):
    """The real board slug, from the company's own careers page links (beats guessing from the domain)."""
    found = {}
    for path in ("", "/careers", "/jobs", "/company/careers", "/about/careers", "/join", "/join-us"):
        h = fetch(f"https://{domain}{path}", ttl_hours=168, as_json=False, timeout=10) or ""
        for m in ATS_LINK.finditer(h):
            host = (m.group(1) or "recruitee").lower()
            slug = m.group(2) or m.group(3)
            if slug and slug.lower() not in ("embed", "api", "v1", "js", "static"):
                found.setdefault(host, slug)
        if found:
            break
    return found


def one(domain):
    slug = domain.split(".")[0].lower()
    links = discover(domain)
    extra = []
    for host, sl in links.items():
        if "ashby" in host:
            extra.append(("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{sl}", lambda d: [(j["title"], j.get("jobUrl")) for j in d.get("jobs", [])], sl))
        elif "greenhouse" in host:
            extra.append(("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{sl}/jobs?content=true", lambda d: [(j["title"], j.get("absolute_url")) for j in d.get("jobs", [])], sl))
        elif "lever" in host:
            extra.append(("lever", f"https://api.lever.co/v0/postings/{sl}?mode=json", lambda d: [(j["text"], j.get("hostedUrl")) for j in d] if isinstance(d, list) else [], sl))
        elif "workable" in host:
            extra.append(("workable", f"https://apply.workable.com/api/v1/widget/accounts/{sl}", lambda d: [(j["title"], j.get("url")) for j in d.get("jobs", [])], sl))
        elif "smartrecruiters" in host:
            extra.append(("smartrecruiters", f"https://api.smartrecruiters.com/v1/companies/{sl}/postings", lambda d: [(j["name"], f"https://jobs.smartrecruiters.com/{sl}/{j.get('id')}") for j in d.get("content", [])], sl))
        elif "recruitee" in host:
            extra.append(("recruitee", f"https://{sl}.recruitee.com/api/offers/", lambda d: [(j["title"], j.get("careers_url")) for j in d.get("offers", [])], sl))
    for ats, url, parse, sl in extra:  # linked from their own site: that IS the verification
        d = fetch(url, ttl_hours=72, timeout=12)
        if d:
            jobs = parse(d)
            if jobs:
                return domain, {"domain": domain, "ats": ats, "slug": sl, "verified": True, "via": "careers page link", "total_jobs": len(jobs),
                                "ai_roles": [{"title": t, "url": u} for t, u in jobs if AI.search(t or "")][:25]}
    tries = [("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{slug}", lambda d: [(j["title"], j.get("jobUrl")) for j in d.get("jobs", [])]),
             ("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", lambda d: [(j["title"], j.get("absolute_url")) for j in d.get("jobs", [])]),
             ("lever", f"https://api.lever.co/v0/postings/{slug}?mode=json", lambda d: [(j["text"], j.get("hostedUrl")) for j in d] if isinstance(d, list) else [])]
    for ats, url, parse in tries:
        d = fetch(url, ttl_hours=72, timeout=12)
        if d:
            jobs = parse(d)
            if jobs and domain.lower() in json.dumps(d).lower().replace("\\/", "/"):
                return domain, {"domain": domain, "ats": ats, "slug": slug, "verified": True, "total_jobs": len(jobs),
                                "ai_roles": [{"title": t, "url": u} for t, u in jobs if AI.search(t)][:25]}
    return domain, None


def run():
    d = json.loads((SITE / "data.json").read_text())
    doms = sorted({a["domain"] for a in d["accounts"] if a.get("domain")})
    with ThreadPoolExecutor(10) as ex:
        out = {k: v for k, v in ex.map(one, doms) if v}
    prev = json.loads((RAW / "jobs.json").read_text()) if (RAW / "jobs.json").exists() else {}
    out = {**{k: v for k, v in prev.items() if v.get("total_jobs") and v.get("verified")}, **out}  # keep verified boards found earlier
    save(RAW / "jobs.json", out)
    print(f"[jobs] {len(out)} of {len(doms)} domains have a public board; {sum(1 for v in out.values() if v['ai_roles'])} hiring AI/ML roles")
    return out


if __name__ == "__main__":
    run()
