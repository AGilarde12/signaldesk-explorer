"""Status pages, two ways.

1. The account's own status page. Atlassian Statuspage serves a public JSON API, and companies list the upstream
   services they depend on as components ("OpenAI API", "Anthropic", "Together AI"). That's the stack, in their words.
2. Competitors' status pages. Together, Groq, Baseten, DeepInfra, Replicate, Modal and OpenRouter publish incident
   history for internal context only. Incidents are never acquisition signals or outreach reasons.
Output: data/raw/status.json {"accounts": {domain: {...}}, "incumbents": {vendor: {...}}}
"""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from common import RAW, SITE, fetch, load, save
from src_vendors import AI

INCUMBENTS = {"Together AI": "https://status.together.ai", "Groq": "https://groqstatus.com", "Baseten": "https://status.baseten.co",
              "DeepInfra": "https://status.deepinfra.com", "Replicate": "https://www.replicatestatus.com", "Modal": "https://status.modal.com",
              "OpenRouter": "https://status.openrouter.ai", "Fireworks": "https://status.fireworks.ai"}


def own(domain):
    root = domain.split(".")[0]
    for base in (f"https://status.{domain}", f"https://{root}.statuspage.io", f"https://status.{root}.com"):
        j = fetch(f"{base}/api/v2/components.json", ttl_hours=72, timeout=10)
        if not isinstance(j, dict) or "components" not in j:
            continue
        page = (j.get("page") or {}).get("url") or base
        if domain.split(".")[0] not in page.lower():  # a guessed status.<root>.com must actually be theirs
            continue
        names = [c.get("name") or "" for c in j["components"]]
        hits = {}
        for n in names:
            for v, rx in AI.items():
                if re.search(rx, n.lower()):
                    hits.setdefault(v, n)
        return domain, {"page": page, "n_components": len(names), "ai_vendors": hits}
    return domain, None


def incidents(name, base, days=30):
    j = fetch(f"{base}/api/v2/incidents.json", ttl_hours=12, timeout=12)
    if not isinstance(j, dict):
        return name, None
    since = datetime.now(timezone.utc) - timedelta(days=days)
    out = []
    for i in j.get("incidents") or []:
        try:
            at = datetime.fromisoformat((i.get("created_at") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if at >= since and i.get("impact") in ("major", "critical", "minor"):
            out.append({"name": i.get("name"), "impact": i.get("impact"), "date": at.date().isoformat(), "url": i.get("shortlink") or f"{base}/incidents/{i.get('id')}"})
    return name, {"page": base, "n_30d": len(out), "major_30d": sum(1 for x in out if x["impact"] in ("major", "critical")), "incidents": out[:8]}


def run():
    d = load(SITE / "data.json")
    doms = sorted({a["domain"] for a in d["accounts"] if a.get("domain")})
    with ThreadPoolExecutor(12) as ex:
        acc = {k: v for k, v in ex.map(own, doms) if v}
        inc = {k: v for k, v in ex.map(lambda kv: incidents(*kv), INCUMBENTS.items()) if v}
    save(RAW / "status.json", {"accounts": acc, "incumbents": inc})
    print(f"[status] {len(acc)} accounts run a public status page, {sum(1 for v in acc.values() if v['ai_vendors'])} list an AI vendor; "
          f"incumbents: " + ", ".join(f"{k} {v['n_30d']} ({v['major_30d']} major)" for k, v in inc.items()))


if __name__ == "__main__":
    run()
