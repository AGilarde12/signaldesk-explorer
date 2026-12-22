"""Who does each account already pay for AI? Read its own legal pages.

SaaS companies have to list their subprocessors (GDPR Art. 28), and AI vendors show up there by name:
"OpenAI, L.L.C. — LLM inference — USA". That beats any intent vendor: it is the company's own statement of its stack,
it names the incumbent we'd displace, and the page's "last updated" date tells us when they added one.

Per domain (stdlib, cached): sitemap URLs matching subprocessor/sub-processor/vendors, plus the usual paths
(/subprocessors, /legal/subprocessors, /trust/subprocessors, /privacy). Output: data/raw/vendors.json keyed by domain.
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor

from common import RAW, SITE, fetch, load, save, strip_html

AI = {
    "OpenAI": r"\bopenai\b", "Anthropic": r"\banthropic\b", "Google Gemini / Vertex AI": r"\bvertex ai\b|\bgemini\b",
    "Azure OpenAI": r"azure openai", "AWS Bedrock": r"\bbedrock\b", "Fireworks": r"fireworks(\.ai| ai)",
    "Together AI": r"together(\.ai| ai| computer)", "Groq": r"\bgroq\b", "DeepInfra": r"deepinfra",
    "Baseten": r"\bbaseten\b", "Modal": r"\bmodal labs\b", "Replicate": r"replicate\.com|replicate,? inc|replicate (api|platform|inference)", "Mistral": r"\bmistral ai\b",
    "Cohere": r"\bcohere\b", "OpenRouter": r"openrouter", "Perplexity": r"perplexity ai", "xAI": r"\bxai\b|x\.ai",
}
COMPETITOR = {"Together AI", "Groq", "DeepInfra", "Baseten", "Modal", "Replicate", "OpenRouter"}
CLOSED = {"OpenAI", "Anthropic", "Google Gemini / Vertex AI", "Azure OpenAI", "AWS Bedrock", "xAI", "Perplexity", "Cohere", "Mistral"}
PATHS = ["/subprocessors", "/legal/subprocessors", "/trust/subprocessors", "/security/subprocessors", "/sub-processors",
         "/legal/sub-processors", "/privacy"]
SUBP = re.compile(r"sub-?processors?|/vendors\b|third-party-services", re.I)
UPDATED = re.compile(r"(last updated|effective|updated)[:\s]+([A-Z][a-z]+ \d{1,2},? \d{4}|\d{4}-\d{2}-\d{2})", re.I)


def one(domain):
    site = load(RAW / "site.json", {}).get(domain) or {}
    cands = []
    sm = fetch(f"https://{domain}/sitemap.xml", ttl_hours=168, as_json=False, timeout=10) or ""
    cands += [u for u in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", sm) if SUBP.search(u)][:3]
    cands += [f"https://{domain}{p}" for p in PATHS]
    # trust centers (SafeBase / Vanta / Drata / Conveyor) publish the same subprocessor lists on their own hosts
    cands += [f"https://trust.{domain}", f"https://trust.{domain}/subprocessors", f"https://{domain}/trust", f"https://security.{domain}/subprocessors",
              f"https://{domain}/legal/trust", f"https://{domain}/dpa"]
    found, seen = {}, set()
    for u in cands:
        if u in seen:
            continue
        seen.add(u)
        h = fetch(u, ttl_hours=168, as_json=False, timeout=10) or ""
        t = re.sub(r"\s+", " ", strip_html(h)) if h else ""
        if len(t) < 400 or not re.search(r"privacy|sub-?processor|personal data", t[:4000] + t[-4000:], re.I):
            continue  # a legal page, not a commit log or marketing page served at the same path
        is_subp = bool(re.search(r"sub-?processor", t, re.I))
        low = t.lower()
        for v, rx in AI.items():
            for m in re.finditer(rx, low):
                s = max(0, m.start() - 70)
                ctx = t[s:m.end() + 90]
                # a vendor relationship is a stated one: "OpenAI ... LLM processing", not footer nav ("OpenRouter Alternatives")
                if re.search(r"alternative|\bvs\.?\b|compare|comparison|integration with|integrations", ctx, re.I):
                    continue
                if not re.search(r"process|sub-?processor|provider|inference|llm|model|ai (features|services)|hosting|service|purpose|location|usa|united states|data", ctx, re.I):
                    continue
                byok = bool(re.search(r"your own (api )?key|bring your own|byok|api keys?|credentials|you (configure|supply|provide|connect)|"
                                     r"your (own )?(provider|keys?|account|plan|subscription)|chatgpt plan|we test|configured (for|by) your", ctx, re.I))
                via = bool(re.search(r"openrouter'?s sub-?processors|via openrouter|through openrouter", ctx, re.I)) and v != "OpenRouter"
                if v not in found:
                    found[v] = {"url": u, "quote": ctx.strip(), "page": "subprocessors" if is_subp else "privacy",
                                "relation": "byok" if byok else "via_gateway" if via else "direct"}
                break
        if is_subp:
            up = UPDATED.search(t)
            if up:
                for v in found.values():
                    v.setdefault("updated", up.group(2))
    if not found:
        return None
    for u in {x["url"] for x in found.values()}:  # one list, one relationship: "OpenAI, Anthropic or xAI, on the key you supply"
        same = [x for x in found.values() if x["url"] == u]
        if sum(x["relation"] == "byok" for x in same) * 2 >= len(same):
            for x in same:
                x["relation"] = "byok"
    return {"domain": domain, "vendors": found,
            "closed": sorted(v for v in found if v in CLOSED),
            "competitors": sorted(v for v in found if v in COMPETITOR and found[v]["relation"] == "direct"),
            "fireworks": "Fireworks" in found}


def run():
    d = json.loads((SITE / "data.json").read_text())
    doms = sorted({a["domain"] for a in d["accounts"] if a.get("domain") and "." in a["domain"]})
    with ThreadPoolExecutor(12) as ex:
        res = [r for r in ex.map(one, doms) if r]
    out = {r["domain"]: r for r in res}
    save(RAW / "vendors.json", out)
    n = lambda f: sum(1 for r in res if f(r))
    print(f"[vendors] {len(doms)} domains, {len(res)} disclose an AI vendor: closed {n(lambda r: r['closed'])}, "
          f"competitor {n(lambda r: r['competitors'])}, Fireworks {n(lambda r: r['fireworks'])}")
    return out


if __name__ == "__main__":
    run()
