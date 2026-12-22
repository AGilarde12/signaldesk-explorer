"""Pathfinder: for each top account, find the buying center and a credible path to each person.

Modeled on Clay's published outbound agents (first-party warmth -> third-party why-now -> buying center -> copy) and
Vercel's rule: the model finds and explains, code decides. Sonnet + web returns people with a PUBLIC trail and the
company's investors; strength of each path is ranked in route.py, not by the model.

Path types the agent may return (strongest first, ranked in code):
  alum          worked at a Fireworks customer before (shipped on Fireworks already)
  builder       public artifact about their own inference stack: talk, blog post, paper, GitHub repo/issue, HF model
  hiring        named hiring manager / team lead on an open AI-infra role
  community     active where Fireworks already is (Forge, AI Engineer, vLLM/SGLang community, OSS project Fireworks uses)
  founder       founder / CTO with no other trail (cold but correct at seed/A)
Investors are matched against Fireworks' cap table in code (portfolio intro path).
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor

import llm
from common import RAW, SITE, load, save

FW_CUSTOMERS = ("Notion, Cursor, Quora, Uber, DoorDash, Upwork, Sourcegraph, Cresta, Genspark, Factory, Gumloop, Heidi Health, "
                "Vercel, Zeta Global, Trilogy, Sentient, RADPAIR, Phylo, Paper Instruments, Samsung, Verizon")


def packet(a, vendors):
    o = a.get("openrouter") or {}
    b = a.get("brief") or {}
    models = ", ".join(f"{m['model']} ({m['tokens']/1e9:.0f}B tok/mo)" for m in (o.get("models") or [])[:4])
    known = [f"{c['name']} ({c.get('why','')[:80]})" for c in (a.get("contacts") or {}).get("known", [])][:4]
    known += [f"{w['name']} ({w.get('title','')})" for w in b.get("who") or []][:3]
    hiring = a.get("hiring") or {}
    v = vendors.get(a["domain"]) or {}
    return "\n".join(x for x in [
        f"Company: {a['name']} ({a['domain']}). {a.get('description') or ''}",
        f"Segment: {a.get('segment')}", f"Models on OpenRouter: {models}" if models else "",
        f"AI vendors on its own legal pages: {', '.join(v.get('vendors', {}))}" if v else "",
        f"Open AI/ML roles: {', '.join(j.get('title','') for j in (hiring.get('ai_roles') or hiring.get('roles') or [])[:5])}" if hiring else "",
        f"Existing names, as search inputs only (never refer to this list in your output): {'; '.join(known)}" if known else "",
        f"Our read: {b.get('reason','')}"] if x)


def one(a, vendors):
    key = f"ways_{a['key'].replace('/', '_').replace(':', '_')}"
    prompt = f"""{packet(a, vendors)}

You are mapping the way in for Fireworks AI (open-model inference, fine-tuning, dedicated deployments) at this company.
Find up to 5 real people at {a['name']} who would evaluate or buy inference, and for each the most credible PUBLIC path to them:
- "alum": they previously worked at a Fireworks customer ({FW_CUSTOMERS}) — say where and when.
- "builder": they published something about this company's AI stack: a talk, podcast, blog post, paper, GitHub repo/issue/PR, Hugging Face model. Give the artifact.
- "hiring": they are the named hiring manager or team lead for an open AI/ML/infra role.
- "community": they speak at / organize / maintain something in Fireworks' world (AI Engineer, vLLM, SGLang, LangChain, an OSS project).
- "founder": founder or CTO with none of the above.
Prefer hands-on technical leaders (CTO, head of AI/ML, ML infra lead, founding engineer) over sales or marketing people.
Also list the company's investors (latest rounds) from a funding announcement, Crunchbase snippet or VC portfolio page.
Only include people you found on a page that ties them to {a['name']} now. No guesses, no namesakes.
Return fewer people when fewer have supported paths. Describe the artifact or relationship in 18 words or fewer; never explain
why you included someone. Keep evidence of technical work separate from evidence of current employment: an old paper is not a current role.
Return JSON only:
{{"stage": "seed|A|B|C+|public|bootstrapped|unknown", "investors": [{{"name": "...", "source": "url"}}],
 "people": [{{"name": "...", "title": "...", "path": "alum|builder|hiring|community|founder",
   "detail": "<=25 words: the specific prior employer / artifact / role / project", "artifact_url": "url or null",
   "artifact_date": "YYYY-MM or null", "source": "url tying them to the company", "x": "handle or null", "github": "login or null"}}]}}"""
    r = llm.ask(key, prompt, timeout=600) or {}
    return a["key"], (r if isinstance(r, dict) else {})


def targets(d, n):
    A = [a for a in d["accounts"] if (a.get("brief") or {}).get("verdict") in ("pursue", "partner") and not a.get("existing_customer")]
    A.sort(key=lambda a: -(a.get("priority") or 0))
    return A[:n]


def targets_sdr(d, n):
    """The SDR lanes' bottleneck: high-fit AI-native accounts with nobody named. This is what Clay/Harmonic would fill."""
    A = [a for a in d["accounts"] if a.get("fit", 0) >= 60 and "AI-native" in (a.get("segment") or "") and not a.get("existing_customer")
         and (a.get("brief") or {}).get("verdict") not in ("skip", "pursue", "partner")]
    A.sort(key=lambda a: -(a.get("priority") or 0))
    return A[:n]


def run(n=45, workers=6, which="top"):
    d = json.loads((SITE / "data.json").read_text())
    vendors = load(RAW / "vendors.json", {})
    with ThreadPoolExecutor(workers) as ex:
        res = dict(ex.map(lambda a: one(a, vendors), (targets(d, n) if which == 'top' else targets_sdr(d, n))))
    prev = load(RAW / "ways.json", {}) or {}
    res = {**prev, **res}
    save(RAW / "ways.json", res)
    ppl = [p for r in res.values() for p in r.get("people", [])]
    from collections import Counter
    print(f"[ways] {len(res)} accounts, {len(ppl)} people, paths {Counter(p.get('path') for p in ppl)}, "
          f"with investors {sum(1 for r in res.values() if r.get('investors'))}")
    return res


if __name__ == "__main__":
    import sys
    run(n=int(sys.argv[2]) if len(sys.argv) > 2 else 45, which=sys.argv[1] if len(sys.argv) > 1 else "top")
