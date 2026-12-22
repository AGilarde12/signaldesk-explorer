"""Website map for every account with a domain: what the company's own site says about its AI stack and its stage.

Per domain (stdlib only, cached, ~6 requests):
  - sitemap.xml (+ one level of sitemap index): page count and which sections exist (pricing, enterprise, careers,
    changelog, docs, security/trust, blog). Changelog/blog lastmod = shipping velocity.
  - homepage, /pricing, /enterprise, /security|/trust, /llms.txt: provider + model names mentioned, compliance claims,
    paid plans, "contact sales".
Output: data/raw/site.json keyed by domain. Facts only; every fact carries the URL it came from.
"""
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from common import RAW, fetch, load, save, strip_html

PROVIDERS = {
    "openai": r"\bopenai\b|\bgpt-?[345o]", "anthropic": r"\banthropic\b|\bclaude\b", "google": r"\bgemini\b",
    "fireworks": r"fireworks\.ai|fireworks ai", "together": r"together\.ai|together ai", "groq": r"\bgroq\b",
    "deepinfra": r"deepinfra", "baseten": r"baseten", "replicate": r"replicate\.com", "openrouter": r"openrouter",
    "aws_bedrock": r"bedrock", "azure_openai": r"azure openai",
}
OPEN_MODELS = r"\b(llama|mistral|mixtral|qwen|deepseek|gemma|kimi|glm-?\d|mimo|phi-?\d|gpt-oss|nemotron|minimax)\b"
COMPLIANCE = {"soc2": r"soc ?2", "hipaa": r"\bhipaa\b", "gdpr": r"\bgdpr\b", "iso27001": r"iso ?27001"}
SECTIONS = {"pricing": r"/pricing", "enterprise": r"/enterprise", "careers": r"/(careers|jobs)\b", "docs": r"/docs\b|docs\.",
            "changelog": r"/(changelog|release-notes|updates)\b", "security": r"/(security|trust)\b", "blog": r"/blog\b",
            "api": r"/api\b|/developers?\b", "models": r"/models?\b"}
NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


def sitemap(domain):
    urls = []
    body = fetch(f"https://{domain}/sitemap.xml", ttl_hours=168, as_json=False, timeout=12) or ""
    try:
        root = ET.fromstring(body.strip().encode()) if body.strip().startswith("<") else None
    except ET.ParseError:
        root = None
    if root is None:
        return urls
    if root.tag.endswith("sitemapindex"):
        for sm in [e.text for e in root.iter(NS + "loc")][:6]:
            b = fetch(sm.strip(), ttl_hours=168, as_json=False, timeout=12) or ""
            try:
                r = ET.fromstring(b.strip().encode())
            except ET.ParseError:
                continue
            urls += [(u.findtext(NS + "loc") or "", u.findtext(NS + "lastmod") or "") for u in r.iter(NS + "url")]
    else:
        urls = [(u.findtext(NS + "loc") or "", u.findtext(NS + "lastmod") or "") for u in root.iter(NS + "url")]
    return [(u.strip(), m.strip()[:10]) for u, m in urls if u]


def one(domain):
    out = {"domain": domain, "pages": 0, "sections": {}, "providers": {}, "open_models": [], "compliance": {},
           "contact_sales": None, "paid_plans": None, "llms_txt": False, "last_ship": None, "scanned_at": datetime.now(timezone.utc).isoformat()[:10]}
    sm = sitemap(domain)
    out["pages"] = len(sm)
    for name, rx in SECTIONS.items():
        hits = [(u, m) for u, m in sm if re.search(rx, u, re.I)]
        if hits:
            out["sections"][name] = {"n": len(hits), "url": hits[0][0]}
    ship = sorted([m for u, m in sm if re.search(r"/(changelog|release|blog|updates)", u, re.I) and m], reverse=True)
    out["last_ship"] = ship[0] if ship else None
    pages = {"home": f"https://{domain}/"}
    for k in ("pricing", "enterprise", "security"):
        pages[k] = out["sections"].get(k, {}).get("url") or f"https://{domain}/{k}"
    txt = fetch(f"https://{domain}/llms.txt", ttl_hours=168, as_json=False, timeout=10) or ""
    if txt and not txt.lstrip().startswith("<"):
        out["llms_txt"] = True
        pages["llms.txt"] = None
        body = {"llms.txt": txt[:20000]}
    else:
        body = {}
    for k, u in pages.items():
        if u:
            h = fetch(u, ttl_hours=168, as_json=False, timeout=12) or ""
            body[k] = strip_html(h)[:40000] if h else ""
    out["excerpt"] = {k: re.sub(r"\s+", " ", t)[:1800] for k, t in body.items() if t}
    for k, t in body.items():
        url = pages.get(k) or f"https://{domain}/llms.txt"
        low = t.lower()
        for p, rx in PROVIDERS.items():
            m = re.search(rx, low)
            if m and p not in out["providers"]:
                s = max(0, m.start() - 80)
                out["providers"][p] = {"url": url, "quote": t[s:m.end() + 80].strip()}
        for mm in re.finditer(OPEN_MODELS, low):
            m = mm.group(1)
            if m in out["open_models"]:
                continue
            ctx = t[max(0, mm.start() - 90):mm.end() + 90]
            # an open model the product runs or offers, not a framework (LlamaIndex, LlamaParse), Ollama, or a comparison
            if re.search(r"llama ?(index|parse|cloud|hub)|ollama|\bvs\.?\b|alternative|benchmark|leaderboard", ctx, re.I):
                continue
            after = low[mm.end():mm.end() + 14]
            # a coding-agent tool ("Kimi Code", "Qwen Code", "Mistral Vibe"), a project (llama.cpp), an answer engine a GEO tool
            # tracks, a share button ("Ask AI about us"), or a pricing-directory link is not a model the product runs
            if re.match(r"[-\s]*(code|cli|vibe|harness|\.cpp|\(dsh\))", after) or re.search(
                    r"ask ai about|summari[sz]e (with|in)|ai overviews|ai mode|answer engines?|visibility|models and api pricing|coding agents?:|/compare/|best ide for|your own (accounts|api keys?|keys?)|api keys?,? including", ctx, re.I):
                continue
            if not re.search(r"model|power|run|serv|support|available|choose|pick|switch|fine-?tun|hosted|inference|built on|uses?\b|llm", ctx, re.I):
                continue
            out["open_models"].append(m)
            out.setdefault("open_model_quotes", {})[m] = {"quote": re.sub(r"\s+", " ", ctx).strip(), "url": url}
        for c, rx in COMPLIANCE.items():
            if re.search(rx, low) and c not in out["compliance"]:
                out["compliance"][c] = url
        if out["contact_sales"] is None and re.search(r"contact sales|talk to sales|book a demo|request a demo", low):
            out["contact_sales"] = url
        if k == "pricing" and re.search(r"\$\s?\d+\s?(/|per)\s?(mo|month|user|seat)", low):
            out["paid_plans"] = url
    return out


def run():
    accts = load(RAW / "accounts_domains.json", None)
    if accts is None:
        import json
        from common import SITE
        d = json.loads((SITE / "data.json").read_text())
        accts = sorted({a["domain"] for a in d["accounts"] if a.get("domain")})
    with ThreadPoolExecutor(12) as ex:
        res = list(ex.map(one, accts))
    out = {r["domain"]: r for r in res}
    save(RAW / "site.json", out)
    n = lambda f: sum(1 for r in res if f(r))
    print(f"[site] {len(res)} domains: sitemap {n(lambda r: r['pages'])}, names a provider {n(lambda r: r['providers'])}, "
          f"open models {n(lambda r: r['open_models'])}, SOC2 {n(lambda r: 'soc2' in r['compliance'])}, "
          f"contact sales {n(lambda r: r['contact_sales'])}, llms.txt {n(lambda r: r['llms_txt'])}")
    return out


if __name__ == "__main__":
    run()
