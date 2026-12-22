"""Who at the company publishes on LLMs: OpenAlex lists each paper's authors with the affiliation printed on the paper.
For companies with no public repos (Zoom, Lenovo, Deloitte, Snowflake research), the people writing papers on serving,
speculative decoding, distillation or fine-tuning under the company's name are the in-house model team.

Code decides: the paper is from the last 18 months; the author's own affiliation string on that paper STARTS with the
company name (so "University of X, visiting Perplexity" or a word match inside a title doesn't count); the title or
abstract is about LLM work. Inference/serving and fine-tuning papers rank first. A paper proves the work, not today's
job, so every author goes through src_verify before a rep sees them.
Output: data/raw/papers.json keyed by account key: [{name, n, topics, papers: [{title, url, date, kind}]}].
"""
import re
import sys
import urllib.parse
from collections import defaultdict
from datetime import date

from common import RAW, SITE, fetch, load, save

LLM = re.compile(r"language models?|\bllms?\b|\bslms?\b|post-?training|instruction[- ]tun|speculative decoding|\btokens?\b.*\bmodel|"
                 r"chain[- ]of[- ]thought|\bmoe\b|mixture[- ]of[- ]experts|\brlhf\b|preference optimi", re.I)  # about language models, not vision or kernels
SERVING = re.compile(r"inference|serving|speculative|decoding|latency|throughput|quantiz|kv.?cache|kernel|distill|compression|rdma|"
                     r"batching|efficient|moe\b|mixture", re.I)
TUNING = re.compile(r"fine-?tun|post-?train|preference|reward|rlhf|\brl\b|reinforcement|instruction|alignment|sft\b", re.I)
# the company name as an employer, not a word: "Zoom Communications", "Snowflake Inc.", "Perplexity AI", "Lenovo Research"
SUFFIX = r"\W*(inc\b|ai\b|corp|communications|video|research|labs?\b|technolog|ltd|gmbh|llp|consulting|\(|$)"


def names(a):
    n = re.sub(r"\s*\(.*?\)", "", a["name"]).strip()
    out = {n, n.removesuffix(" AI").strip()}
    return [x for x in out if len(x) >= 4]


def works(name):
    q = urllib.parse.quote(f'"{name}"')
    since = f"{date.today().year - 2}-{date.today().month:02d}-01"
    u = (f"https://api.openalex.org/works?filter=raw_affiliation_strings.search:{q},from_publication_date:{since}"
         f"&per_page=100&select=id,title,publication_date,authorships,doi,primary_location,abstract_inverted_index")
    r = fetch(u, ttl_hours=168) or {}
    return r.get("results") or []


def abstract(w):
    inv = w.get("abstract_inverted_index") or {}
    pos = sorted((i, t) for t, ix in inv.items() for i in ix)
    return " ".join(t for _, t in pos)


def one(a):
    people = defaultdict(lambda: {"papers": []})
    for nm in names(a):
        rx = re.compile(r"^\W*" + re.escape(nm) + SUFFIX, re.I)
        for w in works(nm):
            text = f"{w.get('title') or ''} {abstract(w)}"
            if not LLM.search(w.get("title") or "") and len(LLM.findall(text)) < 2:  # the title, or the abstract more than in passing
                continue
            kind = "serving" if SERVING.search(w.get("title") or "") else "tuning" if TUNING.search(w.get("title") or "") else "llm"
            loc = (w.get("primary_location") or {}).get("landing_page_url") or w.get("doi") or w["id"]
            for au in w.get("authorships") or []:
                aff = [s for s in au.get("raw_affiliation_strings") or [] if rx.search(s or "") and not re.search(r"universit|college|institute of|school", s, re.I)]
                if not aff:
                    continue
                n = (au.get("author") or {}).get("display_name") or ""
                if len(n.split()) < 2 or re.search(r"\bagent\b|^[A-Z]\.? ", n):  # "D Lee" is not a name a rep can use
                    continue
                p = people[n]
                if all(x["title"] != w["title"] for x in p["papers"]):
                    p["papers"].append({"title": (w.get("title") or "")[:160], "url": loc, "date": w.get("publication_date"), "kind": kind})
    out = []
    for n, p in people.items():
        ps = sorted(p["papers"], key=lambda x: (x["kind"] != "serving", x["kind"] != "tuning", -int((x["date"] or "0").replace("-", "")[:8] or 0)))
        out.append({"name": n, "n": len(ps), "topics": sorted({x["kind"] for x in ps}), "papers": ps[:3]})
    out = [p for p in out if set(p["topics"]) & {"serving", "tuning"} or p["n"] >= 3]  # one general LLM paper is a byline, not a model team
    score = lambda p: (-("serving" in p["topics"]) * 2 - ("tuning" in p["topics"]) - min(p["n"], 4))
    return sorted(out, key=score)[:5]


def run(n=60):
    """Companies big enough to have a model team (over 200 people): a startup's 'papers' are a name collision."""
    app = load(SITE / "app.json")
    entry = load(RAW / "entry.json", {}) or {}
    big = lambda a: (entry.get(a["key"]) or {}).get("stage") in ("200-2000", "enterprise") or ((entry.get(a["key"]) or {}).get("team_size") or 0) > 200
    acc = sorted([a for a in app["accounts"] if a.get("priority") is not None and not a.get("existing_customer")], key=lambda a: -a["priority"])[:n]
    acc = [a for a in acc if big(a)]
    out = {}
    for a in acc:
        r = one(a)
        if r:
            out[a["key"]] = r
            print(f"  {a['name']}: " + ", ".join(f"{p['name']} ({p['n']}, {'/'.join(p['topics'])})" for p in r), flush=True)
    save(RAW / "papers.json", out)
    print(f"[papers] {n} accounts; {len(out)} with authors publishing on LLMs under the company name; {sum(map(len, out.values()))} people")


if __name__ == "__main__":
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 60)
