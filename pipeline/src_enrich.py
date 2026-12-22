"""Enrichment queue: resolve the Fit inputs we couldn't see, for every account whose ceiling clears the sales cut.
Sonnet + web proposes a yes with a source URL and a verbatim quote; code then fetches the page and only accepts the
yes if the quote is really on it. No quote match -> the input stays unknown. The agent can never set a "no".
Output: data/raw/enrich.json keyed by domain: {input: {"state": "yes", "quote", "url", "checked": bool}}.
"""
import html
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, SITE, fetch, load, save

V = "enrich_v1"
RULES = {
    "pays_inference": ("Does {name} pay for hosted model inference in its own product?",
                       "YES only if a page shows {name}'s product runs on a hosted model API it pays for: the company's own docs, "
                       "engineering blog, changelog, trust/subprocessor page naming an inference provider (OpenAI, Anthropic, Azure OpenAI, "
                       "AWS Bedrock, Google Vertex/Gemini, Together, Fireworks, Groq, Baseten, Replicate, Mistral, Cohere), or that provider's "
                       "customer story naming {name}. NOT enough: a job post, a 'bring your own key' feature (users pay), an integration listing."),
    "open_models": ("Does {name} run open-weight models?",
                    "YES only if a page shows {name} uses an open-weight model (Llama, Qwen, DeepSeek, Mistral/Mixtral, Gemma, GLM, Kimi, "
                    "gpt-oss, Phi, Whisper) in its product or publishes fine-tunes of one, or self-hosts with vLLM / SGLang / TGI / TensorRT-LLM."),
}


def page_text(url):
    if not re.match(r"^https?://", url or ""):
        return ""  # only web pages count as sources (never file:// or other schemes an agent might return)
    body = fetch(url, as_json=False, ttl_hours=72) or ""
    body = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", body)
    t = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split()).lower()
    return t if len(t) >= 300 else (rendered(url) or t)


def rendered(url):
    """Client-rendered pages come back near-empty to a plain GET: read them as a browser renders them (cached a week)."""
    import hashlib, subprocess, time
    from common import RAW
    f = RAW / "rendered" / (hashlib.sha1(url.encode()).hexdigest() + ".txt")
    if f.exists() and time.time() - f.stat().st_mtime < 7 * 86400:
        return f.read_text()
    if re.search(r"linkedin\.com", url, re.I):
        return ""
    try:
        dom = subprocess.run(["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "--headless=new", "--disable-gpu",
                              "--virtual-time-budget=8000", "--dump-dom", url], capture_output=True, text=True, timeout=60).stdout
    except Exception:
        return ""
    dom = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", dom)
    t = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", dom)).split()).lower()
    f.parent.mkdir(exist_ok=True)
    f.write_text(t)
    return t


def quote_on_page(q, url):
    """Code check: at least one 6-word run of the quote appears on the fetched page."""
    words = re.findall(r"[a-z0-9]+", (q or "").lower())
    text = " ".join(re.findall(r"[a-z0-9]+", page_text(url)))
    if len(words) < 4 or not text:
        return False
    n = min(6, len(words))
    return any(" ".join(words[i:i + n]) in text for i in range(len(words) - n + 1))


def one(a, todo):
    asks = "\n".join(f"- {k}: {RULES[k][0].format(name=a['name'])} {RULES[k][1].format(name=a['name'])}" for k in todo)
    prompt = f"""Company: {a['name']} ({a['domain']}). {(a.get('description') or '')[:200]}
Answer each question from public pages you actually open:
{asks}
For a YES, give the page URL and a verbatim quote (8-30 words, copied exactly) from that page that proves it.
If you can't find proof, answer "unknown". Never answer "no".
Return JSON only: {{{", ".join(f'"{k}": {{"state": "yes|unknown", "url": "...", "quote": "..."}}' for k in todo)}}}"""
    r = llm.ask(f"{V}_{a['domain'].replace('/', '_')}", prompt, timeout=480) or {}
    out = {}
    for k in todo:
        x = r.get(k) if isinstance(r, dict) else None
        if isinstance(x, dict) and x.get("state") == "yes" and x.get("url") and x.get("quote"):
            out[k] = {"state": "yes", "url": x["url"], "quote": x["quote"][:240], "checked": quote_on_page(x["quote"], x["url"])}
    return a["domain"], out


def run(limit=None):
    app = load(SITE / "app.json")
    cut = app["scoring"]["fit_cut"]
    targets = []
    for a in app["accounts"]:
        if not a.get("domain") or a.get("existing_customer") or a["fit"] >= cut or a["fit_ceiling"] < cut:
            continue
        todo = [k for k in RULES if a["inputs"][k]["state"] == "unknown"]
        if todo:
            targets.append((a, todo))
    targets.sort(key=lambda t: -t[0]["fit"])
    targets = targets[:limit] if limit else targets
    prev = load(RAW / "enrich.json", {}) or {}
    with ThreadPoolExecutor(6) as ex:
        for dom, res in ex.map(lambda t: one(*t), targets):
            prev[dom] = {**(prev.get(dom) or {}), **res}  # merge: a later run that asks fewer questions must not erase earlier proof
            save(RAW / "enrich.json", prev)
    yes = sum(1 for v in prev.values() for x in v.values() if x["checked"])
    claimed = sum(len(v) for v in prev.values())
    print(f"[enrich] {len(targets)} accounts asked; {claimed} yes claims, {yes} passed the quote check")


def rebuild():
    """Rebuild enrich.json from every cached agent answer, re-running the code quote check on each claimed yes."""
    import glob
    import os
    out = {}
    for f in glob.glob(str(RAW / "llm" / f"{V}_*.json")):
        dom = os.path.basename(f)[len(V) + 1:-5]
        r = json.loads(open(f).read() or "{}")
        for k, x in (r.items() if isinstance(r, dict) else []):
            if k in RULES and isinstance(x, dict) and x.get("state") == "yes" and x.get("url") and x.get("quote"):
                out.setdefault(dom, {})[k] = {"state": "yes", "url": x["url"], "quote": x["quote"][:240], "checked": quote_on_page(x["quote"], x["url"])}
    save(RAW / "enrich.json", out)
    print(f"[enrich] rebuilt from cache: {sum(len(v) for v in out.values())} yes claims, {sum(1 for v in out.values() for x in v.values() if x['checked'])} checked")


if __name__ == "__main__":
    if sys.argv[1:] == ["--rebuild"]:
        rebuild()
        sys.exit()
    run(int(sys.argv[1]) if len(sys.argv) > 1 else None)
