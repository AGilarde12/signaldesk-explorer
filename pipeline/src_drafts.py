"""Drafts, written last: after the brief, the vendor pages and the Pathfinder, so the draft is addressed to the person the
app actually recommends and uses only facts that survived the checks. No web tools: it may only use the packet.

Keyed by account + recipient + facts hash + prompt version, so a new top person or new evidence means a new draft.
"""
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, SITE, save

V = "draft_v4"
COVER = {"exact": "listed on Fireworks", "variant": "listed on Fireworks as a different build", "family": "only an earlier version is listed on Fireworks",
         "none": "not listed on Fireworks", "closed": "closed model", "unknown": "weights not public"}
RULES = """Rules:
- Greet the recipient by first name. Then one relevant observation and one question. That's the whole message.
- At most 65 words. There is no minimum. Shorter is better.
- Use at most ONE workload metric, stated exactly as given. Mention model coverage only if the question depends on it, and then
  exactly as given ("listed", "a different build", "only an earlier version"). Never say a model is on Fireworks if it isn't listed.
- Do not reproduce the research. No biography ("as the founder who launched..."), no flattery ("you'll know X better than anyone"),
  no explaining why you're writing to them ("so I'm writing to you directly"), no model inventories, no "[Name]" signatures.
- The question is about their evaluation or setup (a benchmark on their workload, or for open-source tools whether a provider option
  would help). Never claim lower latency, lower cost, reliability, credits, discounts, SLAs or pricing. No dollar amounts.
- A shared investor is not an introduction: don't mention it.
- Never say "I saw you forked/starred" unless the path says so and it is within the last year.
- channel: "email" by default; "x" only if the packet gives an X handle and no other path; "github" for open-source maintainers,
  written as a short issue/discussion post (no subject line etiquette, no signature)."""


def packet(a):
    b = a.get("brief") or {}
    w = a.get("way_in") or {}
    p = (w.get("paths") or [None])[0] or next(({"name": x["name"], "title": x.get("title", ""), "label": "named in the brief", "detail": x.get("why", "")}
                                                for x in b.get("who") or [] if x.get("name")), None)
    if not p:
        return None, None
    ms = [f"- {m['model']}: {m['tokens']/1e9:.0f}B tokens/mo, {COVER.get(m.get('fw'), 'unknown')}" for m in ((a.get("openrouter") or {}).get("models") or [])[:5]]
    v = a.get("vendors") or {}
    lines = [f"Account: {a['name']} ({a.get('domain')}). {a.get('description') or ''}", f"Segment: {a.get('segment')}. Agent verdict: {b.get('verdict')}. {b.get('reason','')}",
             "Models on OpenRouter this month:\n" + "\n".join(ms) if ms else "Not on OpenRouter's public rankings.",
             f"AI vendors on their own legal page: {', '.join(v.get('names', []))}" if v else "",
             "Why now:\n" + "\n".join(f"- {n.get('date') or 'undated'}: {n['fact']}" for n in (b.get("why_now") or [])[:3]),
             f"Recipient: {p['name']}, {p.get('title','')}. Path: {p.get('label','')}. {p.get('detail','')}" + (" (unverified: don't lean on it)" if p.get("unverified") else ""),
                          "Users of this tool can bring their own keys: ask whether a direct Fireworks provider option would help. Don't claim the company itself buys no inference." if a.get("route") == "partner" else ""]
    return "\n".join(x for x in lines if x), p


def one(a):
    pk, p = packet(a)
    if not pk:
        return a["key"], None
    h = hashlib.sha1((V + pk).encode()).hexdigest()[:12]
    prompt = f"""Write the first outreach message from a Fireworks AI rep (open-model inference, fine-tuning, dedicated deployments) using ONLY this packet.

{pk}

{RULES}

Return JSON only: {{"channel": "email|x|github", "subject": "lowercase, under 8 words", "body": "..."}}"""
    r = llm.ask(f"{V}_{re.sub(r'[^a-z0-9]+', '_', a['key'])}_{h}", prompt, tools=(), timeout=300)
    if isinstance(r, dict) and r.get("body"):
        r["to"] = p["name"]
        r["v"] = V
        return a["key"], r
    return a["key"], None


def targets(d):
    return [a for a in d["accounts"] if a.get("brief") and a["brief"].get("verdict") != "skip" and not a.get("existing_customer")
            and a.get("route") != "self_serve" and ((a.get("way_in") or {}).get("paths") or any(w.get("name") for w in a["brief"].get("who") or []))]


def run(workers=6):
    d = json.loads((SITE / "data.json").read_text())
    T = targets(d)
    with ThreadPoolExecutor(workers) as ex:
        res = {k: r for k, r in ex.map(one, T) if r}
    save(RAW / "drafts.json", res)
    print(f"[drafts] {len(res)} of {len(T)} accounts drafted")
    return res


if __name__ == "__main__":
    run()
