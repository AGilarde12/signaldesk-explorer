"""Which cloud does the account buy from? Fireworks sells through AWS Marketplace and Microsoft Foundry, so an account
already committed to AWS or Azure can buy Fireworks against that spend, through procurement it already has.

Two sources, strongest first, both code-checked:
1. The account's own subprocessor / privacy page names its hosting provider ("Amazon Web Services - hosting").
2. DNS: api./app./console./the apex resolve to an address inside AWS's or Google Cloud's published IP ranges
   (ip-ranges.amazonaws.com, gstatic.com/ipranges/cloud.json), or CNAME to an Azure host. CloudFront and site builders
   (Webflow, Framer, Vercel, Netlify...) are skipped: a CDN or website host says nothing about where the product runs.
Output: data/raw/cloud.json keyed by domain: {"cloud", "source", "evidence", "url"?}
"""
import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor

from common import RAW, SITE, fetch, load, save, strip_html

HOSTING = {
    "AWS": r"amazon web services|\baws\b|amazon\.com,? inc|amazon ec2",
    "Google Cloud": r"google cloud( platform)?|\bgcp\b",
    "Azure": r"microsoft azure|\bazure\b",
}
SKIP_CNAME = re.compile(r"googlehosted|cloudfront\.net|webflow|framer|wixdns|squarespace|hubspot|vercel|netlify|github\.io|cloudflare|"
                        r"fastly|akamai|ghost\.io|shopify|herokudns|onrender|fly\.dev|pages\.dev|gitbook|readme\.io|mintlify|unbounce|"
                        r"carrd|notion|super\.so|wordpress|wpengine|kinsta|pantheon", re.I)
AZURE_CNAME = re.compile(r"azurewebsites\.net|azurefd\.net|azureedge\.net|cloudapp\.azure\.com|trafficmanager\.net|azurecontainerapps\.io|"
                         r"azure-api\.net|blob\.core\.windows\.net", re.I)
GCP_CNAME = re.compile(r"run\.app|appspot\.com|googleusercontent\.com", re.I)
AWS_CNAME = re.compile(r"elb\.amazonaws\.com|elasticbeanstalk\.com|awsglobalaccelerator\.com|execute-api\.[a-z0-9-]+\.amazonaws\.com|"
                       r"amplifyapp\.com|awsapprunner\.com", re.I)


def ranges():
    aws = fetch("https://ip-ranges.amazonaws.com/ip-ranges.json", ttl_hours=168) or {}
    gcp = fetch("https://www.gstatic.com/ipranges/cloud.json", ttl_hours=168) or {}
    # EC2 and the services behind it; CLOUDFRONT (a CDN in front of anything) and ROUTE53 don't place the product
    a = [ipaddress.ip_network(p["ip_prefix"]) for p in aws.get("prefixes", []) if p.get("service") == "EC2"]
    cf = [ipaddress.ip_network(p["ip_prefix"]) for p in aws.get("prefixes", []) if p.get("service") == "CLOUDFRONT"]
    g = [ipaddress.ip_network(p["ipv4Prefix"]) for p in gcp.get("prefixes", []) if p.get("ipv4Prefix")]
    return a, cf, g


AWS_NETS, CF_NETS, GCP_NETS = ranges()


def in_any(ip, nets):
    ip = ipaddress.ip_address(ip)
    return any(ip in n for n in nets)


def by_page(dom):
    """The account's own legal pages, the same ones src_vendors reads (cached)."""
    for p in ("/subprocessors", "/legal/subprocessors", "/trust/subprocessors", "/security/subprocessors", "/sub-processors",
              "/legal/sub-processors", "/privacy"):
        u = f"https://{dom}{p}"
        h = fetch(u, ttl_hours=168, as_json=False, timeout=10) or ""
        t = re.sub(r"\s+", " ", strip_html(h)) if h else ""
        if len(t) < 400:
            continue
        for cloud, rx in HOSTING.items():
            for m in re.finditer(rx, t, re.I):
                ctx = t[max(0, m.start() - 80):m.end() + 100]
                # a hosting relationship, not "sign in with Google" or "AWS Bedrock" (an AI vendor, handled elsewhere)
                if re.search(r"bedrock|openai|vertex|gemini|sign[- ]in|login|analytics|workspace|gmail|maps|ads\b|recaptcha", ctx, re.I):
                    continue
                if re.search(r"host|infrastructure|cloud (service|provider|computing|platform)|data (storage|center)|server|compute|storage", ctx, re.I):
                    return {"cloud": cloud, "source": "subprocessor page" if "processor" in p else "privacy page", "url": u, "evidence": ctx.strip()[:200]}
    return None


def by_dns(dom):
    for host in (f"api.{dom}", f"app.{dom}", f"console.{dom}", f"platform.{dom}", dom, f"www.{dom}"):
        try:
            name, aliases, ips = socket.gethostbyname_ex(host)
        except (socket.gaierror, socket.herror, UnicodeError, OSError):
            continue
        chain = " ".join([name] + aliases)
        if SKIP_CNAME.search(chain):
            continue
        for cloud, rx in (("Azure", AZURE_CNAME), ("Google Cloud", GCP_CNAME), ("AWS", AWS_CNAME)):
            if rx.search(chain):
                return {"cloud": cloud, "source": "DNS", "evidence": f"{host} → {name}"}
        if any(in_any(ip, CF_NETS) for ip in ips):
            continue
        for ip in ips:
            if in_any(ip, AWS_NETS):
                return {"cloud": "AWS", "source": "DNS", "evidence": f"{host} → {ip}, inside AWS's published EC2 ranges"}
            if in_any(ip, GCP_NETS):
                return {"cloud": "Google Cloud", "source": "DNS", "evidence": f"{host} → {ip}, inside Google Cloud's published ranges"}
    return None


def one(dom):
    return dom, by_page(dom) or by_dns(dom)


def run():
    socket.setdefaulttimeout(6)
    doms = sorted({a["domain"] for a in load(SITE / "app.json")["accounts"] if a.get("domain") and "." in a["domain"]})
    with ThreadPoolExecutor(24) as ex:
        out = {d: r for d, r in ex.map(one, doms) if r}
    save(RAW / "cloud.json", out)
    from collections import Counter
    print(f"[cloud] {len(doms)} domains, {len(out)} placed: {dict(Counter(r['cloud'] for r in out.values()))}; "
          f"by source {dict(Counter(r['source'] for r in out.values()))}")


if __name__ == "__main__":
    run()
