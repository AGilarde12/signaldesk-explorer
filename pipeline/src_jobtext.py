"""Job descriptions name the stack. The careers scraper (src_jobs) verifies which public board belongs to the account;
this reads the full text of every posting on those boards and records which inference providers, serving engines,
open models and fine-tuning methods they ask candidates to know. Stdlib + public ATS APIs, no key.
Output: data/raw/jobtext.json keyed by domain: {term_group: {term: {"title", "url"}}}
"""
import html
import re
from concurrent.futures import ThreadPoolExecutor

from common import RAW, fetch, load, save, strip_html

TERMS = {
    "providers": {"OpenAI": r"\bopenai\b", "Anthropic": r"\banthropic\b", "AWS Bedrock": r"\bbedrock\b", "Vertex AI": r"vertex ai",
                  "Azure OpenAI": r"azure openai", "Together AI": r"together ?ai|together\.ai", "Fireworks": r"fireworks(\.ai| ai)",
                  "Groq": r"\bgroq\b", "Baseten": r"\bbaseten\b", "Modal": r"\bmodal labs\b|modal\.com", "Replicate": r"replicate\.com|replicate (api|platform|inference)|on replicate\b",
                  "DeepInfra": r"deepinfra", "OpenRouter": r"openrouter"},
    "serving": {"vLLM": r"\bvllm\b", "SGLang": r"\bsglang\b", "TensorRT-LLM": r"tensorrt", "TGI": r"text generation inference|\btgi\b",
                "Triton": r"\btriton\b", "Ray Serve": r"ray serve", "KServe": r"\bkserve\b", "llama.cpp": r"llama\.cpp", "Ollama": r"\bollama\b"},
    "open_models": {"Llama": r"\bllama\b", "Qwen": r"\bqwen\b", "Mistral": r"\bmistral\b|mixtral", "DeepSeek": r"deepseek", "Gemma": r"\bgemma\b",
                    "Kimi": r"\bkimi\b", "GLM": r"\bglm\b", "open-weight models": r"open[- ](weight|source) (llm|model)s?"},
    "training": {"fine-tuning": r"fine[- ]?tun", "LoRA": r"\blora\b|\bqlora\b", "RLHF/DPO": r"\brlhf\b|\bdpo\b|\bgrpo\b|preference optimi",
                 "distillation": r"(model|knowledge|llm) distillation|distill(ed|ing)? (a |the |smaller |large |frontier )?(model|llm)s?\b"},
    "gpus": {"GPUs": r"\bh100\b|\bh200\b|\ba100\b|\bb200\b|\bcuda\b|gpu cluster"},
}


def postings(b):
    slug, ats = b["slug"], b["ats"]
    if ats == "ashby":
        d = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=false", ttl_hours=72, timeout=15) or {}
        return [(j.get("title"), j.get("jobUrl"), j.get("descriptionPlain") or strip_html(j.get("descriptionHtml") or "")) for j in d.get("jobs", [])]
    if ats == "greenhouse":
        d = fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", ttl_hours=72, timeout=15) or {}
        return [(j.get("title"), j.get("absolute_url"), strip_html(html.unescape(j.get("content") or ""))) for j in d.get("jobs", [])]
    if ats == "lever":
        d = fetch(f"https://api.lever.co/v0/postings/{slug}?mode=json", ttl_hours=72, timeout=15) or []
        return [(j.get("text"), j.get("hostedUrl"), (j.get("descriptionPlain") or "") + " " + " ".join(
            (l.get("content") or "") for l in j.get("lists") or [])) for j in (d if isinstance(d, list) else [])]
    if ats == "workable":
        d = fetch(f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true", ttl_hours=72, timeout=15) or {}
        return [(j.get("title"), j.get("url"), strip_html(j.get("description") or "")) for j in d.get("jobs", [])]
    if ats == "smartrecruiters":
        d = fetch(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings", ttl_hours=72, timeout=15) or {}
        out = []
        for j in (d.get("content") or [])[:40]:
            det = fetch(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{j.get('id')}", ttl_hours=72, timeout=15) or {}
            sec = (det.get("jobAd") or {}).get("sections") or {}
            out.append((j.get("name"), f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}", " ".join(strip_html((v or {}).get("text") or "") for v in sec.values())))
        return out
    if ats == "recruitee":
        d = fetch(f"https://{slug}.recruitee.com/api/offers/", ttl_hours=72, timeout=15) or {}
        return [(j.get("title"), j.get("careers_url"), strip_html((j.get("description") or "") + " " + (j.get("requirements") or ""))) for j in d.get("offers", [])]
    return []


def scan(item):
    dom, b = item
    found = {}
    for title, url, text in postings(b):
        t = re.sub(r"\s+", " ", text or "").lower()
        for grp, terms in TERMS.items():
            for name, rx in terms.items():
                if name in found.get(grp, {}):
                    continue
                for m in re.finditer(rx, t):
                    ctx = t[max(0, m.start() - 90):m.end() + 90]
                    # "we use Claude Code / Copilot / ChatGPT at work" is tooling, not their product's inference stack
                    if re.search(r"claude code|copilot|cursor|chatgpt|coding (assistant|tool)|ai tools like|tools such as|productivity", ctx):
                        continue
                    if grp == "providers" and not re.search(r"\bapi|model|llm|inference|sdk|platform|embedding|serv|deploy|integrat", ctx):
                        continue
                    found.setdefault(grp, {})[name] = {"title": title, "url": url, "quote": ctx.strip()[:200]}
                    break
    return dom, found


def run():
    jobs = load(RAW / "jobs.json", {}) or {}
    with ThreadPoolExecutor(10) as ex:
        out = {k: v for k, v in ex.map(scan, jobs.items()) if v}
    save(RAW / "jobtext.json", out)
    n = lambda g: sum(1 for v in out.values() if v.get(g))
    print(f"[jobtext] {len(jobs)} boards read: providers named on {n('providers')}, serving engines {n('serving')}, "
          f"open models {n('open_models')}, fine-tuning {n('training')}, GPUs {n('gpus')}")
    return out


if __name__ == "__main__":
    run()
