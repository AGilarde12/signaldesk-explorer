"""Frontend bundles: apps that call a model API from the browser (or ship a provider SDK client-side) leave the
provider's API host in their JavaScript. We fetch the home page and the app subdomain, follow their own <script> tags,
and grep for inference API hosts.
Integrity rule: a bundle naming 4+ providers is a provider PICKER (BYOK settings screen), not a stack, so it's recorded
as byok_picker and never counts as paying for inference.
Output: data/raw/bundles.json keyed by domain.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit

from common import RAW, SITE, fetch, load, save

HOSTS = {"OpenAI": r"api\.openai\.com", "Anthropic": r"api\.anthropic\.com", "Google Gemini / Vertex AI": r"generativelanguage\.googleapis\.com|aiplatform\.googleapis\.com",
         "Azure OpenAI": r"openai\.azure\.com", "AWS Bedrock": r"bedrock-runtime", "Together AI": r"api\.together\.(xyz|ai)",
         "Fireworks": r"api\.fireworks\.ai", "Groq": r"api\.groq\.com", "DeepInfra": r"api\.deepinfra\.com", "OpenRouter": r"openrouter\.ai/api",
         "Mistral": r"api\.mistral\.ai", "DeepSeek": r"api\.deepseek\.com", "Replicate": r"api\.replicate\.com", "Modal": r"\.modal\.run",
         "Perplexity": r"api\.perplexity\.ai", "xAI": r"api\.x\.ai", "Cerebras": r"api\.cerebras\.ai", "Baseten": r"\.api\.baseten\.co"}


def scripts(page_url, html):
    host = urlsplit(page_url).netloc.split(":")[0]
    root = ".".join(host.split(".")[-2:])
    out = []
    for src in re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', html, re.I):
        u = urljoin(page_url, src)
        h = urlsplit(u).netloc
        if root in h or h.endswith(("vercel.app", "cloudfront.net", "netlify.app")) and root.split(".")[0] in u:
            out.append(u)
    return out[:10]


def one(domain):
    found, picker, pages = {}, False, []
    for page in (f"https://{domain}", f"https://app.{domain}", f"https://www.{domain}"):
        html = fetch(page, ttl_hours=168, as_json=False, timeout=10) or ""
        if not html:
            continue
        pages.append(page)
        for u in [page] + scripts(page, html):
            js = html if u == page else (fetch(u, ttl_hours=168, as_json=False, timeout=15) or "")
            if not js or len(js) > 8_000_000:
                continue
            hit = {v for v, rx in HOSTS.items() if re.search(rx, js)}
            if len(hit) >= 4:
                picker = True
            for v in hit:
                found.setdefault(v, u)
    if not found:
        return domain, None
    return domain, {"providers": found, "byok_picker": picker or len(found) >= 4, "pages": pages}


def run():
    d = load(SITE / "data.json")
    doms = sorted({a["domain"] for a in d["accounts"] if a.get("domain")})
    with ThreadPoolExecutor(12) as ex:
        out = {k: v for k, v in ex.map(one, doms) if v}
    save(RAW / "bundles.json", out)
    print(f"[bundles] {len(doms)} sites: {len(out)} reference an inference API host in their frontend; "
          f"{sum(1 for v in out.values() if v['byok_picker'])} look like BYOK provider pickers")
    return out


if __name__ == "__main__":
    run()
