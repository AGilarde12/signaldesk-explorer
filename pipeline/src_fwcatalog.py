"""Fireworks' own public model catalog (fireworks.ai/sitemap.xml -> /models/fireworks/<slug>), and a matcher from
OpenRouter model ids to it. Lets a brief say "the model you run most is already on Fireworks" instead of guessing."""
import re
from common import RAW, fetch, load, save


def catalog_slugs(body):
    # Current pages are also namespaced by lab (e.g. /models/deepseek-ai/...).
    # A missing sitemap row is an unknown availability result, never absence.
    return sorted(set(re.findall(r"fireworks\.ai/models/[^/<\s]+/([^<?\s]+)", body)))


def run():
    body = fetch("https://fireworks.ai/sitemap.xml", ttl_hours=24, as_json=False) or ""
    slugs = catalog_slugs(body)
    save(RAW / "fw_catalog.json", {"source": "https://fireworks.ai/sitemap.xml", "models": slugs})
    print(f"[fw_catalog] {len(slugs)} models")
    return slugs


_CAT = None


def norm(model_id):
    m = model_id.split("/")[-1].split(":")[0].lower()
    # Dated builds stay distinct. Never turn a build match into an exact match.
    return m.replace(".", "p")


def match(model_id):
    """-> (status, slug): exact | variant (same model, other build) | family (same line, other version) | none"""
    global _CAT
    if _CAT is None:
        _CAT = set((load(RAW / "fw_catalog.json", {}) or {}).get("models", []))
    n = norm(model_id)
    if n in _CAT:
        return "exact", n
    # prefer the instruct/chat build: a base checkpoint is not the model an app calls
    v = sorted((s for s in _CAT if s.startswith(n + "-") or n.startswith(s + "-")), key=lambda s: ("base" in s, s))
    if v:
        return "variant", v[0]
    fam = re.split(r"-?v?\d", n, 1)[0]
    f = sorted(s for s in _CAT if fam and len(fam) >= 3 and s.startswith(fam))
    if f:
        import os
        return "family", max(f, key=lambda s: (len(os.path.commonprefix([s, n])), len(set(s.split('-')) & set(n.split('-'))), -len(s)))
    return "none", None


if __name__ == "__main__":
    run()
    for t in ["stepfun/step-5-preview", "deepseek/deepseek-v4.1-flash:batch", "z-ai/glm-5.3-flash:batch", "minimax/minimax-m3.1-flash",
              "xiaomi/mimo-v2.6-pro", "xiaomi/mimo-v2.6-flash", "moonshotai/kimi-k3:batch", "deepseek/deepseek-v4-flash-0731:batch",
              "nvidia/nemotron-3-super-120b-a12b", "qwen/qwen3.8-27b:batch", "openai/gpt-oss-120b:batch", "mistralai/mistral-nemo"]:
        print(t, match(t))
