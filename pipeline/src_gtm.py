"""How does each account itself go to market? Read from its own homepage, pricing and security pages (stdlib, cached).

  motion      self-serve (start free, no credit card), sales-led (book a demo, contact sales), both, or waitlist
  pricing     how it charges: per unit of AI work (credits, usage, per resolution/task), per seat, or not public.
              Metered AI pricing means inference cost is its gross margin: the strongest cost story Fireworks has.
  compliance  HIPAA / SOC 2 / ISO 27001 claims: what a Fireworks pitch has to match (BAA, zero data retention)
  community   where its users gather (Discord, Slack community, X, YouTube, GitHub): the channel marketing can reach
Every finding carries the URL and the words it came from. No prices are kept (no prospect money on the page).
Output: data/raw/gtm.json keyed by domain.
"""
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from common import RAW, SITE, fetch, load, save, strip_html

SELF = r"start (for )?free|try (it )?(for )?free|sign up (for )?free|get started (for )?free|free (plan|tier|forever)|no credit card|" \
       r"start building|sign up now|get started now|download (for )?(free|now|for mac|for windows)"
SALES = r"book a (demo|call|meeting)|request a demo|contact sales|talk to (sales|an expert|our team)|schedule a (demo|call)|get a demo|" \
        r"speak (to|with) (sales|our team)|contact us for pricing"
WAIT = r"join (the )?waitlist|request (early )?access|get early access|apply for access"
METERED = {
    # a plan priced in AI credits, not a sign-up promo ("$30 of credit") or a credit card
    "credits": r"\b(ai|monthly|agent|\d[\d,.]*k?)\s+credits\b|credits?\s*(/|per)\s*(mo|month|user|seat)|credit packs?|top[- ]?up credits|credits (included|a month|per month|each month)",
    "usage": r"usage[- ]based|pay[- ]as[- ]you[- ]go|per (1k |1m |million |thousand )?(tokens?|requests?|api calls?|calls?|minutes?|messages?|generations?|runs?|pages?|documents?|hours? of)",
    "outcome": r"per (resolution|resolved|outcome|task|ticket|conversation|successful)",
}
SEAT = r"per (user|seat|member|editor)|/ ?(user|seat|member)\b|per month per"
# a claim about itself ("SOC 2 Type II", "HIPAA compliant", "BAA"), not "we help you pass HIPAA reviews" or a blog title
CLAIM = r"compliant|compliance (included|certified)|certified|type (ii|2|i|1)\b|\bbaa\b|business associate|attest|audited|report|ready|eligible"
COMPLIANCE = {"HIPAA": r"\bhipaa\b", "SOC 2": r"soc ?2", "ISO 27001": r"iso ?27001", "GDPR": r"\bgdpr\b"}
COMMUNITY = {
    "Discord": r"https?://(?:www\.)?(?:discord\.gg|discord\.com/invite)/[A-Za-z0-9-]+",
    "Slack community": r"https?://join\.slack\.com/[^\"' >]+|https?://[a-z0-9-]+\.slack\.com/join[^\"' >]*",
    "X": r"https?://(?:www\.)?(?:x|twitter)\.com/(?!intent|share|home)[A-Za-z0-9_]{2,15}(?=[\"'/?])",
    "YouTube": r"https?://(?:www\.)?youtube\.com/(?:@|c/|channel/)[A-Za-z0-9_.-]+",
    "GitHub": r"https?://(?:www\.)?github\.com/(?!features|pricing|login|sponsors)[A-Za-z0-9-]+(?=[\"'/?])",
    "LinkedIn": r"https?://(?:www\.)?linkedin\.com/company/[A-Za-z0-9_-]+",
}


def clean(h):
    return re.sub(r"\s+", " ", strip_html(h or ""))


def quote(t, m):
    return t[max(0, m.start() - 70):m.end() + 70].strip()


def first(rx, t, url, skip=None):
    for m in re.finditer(rx, t, re.I):
        q = quote(t, m)
        if skip and re.search(skip, q, re.I):
            continue
        return {"term": m.group(0), "quote": q, "url": url}
    return None


def pricing_url(dom, home_html):
    m = re.search(r'href="((?:https?://(?:www\.)?' + re.escape(dom) + r')?/[^"#?]*pricing[^"#?]*)"', home_html or "", re.I)
    if m:
        u = m.group(1)
        return u if u.startswith("http") else f"https://{dom}{u}"
    return f"https://{dom}/pricing"


def one(dom):
    home_html = fetch(f"https://{dom}/", ttl_hours=168, as_json=False, timeout=12) or ""
    if len(home_html) < 300:
        return dom, None
    home = clean(home_html)
    purl = pricing_url(dom, home_html)
    ptext = clean(fetch(purl, ttl_hours=168, as_json=False, timeout=12) or "")
    if len(ptext) < 300 or not re.search(r"pric|plan|month|free|enterprise", ptext, re.I):
        ptext = ""
    sec_url = f"https://{dom}/security"
    sec = clean(fetch(sec_url, ttl_hours=168, as_json=False, timeout=12) or "")
    pages = [(f"https://{dom}/", home), (purl, ptext), (sec_url, sec)]
    out = {}
    s = next((x for u, t in pages[:2] if t for x in [first(SELF, t, u)] if x), None)
    b = next((x for u, t in pages[:2] if t for x in [first(SALES, t, u)] if x), None)
    w = first(WAIT, home, f"https://{dom}/")
    motion = "Self-serve + sales" if s and b else "Self-serve" if s else "Sales-led" if b else "Waitlist" if w else None
    if motion:
        out["motion"] = {"kind": motion, "evidence": [x for x in (s, b, w if not (s or b) else None) if x]}
    if ptext:
        # AI context only: "credits" on a plan card, not "photo credits" or "credit card"
        met = {k: first(rx, ptext, purl, skip=r"credit card|tax credit|photo credit|image credit|credit limit|credit line|migration credit|free credits?\b|of (free )?credit|startup credit") for k, rx in METERED.items()}
        met = {k: v for k, v in met.items() if v}
        seat = first(SEAT, ptext, purl, skip=r"do you charge|is there|how (much|does)|\?\s*$")
        if met or seat:
            k = "Metered AI" if met else "Per seat"
            out["pricing"] = {"kind": k + (" + seats" if met and seat else ""), "units": sorted(met), "evidence": list(met.values())[:2] or [seat]}
        elif re.search(SALES, ptext, re.I):
            out["pricing"] = {"kind": "Custom (talk to sales)", "units": [], "evidence": [first(SALES, ptext, purl)]}
    comp = {}
    for name, rx in COMPLIANCE.items():
        for u, t in pages:
            x = first(rx, t, u) if t else None
            if x and name != "GDPR" and not re.search(CLAIM, x["quote"], re.I):
                x = None
            if x and re.search(r"reviews?|audits? for|help (you|teams)|prepare for|blog|guide|vs\.?|alternatives?", x["quote"], re.I) and not re.search(r"type (ii|2)|\bbaa\b|compliant", x["quote"], re.I):
                x = None
            if x:
                comp[name] = x
                break
    if comp:
        out["compliance"] = comp
    own = dom.split(".")[0].lower()
    com = {}
    for name, rx in COMMUNITY.items():
        hits = [h.rstrip("/") for h in re.findall(rx, home_html, re.I)]
        if name in ("GitHub", "X", "LinkedIn", "YouTube"):  # the company's own handle, not a partner's or a customer's
            hits = [h for h in hits if own[:4] in h.lower()] or ([hits[0]] if len(set(hits)) == 1 else [])
        if hits:
            com[name] = hits[0]
    if com:
        out["community"] = com
    return dom, out or None


def run():
    doms = sorted({a["domain"] for a in load(SITE / "app.json")["accounts"] if a.get("domain") and "." in a["domain"]})
    with ThreadPoolExecutor(16) as ex:
        out = {d: r for d, r in ex.map(one, doms) if r}
    save(RAW / "gtm.json", out)
    c = lambda f: Counter(f(r) for r in out.values() if f(r))
    print(f"[gtm] {len(doms)} domains, {len(out)} read. motion {dict(c(lambda r: (r.get('motion') or {}).get('kind')))}; "
          f"pricing {dict(c(lambda r: (r.get('pricing') or {}).get('kind')))}; "
          f"HIPAA {sum('HIPAA' in (r.get('compliance') or {}) for r in out.values())}, SOC 2 {sum('SOC 2' in (r.get('compliance') or {}) for r in out.values())}; "
          f"community {dict(Counter(k for r in out.values() for k in (r.get('community') or {})))}")


if __name__ == "__main__":
    run()
