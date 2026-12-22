"""Who from each account has spoken on stage, about what, and what they said about models and providers.

Source: AI Engineer's open conference archive (ai.engineer/data: talks, speakers, organizations, per-talk transcripts;
public JSON, no sign-in). AI Engineer is the conference where Fireworks' buyers (AI engineers and their leads) speak, so
a talk is three things at once:
  a contact     the speaker, named on the speaker's own ai.engineer page, with the title they gave the conference
  a field play  the account's people show up at these events: meet them there, or invite them to the Fireworks booth
  evidence      what they told a room of engineers: models they run, fine-tuning / RL, serving, providers by name,
                quoted from the transcript with a link to the second it was said
Org -> account: the org summary links the account's own domain, or the names match exactly (normalized). Matches a
reviewer rejected sit in config/stage_review.json. Talk dates are the video's publish date on YouTube.
Context only: none of it moves the score. Output: data/raw/stage.json keyed by domain.
"""
import html
import json
import re
from concurrent.futures import ThreadPoolExecutor

from common import RAW, SITE, fetch, load, save

API = "https://ai.engineer/api/data"
ROOT = __import__("pathlib").Path(__file__).resolve().parent.parent
# what a talk can tell Fireworks, in the speaker's own words
SAID = {
    "Fireworks": (r"\bfireworks(\.ai| ai)?\b", "fireworks"),
    "Together AI": (r"\btogether(\.ai| ai)\b", "provider"),
    "Baseten": (r"\bbaseten\b", "provider"),
    "Modal": (r"\bmodal (labs|sandbox|function|gpu)|\bon modal\b", "provider"),
    "Groq": (r"\bgroq\b", "provider"),
    "Cerebras": (r"\bcerebras\b", "provider"),
    "DeepInfra": (r"\bdeep ?infra\b", "provider"),
    "Bedrock": (r"\bbedrock\b", "provider"),
    "Vertex AI": (r"\bvertex( ai)?\b", "provider"),
    "Azure OpenAI": (r"\bazure open ?ai\b", "provider"),
    "vLLM": (r"\bv ?llm\b", "serving"),
    "SGLang": (r"\bsg ?lang\b", "serving"),
    "TensorRT-LLM": (r"\btensor ?rt\b", "serving"),
    "Llama": (r"\bllama\b(?! ?index)", "open_model"),
    "Qwen": (r"\bqwen\b", "open_model"),
    "DeepSeek": (r"\bdeep ?seek\b", "open_model"),
    "Kimi": (r"\bkimi\b", "open_model"),
    "GLM": (r"\bglm\b", "open_model"),
    "Mistral": (r"\bmistral\b", "open_model"),
    "gpt-oss": (r"\bgpt[- ]oss\b", "open_model"),
    "Gemma": (r"\bgemma\b", "open_model"),
    "MiniMax": (r"\bmini ?max\b", "open_model"),
    "Fine-tuning": (r"\bfine[- ]?tun(e|ed|ing)\b|\blora\b|\bsft\b", "practice"),
    "RL": (r"\breinforcement learning\b|\bRL (environment|training|run)s?\b|\bGRPO\b|\bRLHF\b|\bRLVR\b", "practice"),
    "Distillation": (r"\bdistill(ed|ing|ation)?\b", "practice"),
    "Open-weight models": (r"\bopen[- ](source|weight)s? models?\b", "practice"),
    "Latency": (r"\blatency\b|time to first token|\bTTFT\b|tokens per second", "pain"),
    "Inference cost": (r"\b(inference|token|gpu) (cost|bill|spend)s?\b|cost per (token|request|call)", "pain"),
}
CASE_SENSITIVE = {"RL"}
# generic words that only count next to model talk ("fine-tune the result in a live preview" is design, not ML)
NEEDS_MODEL = {"Fine-tuning", "Distillation", "Latency", "Open-weight models"}
MODEL_CTX = r"\bmodels?\b|\bllms?\b|\btoken|inference|\bgpu|weights|\btrain|\blora\b|qwen|llama|deepseek|kimi|mistral|gemma|\bglm\b|\bgpt|claude|gemini|\bms\b|millisecond"
MAX_QUOTES = 6


def norm(x):
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\b(inc|ai|labs?|technologies|the|hq|corp|corporation)\b", "", (x or "").lower()))


def match_orgs(orgs, accts, reject):
    """org slug -> account. A link to the account's own domain in the org summary wins; else an exact normalized name."""
    by_dom = {a["domain"]: a for a in accts}
    by_name = {}
    for a in accts:
        by_name.setdefault(norm(a["name"]), a)
    out = {}
    for o in orgs:
        if o["slug"] in reject:
            continue
        doms = {d.lower().removeprefix("www.") for d in re.findall(r"https?://([A-Za-z0-9.-]+)", o.get("summary") or "")}
        a = next((by_dom[d] for d in doms if d in by_dom), None)
        how = "org page links its site"
        if not a and norm(o["name"]) and norm(o["name"]) in by_name:
            a, how = by_name[norm(o["name"])], "same name"
        if a:
            out[o["slug"]] = (a, o, how)
    return out


def clean_title(title, names):
    """'Building uReview — Will Bond & Ameya Ketkar, Uber' -> 'Building uReview': drop a byline suffix, keep a real subtitle."""
    m = re.search(r"\s+[–—-]\s+([^–—]+)$", title)
    if m and any(n.split()[0].lower() in m.group(1).lower() for n in names if n):
        return title[:m.start()].strip()
    return title.strip()


def published(video_id):
    if not video_id:
        return None
    h = fetch(f"https://www.youtube.com/watch?v={video_id}", ttl_hours=24 * 30, as_json=False, timeout=15) or ""
    m = re.search(r'"uploadDate":"(\d{4}-\d\d-\d\d)', h) or re.search(r'itemprop="datePublished" content="(\d{4}-\d\d-\d\d)', h)
    return m.group(1) if m else None


def scan(segs):
    """segs: [(text, link, at)]. One quote per term, whole words, model context for the generic terms."""
    out, seen = [], set()
    for text, link, at in segs:
        text = " ".join((text or "").split())
        for term, (rx, kind) in SAID.items():
            if term in seen:
                continue
            m = re.search(rx, text, 0 if term in CASE_SENSITIVE else re.I)
            if not m:
                continue
            a0, b0 = max(0, m.start() - 110), min(len(text), m.end() + 110)
            while a0 > 0 and text[a0 - 1] != " ":  # whole words only
                a0 -= 1
            while b0 < len(text) and text[b0] != " ":
                b0 += 1
            q = text[a0:b0].strip()
            if term in NEEDS_MODEL and not re.search(MODEL_CTX, re.sub(rx, " ", q, flags=re.I), re.I):
                continue
            out.append({"term": term, "kind": kind, "quote": ("…" if a0 > 0 else "") + q + ("…" if b0 < len(text) else ""), "at": at, "url": link})
            seen.add(term)
    order = ["fireworks", "provider", "open_model", "practice", "serving", "pain"]
    return sorted(out, key=lambda q: order.index(q["kind"]))


def said(slug, video_id, url):
    """Quotes from the transcript, each linked to the second it was said."""
    segs = fetch(f"{API}/transcript?slug={slug}&format=json", ttl_hours=24 * 30, timeout=30) or []
    if not isinstance(segs, list):
        return []
    rows = []
    for s in segs:
        sec = int((s.get("startMs") or 0) / 1000)
        rows.append((s.get("text"), f"https://www.youtube.com/watch?v={video_id}&t={sec}s" if video_id else url, f"{sec // 60}:{sec % 60:02d}"))
    return scan(rows)


# Sched-hosted AI infra conferences: each session lists its speakers as "title, company" and an abstract
SCHED = ["pytorchconference", "pytorchconferenceeu2026", "aideveu2025", "aiinfrasummit2025", "pytorchdayfrance2025", "ossna2025"]
SCHED_AI = r"\b(llms?|models?|inference|agents?|agentic|training|fine[- ]?tun\w*|pytorch|vllm|sglang|gpu|transformers?|rag|embeddings?|" \
           r"reinforcement|\brl\b|genai|generative|machine learning|\bml\b|\bai\b|neural|tokens?|mcp)\b"
MONTHS = {m: i + 1 for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august", "september",
                                           "october", "november", "december"])}


def sched_text(h):
    return html.unescape(re.sub(r"<[^>]+>", " ", h or ""))


def sched_sessions(ev):
    """[{title, event, date, url, abstract, speakers: [{name, url, role, company}]}] from <ev>.sched.com/list/descriptions/."""
    base = f"https://{ev}.sched.com/"
    h0 = fetch(base + "list/descriptions/", ttl_hours=24 * 14, as_json=False, timeout=90) or ""
    name = re.sub(r"\s*:\s*Full Schedule.*", "", html.unescape((re.search(r"<title>(.*?)</title>", h0, re.S) or [None, ev])[1])).strip()
    # the full listing is truncated: walk every track page too
    urls = [base + "list/descriptions/"] + [base + u for u in sorted(set(re.findall(r'href="(list/descriptions/type/[^"/]+)"', h0)))]
    pages = [(urls[0], h0)] + [(u, fetch(u, ttl_hours=24 * 14, as_json=False, timeout=90) or "") for u in urls[1:]]
    out, seen = [], set()
    for src, blk in [(u, b) for u, h in pages for b in re.split(r'<span class="event ', h)[1:]]:
        m = re.search(r'<a href="(event/[^"]+)"[^>]*class="name">\s*<span class="session-title">(.*?)</span>', blk, re.S)
        if not m or "sched-event-details-role-company" not in blk or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        d = re.search(r"list-single__date\">\s*\w+day (\w+)\s+(\d+), (\d{4})", blk)
        date = f"{d.group(3)}-{MONTHS.get(d.group(1).lower(), 1):02d}-{int(d.group(2)):02d}" if d else None
        abstract = " ".join(sched_text((re.search(r'<div class="tip-description">(.*?)</div>', blk, re.S) or [None, ""])[1]).split())
        sp = [{"name": html.unescape(n).strip(), "url": base + u, "rc": " ".join(sched_text(rc).split())}
              for u, n, rc in re.findall(r'<h2><a href="(speaker/[^"]+)" title="([^"]+)">.*?</h2>\s*(?:<div class="sched-event-details-role-company">(.*?)</div>)?', blk, re.S)]
        out.append({"title": " ".join(sched_text(m.group(2)).split()), "event": name, "date": date, "url": base + m.group(1), "abstract": abstract, "speakers": sp, "listing": src})
    return out


def sched_company(rc, by_name, reject):
    """'Senior Engineer, Cursor' -> the account whose name is one of the comma parts (the last part first)."""
    parts = [p.strip() for p in re.split(r",| @ | at ", rc or "") if p.strip()]
    for p in reversed(parts):
        k = norm(p)
        if k and len(k) >= 3 and k in by_name and k not in reject:
            role = ", ".join(x for x in parts if x != p)
            return by_name[k], role
    return None, None


def run():
    app = load(SITE / "app.json")
    accts = [a for a in app["accounts"] if a.get("domain")]
    reject = set((load(ROOT / "config" / "stage_review.json", {}) or {}).get("reject_orgs", []))
    orgs = fetch(f"{API}/organizations", ttl_hours=72, timeout=60) or []
    speakers = {s["slug"]: s for s in fetch(f"{API}/speakers", ttl_hours=72, timeout=120) or []}
    talks = {t["slug"]: t for t in fetch(f"{API}/talks", ttl_hours=72, timeout=180) or []}
    matched = match_orgs(orgs, accts, reject)

    out = {}
    jobs = []
    for slug, (a, o, how) in matched.items():
        rec = out.setdefault(a["domain"], {"orgs": [], "speakers": [], "talks": []})
        rec["orgs"].append({"name": o["name"], "url": o["url"], "match": how})
        names = {o["name"]}
        for ss in o.get("speakerSlugs") or []:
            s = speakers.get(ss)
            # only people who spoke *for this account* (affiliation recorded at the event), 2025 or later
            if not s or any(p["name"] == s["name"] for p in rec["speakers"]):
                continue
            # spoke *for this account*: an affiliation recorded at a 2025+ event, or the profile's current organization
            aff = [x["eventYear"] for x in s.get("affiliations") or [] if x.get("organization") in names and (x.get("eventYear") or 0) >= 2025]
            if not aff and s.get("organization") not in names:
                continue
            rec["speakers"].append({"name": s["name"], "title": s.get("jobTitle") or "", "url": s["url"],
                                    "year": max(aff) if aff else None, "talks": len(s.get("talkSlugs") or [])})
        for ts in o.get("talkSlugs") or []:
            t = talks.get(ts)
            if t and not any(x["slug"] == ts for x in rec["talks"]):
                rec["talks"].append({"slug": ts, "title": clean_title(t["title"], [x["name"] for x in t.get("speakers") or []] + [o["name"]]), "event": t.get("event") or "",
                                     "url": t["url"], "video": t.get("videoId"),
                                     "speakers": [s["name"] for s in t.get("speakers") or []],
                                     "topics": [x["name"] for x in t.get("topics") or []][:4]})
                jobs.append((a["domain"], len(rec["talks"]) - 1))

    # Sched conferences (PyTorch, AI_dev, AI Infra Summit...): speakers named with their company on the session page
    by_name = {}
    for a in accts:
        by_name.setdefault(norm(a["name"]), a)
    rej_names = set((load(ROOT / "config" / "stage_review.json", {}) or {}).get("reject_sched_companies", []))
    for ev in SCHED:
        for ses in sched_sessions(ev):
            if not ses["date"] or ses["date"] < "2025-01-01" or re.search(r"additional fee|pre-registration|co-located|poster (presentations|session)|^(lunch|break|registration)", ses["title"], re.I):
                continue
            if not re.search(SCHED_AI, ses["title"] + " " + ses["abstract"], re.I):
                continue  # Open Source Summit also runs Linux kernel and container talks: only AI work counts here
            hit = {}
            for sp in ses["speakers"]:
                a, role = sched_company(sp["rc"], by_name, rej_names)
                if a:
                    hit.setdefault(a["domain"], (a, []))[1].append((sp, role))
            for dom, (a, sps) in hit.items():
                rec = out.setdefault(dom, {"orgs": [], "speakers": [], "talks": []})
                if not any(o["url"] == f"https://{ev}.sched.com/" for o in rec["orgs"]):
                    rec["orgs"].append({"name": ses["event"], "url": f"https://{ev}.sched.com/", "match": "speaker's company on the session page"})
                for sp, role in sps:
                    if not any(p["name"] == sp["name"] for p in rec["speakers"]):
                        rec["speakers"].append({"name": sp["name"], "title": role or "", "url": sp["url"], "year": int(ses["date"][:4]), "talks": 1, "event": ses["event"]})
                if not any(t["url"] == ses["url"] for t in rec["talks"]):
                    rec["talks"].append({"slug": None, "title": clean_title(ses["title"], [x["name"] for x in ses["speakers"]]), "event": ses["event"],
                                         "url": ses["url"], "video": None, "date": ses["date"], "speakers": [x["name"] for x in ses["speakers"]],
                                         "topics": [], "source": "abstract", "listing": ses["listing"], "said": scan([(ses["abstract"], ses["url"], None)])[:MAX_QUOTES]})

    def fill(job):
        dom, i = job
        t = out[dom]["talks"][i]
        t["date"] = published(t["video"])
        t["said"] = said(t["slug"], t["video"], t["url"])[:MAX_QUOTES]
        t["source"] = "transcript"
        return job

    with ThreadPoolExecutor(8) as ex:
        list(ex.map(fill, jobs))
    for rec in out.values():
        rec["talks"].sort(key=lambda t: t.get("date") or "", reverse=True)
        for sp in rec["speakers"]:  # no event year on record: the year of its latest talk
            sp["year"] = sp["year"] or max((int(t["date"][:4]) for t in rec["talks"] if t.get("date") and sp["name"] in t["speakers"]), default=None)
        rec["speakers"] = [sp for sp in rec["speakers"] if (sp["year"] or 0) >= 2025]
        rec["speakers"].sort(key=lambda s: (-s["year"], -s["talks"]))
    out = {d: r for d, r in out.items() if r["speakers"] or r["talks"]}
    save(RAW / "stage.json", out)
    from collections import Counter
    c = Counter(q["term"] for r in out.values() for t in r["talks"] for q in t["said"])
    print(f"[stage] {len(matched)} orgs -> {len(out)} accounts; {sum(len(r['speakers']) for r in out.values())} speakers, "
          f"{sum(len(r['talks']) for r in out.values())} talks; said: {dict(c.most_common(20))}")


if __name__ == "__main__":
    run()
