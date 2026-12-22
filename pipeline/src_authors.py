"""Who writes the account's engineering posts about AI? Read from its own blog feed (the same feeds src_events reads).

A post about models, agents, evals, fine-tuning or inference names the engineer who built it: a contact who has
public work on exactly the stack Fireworks sells into, and the post itself is the opener.
Kept only when:
  - the post is from the last 12 months and its title is about AI work (not a funding, hiring or culture post)
  - the author is a person (two words, not the company, not "Team" / "Editorial" / "Staff")
  - code finds the author's name on the post page itself (the feed alone isn't proof)
Output: data/raw/authors.json keyed by domain: [{"name", "post", "url", "date"}], newest first, max 3.
"""
import html
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import src_events as E
from common import RAW, SITE, fetch, load, save, strip_html

AI_TITLE = re.compile(E.OPEN + "|" + E.INFRA + r"|\b(ai|llms?|agents?|agentic|models?|evals?|fine[- ]?tun\w*|inference|rag|embeddings?|"
                      r"post[- ]?training|reinforcement|rl|transformers?|gpu|latency|tokens?|prompt\w*|copilot|reasoning)\b", re.I)
NOT_WORK = re.compile(r"rais|funding|series [a-e]\b|seed|valuation|\$\d|acquir|we'?re hiring|join (us|our team)|welcome|meet the|culture|"
                      r"year in review|wrapped|webinar|podcast|event recap", re.I)
# an engineering write-up, not SEO content: "How we built", "Inside", latency, fine-tuning, evals, serving
ENG = re.compile(E.OPEN + "|" + E.INFRA + r"|how we (built|made|scaled|cut|trained|serve|run|evaluate)|we built|building|inside|under the hood|"
                 r"architecture|engineering|lessons|scal(e|ing)|latency|throughput|tok/s|evals?\b|benchmark|post[- ]?mortem|deep dive|"
                 r"introducing .*(model|agent|sandbox|engine|api)", re.I)
SEO = re.compile(r"^\d+ |\b\d+ (best|top|ways|tools|examples|tips)\b|\bbest\b|compared|\bvs\.?\b|how to\b|guide\b|what('?s| is| are) (a|an|the)?|"
                 r"examples|checklist|template|explained|for (marketers|sales|teams)\b|in 20\d\d", re.I)
NOT_PERSON = re.compile(r"\b(team|staff|editorial|editor|admin|marketing|company|engineering|blog|news|press|newsroom|support|research|"
                        r"contributors?|guest|community)\b", re.I)


def person(n, company):
    n = " ".join(html.unescape(re.sub(r"<[^>]+>|\(.*?\)|[\w.+-]+@[\w.-]+", " ", n or "")).split())
    if not n or not re.fullmatch(r"[A-ZÀ-Ý][\w'’.-]+( [A-ZÀ-Ý][\w'’.-]+){1,3}", n) or NOT_PERSON.search(n):
        return None
    if company and company.lower().split()[0] in n.lower():
        return None
    return n


def one(a):
    dom = a["domain"]
    since = (E.TODAY - timedelta(days=365)).isoformat()
    for path in E.FEEDS:
        body = fetch(f"https://{dom}{path}", as_json=False, ttl_hours=72, timeout=10) or ""
        if "<item" not in body and "<entry" not in body:
            continue
        cand = []
        for it in re.findall(r"(?is)<(?:item|entry)\b.*?</(?:item|entry)>", body)[:60]:
            g = lambda tag: html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", " ", (re.search(rf"(?is)<{tag}\b[^>]*>(.*?)</{tag}>", it) or [None, ""])[1])).strip()
            title = " ".join(re.sub(r"<[^>]+>", " ", g("title")).split())
            d = E.iso(g("pubDate") or g("published") or g("updated") or g("dc:date"))
            link = re.sub(r"<[^>]+>", "", g("link")).strip() or (re.search(r'<link[^>]+href="([^"]+)"', it) or [None, ""])[1]
            if not (d and d >= since and title and link and AI_TITLE.search(title) and ENG.search(title)) or NOT_WORK.search(title) or SEO.search(title):
                continue
            raw = g("dc:creator") or g("name") or g("author")
            for n in re.split(r",| and | & ", raw or ""):
                p = person(n, a["name"])
                if p:
                    cand.append({"name": p, "post": title[:120], "url": link, "date": d})
        out, seen = [], set()
        for c in sorted(cand, key=lambda c: c["date"], reverse=True):
            if c["name"] in seen or len(out) >= 3:
                continue
            page = fetch(c["url"], as_json=False, ttl_hours=168, timeout=12) or ""
            if c["name"].lower() in " ".join(strip_html(page).split()).lower():  # the name is on the post itself
                seen.add(c["name"])
                out.append(c)
        return dom, out
    return dom, []


def run():
    accts = [a for a in load(SITE / "app.json")["accounts"] if a.get("domain")]
    with ThreadPoolExecutor(12) as ex:
        out = {d: v for d, v in ex.map(one, accts) if v}
    save(RAW / "authors.json", out)
    print(f"[authors] {len(accts)} accounts; {len(out)} with a checked AI post author; {sum(len(v) for v in out.values())} people")


if __name__ == "__main__":
    run()
