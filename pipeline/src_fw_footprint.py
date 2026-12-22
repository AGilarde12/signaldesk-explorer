"""Fireworks footprint: public evidence that a company already builds on Fireworks. This is the Product score's public proxy
until first-party signup and usage events are wired.

  1. code     organizations whose public code calls Fireworks: model IDs (accounts/fireworks/models), the API host,
              the SDK import, LiteLLM's fireworks_ai/ prefix, the API key name. Keyed by the org's own website domain.
  2. builders people who opened issues or PRs on, or forked, Fireworks' own repos (github.com/fw-ai-external),
              tied to a company only through their GitHub profile's website or company field.

Frameworks that list every provider (LangChain, LiteLLM, ...) integrate Fireworks; they don't buy it, so they're skipped.
Output: data/raw/fw_footprint.json: {"accounts": {domain: {"name", "events": [{kind, date, text, url, who}]}}}
"""
import re
import time
import urllib.parse
from collections import defaultdict

from common import RAW, SITE, load, save
from src_github import gh, profile, NOISE_REPO

CODE_Q = ['"accounts/fireworks/models"', '"api.fireworks.ai/inference"', '"from fireworks.client"', '"fireworks_ai/accounts"', '"FIREWORKS_API_KEY"']
FRAMEWORKS = re.compile(r"langchain|llama.?index|run-llama|berriai|litellm|vercel|openrouter|portkey|helicone|langfuse|crewai|autogen|"
                        r"microsoft|google|aws|huggingface|deepset|haystack|dspy|stanford|instructor|pydantic|mastra|n8n|flowise|"
                        r"symfony|dify|langgenius|continuedev|cline|zed-industries|open-webui|lobehub|chatbox|anthropic|openai|fw-ai|fireworks|"
                        r"togethercomputer|groq|deepinfra|baseten|modal|replicate|mistralai|cohere|ollama|vllm|sgl-project", re.I)
SKIP_DOM = re.compile(r"github\.(com|io)|gitlab|medium\.com|substack|linkedin|twitter|x\.com|notion\.site|vercel\.app|netlify|"
                      r"huggingface\.co|google\.com|youtube|discord|readthedocs|pages\.dev|herokuapp", re.I)


CODE_FILE = re.compile(r"\.(py|ts|tsx|js|jsx|mjs|go|rs|java|kt|rb|php|cs|swift|ya?ml|toml|ipynb|sh)$|\.env(\.\w+)?$|(^|/)(dockerfile|makefile)$", re.I)
NOISE_PATH = re.compile(r"emacsmirror|sample_\d+|transcripts|bench|eval|test|credential|secret|scan|\.lock\.ya?ml|redact", re.I)  # mirrors, datasets and benchmarks aren't usage


def domain(url):
    if not url:
        return None
    h = urllib.parse.urlparse(url if "//" in url else "https://" + url).netloc.lower().removeprefix("www.")
    if not h or SKIP_DOM.search(h) or "." not in h:
        return None
    parts = h.split(".")
    return ".".join(parts[-3:]) if len(parts) > 2 and len(parts[-2]) <= 3 and len(parts[-1]) <= 3 else ".".join(parts[-2:])


def code_hits(pages=10):
    orgs = defaultdict(list)
    for q in CODE_Q:
        for page in range(1, pages + 1):
            d = gh("search/code", {"q": q, "per_page": 100, "page": page}, cache="72h")
            time.sleep(6.5)  # code search allows 10 requests a minute
            if not d or not d.get("items"):
                break
            for it in d["items"]:
                repo, owner = it["repository"], it["repository"]["owner"]
                if owner["type"] != "Organization" or repo.get("fork") or NOISE_REPO.search(repo["name"]) or FRAMEWORKS.search(owner["login"]):
                    continue
                if len(orgs[owner["login"]]) < 4 and not any(h["repo"] == repo["full_name"] for h in orgs[owner["login"]]):
                    orgs[owner["login"]].append({"repo": repo["full_name"], "path": it["path"], "url": it["html_url"], "q": q})
        print(f"  code {q}: {len(orgs)} orgs so far", flush=True)
    return orgs


def builders():
    repos = [r["full_name"] for r in gh("orgs/fw-ai-external/repos", {"per_page": 100}, cache="72h") or [] if not r.get("fork")]
    ev = defaultdict(list)
    for repo in repos:
        for page in (1, 2, 3):
            items = gh(f"repos/{repo}/issues", {"state": "all", "per_page": 100, "page": page}, cache="72h") or []
            for it in items:
                kind = "pr" if it.get("pull_request") else "issue"
                ev[it["user"]["login"]].append({"kind": kind, "date": it["created_at"][:10], "url": it["html_url"],
                                                "text": f"opened {'a PR' if kind == 'pr' else 'an issue'} on {repo}: “{it['title'][:90]}”"})
            if len(items) < 100:
                break
        for f in gh(f"repos/{repo}/forks", {"per_page": 100, "sort": "newest"}, cache="72h") or []:
            ev[f["owner"]["login"]].append({"kind": "fork", "date": f["created_at"][:10], "url": f["html_url"], "text": f"forked {repo}"})
    print(f"  builders: {len(ev)} people across {len(repos)} Fireworks repos", flush=True)
    return ev


def run():
    app = load(SITE / "app.json")
    by_dom = {a["domain"]: a for a in app["accounts"] if a.get("domain")}
    by_name = {re.sub(r"[^a-z0-9]", "", a["name"].lower()): a for a in app["accounts"] if a.get("domain")}
    out = defaultdict(lambda: {"name": None, "events": []})

    for org, hits in code_hits().items():
        p = profile(org, "orgs")
        dom = domain(p.get("blog"))
        if not dom or "fireworks" in dom:
            continue
        rec = out[dom]
        rec["name"] = rec["name"] or (by_dom.get(dom) or {}).get("name") or p.get("name") or org
        for h in hits:
            r = gh(f"repos/{h['repo']}", cache="168h") or {}
            code = bool(CODE_FILE.search(h["path"])) and not NOISE_PATH.search(h["url"])
            rec["events"].append({"kind": "code" if code else "mention", "date": (r.get("pushed_at") or "")[:10] or None, "url": h["url"], "who": org,
                                  "text": f"{'Calls' if code else 'Lists'} Fireworks in {h['repo']} ({h['path'].split('/')[-1]})"})

    STAFF = re.compile(r"fireworks", re.I)
    for login, evs in builders().items():
        if login.endswith("[bot]"):
            continue
        p = profile(login)
        if STAFF.search((p.get("company") or "") + " " + (p.get("blog") or "")):
            continue  # Fireworks' own engineers are never prospects
        dom = domain(p.get("blog")) if p.get("blog") else None
        acct = by_dom.get(dom) if dom else None
        if not acct and p.get("company"):
            acct = by_name.get(re.sub(r"[^a-z0-9]", "", p["company"].lower().lstrip("@")))
        if not acct:
            continue  # a person we can't tie to a company is not an account signal
        rec = out[acct["domain"]]
        rec["name"] = rec["name"] or acct["name"]
        who = p.get("name") or login
        for e in evs:
            rec["events"].append({**e, "who": who, "text": f"{who} {e['text']}"})

    res = {d: {"name": r["name"], "events": sorted(r["events"], key=lambda e: e["date"] or "", reverse=True)} for d, r in out.items()}
    save(RAW / "fw_footprint.json", {"accounts": res})
    known = sum(1 for d in res if d in by_dom)
    print(f"[fw-footprint] {len(res)} companies with public Fireworks evidence: {known} already accounts, {len(res) - known} new")


if __name__ == "__main__" and __import__("sys").argv[1:] != ["--authors"]:
    run()


def authors():
    """Contact for a code-level Fireworks user: the engineer who last committed the file that calls Fireworks.
    The commit is the proof; their GitHub profile must carry a real name. Adds 'people' to fw_footprint.json."""
    d = load(RAW / "fw_footprint.json", {}) or {}
    n = 0
    for dom, r in (d.get("accounts") or {}).items():
        ppl = []
        for e in [e for e in r["events"] if e["kind"] == "code"][:2]:
            m = re.match(r"https://github\.com/([^/]+/[^/]+)/blob/[^/]+/(.+)$", e["url"])
            if not m:
                continue
            for c in gh(f"repos/{m.group(1)}/commits", {"path": urllib.parse.unquote(m.group(2)), "per_page": 3}, cache="168h") or []:
                login = (c.get("author") or {}).get("login")
                if not login or login.endswith("[bot]") or any(p["login"] == login for p in ppl):
                    continue
                p = profile(login)
                if not p.get("name") or len(p["name"].split()) < 2 or re.search(r"fireworks", p.get("company") or "", re.I):
                    continue
                ppl.append({"name": p["name"], "login": login, "url": c.get("html_url"), "date": ((c.get("commit") or {}).get("author") or {}).get("date", "")[:10],
                            "repo": m.group(1), "title": (p.get("bio") or "")[:60] or None})
                break
        if ppl:
            r["people"] = ppl
            n += 1
    save(RAW / "fw_footprint.json", d)
    print(f"[fw-footprint] integration authors found for {n} companies")


if __name__ == "__main__" and __import__("sys").argv[1:] == ["--authors"]:
    authors()
