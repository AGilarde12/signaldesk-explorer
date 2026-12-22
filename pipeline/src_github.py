"""GitHub, via the user's `gh` login. Three plays, all at the PERSON/ORG level with receipts:

  1. code_usage   : orgs whose code calls a competitor endpoint (Together, Groq, DeepInfra, Baseten),
                    self-hosts vLLM in prod (vllm/vllm-openai image), or already calls Fireworks (self-serve upsell)
  2. serving_pain : outside users filing issues on vLLM / SGLang / TensorRT-LLM: named engineers with a
                    production problem Fireworks makes go away
  3. fw_engaged   : people starring/forking Fireworks' own repos (warm)
"""
import json
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone

from common import RAW, save

CODE_QUERIES = {
    "fireworks": '"api.fireworks.ai"',
    "together": '"api.together.xyz"',
    "groq": '"api.groq.com/openai"',
    "deepinfra": '"api.deepinfra.com"',
    "baseten": '"api.baseten.co"',
    "self_hosted_vllm": '"vllm/vllm-openai"',
}
NOISE_REPO = re.compile(r"example|tutorial|demo|course|awesome|cookbook|sample|template|starter|playground|"
                        r"hackathon|homework|learn|workshop|test|benchmark|docs?$|litellm|langchain|llama.?index", re.I)
SERVING_REPOS = ["vllm-project/vllm", "sgl-project/sglang", "NVIDIA/TensorRT-LLM", "huggingface/text-generation-inference",
                 "ggml-org/llama.cpp", "unslothai/unsloth", "axolotl-ai-cloud/axolotl"]
FW_REPOS = ["fw-ai-external/cookbook", "fw-ai-external/benchmark", "fw-ai-external/python-sdk",
            "fw-ai-external/reward-kit", "fw-ai-external/aiml"]
PAIN = [
    ("latency / throughput", r"latency|throughput|slow|tps|tokens?/s|ttft|performance|perf\b|speed"),
    ("OOM / memory / KV cache", r"\boom\b|out of memory|cuda memory|kv.?cache|memory"),
    ("multi-LoRA / adapters", r"lora|adapter"),
    ("structured output / tools", r"tool.?call|function.?call|json|structured|grammar|guided"),
    ("multi-GPU / parallelism", r"tensor.?parallel|pipeline.?parallel|\btp\b|multi.?gpu|multi.?node|nccl|distributed"),
    ("model bring-up / support", r"\bsupport|unsupported|not supported|fails? to load|loading|weight (loading|conversion)|checkpoint"),
    ("accuracy / correctness", r"accura|mismatch|differs? from|incorrect|wrong (output|result)|garbage|gibberish|drift|\bnan\b|degrad|logprob"),
    ("quantization", r"fp8|fp4|awq|gptq|int4|int8|quant"),
    ("crash / hang in prod", r"crash|hang|deadlock|segfault|timeout|stuck|error 5\d\d"),
]


def gh(path, params=None, accept=None, cache="24h"):
    args = ["gh", "api", "-X", "GET", path, "--cache", cache]
    for k, v in (params or {}).items():
        args += ["-f", f"{k}={v}"]
    if accept:
        args += ["-H", f"Accept: {accept}"]
    for attempt in range(3):
        p = subprocess.run(args, capture_output=True, text=True)
        if p.returncode == 0:
            try:
                return json.loads(p.stdout)
            except ValueError:
                return None
        if "rate limit" in (p.stderr + p.stdout).lower():
            time.sleep(20 * (attempt + 1))
            continue
        return None
    return None


_users = {}


def profile(login, kind="users"):
    key = (kind, login)
    if key not in _users:
        u = gh(f"{kind}/{login}", cache="168h") or {}
        _users[key] = {"login": login, "name": u.get("name"), "company": (u.get("company") or "").strip() or None,
                       "blog": u.get("blog") or None, "location": u.get("location"), "bio": u.get("bio") or u.get("description"),
                       "twitter": u.get("twitter_username"), "followers": u.get("followers"),
                       "type": u.get("type"), "html_url": u.get("html_url") or f"https://github.com/{login}"}
    return _users[key]


def code_usage(pages=3):
    out = {}
    for provider, q in CODE_QUERIES.items():
        for page in range(1, pages + 1):
            d = gh("search/code", {"q": q, "per_page": 100, "page": page})
            time.sleep(6.5)  # code search: 10 req/min
            if not d or not d.get("items"):
                break
            for it in d["items"]:
                repo = it["repository"]
                owner = repo["owner"]
                if owner["type"] != "Organization" or repo.get("fork") or NOISE_REPO.search(repo["name"]):
                    continue
                if owner["login"].lower() in ("fw-ai-external", "fw-ai", "vllm-project", "togethercomputer", "groq",
                                              "deepinfra", "basetenlabs", "sgl-project"):
                    continue
                o = out.setdefault(owner["login"], {"org": owner["login"], "providers": {}, "repos": set()})
                o["providers"].setdefault(provider, []).append({"repo": repo["full_name"], "path": it["path"],
                                                                "url": it["html_url"]})
                o["repos"].add(repo["full_name"])
        print(f"[github] code '{provider}': {sum(1 for o in out.values() if provider in o['providers'])} orgs", flush=True)
    res = []
    for login, o in out.items():
        p = profile(login, "orgs")
        res.append({**p, "org": login, "providers": {k: v[:3] for k, v in o["providers"].items()},
                    "repo_count": len(o["repos"])})
    return res


VENDOR_OR_ACADEMIC = re.compile(
    r"nvidia|google|\baws\b|amazon|microsoft|\bamd\b|intel|red ?hat|\bibm\b|alibaba|huawei|bytedance|tencent|baidu|"
    r"openai|anthropic|deepmind|\bmeta\b|facebook|inferact|\bxai\b|anyscale|vllm|sglang|lmsys|neural ?magic|together|fireworks|groq|baseten|deepinfra|modal|runpod|lambda|coreweave|"
    r"universit|college|institute|\.edu|\.ac\.|academy|school|lab of|大学|研究", re.I)


MODEL_RX = [("DeepSeek", r"deepseek"), ("Kimi", r"kimi"), ("Qwen", r"qwen"), ("GLM", r"\bglm"), ("MiniMax", r"minimax"),
            ("Llama", r"llama"), ("Gemma", r"gemma"), ("gpt-oss", r"gpt-?oss"), ("Nemotron", r"nemotron"), ("Mistral", r"mistral|mixtral"),
            ("MiMo", r"mimo"), ("Whisper/ASR", r"whisper|asr\b"), ("VLM / multimodal", r"vision|\bvl\b|multimodal|image|video")]
ALL_ISSUES = []


def serving_pain(days=90, pages=5):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    people = {}
    ALL_ISSUES.clear()
    for repo in SERVING_REPOS:
        n = 0
        for page in range(1, pages + 1):
            d = gh("search/issues", {"q": f"repo:{repo} is:issue created:>{since}", "per_page": 100, "page": page,
                                     "sort": "created", "order": "desc"})
            time.sleep(2.2)  # search: 30 req/min
            items = (d or {}).get("items") or []
            if not items:
                break
            for it in items:
                if it.get("author_association") in ("MEMBER", "OWNER", "COLLABORATOR"):
                    continue
                title = it["title"]
                cats = [c for c, rx in PAIN if re.search(rx, title, re.I)]
                if not cats:
                    continue
                ALL_ISSUES.append({"repo": repo, "title": title, "url": it["html_url"], "created": it["created_at"][:10],
                                   "pain": cats, "models": [m for m, rx in MODEL_RX if re.search(rx, title, re.I)],
                                   "comments": it.get("comments", 0),
                                   "reactions": (it.get("reactions") or {}).get("total_count", 0)})
                login = it["user"]["login"]
                p = people.setdefault(login, {"login": login, "issues": []})
                p["issues"].append({"repo": repo, "title": title, "url": it["html_url"], "created": it["created_at"][:10],
                                    "pain": cats, "comments": it.get("comments", 0),
                                    "reactions": (it.get("reactions") or {}).get("total_count", 0)})
                n += 1
        print(f"[github] {repo}: {n} pain issues from outside users", flush=True)
    res = []
    for login, p in people.items():
        prof = profile(login)
        if prof.get("type") == "Bot" or not (prof.get("company") or prof.get("blog")):
            continue
        aff = f"{prof.get('company') or ''} {prof.get('blog') or ''} {prof.get('bio') or ''}"
        if VENDOR_OR_ACADEMIC.search(aff):
            continue
        res.append({**prof, "issues": p["issues"][:5], "issue_count": len(p["issues"])})
    print(f"[github] serving pain: {len(people)} people -> {len(res)} at a resolvable, non-vendor company", flush=True)
    return res


def fw_engaged(max_pages=3):
    people = {}
    for repo in FW_REPOS:
        for page in range(1, max_pages + 1):
            items = gh(f"repos/{repo}/stargazers", {"per_page": 100, "page": page}, accept="application/vnd.github.star+json")
            if not items:
                break
            for it in items:
                login = it["user"]["login"]
                people.setdefault(login, {"login": login, "starred": []})["starred"].append(
                    {"repo": repo, "at": (it.get("starred_at") or "")[:10]})
        forks = gh(f"repos/{repo}/forks", {"per_page": 100, "sort": "newest"}) or []
        for f in forks:
            login = f["owner"]["login"]
            people.setdefault(login, {"login": login, "starred": []})["starred"].append(
                {"repo": repo, "at": (f.get("created_at") or "")[:10], "fork": True, "url": f.get("html_url")})
    res = []
    for login, p in people.items():
        prof = profile(login)
        if not (prof.get("company") or prof.get("blog")):
            continue  # only people we can tie to a company
        last = max(s["at"] for s in p["starred"])
        res.append({**prof, "engaged": p["starred"], "last_engaged": last})
    res.sort(key=lambda x: x["last_engaged"], reverse=True)
    print(f"[github] fireworks repos: {len(people)} engaged people, {len(res)} tied to a company", flush=True)
    return res


def run():
    out = {"serving_pain": serving_pain(), "fw_engaged": fw_engaged(), "code_usage": code_usage()}
    out["all_issues"] = list(ALL_ISSUES)
    save(RAW / "github.json", out)
    return out


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        fn = globals()[sys.argv[1]]
        r = fn()
        print(json.dumps(r[:8], indent=1, default=list)[:3000])
    else:
        run()


def code_authors(max_orgs=200):
    """Scrappiest people source: who committed the exact file that calls the inference endpoint."""
    gh_data = __import__("common").load(RAW / "github.json", {}) or {}
    out = {}
    for o in gh_data.get("code_usage", [])[:max_orgs]:
        for prov, hits in o["providers"].items():
            for h in hits[:2]:
                commits = gh(f"repos/{h['repo']}/commits", {"path": h["path"], "per_page": 5}, cache="168h") or []
                for c in commits if isinstance(commits, list) else []:
                    login = (c.get("author") or {}).get("login")
                    if not login or login.endswith("[bot]"):
                        continue
                    rec = out.setdefault(login, {"login": login, "files": []})
                    if not any(f["url"] == h["url"] for f in rec["files"]):
                        rec["files"].append({"org": o["org"], "provider": prov, "repo": h["repo"], "path": h["path"],
                                             "url": h["url"], "date": (c.get("commit", {}).get("author") or {}).get("date", "")[:10]})
    res = []
    for login, r in out.items():
        prof = profile(login)
        res.append({**prof, "files": r["files"]})
    gh_data["code_authors"] = res
    save(RAW / "github.json", gh_data)
    print(f"[github] code authors: {len(res)} engineers who wrote the inference integration", flush=True)
    return res


def refresh_issues_only():
    """Re-pull issues (cached) and store the full tagged issue list without redoing code search."""
    from common import load
    d = load(RAW / "github.json", {}) or {}
    d["serving_pain"] = serving_pain()
    d["all_issues"] = list(ALL_ISSUES)
    save(RAW / "github.json", d)
    print(f"[github] {len(ALL_ISSUES)} tagged production issues saved")
