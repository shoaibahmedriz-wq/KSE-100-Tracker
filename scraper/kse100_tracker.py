"""
KSE-100 Results Tracker
=======================
Refreshes the KSE-100 results portal data (docs/data/*.json) from the PSX Data Portal (dps.psx.com.pk):

  * KSE-100 constituents and index weights
  * PSX quarterly & annual figures (Sales, PAT, EPS) -> QoQ and YoY
  * Latest financial-results announcement PDF -> consolidated AND unconsolidated
    line items (Revenue, Gross profit, Operating profit, PBT, PAT, EPS) with YoY
  * Latest quarterly/annual report PDF -> key points of the Directors' Review
  * Dividends / bonus mentioned in the results announcement
  * A one-line-per-company Summary table

Run:  python kse100_tracker.py            (normal daily update, only new PDFs are parsed)
      python kse100_tracker.py --full     (re-parse everything)
      python kse100_tracker.py --only OGDC,LUCK   (just these symbols, for testing)

Everything PDF-derived is best-effort text parsing: each row carries a "Parse status"
and the source PDF link so a figure can always be checked against the filing.
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import logging
import os
import re
import sys
import time
import traceback
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE = "https://dps.psx.com.pk"
ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "data" / "state.json"
LOG_FILE = ROOT / "data" / "tracker.log"
SITE_DATA = ROOT / "docs" / "data"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
PAUSE = 0.6          # seconds between requests (be polite to PSX)
# "public": company results only (no PSX market data: prices, index levels, volumes, market values).
# "private": everything, for personal use on your own computer.
def portal_mode():
    """'private' when PORTAL_MODE=private or a data/PRIVATE_MODE marker file exists (your PC copy)."""
    env = os.environ.get("PORTAL_MODE", "").strip().lower()
    if env == "vault":                    # public site + password-protected market data
        return "private" if os.environ.get("PORTAL_PASSWORD") else "public"
    if env:
        return env
    return "private" if (Path(__file__).resolve().parent.parent / "data" / "PRIVATE_MODE").exists() else "public"


MODE = portal_mode()
# vault: the repository and website stay public; market data is kept only in encrypted files
VAULT = os.environ.get("PORTAL_MODE", "").strip().lower() == "vault" and bool(os.environ.get("PORTAL_PASSWORD"))
_TMP = Path(os.environ.get("RUNNER_TEMP") or __import__("tempfile").gettempdir())
VAULT_SITE = _TMP / "kse_vault_site"          # private site data, before encryption (never in the repository)
MARKET_ENC = Path(__file__).resolve().parent.parent / "data" / "market.enc"
PRICES_ENC = Path(__file__).resolve().parent.parent / "data" / "prices.enc"
VAULT_ENC_NAME = "vault.enc"
MARKET_CONSTITUENT_KEYS = ("weight", "mcap_m", "price", "ldcp", "chg_pct", "idx_points", "volume", "free_float_m")
MAX_REPORT_PAGES = 400   # pdfium is fast; annual reports put statements deep inside

log = logging.getLogger("kse100")
if os.name == "nt":   # Windows: point pytesseract at the default Tesseract install
    try:
        import pytesseract
        _t = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
        if _t.exists():
            pytesseract.pytesseract.tesseract_cmd = str(_t)
    except ImportError:
        pass


# --------------------------------------------------------------------------- HTTP
class Http:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update(HEADERS)

    def get(self, url, binary=False, tries=3, timeout=40, xhr=False):
        last = None
        for i in range(tries):
            try:
                r = self.s.get(url, timeout=timeout,
                               headers={"X-Requested-With": "XMLHttpRequest", "Referer": BASE + "/"} if xhr else None)
                if r.status_code == 200:
                    time.sleep(PAUSE)
                    return r.content if binary else r.text
                last = f"HTTP {r.status_code}"
            except requests.RequestException as e:
                last = str(e)
            time.sleep(2 * (i + 1))
        raise RuntimeError(f"GET {url} failed: {last}")


# --------------------------------------------------------------------------- numbers
NUM_RE = re.compile(r"\(?-?\d{1,3}(?:,\d{2,3})+(?:\.\d+)?\)?|\(?-?\d+(?:\.\d+)?\)?")


def to_num(tok: str):
    t = tok.strip()
    neg = t.startswith("(") and t.endswith(")") or t.startswith("-")
    t = t.strip("()").replace(",", "").lstrip("-")
    try:
        v = float(t)
    except ValueError:
        return None
    return -v if neg else v


def line_numbers(line: str):
    """Numbers on a statement line, dropping a leading note number (e.g. 'Revenue 23 1,234 ...')."""
    toks = NUM_RE.findall(line)
    nums = [(t, to_num(t)) for t in toks]
    nums = [(t, v) for t, v in nums if v is not None]
    # drop years that sneak in from labels like "June 30, 2026"
    nums = [(t, v) for t, v in nums if not (re.fullmatch(r"20\d\d", t.strip()) )]
    note_like = lambda t: "," not in t and ("." not in t or re.fullmatch(r"\d{1,2}\.\d{1,2}\.?", t.strip()))
    if len(nums) >= 3 and note_like(nums[0][0]) \
            and abs(nums[0][1]) < 100 and any("," in t for t, _ in nums[1:]):
        nums = nums[1:]
    elif len(nums) in (3, 5) and "," not in nums[0][0] and "." not in nums[0][0] and abs(nums[0][1]) < 100:
        nums = nums[1:]
    if len(nums) > 4:          # stray numbers in the label: the figures are the right-most columns
        nums = nums[-4:]
    return [v for _, v in nums]


def pct(cur, prev):
    try:
        if cur is None or prev is None or prev == 0:
            return None
        return (cur - prev) / abs(prev)
    except TypeError:
        return None


# --------------------------------------------------------------------------- constituents
def get_constituents(http: Http):
    html = http.get(f"{BASE}/indices/KSE100")
    soup = BeautifulSoup(html, "lxml")
    rows = []
    for tr in soup.find_all("tr"):
        a = tr.find("a", href=re.compile(r"/company/[A-Z0-9\-]+"))
        if not a:
            continue
        sym = re.search(r"/company/([A-Z0-9\-]+)", a["href"]).group(1)
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        name = ""
        if a.get("data-title"):
            name = a["data-title"]
        elif len(cells) > 1 and not NUM_RE.fullmatch(cells[1].replace(" ", "")):
            name = cells[1]
        rows.append({"symbol": sym, "name": name, "cells": cells})
    # header to locate weight / market cap columns
    header = []
    thead = soup.find("thead")
    if thead:
        header = [th.get_text(" ", strip=True).upper() for th in thead.find_all("th")]
    def col(label):
        for i, h in enumerate(header):
            if label in h:
                return i
        return None
    iw, imc, ip = col("WTG"), col("MARKET CAP"), col("CURRENT")
    ildcp, ichg, ipts, ivol, iff = col("LDCP"), col("CHANGE (%)"), col("IDX POINT"), col("VOLUME"), col("FREEFLOAT")
    seen, out = set(), []
    for r in rows:
        if r["symbol"] in seen:
            continue
        seen.add(r["symbol"])
        c = r["cells"]
        def cellnum(i):
            if i is None or i >= len(c):
                return None
            return to_num(c[i].replace("%", ""))
        chg = cellnum(ichg)
        out.append({"symbol": r["symbol"], "name": r["name"],
                    "weight": cellnum(iw), "mcap_m": cellnum(imc), "price": cellnum(ip),
                    "ldcp": cellnum(ildcp), "chg_pct": chg / 100 if chg is not None else None,
                    "idx_points": cellnum(ipts), "volume": cellnum(ivol), "free_float_m": cellnum(iff)})
    if len(out) < 50:
        raise RuntimeError(f"Only {len(out)} constituents parsed from KSE100 page")
    if MODE != "private":
        for c in out:
            for k in MARKET_CONSTITUENT_KEYS:
                c.pop(k, None)
    else:
        lv = index_level(http)
        if not lv:
            m = re.search(r"KSE100\s+([\d,]+\.\d+)\s+(-?[\d,]+\.\d+)", soup.get_text(" ", strip=True))
            if m:
                lv = {"level": to_num(m.group(1)), "change": to_num(m.group(2))}
        if not lv:                                     # fall back: today's change = sum of each stock's index points
            pts = [c.get("idx_points") for c in out if c.get("idx_points") is not None]
            lv = {"level": None, "change": round(sum(pts), 2)} if pts else None
        if lv:
            for c in out:
                c["_index"] = lv
    return out


def index_level(http):
    """KSE-100 current level, today's high/low and change from PSX's Market Indices page."""
    try:
        soup = BeautifulSoup(http.get(f"{BASE}/indices"), "lxml")
        for table in soup.find_all("table"):
            head = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
            if "current" not in head:
                continue
            ix = {h: i for i, h in enumerate(head)}
            for tr in table.find_all("tr"):
                cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if cells and cells[0].replace(" ", "").upper() == "KSE100":
                    g = lambda k: to_num(cells[ix[k]].replace("%", "")) if k in ix and ix[k] < len(cells) else None
                    return {"level": g("current"), "change": g("change"), "high": g("high"), "low": g("low")}
    except Exception as e:
        log.info("Index level not read: %s", e)
    return None



# --------------------------------------------------------------------------- all listed shares and all indices
MARKER_RE = re.compile(r"^([A-Z0-9\-]+)(?:\s+([A-Z]{1,4}(?:\s+[A-Z]{1,4})*))?$")
UNIVERSE_MARKET_KEYS = ("price", "ldcp", "chg_pct", "volume", "mcap_m", "allshr_weight", "allshr_points")


def _table_rows(soup):
    """Rows of a dps index table as (symbol, name, cells, header)."""
    header = []
    thead = soup.find("thead")
    if thead:
        header = [th.get_text(" ", strip=True).upper() for th in thead.find_all("th")]
    out = []
    for tr in soup.find_all("tr"):
        a = tr.find("a", href=re.compile(r"/company/[A-Z0-9\-]+"))
        if not a:
            continue
        sym = re.search(r"/company/([A-Z0-9\-]+)", a["href"]).group(1)
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        out.append((sym, a.get("data-title") or (cells[1] if len(cells) > 1 else ""), cells))
    return out, header


def get_allshare(http):
    """Every share in PSX's All Share index (~560): name, last close, current price, change, volume, shares, market cap.
    A marker after the symbol on dps (e.g. 'NC' non-compliant, 'XD' ex-dividend) is kept as a flag."""
    soup = BeautifulSoup(http.get(f"{BASE}/indices/ALLSHR"), "lxml")
    rows, header = _table_rows(soup)
    col = lambda lab: next((i for i, h in enumerate(header) if lab in h), None)
    il, ic, ich, iw, ip, iv, ish, imc = (col("LDCP"), col("CURRENT"), col("CHANGE (%)"), col("WTG"), col("IDX POINT"),
                                         col("VOLUME"), col("SHARES"), col("MARKET CAP"))
    out, seen = [], set()
    for sym, name, c in rows:
        if sym in seen:
            continue
        seen.add(sym)
        num = lambda i: to_num(c[i].replace("%", "")) if i is not None and i < len(c) else None
        m = MARKER_RE.match(c[0].strip()) if c else None
        flag = m.group(2) if m and m.group(2) else None
        price, ldcp, chg = num(ic), num(il), num(ich)
        out.append({"symbol": sym, "name": name, "flag": flag, "ldcp": ldcp,
                    "price": price if price else None,              # 0.00 = not traded today
                    "chg_pct": chg / 100 if chg is not None and price else None,
                    "volume": num(iv), "shares_m": num(ish), "mcap_m": num(imc),
                    "allshr_weight": num(iw), "allshr_points": num(ip)})
    if len(out) < 300:
        raise RuntimeError(f"Only {len(out)} shares parsed from the All Share page")
    return out


def index_overview(http):
    """All PSX indices from the Market Indices page: level, change, today's high/low."""
    soup = BeautifulSoup(http.get(f"{BASE}/indices"), "lxml")
    out = []
    for table in soup.find_all("table"):
        head = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
        if "current" not in head:
            continue
        ix = {h: i for i, h in enumerate(head)}
        for tr in table.find_all("tr"):
            cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if not cells:
                continue
            m = re.match(r"([A-Z0-9]+)\s*(?:\((.*)\))?", cells[0])
            if not m:
                continue
            g = lambda k: to_num(cells[ix[k]].replace("%", "")) if k in ix and ix[k] < len(cells) and re.search(r"\d", cells[ix[k]]) else None
            pc = g("% change")
            out.append({"name": m.group(1), "note": m.group(2), "level": g("current"), "change": g("change"),
                        "pct": pc / 100 if pc is not None else None, "high": g("high"), "low": g("low")})
    return out


def index_members(http, name):
    """Members of one index with their weight in it (%), from dps's index page."""
    soup = BeautifulSoup(http.get(f"{BASE}/indices/{name}"), "lxml")
    rows, header = _table_rows(soup)
    iw = next((i for i, h in enumerate(header) if "WTG" in h), None)
    out = {}
    for sym, _, c in rows:
        w = to_num(c[iw].replace("%", "")) if iw is not None and iw < len(c) else None
        out.setdefault(sym, w)
    return out


INDEX_NAMES = {"KSE100": "KSE-100", "KSE100PR": "KSE-100 (price return)", "ALLSHR": "KSE All Share", "KSE30": "KSE-30",
               "KMI30": "KMI-30", "BKTI": "Banks Tradable", "OGTI": "Oil & Gas Tradable", "KMIALLSHR": "KMI All Share",
               "PSXDIV20": "PSX Dividend 20", "UPP9": "UBL Pakistan Enterprise", "NITPGI": "NIT Pakistan Gateway",
               "NBPPGI": "NBP Pakistan Growth", "MZNPI": "Meezan Pakistan", "JSMFI": "JS Momentum Factor",
               "ACI": "Alfalah Consumer", "JSGBKTI": "JS Global Banking Tradable", "HBLTTI": "HBL Total Treasury",
               "MII30": "Mahaana Islamic 30"}


def refresh_indices(http, state, members_every_h=6):
    """Index levels every run; each index's member list every few hours. Closing levels are kept per index
    (outside trading hours the page shows the last session's close)."""
    ix = state.setdefault("indices", {})
    try:
        ov = index_overview(http)
    except Exception as e:
        log.info("Index overview not read: %s", e)
        ov = None
    if ov:
        ix["list"] = ov
        ix["at"] = _price_stamp()
        if not _in_session():
            day = _price_stamp()[:10]
            closes = ix.setdefault("closes", {})
            for o in ov:
                if o.get("level"):
                    closes.setdefault(o["name"], {})[day] = o["level"]
    mem = ix.setdefault("members", {})
    last = ix.get("membersAt")
    stale = not last or (dt.datetime.now() - dt.datetime.fromisoformat(last)).total_seconds() > members_every_h * 3600
    if stale and ix.get("list"):
        n = 0
        for o in ix["list"]:
            name = o["name"]
            try:
                m = index_members(http, name)
                if m:
                    mem[name] = m
                    n += 1
            except Exception as e:
                log.info("Members of %s not read: %s", name, e)
            time.sleep(PAUSE)
        ix["membersAt"] = dt.datetime.now().isoformat(timespec="minutes")
        log.info("Index members refreshed for %d indices", n)
    return ix


def build_universe(http, state, kse):
    """All listed shares, KSE-100 first (by weight) then the rest by market value. KSE-100 members keep their
    KSE-100 weight and index points; every share carries the indices it belongs to."""
    try:
        rows = get_allshare(http)
    except Exception as e:
        log.warning("All Share list not read (%s) - using the saved list", e)
        rows = [dict(r) for r in state.get("universe") or []]
    mem = (state.get("indices") or {}).get("members") or {}
    kmap = {c["symbol"]: c for c in kse}
    by = {r["symbol"]: r for r in rows}
    for sym, c in kmap.items():                      # a KSE-100 member missing from the All Share page
        by.setdefault(sym, {"symbol": sym, "name": c.get("name")})
    out = []
    for sym, r in by.items():
        u = dict(r)
        if sym in kmap:
            u.update({k: v for k, v in kmap[sym].items() if v is not None or k not in u})
        u["kse"] = sym in kmap
        u["idx"] = sorted(n for n, m in mem.items() if sym in m) or (["KSE100"] if sym in kmap else [])
        out.append(u)
    out.sort(key=lambda u: (not u["kse"], -(u.get("weight") or 0), -(u.get("mcap_m") or 0), u["symbol"]))
    if MODE != "private":
        for u in out:
            for k in MARKET_CONSTITUENT_KEYS + UNIVERSE_MARKET_KEYS:
                u.pop(k, None)
    log.info("All listed shares: %d (%d in KSE-100)", len(out), sum(u["kse"] for u in out))
    return out

# --------------------------------------------------------------------------- company page
PERIOD_Q_RE = re.compile(r"Q([1-4])\s*[-/ ]?\s*(\d{4})|(\d{4})\s*[-/ ]?\s*Q([1-4])", re.I)
MON = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def period_key(label: str):
    """Sortable key for a column label like 'Q1 2026', 'Sep 2026', '2025'."""
    s = label.strip()
    m = PERIOD_Q_RE.search(s)
    if m:
        q = int(m.group(1) or m.group(4)); y = int(m.group(2) or m.group(3))
        return y * 100 + q * 3
    m = re.search(r"([A-Za-z]{3})[a-z]*[\s,\-']*(\d{2,4})", s)
    if m and m.group(1).lower() in MON:
        y = int(m.group(2)); y = y + 2000 if y < 100 else y
        return y * 100 + MON[m.group(1).lower()]
    m = re.search(r"(20\d\d)", s)
    if m:
        return int(m.group(1)) * 100 + 12
    return None


ROW_ALIASES = {
    "sales": re.compile(r"^(net\s+)?(sales|revenue|turnover|total income|mark-?up|net interest)", re.I),
    "pat": re.compile(r"profit\s*(\(loss\))?\s*after\s*tax|^pat$|net\s+profit|profit\s+for\s+the", re.I),
    "eps": re.compile(r"^eps|earnings\s+per\s+share", re.I),
}


def parse_fin_table(table):
    """table: BeautifulSoup <table>. Returns {'periods':[...], 'sales':[...], 'pat':[...], 'eps':[...]} or None."""
    trs = table.find_all("tr")
    if len(trs) < 2:
        return None
    head = [c.get_text(" ", strip=True) for c in trs[0].find_all(["th", "td"])]
    data = {}
    for tr in trs[1:]:
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
        if not cells:
            continue
        for k, rx in ROW_ALIASES.items():
            if k not in data and rx.search(cells[0]):
                data[k] = [to_num(x) if x not in ("", "-") else None for x in cells[1:]]
    if "eps" not in data and "pat" not in data:
        return None
    periods = head[1:] if len(head) > 1 else []
    n = max(len(v) for v in data.values())
    periods = (periods + [""] * n)[:n]
    return {"periods": periods, **data}


def _date(text):
    m = re.search(r"\b([A-Z][a-z]{2})\s+(\d{1,2}),\s*(\d{4})", text or "")
    if not m:
        return None
    try:
        return dt.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%b %d %Y").date()
    except ValueError:
        return None


def scrape_company(http: Http, sym: str):
    html = http.get(f"{BASE}/company/{sym}")
    soup = BeautifulSoup(html, "lxml")
    res = {"symbol": sym, "sector": None, "name": None, "quarterly": None, "annual": None, "docs": []}
    t = soup.select_one(".quote__name")
    if t:
        res["name"] = t.get_text(" ", strip=True)
    sec = soup.select_one(".quote__sector")
    if sec:
        res["sector"] = sec.get_text(" ", strip=True)

    # Quote statistics (first block = REG market), equity profile, ratios, business description
    stats = {}
    for item in soup.select(".stats_item"):
        lab = item.select_one(".stats_label")
        val = item.select_one(".stats_value")
        if lab and val:
            k = re.sub(r"[^A-Z0-9/ -]", "", lab.get_text(" ", strip=True).upper()).strip()
            if k and k not in stats:
                stats[k] = val.get_text(" ", strip=True)
        else:
            t = item.get_text(" ", strip=True)
            m = re.match(r"([A-Z/()0-9 .'-]+?)\s*[*^]*\s*([-\d.,%]+(?:\s*[—-]\s*[-\d.,]+)?)$", t)
            if m and m.group(1).strip() not in stats:
                stats[m.group(1).strip()] = m.group(2)
    def stat(*names):
        for n in names:
            for k, v in stats.items():
                if k.startswith(n):
                    return v
        return None
    def num(v):
        return to_num(v.replace("%", "")) if v else None
    rng = stat("52-WEEK RANGE")
    lo52 = hi52 = None
    if rng:
        nums = [to_num(x) for x in re.findall(r"[\d,]+\.?\d*", rng)]
        if len(nums) >= 2:
            lo52, hi52 = nums[0], nums[1]
    pct = lambda v: (num(v) / 100) if num(v) is not None else None
    def pair(v):
        n = [to_num(x) for x in re.findall(r"[\d,]+\.?\d*", v or "")]
        return (n[0], n[1]) if len(n) >= 2 else (None, None)
    cb_lo, cb_hi = pair(stat("CIRCUIT BREAKER"))
    res["quote"] = {"pe_ttm": num(stat("P/E RATIO")), "chg_1y": pct(stat("1-YEAR CHANGE")),
                    "chg_ytd": pct(stat("YTD CHANGE")), "low52": lo52, "high52": hi52,
                    "ldcp": num(stat("LDCP")), "volume": num(stat("VOLUME")),
                    "open": num(stat("OPEN")), "high": num(stat("HIGH")), "low": num(stat("LOW")),
                    "circuitLow": cb_lo, "circuitHigh": cb_hi,
                    "bid": num(stat("BID PRICE")), "bidVol": num(stat("BID VOLUME")),
                    "ask": num(stat("ASK PRICE")), "askVol": num(stat("ASK VOLUME")),
                    "var": pct(stat("VAR")), "haircut": pct(stat("HAIRCUT"))}
    asof = soup.find(string=re.compile(r"As of\s"))
    res["quote"]["asOf"] = re.sub(r"^\W*As of\s*", "", asof.strip()) if asof else None
    eq = {}
    eqsec = soup.select_one("#equity")
    if eqsec:
        txt = eqsec.get_text(" ", strip=True)
        m = re.search(r"MARKET CAP\s*\(\s*000\s*'?\s*s\s*\)\s*([\d,\.]+)", txt, re.I)
        eq["mcap_000"] = to_num(m.group(1)) if m else None
        m = re.search(r"SHARES\s*([\d,]+)", txt, re.I)
        eq["shares"] = to_num(m.group(1)) if m else None
        m = re.search(r"FREE FLOAT\s*([\d,]+)\s*FREE FLOAT\s*([\d.]+)%", txt, re.I)
        eq["free_float_shares"], eq["free_float_pct"] = (to_num(m.group(1)), float(m.group(2)) / 100) if m else (None, None)
        m = re.search(r"FACE VALUE\s*([\d.]+)", txt, re.I)
        eq["face_value"] = to_num(m.group(1)) if m else None
    res["equity"] = eq
    ratios = {}
    rt = soup.select_one("#ratios table")
    if rt:
        trs = rt.find_all("tr")
        years = [c.get_text(strip=True) for c in trs[0].find_all(["th", "td"])][1:] if trs else []
        for tr in trs[1:]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if cells:
                ratios[cells[0]] = {y: to_num(v) for y, v in zip(years, cells[1:])}
    res["ratios"] = ratios
    desc = soup.select_one("#profile .profile__item p") or soup.select_one("#profile p")
    res["description"] = desc.get_text(" ", strip=True)[:700] if desc else None
    prof = {}
    for it in soup.select("#profile .profile__item"):
        parts = [x.get_text(" ", strip=True) for x in it.find_all(["div", "p", "span", "a", "h4", "strong"]) if x.get_text(strip=True)]
        txt = it.get_text(" | ", strip=True)
        bits = [b.strip() for b in txt.split("|") if b.strip()]
        i = 0
        while i < len(bits):
            k = bits[i].upper()
            if k == "KEY PEOPLE":
                ppl, j = [], i + 1
                while j + 1 < len(bits) and bits[j].upper() not in ("ADDRESS", "WEBSITE", "REGISTRAR", "AUDITOR", "FISCAL YEAR END"):
                    ppl.append({"name": bits[j], "role": bits[j + 1]})
                    j += 2
                prof["people"] = ppl[:12]
                i = j
                continue
            if k in ("ADDRESS", "WEBSITE", "REGISTRAR", "AUDITOR", "FISCAL YEAR END") and i + 1 < len(bits):
                prof[{"ADDRESS": "address", "WEBSITE": "website", "REGISTRAR": "registrar", "AUDITOR": "auditor",
                      "FISCAL YEAR END": "fyEnd"}[k]] = bits[i + 1][:300]
                i += 2
                continue
            i += 1
    res["profile"] = prof

    # Financials (#financialTab): panels data-name="Annual" / "Quarterly"; values in Rs '000
    for panel in soup.select("#financialTab .tabs__panel"):
        name = (panel.get("data-name") or "").lower()
        table = panel.find("table")
        fin = parse_fin_table(table) if table else None
        if fin and name in ("annual", "quarterly"):
            res[name] = fin
    if not res["quarterly"] and not res["annual"]:     # layout changed: fall back to any matching grid
        for table in soup.find_all("table"):
            fin = parse_fin_table(table)
            if fin:
                key = "quarterly" if any(PERIOD_Q_RE.search(p or "") for p in fin["periods"]) else "annual"
                res[key] = res[key] or fin

    # Announcements (#announcementsTab): Financial Results / Board Meetings / Others
    for panel in soup.select("#announcementsTab .tabs__panel") or [soup]:
        tab = panel.get("data-name", "") if panel is not soup else ""
        for tr in panel.find_all("tr"):
            a = tr.find("a", href=re.compile(r"/download/(document|attachment)/.*\.pdf", re.I))
            if not a:
                continue
            cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            title = cells[1] if len(cells) > 1 else tr.get_text(" ", strip=True)
            res["docs"].append({"url": urljoin(BASE, a["href"]), "title": title, "tab": tab,
                                "date": _date(cells[0] if cells else tr.get_text(" "))})
    return res


PRIOR_LEFT = int(os.environ.get("PRIOR_REPORTS_PER_RUN", "40"))
NOTICE_LEFT = int(os.environ.get("DIVIDEND_NOTICES_PER_RUN", "120"))   # PSX dividend notices read per run   # earlier reports read per run (spreads the one-off catch-up)


def classify_docs(docs):
    """Latest results announcement and latest quarterly/annual report."""
    def kind(d):
        t = d["title"].lower()
        if re.search(r"(quarterly|half[\s-]?yearly|annual|interim)\s+(report|accounts)|transmission\s+of", t):
            return "report"
        if "other than" in t:
            return None
        if "financial result" in t or re.search(r"results?\s+for\s+the", t):
            return "result"
        return None
    newest = lambda items: max(items, key=lambda d: d["date"] or dt.date(1900, 1, 1)) if items else None
    results = [d for d in docs if kind(d) == "result"]
    reports = [d for d in docs if kind(d) == "report"]
    fin = [d for d in docs if kind(d)]
    return newest(results), newest(reports), fin


# --------------------------------------------------------------------------- PDF parsing
def pdf_pages(data: bytes, max_pages=None):
    """Text of each page (pdfium: fast, keeps table rows on one line)."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data)
    out = []
    try:
        n = len(doc) if not max_pages else min(len(doc), max_pages)
        for i in range(n):
            page = doc[i]
            try:
                tp = page.get_textpage()
                out.append(tp.get_text_range().replace("\r\n", "\n").replace("\r", "\n"))
                tp.close()
            except Exception:
                out.append("")
            page.close()
    finally:
        doc.close()
    return out


SPLIT_SIGN_RE = re.compile(r"\d +,\d{3}\b|(?<![\d,.])\d{1,2} +0?\d{1,2},\d{3}\b")


def fix_split_numbers(text, ref=None):
    """Rejoin figures the text layer broke apart with stray spaces ('1 ,640,045', '5 62,652,227',
    '6 01,288,873'). A lone digit is joined to the next figure only when the joined figure appears in
    `ref` (the same page read by pdfium, which keeps figures whole) or its first group starts with 0."""
    ref_set = set(re.findall(r"\d{1,3}(?:,\d{3})+", ref)) if ref else set()
    out = []
    for line in text.split("\n"):
        line = re.sub(r"(\d) +(?=,\d{3}\b)", r"\1", line)
        while True:
            toks = list(re.finditer(r"(?<![\d,.])\d+\.\d+(?![\d,])|(?<![\d,.])\d{1,2}(?![\d,.])|\d{1,3}(?:,\d{3})+", line))
            done = True
            for i in range(1, len(toks)):
                x, y = toks[i - 1], toks[i]
                if "," in x.group(0) or "." in x.group(0) or "," not in y.group(0) or line[x.end():y.start()] != " ":
                    continue
                lead = y.group(0).split(",")[0]
                joined = x.group(0) + y.group(0)
                if len(x.group(0)) + len(lead) <= 3 and (lead.startswith("0") or (joined in ref_set and y.group(0) not in ref_set)):
                    line = line[:x.end()] + line[y.start():]
                    done = False
                    break
            if done:
                break
        out.append(line)
    return "\n".join(out)


def _content_width(pg):
    xs = [c["x1"] for c in (pg.chars or [])]
    return max([pg.width] + xs)


def _two_up(pg):
    """True when a page carries two statements side by side: statement headings start in both halves."""
    try:
        hits = pg.search(r"statement\s+of\s+(profit|financial\s+position|comprehensive|other\s+comprehensive|changes\s+in\s+equity|cash\s+flows?)|profit\s+(and|or)\s+loss\s+account",
                         regex=True, case=False)
    except Exception:
        return pg.width > pg.height * 1.15
    mid = _content_width(pg) / 2
    return any(h["x0"] < mid * 0.9 for h in hits) and any(h["x0"] > mid * 0.98 for h in hits)


def refine_statement_pages(data: bytes, pages, limit=12):
    """Re-read pages holding a profit-or-loss statement with pdfplumber, which keeps the gaps
    between number columns that pdfium can run together. Figures broken by stray spaces are rejoined,
    and a landscape page carrying two statements side by side is read one half at a time."""
    want = [i for i, t in enumerate(pages) if HEAD_RE.search(t) and len(NUM_RE.findall(t)) > 15][:limit]
    if not want:
        return pages
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for i in want:
                try:
                    pg = pdf.pages[i]
                    t = pg.extract_text(x_tolerance=1.5, y_tolerance=3) or ""
                    if len(SPLIT_SIGN_RE.findall(t)) >= 3:
                        t2 = pg.extract_text(x_tolerance=3, y_tolerance=3) or ""
                        if len(SPLIT_SIGN_RE.findall(t2)) < len(SPLIT_SIGN_RE.findall(t)) and len(NUM_RE.findall(t2)) * 1.3 >= len(NUM_RE.findall(t)) * 0.8:
                            t = t2
                    if len(ANY_STMT_RE.findall(t)) >= 2 and _two_up(pg):
                        W = _content_width(pg)
                        x0, top, _, bot = pg.bbox
                        halves = [pg.crop((x0, top, W / 2, bot), strict=False), pg.crop((W / 2, top, W, bot), strict=False)]
                        t = "\n".join((h.extract_text(x_tolerance=1.5, y_tolerance=3) or "") for h in halves)
                    t = fix_split_numbers(t, pages[i])
                    if len(t) > 100:
                        pages[i] = t
                except Exception:
                    pass
    except Exception as e:
        log.info("pdfplumber refinement skipped: %s", e)
    return pages


EVENT_BUDGET = {"left": 300}                 # notices read per run (OCR is slow): the backlog clears over a few runs


def read_event_notices(sym, st, http, limit=6):
    """Board meetings, general meetings, book closures and payouts: read the dates from each new notice (OCR for
    scanned letters when Tesseract is installed). Each notice is read once; one waiting for OCR is read again later."""
    import shutil
    import events
    import site_data
    ocr_ok = bool(shutil.which("tesseract"))
    seen = st.setdefault("events_read", {})
    cut = (dt.date.today() - dt.timedelta(days=45)).isoformat()
    n = 0
    for a in st.get("announcements") or []:
        if n >= limit or EVENT_BUDGET["left"] <= 0 or not a.get("url") or (a.get("date") or "") < cut:
            continue
        t = a.get("title") or ""
        kind = next((k for k, rx in site_data.ANN_KINDS if re.search(rx, t, re.I)), "Other")
        if kind not in ("Board meeting", "General meeting", "Payouts", "Results") and not re.search(r"closure|entitlement|book", t, re.I):
            continue
        if kind == "Results" and re.search(r"transmission|quarterly report|annual report|half[- ]?yearly report", t, re.I):
            continue                                       # full reports: the results letter carries the payout
        old = seen.get(a["url"])
        if old and old.get("v") == events.VERSION and not (old.get("need_ocr") and ocr_ok):
            continue
        n += 1
        EVENT_BUDGET["left"] -= 1
        try:
            data = http.get(a["url"], binary=True, timeout=90)
            pages = 4 if kind == "General meeting" else 2            # a meeting's business is often on pages 2-3
            text = pdf_text(data, pages)
            need = len(re.sub(r"\W", "", text.replace("CamScanner", ""))) < 80
            if need and ocr_ok:
                text = ocr_text(data, pages)
            evs = events.read_notice(text, t, kind, a.get("date"))
            seen[a["url"]] = {"v": events.VERSION, "ev": evs, "kind": kind, "title": t[:160], "date": a.get("date"),
                              **({"need_ocr": True} if need and not ocr_ok else {})}
        except Exception as e:
            log.info("%s: notice not read (%s)", sym, str(e)[:120])
            seen[a["url"]] = {"v": events.VERSION, "ev": [], "kind": kind, "title": t[:160], "date": a.get("date"), "err": 1}
    # keep the last ~120 days
    old_cut = (dt.date.today() - dt.timedelta(days=120)).isoformat()
    for u in [u for u, x in seen.items() if (x.get("date") or "") < old_cut]:
        del seen[u]


def pdf_text(data: bytes, max_pages=None):
    return "\n".join(pdf_pages(data, max_pages))


def ocr_text(data: bytes, max_pages=4):
    """OCR for scanned announcements. Returns '' when Tesseract is not installed."""
    try:
        import pytesseract
        import pypdfium2 as pdfium
    except ImportError:
        return ""
    try:
        doc = pdfium.PdfDocument(data)
        texts = []
        for i in range(min(len(doc), max_pages)):
            img = doc[i].render(scale=300 / 72).to_pil().convert("L")
            texts.append(pytesseract.image_to_string(img, config="--psm 6"))
        doc.close()
        return "\n".join(texts)
    except Exception as e:
        log.info("OCR unavailable/failed: %s", e)
        return ""


STMT_HEAD = (r"(statement\s+of\s+profit\s+(or|and)\s+loss|profit\s+(and|or)\s+loss\s+account|"
             r"income\s+statement|statement\s+of\s+income|financial\s+results)")
HEAD_RE = re.compile(r"(?P<pre>[^\n]{0,90})" + STMT_HEAD, re.I)
TITLE_BASIS = re.compile(r"^\W*(un-?\s?)?consolidated\b[^.:;]{0,80}\b(financial\s+(statements|information)|statement\s+of|balance\s+sheet|profit\s+(and|or)\s+loss)", re.I)
CONS_WORD = re.compile(r"(?<![Uu]n)(?<![Uu]n-)(?<![Uu]n )\bconsolidated\b", re.I)
ANY_STMT_RE = re.compile(r"statement\s+of\s+(profit|financial\s+position|comprehensive|other\s+comprehensive|changes\s+in\s+equity|cash\s+flows?)|"
                         r"profit\s+(and|or)\s+loss\s+account|balance\s+sheet", re.I)
UNCONS_WORD = re.compile(r"un-?\s?consolidated|stand-?\s?alone", re.I)

LINE_ITEMS = [
    ("Revenue", re.compile(r"^\s*((net|gross)\s+)?(sales|revenue|turnover)\b(?!\s+reserve)|revenue\s+from\s+contracts?|"
                           r"^\s*mark-?up\s*/\s*return\s*/\s*interest\s+earned|^\s*net\s+premium|"
                           r"^\s*net\s+interest\s+income|^\s*total\s+(income|revenue)\b|"
                           # insurers (IFRS 17 and older formats), modarabas, leasing and brokerage houses
                           r"^\s*(net\s+)?insurance\s+(contract\s+)?revenue|^\s*net\s+insurance\s+premiums?\b|^\s*(gross|net)\s+(written\s+)?premiums?(\s+revenue)?\b|"
                           r"^\s*(net\s+)?(contribution|takaful)\s+revenue|^\s*operating\s+revenue|"
                           r"^\s*(income|revenue)\s+from\s+(ijarah|ijara|leases?|operations)|^\s*brokerage(\s+and\s+commission)?\s+income", re.I)),
    ("Gross profit", re.compile(r"^\s*gross\s+(profit|\(loss\)|loss)", re.I)),
    ("Operating profit", re.compile(r"^\s*(operating\s+(profit|\(loss\)|loss)|profit\s+from\s+operations)", re.I)),
    ("PBT", re.compile(r"^\s*(\(loss\)\s*[/I]\s*)?(profit|loss)(\s*[/I]\s*\(loss\))?\s*before\s+(income\s+)?tax", re.I)),
    ("PAT", re.compile(r"^\s*(\(loss\)\s*[/I]\s*)?(net\s+)?(profit|loss)(\s*[/I]\s*\(loss\))?\s*(after\s+(income\s+)?tax(ation)?|"
                       r"for\s+the\s+(period|year|quarter|half|nine))", re.I)),
    ("EPS", re.compile(r"(earnings?|\(loss\)|loss)\s*[/I]?\s*(\(loss\)\s*[/I]?\s*)?(earnings?\s*)?(\(?\s*after\s+tax(ation)?\s*\)?\s*)?per\s+(ordinary\s+)?(share|certificate|unit)", re.I)),
    # lines used to explain the profit change
    ("Other income", re.compile(r"^\s*other\s+(operating\s+)?income\b|^\s*total\s+non[-\s]?(mark-?up|interest)\s*/?\s*(interest\s+)?income", re.I)),
    ("Other expenses", re.compile(r"^\s*other\s+(operating\s+)?(expenses|charges)\b", re.I)),
    ("Finance cost", re.compile(r"^\s*(finance|financial)\s+(costs?|charges)\b|^\s*mark-?up\s*/\s*return\s*/\s*interest\s+expensed", re.I)),
    ("Associates", re.compile(r"share\s+of\s+(net\s+)?(profit|loss|\(loss\)|results?)[^\n]{0,40}(associat|joint\s+venture)", re.I)),
    ("Provisions", re.compile(r"^\s*(credit\s+loss\s+allowance|provisions?\s+(and|&)\s+write[\s-]+offs?|(reversal\s+of\s+)?provisions?\s*/?\s*(reversals?\s+)?against)", re.I)),
    ("Taxation", re.compile(r"^\s*(income\s+)?(tax(ation|es)?|levy|levies)(\s*[-–]\s*net)?\b(?![^\n]*\bbefore\b)", re.I)),
]

UNIT_RE = re.compile(r"(rupees|rs\.?|pkr)\s*(in\s*)?(['‘’`]?\s*000|thousands?|millions?|billions?)", re.I)
UNIT_RUPEES_RE = re.compile(r"^[\s\-.…_(]*(rupees|rs\.?)([\s\-.…_)]+(rupees|rs\.?))*[\s\-.…_)]*$", re.I | re.M)


def detect_unit_factor(text):
    """Factor to convert printed figures to Rs million (None if not stated)."""
    m = UNIT_RE.search(text)
    if m:
        u = m.group(3).lower()
        if "000" in u or "thousand" in u:
            return 1e-3
        if "million" in u:
            return 1.0
        if "billion" in u:
            return 1e3
    if UNIT_RUPEES_RE.search(text):
        return 1e-6
    return None


MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"


def detect_period(text):
    """Kind and end date of the period a document covers. Reports also mention earlier periods
    ('year ended June 30, 2025'), so the latest date near the front wins; a bare 'period ended' takes
    its kind from another mention of the same date."""
    t = text[:20000].lower()
    rx = re.compile(r"(quarter|three\s+months?|half\s+year|six\s+months?|nine\s+months?|year|period)\s+(period\s+)?"
                    r"ended\s*[-–:]?\s*(on\s+)?((?:" + MONTHS + r")\s+\d{1,2}(?:st|nd|rd|th)?,?\s*\d{4}|\d{1,2}(?:st|nd|rd|th)?\s+(?:"
                    + MONTHS + r"),?\s*\d{4}|\d{4}-\d{2}-\d{2})")
    found = []
    for m in rx.finditer(t):
        kind = re.sub(r"\s+", " ", m.group(1)).replace("months", "month")
        kind = {"three month": "quarter", "six month": "half year", "nine month": "nine months"}.get(kind, kind)
        raw = re.sub(r"(\d)(st|nd|rd|th)", r"\1", m.group(4)).replace(",", " ")
        raw = re.sub(r"\s+", " ", raw).strip()
        for fmt in ("%Y-%m-%d", "%B %d %Y", "%d %B %Y"):
            try:
                found.append((dt.datetime.strptime(raw.title() if fmt != "%Y-%m-%d" else raw, fmt).date(), kind))
                break
            except ValueError:
                pass
    if not found:
        return None, None
    end = max(d for d, _ in found)
    kinds = [k for d, k in found if d == end and k != "period"]
    return (kinds[0] if kinds else None), end


def column_layout(section_text):
    head = section_text[:1800].lower()
    qs = [head.find(w) for w in ("quarter ended", "three months", "3 months", "first quarter", "1st quarter",
                                 "second quarter", "third quarter", "quarter end")]
    cs = [head.find(w) for w in ("half year", "six months", "6 months", "nine months", "9 months",
                                 "year ended", "half-year", "year end")]
    q = min([i for i in qs if i >= 0], default=-1)
    c = min([i for i in cs if i >= 0], default=-1)
    if q >= 0 and c >= 0:
        return "q_first" if q < c else "cum_first"
    if q >= 0:
        return "quarter_only"
    return "cum_only" if c >= 0 else None


def parse_statement(section_text, unit_factor, fallback_layout="cum_only"):
    layout = column_layout(section_text) or fallback_layout
    lines = section_text.splitlines()
    found = {}
    for i, line in enumerate(lines[:220]):
        for name, rx in LINE_ITEMS:
            if name in found or not rx.search(line):
                continue
            nums = line_numbers(line)
            j = i
            while len(nums) < 2 and j < i + 3 and j + 1 < len(lines):
                j += 1
                if any(r.search(lines[j]) for _, r in LINE_ITEMS):
                    break
                nums = line_numbers(lines[j])
            if len(nums) < 2:
                continue
            found[name] = nums
    rv = found.get("Revenue") or found.get("Gross profit")
    if not (rv and len(rv) >= 4 and min(rv[:4]) > 0):     # insurers and others with no revenue line: profit, if positive
        rv = next((found[k] for k in ("PBT", "PAT") if k in found and len(found[k]) >= 4 and min(found[k][:4]) > 0), None)
    if rv and len(rv) >= 4 and min(rv[:4]) > 0 and layout in ("q_first", "cum_first", "cum_only"):
        a_, c_ = rv[0], rv[2]                         # first and third columns: this year's two periods
        if layout == "q_first" and a_ > c_ * 1.15:
            layout = "cum_first"
        elif layout in ("cum_first", "cum_only") and c_ > a_ * 1.15:
            layout = "q_first"
    out = {}
    def place(nums):
        rec = {"cur_q": None, "prev_q": None, "cur_cum": None, "prev_cum": None}
        if len(nums) >= 4:
            if layout == "q_first":
                rec.update(cur_q=nums[0], prev_q=nums[1], cur_cum=nums[2], prev_cum=nums[3])
            else:
                rec.update(cur_cum=nums[0], prev_cum=nums[1], cur_q=nums[2], prev_q=nums[3])
        elif layout == "quarter_only":
            rec.update(cur_q=nums[0], prev_q=nums[1])
        else:
            rec.update(cur_cum=nums[0], prev_cum=nums[1])
        return rec
    # the whole statement as the company prints it: every line with figures, in order, under its own wording
    stmt_lines, carry = [], ""
    for line in lines[:220]:
        nums = line_numbers(line)
        if re.search(r"\b(" + MONTHS + r")\b", line, re.I) or (nums and all(n == int(n) and (abs(n) <= 31 or 1990 <= n <= 2100) for n in nums) and "," not in line):
            continue                                   # column headings (dates, years), not figures
        lab = re.split(r"\s\(?-?\d", " " + line, maxsplit=1)[0].strip(" .:-\u2013")
        lab = re.sub(r"\s+", " ", lab)
        if len(nums) < 2:
            if re.search(r"[A-Za-z]{3}", line) and len(line.strip()) < 90 and not NUM_RE.search(line):
                carry = (carry + " " + line.strip()).strip() if carry and len(carry) < 60 else line.strip()
            else:
                carry = ""
            continue
        if not re.search(r"[A-Za-z]{3}", lab):
            if not carry:
                continue
            lab = carry
        elif carry and (lab[:1].islower() or lab.startswith("(") or lab.startswith("-")):
            lab = carry + " " + lab
        carry = ""
        if re.search(r"^(note|rupees|rs\.?|\(?rupees|\(?un-?audited|restated|quarter ended|nine months|half year|three months|six months|for the|september|december|june|march)\b", lab, re.I):
            continue
        per_share = bool(re.search(r"per share", lab, re.I))
        fct = 1.0 if per_share or unit_factor is None else unit_factor
        stmt_lines.append({"label": lab[:90], "ps": per_share, **place([n * fct for n in nums])})
        if per_share and len(stmt_lines) > 4:
            break
    out_lines = stmt_lines[:40]
    for name, nums in found.items():
        f = 1.0 if name == "EPS" or unit_factor is None else unit_factor
        nums = [n * f for n in nums]
        rec = {"cur_q": None, "prev_q": None, "cur_cum": None, "prev_cum": None}
        if len(nums) >= 4:
            if layout == "q_first":
                rec.update(cur_q=nums[0], prev_q=nums[1], cur_cum=nums[2], prev_cum=nums[3])
            else:
                rec.update(cur_cum=nums[0], prev_cum=nums[1], cur_q=nums[2], prev_q=nums[3])
        elif layout == "quarter_only":
            rec.update(cur_q=nums[0], prev_q=nums[1])
        else:
            rec.update(cur_cum=nums[0], prev_cum=nums[1])
        out[name] = rec
    out["_lines"] = out_lines
    return out, layout


def best_statements(text, global_unit, doc_layout="cum_only"):
    """Try every profit-or-loss heading (contents pages included) and keep, per basis,
    the candidate that yields the most line items."""
    whole_cons = bool(CONS_WORD.search(text))
    best, cands = {}, []
    for m in HEAD_RE.finditer(text):
        pre = m.group("pre")
        if re.search(r"other\s+comprehensive|changes\s+in\s+equity|cash\s+flow", pre + m.group(0), re.I):
            continue
        if UNCONS_WORD.search(pre):
            basis = "Unconsolidated"
        elif CONS_WORD.search(pre):
            basis = "Consolidated"
        else:
            # heading without the word on its own line: the title is often on the line above, or on a section cover
            # page ("Consolidated condensed interim financial statements") before the group statements
            back = text[max(0, m.start() - 6000): m.start()]
            near = back[-300:]
            if UNCONS_WORD.search(near):
                basis = "Unconsolidated"
            elif CONS_WORD.search(near):
                basis = "Consolidated"
            else:
                lu = max((x.end() for x in UNCONS_WORD.finditer(back)), default=-1)
                lc = max((x.end() for x in CONS_WORD.finditer(back)), default=-1)
                basis = "Consolidated" if whole_cons and lc > lu and lc >= 0 else "Unconsolidated"
        nxt = ANY_STMT_RE.search(text, m.end() + 1)
        end = min(m.start() + 7000, nxt.start() if nxt else len(text))
        chunk = text[m.start(): end]
        unit = detect_unit_factor(chunk[:1500]) or global_unit
        stm, layout = parse_statement(chunk, unit, doc_layout)
        score = len(stm) - 1 + (2 if "PAT" in stm else 0) + (1 if "Revenue" in stm else 0)
        if score >= 6 and "PAT" in stm:
            cands.append((m.start(), stm, layout, unit is not None, score))
        if score >= best.get(basis, (0,))[0] and score > 0:
            best[basis] = (score, stm, layout, unit is not None)
    # a report with group accounts has two full statements, the company's own first: when the title words could not
    # place one of them, the order decides
    key = lambda stm: tuple((stm.get("PAT") or {}).get(c) for c in ("cur_q", "cur_cum"))
    if whole_cons and len(cands) >= 2:
        if "Unconsolidated" not in best and "Consolidated" in best:
            ck = key(best["Consolidated"][1])
            first = next((c for c in cands if key(c[1]) != ck), None)
            if first:
                best["Unconsolidated"] = (first[4], first[1], first[2], first[3])
        elif "Consolidated" not in best and "Unconsolidated" in best:
            uk = key(best["Unconsolidated"][1])
            pos_u = next((c[0] for c in cands if key(c[1]) == uk), -1)
            later = next((c for c in cands if c[0] > pos_u and key(c[1]) != uk), None)
            if later:
                best["Consolidated"] = (later[4], later[1], later[2], later[3])
    if "Unconsolidated" in best and "Consolidated" in best and key(best["Unconsolidated"][1]) == key(best["Consolidated"][1]):
        best.pop("Consolidated")                       # the same table read twice: no separate group figures
    if not best and not whole_cons:
        stm, layout = parse_statement(text, global_unit, doc_layout)
        if len(stm) > 1:
            best["Unconsolidated"] = (len(stm), stm, layout, global_unit is not None)
    return best


DIV_RE = re.compile(r"((final|interim|first|second|third)?\s*(interim\s+)?cash\s+dividend[^.\n]{0,160}?"
                    r"(rs\.?\s*\d+(\.\d+)?|\d+(\.\d+)?\s*%))", re.I)
BONUS_RE = re.compile(r"(bonus\s+shares?[^.\n]{0,120}?\d+(\.\d+)?\s*%|\d+(\.\d+)?\s*%[^.\n]{0,40}bonus)", re.I)


def parse_financial_text(text, default_unit=None):
    if len(text.strip()) < 200:
        return {"status": "No text in PDF (scanned)", "statements": {}}
    kind, end = detect_period(text)
    unit = detect_unit_factor(text) or default_unit
    doc_layout = column_layout(text[:3000]) or ("quarter_only" if kind == "quarter" else "cum_only")
    best = best_statements(text, unit, doc_layout)
    lines_by = {k: v[1].pop("_lines", []) for k, v in best.items()}
    stmts = {k: v[1] for k, v in best.items()}
    layouts = {k: v[2] for k, v in best.items()}
    unit_ok = all(v[3] for v in best.values()) if best else False
    divs = sorted({re.sub(r"\s+", " ", m.group(1)).strip() for m in DIV_RE.finditer(text)})[:3]
    bonus = sorted({re.sub(r"\s+", " ", m.group(1)).strip() for m in BONUS_RE.finditer(text)})[:2]
    n_items = sum(len(v) for v in stmts.values())
    status = "OK" if n_items >= 3 else ("Partial" if n_items else "No figures found - open link")
    if n_items and not unit_ok:
        status += " (unit not stated; values as printed)"
    return {"status": status, "period_kind": kind, "period_end": end.isoformat() if end else None,
            "statements": stmts, "layouts": layouts, "lines": lines_by, "dividends": divs, "bonus": bonus}


def parse_results_pdf(data: bytes, allow_ocr=True):
    """Results announcement: usually a 1-3 page scan -> OCR when there is no text layer."""
    text = pdf_text(data, max_pages=20)
    source = "text"
    if len(text.strip()) < 200 and allow_ocr:
        text = ocr_text(data, max_pages=4)
        source = "OCR"
    p = parse_financial_text(text)
    p["source"] = source
    divs = p.get("dividends") or []
    p["current_dividend"] = (divs[0][:1].upper() + divs[0][1:]) if divs else None
    p["reasons"], p["one_offs"] = explain_changes(text)
    import dividends
    p["div_events"], p["div_v"] = dividends.dividend_events(text, None), dividends.VERSION
    if source == "OCR" and p.get("statements"):
        p["status"] = p["status"] + " (read by OCR - verify)"
    return p


REVIEW_HEAD = re.compile(r"(directors?['’`]?\s*(interim\s+)?(review|report)|review\s+(report\s+)?by\s+the\s+directors|"
                         r"report\s+of\s+the\s+(board\s+of\s+)?directors|board\s+of\s+directors['’`]?\s+(review|report)|"
                         r"chairman['’`]?s?\s+review|ceo['’`]?s?\s+(message|review)|business\s+review|"
                         r"operating\s+and\s+financial\s+(review|results)|financial\s+performance)", re.I)
KEYWORDS = {
    "outlook": 3, "future": 2, "going forward": 3, "expect": 2, "dividend": 3, "bonus": 2,
    "increase": 1, "increased": 1, "decrease": 1, "decline": 2, "growth": 2, "grew": 2,
    "profit": 1, "revenue": 1, "sales": 1, "margin": 2, "due to": 2, "attributable": 1,
    "policy rate": 3, "interest rate": 2, "inflation": 2, "exchange rate": 2, "devaluation": 2,
    "circular debt": 3, "super tax": 3, "taxation": 1, "capacity": 2, "expansion": 2,
    "project": 1, "export": 2, "demand": 2, "challeng": 2, "imf": 2, "energy": 1, "gas": 1,
    "cost": 1, "earnings per share": 2, "despatch": 2, "volume": 1, "deposits": 1, "advances": 1,
}


def _points_from(body, n):
    body = re.sub(r"-\n", "", body)
    body = re.sub(r"\s*\n\s*", " ", body)
    sents = re.split(r"(?<=[.!?])\s+(?=[A-Z])", body)
    scored = []
    for idx, s in enumerate(sents):
        s = s.strip()
        if len(s) < 50 or len(s) > 450:
            continue
        if sum(ch.isascii() for ch in s) / len(s) < 0.95:
            continue
        low = s.lower()
        if "on behalf of the board" in low or "acknowledge" in low or "thank" in low or "......" in s:
            continue
        if "statement of" in low or len(NUM_RE.findall(s)) > 6 or not re.search(r"\b(is|are|was|were|has|have|had|increased|decreased|declined|grew|rose|fell|expect\w*|remain\w*|reported|recorded|stood|improved)\b", low):
            continue
        score = sum(w for k, w in KEYWORDS.items() if k in low) + (1 if re.search(r"\d", s) else 0)
        if score >= 3:
            scored.append((score, idx, s))
    top = sorted(scored, reverse=True)[:n]
    total = sum(x[0] for x in top)
    top.sort(key=lambda x: x[1])
    return total, [s for _, _, s in top]


def review_points(text, n=6):
    best = (0, None, [], "")
    for m in REVIEW_HEAD.finditer(text):
        body = text[m.start(): m.start() + 12000]
        total, pts = _points_from(body, n)
        if total > best[0]:
            best = (total, m.group(0), pts, body)
    if not best[2]:
        # no recognisable heading: use the narrative pages before the first financial statement
        first_stmt = HEAD_RE.search(text)
        body = text[: first_stmt.start() if first_stmt and first_stmt.start() > 2000 else 20000]
        total, pts = _points_from(body, n)
        if pts:
            best = (total, "Report highlights", pts, body)
    return best[1], best[2]


REASON_CONNECT = re.compile(r"\b(due\s+to|owing\s+to|on\s+account\s+of|primarily|mainly|largely|attributable|attributed|"
                            r"driven\s+by|because|as\s+a\s+result\s+of|resulting\s+from|on\s+the\s+back\s+of|"
                            r"following|led\s+to|backed\s+by|supported\s+by|offset\s+by|reflecting)\b", re.I)
CHANGE_WORD = re.compile(r"\b(increas\w*|decreas\w*|grew|growth|declin\w*|rose|risen|fell|fallen|higher|lower|improv\w*|"
                         r"drop\w*|surg\w*|jump\w*|reduc\w*|up\s+by|down\s+by|contract\w*|expan\w*|deteriorat\w*|"
                         r"swung|turned|loss|recover\w*|compress\w*)\b", re.I)
REASON_TOPICS = [
    ("Revenue & volumes", re.compile(r"\b(revenue|sales|turnover|despatch\w*|dispatch\w*|volume\w*|offtake|production|"
                                     r"prices?|tariff|throughput|retention)\b", re.I)),
    ("Margins & costs", re.compile(r"\b(gross\s+(profit|margin)|margins?|cost\s+of\s+(sales|production|goods)|raw\s+material|"
                                   r"coal|fuel|input\s+costs?|power\s+costs?|energy\s+costs?|gas\s+prices?)\b", re.I)),
    ("Finance cost", re.compile(r"\b(finance\s+costs?|financial\s+charges|interest\s+(expense|cost)|borrowing\w*|"
                                r"policy\s+rate|kibor|debt)\b", re.I)),
    ("Other income", re.compile(r"\b(other\s+income|dividend\s+income|investment\s+income|treasury|capital\s+gains?|"
                                r"non[-\s]?(mark-?up|interest)\s+income|fee\s+(and\s+)?commission)\b", re.I)),
    ("Net interest income", re.compile(r"\b(net\s+(interest|mark-?up)\s+income|spreads?|deposits?|advances|"
                                       r"interest\s+earned|yield\w*)\b", re.I)),
    ("Provisions & impairment", re.compile(r"\b(provision\w*|impairment\w*|credit\s+loss|write[\s-]?offs?|"
                                           r"expected\s+credit)\b", re.I)),
    ("Taxation", re.compile(r"\b(tax\w*|levy|levies|super\s+tax|deferred\s+tax)\b", re.I)),
    ("Associates & subsidiaries", re.compile(r"\b(associat\w*|subsidiar\w*|joint\s+venture|share\s+of\s+profit)\b", re.I)),
    ("Exchange rate", re.compile(r"\b(exchange\s+(loss|gain|rate)|devaluation|depreciation\s+of\s+(the\s+)?(pkr|rupee)|"
                                 r"appreciation\s+of\s+(the\s+)?(pkr|rupee)|currency)\b", re.I)),
    ("Profit", re.compile(r"\b(profit\s+after\s+tax|net\s+profit|profitability|earnings\s+per\s+share|bottom[-\s]line|"
                          r"profit\s+for\s+the)\b", re.I)),
]
ONE_OFF = re.compile(r"\b(one[-\s]?off|one[-\s]?time|non[-\s]?recurring|exceptional|extraordinary|impairment|"
                     r"write[-\s]?(off|back)|written\s+(off|back)|reversal|reversed|gain\s+on\s+(sale|disposal|"
                     r"de-?recognition|remeasurement|bargain)|loss\s+on\s+(sale|disposal)|disposal\s+of|settlement|"
                     r"arbitration|court|tribunal|retrospective\w*|prior[-\s]year|super\s+tax|windfall|"
                     r"discontinued|revaluation|fire|flood|shut\s?down|plant\s+closure|strike|"
                     r"late\s+payment\s+(surcharge|interest)|delayed\s+payment|liquidated\s+damages|"
                     r"workers['’]?\s+(welfare|profit)|gas\s+infrastructure\s+development\s+cess|gidc|"
                     r"deferred\s+tax\s+(asset|income|reversal)|exchange\s+(loss|gain)|unrealized|unrealised)\b", re.I)


ONE_OFF_STRICT = re.compile(
    r"\b(one[-\s\ufffe]?off|one[-\s]?time|non[-\s]?recurring|"
    r"exceptional\s+(gain|loss|item|income|charge)s?|extraordinary\s+(gain|loss|item)s?|"
    r"impairment\s+(loss|charge|of|on|against|was|has)|write[-\s]?off\s+of|written\s+off|write[-\s]?back|"
    r"reversal\s+of\s+(the\s+)?(provision|impairment|credit\s+loss|deferred\s+tax|tax|liabilit|accru|interest)\w*|"
    r"(net\s+)?(provision|credit\s+loss\s+allowance)\s+reversals?|net\s+reversal|"
    r"gain\s+on\s+(the\s+)?(sale|disposal|de-?recognition|remeasurement|bargain\s+purchase|divestment|partial\s+disposal)|"
    r"loss\s+on\s+(the\s+)?(sale|disposal)|remeasur\w+|super\s+tax|windfall|discontinued\s+operations?|"
    r"exchange\s+(loss|gain)|late\s+payment\s+surcharge|liquidated\s+damages|"
    r"deferred\s+tax\s+(asset|income|reversal|credit|liability\s+[^.]{0,40}reversed)|prior[-\s]year\s+tax|"
    r"shut\s?downs?|plant\s+closure|fire\s+at|flood\s+(damage|impact|losses)|"
    r"arbitration\s+award|infrastructure\s+(development\s+)?cess|gidc|settlement\s+(gain|income|of\s+claims))\b", re.I)
_ONE_OFF_IMPACT = re.compile(r"\b(profit|income|gain|loss|charge|expense|impact\w*|recogni[sz]\w*|booked|recorded|"
                             r"reported|earnings|provision|reversal|tax|cost)\b", re.I)
_AMOUNT = re.compile(r"(rs\.?|pkr|rupees?)\s*\d|\d[\d,.]*\s*(million|billion|bn|mn)\b|\d+(\.\d+)?\s*%", re.I)
_NOT_NARRATIVE = re.compile(r"\b(advocate|chartered\s+accountants|registered\s+office|block\s+\d|road,|"
                            r"ifrs\s*9\s+requires|as\s+required\s+by\s+ias|explanatory\s+notes|accounting\s+polic\w+|"
                            r"basis\s+of\s+preparation|selected\s+explanatory)\b", re.I)


def one_off_tag(sent, year=None):
    """Return a short tag if the sentence describes a one-off item that affected this period's
    results, else None. Requires explicit wording, a profit impact and an amount."""
    m = ONE_OFF_STRICT.search(sent)
    if not m or _NOT_NARRATIVE.search(sent):
        return None
    if not _ONE_OFF_IMPACT.search(sent) or not _AMOUNT.search(sent):
        return None
    years = [int(y) for y in re.findall(r"\b(20[0-3]\d)\b", sent)]
    if year and years and max(years) < year - 1:
        return None                      # describes an old event
    tag = re.sub(r"[\s\ufffe-]+", " ", m.group(0)).strip().lower()
    if tag == "super tax" and not re.search(r"super\s+tax[^.]{0,60}\b(rate|reduc\w*|decreas\w*|lower\w*|revers\w*|retrospectiv\w*|prior[-\s]year|withdraw\w*|abolish\w*)|"
                                            r"\b(rate|reduc\w*|decreas\w*|lower\w*|revers\w*|retrospectiv\w*|withdraw\w*|abolish\w*)[^.]{0,40}super\s+tax", sent, re.I):
        return None                      # "despite higher tax, which included super tax" is not a one-off
    return tag


def _narrative(text):
    """Directors' review text (all matching sections), whitespace-normalised."""
    parts = []
    for m in REVIEW_HEAD.finditer(text):
        parts.append(text[m.start(): m.start() + 15000])
    if not parts:
        first_stmt = HEAD_RE.search(text)
        parts.append(text[: first_stmt.start() if first_stmt and first_stmt.start() > 2000 else 20000])
    body = " ".join(parts)
    body = re.sub(r"-\n", "", body)
    return re.sub(r"\s+", " ", body)


def _clean_sentences(body):
    seen, out = set(), []
    for sent in re.split(r"(?<=[A-Za-z0-9)%])\.\s+(?=[A-Z])", body):
        sent = sent.strip()
        if not (50 <= len(sent) <= 420):
            continue
        if sum(ch.isascii() for ch in sent) / len(sent) < 0.95:
            continue
        low = sent.lower()
        if "statement of" in low or len(NUM_RE.findall(sent)) > 8 or "......" in sent:
            continue
        key = low[:80]
        if key in seen:
            continue
        seen.add(key)
        out.append(sent.rstrip(".") + ".")
    return out


def explain_changes(text, max_reasons=8, max_oneoffs=4):
    """Management's explanations of what drove the figures, by topic, plus one-off / special items."""
    body = _narrative(text)
    sents = _clean_sentences(body)
    reasons, used = [], set()
    for topic, rx in REASON_TOPICS:
        best = None
        for i, sent in enumerate(sents):
            if i in used or not rx.search(sent) or not REASON_CONNECT.search(sent) or not CHANGE_WORD.search(sent):
                continue
            score = len(rx.findall(sent)) + (2 if re.search(r"\d", sent) else 0) + (1 if REASON_CONNECT.search(sent) else 0)
            if "outlook" in sent.lower() or "going forward" in sent.lower() or "expect" in sent.lower():
                score -= 3
            if best is None or score > best[0]:
                best = (score, i, sent)
        if best:
            used.add(best[1])
            reasons.append({"topic": topic, "text": best[2]})
        if len(reasons) >= max_reasons:
            break
    oneoffs = []
    year = dt.date.today().year
    for i, sent in enumerate(sents):
        tag = one_off_tag(sent, year)
        if not tag or re.search(r"\b(may|might|could|would|expected\s+to)\b", sent, re.I):
            continue
        if i and re.match(r"(excluding|including|these|this|such|the\s+above|above|said)\b", sent, re.I):
            sent = sents[i - 1] + " " + sent         # the cause is in the sentence before
        oneoffs.append({"tag": tag, "text": sent})
        if len(oneoffs) >= max_oneoffs:
            break
    return reasons, oneoffs


EXPLAIN_SUBJECT = re.compile(r"\b(profit|earnings|loss|revenue|sales|turnover|gross\s+margin|margins?|cost\s+of\s+sales|costs?|"
                             r"volumes?|despatch\w*|dispatch\w*|prices?|net\s+(interest|mark-?up)\s+income|income|"
                             r"provisions?|tax\w*|finance\s+costs?|demand|production|tariff)\b", re.I)
UP_WORD = re.compile(r"\b(increas\w*|grew|growth|rose|risen|higher|improv\w*|surg\w*|jump\w*|up\s+by|expan\w*|recover\w*|strong\w*)\b", re.I)
DOWN_WORD = re.compile(r"\b(decreas\w*|declin\w*|fell|fallen|lower|drop\w*|reduc\w*|down\s+by|contract\w*|deteriorat\w*|"
                       r"compress\w*|weak\w*|loss\b|squeez\w*|pressure\w*)\b", re.I)


def profit_explanations(text, n=10):
    """Sentences in which the company explains why sales, costs or profit moved.
    Looks at the whole narrative part of the report (before the financial statements) as well as
    the directors' review, so designed reports whose review heading is on the cover still work."""
    first_stmt = HEAD_RE.search(text)
    pre = text[: first_stmt.start()] if first_stmt and first_stmt.start() > 3000 else text[:60000]
    body = re.sub(r"\s+", " ", re.sub(r"-\n", "", pre[:120000])) + " " + _narrative(text)
    out, seen = [], set()
    for i, sent in enumerate(_clean_sentences(body)):
        low = sent.lower()
        if low[:80] in seen or not REASON_CONNECT.search(sent) or not CHANGE_WORD.search(sent) or not EXPLAIN_SUBJECT.search(sent):
            continue
        if re.search(r"\b(outlook|going\s+forward|expect\w*|will\s+continue|in\s+future|anticipat\w*|we\s+believe)\b", low):
            continue
        if _NOT_NARRATIVE.search(sent) or re.search(r"\b(ias|ifrs)\s*\d", low):
            continue
        seen.add(low[:80])
        score = (3 if re.search(r"\b(profit|earnings|bottom[-\s]line)\b", low) else 0) + (2 if re.search(r"\d", sent) else 0) + \
                len(REASON_CONNECT.findall(sent)) + len(EXPLAIN_SUBJECT.findall(sent)) * 0.5 - (2 if len(sent) > 320 else 0)
        if re.search(r"\b(owing\s+to|due\s+to|as\s+a\s+result\s+of|because\s+of)\s+(the\s+)?(above|these|aforesaid|aforementioned|foregoing)\b|^(resultantly|consequently|accordingly)\b", low):
            score -= 5                   # restates the result instead of explaining it
        d = ("up" if UP_WORD.search(sent) and not DOWN_WORD.search(sent) else
             "down" if DOWN_WORD.search(sent) and not UP_WORD.search(sent) else "mixed")
        out.append({"text": sent, "dir": d, "score": round(score, 1), "pos": i})
    out.sort(key=lambda x: -x["score"])
    return out[:n]


CUR_DIV_RE = re.compile(r"[^.]{0,200}\b(dividend)\b[^.]{0,200}\.", re.I)
DECLARE_RE = re.compile(r"declar|announc|approv|recommend|pleased|propos", re.I)
AMT_RE = re.compile(r"(?:rs\.?|pkr|rupees?)\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*%", re.I)


def current_dividend(text):
    """Dividend declared for the current period, as stated in the directors' review."""
    for m in REVIEW_HEAD.finditer(text):
        body = re.sub(r"\s+", " ", text[m.start(): m.start() + 12000])
        # split on ". " followed by a capital letter, so "Rs. 6.00" stays in one sentence
        for sent in re.split(r"(?<=[A-Za-z0-9)%])\.\s+(?=[A-Z])", body):
            if not re.search(r"\bdividend", sent, re.I) or len(sent) > 600:
                continue
            sent = sent.strip()
            if not DECLARE_RE.search(sent) or not AMT_RE.search(sent):
                continue
            low = sent.lower()
            kind = ("Final" if "final" in low else "Interim" if "interim" in low else "") + " cash dividend"
            if "bonus" in low and "cash" not in low:
                kind = "Bonus shares"
            rs = re.search(r"(?:rs\.?|pkr|rupees?)\s*(\d+(?:\.\d+)?)\s*(?:/-)?\s*(?:per\s+share)?", sent, re.I)
            pc = re.search(r"(\d+(?:\.\d+)?)\s*%", sent)
            parts = []
            if rs:
                parts.append(f"Rs {float(rs.group(1)):g} per share")
            if pc:
                parts.append(f"{float(pc.group(1)):g}%")
            if parts:
                return f"{kind.strip().capitalize()}: " + " (".join(parts) + (")" if len(parts) > 1 else "")
    return None


def _stm_gap(h):
    """Reports to read again after a reader change: v7 and older always; v8 only where the company's own statement
    or its profit before tax is missing (two-page spreads read in halves)."""
    if h.get("stm_v", 1) < 7:
        return True
    u = (h.get("statements") or {}).get("Unconsolidated") or {}
    return not u or "PBT" not in u


STM_VERSION = 8    # 8: two-page spreads split at their true width; 7: 7: every statement line kept under the company's own wording; 6: 6: two statements side by side detected on any page; 5: 5: latest period date wins, "revenue reserve" is not revenue; 4: figures split by stray spaces rejoined, side-by-side pages, OCR of scanned statement pages; 3: 3: group headings from section title lines (2: line above), column order checked against size


def parse_report_pdf(data: bytes):
    """Quarterly / annual report: text PDF with directors' review and both statements."""
    pages = pdf_pages(data, max_pages=MAX_REPORT_PAGES)
    pages = refine_statement_pages(data, pages)
    text = "\n".join(pages)
    p = parse_financial_text(text)
    head, pts = review_points(text)
    p["source"] = "report"
    scanned = sum(1 for t in pages if len(t.strip()) < 200)
    if _n_items(p) < 3 or not pts or len(p.get("statements") or {}) < 2 and scanned >= 2:
        # scanned report, or scanned statement pages inside a text report (often the group accounts): OCR them
        ocr_pages = ocr_report_pages(data, pages)
        if ocr_pages:
            otext = "\n".join(ocr_pages)
            op = parse_financial_text(otext, default_unit=detect_unit_factor(text))
            better = (len(op.get("statements") or {}), _n_items(op)) > (len(p.get("statements") or {}), _n_items(p))
            if better:
                op["status"] += " (read by OCR)"
                op["source"] = "report-OCR"
                p = op
            if not pts:
                head, pts = review_points(otext)
    p["review_head"], p["review_points"] = head, pts
    p["current_dividend"] = current_dividend(text)
    p["reasons"], p["one_offs"] = explain_changes(text)
    p["explain"] = profit_explanations(text)
    import dividends
    p["div_events"], p["div_v"] = dividends.dividend_events(text, None), dividends.VERSION
    if not p["explain"] and 'otext' in locals():
        p["explain"] = profit_explanations(otext)
    p["diag"] = {"pages": len(pages), "chars": len(text), "has_director_word": bool(re.search(r"director", text, re.I))}
    p["stm_v"] = STM_VERSION
    return p


def ocr_report_pages(data: bytes, pages, max_ocr=80):
    """OCR pages with little text (scans), favouring the first pages (directors' review) and
    any page that mentions profit or loss."""
    try:
        import pytesseract
        import pypdfium2 as pdfium
    except ImportError:
        return []
    idx = [i for i, t in enumerate(pages) if len(t.strip()) < 200][:max_ocr]
    if not idx:
        return []
    out = list(pages)
    try:
        doc = pdfium.PdfDocument(data)
        for i in idx:
            img = doc[i].render(scale=200 / 72).to_pil().convert("L")
            out[i] = pytesseract.image_to_string(img, config="--psm 6")
            if img.width > img.height * 1.15 and len(ANY_STMT_RE.findall(out[i])) >= 2:   # two statements side by side
                w, h = img.size
                out[i] = "\n".join(pytesseract.image_to_string(img.crop(b), config="--psm 6") for b in ((0, 0, w // 2, h), (w // 2, 0, w, h)))
            out[i] = fix_split_numbers(out[i])
        doc.close()
    except Exception as e:
        log.info("Report OCR failed: %s", e)
        return []
    return out


# --------------------------------------------------------------------------- PSX quarterly grid
def quarter_series(st):
    """Chronological standalone quarters (Rs million / Rs) from the PSX grids, deriving the
    missing Q4 as annual minus Q1-Q3. Labels are fiscal quarters as PSX shows them."""
    q, a = st.get("quarterly"), st.get("annual")
    if not q or not q.get("periods"):
        return []
    series = {}
    for i, lab in enumerate(q["periods"]):
        m = PERIOD_Q_RE.search(lab or "")
        if not m:
            continue
        qq = int(m.group(1) or m.group(4)); yy = int(m.group(2) or m.group(3))
        def val(k):
            v = (q.get(k) or [None] * 99)[i] if i < len(q.get(k) or []) else None
            return None if v is None else (v if k == "eps" else v / 1000.0)
        series[(yy, qq)] = {"label": f"Q{qq} {yy}", "sales": val("sales"), "pat": val("pat"),
                            "eps": val("eps"), "derived": False}
    if a and a.get("periods"):
        for i, lab in enumerate(a["periods"]):
            m = re.search(r"(20\d\d)", lab or "")
            if not m:
                continue
            yy = int(m.group(1))
            if (yy, 4) in series or not all((yy, k) in series for k in (1, 2, 3)):
                continue
            rec = {"label": f"Q4 {yy}", "derived": True}
            for k in ("sales", "pat", "eps"):
                av = (a.get(k) or [None] * 99)[i] if i < len(a.get(k) or []) else None
                parts = [series[(yy, j)][k] for j in (1, 2, 3)]
                if av is None or any(p is None for p in parts):
                    rec[k] = None
                else:
                    av = av if k == "eps" else av / 1000.0
                    rec[k] = av - sum(parts)
            series[(yy, 4)] = rec
    return [dict(v, key=k) for k, v in sorted(series.items())]


def grid_changes(series):
    if not series:
        return {}
    by = {tuple(s["key"]): s for s in series}
    last = series[-1]
    y, qn = last["key"]
    prev = by.get((y, qn - 1) if qn > 1 else (y - 1, 4))
    ly = by.get((y - 1, qn))
    out = {"latest_period": last["label"]}
    for m in ("sales", "pat", "eps"):
        cur = last.get(m)
        pq = prev.get(m) if prev else None
        py = ly.get(m) if ly else None
        out[m] = {"cur": cur, "prev_q": pq, "prev_y": py, "qoq": pct(cur, pq), "yoy": pct(cur, py)}
    return out


# --------------------------------------------------------------------------- state
COMPANY_MARKET_KEYS = ("quote", "tech", "weight", "mcap_m", "price")


def split_market(state):
    """(state without market data, market data) - the first is safe to publish."""
    import copy
    pub = copy.deepcopy(state)
    market = {"constituents": {}, "companies": {}, "index": pub.pop("index", None), "priceAsOf": pub.pop("priceAsOf", None)}
    for c in pub.get("constituents") or []:
        m = {k: c.pop(k) for k in MARKET_CONSTITUENT_KEYS + ("_index",) if k in c}
        if m:
            market["constituents"][c.get("symbol")] = m
    market["universe"] = {}
    for c in pub.get("universe") or []:
        m = {k: c.pop(k) for k in MARKET_CONSTITUENT_KEYS + UNIVERSE_MARKET_KEYS + ("_index",) if k in c}
        if m:
            market["universe"][c.get("symbol")] = m
    ix = pub.get("indices")
    if ix:                                             # index levels are market data; member lists are not
        market["indices"] = {k: ix.pop(k) for k in ("list", "closes", "at") if k in ix}
    for sym, st in (pub.get("companies") or {}).items():
        m = {k: st.pop(k) for k in COMPANY_MARKET_KEYS if k in st}
        eq = st.get("equity") or {}
        m["equity"] = eq
        st["equity"] = {k: eq.get(k) for k in ("shares", "face_value", "free_float_pct")}
        market["companies"][sym] = m
    return pub, market


def merge_market(state, market):
    for c in state.get("constituents") or []:
        c.update((market.get("constituents") or {}).get(c.get("symbol")) or {})
    for c in state.get("universe") or []:
        c.update((market.get("universe") or {}).get(c.get("symbol")) or {})
    if market.get("indices"):
        state.setdefault("indices", {}).update(market["indices"])
    for sym, m in (market.get("companies") or {}).items():
        st = (state.get("companies") or {}).get(sym)
        if st is not None:
            st.update(m)
    if market.get("index") is not None:
        state["index"] = market["index"]
    if market.get("priceAsOf"):
        state["priceAsOf"] = market["priceAsOf"]
    return state


def load_state():
    state = {"companies": {}, "constituents": [], "runs": []}
    if STATE_FILE.exists():
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    if VAULT and MARKET_ENC.exists():
        try:
            import vault
            merge_market(state, vault.open_sealed(MARKET_ENC.read_text(encoding="utf-8"), os.environ["PORTAL_PASSWORD"]))
        except Exception as e:
            log.warning("Saved market data could not be opened (%s) - starting it again", type(e).__name__)
    return state


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    if VAULT:
        import vault
        state, market = split_market(state)
        MARKET_ENC.write_text(vault.seal(market, os.environ["PORTAL_PASSWORD"]), encoding="utf-8")
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


# --------------------------------------------------------------------------- main per-company
def write_chart(sym, tech):
    """Chart series go to their own small file (rewritten only when it changes)."""
    if not tech or "chart" not in tech:
        return
    chart = tech.pop("chart")
    path = (VAULT_SITE if VAULT else SITE_DATA) / "charts" / f"{sym}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(chart, separators=(",", ":"))
    if not path.exists() or path.read_text(encoding="utf-8") != body:
        path.write_text(body, encoding="utf-8")


PRICES_FILE = (_TMP / "kse_prices.json") if VAULT else (ROOT / "data" / "prices.json")
_PRICES = None


PRICES_ARCHIVE_ENC = PRICES_ENC.with_name("prices_archive.enc")   # older years: sealed once, rewritten only on change
PRICES_ARCHIVE_FILE = PRICES_FILE.with_name(PRICES_FILE.stem + "_archive.json")
_ARCHIVE_SIG = None


def _archive_cut():
    """Days before 1 January two years ago live in the archive file."""
    return f"{_pkt_now().year - 2}-01-01"


def _sig(obj):
    import hashlib
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _load_prices():
    global _PRICES, _ARCHIVE_SIG
    if _PRICES is None:
        arch = {}
        try:
            if VAULT:
                import vault
                pw = os.environ["PORTAL_PASSWORD"]
                _PRICES = vault.open_sealed(PRICES_ENC.read_text(encoding="utf-8"), pw) if PRICES_ENC.exists() else {}
                if PRICES_ARCHIVE_ENC.exists():
                    arch = vault.open_sealed(PRICES_ARCHIVE_ENC.read_text(encoding="utf-8"), pw)
            else:
                _PRICES = json.loads(PRICES_FILE.read_text(encoding="utf-8"))
                if PRICES_ARCHIVE_FILE.exists():
                    arch = json.loads(PRICES_ARCHIVE_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            log.warning("Price store unreadable (%s) - starting afresh", e)
            _PRICES, arch = {}, {}
        _PRICES.setdefault("stocks", {})
        _PRICES.setdefault("index", {})
        _PRICES.setdefault("tried", {})
        _ARCHIVE_SIG = _sig(arch) if arch else None
        for sym, rows in (arch.get("stocks") or {}).items():
            _PRICES["stocks"].setdefault(sym, {}).update(rows)
        for d, v in (arch.get("index") or {}).items():
            _PRICES["index"].setdefault(d, v)
    return _PRICES


def _split_prices():
    cut = _archive_cut()
    recent = {k: v for k, v in _PRICES.items() if k not in ("stocks", "index")}
    recent["stocks"], recent["index"] = {}, {}
    arch = {"stocks": {}, "index": {}}
    for sym, rows in _PRICES["stocks"].items():
        for d, v in rows.items():
            (arch if d < cut else recent)["stocks"].setdefault(sym, {})[d] = v
    for d, v in _PRICES["index"].items():
        (arch if d < cut else recent)["index"][d] = v
    return recent, arch


def _save_prices():
    global _ARCHIVE_SIG
    if _PRICES is None:
        return
    recent, arch = _split_prices()
    changed = bool(arch["stocks"] or arch["index"]) and _sig(arch) != _ARCHIVE_SIG
    if VAULT:
        import vault
        pw = os.environ["PORTAL_PASSWORD"]
        PRICES_ENC.parent.mkdir(parents=True, exist_ok=True)
        PRICES_ENC.write_text(vault.seal(recent, pw), encoding="utf-8")
        if changed:
            PRICES_ARCHIVE_ENC.write_text(vault.seal(arch, pw), encoding="utf-8")
            _ARCHIVE_SIG = _sig(arch)
        return
    PRICES_FILE.parent.mkdir(parents=True, exist_ok=True)
    for path, obj, go in ((PRICES_FILE, recent, True), (PRICES_ARCHIVE_FILE, arch, changed)):
        if go:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, path)
    if changed:
        _ARCHIVE_SIG = _sig(arch)


def _summary_text(data: bytes):
    """PSX closing files: gzip until mid-2018, ZIP since. Both hold one '|'-separated text file."""
    import gzip
    import zipfile
    if data[:2] == b"\x1f\x8b":
        return [gzip.decompress(data).decode("latin-1", errors="replace")]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return [z.read(n).decode("latin-1", errors="replace") for n in z.namelist()]


def parse_market_summary(data: bytes, wanted):
    """PSX 'Market Summary (Closing)' file. Layout (same since 2014):
    date|symbol|sector code|name|open|high|low|close|volume|previous close (LDCP)|...
    Returns {symbol: (close, volume, open, high, low, ldcp, name)} for the wanted symbols. Each row is checked:
    open, high, low and close must be consistent. PSX lowers the LDCP on the day a share goes ex-bonus,
    ex-rights or splits (MARI 16-Sep-2024: LDCP 378.09 against a real close of 3,536.83), which is how
    capital changes are found."""
    out = {}
    for text in _summary_text(data):
        for line in text.splitlines():
            f = [x.strip() for x in line.split("|")]
            if len(f) < 9 or f[1] not in wanted or f[1] in out:
                continue
            nums = [to_num(x) if re.fullmatch(r"-?[\d,]*\.?\d+", x or "") else None for x in f[4:10]]
            if len(nums) < 5 or None in nums[:5]:
                continue
            o, h, l, c, vol = nums[:5]
            ldcp = nums[5] if len(nums) > 5 else None
            if not (l <= c <= h and l <= o <= h and c > 0):
                continue
            out[f[1]] = (c, vol, o, h, l, ldcp, f[3])
    return out


PRICE_FMT = "ok3"          # files read with open/high/low, close, volume and capital-change factor
HISTORY_START = dt.date(2013, 10, 1)   # PSX's daily closing files start around the beginning of 2014


def _cap_factor(sym, d, ldcp, name, P):
    """Price factor on an ex-bonus / ex-rights / split day: PSX's adjusted previous close over the real one.
    Ex-dividend days are left alone (charts show actual traded prices apart from share-count changes)."""
    if not ldcp:
        return None
    rows = P["stocks"].get(sym) or {}
    prev = max((k for k in rows if k < d), default=None)
    if not prev:
        return None
    pc = rows[prev][0]
    if not pc:
        return None
    f = ldcp / pc
    flagged = bool(re.search(r"X[BR]|SPLIT", name or "", re.I))
    if abs(f - 1) < 0.005 or (not flagged and abs(f - 1) < 0.2):
        return None
    if f <= 0.02 or f > 1.2:                         # nonsense: keep actual prices
        return None
    return round(f, 6)


def update_price_history(http, symbols, days=None, budget=None):
    """Fetch missing daily closing files (official PSX downloads, back to early 2014) and store daily bars
    per symbol as [close, volume, open, high, low] (+ capital-change factor on ex-bonus/rights/split days).
    Newest days are fetched first, so a partial run still leaves the recent years complete."""
    P = _load_prices()
    today = _pkt_now()
    start = HISTORY_START if days is None else (today - dt.timedelta(days=days)).date()
    wanted = set(symbols)
    if "covered" not in P:                            # symbols whose full history has been read
        P["covered"] = sorted(P["stocks"].keys())
    new = wanted - set(P["covered"])
    bf = P.get("backfill")
    if new and (not bf or set(bf.get("syms") or []) != new):
        bf = P["backfill"] = {"syms": sorted(new), "tried": {}}
        log.info("Price history: reading every daily file again for %d newly added shares", len(new))
    elif not new:
        P.pop("backfill", None)
        bf = None
    fetched, pending = 0, []
    d = today.date()
    while d >= start:
        back = (today.date() - d).days
        if d.weekday() < 5 and not (back == 0 and today.hour < 17):
            key = d.isoformat()
            t = P["tried"].get(key)
            # "gone" = PSX answered 404 (holiday / never published). Plain "missing" (older runs could not tell a
            # 404 from a dropped connection) is asked once more.
            if not (t == PRICE_FMT or (t in ("gone", "empty") and back > 3)):
                pending.append(key)
            elif bf and t == PRICE_FMT and key not in bf["tried"]:
                pending.append(key)                    # already read, but not for the newly added shares
        d -= dt.timedelta(days=1)
    more = budget is not None and len(pending) > budget
    if budget is not None:
        pending = pending[:budget]
    got, net_fail = {}, 0
    for key in pending:
        if net_fail >= 8:                              # PSX is dropping requests: stop, carry on next run
            log.warning("Price history: PSX stopped answering - %d days left for the next run",
                        len(pending) - pending.index(key))
            more = True
            break
        try:
            data = http.get(f"{BASE}/download/mkt_summary/{key}.Z", binary=True, tries=2, timeout=25)
            rows = parse_market_summary(data, wanted)
            got[key] = rows
            for sym, (c, v, o, h, l, ldcp, name) in rows.items():
                P["stocks"].setdefault(sym, {})[key] = [c, v, o, h, l]
            if bf:
                bf["tried"][key] = 1
            P["tried"][key] = PRICE_FMT if rows or P["tried"].get(key) == PRICE_FMT else "empty"
            P.get("fails", {}).pop(key, None)
            fetched += 1
            net_fail = 0
        except Exception as e:
            fails = P.setdefault("fails", {})
            if "HTTP 404" in str(e) or not str(e).startswith("GET "):
                P["tried"][key] = "gone"               # holiday / not published / unreadable file
                fails.pop(key, None)
                net_fail = 0
            else:                                      # connection trouble: ask again next run (3 runs at most)
                fails[key] = fails.get(key, 0) + 1
                if fails[key] >= 3:
                    P["tried"][key] = "gone"
                    fails.pop(key)
                else:
                    P["tried"].pop(key, None)
                net_fail += 1
            log.debug("summary %s: %s", key, e)
        if fetched and fetched % 200 == 0:
            log.info("Price history: %d of %d daily files read", fetched, len(pending))
    # capital-change factors need the day before as well, so work them out once everything is in. The oldest
    # day read in a partial run has no day before it yet: keep its raw values for the next run.
    edge = P.pop("edge", None) or {}
    for key, rows in edge.items():
        got.setdefault(key, {k: tuple(v) for k, v in rows.items()})
    if more and got:
        oldest = min(got)
        P["edge"] = {oldest: {k: list(v) for k, v in got[oldest].items()}}
    if bf and not more:                                # every day has now been read for the new shares
        P["covered"] = sorted(set(P["covered"]) | set(bf["syms"]))
        P.pop("backfill", None)
        log.info("Price history: full history now held for %d added shares", len(bf["syms"]))
    n_adj = 0
    for key, rows in got.items():
        for sym, (c, v, o, h, l, ldcp, name) in rows.items():
            f = _cap_factor(sym, key, ldcp, name, P)
            if f and key in P["stocks"].get(sym, {}):
                P["stocks"][sym][key] = P["stocks"][sym][key][:5] + [f]
                n_adj += 1
                log.info("  %s %s: bonus/rights/split, prices before scaled by %.4f", sym, key, f)
    _save_prices()
    days_held = len({d for rows in P["stocks"].values() for d in rows})
    first = min((d for rows in P["stocks"].values() for d in rows), default=None)
    log.info("Price history: %d daily files fetched this run, %d capital changes; %d sessions held since %s%s",
             fetched, n_adj, days_held, first, " (more to fetch next run)" if more else "")


# --------------------------------------------------------------------------- intraday (live) snapshots
INTRADAY_FILE = Path(os.environ.get("INTRADAY_FILE") or (_TMP / "kse_intraday.enc"))


def _pkt_now():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=5)))


def _drop_closed_days(data):
    """Remove days the market did not trade (PSX holidays, or a day on which the index never moved)."""
    import psx_calendar
    for d in list(data or {}):
        x = data[d] or {}
        idx = [v for v in (x.get("idx") or []) if v is not None]
        if not psx_calendar.is_trading_day(d) or (len(idx) >= 30 and max(idx) == min(idx)):
            data.pop(d, None)
    return data


def load_intraday():
    try:
        text = INTRADAY_FILE.read_text(encoding="utf-8")
        if os.environ.get("PORTAL_PASSWORD"):
            import vault
            return _drop_closed_days(vault.open_sealed(text, os.environ["PORTAL_PASSWORD"]))
        return _drop_closed_days(json.loads(text))
    except Exception:
        return {}


def save_intraday(data):
    INTRADAY_FILE.parent.mkdir(parents=True, exist_ok=True)
    if os.environ.get("PORTAL_PASSWORD"):
        import vault
        INTRADAY_FILE.write_text(vault.seal(data, os.environ["PORTAL_PASSWORD"]), encoding="utf-8")
    else:
        INTRADAY_FILE.write_text(json.dumps(data), encoding="utf-8")


def merge_intraday(a, b):
    """Join two copies of the intraday series minute by minute (a run that was stopped or restarted keeps only part
    of the day; the other copy fills the gaps). Values from `a` win where both have a minute."""
    out = {}
    for day in sorted(set(a or {}) | set(b or {})):
        A, B = (a or {}).get(day) or {}, (b or {}).get(day) or {}
        if not A.get("t") or not B.get("t"):
            out[day] = A if A.get("t") else B
            continue
        times = sorted(set(A["t"]) | set(B["t"]))
        ia, ib = {t: i for i, t in enumerate(A["t"])}, {t: i for i, t in enumerate(B["t"])}

        def col(sa, sb):
            return [(sa[ia[t]] if sa is not None and t in ia and ia[t] < len(sa) and sa[ia[t]] is not None
                     else sb[ib[t]] if sb is not None and t in ib and ib[t] < len(sb) else None) for t in times]
        d = {"t": times, "idx": col(A.get("idx"), B.get("idx")), "px": {}, "vol": {}}
        for k in ("px", "vol"):
            for sym in set(A.get(k) or {}) | set(B.get(k) or {}):
                d[k][sym] = col((A.get(k) or {}).get(sym), (B.get(k) or {}).get(sym))
        ix = set(A.get("ix") or {}) | set(B.get("ix") or {})
        if ix:
            d["ix"] = {n: col((A.get("ix") or {}).get(n), (B.get("ix") or {}).get(n)) for n in ix}
        out[day] = d
    _drop_closed_days(out)
    for k in sorted(out)[:-3]:
        out.pop(k, None)
    return out


def remote_intraday():
    """The copy the live loop keeps on the 'intra' branch (sealed), or {}."""
    try:
        import subprocess
        import vault
        root = Path(__file__).resolve().parent.parent
        r = subprocess.run(["git", "fetch", "-q", "--depth", "1", "origin", "intra"], cwd=root, capture_output=True, text=True, timeout=120)
        if r.returncode:
            return {}
        txt = subprocess.run(["git", "show", "FETCH_HEAD:intraday.enc"], cwd=root, capture_output=True, text=True, timeout=60).stdout
        return vault.open_sealed(txt, os.environ["PORTAL_PASSWORD"]) if txt else {}
    except Exception as e:
        log.info("Intraday copy not read (%s)", e)
        return {}


def record_snapshot(cons, indices=None):
    """Add the current price and volume of every constituent (and the index level) to today's intraday series.
    Only during trading hours (9:15-16:45 Pakistan time, Monday-Friday)."""
    now = _pkt_now()
    import psx_calendar
    if not psx_calendar.is_trading_day(now.date()) or not (dt.time(9, 15) <= now.time() <= dt.time(16, 45)):
        return None
    data = load_intraday()
    day = data.setdefault(now.date().isoformat(), {"t": [], "idx": [], "px": {}, "vol": {}})
    hhmm = now.strftime("%H:%M")
    if day["t"] and day["t"][-1] == hhmm:
        return data
    lv = next((c.get("_index") for c in cons if c.get("_index")), None) or {}
    n = len(day["t"])
    day["t"].append(hhmm)
    day["idx"].append(lv.get("level"))
    for c in cons:
        if c.get("price") is None:
            continue
        px, vol = day["px"].setdefault(c["symbol"], [None] * n), day["vol"].setdefault(c["symbol"], [None] * n)
        px.append(c["price"])
        vol.append(c.get("volume"))
    for x in indices or []:                            # every PSX index's level (read every two minutes in the live loop)
        if x.get("name") and x.get("level") is not None:
            day.setdefault("ix", {}).setdefault(x["name"], [None] * n).append(x["level"])
    for arr in (day.get("ix") or {}).values():
        arr.extend([None] * (len(day["t"]) - len(arr)))
    for sym in day["px"]:                              # keep every series the same length
        for arr in (day["px"][sym], day["vol"][sym]):
            arr.extend([None] * (len(day["t"]) - len(arr)))
    for k in sorted(data)[:-3]:                        # keep the last 3 sessions
        data.pop(k, None)
    save_intraday(data)
    return data


def news_refs(git, now):
    """Push targets for the news commit: the 'news' branch plus nw/HHMM named after its 2-minute slot (a branch name
    never asked for before is served fresh by GitHub's file host at once). Slots older than ~12 minutes are deleted."""
    slot = f"{now:%H}{now.minute // 2 * 2:02d}"
    keep = {f"{(now - dt.timedelta(minutes=2 * i)):%H}{(now - dt.timedelta(minutes=2 * i)).minute // 2 * 2:02d}" for i in range(6)}
    old = []
    try:
        old = [l.split("refs/heads/nw/")[1] for l in git("ls-remote", "--heads", "origin", "nw/*").stdout.split()
               if l.startswith("refs/heads/nw/")]
    except Exception:
        pass
    return ["HEAD:refs/heads/news", f"HEAD:refs/heads/nw/{slot}"] + [f":refs/heads/nw/{o}" for o in old if o not in keep]


def live_loop(max_minutes=340, every=15):
    """Run through the trading session: read all KSE-100 prices/volumes and the index every `every` seconds,
    keep 1-minute intraday series, and publish a small sealed file (live.enc) to the 'live' branch, replacing it
    each time so the repository does not grow. The website polls that file."""
    import subprocess
    import time
    import vault
    pw = os.environ["PORTAL_PASSWORD"]
    root = Path(__file__).resolve().parent.parent
    import threading

    def branch_repo(dirname):
        work = root / dirname
        work.mkdir(exist_ok=True)
        git = lambda *a, cwd=work: subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True)
        if not (work / ".git").exists():
            git("init", "-q")
            url = git("remote", "get-url", "origin", cwd=root).stdout.strip()
            git("remote", "add", "origin", url)
            for line in git("config", "--get-regexp", r"^http\..*\.extraheader$", cwd=root).stdout.splitlines():
                k, v = line.split(" ", 1)
                git("config", k, v)                      # same credentials as the checkout
            git("config", "user.name", "kse100-bot")
            git("config", "user.email", "kse100-bot@users.noreply.github.com")
        return work, git

    work, git = branch_repo(".livebranch")
    nwork, ngit = branch_repo(".newsbranch")
    iwork, igit = branch_repo(".intrabranch")
    # a restarted run picks up the minutes the earlier run recorded (the cache is only saved when a run ends cleanly)
    try:
        joined = merge_intraday(load_intraday(), remote_intraday())
        if joined:
            save_intraday(joined)
    except Exception as e:
        log.info("Intraday join failed (%s)", e)
    intra_at = [0.0]

    def publish_intraday(force=False):
        if not force and time.time() - intra_at[0] < 180:
            return
        intra_at[0] = time.time()
        try:
            if not INTRADAY_FILE.exists():
                return
            (iwork / "intraday.enc").write_text(INTRADAY_FILE.read_text(encoding="utf-8"), encoding="utf-8")
            igit("checkout", "-q", "--orphan", "tmp")
            igit("add", "intraday.enc")
            igit("commit", "-q", "-m", "intraday")
            r = igit("push", "-q", "-f", "origin", "HEAD:refs/heads/intra")
            igit("branch", "-q", "-D", "intra-old")
            igit("branch", "-q", "-m", "intra-old")
            if r.returncode:
                log.info("Intraday publish failed: %s", r.stderr[:200])
        except Exception as e:
            log.info("Intraday publish failed: %s", e)

    def news_and_markets():
        """Headlines and world prices for the sidebars, every ~2 minutes while the market is open."""
        try:
            import markets
            import news
            (nwork / "news.json").write_text(json.dumps(news.collect(root / "docs" / "data" / "summary.json"),
                                                        ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            (nwork / "markets.enc").write_text(vault.seal(markets.collect(), pw), encoding="utf-8")
            ngit("checkout", "-q", "--orphan", "tmp")
            ngit("add", "news.json", "markets.enc")
            ngit("commit", "-q", "-m", "news")
            r = ngit("push", "-q", "-f", "origin", *news_refs(ngit, _pkt_now()))
            ngit("branch", "-q", "-D", "news-old")
            ngit("branch", "-q", "-m", "news-old")
            if r.returncode:
                log.info("News publish failed: %s", r.stderr[:200])
        except Exception as e:
            log.info("News/markets update failed: %s", e)

    # slot branches left from an earlier run are removed first
    lv_refs = []
    try:
        old_lv = [l.split("refs/heads/")[1] for l in git("ls-remote", "--heads", "origin", "lv/*").stdout.split() if l.startswith("refs/heads/lv/")]
        if old_lv:
            git("push", "-q", "origin", *[f":refs/heads/{o}" for o in old_lv])
    except Exception:
        pass
    side, side_at = None, 0.0
    last_all, last_idx, cycle = [], None, 0
    http = Http()
    start, n_ok = time.time(), 0
    import psx_calendar

    def publish_closed(reason):
        """Tell open pages the market is shut today, so they show the last session instead of 'open'."""
        (root / ".market_closed_today").write_text(reason)          # the workflow then starts no follow-up run
        try:
            (work / "live.enc").write_text(vault.seal({"at": _pkt_now().isoformat(timespec="seconds"), "closed": reason,
                                                      "date": _pkt_now().date().isoformat()}, pw), encoding="utf-8")
            git("checkout", "-q", "--orphan", "tmp")
            git("add", "-A", "live.enc")
            git("commit", "-q", "-m", "market closed")
            git("push", "-q", "-f", "origin", "HEAD:refs/heads/live", f"HEAD:refs/heads/lv/{_pkt_now():%H%M}00")
        except Exception as e:
            log.info("Closed notice not published: %s", e)
    if not psx_calendar.is_trading_day(_pkt_now().date()):
        log.info("PSX closed today (%s) - live loop stops", psx_calendar.holiday_name(_pkt_now().date()) or "weekend")
        publish_closed("holiday")
        return 0
    first_sig, first_at = None, None
    while time.time() - start < max_minutes * 60:
        now = _pkt_now()
        if now.weekday() >= 5 or not (dt.time(9, 10) <= now.time() <= dt.time(16, 50)):
            log.info("Outside market hours - live loop stops")
            break
        t0 = time.time()
        if time.time() - side_at > 120 and not (side and side.is_alive()):
            side_at = time.time()
            side = threading.Thread(target=news_and_markets, daemon=True)
            side.start()
        try:
            cons = get_constituents(http)
        except Exception as e:
            log.info("Live read failed (%s); retrying", e)
            time.sleep(20)
            continue
        kse_syms = {c["symbol"] for c in cons}
        cycle += 1
        allrows = last_all
        if cycle % 2 == 1 or not last_all:             # every other listed share, in one page, every 30 seconds
            try:
                allrows = last_all = [r for r in get_allshare(http) if r["symbol"] not in kse_syms]
            except Exception as e:
                log.info("All Share page not read (%s)", e)
        if cycle % 4 == 1 or not last_idx:             # all index levels, every minute
            try:
                last_idx = index_overview(http)
            except Exception:
                pass
        idx_list = last_idx
        lv = next((c.get("_index") for c in cons if c.get("_index")), None) or {}
        data = record_snapshot(cons + allrows, idx_list) or load_intraday()
        today = (data or {}).get(now.date().isoformat())
        if today:                                      # the live file carries the minute-by-minute series of KSE-100 shares only (size)
            today = {**today, "px": {k: v for k, v in today["px"].items() if k in kse_syms},
                     "vol": {k: v for k, v in today["vol"].items() if k in kse_syms}}
        live = {"at": now.isoformat(timespec="seconds"), "index": lv, "indices": idx_list,
                "stocks": {c["symbol"]: [c.get("price"), c.get("chg_pct"), c.get("volume"), c.get("idx_points"), c.get("ldcp")]
                           for c in cons + allrows if c.get("price") is not None},
                # the full minute series once a minute (the page adds the in-between minutes from the prices):
                # keeps the 15-second download small on phones
                "intraday": {"date": now.date().isoformat(), **today} if today and (cycle % 4 == 1 or not lv_refs) else None}
        # an unannounced holiday (moon-sighted Eid etc.): nothing at all trades after the open
        sig = round(sum((x[2] or 0) for x in (live.get("stocks") or {}).values() if x and len(x) > 2), 0)
        if first_sig is None:
            first_sig, first_at = sig, now
        elif sig != first_sig:
            first_sig = -1                                        # trading seen: never a holiday
        open_at = dt.time(9, 17) if now.weekday() == 4 else dt.time(9, 32)
        if first_sig == sig and now.time() >= (dt.datetime.combine(now.date(), open_at) + dt.timedelta(minutes=20)).time() \
                and (now - first_at).total_seconds() >= 900:
            log.info("Nothing has traded since the open - treating today as a PSX holiday")
            publish_closed("holiday")
            break
        sealed = vault.seal(live, pw)
        (work / "live.enc").write_text(sealed, encoding="utf-8")
        if live.get("intraday"):                       # the day so far on its own, for a page that opens between full series
            (work / "day.enc").write_text(vault.seal(live["intraday"], pw), encoding="utf-8")
        # a copy named after its minute: a new file name is never served stale by GitHub's 5-minute file cache,
        # so the page can read it when its API allowance is used up. Keep the last 6 minutes.
        mdir = work / "m"
        mdir.mkdir(exist_ok=True)
        slot = f"{now:%H%M}{'00' if now.second < 30 else '30'}"          # older pages: one file per 30-second slot
        (mdir / f"{slot}.enc").write_text(sealed, encoding="utf-8")
        for f in sorted(mdir.glob("*.enc"))[:-10]:
            f.unlink()
        git("checkout", "-q", "--orphan", "tmp")
        git("add", "-A", "live.enc", "m", *(["day.enc"] if (work / "day.enc").exists() else []))
        git("commit", "-q", "-m", "live prices")
        # the same commit under a branch named after its 15-second slot (lv/HHMMSS): a name never asked for before is
        # served fresh by GitHub's file host straight away, so the page sees new prices within seconds without using
        # its API allowance. Slots older than ~2 minutes are deleted in the same push.
        s15 = f"{now:%H%M}{now.second // 15 * 15:02d}"
        refs = [f"HEAD:refs/heads/live", f"HEAD:refs/heads/lv/{s15}"] + [f":refs/heads/lv/{o}" for o in lv_refs[:-8]]
        r = git("push", "-q", "-f", "origin", *refs)
        if not r.returncode:
            lv_refs = [o for o in lv_refs[-8:] if o != s15] + [s15]
        git("branch", "-q", "-D", "live-old")
        git("branch", "-q", "-m", "live-old")
        n_ok += 1
        if r.returncode:
            log.info("Publish failed: %s", r.stderr[:200])
        elif n_ok % 30 == 1:
            log.info("Live %s: KSE-100 %s, %d stocks", now.strftime("%H:%M"), lv.get("level"), len(live["stocks"]))
        publish_intraday()
        # next read at the start of the next 15-second slot (2 s past it)
        wait = every - time.time() % every + 2
        time.sleep(wait if wait >= 5 else wait + every)
    publish_intraday(force=True)
    if lv_refs:
        git("push", "-q", "origin", *[f":refs/heads/lv/{o}" for o in lv_refs])
    log.info("Live loop done: %d updates", n_ok)
    return 0



def _in_session():
    """Monday-Friday from 9:00 AM until 20 minutes after the close (3:30 PM, Fridays 4:30 PM)."""
    now = _pkt_now()
    m = now.hour * 60 + now.minute
    return now.weekday() < 5 and 9 * 60 <= m <= (16 * 60 + 50 if now.weekday() == 4 else 15 * 60 + 50)


def _price_stamp():
    """Time the PSX prices relate to: now during a session, otherwise the last session's close
    (Mon-Thu 3:30 PM, Fri 4:30 PM), so a weekend or evening read is not shown as a fresh price."""
    now = _pkt_now()
    wd, m = now.weekday(), now.hour * 60 + now.minute
    close = 16 * 60 + 30 if wd == 4 else 15 * 60 + 30
    if wd < 5 and 9 * 60 <= m <= close + 20:
        return now.isoformat(timespec="minutes")
    d = now.date() if (wd < 5 and m > close) else now.date() - dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    c = 16 * 60 + 30 if d.weekday() == 4 else 15 * 60 + 30
    return dt.datetime(d.year, d.month, d.day, c // 60, c % 60, tzinfo=now.tzinfo).isoformat(timespec="minutes")

def live_update():
    """Quick refresh during market hours: one request for all KSE-100 prices and volumes, then rebuild."""
    state = load_state()
    http = Http()
    try:
        cons = get_constituents(http)
    except Exception as e:
        log.error("Live prices not available: %s", e)
        return 3
    idx = next((c.get("_index") for c in cons if c.get("_index")), None)
    record_snapshot(cons)
    try:
        record_index_level([dict(c) for c in cons])     # yesterday's close, and today's after 3:35 PM
    except Exception as e:
        log.info("Index close not recorded: %s", e)
    if idx and (_in_session() or not (state.get("index") or {}).get("live")):   # closed: keep the last trading day's figures
        state.setdefault("index", {})["live"] = {"level": idx.get("level"), "change": idx.get("change"), "high": idx.get("high"),
                                                 "low": idx.get("low"), "at": _price_stamp()}
    for c in cons:
        c.pop("_index", None)
    old = {c["symbol"]: c for c in state.get("constituents") or []}
    state["constituents"] = [{**old.get(c["symbol"], {}), **c} for c in cons]
    state["priceAsOf"] = _price_stamp()
    save_state(state)
    build_site(state)
    log.info("Live prices updated at %s; KSE-100 %s; index history %d days", state["priceAsOf"],
             (state.get("index") or {}).get("live"), len(index_history(state.get("constituents"))))
    return 0


def strip_market_data(state):
    """Public mode: remove every PSX market-data field from the saved state."""
    for c in state.get("constituents") or []:
        for k in MARKET_CONSTITUENT_KEYS + ("_index",):
            c.pop(k, None)
    for st in (state.get("companies") or {}).values():
        for k in ("quote", "tech", "weight", "mcap_m", "price"):
            st.pop(k, None)
        eq = st.get("equity") or {}
        st["equity"] = {k: eq.get(k) for k in ("shares", "face_value", "free_float_pct")}
    state.pop("index", None)


def record_index_level(cons):
    """KSE-100 close from the PSX page's index ticker (level and change vs the previous close).
    - Before the open (change 0) or during the session, level - change is the previous session's final close:
      it overwrites whatever was stored for that day (an early reading taken before PSX finalised the close).
    - After 16:00 on a trading day the level is today's final close."""
    lv = next((c.get("_index") for c in cons if c.get("_index")), None)
    for c in cons:
        c.pop("_index", None)
    if not lv or lv.get("level") is None:
        return
    P = _load_prices()
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=5)))
    import psx_calendar
    if not psx_calendar.is_trading_day(now.date()):      # weekend / PSX holiday: the page shows the last session
        return
    level, chg = lv["level"], lv.get("change") or 0
    prev_day = psx_calendar.prev_trading_day(now.date())
    hm = (now.hour, now.minute)
    if hm < (9, 30):                                    # before the open the page shows the last final close
        day, val = prev_day.isoformat(), round(level, 2)
        P["index"][day] = val
    elif hm < (16, 0):
        day = prev_day.isoformat()
        val = P["index"].setdefault(day, round(level - chg, 2))
    else:                                               # after the close: today's final level (re-read each run)
        day, val = now.date().isoformat(), round(level, 2)
        P["index"][day] = val
    log.info("KSE-100 close on record: %s = %s (PSX page: %s, change %s)", day, val, level, chg)
    _save_prices()


def price_history_for(sym, adjust=True):
    """Daily bars, oldest first. Prices before a bonus issue, rights issue or split are scaled by PSX's own
    factor (and volumes the other way) so the chart has no false crash on the ex-date."""
    P = _load_prices()
    rows = sorted((P["stocks"].get(sym) or {}).items())
    out = [{"d": d, "c": v[0], "v": v[1], "o": v[2] if len(v) > 4 else None, "h": v[3] if len(v) > 4 else None,
            "l": v[4] if len(v) > 4 else None} for d, v in rows]
    if adjust:
        k = 1.0
        for i in range(len(rows) - 1, -1, -1):
            if k != 1.0:
                r = out[i]
                for f in ("c", "o", "h", "l"):
                    if r[f] is not None:
                        r[f] = r[f] * k
                if r["v"]:
                    r["v"] = r["v"] / k
            v = rows[i][1]
            if len(v) > 5 and v[5]:
                k *= v[5]
        out = _clean_bars(out)
    return out


def _clean_bars(out):
    """Two faults PSX's closing files can carry, fixed so a chart or a comparison never shows a false move:
    - a one-day bad print (a close far off both neighbours, which agree with each other) is dropped;
    - a change in share capital PSX gave no factor for (a share consolidation or capital reduction) shows as a
      one-day move no trading could make - over 100% up or 60% down from the previous day, with trading on
      consecutive days: earlier prices are scaled by that day's ratio, as a split would be. A move after a long
      suspension is kept, because then the price really did reset."""
    if len(out) < 3:
        return out
    keep = [out[0]]
    for i in range(1, len(out) - 1):
        a, b, c = out[i - 1]["c"], out[i]["c"], out[i + 1]["c"]
        if a and b and c and 0.8 < c / a < 1.25 and not (0.5 < b / a < 2.0):
            continue                                   # bad print
        keep.append(out[i])
    keep.append(out[-1])
    out = keep
    jump = {}                                          # index -> capital-change ratio at that day (raw prices)
    for i in range(1, len(out)):
        a, b = out[i - 1]["c"], out[i]["c"]
        gap = (dt.date.fromisoformat(out[i]["d"]) - dt.date.fromisoformat(out[i - 1]["d"])).days
        if a and b and gap <= 5 and (b / a > 2.0 or b / a < 0.4):
            jump[i] = b / a
    if jump:
        k = 1.0
        for i in range(len(out) - 1, -1, -1):
            if k != 1.0:
                r = out[i]
                for f in ("c", "o", "h", "l"):
                    if r[f] is not None:
                        r[f] = r[f] * k
                if r["v"]:
                    r["v"] = r["v"] / k
            if i in jump:
                k *= jump[i]
    return out


OFFICIAL_SEED = Path(__file__).resolve().parent.parent / "data" / "kse100_official.b64"


def merge_official_index():
    """Official PSX KSE-100 daily closes (copied from PSX's own index chart) supplied once, either as the
    KSE100_OFFICIAL secret or a seed file (gzip+base64 JSON {date: close}). They replace any rebuilt values and
    are kept in the sealed price store; the seed file is removed once merged."""
    import base64
    import gzip
    txt = os.environ.get("KSE100_OFFICIAL") or (OFFICIAL_SEED.read_text().strip() if OFFICIAL_SEED.exists() else "")
    if not txt:
        return 0
    try:
        seed = json.loads(gzip.decompress(base64.b64decode(txt)))
    except Exception as e:
        log.warning("Official KSE-100 seed unreadable: %s", e)
        return 0
    P = _load_prices()
    n = 0
    for d, v in seed.items():
        if v and P["index"].get(d) != v:
            P["index"][d] = round(float(v), 2)
            n += 1
    P["indexOfficialSince"] = min(seed)
    P["indexOfficialUntil"] = max(seed)
    _save_prices()
    if OFFICIAL_SEED.exists():
        OFFICIAL_SEED.unlink()
    log.info("Official KSE-100 closes merged: %d days updated (%s to %s)", n, min(seed), max(seed))
    return n


def index_history(cons=None):
    """KSE-100 daily closes. Real recorded closes where we have them; before that, rebuilt from today's
    members' bonus/split-adjusted closing prices weighted by their free-float shares (the way the index is
    built). Each day's move uses only companies that traded on both days, and the series is chained back
    from the earliest real close, so a company listing later causes no jump. Rebuilt days carry "r": True.
    Going back years this tracks today's members, not the index's membership at the time."""
    P = _load_prices()
    real = {d: v for d, v in P["index"].items() if v}
    # a recorded day with no PSX closing file was a holiday (or a mislabelled day): drop it
    trade_days = {d for t, v in P.get("tried", {}).items() for d in [t] if v == PRICE_FMT}
    today = _pkt_now().date().isoformat()
    if trade_days:
        first = min(trade_days)
        official_to = P.get("indexOfficialUntil") or ""
        real = {d: v for d, v in real.items() if d in trade_days or d >= today or d < first
                or d <= official_to or P["tried"].get(d) is None}
    ff = {c["symbol"]: c.get("free_float_m") for c in (cons or []) if c.get("free_float_m")}
    rebuilt = {}
    if len(ff) >= 80:
        adj = {sym: {r["d"]: r["c"] for r in price_history_for(sym)} for sym in ff}
        cover = {}
        for m_sym in ff:
            for d in adj[m_sym]:
                cover[d] = cover.get(d, 0) + 1
        # only full trading days (most of today's free-float weight traded); thin files - holidays with a few
        # odd trades, half days - are skipped instead of breaking the chain
        dates = sorted(d for d, w in cover.items() if w >= 0.4 * len(ff) or d in real)
        moves = {}
        for p_d, d in zip(dates, dates[1:]):
            a = b = 0.0
            n = 0
            for m_sym, f in ff.items():
                x, y = adj[m_sym].get(p_d), adj[m_sym].get(d)
                if x and y:
                    a += f * x
                    b += f * y
                    n += 1
            moves[d] = b / a if a and n >= 20 else 1.0   # nothing comparable: carry the level flat
        anchor = min((d for d in real if d in set(dates)), default=None)
        if anchor:
            lvl = real[anchor]
            i = dates.index(anchor)
            for j in range(i, 0, -1):                 # walk back from the first real close
                lvl = lvl / moves[dates[j]]
                rebuilt[dates[j - 1]] = lvl
            lvl = real[anchor]
            for j in range(i + 1, len(dates)):        # fill any later gaps in the real record
                d = dates[j]
                lvl = real.get(d) or lvl * moves[d]
                if d not in real:
                    rebuilt[d] = lvl
        thin = sorted(d for d, w in cover.items() if w < 0.4 * len(ff) and d not in real)
        log.info("Index history: %d rebuilt days from %s, anchored on %s%s", len(rebuilt), min(rebuilt, default=None),
                 anchor, f"; skipped {len(thin)} thin days (e.g. {', '.join(thin[-3:])})" if thin else "")
    if P.get("indexOfficialSince"):
        # official closes exist: never show an estimated line before them; fill only later gaps
        rebuilt = {d: v for d, v in rebuilt.items() if d > P["indexOfficialSince"]}
    days = sorted(set(real) | set(rebuilt))
    # index volume: shares traded in the day by today's KSE-100 members (from PSX's closing files)
    members = [c["symbol"] for c in (cons or [])]
    vol = {}
    for m_sym in members:
        for d, bar in (P["stocks"].get(m_sym) or {}).items():
            if len(bar) > 1 and bar[1]:
                vol[d] = vol.get(d, 0) + bar[1]
    return [{"d": d, "c": round(real.get(d) or rebuilt[d], 2), "v": int(vol.get(d, 0)), "r": d not in real} for d in days]


def write_index_charts(state):
    """Daily history for every PSX index other than the KSE-100 (which has its own), for the Compare page.
    Each index is rebuilt the way it is built: today's members weighted by their weight in it, each day's move
    from the members that traded on both days, chained back from the index's latest recorded close (and using
    recorded closes wherever they exist). Going back years it tracks today's members."""
    ix = state.get("indices") or {}
    mem, closes = ix.get("members") or {}, ix.get("closes") or {}
    levels = {o["name"]: o.get("level") for o in ix.get("list") or [] if o.get("level")}
    cache, n = {}, 0
    def adj(sym):
        if sym not in cache:
            cache[sym] = {r["d"]: r["c"] for r in price_history_for(sym) if r.get("c")}
        return cache[sym]
    for code, w in mem.items():
        if code == "KSE100" or not w:
            continue
        try:
            q = {}
            for sym, wt in w.items():
                h = adj(sym)
                if wt and h:
                    q[sym] = wt / h[max(h)]
            if len(q) < 3:
                continue
            tot = sum(w[s_] for s_ in q)
            cover = {}
            for sym in q:
                for d in adj(sym):
                    cover[d] = cover.get(d, 0) + w[sym]
            dates = sorted(d for d, c in cover.items() if c >= 0.5 * tot)
            if len(dates) < 30:
                continue
            real = {d: v for d, v in (closes.get(code) or {}).items() if v and d in set(dates)}
            moves = {}
            for p_d, d in zip(dates, dates[1:]):
                a = b = 0.0
                for sym, f in q.items():
                    x, y = adj(sym).get(p_d), adj(sym).get(d)
                    if x and y:
                        a += f * x
                        b += f * y
                moves[d] = b / a if a else 1.0
            anchor = max(real) if real else dates[-1]
            lvl0 = real.get(anchor) or levels.get(code) or 1000.0
            val = {anchor: lvl0}
            i = dates.index(anchor)
            for j in range(i, 0, -1):
                val[dates[j - 1]] = val[dates[j]] / moves[dates[j]]
            for j in range(i + 1, len(dates)):
                d = dates[j]
                val[d] = real.get(d) or val[dates[j - 1]] * moves[d]
            for d in real:
                val[d] = real[d]
            ds = sorted(val)
            path = (VAULT_SITE if VAULT else SITE_DATA) / "charts" / f"IX_{code}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            body = json.dumps({"d": ds, "c": [round(val[d], 2) for d in ds], "rebuiltBefore": min(real) if real else None}, separators=(",", ":"))
            if not path.exists() or path.read_text(encoding="utf-8") != body:
                path.write_text(body, encoding="utf-8")
            n += 1
        except Exception as e:
            log.info("Index history for %s not built: %s", code, e)
    log.info("Index histories written for %d indices", n)



def write_analytics(state):
    """Series for the analysis pages, built from the adjusted daily closes of every company:
    - SC_<sector>.json: each sector as an index (free-float market-cap weighted, one name capped at 25%), for the rotation map
    - BREADTH.json: share of KSE-100 members above their 50- and 200-day averages, and advancers/decliners, each day
    - VAL__all.json: each company's P/E and dividend-yield history (price against the earnings and dividends known at the time)"""
    import site_data
    comps = state.get("companies") or {}
    base = (VAULT_SITE if VAULT else SITE_DATA) / "charts"
    base.mkdir(parents=True, exist_ok=True)
    hist, tvh = {}, {}
    for sym in comps:
        try:
            rows = price_history_for(sym)
            h = [(r["d"], r["c"]) for r in rows if r.get("c")]
            tvh[sym] = {r["d"]: (r["c"], r.get("v") or 0) for r in rows[-130:] if r.get("c")}
        except Exception:
            h = []
        if len(h) >= 60:
            hist[sym] = h
    if not hist:
        log.info("Analytics: no price histories")
        return
    def put(name, obj):
        path = base / name
        body = json.dumps(obj, separators=(",", ":"))
        if not path.exists() or path.read_text(encoding="utf-8") != body:
            path.write_text(body, encoding="utf-8")
    # ---- sectors
    by_sec = {}
    for sym, st in comps.items():
        if sym in hist and st.get("sector"):
            eq = st.get("equity") or {}
            last = hist[sym][-1][1]
            w = (eq.get("shares") or 0) * (eq.get("free_float_pct") or 0.25) * last
            if w > 0:
                by_sec.setdefault(st["sector"], []).append((sym, w))
    lst = []
    for sec, mem in by_sec.items():
        if len(mem) < 2:
            continue
        tot = sum(w for _, w in mem)
        cap = 0.25 * tot if len(mem) >= 4 else tot
        wts = {sym: min(w, cap) for sym, w in mem}
        tot = sum(wts.values())
        maps = {sym: dict(hist[sym]) for sym in wts}
        cover = {}
        for sym in wts:
            for d in maps[sym]:
                cover[d] = cover.get(d, 0) + wts[sym]
        dates = sorted(d for d, c in cover.items() if c >= 0.5 * tot)
        if len(dates) < 60:
            continue
        val, v = [], 100.0
        for i, d in enumerate(dates):
            if i:
                a = b = 0.0
                for sym, w in wts.items():
                    x, y = maps[sym].get(dates[i - 1]), maps[sym].get(d)
                    if x and y:
                        a += w
                        b += w * y / x
                v = v * (b / a) if a else v
            val.append(round(v, 3))
        key = re.sub(r"[^A-Za-z0-9]+", "_", sec).strip("_")[:40]
        put(f"SC_{key}.json", {"d": dates, "c": val, "n": sec, "members": len(wts)})
        lst.append({"k": key, "n": sec, "members": len(wts), "kse": sum(1 for sym in wts if comps[sym].get("kse"))})
    put("SC__list.json", lst)
    # ---- breadth (KSE-100 members as they are today)
    kse = [sym for sym, st in comps.items() if st.get("kse") and sym in hist]
    cnt = {}
    for sym in kse:
        for d, _ in hist[sym]:
            cnt[d] = cnt.get(d, 0) + 1
    days = sorted(d for d, k in cnt.items() if k >= 0.6 * len(kse))[-760:]     # sessions most members traded
    above50, above200, adv, dec, n_ = [], [], [], [], []
    ser = {sym: dict(hist[sym]) for sym in kse}
    idx = {sym: [d for d, _ in hist[sym]] for sym in kse}
    roll = {}
    for sym in kse:
        cl = [c for _, c in hist[sym]]
        ds = idx[sym]
        s50, s200, acc = {}, {}, 0.0
        pref = [0.0]
        for c in cl:
            pref.append(pref[-1] + c)
        for i, d in enumerate(ds):
            if i >= 49:
                s50[d] = (pref[i + 1] - pref[i - 49]) / 50
            if i >= 199:
                s200[d] = (pref[i + 1] - pref[i - 199]) / 200
        roll[sym] = (s50, s200)
    prev = None
    for d in days:
        a5 = a2 = c5 = c2 = up = dn = 0
        for sym in kse:
            c = ser[sym].get(d)
            if c is None:
                continue
            s50, s200 = roll[sym]
            if d in s50:
                c5 += 1
                a5 += c > s50[d]
            if d in s200:
                c2 += 1
                a2 += c > s200[d]
            if prev:
                p = ser[sym].get(prev)
                if p:
                    up += c > p
                    dn += c < p
        above50.append(round(100 * a5 / c5, 1) if c5 >= 20 else None)
        above200.append(round(100 * a2 / c2, 1) if c2 >= 20 else None)
        adv.append(up)
        dec.append(dn)
        prev = d
    put("BREADTH.json", {"d": days, "a50": above50, "a200": above200, "adv": adv, "dec": dec, "members": len(kse)})
    # ---- valuation history: P/E on the earnings known at each date, yield on the last full year's dividends
    vals = {}
    for sym, st in comps.items():
        if sym not in hist:
            continue
        try:
            try:
                fym = site_data.fy_end_month(st, None, st.get("series") or [], sym) or 6
            except Exception:
                fym = 6
            def q_end(fy, qn):                       # last day of fiscal quarter qn of fiscal year fy
                m = fym - 3 * (4 - qn)
                y = fy
                while m <= 0:
                    m += 12
                    y -= 1
                nxt = dt.date(y + (m == 12), m % 12 + 1, 1)
                return nxt - dt.timedelta(days=1)
            steps = []   # (date the figure became known, earnings per share over the 12 months)
            an = st.get("annual") or {}
            for per, eps in zip(an.get("periods") or [], an.get("eps") or []):
                if eps is None or not str(per).isdigit():
                    continue
                steps.append(((q_end(int(per), 4) + dt.timedelta(days=75)).isoformat(), float(eps)))
            ser = [x for x in (st.get("series") or []) if x.get("eps") is not None and x.get("key")]
            ser.sort(key=lambda x: tuple(x["key"]))
            for i in range(3, len(ser)):
                four = ser[i - 3:i + 1]
                ks = [tuple(x["key"]) for x in four]
                seq = all((b[0] * 4 + b[1]) - (a[0] * 4 + a[1]) == 1 for a, b in zip(ks, ks[1:]))
                if seq:
                    fy, qn = ks[-1]
                    steps.append(((q_end(fy, qn) + dt.timedelta(days=75 if qn == 4 else 45)).isoformat(), sum(float(x["eps"]) for x in four)))
            steps.sort()
            if len(steps) < 1:
                continue
            out_d, out_pe = [], []
            j = -1
            for d, c in hist[sym][-1300:][::5]:
                while j + 1 < len(steps) and steps[j + 1][0] <= d:
                    j += 1
                if j < 0:
                    continue
                e = steps[j][1]
                out_d.append(d)
                out_pe.append(round(c / e, 2) if e > 0 else None)
            if sum(1 for v in out_pe if v) >= 20:
                vals[sym] = {"d": out_d, "pe": out_pe}
        except Exception:
            continue
    put("VAL__all.json", vals)
    # ---- traded value and volume of every share, last 90 sessions (the flows page compares them with NCCPL flows)
    try:
        days_tv = sorted({d for m in tvh.values() for d in m})[-90:]
        tv = {"d": days_tv, "s": {}}
        for sym, m in tvh.items():
            row = [[round(m[d][0], 2), int(m[d][1])] if d in m else 0 for d in days_tv]
            if any(row):
                tv["s"][sym] = [(comps.get(sym) or {}).get("sector") or "", row]
        put("TV__all.json", tv)
        log.info("Traded value file: %d shares, %d days", len(tv["s"]), len(days_tv))
    except Exception as e:
        log.info("Traded value file not written: %s", e)
    log.info("Analytics written: %d sectors, breadth %d days, valuation history for %d companies", len(lst), len(days), len(vals))


MKHIST_ENC = ROOT / "data" / "markets_hist.enc"


def write_market_charts(fetch=True):
    """Commodities, currencies and world indices for the Compare page (daily, ~10 years), one file each.
    The histories are kept sealed in data/ so every site rebuild (not only full runs) still has them."""
    import vault
    hs = None
    if fetch:
        try:
            import markets
            hs = markets.histories()
            if hs and os.environ.get("PORTAL_PASSWORD"):
                MKHIST_ENC.write_text(vault.seal(hs, os.environ["PORTAL_PASSWORD"]), encoding="utf-8")
        except Exception as e:
            log.info("Market histories not read: %s", e)
    if not hs:
        try:
            hs = vault.open_sealed(MKHIST_ENC.read_text(encoding="utf-8"), os.environ["PORTAL_PASSWORD"])
        except Exception as e:
            log.info("No saved market histories: %s", e)
            return
    base = (VAULT_SITE if VAULT else SITE_DATA) / "charts"
    base.mkdir(parents=True, exist_ok=True)
    for k, h in hs.items():
        (base / f"MK_{k}.json").write_text(json.dumps(h, separators=(",", ":")), encoding="utf-8")
    (base / "MK__list.json").write_text(json.dumps([{"k": k, "n": h["n"], "g": h["g"], "u": h["u"]} for k, h in hs.items()],
                                                   separators=(",", ":")), encoding="utf-8")
    log.info("Market histories written: %d", len(hs))


def update_news_archive(keep_days=1100, per_day=40):
    """Keep every headline that touches Pakistan's market, by day, so the Compare report can show the news
    around a past move (the live feed only holds about three days)."""
    try:
        import news
        nd = news.collect(SITE_DATA / "summary.json")
    except Exception as e:
        log.info("News archive not updated: %s", e)
        return
    p = SITE_DATA / "news_hist.json"
    try:
        arc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        arc = {"days": {}}
    days = arc.setdefault("days", {})
    pkt = dt.timezone(dt.timedelta(hours=5))
    for x in nd.get("items", []):
        if not (x.get("pk") or x.get("syms")):
            continue
        try:
            day = dt.datetime.fromisoformat(x["at"].replace("Z", "+00:00")).astimezone(pkt).date().isoformat()
        except Exception:
            continue
        lst = days.setdefault(day, [])
        key = re.sub(r"\W+", "", x["t"].lower())[:80]
        if any(re.sub(r"\W+", "", y["t"].lower())[:80] == key for y in lst):
            continue
        lst.append({k: x.get(k) for k in ("t", "u", "s", "at", "tags", "syms")})
    cut = (dt.date.today() - dt.timedelta(days=keep_days)).isoformat()
    for day in list(days):
        if day < cut:
            del days[day]
        else:
            days[day] = sorted(days[day], key=lambda y: y["at"])[:per_day]
    arc["updated"] = dt.datetime.now(pkt).isoformat(timespec="minutes")
    p.write_text(json.dumps(arc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log.info("News archive: %d days", len(days))


def _n_items(p):
    return sum(len(v) for v in (p.get("statements") or {}).values())


RUN_T0 = time.time()
REPORT_DEADLINE = None      # reports of shares outside the KSE-100 are read until this time each run (spreads the first load)


def process_company(http, c, st, full=False, index_eod=None):
    sym = c["symbol"]
    info = scrape_company(http, sym)
    st["kse"], st["idx"], st["flag"] = bool(c.get("kse")), c.get("idx") or [], c.get("flag")
    pdf_ok = c.get("kse") or REPORT_DEADLINE is None or time.time() < REPORT_DEADLINE
    st["name"] = info["name"] or c.get("name") or st.get("name") or sym
    st["sector"] = info["sector"] or st.get("sector")
    if MODE == "private":
        st["weight"], st["mcap_m"], st["price"] = c.get("weight"), c.get("mcap_m"), c.get("price")
    else:
        for k in ("weight", "mcap_m", "price"):
            st.pop(k, None)
    st["quarterly"] = info["quarterly"] or st.get("quarterly")
    st["annual"] = info["annual"] or st.get("annual")
    st["series"] = quarter_series(st)
    st["grid"] = grid_changes(st["series"])
    st["ratios"] = info.get("ratios") or st.get("ratios")
    st["description"] = info.get("description") or st.get("description")
    eq = info.get("equity") or st.get("equity") or {}
    if MODE == "private":
        st["quote"] = info.get("quote") or st.get("quote")
        st["equity"] = eq
        try:
            import analysis as an
            eod = price_history_for(sym)
            tech = an.technicals(eod, index_eod) if eod else None
            write_chart(sym, tech)
            st["tech"] = tech
        except Exception as e:
            log.info("%s: technicals unavailable (%s)", sym, e)
    else:
        # company information only - no market data
        st["equity"] = {k: eq.get(k) for k in ("shares", "face_value", "free_float_pct")}
        for k in ("quote", "tech"):
            st.pop(k, None)
    latest_res, latest_rep, fin_docs = classify_docs(info["docs"])
    docs_sorted = sorted(info["docs"], key=lambda d: d["date"] or dt.date(1900, 1, 1), reverse=True)
    # when each announcement was first seen here (PSX gives only its date): the portal's announcement feed and
    # its "new" notifications use it. Announcements already listed before this was recorded keep no time.
    prev = {a.get("url"): a for a in st.get("announcements") or []}
    timed = any("seen" in a for a in prev.values())
    now_s = _pkt_now().isoformat(timespec="minutes")
    st["announcements"] = [{"date": d["date"].isoformat() if d["date"] else None, "title": d["title"][:250],
                            "tab": d["tab"], "url": d["url"],
                            "seen": prev[d["url"]].get("seen") if d["url"] in prev else (now_s if timed else None)}
                           for d in docs_sorted[:40]]
    st["profile"] = info.get("profile") or st.get("profile")
    hist = st.setdefault("history", {})
    read_event_notices(sym, st, http)                  # its own budget per run (EVENT_BUDGET)

    def record(doc, parsed, kind):
        parsed.update(url=doc["url"], title=doc["title"][:250], type=kind,
                      date=doc["date"].isoformat() if doc["date"] else None)
        hist[doc["url"]] = parsed

    # 1) latest quarterly / annual report: text PDF -> both statements + directors' review
    def needs(doc):
        h = hist.get(doc["url"])
        if full or h is None:
            return True
        if h.get("type") == "report" and "explain" not in h and h.get("attempts", 1) < 5:
            return True
        import dividends
        if h.get("div_v", 0) < dividends.VERSION and h.get("attempts", 1) < 16:   # dividend reader improved: read again
            return True
        if h.get("type") == "report" and h.get("stm_v", 1) < STM_VERSION and h.get("attempts", 1) < 14 and _stm_gap(h):
            return True                                # statement reader improved (group figures): read again
        if h.get("attempts", 1) >= 3:
            return False
        if _n_items(h) < 2:
            return True
        return h.get("type") == "report" and ("reasons" not in h or not h.get("review_points"))

    def record_retry(doc, parsed, kind):
        prev = hist.get(doc["url"], {})
        parsed["attempts"] = prev.get("attempts", 0) + 1
        record(doc, parsed, kind)

    if pdf_ok and latest_rep and needs(latest_rep):
        data = http.get(latest_rep["url"], binary=True, timeout=240)
        record_retry(latest_rep, parse_report_pdf(data), "report")

    if latest_rep and latest_rep["url"] in hist:
        r = hist[latest_rep["url"]]
        st["review_url"], st["review_points"] = r["url"], r.get("review_points") or []
        st["review_title"], st["review_date"] = r.get("title"), r.get("period_end") or r.get("date")

    # 1b) latest annual report too (once): its statement of changes in equity lists the whole year's dividends,
    #     which a first-quarter report does not
    annual = max((d for d in fin_docs if re.search(r"\bannual\b", d["title"], re.I) and re.search(r"report|accounts|financial\s+statements|transmission", d["title"], re.I)),
                 key=lambda d: d["date"] or dt.date(1900, 1, 1), default=None)
    import dividends
    ha = hist.get(annual["url"]) if annual else None
    if pdf_ok and annual and annual is not latest_rep and (ha is None or (ha.get("div_v", 0) < dividends.VERSION and ha.get("attempts", 1) < 16)):
        try:
            data = http.get(annual["url"], binary=True, timeout=300)
            record_retry(annual, parse_report_pdf(data), "report")
            hist[annual["url"]]["role"] = "annual-for-dividends"
        except Exception as e:
            log.info("%s: annual report not read (%s)", sym, e)

    # 1c) the earlier quarterly reports of the last ~15 months (once each, a few per run): they give a year of
    #     group (consolidated) history, the interim dividends declared earlier in the year, and older explanations
    global PRIOR_LEFT
    is_rep = lambda d: re.search(r"(quarterly|half[\s-]?yearly|interim)\s+(report|accounts)|transmission\s+of\s+(quarterly|half|nine|first|second|third)", d["title"], re.I)
    cutoff = dt.date.today() - dt.timedelta(days=460)
    prior = sorted((d for d in fin_docs if d is not latest_rep and d is not annual and is_rep(d) and d["date"] and d["date"] >= cutoff),
                   key=lambda d: d["date"], reverse=True)[:3]
    for d in prior:
        h = hist.get(d["url"])
        if PRIOR_LEFT <= 0 or not pdf_ok:
            break
        if h is not None and (h.get("attempts", 1) >= 3 or h.get("div_v", 0) >= dividends.VERSION):
            continue
        PRIOR_LEFT -= 1
        try:
            data = http.get(d["url"], binary=True, timeout=240)
            record_retry(d, parse_report_pdf(data), "report")
            hist[d["url"]]["role"] = "earlier-report"
        except Exception as e:
            log.info("%s: earlier report not read (%s)", sym, e)

    # 1d) PSX notices that a cash dividend was credited (one per payment), last ~13 months: they state the amount
    #     and the year, and catch dividends a report's wording hides. Read once each.
    global NOTICE_LEFT
    is_note = lambda d: re.search(r"(credit|payment|dispatch|disbursement)\s+of\s+.{0,30}dividend", d["title"], re.I) \
        and not re.search(r"unclaimed|unpaid|bonus\s+shares?\s+only", d["title"], re.I)
    ncut = dt.date.today() - dt.timedelta(days=400)
    for d in sorted((d for d in info["docs"] if d.get("date") and d["date"] >= ncut and is_note(d)
                     and (d["url"] not in hist or (hist[d["url"]].get("div_v", 0) < dividends.VERSION and hist[d["url"]].get("attempts", 1) < 4))),
                    key=lambda d: d["date"], reverse=True)[:6]:
        if NOTICE_LEFT <= 0:                       # small one- or two-page notices: read even when the report budget is spent
            break
        NOTICE_LEFT -= 1
        try:
            data = http.get(d["url"], binary=True, timeout=120)
            pr = parse_results_pdf(data)
            keep = {k: pr.get(k) for k in ("div_events", "div_v", "current_dividend")}
            keep["status"] = "dividend notice"
            record_retry(d, keep, "notice")
        except Exception as e:
            log.info("%s: dividend notice not read (%s)", sym, e)

    # 2) results announcement newer than the report (report not out yet): usually scanned -> OCR
    rep_date = latest_rep["date"] if latest_rep else None
    if latest_res and (rep_date is None or (latest_res["date"] and latest_res["date"] > rep_date)):
        if pdf_ok and needs(latest_res):
            data = http.get(latest_res["url"], binary=True, timeout=120)
            record_retry(latest_res, parse_results_pdf(data), "result")

    # 3) latest = newest document that yielded figures (else newest document)
    parsed = sorted((p for p in hist.values() if "other than" not in (p.get("title") or "").lower() and p.get("type") != "notice"),
                    key=lambda p: p.get("date") or "", reverse=True)
    good = [p for p in parsed if _n_items(p) >= 2]
    st["latest_result_url"] = (good or parsed or [{}])[0].get("url")
    st["updated"] = dt.datetime.now().isoformat(timespec="minutes")
    st["error"] = None
    return st


def reachable(http):
    try:
        http.get(f"{BASE}/", tries=2, timeout=20)
        return True
    except Exception:
        return False


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="re-parse all PDFs")
    ap.add_argument("--only", default="", help="comma separated symbols")
    ap.add_argument("--site-only", action="store_true", help="rebuild portal data from saved state")
    ap.add_argument("--live", action="store_true", help="quick price/volume refresh (market hours)")
    ap.add_argument("--live-loop", type=int, default=0, help="run the 1-minute live loop for up to N minutes")
    a = ap.parse_args(argv)

    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8"),
                                  logging.StreamHandler(sys.stdout)])
    if a.live_loop:
        return live_loop(a.live_loop) if MODE == "private" else 0
    if a.live:
        return live_update() if MODE == "private" else 0
    state = load_state()
    run = {"start": dt.datetime.now().isoformat(timespec="seconds"), "ok": 0, "failed": [], "note": ""}

    if not a.site_only:
        http = Http()
        try:
            cons = get_constituents(http)
            state["constituents"] = cons
            log.info("KSE-100 constituents: %d", len(cons))
        except Exception as e:
            log.error("Constituents fetch failed: %s", e)
            if not reachable(http):
                log.error("PSX is not reachable from this machine - nothing changed.")
                return 3
            cons = state.get("constituents") or []
            run["note"] = f"Constituents not refreshed ({e}); used saved list of {len(cons)}."
            if not cons:
                log.error("No saved constituent list either - cannot continue.")
                run["note"] = f"FAILED: could not load KSE-100 list from PSX ({e})"
                state["runs"] = (state.get("runs") or [])[-30:] + [run]
                save_state(state)
                build_site(state)
                return 2
        index_eod = None
        refresh_indices(http, state)
        uni = build_universe(http, state, cons)
        state["universe"] = uni
        if MODE == "private":
            try:
                import analysis as an
                record_snapshot(uni)
                lv = next((c.get("_index") for c in cons if c.get("_index")), None)
                if lv and (_in_session() or not (state.get("index") or {}).get("live")):
                    state.setdefault("index", {})["live"] = {**((state.get("index") or {}).get("live") or {}),
                                                             "level": lv.get("level"), "change": lv.get("change"),
                                                             "high": lv.get("high"), "low": lv.get("low"), "at": _price_stamp()}
                state["priceAsOf"] = _price_stamp()
                record_index_level(cons)
                merge_official_index()
                update_price_history(http, [c["symbol"] for c in uni], budget=1800)
                index_eod = index_history(cons)
                itech = an.technicals(index_eod, noun="index", cur="") if len(index_eod) >= 30 else None
                write_chart("KSE100", itech)
                write_index_charts(state)
                write_market_charts()
                update_news_archive()
                try:
                    import macro
                    log.info("Economy: %s", macro.update(SITE_DATA / "macro.json"))
                except Exception as e:
                    log.info("Economy data not updated: %s", e)
                try:
                    import flows
                    log.info("%s", flows.update(SITE_DATA / "flows.json"))
                except Exception as e:
                    log.info("Investor flows not updated: %s", e)
                state["index"] = {**(state.get("index") or {}), "tech": itech, "sessions": len(index_eod),
                                  "since": index_eod[0]["d"] if index_eod else None,
                                  "updated": dt.datetime.now().isoformat(timespec="minutes")}
            except Exception as e:
                log.warning("Price history unavailable: %s", e)
        else:
            state.pop("index", None)
            strip_market_data(state)
        only = {s.strip().upper() for s in a.only.split(",") if s.strip()}
        todo = [c for c in uni if not only or c["symbol"] in only]
        global REPORT_DEADLINE
        REPORT_DEADLINE = time.time() + float(os.environ.get("NEW_REPORTS_MINUTES", "70")) * 60
        net_fail = 0
        run_end = time.time() + float(os.environ.get("RUN_MINUTES", "200")) * 60 - (time.time() - RUN_T0)
        for n, c in enumerate(todo, 1):
            sym = c["symbol"]
            if time.time() > run_end:                    # finish in good time: the rest continues next run
                log.info("Run time limit reached at %d of %d companies - the rest continue next run", n - 1, len(todo))
                break
            st = state["companies"].setdefault(sym, {})
            stale_read = any(h.get("type") == "report" and h.get("stm_v", 1) < STM_VERSION and _stm_gap(h) for h in (st.get("history") or {}).values()
                             if h is (st.get("history") or {}).get(st.get("review_url") or ""))
            if not c.get("kse") and not a.full and not only and st.get("updated") and not st.get("error") and st.get("history") and not stale_read:
                try:
                    if (dt.datetime.now() - dt.datetime.fromisoformat(st["updated"])).total_seconds() < 6 * 3600:
                        st["kse"], st["idx"], st["flag"] = False, c.get("idx") or [], c.get("flag")
                        try:
                            read_event_notices(sym, st, http)   # calendar notices already listed are still read
                        except Exception as e:
                            log.info("%s: notices not read (%s)", sym, e)
                        continue                     # shares outside KSE-100: their dps page is re-read every 6 hours
                except ValueError:
                    pass
            try:
                process_company(http, c, st, full=a.full, index_eod=index_eod)
                run["ok"] += 1
                log.info("[%d/%d] %s ok", n, len(todo), sym)
            except Exception as e:
                run["failed"].append(sym)
                log.warning("[%d/%d] %s failed: %s", n, len(todo), sym, e)
                log.debug(traceback.format_exc())
                if re.search(r"Connection aborted|RemoteDisconnected|timed out|Max retries|ConnectionError|HTTP 5\d\d|HTTP 429|HTTP 403", str(e)):
                    net_fail += 1                    # PSX not answering: keep the company's saved data and status as they were
                    if net_fail >= 8:
                        log.warning("PSX stopped answering (%d companies in a row) - stopping; saved data kept, next run continues", net_fail)
                        break
                    time.sleep(5 * net_fail)
                else:
                    st["error"] = str(e)[:300]
            else:
                net_fail = 0
            if n % 10 == 0:
                save_state(state)
        if todo and len(run["failed"]) > 0.8 * len(todo) and not reachable(http):
            log.error("PSX stopped answering during the run - previous data kept.")
            return 3
        save_state(state)
    if MODE != "private":
        strip_market_data(state)
    run["end"] = dt.datetime.now().isoformat(timespec="seconds")
    state["runs"] = (state.get("runs") or [])[-30:] + [run]
    save_state(state)
    build_site(state)
    log.info("Portal data written to %s", SITE_DATA)
    return 0


# --------------------------------------------------------------------------- portal data
# --------------------------------------------------------------------------- company logos (from each company's own website)
LOGO_DIR = None   # set to SITE_DATA / "logos" at first use


def _logo_words_ok(im, name):
    """A logo either has no words or carries the company's own name; a banner saying 'report 2026' is not a logo."""
    try:
        import pytesseract
        txt = pytesseract.image_to_string(im.convert("L"), config="--psm 6").lower()
    except Exception:
        return True
    words = set(re.findall(r"[a-z]{3,}", txt))
    if not words:
        return not re.search(r"20\d\d", txt)
    if words & {"report", "quarterly", "annual", "financial", "statements", "accounts", "interim", "year", "period", "ended",
                "condensed", "unaudited", "half", "nine", "months", "contents", "directors", "review"} or re.search(r"20\d\d", txt):
        return False
    own = set(re.findall(r"[a-z]{3,}", (name or "").lower())) - {"limited", "company", "pakistan", "the", "and", "ltd"}
    return bool(words & own) or len(words) <= 2


def logo_quality(im, strict=False):
    """Is this picture a logo? Rejects photographs (their edges are busy; a logo sits on a plain ground), very wide
    strips and blank images; puts white artwork on a navy backing so it shows. Returns the image to keep, or None."""
    from PIL import Image
    im = im.convert("RGBA")
    w, h = im.size
    if w < (40 if strict else 32) or h < 16 or w / h > (6.5 if strict else 13) or h / w > 2.2:   # websites often use wide wordmarks
        return None
    data = list(im.getdata())
    opaque = sum(1 for p in data if p[3] > 200) / len(data)
    vis = [p for p in data if p[3] > 40]
    if len(vis) < 0.03 * len(data):
        return None
    lum = [0.299 * r + 0.587 * g + 0.114 * b for r, g, b, a in vis]
    mean = sum(lum) / len(lum)
    if opaque > 0.6 and max(lum) - min(lum) < 8:     # a filled box of one colour: not a logo
        return None
    if opaque > 0.6 and strict:                      # a crop from a report cover: logos have a plain border, photos a busy one
        rgb = im.convert("RGB"); px = rgb.load()
        pts = [px[x, 0] for x in range(w)] + [px[x, h - 1] for x in range(w)] + [px[0, y] for y in range(h)] + [px[w - 1, y] for y in range(h)]
        bl = sorted(0.299 * r + 0.587 * g + 0.114 * b for r, g, b in pts)
        med = bl[len(bl) // 2]
        if sum(1 for v in bl if abs(v - med) < 18) / len(bl) < 0.7:
            return None
        if mean < 50:                                # nearly all dark
            return None
    elif opaque <= 0.6 and mean > 215:               # white artwork on a transparent ground: back it with navy
        bg = Image.new("RGBA", im.size, (20, 33, 61, 255))
        bg.alpha_composite(im)
        im = bg
    return im


def logo_from_pdf(data, pages=2, name=""):
    """The company's logo from the cover of its own report: an embedded picture near the top of the first pages,
    logo-shaped (wider than tall, not a full-page photo). Returns PNG bytes (at most 320x160) or None."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c
    from PIL import Image
    best = None
    doc = pdfium.PdfDocument(data)
    try:
        for pi in range(min(pages, len(doc))):
            page = doc[pi]
            pw, ph = page.get_size()
            for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=3):
                try:
                    l, b, r, t = obj.get_bounds() if hasattr(obj, "get_bounds") else obj.get_pos()
                except Exception:
                    continue
                w, h = r - l, t - b
                if w < 30 or h < 12 or w > pw * 0.6 or h > ph * 0.22 or not (0.7 <= w / h <= 7):
                    continue
                top = 1 - t / ph                              # 0 = top edge of the page
                if top > 0.45 and b > ph * 0.12:             # logos sit at the top (or in the footer band)
                    continue
                try:                                         # what actually shows there (masks and overlays included)
                    im = page.render(scale=4, crop=(max(0, l), max(0, b), max(0, pw - r), max(0, ph - t))).to_pil()
                except Exception:
                    continue
                if im.width < 60 or im.height < 20:
                    continue
                g = im.convert("L").resize((40, 20))
                px = list(g.getdata())
                if max(px) - min(px) < 40:                   # flat colour block, not a logo
                    continue
                score = (pi * 2) + top + abs(w / pw - 0.22)  # first page, near the top, moderate size
                if (best is None or score < best[0]) and logo_quality(im, strict=True) is not None and _logo_words_ok(im, name):
                    best = (score, im)
            page.close()
    finally:
        doc.close()
    if not best:
        return None
    im = logo_quality(best[1], strict=True)
    if im is None:
        return None
    im.thumbnail((320, 160))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def save_logo(sym, png, source):
    """Keep a logo found in a report (preferred over one from the website)."""
    if not png:
        return
    d = SITE_DATA / "logos"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "index.json"
    try:
        index = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        index = {}
    for ext in ("svg",):
        (d / f"{sym}.{ext}").unlink(missing_ok=True)
    (d / f"{sym}.png").write_bytes(png)
    index[sym] = "png"
    f.write_text(json.dumps(index, sort_keys=True), encoding="utf-8")
    src = d / "sources.json"
    try:
        srcs = json.loads(src.read_text(encoding="utf-8"))
    except Exception:
        srcs = {}
    srcs[sym] = source
    src.write_text(json.dumps(srcs, sort_keys=True), encoding="utf-8")


def fetch_logo_candidates(sess, site):
    """Possible logos from the company's own website, best first: images and inline drawings marked as the logo or
    brand (in the header first), then the site's large icons. Yields (ext, bytes): a PNG no larger than 640x320, or
    an SVG as served. The caller keeps the first that passes its checks."""
    from bs4 import BeautifulSoup as _BS
    from urllib.parse import urljoin as _uj
    site = (site or "").strip().strip("/ ")
    urls = [site] if re.match(r"https?://", site, re.I) else ["https://" + site, "https://www." + site.removeprefix("www."), "http://" + site]
    r = None
    for u in urls:
        try:
            r = sess.get(u, timeout=15)
            if r.status_code == 200 and len(r.text) > 500:
                break
        except Exception:
            r = None
    if r is None or r.status_code != 200:
        return
    soup, base = _BS(r.text, "lxml"), r.url
    BAD = r"partner|client|footer|award|cert|sponsor|payment|secp|psx|complain|jamapunji|sdms|banner|slider|social|facebook|twitter|linkedin|youtube|instagram|whatsapp|app-?store|google-?play|wordpress|loader|spinner"
    def marked(el):                      # the element, or the link / box around it, says "logo" or "brand"
        bits = []
        for e in [el, el.parent, el.parent.parent if el.parent else None]:
            if e is None or not hasattr(e, "get"):
                continue
            bits += [e.get("src") or "", e.get("alt") or "", " ".join(e.get("class") or []), e.get("id") or "", e.get("aria-label") or ""]
        t = " ".join(bits)
        return re.search(r"logo|brand", t, re.I) and not re.search(BAD, t, re.I)
    head = soup.find("header") or soup.find(class_=re.compile(r"header|navbar|topbar", re.I))
    scopes = [head, soup] if head else [soup]
    seen, out = set(), []
    for sc in scopes:
        for el in sc.find_all(["img", "svg"])[:80]:
            if not marked(el):
                continue
            if el.name == "svg":
                if len(el.find_all(["path", "polygon", "circle", "rect", "text"])) >= 2:
                    m = str(el)
                    if "xmlns" not in m[:200]:
                        m = m.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"', 1)
                    if m not in seen:
                        seen.add(m); out.append(("inline", m))
                continue
            src = el.get("src") or el.get("data-src") or el.get("data-lazy-src") or ""
            if not src and el.get("srcset"):
                src = el.get("srcset").split(",")[-1].strip().split(" ")[0]
            if src and not src.startswith("data:"):
                u = _uj(base, src.strip())
                if u not in seen:
                    seen.add(u); out.append(("url", u))
    icons = []
    for l in soup.find_all("link"):
        rel = " ".join(l.get("rel") or []).lower()
        if "icon" in rel and l.get("href"):
            sz = max([int(x) for x in re.findall(r"(\d+)x\d+", l.get("sizes") or "")] or [180 if "apple" in rel else 32])
            if sz >= 96:
                icons.append((sz, _uj(base, l.get("href"))))
    for _, u in sorted(icons, reverse=True) + [(0, _uj(base, "/apple-touch-icon.png"))]:
        if u not in seen:
            seen.add(u); out.append(("url", u))
    for kind, v in out[:12]:
        if kind == "inline":
            yield "svg", v.encode("utf-8")
            continue
        try:
            g = sess.get(v, timeout=15)
            if g.status_code != 200 or len(g.content) < 300:
                continue
            data, ct = g.content, (g.headers.get("content-type") or "").lower()
            if "svg" in ct or v.lower().split("?")[0].endswith(".svg") or b"<svg" in data[:3000]:
                if b"<svg" in data[:3000] and len(data) < 400_000:
                    yield "svg", data
                continue
            from PIL import Image
            im = Image.open(io.BytesIO(data))
            im.load()
            if im.width < 48 or im.height < 20:
                continue
            im = logo_quality(im)
            if im is None:
                continue
            im.thumbnail((640, 320))
            buf = io.BytesIO()
            im.save(buf, "PNG")
            yield "png", buf.getvalue()
        except Exception:
            continue


def fetch_logo(sess, site):
    """The first possible logo from the company's website (kept for older callers)."""
    return next(fetch_logo_candidates(sess, site), None)


def update_logos(state, minutes=8, per_run=150):
    """Fetch logos for companies that have none yet (tried again after a week if a site gave nothing)."""
    global LOGO_DIR
    LOGO_DIR = SITE_DATA / "logos"
    LOGO_DIR.mkdir(parents=True, exist_ok=True)
    idx_f = LOGO_DIR / "index.json"
    try:
        index = json.loads(idx_f.read_text(encoding="utf-8"))
    except Exception:
        index = {}
    sess = requests.Session()
    sess.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                         "Accept": "text/html,application/xhtml+xml,image/avif,image/webp,image/*,*/*;q=0.8"})
    end, n, got = time.time() + minutes * 60, 0, 0
    tried = state.setdefault("logoTried", {})
    today = dt.date.today()
    for sym, st in (state.get("companies") or {}).items():
        if time.time() > end or n >= per_run:
            break
        site = ((st.get("profile") or {}).get("website") or "").strip()
        if not site or sym in index:
            continue
        last = tried.get(sym)
        if last and (today - dt.date.fromisoformat(last)).days < 7:
            continue
        n += 1
        tried[sym] = today.isoformat()
        try:
            res = fetch_logo(sess, site)
        except Exception:
            res = None
        if res:
            ext, data = res
            (LOGO_DIR / f"{sym}.{ext}").write_bytes(data)
            index[sym] = ext
            got += 1
    idx_f.write_text(json.dumps(index, sort_keys=True), encoding="utf-8")
    log.info("Company logos: %d new this run, %d in all (%d sites tried)", got, len(index), n)


def build_site(state):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import site_data
    if not VAULT:
        site_data.write_site_data(state, SITE_DATA)
        return
    import copy
    import shutil
    import vault
    # 1) the public website: results only
    pub, _ = split_market(state)
    strip_market_data(pub)
    site_data.MODE_OVERRIDE = "public"
    site_data.write_site_data(pub, SITE_DATA)
    shutil.rmtree(SITE_DATA / "charts", ignore_errors=True)
    # 2) the private website data: results + prices + technicals, sealed with the owner's password
    full = copy.deepcopy(state)
    try:
        import analysis as an
        merge_official_index()
        idx = index_history(full.get("constituents"))
        if len(idx) >= 30:
            itech = an.technicals(idx, noun="index", cur="")
            write_chart("KSE100", itech)
            full.setdefault("index", {})["tech"] = itech
        try:
            write_index_charts(full)
        except Exception as e:
            log.info("Index charts not rebuilt: %s", e)
        try:
            write_analytics(full)
        except Exception as e:
            log.warning("Analytics not built: %s", e)
        write_market_charts(fetch=False)
        for sym, st in (full.get("companies") or {}).items():
            eod = price_history_for(sym)
            if eod:
                t = an.technicals(eod, idx or None)
                write_chart(sym, t)
                st["tech"] = t
    except Exception as e:
        log.warning("Technicals not rebuilt: %s", e)
    site_data.MODE_OVERRIDE = "private"
    site_data.write_site_data(full, VAULT_SITE)
    site_data.MODE_OVERRIDE = None
    files = {}
    for f in sorted(VAULT_SITE.rglob("*.json")):
        files[f.relative_to(VAULT_SITE).as_posix()] = json.loads(f.read_text(encoding="utf-8"))
    intr = merge_intraday(remote_intraday(), load_intraday())      # the live loop's minute-by-minute copy first
    if intr:
        files["charts/_intraday.json"] = intr          # sealed on its own below: loaded after the page opens
    if "summary.json" in files:
        files["summary.json"]["priceAsOf"] = state.get("priceAsOf")
        files["summary.json"].setdefault("index", {})["live"] = (state.get("index") or {}).get("live")
    # price charts (2 years of daily prices per stock) are most of the private data but only needed on a company's
    # Technical tab: seal each one separately so the main bundle the page loads at start is small
    pw = os.environ["PORTAL_PASSWORD"]
    cdir = SITE_DATA / "charts"
    cdir.mkdir(parents=True, exist_ok=True)
    keep = set()
    for k in [k for k in files if k.startswith("charts/")]:
        name = k.split("/", 1)[1].rsplit(".", 1)[0] + ".enc"
        (cdir / name).write_text(vault.seal(files.pop(k), pw), encoding="utf-8")
        keep.add(name)
    for f in cdir.glob("*.enc"):
        if f.name not in keep:
            f.unlink()
    # each company's full page data is sealed on its own too (data/cv/SYM.enc) and fetched when that company is opened,
    # so the bundle every visit downloads and unpacks is little more than the summary
    vdir = SITE_DATA / "cv"
    vdir.mkdir(parents=True, exist_ok=True)
    keep_cv = set()
    for k in [k for k in files if k.startswith("companies/")]:
        name = k.split("/", 1)[1].rsplit(".", 1)[0] + ".enc"
        (vdir / name).write_text(vault.seal(files.pop(k), pw), encoding="utf-8")
        keep_cv.add(name)
    for f in vdir.glob("*.enc"):
        if f.name not in keep_cv:
            f.unlink()
    (SITE_DATA / VAULT_ENC_NAME).write_text(vault.seal({"files": files}, pw), encoding="utf-8")
    log.info("Private data sealed: %d files (+%d charts and %d companies sealed separately)", len(files), len(keep), len(keep_cv))


if __name__ == "__main__":
    sys.exit(main())
