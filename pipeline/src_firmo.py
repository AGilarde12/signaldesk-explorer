"""Firmographics for routing and campaigns: region (Fireworks runs a separate EMEA team) and team size.
Free sources, most specific first: the YC directory (locations, team size), the company's GitHub org profile (location),
then the country-code domain. No guessing from names. Output: data/raw/firmo.json keyed by domain.
"""
import json
import re

from common import CACHE, RAW, SITE, fetch, load, save

EMEA = r"united kingdom|\buk\b|england|london|ireland|dublin|germany|berlin|munich|france|paris|netherlands|amsterdam|spain|madrid|barcelona|" \
       r"portugal|lisbon|italy|milan|sweden|stockholm|norway|oslo|denmark|copenhagen|finland|helsinki|switzerland|zurich|geneva|austria|vienna|" \
       r"belgium|brussels|poland|warsaw|czech|prague|estonia|tallinn|latvia|riga|lithuania|romania|bulgaria|greece|turkey|istanbul|israel|tel aviv|" \
       r"uae|dubai|abu dhabi|saudi|nigeria|lagos|kenya|nairobi|south africa|cape town|egypt|cairo|europe|ukraine|kyiv|hungary|budapest|croatia"
APAC = r"india|bangalore|bengaluru|mumbai|delhi|hyderabad|pune|chennai|singapore|japan|tokyo|korea|seoul|china|beijing|shanghai|shenzhen|hangzhou|" \
       r"hong kong|taiwan|taipei|australia|sydney|melbourne|new zealand|indonesia|jakarta|vietnam|hanoi|ho chi minh|thailand|bangkok|malaysia|" \
       r"kuala lumpur|philippines|manila|pakistan|bangladesh|asia"
LATAM = r"brazil|são paulo|sao paulo|mexico|argentina|buenos aires|chile|santiago|colombia|bogot|peru|lima|uruguay|latin america"
NA = r"united states|\busa\b|\bus\b|san francisco|new york|nyc|seattle|boston|austin|los angeles|chicago|palo alto|mountain view|menlo park|" \
     r"berkeley|oakland|san jose|denver|miami|atlanta|washington|canada|toronto|vancouver|montreal|\bca\b|\bny\b|\bsf\b|bay area|california|texas"
TLD = {"uk": "EMEA", "de": "EMEA", "fr": "EMEA", "nl": "EMEA", "es": "EMEA", "it": "EMEA", "se": "EMEA", "no": "EMEA", "dk": "EMEA", "fi": "EMEA",
       "ch": "EMEA", "at": "EMEA", "be": "EMEA", "pl": "EMEA", "cz": "EMEA", "ee": "EMEA", "lv": "EMEA", "lt": "EMEA", "pt": "EMEA", "ie": "EMEA",
       "tr": "EMEA", "il": "EMEA", "ae": "EMEA", "za": "EMEA", "eu": "EMEA", "gr": "EMEA", "ro": "EMEA", "hu": "EMEA",
       "in": "APAC", "jp": "APAC", "kr": "APAC", "cn": "APAC", "sg": "APAC", "tw": "APAC", "au": "APAC", "nz": "APAC", "vn": "APAC", "id": "APAC",
       "my": "APAC", "th": "APAC", "ph": "APAC", "hk": "APAC",
       "br": "LATAM", "mx": "LATAM", "ar": "LATAM", "cl": "LATAM", "co": None, "pe": "LATAM", "ca": "North America", "us": "North America"}


def region_of(text):
    t = (text or "").lower()
    for name, rx in (("EMEA", EMEA), ("APAC", APAC), ("LATAM", LATAM), ("North America", NA)):
        if re.search(rx, t):
            return name
    return None


def run():
    app = load(SITE / "app.json")
    yc = {}
    for c in fetch("https://yc-oss.github.io/api/companies/all.json", ttl_hours=168) or []:
        from src_yc import domain_of
        d = domain_of(c.get("website") or "") if c.get("website") else None
        if d:
            yc[d] = c
    import glob
    gh_orgs = {}
    for f in glob.glob(str(CACHE / "gh_*")):  # GitHub org profiles we already fetched (src_events / src_fw_footprint)
        try:
            o = json.loads(open(f).read() or "null")
        except ValueError:
            continue
        if isinstance(o, dict) and o.get("type") == "Organization" and o.get("blog"):
            m = re.search(r"(?:https?://)?(?:www\.)?([^/]+)", o["blog"].lower())
            if m:
                gh_orgs[m.group(1)] = o
    out = {}
    for a in app["accounts"]:
        dom = a.get("domain")
        if not dom:
            continue
        rec = {}
        c = yc.get(dom)
        if c:
            r = region_of(c.get("all_locations")) or region_of(" ".join(c.get("regions") or []))
            if r:
                rec.update(region=r, region_source=f"YC directory: {c.get('all_locations') or ', '.join(c.get('regions') or [])}")
            if c.get("team_size"):
                rec.update(team_size=c["team_size"], team_source="YC directory")
        o = gh_orgs.get(dom)
        if "region" not in rec and o and o.get("location"):
            r = region_of(o["location"])
            if r:
                rec.update(region=r, region_source=f"GitHub org location: {o['location']}")
        tld = dom.rsplit(".", 1)[-1]
        if "region" not in rec and TLD.get(tld):
            rec.update(region=TLD[tld], region_source=f"Country domain .{tld}")
        if rec:
            out[dom] = rec
    save(RAW / "firmo.json", out)
    from collections import Counter
    print(f"[firmo] {len(out)} accounts with firmographics; regions {dict(Counter(r.get('region') for r in out.values()))}; "
          f"{sum(1 for r in out.values() if r.get('team_size'))} with team size")


if __name__ == "__main__":
    run()
