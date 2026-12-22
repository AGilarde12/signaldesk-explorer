"""Append apps that OpenRouter lists only on its category pages (coding, creative, entertainment, productivity) or as a
top app on an open-weight model's page, which the main /apps crawl never sees. An app found on a model page is an
open-model user by definition; its token count there covers that model only, so it's a floor on its volume. Existing apps keep their figures as pulled, so this adds companies without re-ranking the
current list mid-week. Same parsing, model-mix and bill-owner logic as src_openrouter.run().

  python3 pipeline/src_openrouter_add.py
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import llm
import src_openrouter as o
from common import RAW, fetch, load, save

PAGES = ["/apps", "/apps/category/coding", "/apps/category/creative", "/apps/category/entertainment", "/apps/category/productivity"]


def open_model_pages():
    cat = fetch("https://openrouter.ai/api/v1/models", ttl_hours=24) or {"data": []}
    return ["/" + m["id"] for m in cat["data"] if m.get("hugging_face_id")]


def live_apps():
    apps = {}
    for p in PAGES + open_model_pages():
        s = o._unescape(fetch("https://openrouter.ai" + p, as_json=False, ttl_hours=24) or "")
        for tok, req, blob in re.findall(r'"total_tokens":"?(\d+)"?,"total_requests":"?(\d+)"?(?:,"rank":\d+)?,"app":(\{(?:[^{}]|\[[^\]]*\])*?\})', s):
            try:
                a = json.loads(blob)
            except ValueError:
                continue
            k = str(a.get("id"))
            if k in apps and apps[k]["rank_tokens"] >= int(tok):
                continue
            apps[k] = {"id": a.get("id"), "slug": a.get("slug"), "title": a["title"], "url": a.get("origin_url") or a.get("main_url"),
                       "description": (a.get("description") or "")[:400], "categories": a.get("categories") or [],
                       "created_at": a.get("created_at"), "rank_tokens": int(tok), "rank_requests": int(req),
                       "source_code_url": a.get("source_code_url"), "listed_on": p}
    return apps


def classify(apps):
    items = [{"id": k, "title": a["title"], "url": a["url"], "desc": (a["description"] or "")[:160], "cats": a["categories"]}
             for k, a in apps.items()]
    prompt = ("For each OpenRouter app below, classify who pays for the LLM tokens:\n"
              "- own_bill: a company product that calls models on its own account (consumer app, SaaS feature, game, agent product)\n"
              "- byok_tool: open-source or local client / editor / CLI / chat UI where end users bring their own key\n"
              "- gateway: LLM gateway, router, framework or SDK passing through other people's traffic\n"
              "- unknown: personal project, internal test, or can't tell\n"
              "Return JSON object only: {\"<id>\": \"own_bill|byok_tool|gateway|unknown\", ...}\n\n" + json.dumps(items))
    import hashlib
    key = hashlib.sha1(",".join(sorted(apps)).encode()).hexdigest()[:12]  # the app set, not the day: a second run the same day is a new question
    out = {}
    ids = sorted(apps)
    for i in range(0, len(ids), 60):  # batches small enough to answer reliably
        part = {k: apps[k] for k in ids[i:i + 60]}
        items = [{"id": k, "title": a["title"], "url": a["url"], "desc": (a["description"] or "")[:160], "cats": a["categories"]} for k, a in part.items()]
        r = llm.ask(f"openrouter_bill_owner_add_{key}_{i}", prompt.split("\n\n")[0] + "\n\n" + json.dumps(items), tools=()) or {}
        out.update(r if isinstance(r, dict) else {})
    return out


def run():
    old = load(RAW / "openrouter.json", []) or []
    have = {str(x["id"]) for x in old} | {x["domain"] for x in old if x.get("domain")}
    live = live_apps()
    junk = re.compile(r"\.(internal|local|test|example|invalid)$|^(qa|staging|dev|test|gcp-staging|preview)[.-]|\.pages\.dev$|\.vercel\.app$|^example\.(org|com)$")
    new = {k: a for k, a in live.items() if k not in have and (d := o.domain_of(a["url"] or "")) and d not in have and not junk.search(d)}
    if not new:
        print("[openrouter+] nothing new")
        return []
    owners = classify(new)
    cat = o.model_catalog()
    with ThreadPoolExecutor(6) as ex:
        mixes = dict(zip(new, ex.map(lambda k: o.app_models(new[k]["slug"]), new)))
    add = []
    for k, a in new.items():
        mix = mixes.get(k) or {}
        total = sum(mix.values())
        models, open_tok, cn_tok, usd_open, usd_total = [], 0, 0, 0.0, 0.0
        for perm, t in sorted(mix.items(), key=lambda x: -x[1]):
            m = o.resolve(cat, perm)
            usd = t * m["usd_per_tok"]
            usd_total += usd
            if m["open_weight"]:
                open_tok, usd_open = open_tok + t, usd_open + usd
            if m["lab"] in o.CN_LABS:
                cn_tok += t
            models.append({"model": m["id"], "tokens": t, "open_weight": m["open_weight"], "cn_lab": m["lab"] in o.CN_LABS, "usd": round(usd)})
        byok = bool(a.get("source_code_url")) or "github.com" in (a["url"] or "") or bool(set(a["categories"]) & {"cli-agent", "ide-extension"})
        cls = owners.get(k) or ("byok_tool" if byok else "unknown")
        a["bill_owner"] = {"own_bill": "app", "byok_tool": "end_users", "gateway": "gateway"}.get(cls, "unknown")
        add.append({**a, "domain": o.domain_of(a["url"] or ""), "models": models[:10], "mix_tokens": total,
                    "open_share": round(open_tok / total, 3) if total else 0, "open_tokens": open_tok,
                    "cn_share": round(cn_tok / total, 3) if total else 0, "est_usd_open": round(usd_open), "est_usd_total": round(usd_total),
                    "source_url": f"https://openrouter.ai/apps/{a['slug']}" if a["slug"] else "https://openrouter.ai/apps",
                    "added": str(date.today())})
    out = sorted(old + add, key=lambda x: (-x["est_usd_open"], -x["rank_tokens"]))
    save(RAW / "openrouter.json", out)
    print(f"[openrouter+] {len(add)} apps added ({len(out)} total); bill owner: "
          f"{ {v: sum(1 for x in add if x['bill_owner'] == v) for v in ('app', 'end_users', 'gateway', 'unknown')} }")
    return add


if __name__ == "__main__":
    for r in sorted(run(), key=lambda x: -x["rank_tokens"]):
        print(f"{r['rank_tokens']/1e9:>8.1f}B  open {r['open_share']:.0%}  {r['bill_owner']:9} {r['title'][:34]:34} {r['domain']}")
