"""'Own your model' teams on Hugging Face: organizations that published a fine-tune or LoRA adapter of an open base model
Fireworks serves, in the last 60 days. Fireworks' deep dive: its wins are teams post-training open models they own.

Only organizations count, and only verified ones or ones on a paid HF plan (team / enterprise): a company, not a hobbyist.
Matched to accounts by organization name. Unmatched companies are listed for the domain resolver.
Output: data/raw/hf_ownmodel.json: {"orgs": {org: {fullname, plan, verified, users, models: [{id, base, created}]}}}
"""
import urllib.parse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from common import RAW, fetch, save

LABS = ["Qwen", "meta-llama", "openai", "deepseek-ai", "moonshotai", "zai-org", "google", "mistralai", "nvidia", "MiniMaxAI"]
SINCE = (date(2026, 11, 9) - timedelta(days=60)).isoformat()


def bases():
    out = []
    for lab in LABS:
        ms = fetch(f"https://huggingface.co/api/models?author={lab}&sort=downloads&direction=-1&limit=12", ttl_hours=72) or []
        out += [m["id"] for m in ms if isinstance(m, dict) and "gguf" not in m["id"].lower()][:8]
    return out


def derived(base):
    rows = []
    for rel in ("finetune", "adapter"):
        q = urllib.parse.quote(f"base_model:{rel}:{base}")
        ms = fetch(f"https://huggingface.co/api/models?filter={q}&sort=createdAt&direction=-1&limit=100", ttl_hours=72) or []
        rows += [(m["id"], base, (m.get("createdAt") or "")[:10]) for m in ms if isinstance(m, dict) and (m.get("createdAt") or "")[:10] >= SINCE]
    return rows


def run():
    B = bases()
    with ThreadPoolExecutor(8) as ex:
        rows = [r for rs in ex.map(derived, B) for r in rs]
    by_author = defaultdict(list)
    for mid, base, d in rows:
        by_author[mid.split("/")[0]].append({"id": mid, "base": base, "created": d})

    def org(a):
        o = fetch(f"https://huggingface.co/api/organizations/{a}/overview", ttl_hours=168)
        return a, o if isinstance(o, dict) and o.get("name") else None

    with ThreadPoolExecutor(8) as ex:
        info = dict(ex.map(org, list(by_author)))
    out = {}
    for a, o in info.items():
        if not o or a in LABS or not (o.get("isVerified") or o.get("plan") in ("team", "enterprise")):
            continue
        out[a] = {"fullname": o.get("fullname") or a, "plan": o.get("plan"), "verified": bool(o.get("isVerified")),
                  "users": o.get("numUsers"), "models": sorted(by_author[a], key=lambda m: m["created"], reverse=True)[:5]}
    save(RAW / "hf_ownmodel.json", {"since": SINCE, "bases": len(B), "orgs": out})
    print(f"[hf-ownmodel] {len(B)} base models, {len(rows)} recent derivatives, {len(by_author)} authors, {len(out)} verified/paid orgs")


if __name__ == "__main__":
    run()
