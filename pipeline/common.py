import http.client
"""Shared helpers: cached HTTP fetch, paths, JSON IO. Stdlib only (Python 3.9)."""
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
DATA = ROOT / "data"
CACHE = DATA / "cache"
RAW = DATA / "raw"
SITE = ROOT / "site"
for p in (CACHE, RAW):
    p.mkdir(parents=True, exist_ok=True)

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) FireworksSignalDesk/0.1"


def fetch(url, ttl_hours=24, as_json=True, timeout=20):
    """GET with an on-disk cache so re-runs are fast and polite. Returns None on 4xx/5xx."""
    key = hashlib.sha1(url.encode()).hexdigest()
    path = CACHE / key
    if path.exists() and time.time() - path.stat().st_mtime < ttl_hours * 3600:
        body = path.read_text()
    else:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, text/html"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read().decode("utf-8", errors="ignore")
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError):
            body = ""
        path.write_text(body)
    if not body:
        return None
    if as_json:
        try:
            return json.loads(body)
        except ValueError:
            return None
    return body


def load(name, default=None):
    p = name if isinstance(name, Path) else CONFIG / name
    if not p.exists():
        return default
    return json.loads(p.read_text())


_AMT = re.compile(r"(?<![a-z0-9])\d[\d.]*-?(m|mn|million|b|bn|billion)(?=[-/_.%]|$)")
_MKW = re.compile(r"rais|fund|series-[a-f]|valuation|valued|arr\b|-arr|revenue|investment|seed")
_URL = re.compile(r"https?://[^\s\"'<>)]+")


def money_url(u):
    """A link whose own slug carries a funding, revenue or valuation figure ("raises-43m-series-a"). The page never shows
    prospect money, and a hover or CSV export shows the URL, so such links are dropped from anything the site serves."""
    import urllib.parse
    t = urllib.parse.unquote(u).lower()
    return bool(re.search(r"(\$|usd[-_\s]?)\d", t) or (_AMT.search(t) and _MKW.search(t))
                or re.search(r"fundrais|funding-(round|announcement)|raises-|series-[a-e]\b|-seed-round|valuation|tender-offer|/tender-", t))


_BIGAMT = re.compile(r"[$€£]\s?\d[\d,.]*\s?(?:[kKmMbB]\b|bn\b|million|billion|thousand)|\b\d[\d,.]*\s?(?:million|billion)\s+(?:in\s+)?(?:funding|revenue|ARR|valuation)", re.I)
_FUNDING = re.compile(r"\b(raised|raises|raising|funding|revenue|valuation|ARR|series [a-e]|seed round|led by)\b", re.I)
_PRICE = re.compile(r"[$€£]\s?\d[\d,.]*(?:\s?(?:/|per)\s?[a-z]+)?", re.I)


_RAISE = re.compile(r"\bSeries [A-F]\b|well-funded|\blead investor\b|\bunicorn\b|\bvaluation\b|\bfundrais|\braised \b|\b(?:its|their|annual|recurring|in) revenue\b|'s revenue\b|\brevenue[- ](?:sharing|run|growth|grew|of)\b|\bBacked by (Y Combinator|YC|leading investors)\b")


def scrub_money_text(s):
    """Visible text never states a prospect's money. A sentence about funding, revenue or valuation with an amount is cut
    (it's never the evidence for anything we score); any other amount (a plan or model price) becomes [price]. A sentence
    about a funding round, investors or revenue is cut even without an amount."""
    if _RAISE.search(s):
        parts = re.split(r"(?<=[.!?])\s+", s)
        keep = [x for x in parts if not _RAISE.search(x)]
        if not keep:
            return ""
        s = ("… " if parts[0] not in keep else "") + " ".join(keep)
    if not _PRICE.search(s) and not _BIGAMT.search(s) and "[price]" not in s:
        return s
    parts = re.split(r"(?<=[.!?])\s+", s)
    amt = lambda x: _PRICE.search(x) or "[price]" in x
    keep = [x for x in parts if not (_BIGAMT.search(x) or (amt(x) and _FUNDING.search(x)))]
    if not keep:
        return ""  # nothing left to show: the page falls back to the source's host name
    out = " ".join(keep)
    if out != s and keep and parts[0] not in keep:
        out = "… " + out
    return _PRICE.sub("[price]", out)


def scrub_money_urls(o, _key=""):
    if isinstance(o, dict):
        return {k: scrub_money_urls(v, k) for k, v in o.items()}
    if isinstance(o, list):
        return [scrub_money_urls(v, _key) for v in o]
    if isinstance(o, str) and "http" in o and _URL.fullmatch(o):
        return None if money_url(o) else o
    if isinstance(o, str):
        if "http" in o:
            o = _URL.sub(lambda m: "" if money_url(m.group(0)) else m.group(0), o)
        return o if _key in ("id", "url", "domain", "key") else scrub_money_text(o)
    return o


def save(path, obj, compact=False):
    """Atomic: write a temp file, then rename. A crash mid-write never leaves a half file for the app or the next run."""
    import os
    import tempfile
    path = Path(path)
    if SITE in path.resolve().parents:
        obj = scrub_money_urls(obj)  # served files never link to a page whose URL states a prospect's funding or revenue
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) if compact else json.dumps(obj, indent=2, ensure_ascii=False))
    os.chmod(tmp, 0o644)  # mkstemp makes 0600; the web server must be able to read site files
    os.replace(tmp, path)


def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def strip_html(s):
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s or "", flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = (s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
          .replace("&quot;", '"').replace("&#x27;", "'").replace("&#39;", "'").replace("&nbsp;", " "))
    return re.sub(r"\s+", " ", s).strip()
