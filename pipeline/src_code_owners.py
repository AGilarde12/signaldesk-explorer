"""Who writes the model code: the engineers whose own commits in the company's repos touch model providers, serving
engines, fine-tuning or model config. At a company with public repos this is the person who would wire in Fireworks,
found from the code itself rather than from a title.

For each top account's GitHub orgs (src_fw_commits.orgs_of), commit search pulls recent commits whose message names a
provider, a serving engine, an open model family or fine-tuning work. Code decides: bots skipped, Fireworks staff
skipped, the author tied to the company by public org membership or their own profile (src_fw_commits.tie == "team"),
and at least 2 such commits. People are ranked by how many they wrote.
Output: data/raw/code_owners.json keyed by account key: [{login, name, n, first, last, sample: [{msg, url, date, repo}]}].
"""
import re
import sys
from collections import defaultdict

from common import RAW, SITE, load, save
from src_fw_commits import orgs_of, tie
from src_github import gh

# GitHub search allows 5 operators per query
QUERIES = ["vllm OR sglang OR openrouter OR inference OR provider OR serving", "finetune OR fine-tune OR lora OR quantization OR llama OR qwen",
           "deepseek OR kimi OR together OR groq OR baseten OR bedrock"]
MODEL = re.compile(r"vllm|sglang|tensorrt|\btgi\b|openrouter|together ?ai|groq|fireworks|baseten|deepinfra|cerebras|bedrock|vertex|ollama|"
                   r"litellm|\b(model|llm|inference|ai) providers?\b|providers?/(openai|anthropic|together|fireworks)|inference|serving|quantiz|\blora\b|fine-?tun|speculative|kv.?cache|llama|qwen|deepseek|kimi|\bglm|"
                   r"mistral|gpt-oss|model (router|routing|config|list|registry|selection|catalog)|embedding|rerank", re.I)
OFF = re.compile(r"otel|opentelemetry|telemetry|tracing|\bspans?\b|evm|rpc|terminal|wallet|chain\b", re.I)  # "provider" in observability or blockchain code
NOISE = re.compile(r"^(merge|revert|bump|chore\(deps|docs?(\(|:))|dependabot|renovate|typo|readme|changelog|release v?\d", re.I)


def search(org):
    out, seen = [], set()
    for q in QUERIES:
        r = gh("search/commits", {"q": f"org:{org} {q}", "per_page": 100, "sort": "committer-date"}, cache="72h") or {}
        for c in r.get("items") or []:
            if c["sha"] in seen:
                continue
            seen.add(c["sha"])
            login = (c.get("author") or {}).get("login")
            msg = c["commit"]["message"].split("\n")[0][:140]
            if not login or login.endswith("[bot]") or NOISE.search(msg) or OFF.search(msg) or not MODEL.search(msg):
                continue
            out.append({"login": login, "date": c["commit"]["committer"]["date"][:10], "msg": msg,
                        "repo": c["repository"]["full_name"], "url": c["html_url"]})
    return out


SERVE_REPO = re.compile(r"inference|serving|vllm|sglang|speculat|engine|kernels?$|deploy", re.I)


def serving_repos(org):
    """The org's own inference repos (Snowflake's ArcticInference): their top contributors run the serving stack."""
    rs = gh(f"orgs/{org}/repos", {"per_page": 100, "sort": "pushed"}, cache="168h") or []
    out = []
    for r in rs if isinstance(rs, list) else []:
        if r.get("fork") or r.get("archived") or not SERVE_REPO.search(r["name"]) or (r.get("pushed_at") or "") < "2025-05":
            continue
        for c in (gh(f"repos/{r['full_name']}/contributors", {"per_page": 5}, cache="168h") or [])[:5]:
            if c.get("type") == "User" and c.get("contributions", 0) >= 5:
                out.append({"login": c["login"], "repo": r["full_name"], "n": c["contributions"], "url": f"https://github.com/{r['full_name']}/commits?author={c['login']}"})
    return out


def one(a):
    people = {}
    for org in orgs_of(a):
        for c in serving_repos(org):
            if c["login"] in people or re.search(r"bot\b|robo", c["login"], re.I):
                continue
            kind, p = tie(c["login"], org, a, c["n"])
            if kind == "team" and not re.search(r"bot\b|robo|\bagent$|copilot|claude|devin", p.get("name") or "", re.I):
                people[c["login"]] = {"login": c["login"], "name": p.get("name") or c["login"], "profile": p.get("html_url"), "company": p.get("company"),
                                      "bio": p.get("bio"), "org": org, "n": c["n"], "repo": c["repo"], "first": "", "last": "",
                                      "sample": [{"msg": f"{c['n']} commits to {c['repo']}", "url": c["url"], "date": None, "repo": c["repo"]}]}
        by = defaultdict(list)
        for c in search(org):
            if c["date"] >= "2025-05":  # the last 18 months: who owns it now, not who wrote v1
                by[c["login"]].append(c)
        for login, cs in by.items():
            if len(cs) < 2 or login in people or re.search(r"bot\b|robo|overlord|automation|\bci\b", login, re.I):
                continue
            kind, p = tie(login, org, a, len(cs))
            if kind != "team" or re.search(r"bot\b|robo|overlord|\bagent$|copilot|claude|devin", p.get("name") or "", re.I):
                continue
            cs.sort(key=lambda c: c["date"], reverse=True)
            people[login] = {"login": login, "name": p.get("name") or login, "profile": p.get("html_url"), "company": p.get("company"),
                             "bio": p.get("bio"), "org": org, "n": len(cs), "first": cs[-1]["date"], "last": cs[0]["date"], "sample": cs[:3]}
    return sorted(people.values(), key=lambda p: (not p.get("repo"), -p["n"]))[:5]  # maintainers of an inference repo first


def run(n=60):
    app = load(SITE / "app.json")
    acc = sorted([a for a in app["accounts"] if a.get("priority") is not None and not a.get("existing_customer")], key=lambda a: -a["priority"])[:n]
    out = {}
    for a in acc:
        r = one(a)
        if r:
            out[a["key"]] = r
            print(f"  {a['name']}: " + ", ".join(f"{p['name']} ({p['n']})" for p in r), flush=True)
    save(RAW / "code_owners.json", out)
    print(f"[code-owners] {n} accounts; {len(out)} with engineers who commit model/provider code; {sum(map(len, out.values()))} people")


if __name__ == "__main__":
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 60)
