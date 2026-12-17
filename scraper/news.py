"""Market-moving headlines from Pakistani and international news sites (RSS feeds).

Only the headline, link, source and time are kept - readers follow the link to the publisher.
Each headline is tagged (Markets, Economy, Energy, Rupee, Global) and matched to KSE-100 companies.

    python scraper/news.py OUT.json [--summary docs/data/summary.json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import html
import json
import re
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

# name, region, url, keep: "all" = business feed (keep everything), "filter" = general feed (keep market news only)
FEEDS = [
    ("Business Recorder", "pk", "https://www.brecorder.com/feeds/latest-news", "filter"),
    ("Business Recorder", "pk", "https://www.brecorder.com/feeds/markets", "all"),
    ("Dawn", "pk", "https://www.dawn.com/feeds/business", "all"),
    ("Express Tribune", "pk", "https://tribune.com.pk/feed/business", "all"),
    ("ProPakistani", "pk", "https://propakistani.pk/category/business/feed/", "all"),
    ("BBC", "intl", "https://feeds.bbci.co.uk/news/business/rss.xml", "all"),
    ("CNN", "intl", "https://edition.cnn.com/business", "page"),          # CNN's RSS feeds no longer update: read the section page
    ("CNBC", "intl", "https://www.cnbc.com/id/100727362/device/rss/rss.html", "all"),
    ("CNBC", "intl", "https://www.cnbc.com/id/10000664/device/rss/rss.html", "all"),
    ("Bloomberg", "intl", "https://feeds.bloomberg.com/markets/news.rss", "all"),
    ("Financial Times", "intl", "https://www.ft.com/markets?format=rss", "all"),
    ("The Guardian", "intl", "https://www.theguardian.com/business/rss", "filter"),
    ("Al Jazeera", "intl", "https://www.aljazeera.com/xml/rss/all.xml", "filter"),
    ("MarketWatch", "intl", "https://feeds.marketwatch.com/marketwatch/topstories/", "all"),
    ("Investing.com", "intl", "https://www.investing.com/rss/news_14.rss", "all"),
    ("OilPrice", "intl", "https://oilprice.com/rss/main", "all"),
]

TAGS = [
    ("Markets", r"\b(PSX|KSE|stock|stocks|shares?|equit|index|bourse|investors?|IPO|listed|trading|bull|bear|rally|sell-?off|Wall Street|S&P|Nasdaq|Dow|Sensex|Nikkei|FTSE|dividend|earnings|profit|results)\b"),
    ("Economy", r"\b(SBP|State Bank|policy rate|interest rates?|rate cut|rate hike|inflation|CPI|SPI|IMF|budget|fiscal|tax|FBR|GDP|growth|deficit|current account|debt|loan|bonds?|T-bills?|PIBs?|sukuk|ministry of finance|finance minister|economy|economic|exports?|imports?|trade|remittances|reserves|privati[sz]ation|tariffs?)\b"),
    ("Energy", r"\b(oil|crude|Brent|WTI|OPEC|petrol|diesel|gas|LNG|LPG|RLNG|power|electricity|NEPRA|OGRA|circular debt|energy|coal|refiner|gold|commodit|fertili[sz]er|urea|cement)\b"),
    ("Rupee", r"\b(rupee|PKR|dollar|forex|exchange rate|currency|interbank|open market|reserves|remittances)\b"),
    ("Global", r"\b(Fed|Federal Reserve|ECB|Bank of England|China|US economy|recession|Trump|trade war|war|sanctions|Middle East|Saudi|UAE|Gulf|Ukraine|Russia|Iran|India|global)\b"),
]
TAG_RE = [(n, re.compile(p, re.I)) for n, p in TAGS]
PK_RE = re.compile(r"\b(Pakistan|Pakistani|PSX|KSE|SBP|State Bank|Karachi|Lahore|Islamabad|rupee|PKR|FBR|NEPRA|OGRA|CPEC|Punjab|Sindh)\b", re.I)
NOISE_RE = re.compile(r"\b(cricket|football|match|recipe|celebrity|horoscope|fashion|film|movie|drama|wedding|showbiz|travel guide|podcast|quiz|crossword|live:?$)\b", re.I)

# extra names headlines use for KSE-100 companies (on top of names worked out from the official names)
ALIASES = {
    "OGDC": ["OGDCL", "Oil and Gas Development"], "PPL": ["Pakistan Petroleum"], "POL": ["Pakistan Oilfields"],
    "MARI": ["Mari Petroleum", "Mari Energies"], "PSO": ["Pakistan State Oil"], "HUBC": ["Hub Power", "Hubco"],
    "KEL": ["K-Electric", "KE"], "SNGP": ["SNGPL", "Sui Northern"], "SSGC": ["SSGCL", "Sui Southern"],
    "HBL": ["Habib Bank"], "UBL": ["United Bank"], "NBP": ["National Bank of Pakistan"], "MCB": ["MCB Bank"],
    "MEBL": ["Meezan Bank"], "BAFL": ["Bank Alfalah"], "BAHL": ["Bank AL Habib"], "ABL": ["Allied Bank"],
    "FFC": ["Fauji Fertilizer"], "EFERT": ["Engro Fertilizers"], "ENGROH": ["Engro Holdings", "Engro Corp", "Engro Corporation"],
    "LUCK": ["Lucky Cement"], "DGKC": ["DG Khan Cement", "D.G. Khan Cement"], "MLCF": ["Maple Leaf"],
    "SYS": ["Systems Limited", "Systems Ltd"], "TRG": ["TRG Pakistan"], "PTC": ["PTCL"], "ATRL": ["Attock Refinery"],
    "CNERGY": ["Cnergyico"], "INDU": ["Indus Motor", "Toyota Indus"], "HCAR": ["Honda Atlas"], "PAEL": ["Pak Elektron", "PEL"],
    "ISL": ["International Steels"], "AIRLINK": ["Air Link", "Airlink"], "NESTLE": ["Nestle Pakistan"], "PSX": [],
}
GENERIC = {"pakistan", "company", "limited", "ltd", "the", "of", "and", "&", "corporation", "industries", "holdings"}


def company_names(summary_path):
    try:
        comps = json.loads(Path(summary_path).read_text(encoding="utf-8")).get("companies") or []
    except Exception:
        return []
    out = []
    for c in comps:
        sym, name = c.get("sym"), (c.get("name") or "")
        if sym == "PSX":                      # every market story mentions the exchange; don't tag the company
            continue
        names = set(ALIASES.get(sym, []))
        core = re.sub(r"\b(Limited|Ltd\.?|Company|\(Pvt\)|\(Pakistan\))", "", name, flags=re.I).strip(" .,-")
        words = [w for w in re.split(r"\s+", core) if w]
        if len(words) >= 2 and not all(w.lower() in GENERIC for w in words[:2]):
            names.add(" ".join(words[:2]) if len(words) > 2 else core)
        elif len(words) == 1 and len(words[0]) >= 5 and words[0].lower() not in GENERIC:
            names.add(words[0])
        names = {n for n in names if n}
        caps = {n for n in names if n.isupper() and len(n) <= 5}      # short capitals (KE, PEL): exact case only
        names -= caps
        rx = []
        if caps:
            rx.append(re.compile(r"(?<![\w-])(" + "|".join(map(re.escape, caps)) + r")(?![\w-])"))
        if names:      # names: any letter case
            rx.append(re.compile(r"(?<![\w-])(" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")(?![\w-])", re.I))
        if len(sym) >= 3:   # symbols: capitals only, so "LUCK" matches but "luck" does not
            rx.append(re.compile(r"(?<![\w-])" + re.escape(sym) + r"(?![\w-])"))
        if rx:
            out.append((sym, rx))
    return out


def _text(el, *names):
    for n in names:
        x = el.find(n)
        if x is not None:
            if x.text and x.text.strip():
                return x.text.strip()
            if x.get("href"):
                return x.get("href").strip()
    return ""


def _when(s):
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s)
    except Exception:
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc)


def parse_feed(xml_text):
    xml_text = re.sub(r"^\s*<\?xml[^>]*\?>", "", xml_text.lstrip("﻿"))
    root = ET.fromstring(xml_text)
    for el in root.iter():                      # drop namespaces
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    items = []
    for it in list(root.iter("item")) + list(root.iter("entry")):
        title = html.unescape(re.sub(r"<[^>]+>", "", _text(it, "title"))).strip()
        link = _text(it, "link", "guid")
        desc = html.unescape(re.sub(r"<[^>]+>", " ", _text(it, "description", "summary")))[:400]
        when = _when(_text(it, "pubDate", "published", "updated", "date"))
        if title and link.startswith("http"):
            items.append({"title": re.sub(r"\s+", " ", title), "link": link, "desc": desc, "when": when})
    return items


def parse_cnn(page, base="https://edition.cnn.com"):
    """Headlines from a CNN section page: links whose address carries the date (/2026/12/16/business/...)."""
    out, seen = [], set()
    for m in re.finditer(r'<a[^>]+href="(/(\d{4})/(\d{2})/(\d{2})/[^"#?]+)"[^>]*>(.*?)</a>', page, re.S):
        path, y, mo, d, inner = m.groups()
        hl = re.search(r'class="container__headline-text"[^>]*>(.*?)<', inner, re.S)
        title = html.unescape(re.sub(r"<[^>]+>", "", hl.group(1) if hl else inner)).strip()
        title = re.sub(r"\s+", " ", title)
        if len(title) < 25 or path in seen:
            continue
        seen.add(path)
        when = dt.datetime(int(y), int(mo), int(d), 12, tzinfo=dt.timezone.utc)
        out.append({"title": title, "link": base + path, "desc": "", "when": when})
    return out


def summary_of(desc, title):
    """The publisher's own short summary from its feed: first one or two sentences, at most ~230 characters."""
    d = re.sub(r"\s+", " ", re.sub(r"(…\s*)?(Continue reading|Read more|Read full story|The post .* appeared first on .*|\[\u2026\]|\[\.\.\.\])\s*(»|›|→)?", "", desc or "", flags=re.I)).strip(" …")
    if not d or d.lower().startswith(title.lower()[:40].lower()) and len(d) <= len(title) + 5:
        return ""
    sents = re.split(r"(?<=[.!?])\s+", d)
    out = ""
    for x in sents:
        if len(out) + len(x) > 230:
            break
        out = (out + " " + x).strip()
    if not out:
        out = d[:220].rsplit(" ", 1)[0] + "…"
    return out


def fetch(feed, session):
    name, region, url, keep = feed
    try:
        r = session.get(url, timeout=20)
        if r.status_code != 200:
            return feed, [], f"HTTP {r.status_code}"
        if keep == "page":
            return feed, parse_cnn(r.text), None
        return feed, parse_feed(r.text), None
    except Exception as e:
        return feed, [], str(e)[:120]


def collect(summary_path=None, hours=72, limit=300):
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (KSE-100 tracker; personal news reader)",
                      "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.5"})
    names = company_names(summary_path) if summary_path else []
    now = dt.datetime.now(dt.timezone.utc)
    seen, items, sources = set(), [], []
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(lambda f: fetch(f, s), FEEDS))
    for (name, region, url, keep), got, err in results:
        kept = 0
        for x in got:
            when = x["when"] or now
            if when < now - dt.timedelta(hours=hours) or when > now + dt.timedelta(hours=2):
                continue
            t = x["title"]
            if NOISE_RE.search(t):
                continue
            tags = [n for n, rx in TAG_RE if rx.search(t)]
            if "Rupee" in tags and re.search(r"\b(Indian|Sri Lankan|Nepal\w*) rupee", t, re.I):
                tags.remove("Rupee")
            if keep == "filter" and not tags:
                continue
            key = re.sub(r"\W+", "", t.lower())[:80]
            if key in seen:
                continue
            seen.add(key)
            syms = [sym for sym, rxs in names if any(r.search(t) for r in rxs)][:4]
            pk = region == "pk" or bool(PK_RE.search(t))
            desc = summary_of(x["desc"], t)
            items.append({"t": t, "u": x["link"], "s": name, "r": region, "pk": pk, "d": desc,
                          "at": when.isoformat(timespec="minutes").replace("+00:00", "Z"), "tags": tags[:3], "syms": syms})
            kept += 1
        sources.append({"name": name, "region": region, "url": url, "ok": err is None, "items": kept, "error": err})
    items.sort(key=lambda x: x["at"], reverse=True)
    return {"generated": now.isoformat(timespec="seconds").replace("+00:00", "Z"), "items": items[:limit], "sources": sources}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--summary", default=str(Path(__file__).resolve().parent.parent / "docs" / "data" / "summary.json"))
    a = ap.parse_args(argv)
    data = collect(a.summary)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for src in data["sources"]:
        print(f"{'ok ' if src['ok'] else 'ERR'} {src['name']:<18} {src['items']:>3}  {src['url']}  {src['error'] or ''}")
    print(f"{len(data['items'])} headlines; {sum(1 for x in data['items'] if x['syms'])} mention KSE-100 companies")
    return 0


if __name__ == "__main__":
    sys.exit(main())
