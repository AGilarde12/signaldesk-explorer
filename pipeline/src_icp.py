"""ICP + personas from closed-won evidence. Instead of guessing "who should we talk to", read every public customer story
for Fireworks and its five closest competitors and record who was quoted as the champion, what kind of company it was,
and why they bought. Aggregated in plays.py into: segment → champion titles → buying trigger.

Sonnet opens each story (they're JS-rendered) and extracts only what's on the page."""
import json
import re
from concurrent.futures import ThreadPoolExecutor

import llm
from common import CONFIG, RAW, load, save

SEGMENTS = ["AI-native startup (<200 people)", "AI-native scaleup (200+ people)", "Software company adding AI",
            "Enterprise / non-tech"]
TRIGGERS = ["cost", "latency", "fine-tuning / customization", "throughput / scale", "open-model choice",
            "data control / compliance", "reliability"]
USE_CASES = ["coding agents / dev tools", "voice / realtime", "search / RAG / research agents", "consumer chat / companion",
             "vertical: health", "vertical: legal / finance", "enterprise copilot / workflow", "media / content", "other"]


def batch_prompt(rows):
    items = "\n".join(f"- {r['customer']} | vendor: {r['vendor']} | {r.get('source') or 'find the ' + r['vendor'] + ' case study'}"
                      for r in rows)
    return f"""For each customer below, open the inference vendor's case study / customer story (URL given, or find it on the
vendor's site) and extract ONLY what the page says.

{items}

For each, return:
- champion: every person quoted or named as leading the project, with their exact title as printed (name + title). Empty list if none.
- segment: one of {json.dumps(SEGMENTS)}
- employees: rough headcount band if stated or widely known ("1-50", "51-200", "201-1000", "1000+"), else null
- use_case: one of {json.dumps(USE_CASES)}
- triggers: the reasons the story gives for choosing the vendor, from {json.dumps(TRIGGERS)} (1-3)
- models: model families named (e.g. "Llama", "DeepSeek", "Qwen", "fine-tuned in-house")
- metric: the headline result quoted, verbatim-ish, or null
- source: the URL you actually read

Return a JSON array only: [{{"customer": "...", "vendor": "...", "champion": [{{"name": "...", "title": "..."}}], "segment": "...",
"employees": "...", "use_case": "...", "triggers": ["..."], "models": ["..."], "metric": "...", "source": "..."}}]"""


def run():
    fw = load("customers.json", {}).get("customers", [])
    comp = load(RAW / "competitors.json", []) or []
    rows = [{"customer": c["name"], "vendor": "Fireworks AI", "source": None} for c in fw]
    rows += [{"customer": c["customer"], "vendor": c["competitor"], "source": c.get("source")} for c in comp]
    batches = [rows[i:i + 8] for i in range(0, len(rows), 8)]

    def go(ib):
        i, b = ib
        return llm.ask(f"icp_stories_v1_{i:02d}", batch_prompt(b), timeout=900) or []

    with ThreadPoolExecutor(max_workers=6) as ex:
        out = [r for res in ex.map(go, enumerate(batches)) for r in res if isinstance(r, dict) and r.get("customer")]
    save(RAW / "icp_stories.json", out)
    n_ch = sum(1 for r in out if r.get("champion"))
    print(f"[icp] {len(out)} customer stories read, {n_ch} with a named champion")
    return out


if __name__ == "__main__":
    for r in run():
        print(f"{r.get('vendor', '')[:10]:10} {r['customer'][:24]:24} {r.get('segment', '')[:22]:22} "
              f"{'; '.join(c.get('title', '') for c in r.get('champion') or [])[:60]}")
