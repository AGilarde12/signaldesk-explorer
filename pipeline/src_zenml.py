"""ZenML LLMOps Database: about 2,200 write-ups of companies running LLMs in production, each linking its original source
(the company's engineering blog, a talk, a paper). A write-up that names an open model or a self-hosted serving engine is
evidence that the company runs open models in production. Code finds that sentence on the page and keeps it as the
quote. Sonnet + web search turns each company name into its root domain and says what kind of organization it is.
Code checks the domain is live, then keeps only companies that build products (not clouds, labs, vendors, universities).

  python3 pipeline/src_zenml.py      # writes data/raw/zenml.json
"""
import hashlib
import html as H
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import llm
from common import RAW, fetch, load, save

SITEMAP = "https://www.zenml.io/sitemap-0.xml"
OPEN = re.compile(r"\b(llama[- ]?\d[\w.]*|code ?llama|qwen[\w.-]*|deepseek[\w.-]*|mistral(?! ai\b)[\w.-]*|mixtral[\w.-]*|gemma[\w.-]*|"
                  r"kimi[\w.-]*|gpt-oss[\w.-]*|nemotron[\w.-]*|minimax[\w.-]*|glm-?\d[\w.]*|phi-\d[\w.]*|starcoder\w*|falcon-?\d+\w*|"
                  r"vllm|sglang|tensorrt-llm|text generation inference|llama\.cpp|ollama|open[- ]weights?|open[- ]source (?:llm|model|language model)s?|"
                  r"self-host(?:ed|ing)? (?:llm|model|language model)s?)\b", re.I)
SERVING = re.compile(r"vllm|sglang|tensorrt-llm|text generation inference|llama\.cpp|ollama|self-host", re.I)
KINDS = ("product_company", "ai_vendor", "cloud", "model_lab", "consultancy", "academic", "government", "unclear")


def pages():
    xml = fetch(SITEMAP, as_json=False, ttl_hours=24 * 7) or ""
    return sorted(set(u for u in re.findall(r"<loc>([^<]+)</loc>", xml) if "/llmops-database/" in u and u.rstrip("/").count("/") == 4))


def text_of(h):
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", h, flags=re.S | re.I)
    return re.sub(r"\s+", " ", H.unescape(re.sub(r"<[^>]+>", " ", t))).strip()


def one(url):
    h = fetch(url, as_json=False, ttl_hours=24 * 30) or ""
    m = re.search(r"<title>([^<]+)</title>", h)
    if not m:
        return None
    title = H.unescape(m.group(1)).replace(" - ZenML LLMOps Database", "")
    if ":" not in title:
        return None
    company, topic = (s.strip() for s in title.split(":", 1))
    src = re.search(r'href="([^"]+)"[^>]*data-analytics="Database-Entry-Source"', h)
    year = re.search(r"&middot;</span><span[^>]*>(\d{4})</span>", h)
    t = text_of(h)
    if " Summary " not in t or " More like this " not in t:
        return None
    body = t[t.find(" Summary ") + 9:t.find(" More like this ")]
    body = re.sub(r" In Production Four .*? On this page (?:\w+ ){0,40}?Overview ", " ", body, count=1)  # newsletter box, tag list, contents
    body = re.sub(r" On this page 01 .*$", "", body)
    sents = re.split(r"(?<=[.!?])\s+", body)
    hit = [s for s in sents if OPEN.search(s) and "zenml" not in s.lower()]
    if not hit:
        return None
    return {"company": company, "topic": topic, "year": int(year.group(1)) if year else None, "url": url,
            "source": H.unescape(src.group(1)) if src else None, "sentences": [x[:320] for x in hit[:5]], "summary": body[:500]}


RESOLVE = """Each block is a company named in write-ups about production LLM use (case studies, engineering blog posts): the source
link, a one-line summary, and numbered sentences from the write-ups. For each company give its official root domain, what
kind of organization it is, and the number of the sentence that shows THIS company itself runs, fine-tunes or self-hosts an
open-weight model in its own product (null if none does: a model named as a competitor, an option it rejected, or a
vendor's product doesn't count).

{rows}

Kinds: product_company (sells a product or service to its own customers and uses LLMs inside it: a bank, marketplace,
SaaS, consumer app, AI startup), ai_vendor (sells AI or LLMOps tooling, inference, serving or GPUs to other companies),
cloud (AWS, Azure, GCP and the like), model_lab (trains frontier or open models as its main business), consultancy,
academic, government, unclear.
Return a JSON array, one object per company, same order: [{{"i": n, "kind": "...", "name": "clean company name", "domain": "root domain" | null, "uses": "s<k>" | null}}]
Domain only if you're confident it's this company. Never invent one."""


def resolve(rows, key="zenml_resolve_v1"):
    out = {}
    batches = [rows[i:i + 15] for i in range(0, len(rows), 15)]

    def go(b):
        txt = "\n\n".join(f'{i}. "{r["company"]}" source={r.get("source") or "none"} :: {r["summary"][:140]}\n' +
                           "\n".join(f"   s{k}: {x}" for k, x in enumerate(r["sentences"])) for i, r in enumerate(b))
        res = llm.ask(f"{key}_{hashlib.sha1(txt.encode()).hexdigest()[:12]}", RESOLVE.format(rows=txt), tools=("WebSearch",), timeout=600) or []
        return b, res if isinstance(res, list) else []

    with ThreadPoolExecutor(6) as ex:
        for b, res in ex.map(go, batches):
            for x in res:
                i = x.get("i")
                if isinstance(i, int) and 0 <= i < len(b):
                    out[b[i]["company"]] = x
    return out


def judge(rows, key="zenml_resolve_v1"):
    """rows: one per page, each with company, url, source, summary and the sentences that name an open model.
    Returns (kept rows, {company: why dropped}). Shared by every source that reads write-ups (src_engblogs too)."""
    names = {}
    for r in sorted(rows, key=lambda r: -(r["year"] or 0)):
        c = names.setdefault(r["company"], {**r, "sentences": [], "from": []})
        for x in r["sentences"]:
            if len(c["sentences"]) < 6:
                c["sentences"].append(x)
                c["from"].append(r)
    ids = resolve(list(names.values()), key)
    nb = (load("not_buyers.json", {}) or {}).get("accounts", {})
    C = (load("customers.json", {}) or {}).get("customers", [])
    n = lambda x: re.sub(r"[^a-z0-9]", "", (x or "").lower())
    cust = {c["domain"] for c in C} | {n(c["name"]) for c in C}
    live = {}

    def alive(d):
        """The domain answers over HTTPS. Big sites refuse bots with a 403, which still proves the site exists."""
        import urllib.error
        import urllib.request
        if d not in live:
            live[d] = bool(fetch(f"https://{d}", ttl_hours=168, as_json=False, timeout=10))
            for u in ([] if live[d] else [f"https://{d}", f"https://www.{d}"]):
                try:
                    urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=10)
                    live[d] = True
                except urllib.error.HTTPError as e:
                    live[d] = e.code < 500
                except Exception:
                    continue
                break
        return live[d]

    keep, why = [], {}
    for c in names.values():
        x = ids.get(c["company"]) or {}
        d = (x.get("domain") or "").lower().strip().removeprefix("www.")
        k = int(m.group(1)) if (m := re.fullmatch(r"s?(\d+)", str(x.get("uses") or ""))) else None
        src = c["from"][k] if k is not None and k < len(c["from"]) else None
        r = {**(src or c), "kind": x.get("kind") or "unclear", "name": x.get("name") or c["company"], "domain": d or None,
             "quote": c["sentences"][k] if src else None}
        r.pop("sentences", None); r.pop("from", None); r.pop("check_url", None)
        if src and r["quote"] not in text_of(fetch(src.get("check_url") or src["url"], as_json=False, ttl_hours=24 * 30) or ""):
            r["quote"] = None  # the sentence has to be on the page we link
        if not r["quote"]:
            why[c["company"]] = "no sentence shows it runs an open model"
        elif r["kind"] != "product_company":
            why[r["company"]] = r["kind"]
        elif not d or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", d):
            why[r["company"]] = "no domain"
        elif d in nb or d in cust or n(r["name"]) in cust:
            why[r["company"]] = "not a buyer" if d in nb else "already a customer"
        elif not alive(d):
            why[r["company"]] = "domain not live"
        else:
            r["self_hosts"] = bool(SERVING.search(r["quote"]))
            keep.append(r)
    return keep, why


def run():
    urls = pages()
    with ThreadPoolExecutor(12) as ex:
        rows = [r for r in ex.map(one, urls) if r and (r["year"] or 0) >= 2024]
    keep, why = judge(rows)
    save(RAW / "zenml.json", {"rows": keep, "dropped": why, "pages": len(urls), "matched": len(rows)})
    from collections import Counter
    print(f"[zenml] {len(urls)} case studies; {len(rows)} since 2024 name an open model or serving engine; "
          f"{len({r['domain'] for r in keep})} product companies kept; dropped {dict(Counter(why.values()))}")
    return keep


if __name__ == "__main__":
    for r in run()[:40]:
        print(f"{r['name'][:28]:28} {r['domain']:24} {r['year']} {r['quote'][:70]}")
