"""Contact gap fill: every scored account with a domain and no verified contact gets one research pass.
Sonnet + web finds who owns AI / inference there AND a current page (last 12 months) naming them in that role.
Code then fetches that page and keeps the person only if their full name is on it. Fail -> no contact, never a guess.
Output: data/raw/contacts_fill.json keyed by account key.
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, SITE, load, save, money_url
from src_enrich import page_text

V = "contacts_fill_v1"


def name_on_page(name, url):
    t = page_text(url)
    parts = [p for p in re.findall(r"[a-z]+", (name or "").lower()) if len(p) > 1]
    return bool(t) and len(parts) >= 2 and all(p in t for p in (parts[0], parts[-1]))


WIDE = """Second pass: nobody was found who owns AI at {name} ({domain}). Find who runs it: founder, CEO, CTO, co-founder or head of engineering.
Check the site's about, team, terms and privacy pages, its blog, press releases, App Store / Google Play developer listing, Product Hunt makers,
GitHub org, conference talk pages and interviews. {about}
Each person needs a page that names them in that role at {name}. LinkedIn URLs and funding or fundraising announcements don't count.
Return JSON only: {{"people": [{{"name": "...", "title": "as the page states it", "why": "<=15 words: what they run", "role_url": "...", "as_of": "YYYY-MM or current page"}}]}}
No page, no person. An empty list is a fine answer."""


def one(a, wide=False):
    if wide:
        prompt = WIDE.format(name=a["name"], domain=a["domain"], about=(a.get("description") or "")[:160])
    else:
        prompt = f"""Find up to 2 real people at {a['name']} ({a['domain']}) a Fireworks AI rep should contact about model inference:
the person who owns the AI / ML / inference stack (CTO, head of AI or ML, AI platform or infra lead, founding engineer);
at a small company the CTO or technical co-founder. {(a.get('description') or '')[:160]}
Each person needs a CURRENT page (last 12 months, or a live team/about page) that names them in that role at {a['name']}:
the company's team page, a company blog post or press release, a conference talk page, or their own site. LinkedIn URLs and funding or fundraising announcements don't count.
Return JSON only: {{"people": [{{"name": "...", "title": "as the page states it", "why": "<=15 words: what they own", "role_url": "...", "as_of": "YYYY-MM or current page"}}]}}
No page, no person. An empty list is a fine answer."""
    r = llm.ask(f"{V}{'_wide' if wide else ''}_{a['key'].replace('/', '_').replace(':', '_')}", prompt, timeout=480) or {}
    out = []
    for p in (r.get("people") or [])[:2] if isinstance(r, dict) else []:
        u = p.get("role_url") or ""
        if not p.get("name") or not u or "linkedin.com" in u or money_url(u):
            continue  # a funding announcement can't be shown as a source, so it can't verify anyone
        p["checked"] = name_on_page(p["name"], u)
        out.append(p)
    return a["key"], out


def run_wide():
    """For accounts the first pass left empty: widen to founders and operators."""
    prev = load(RAW / "contacts_fill.json", {}) or {}
    desk = {a["key"]: a for a in load(SITE / "desk.json")["accounts"]}
    targets = [a for a in load(SITE / "app.json")["accounts"] if a.get("domain") and a["key"] in desk and not desk[a["key"]]["people"]]
    with ThreadPoolExecutor(6) as ex:
        for k, res in ex.map(lambda a: one(a, wide=True), targets):
            prev[k] = (prev.get(k) or []) + [p for p in res if p["name"] not in {q["name"] for q in prev.get(k) or []}]
            save(RAW / "contacts_fill.json", prev)
    print(f"[contacts-fill wide] {len(targets)} accounts; {sum(1 for a in targets if any(p['checked'] for p in prev.get(a['key']) or []))} now have a page-checked contact")


def run(limit=None):
    desk = {a["key"]: a for a in load(SITE / "desk.json")["accounts"]}
    app = load(SITE / "app.json")
    targets = [a for a in app["accounts"] if a.get("domain") and a["key"] in desk and not desk[a["key"]]["people"]]
    targets.sort(key=lambda a: -a["priority"])
    targets = targets[:limit] if limit else targets
    prev = load(RAW / "contacts_fill.json", {}) or {}
    with ThreadPoolExecutor(6) as ex:
        for k, res in ex.map(one, targets):
            prev[k] = res
            save(RAW / "contacts_fill.json", prev)
    ok = sum(1 for v in prev.values() if any(p["checked"] for p in v))
    print(f"[contacts-fill] {len(targets)} accounts researched; {ok} now have a page-checked contact")


DEEP = """{name} ({domain}) is a strong fit for Fireworks AI (fast inference and fine-tuning for open models). We already know: {known}.
Find up to 3 MORE real people there who would be in the buying group for model inference, each in a different seat:
the head of AI / ML or applied AI, the AI platform / ML infra / inference lead, the CTO or VP Engineering, and the product lead for its AI features.
{about}
Each person needs a CURRENT page (last 12 months, or a live team/about page) naming them in that role at {name}: the company's own site or blog,
an engineering blog post they wrote, a conference talk page, a press release, a podcast or interview page, their GitHub profile listing the company.
LinkedIn URLs and funding or fundraising announcements don't count. Don't repeat anyone we already know.
Return JSON only: {{"people": [{{"name": "...", "title": "as the page states it", "why": "<=15 words: what they own", "role_url": "...", "as_of": "YYYY-MM or current page"}}]}}
No page, no person. An empty list is a fine answer."""


def deepen(min_score=40):
    """Strong accounts with fewer than 3 contacts: find the rest of the buying group (still name-on-page checked)."""
    prev = load(RAW / "contacts_fill.json", {}) or {}
    desk = {a["key"]: a for a in load(SITE / "desk.json")["accounts"]}
    nb = (load("not_buyers.json", {}) or {}).get("accounts", {})
    targets = [a for a in load(SITE / "app.json")["accounts"] if a.get("domain") and a["key"] in desk and a["domain"] not in nb
               and (a["priority"] >= min_score or a["fit"] >= 80) and len(desk[a["key"]]["people"]) < 3]

    def go(a):
        known = ", ".join(f"{p['name']} ({p['title']})" for p in desk[a["key"]]["people"]) or "nobody yet"
        prompt = DEEP.format(name=a["name"], domain=a["domain"], known=known, about=(a.get("description") or "")[:160])
        r = llm.ask(f"contacts_deep_v1_{a['key'].replace('/', '_').replace(':', '_')}", prompt, timeout=480) or {}
        out = []
        for p in (r.get("people") or [])[:3] if isinstance(r, dict) else []:
            u = p.get("role_url") or ""
            if p.get("name") and u and "linkedin.com" not in u:
                p["checked"] = name_on_page(p["name"], u)
                out.append(p)
        return a["key"], out

    with ThreadPoolExecutor(6) as ex:
        for k, res in ex.map(go, targets):
            have = {q["name"].lower() for q in prev.get(k) or []} | {q["name"].lower() for q in desk[k]["people"]}
            prev[k] = (prev.get(k) or []) + [p for p in res if p["name"].lower() not in have]
            save(RAW / "contacts_fill.json", prev)
    added = sum(1 for a in targets for p in prev.get(a["key"]) or [] if p.get("checked"))
    print(f"[contacts-deep] {len(targets)} accounts researched; page-checked contacts on them now {added}")


if __name__ == "__main__":
    if sys.argv[1:] == ["--deep"]:
        deepen()
    elif sys.argv[1:] == ["--wide"]:
        run_wide()
    else:
        run(int(sys.argv[1]) if len(sys.argv) > 1 else None)
