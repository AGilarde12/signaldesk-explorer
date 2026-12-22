"""PLAY: Displacement. Named customers of Together, Baseten, Groq, DeepInfra, Modal, Cerebras, FriendliAI, CoreWeave, SambaNova (from their own customer stories,
press and docs). Each comes with the workload the competitor bragged about, which is the exact thing to pitch against."""
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, fetch, save

COMPETITORS = {
    "Together AI": "together.ai",
    "Baseten": "baseten.co",
    "Groq": "groq.com",
    "DeepInfra": "deepinfra.com",
    "Modal": "modal.com",
    "Cerebras": "cerebras.ai",
    "FriendliAI": "friendli.ai",
    "CoreWeave": "coreweave.com",
}


def one(name, domain):
    prompt = f"""List the companies publicly named as customers of {name} ({domain}): logo walls, case studies,
customer stories, press releases, and conference talks. Prefer {domain}'s own pages. For each customer give the workload
{name} says it powers (e.g. "voice agent inference", "fine-tuned code model"), when that was published, and the source URL.
Skip individuals, investors, and hardware partners. Up to 25 customers.

Return a JSON array only: [{{"customer": "...", "customer_domain": "... or null", "workload": "...", "published": "YYYY-MM or null", "source": "url"}}]"""
    rows = llm.ask(f"competitor_{re.sub(r'[^a-z]', '', name.lower())}", prompt) or []
    return [dict(r, competitor=name) for r in rows if isinstance(r, dict) and r.get("customer") and r.get("source")]


SITEMAPS = {"Together AI": "https://www.together.ai/sitemap.xml", "Modal": "https://modal.com/sitemap.xml",
            "Baseten": "https://www.baseten.co/sitemap.xml", "Cerebras": "https://www.cerebras.ai/sitemap.xml",
            "SambaNova": "https://sambanova.ai/sitemap.xml"}
STORY = re.compile(r"/customers/[^/]+|case-stud(y|ies)/[^/]+|/[^/]*case-study[^/]*/?$|customer-stor(y|ies)/[^/]+", re.I)
LOCALE = re.compile(r"\.(?:ai|com|co)/(?:ja|ko|zh|de|fr|es|pt|br|jp|kr)/", re.I)


def sitemap_stories(have):
    """Every customer story in the provider's own sitemap, not just the ones the agent listed. Code reads the page; an
    agent (no web) names the customer and the workload from the page text; named() then checks the page names them."""
    from src_enrich import page_text
    urls = []
    for comp, sm in SITEMAPS.items():
        x = fetch(sm, as_json=False, ttl_hours=24 * 7) or ""
        locs = re.findall(r"<loc>([^<]+)", x)
        for sub in [l for l in locs if l.endswith(".xml")]:
            locs += re.findall(r"<loc>([^<]+)", fetch(sub, as_json=False, ttl_hours=24 * 7) or "")
        urls += [(comp, l) for l in locs if STORY.search(l) and not LOCALE.search(l) and not l.endswith(".xml") and l.rstrip("/") not in have]
    def text(u):
        t = page_text(u) or ""
        if len(t) > 200:
            return t
        h = fetch(u, as_json=False, ttl_hours=24 * 7) or ""  # Next.js pages ship the story as JSON strings, not HTML
        bits = re.findall(r'<title>([^<]+)</title>|<meta name="description" content="([^"]+)"|\\"(?:heading|text|title|description)\\":\\"((?:[^"\\]|\\\\.){25,600}?)\\"', h)
        return " ".join(x for b in bits for x in b if x)
    pages = [(c, u, text(u)[:1500]) for c, u in urls]
    pages = [p for p in pages if len(p[2]) > 200]
    out = []
    for i in range(0, len(pages), 10):
        part = pages[i:i + 10]
        txt = "\n\n".join(f"[{k}] {c} story {u}\n{t}" for k, (c, u, t) in enumerate(part))
        r = llm.ask(f"competitor_sitemap_{hashlib.sha1(txt.encode()).hexdigest()[:12]}",
                    "Each block is a customer story page from an inference provider. For each, name the customer company it is "
                    "about, its root domain if the page or your knowledge makes it certain, the workload the provider says it "
                    "powers (<=12 words), and the publish month if the page shows one. Skip pages that aren't about one named "
                    "customer (index pages, partner pages, events).\nReturn a JSON array only: [{\"k\": n, \"customer\": \"...\", "
                    "\"customer_domain\": \"...\" | null, \"workload\": \"...\", \"published\": \"YYYY-MM\" | null}]\n\n" + txt,
                    tools=(), timeout=300) or []
        for x in r if isinstance(r, list) else []:
            k = x.get("k")
            if isinstance(k, int) and 0 <= k < len(part) and x.get("customer"):
                out.append({"customer": x["customer"], "customer_domain": x.get("customer_domain"), "workload": x.get("workload"),
                            "published": x.get("published"), "source": part[k][1], "competitor": part[k][0], "found_by": "sitemap"})
    return out


def named(r):
    """Code check: the story's URL path or the page itself names the customer. A row that fails never reaches scoring."""
    toks = {re.sub(r"\s*\(.*\)", "", r["customer"]).strip().lower()} | ({r["customer_domain"].split(".")[0].lower()} if r.get("customer_domain") else set())
    toks = {t for t in toks if len(t) >= 3 and not t.startswith("unnamed")}
    path = r["source"].lower()
    if any(t.replace(" ", "-") in path or t.replace(" ", "") in path for t in toks):
        return True
    from src_enrich import page_text
    t = page_text(r["source"]) or ""
    return any(re.search(rf"(?<![a-z0-9]){re.escape(x)}(?![a-z0-9])", t) for x in toks)


def run():
    with ThreadPoolExecutor(max_workers=5) as ex:
        res = [r for rows in ex.map(lambda kv: one(*kv), COMPETITORS.items()) for r in rows]
    have = {r["source"].rstrip("/") for r in res}
    res += sitemap_stories(have)
    with ThreadPoolExecutor(max_workers=12) as ex:
        ok = list(ex.map(named, res))
    from common import load
    n = lambda x: re.sub(r"[^a-z0-9]", "", re.sub(r"\s*\(.*\)", "", x or "").lower())
    cust = {n(c["name"]): c["domain"] for c in (load("customers.json", {}) or {}).get("customers", [])}
    for r in res:  # a Fireworks customer named on another site keeps the domain we already know it by (notion.com -> notion.so)
        r["customer_domain"] = cust.get(n(r["customer"]), r.get("customer_domain"))
    dropped = [r["customer"] for r, k in zip(res, ok) if not k]
    res = [r for r, k in zip(res, ok) if k]
    save(RAW / "competitors.json", res)
    print(f"[competitors] {len(res)} named competitor customers across {len(COMPETITORS)} competitors; "
          f"{len(dropped)} dropped (page doesn't name them): {', '.join(dropped[:12])}")
    return res


if __name__ == "__main__":
    for r in run():
        print(f"{r['competitor']:12} {r['customer'][:28]:28} {r.get('workload', '')[:50]:50} {r['source'][:60]}")
