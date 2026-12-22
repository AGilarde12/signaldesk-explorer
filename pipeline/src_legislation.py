"""Regulatory triggers. Laws and rules create deadlines, and deadlines create buying windows.

The Fireworks-specific angle: open-weight models from Chinese labs (DeepSeek, Kimi, Qwen, GLM, MiniMax) dominate
open-model token share. Rules restricting Chinese-hosted AI services (federal DeepSeek removal orders, state device
bans, procurement rules) hit companies calling those labs' *own APIs*, but not the weights served from US infra.
"Same model, US-hosted, SOC 2/HIPAA, zero data retention" is the pitch. Health and finance AI rules push the same way.

Sources: Federal Register API (official, no key) + one cited Sonnet sweep of state/federal bills (cached).
"""
import json

import llm
from common import RAW, fetch, save

FR_QUERIES = [
    {"q": "DeepSeek", "theme": "cn_models"},
    {"q": "\"foreign adversary\" \"artificial intelligence\"", "theme": "cn_models"},
    {"q": "\"covered AI\" OR \"covered application\" artificial intelligence", "theme": "cn_models"},
    {"q": "\"artificial intelligence\" \"protected health information\"", "theme": "health"},
    {"q": "\"artificial intelligence\" \"clinical decision support\"", "theme": "health"},
    {"q": "\"artificial intelligence\" \"model risk\" OR \"predictive data analytics\"", "theme": "finance"},
    {"q": "\"artificial intelligence\" procurement \"data residency\" OR \"data localization\"", "theme": "data_control"},
]
THEMES = {
    "cn_models": {"label": "Chinese-lab model restrictions",
                  "play": "Same open weights, US-hosted on Fireworks. Keep DeepSeek/Kimi/Qwen quality without the compliance risk.",
                  "exposed": "Apps whose OpenRouter traffic is mostly Chinese-lab models"},
    "health": {"label": "Health AI / PHI rules",
               "play": "HIPAA-eligible, zero-retention inference + fine-tuning on de-identified data in a dedicated deployment.",
               "exposed": "Health AI apps and anyone serving clinical text"},
    "finance": {"label": "Financial-services AI rules",
                "play": "Dedicated deployments with pinned model versions for model-risk management and audit.",
                "exposed": "Fintech and banks running LLMs (e.g. engineers on vLLM issues)"},
    "companion": {"label": "AI companion / mental-health chatbot laws",
                  "play": "Fine-tuned safety + crisis-detection classifiers served next to the main model, same latency budget.",
                  "exposed": "Roleplay / companion apps on OpenRouter (heavy open-model users)"},
    "data_control": {"label": "Data residency / procurement",
                     "play": "Dedicated / BYOC deployments with region pinning.",
                     "exposed": "Gov-adjacent and regulated buyers"},
}


def federal_register(since="2026-01-01"):
    docs = {}
    for fq in FR_QUERIES:
        q = fq["q"].replace(" ", "+").replace('"', "%22")
        d = fetch("https://www.federalregister.gov/api/v1/documents.json?per_page=8&order=relevance"
                  f"&conditions%5Bterm%5D={q}&conditions%5Bpublication_date%5D%5Bgte%5D={since}"
                  "&fields%5B%5D=title&fields%5B%5D=publication_date&fields%5B%5D=type&fields%5B%5D=html_url"
                  "&fields%5B%5D=abstract&fields%5B%5D=agencies&fields%5B%5D=document_number"
                  "&fields%5B%5D=comments_close_on&fields%5B%5D=effective_on", ttl_hours=24) or {}
        for r in d.get("results", []):
            docs.setdefault(r["document_number"], {
                "title": r["title"], "date": r["publication_date"], "type": r["type"], "url": r["html_url"],
                "abstract": (r.get("abstract") or "")[:500], "agency": ", ".join(a.get("name", "") for a in r.get("agencies", [])),
                "comments_close": r.get("comments_close_on"), "effective": r.get("effective_on"),
                "theme": fq["theme"], "source": "Federal Register"})
    return list(docs.values())


def bills_sweep():
    prompt = """Find 2025-2026 US federal and state bills, enacted laws, executive orders and agency actions that
(a) restrict or ban AI models/apps from Chinese developers (DeepSeek, Qwen/Alibaba, Kimi/Moonshot, etc.) on devices, in
procurement or in data flows, or (b) impose rules on AI handling health or financial data, or (c) require AI data
residency. Prioritize items with a near-term effective date or deadline. Up to 20 items. Only real items you can cite.

Return a JSON array only: [{"title": "...", "jurisdiction": "US federal | <State>", "status": "introduced | passed | enacted | in effect | order issued",
"date": "YYYY-MM-DD or YYYY-MM", "effective": "YYYY-MM-DD or null", "theme": "cn_models | health | finance | data_control",
"summary": "<=30 words, what it does", "source": "url"}]"""
    rows = llm.ask("legislation_sweep", prompt) or []
    return [dict(r, source_type="research") for r in rows if isinstance(r, dict) and r.get("source")]


AI_RX = __import__("re").compile(r"artificial intelligence|\\bAI\\b|deepseek|machine learning|algorithm|chatbot|large language", 2)
COMPANION_RX = __import__("re").compile(r"chatbot|companion|mental health", 2)


def run():
    fr = [d for d in federal_register() if AI_RX.search(d["title"] + " " + d["abstract"])]
    bills = bills_sweep()
    for b in bills:
        if COMPANION_RX.search(b.get("title", "") + " " + b.get("summary", "")):
            b["theme"] = "companion"
    out = {"themes": THEMES, "federal_register": fr, "bills": bills}
    save(RAW / "legislation.json", out)
    print(f"[legislation] {len(fr)} Federal Register docs, {len(bills)} cited bills/actions")
    return out


if __name__ == "__main__":
    o = run()
    for r in sorted(o["federal_register"], key=lambda r: r["date"], reverse=True)[:15]:
        print(r["date"], r["theme"], "|", r["type"], "|", r["title"][:90])
    print("---")
    for b in o["bills"]:
        print(b.get("date"), b.get("jurisdiction"), b.get("status"), "|", b["title"][:80])
