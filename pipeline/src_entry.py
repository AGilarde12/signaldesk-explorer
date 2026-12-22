"""Entry point: who to contact first, by company stage. Fireworks' own customer stories show the pattern
(data/raw/entry_playbook.json): at <=20 people the founder is the buyer and the user; from ~20 up the first call is the
engineer who evaluates and serves models (inference / ML-infra / AI-platform lead, research engineer, the person who owns
the model-provider layer) and the CTO or Head of AI signs; at enterprises it is the Head/VP/Director of AI, never a cold
growth or product exec. Most accounts only surfaced founders and speakers, so this pass looks for that hands-on owner.

Agent: Sonnet + web finds the company's size (with a source) and up to 4 people who own its inference: engineering-blog
authors, inference-repo maintainers, conference speakers on serving, paper authors with the affiliation, the person who
wrote a Fireworks or other provider integration. Each with the URL and a verbatim quote showing the work.
Code decides: the quote must be on the page and the person's name on it, no LinkedIn, no Fireworks staff, pages under
24 months old. Paper-only proof (arXiv etc.) goes to the role verifier like every other path.
Output: data/raw/entry.json keyed by account key: {stage, team_size, team_source, people: [...], buyer}.
"""
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import llm
from common import RAW, SITE, load, save
from src_enrich import page_text, quote_on_page

V = "entry_v2"
STAGES = ("<=20", "20-200", "200-2000", "enterprise")
TECH = re.compile(r"inference|infra|platform|serving|\bml\b|machine learning|\bai\b|llm|model|research|engineer|technical staff|cto|chief technology|architect|developer", re.I)


def one(a):
    prompt = f"""{a['name']} ({a['domain']}). {(a.get('description') or '')[:200]}
I sell LLM inference (open models: serving, fine-tuning). Who is the right FIRST person to contact here?
1. Company size: employee count with a source URL (team page, YC, press, Crunchbase summary). Stage: <=20, 20-200, 200-2000 or enterprise.
2. How it runs models today (in-house engine, vLLM/SGLang, which inference vendors or OpenRouter), with a URL.
3. Up to 4 people who own or build its LLM inference / model-provider layer / AI platform, most hands-on first:
   authors of its engineering-blog posts about models or serving, maintainers of its inference or provider code on GitHub,
   conference or podcast speakers on its AI stack, paper authors with the company affiliation, whoever wrote an integration
   with an inference provider. At a company of <=20 people the technical founder is right; above that prefer the engineer
   or AI lead over the CEO, and never pick a growth, marketing, sales, design or product-manager role. Only people who run
   the models behind the company's OWN product: not people who sell inference, GPUs or servers to its customers, not
   hardware benchmarking, not one engineer who filed a bug at a large company. Check each is still there (no "joins X" news).
   For each: name, title, what they own (<=15 words), the URL of a public page (not linkedin.com) that ties them to
   {a['name']} AND shows that work, a verbatim quote of 8-30 words copied exactly from that page, and the page's date.
4. The person who signs (CTO / Head of AI / founder), name and title only.
No emails or phone numbers. Skip anyone who works at Fireworks AI.
Return JSON only:
{{"team_size": <int or null>, "team_source": "url", "stage": "<=20|20-200|200-2000|enterprise",
  "stack": {{"text": "<=25 words", "url": "..."}},
  "people": [{{"name": "...", "title": "...", "owns": "...", "url": "...", "quote": "...", "date": "YYYY-MM"}}],
  "buyer": {{"name": "...", "title": "..."}}}}"""
    r = llm.ask(f"{V}_{a['key'].replace('/', '_').replace(':', '_')}", prompt, timeout=900, max_age_days=60) or {}
    return a["key"], check(r)


def wide(a):
    """Second pass for companies the first found nobody at: small and obscure apps hide their people in other places."""
    prompt = f"""{a['name']} ({a['domain']}). {(a.get('description') or '')[:200]}
Find who builds and runs this product: founder, CTO, lead developer, or the engineer who owns its AI/LLM features.
Small apps hide their people: check the GitHub org (owners, top contributors), Product Hunt makers, the site's own
about/terms/privacy/imprint pages (the legal entity and its director), App Store / Google Play developer pages,
Hacker News "Show HN" posts, the company's X account and its founders' X bios, Indie Hackers, YC or accelerator pages,
podcast and blog interviews, Discord announcements, and the company's own blog bylines.
A pseudonymous public handle counts if a page shows it speaks for {a['name']}. Not linkedin.com. No emails or phones.
For each person: the URL of a public page that ties them to {a['name']}, and a verbatim quote of 8-30 words copied
exactly from that page that shows the tie, plus the page's date if shown.
Return JSON only:
{{"team_size": <int or null>, "team_source": "url", "stage": "<=20|20-200|200-2000|enterprise",
  "people": [{{"name": "...", "title": "...", "owns": "<=15 words: what they build or run", "url": "...", "quote": "...", "date": "YYYY-MM"}}]}}"""
    r = llm.ask(f"entry_wide_v1_{a['key'].replace('/', '_').replace(':', '_')}", prompt, timeout=900, max_age_days=60) or {}
    return a["key"], check(r)


def run_wide(keys):
    app = load(SITE / "app.json")
    T = [a for a in app["accounts"] if a["key"] in keys]
    got = 0
    with ThreadPoolExecutor(10) as ex:
        for k, res in ex.map(wide, T):
            prev = load(RAW / "entry.json", {}) or {}
            if res.get("people") or not prev.get(k):
                prev[k] = (prev.get(k) or {}) | {kk: v for kk, v in res.items() if v} | {"wide": True}
                got += bool(res.get("people"))
                save(RAW / "entry.json", prev)
    print(f"[entry-wide] {len(T)} accounts; {got} now have a checked person")


def fresh(d):
    try:
        y, m = map(int, (d or "")[:7].split("-"))
    except ValueError:
        return True  # undated pages (team pages) are judged by the current-role verifier, not dropped here
    return (date.today().year - y) * 12 + date.today().month - m <= 24


def check(r):
    """Code decides what reaches a rep: the quote on the page, the name on the page, a technical owner, recent."""
    if not isinstance(r, dict):
        return {}
    out = {"stage": r.get("stage") if r.get("stage") in STAGES else None, "team_size": r.get("team_size") if isinstance(r.get("team_size"), int) else None,
           "team_source": r.get("team_source"), "buyer": r.get("buyer") if isinstance(r.get("buyer"), dict) else None, "people": [], "dropped": []}
    st = r.get("stack") if isinstance(r.get("stack"), dict) else {}
    out["stack"] = st if st.get("url") and st.get("text") and quote_on_page(st["text"], st["url"]) else None
    for p in r.get("people") or []:
        if not isinstance(p, dict) or not p.get("name"):
            continue
        u, q, n = p.get("url") or "", p.get("quote") or "", p["name"].strip()
        why = (not re.match(r"^https?://", u) and "no page") or (re.search(r"linkedin\.com", u, re.I) and "LinkedIn page") \
            or (re.search(r"fireworks", p.get("title") or "", re.I) and "Fireworks staff") \
            or (not TECH.search(f"{p.get('title') or ''} {p.get('owns') or ''}") and "not a technical owner") \
            or (not fresh(p.get("date")) and "page older than 24 months") \
            or (not quote_on_page(q, u) and "quote not on the page") \
            or (n.split()[-1].lower() not in page_text(u) and "name not on the page")
        rec = {k: p.get(k) for k in ("name", "title", "owns", "url", "quote", "date")}
        (out["dropped"] if why else out["people"]).append(rec | ({"why": why} if why else {}))
    return out


def targets(app, n):
    nb = (load("not_buyers.json", {}) or {}).get("accounts", {})
    acc = [a for a in app["accounts"] if a.get("domain") and a["domain"] not in nb and not a.get("existing_customer") and a.get("priority") is not None]
    return sorted(acc, key=lambda a: -a["priority"])[:n]


def run(n=40, only=None):
    app = load(SITE / "app.json")
    prev = load(RAW / "entry.json", {}) or {}
    T = [a for a in app["accounts"] if a["key"] in only] if only else targets(app, n)
    with ThreadPoolExecutor(10) as ex:
        for k, res in ex.map(one, T):
            prev = load(RAW / "entry.json", {}) or {}  # another run may be writing too
            prev[k] = res
            save(RAW / "entry.json", prev)
    kept = sum(len(v.get("people") or []) for v in prev.values())
    print(f"[entry] {len(prev)} accounts; {kept} hands-on owners passed the page checks; "
          f"{sum(len(v.get('dropped') or []) for v in prev.values())} dropped")


def recheck():
    """Re-apply the code checks to every saved agent answer (after a check improves), without asking the agent again."""
    import json
    out = load(RAW / "entry.json", {}) or {}
    app = load(SITE / "app.json")
    for a in app["accounts"]:
        f = RAW / "llm" / f"{V}_{a['key'].replace('/', '_').replace(':', '_')}.json"
        if a["key"] in out and f.exists():
            r = json.loads(f.read_text())
            out[a["key"]] = check(r.get("result", r) if isinstance(r, dict) else r)
    save(RAW / "entry.json", out)
    print(f"[entry] rechecked {len(out)}: {sum(len(v.get('people') or []) for v in out.values())} people pass")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--wide"]:
        run_wide(set(open(sys.argv[2]).read().split()))
        sys.exit()
    if sys.argv[1:2] == ["--recheck"]:
        recheck()
        sys.exit()
    if sys.argv[1:2] == ["--only"]:
        run(only=set(sys.argv[2:]))
    else:
        run(int(sys.argv[1]) if len(sys.argv) > 1 else 40)
