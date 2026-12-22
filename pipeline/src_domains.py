"""Domain resolver: an account without a root domain can't be keyed, deduped or written to either CRM.
These come from free-text GitHub 'company' fields ("@UiPath", "Snowflake", "stealth AI"). Sonnet + web search resolves
each to a root domain or says what it is instead (academic, individual, unclear). Code then checks the domain answers
over HTTPS before accepting it. Output: data/raw/domains.json keyed by account key.
"""
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, SITE, fetch, load, save

V = "domains_v1"
ASK = """Resolve each company name below to its official root domain. The names come from GitHub profile 'company' fields
of engineers who filed issues on vLLM/SGLang or engaged with Fireworks AI, so expect real companies, universities,
personal handles and junk. Use web search when you're not certain.

{rows}

Return a JSON array, one object per input, same order:
[{{"key": "...", "kind": "company" | "academic" | "individual" | "unclear", "name": "clean company name" | null,
   "domain": "root domain like snowflake.com" | null, "source": "URL that shows the domain is theirs" | null}}]
Rules: domain only for kind=company and only if you're confident it's the same company (not a namesake). Universities are
academic with domain null. Never invent a domain."""


def run():
    d = load(SITE / "data.json")
    todo = [a for a in d["accounts"] if not a.get("domain")]
    out = load(RAW / "domains.json", {}) or {}
    todo = [a for a in todo if a["key"] not in out]

    def ctx(a):
        ev = [e for v in a["plays"].values() for e in v][:2]
        return f'- key={a["key"]} name="{a["name"]}" context: ' + "; ".join(f'{(e.get("text") or "")[:90]} {e.get("url") or ""}' for e in ev)

    batches = [todo[i:i + 12] for i in range(0, len(todo), 12)]

    def one(b):
        rows = "\n".join(ctx(a) for a in b)
        return llm.ask(f"{V}_{hashlib.sha1(rows.encode()).hexdigest()[:12]}", ASK.format(rows=rows), tools=("WebSearch",), timeout=420) or []

    with ThreadPoolExecutor(7) as ex:
        res = [r for rs in ex.map(one, batches) for r in (rs if isinstance(rs, list) else [])]
    for r in res:
        dom = (r.get("domain") or "").lower().strip().removeprefix("www.")
        ok = r.get("kind") == "company" and re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", dom or "") is not None
        if ok:  # code checks the domain is live before trusting it
            ok = bool(fetch(f"https://{dom}", ttl_hours=168, as_json=False, timeout=10))
        out[r["key"]] = {**r, "domain": dom if ok else None, "live": ok}
    save(RAW / "domains.json", out)
    from collections import Counter
    print(f"[domains] {len(out)} resolved: {Counter(r['kind'] for r in out.values())}, {sum(1 for r in out.values() if r['domain'])} with a live domain")
    return out


ASK2 = """Second pass. A first pass couldn't resolve this company's official website. Try harder, using the context.

Company string (from a GitHub profile 'company' field or a case study): "{name}"
Context: {ctx}

Open the linked GitHub issue or profile if there is one: the person's profile often links the company site, or their
other repos and email domain reveal it. Search the web for the exact name plus words from the context.
Return ONE JSON object: {{"kind": "company" | "academic" | "individual" | "unclear", "name": "clean company name" | null,
 "domain": "root domain like example.com" | null, "source": "URL you opened that shows this domain belongs to this company" | null}}
Domain only if you're confident it's the same company, not a namesake. Never invent one."""


def run_v2():
    import urllib.parse
    d = load(SITE / "data.json")
    out = load(RAW / "domains.json", {}) or {}
    todo = [a for a in d["accounts"] if not a.get("domain") and not (out.get(a["key"]) or {}).get("domain")
            and (out.get(a["key"]) or {}).get("kind") in (None, "company", "unclear")]

    def one(a):
        ev = [e for v in a["plays"].values() for e in v][:3]
        ctx = "; ".join(f'{(e.get("text") or "")[:120]} {e.get("url") or ""}' for e in ev) or "none"
        return a, llm.ask(f"domains_v2_{hashlib.sha1(a['key'].encode()).hexdigest()[:12]}", ASK2.format(name=a["name"], ctx=ctx), timeout=420) or {}

    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(one, todo))
    n = 0
    for a, r in res:
        if not isinstance(r, dict):
            continue
        dom = (r.get("domain") or "").lower().strip().removeprefix("www.")
        ok = r.get("kind") == "company" and re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", dom or "") is not None
        src_host = urllib.parse.urlparse(r.get("source") or "").netloc.lower().removeprefix("www.")
        live = ok and (bool(fetch(f"https://{dom}", ttl_hours=168, as_json=False, timeout=10)) or src_host.endswith(dom))
        prev = out.get(a["key"]) or {}
        if live or r.get("kind") in ("academic", "individual") or not prev:
            out[a["key"]] = {"key": a["key"], **r, "domain": dom if live else None, "live": live, "pass": 2}
            n += bool(live)
    save(RAW / "domains.json", out)
    print(f"[domains v2] {len(todo)} retried; {n} newly resolved")


if __name__ == "__main__":
    import sys
    run_v2() if sys.argv[1:] == ["--v2"] else run()
