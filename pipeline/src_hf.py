"""Hugging Face: does the company publish fine-tunes of open-weight models? Feeds the fine-tune campaign.

Org name is guessed from the domain and company name, then VERIFIED: the HF org's display name must match the company
name (a short domain stem like "pi" otherwise matches someone else's org). Unverified guesses are dropped.
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from common import RAW, SITE, fetch, save

BASES = re.compile(r"llama|qwen|deepseek|mistral|mixtral|gemma|kimi|nemotron|phi|gpt-oss|olmo|smol|glm|minimax", re.I)
norm = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower().replace(" ai", "").replace("inc", ""))


def candidates(a):
    stem = a["domain"].split(".")[0]
    name = re.sub(r"\(.*?\)|[^A-Za-z0-9\-]", "", a["name"])
    return [c for c in dict.fromkeys([stem, name, stem + "-ai", stem + "ai", name.lower()]) if len(c) >= 3]


def scan(a):
    for org in candidates(a):
        ov = fetch(f"https://huggingface.co/api/organizations/{org}/overview", ttl_hours=168) or {}
        full = ov.get("fullname") or ""
        if not full or not (norm(full) == norm(a["name"]) or norm(full) == norm(a["domain"].split(".")[0])):
            continue
        models = fetch(f"https://huggingface.co/api/models?author={org}&limit=100&full=true", ttl_hours=72)
        if not isinstance(models, list):
            continue
        ft = [{"id": m["id"], "downloads": m.get("downloads", 0), "url": f"https://huggingface.co/{m['id']}", "modified": (m.get("lastModified") or "")[:10]}
              for m in models if BASES.search(m["id"]) or any(t.startswith("base_model:") for t in m.get("tags", []))]
        return {"domain": a["domain"], "org": org, "org_name": full, "models": len(models), "finetune_count": len(ft),
                "open_model_finetunes": sorted(ft, key=lambda x: -x["downloads"])[:8], "scanned_at": datetime.now(timezone.utc).isoformat()[:10]}
    return None


def run():
    d = json.loads((SITE / "data.json").read_text())
    A = [a for a in d["accounts"] if a.get("domain") and "." in a["domain"]]
    with ThreadPoolExecutor(8) as ex:
        res = [r for r in ex.map(scan, A) if r]
    save(RAW / "hf.json", {r["domain"]: r for r in res})
    print(f"[hf] {len(A)} accounts: {len(res)} verified HF orgs, {sum(1 for r in res if r['finetune_count'])} publish open-model fine-tunes")


if __name__ == "__main__":
    run()
