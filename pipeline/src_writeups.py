"""More production write-ups, judged exactly like the ZenML source (src_zenml.judge): Databricks and Anyscale customer
stories, and the vLLM and LMSYS (SGLang) blogs, where companies describe serving open models in production. Code keeps
the sentences that name an open model or serving engine; the agent names the company the page is about (the model's user,
never the vendor) and picks the sentence that shows it runs one; code checks that sentence is on the page.

  python3 pipeline/src_writeups.py   # writes data/raw/writeups.json
"""
import html as H
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import RAW, fetch, save
from src_zenml import OPEN, judge, text_of

COLLECTIONS = {
    "Databricks customer story": ("https://www.databricks.com/en-website-assets/sitemap/sitemap-0.xml", r"databricks\.com/your-ai/customers/[^/]+$"),
    "Anyscale case study": ("https://www.anyscale.com/sitemap.xml", r"case-stud|/customers?/[^/]+$"),
    "vLLM blog": ("https://blog.vllm.ai/sitemap.xml", r"vllm\.ai/blog/20\d\d-"),
    "LMSYS blog": ("https://lmsys.org/sitemap.xml", r"lmsys\.org/blog/20\d\d"),
    # GPU clouds: a customer may only train there, so the judge still needs a sentence showing it runs an open model
    "RunPod case study": ("https://www.runpod.io/sitemap.xml", r"runpod\.io/case-studies/[^/]+$"),
    "Lambda customer story": ("https://lambda.ai/sitemap.xml", r"lambda\.(ai|com)/customer-stories/[^/]+$"),
    "Crusoe customer story": ("https://www.crusoe.ai/sitemap.xml", r"crusoe\.ai/resources/customers/[^/]+$"),
}


def urls():
    out = []
    for label, (sm, rx) in COLLECTIONS.items():
        x = fetch(sm, as_json=False, ttl_hours=24 * 7) or ""
        out += [(label, u) for u in sorted(set(re.findall(r"<loc>([^<]+)</loc>", x))) if re.search(rx, u.rstrip("/"))]
    return out


def one(label, u):
    h = fetch(u, as_json=False, ttl_hours=24 * 30, timeout=20) or ""
    t = text_of(h)
    title = H.unescape((re.search(r"<title>([^<]+)</title>", h) or [None, ""])[1]).strip()
    year = re.search(r"/(20\d\d)[/-]", u) or re.search(r'"datePublished":\s*"(20\d\d)', h) or re.search(r"\b(202[3-6])\b", t[:3000])
    sents = [s[:320] for s in re.split(r"(?<=[.!?])\s+", t) if OPEN.search(s) and 30 < len(s) < 600]
    if not sents or not title:
        return None
    return {"company": f"{title[:120]} ({label})", "topic": title, "year": int(year.group(1)) if year else None, "url": u, "source": u,
            "summary": f"{label}: {title}. The company is the one the page is about (the model's user), not the vendor that published it.",
            "sentences": sents[:5]}


def run():
    U = urls()
    with ThreadPoolExecutor(12) as ex:
        rows = [r for r in ex.map(lambda p: one(*p), U) if r and (r["year"] or 2024) >= 2024]
    keep, why = judge(rows, key="writeups_resolve_v1")
    save(RAW / "writeups.json", {"rows": keep, "dropped": why, "pages": len(U), "matched": len(rows)})
    print(f"[writeups] {len(U)} pages; {len(rows)} name an open model; {len(keep)} companies kept")
    return keep


if __name__ == "__main__":
    for r in run():
        print(f"{r['name'][:28]:28} {r['domain']:24} {r['quote'][:80]}")
