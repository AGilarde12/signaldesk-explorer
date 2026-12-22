"""PLAY: Go Direct. Apps on OpenRouter's public rankings, their model mix this month, open-weight share and $ estimate.

Why it's an edge: this is *observed* open-model spend, not inferred intent. An app pushing billions of tokens
through DeepSeek/Kimi/GLM/Nemotron via a router is paying a markup on shared capacity, the exact workload
Fireworks wins with dedicated deployments + fine-tuning on their own traffic.

Open-weight = OpenRouter model metadata has a hugging_face_id (deterministic, not a judgement call).
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from common import RAW, fetch, save

CN_LABS = {"deepseek", "qwen", "moonshotai", "z-ai", "thudm", "minimax", "stepfun", "inclusionai", "baidu",
           "tencent", "bytedance", "bytedance-seed", "alibaba", "meituan", "xiaomi", "01-ai", "dots-studio", "kwaipilot"}
SKIP_HOSTS = re.compile(r"(\.local$|^localhost|github\.com$|openrouter\.ai$|claude\.ai$|openai\.com$|google\.com$)")


def _unescape(s):
    return s.replace('\\"', '"')


def model_catalog():
    d = fetch("https://openrouter.ai/api/v1/models", ttl_hours=24) or {"data": []}
    cat = {}
    for m in d["data"]:
        p = m.get("pricing") or {}
        try:
            # Blended $/token assuming ~3:1 input:output, typical for agent/code traffic. Stated on the site.
            blended = 0.75 * float(p.get("prompt") or 0) + 0.25 * float(p.get("completion") or 0)
        except ValueError:
            blended = 0.0
        info = {"id": m["id"], "name": m.get("name"), "open_weight": bool(m.get("hugging_face_id")),
                "hf": m.get("hugging_face_id"), "usd_per_tok": blended, "lab": m["id"].split("/")[0]}
        cat[m["id"]] = info
        if m.get("canonical_slug"):
            cat[m["canonical_slug"]] = info
    return cat


def resolve(cat, permaslug):
    if permaslug in cat:
        return cat[permaslug]
    base = re.sub(r"-\d{8}$", "", permaslug)
    if base in cat:
        return cat[base]
    lab = permaslug.split("/")[0]
    return {"id": base, "name": base, "open_weight": None, "usd_per_tok": 0.0, "lab": lab}


def list_apps():
    s = _unescape(fetch("https://openrouter.ai/apps", as_json=False, ttl_hours=24) or "")
    rows = re.findall(r'"total_tokens":"?(\d+)"?,"total_requests":"?(\d+)"?(?:,"rank":\d+)?,"app":(\{(?:[^{}]|\[[^\]]*\])*?\})', s)
    apps = {}
    for tok, req, blob in rows:
        try:
            a = json.loads(blob)
        except ValueError:
            continue
        key = str(a.get("id"))
        if key in apps:
            continue
        apps[key] = {"id": a.get("id"), "slug": a.get("slug"), "title": a["title"], "url": a.get("origin_url") or a.get("main_url"),
                           "description": (a.get("description") or "")[:400], "categories": a.get("categories") or [],
                           "created_at": a.get("created_at"), "rank_tokens": int(tok), "rank_requests": int(req),
                           "source_code_url": a.get("source_code_url")}
    return apps


def app_models(slug):
    if not slug:
        return {}
    s = _unescape(fetch(f"https://openrouter.ai/apps/{slug}", as_json=False, ttl_hours=24) or "")
    pairs = re.findall(r'"model_permaslug":"([^"]+)","total_tokens":(\d+)', s)
    agg = {}
    for m, t in pairs:
        agg[m] = max(agg.get(m, 0), int(t))
    return agg


def domain_of(url):
    try:
        h = urlsplit(url).hostname or ""
    except ValueError:
        return None
    h = h.lower().removeprefix("www.") if hasattr(h, "removeprefix") else re.sub(r"^www\.", "", h.lower())
    return None if not h or SKIP_HOSTS.search(h) else h


def classify_bill_owner(apps):
    """One batched Sonnet call (no web): who pays the token bill? Heuristics alone mislabel gateways and BYOK UIs."""
    import llm
    items = [{"id": k, "title": a["title"], "url": a["url"], "desc": (a["description"] or "")[:160],
              "cats": a["categories"]} for k, a in apps.items()]
    prompt = ("For each OpenRouter app below, classify who pays for the LLM tokens:\n"
              "- own_bill: a company product that calls models on its own account (consumer app, SaaS feature, game, agent product)\n"
              "- byok_tool: open-source or local client / editor / CLI / chat UI where end users bring their own key\n"
              "- gateway: LLM gateway, router, framework or SDK passing through other people's traffic\n"
              "- unknown: personal project, internal test, or can't tell\n"
              "Return JSON object only: {\"<id>\": \"own_bill|byok_tool|gateway|unknown\", ...}\n\n" + json.dumps(items))
    return llm.ask("openrouter_bill_owner_v1", prompt, tools=()) or {}


def run():
    cat = model_catalog()
    apps = list_apps()
    owners = classify_bill_owner(apps)
    with ThreadPoolExecutor(max_workers=6) as ex:
        mixes = dict(zip(apps, ex.map(lambda k: app_models(apps[k]["slug"]), apps)))
    out = []
    for slug, a in apps.items():
        mix = mixes.get(slug) or {}
        total = sum(mix.values())
        models, open_tok, cn_tok, usd_open, usd_total = [], 0, 0, 0.0, 0.0
        for perm, t in sorted(mix.items(), key=lambda x: -x[1]):
            m = resolve(cat, perm)
            usd = t * m["usd_per_tok"]
            usd_total += usd
            if m["open_weight"]:
                open_tok += t
                usd_open += usd
            if m["lab"] in CN_LABS:
                cn_tok += t
            models.append({"model": m["id"], "tokens": t, "open_weight": m["open_weight"], "cn_lab": m["lab"] in CN_LABS,
                           "usd": round(usd)})
        dom = domain_of(a["url"] or "")
        byok = bool(a.get("source_code_url")) or "github.com" in (a["url"] or "") or \
            bool(set(a["categories"]) & {"cli-agent", "ide-extension"})
        cls = owners.get(str(slug)) or ("byok_tool" if byok else "unknown")
        a["bill_owner"] = {"own_bill": "app", "byok_tool": "end_users", "gateway": "gateway"}.get(cls, "unknown")
        out.append({**a, "domain": dom, "models": models[:10], "mix_tokens": total,
                    "open_share": round(open_tok / total, 3) if total else 0, "open_tokens": open_tok,
                    "cn_share": round(cn_tok / total, 3) if total else 0,
                    "est_usd_open": round(usd_open), "est_usd_total": round(usd_total),
                    "source_url": f"https://openrouter.ai/apps/{a['slug']}" if a["slug"] else "https://openrouter.ai/apps"})
    out.sort(key=lambda x: (-x["est_usd_open"], -x["rank_tokens"]))
    save(RAW / "openrouter.json", out)
    print(f"[openrouter] {len(out)} apps, {sum(1 for x in out if x['open_share'] >= .5)} majority open-weight, "
          f"{sum(1 for x in out if x['domain'])} with a company domain")
    return out


if __name__ == "__main__":
    res = run()
    for r in res[:30]:
        print(f"${r['est_usd_open']:>10,}  open {r['open_share']:.0%}  cn {r['cn_share']:.0%}  {r['title'][:28]:28} {r['domain']}  "
              f"{[m['model'].split('/')[1][:22] for m in r['models'][:3]]}")
