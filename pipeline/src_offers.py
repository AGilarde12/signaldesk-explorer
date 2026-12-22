"""Which models does the account let its own users pick? Read from its docs (llms.txt index, then common model pages).

A model picker says how much of the product already runs on open models, and which ones: an account that offers
Qwen, Kimi or DeepSeek to its users is serving them somewhere today, so Fireworks is a provider swap, not a migration.
A page counts as a picker only when it names 3+ model families and reads like a choice ("select", "available models",
"supported models", "choose"). Every family carries the words around it and the URL.
Context only: never scored. Output: data/raw/offers.json keyed by domain: {"url", "open": {...}, "closed": {...}}.
"""
import re
from concurrent.futures import ThreadPoolExecutor

from common import RAW, SITE, fetch, load, save, strip_html

OPEN = {
    "Llama": r"\bllama[- ]?(\d|guard|3|4)", "Qwen": r"\bqwen", "DeepSeek": r"\bdeep ?seek", "Kimi": r"\bkimi[- ]?k\d|\bkimi\b",
    "GLM": r"\bglm[- ]?\d", "Mistral": r"\bmistral (large|medium|small)|\bmixtral|\bcodestral|\bdevstral|\bmagistral", "gpt-oss": r"\bgpt[- ]oss",
    "Gemma": r"\bgemma[- ]?\d", "MiniMax": r"\bminimax[- ]?m\d", "Nemotron": r"\bnemotron", "Phi": r"\bphi[- ]?[34]\b",
}
CLOSED = {
    "GPT": r"\bgpt[- ]?(4|5)|\bo[134](-mini|-pro)?\b", "Claude": r"\bclaude\b|\b(sonnet|opus|haiku) [34]", "Gemini": r"\bgemini[- ]?\d",
    "Grok": r"\bgrok[- ]?\d",
}
PICKER = re.compile(r"select (a|the|your)? ?model|model (selector|picker|selection)|choose (a|the|your|which|between)? ?models?|"
                    r"available models|supported models|models? (we|you can) (support|use|choose)|switch (between )?models|list of models", re.I)
# a page about competing products or benchmarks is not a picker
NOT_PICKER = re.compile(r"leaderboard|benchmark results|vs\.? |alternatives? to|compare (models|llms)", re.I)
GUESS = ["https://docs.{d}/models", "https://docs.{d}/supported-models", "https://docs.{d}/en/models", "https://{d}/docs/models",
         "https://docs.{d}/docs/models", "https://{d}/docs/supported-models", "https://docs.{d}/available-models", "https://{d}/models"]


def text(u):
    h = fetch(u, as_json=False, ttl_hours=168, timeout=10) or ""
    return " ".join(strip_html(h).split()) if len(h) > 500 else ""


def candidates(dom):
    urls = []
    for idx in (f"https://{dom}/llms.txt", f"https://docs.{dom}/llms.txt"):
        body = fetch(idx, as_json=False, ttl_hours=168, timeout=10) or ""
        if body.lstrip().startswith("<"):
            continue  # an HTML 404 page, not an llms.txt
        urls += [u.rstrip(").,") for u in re.findall(r"https?://[^\s)\]]+", body)
                 if re.search(r"model", u.split("//", 1)[-1].split("/", 1)[-1], re.I) and dom in u][:6]
    return urls + [g.format(d=dom) for g in GUESS]


def read(t, url):
    found = {"open": {}, "closed": {}}
    for kind, fams in (("open", OPEN), ("closed", CLOSED)):
        for fam, rx in fams.items():
            m = re.search(rx, t, re.I)
            if m:
                found[kind][fam] = {"quote": t[max(0, m.start() - 60):m.end() + 60].strip(), "url": url}
    return found


def one(dom):
    for u in candidates(dom):
        if re.search(r"/(blog|guides?|posts?|articles?|news)/", u, re.I):
            continue  # a post that discusses models is not the product's picker
        t = text(u)
        if not t or not PICKER.search(t) or NOT_PICKER.search(t[:2000]):
            continue
        f = read(t, u)
        if len(f["open"]) + len(f["closed"]) >= 3:
            return dom, {"url": u, **f}
    return dom, None


def run():
    doms = sorted({a["domain"] for a in load(SITE / "app.json")["accounts"] if a.get("domain") and "." in a["domain"]})
    with ThreadPoolExecutor(16) as ex:
        out = {d: r for d, r in ex.map(one, doms) if r}
    save(RAW / "offers.json", out)
    from collections import Counter
    print(f"[offers] {len(doms)} domains; {len(out)} model pickers; with open models {sum(1 for r in out.values() if r['open'])}; "
          f"open families {dict(Counter(k for r in out.values() for k in r['open']).most_common(12))}")


if __name__ == "__main__":
    run()
