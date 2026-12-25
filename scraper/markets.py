"""World markets for the sidebar: commodities, Asian / US / European / Gulf indices, currencies, rates.

Prices come from Yahoo Finance's public chart data (delayed). With PORTAL_PASSWORD set the file is sealed
like the other private price data, so only the owner's view can open it.

    python scraper/markets.py OUT    (writes OUT, sealed when PORTAL_PASSWORD is set)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re

import requests

# group, label, Yahoo symbol, unit / note, decimals
WATCH = [
    ("Pakistan", "US dollar in rupees", "PKR=X", "Rs per $", 2),
    ("Pakistan", "UAE dirham in rupees", "AEDPKR=X", "Rs per AED", 2),
    ("Pakistan", "Saudi riyal in rupees", "SARPKR=X", "Rs per SAR", 2),
    ("Pakistan", "UK pound in rupees", "GBPPKR=X", "Rs per £", 2),
    ("Pakistan", "Euro in rupees", "EURPKR=X", "Rs per €", 2),
    ("Commodities", "Brent crude", "BZ=F", "$ per barrel", 2),
    ("Commodities", "WTI crude", "CL=F", "$ per barrel", 2),
    ("Commodities", "Natural gas", "NG=F", "$ per mmBtu", 3),
    ("Commodities", "Gold", "GC=F", "$ per ounce", 1),
    ("Commodities", "Silver", "SI=F", "$ per ounce", 2),
    ("Commodities", "Copper", "HG=F", "$ per pound", 3),
    ("Commodities", "Cotton", "CT=F", "US cents per pound", 2),
    ("Commodities", "Wheat", "ZW=F", "US cents per bushel", 1),
    ("Commodities", "Palm oil (proxy: soybean oil)", "ZL=F", "US cents per pound", 2),
    ("Asia", "Nikkei 225 (Japan)", "^N225", "", 0),
    ("Asia", "Hang Seng (Hong Kong)", "^HSI", "", 0),
    ("Asia", "Shanghai Composite (China)", "000001.SS", "", 0),
    ("Asia", "Sensex (India)", "^BSESN", "", 0),
    ("Asia", "KOSPI (South Korea)", "^KS11", "", 0),
    ("Asia", "Taiwan Weighted", "^TWII", "", 0),
    ("Asia", "ASX 200 (Australia)", "^AXJO", "", 0),
    ("Asia", "Straits Times (Singapore)", "^STI", "", 0),
    ("Asia", "Jakarta Composite", "^JKSE", "", 0),
    ("Gulf", "Tadawul (Saudi Arabia)", "^TASI.SR", "", 0),
    ("Gulf", "Dubai Financial Market", "DFMGI.AE", "", 0),
    ("US & Europe", "S&P 500", "^GSPC", "", 0),
    ("US & Europe", "Dow Jones", "^DJI", "", 0),
    ("US & Europe", "Nasdaq Composite", "^IXIC", "", 0),
    ("US & Europe", "VIX (fear gauge)", "^VIX", "", 2),
    ("US & Europe", "FTSE 100 (UK)", "^FTSE", "", 0),
    ("US & Europe", "DAX (Germany)", "^GDAXI", "", 0),
    ("US & Europe", "CAC 40 (France)", "^FCHI", "", 0),
    ("Currencies & rates", "Dollar index", "DX-Y.NYB", "", 2),
    ("Currencies & rates", "Euro in dollars", "EURUSD=X", "$ per €", 4),
    ("Currencies & rates", "Dollar in Chinese yuan", "CNY=X", "yuan per $", 3),
    ("Currencies & rates", "Dollar in Indian rupees", "INR=X", "₹ per $", 2),
    ("Currencies & rates", "US 10-year bond yield", "^TNX", "%", 2),
    ("Currencies & rates", "Bitcoin", "BTC-USD", "$", 0),
]

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "application/json"}


def fx_spikes(cs, sym):
    """Yahoo's daily rupee files carry short runs of bad closes (one to three days ~3% off, with the days either side
    agreeing). A run of up to 3 closes that sits more than 1.5% away from both the close before and the close after it,
    while those two agree within 1%, is dropped. Real moves don't snap back like that."""
    if not sym.endswith("=X") or len(cs) < 3:
        return set()
    bad, good = set(), cs[0]
    i = 1
    while i < len(cs) - 1:
        hit = 0
        for run in (1, 2, 3):
            j = i + run
            if j >= len(cs):
                break
            b = cs[j]
            if abs(good / b - 1) <= 0.01 and all(abs(cs[k] / good - 1) > 0.015 and abs(cs[k] / b - 1) > 0.015 for k in range(i, j)):
                hit = run
                break
        if hit:
            bad.update(range(i, i + hit))
            i += hit
        else:
            good = cs[i]
            i += 1
    return bad


def quote(session, sym):
    last = None
    for host in ("query1", "query2"):
        try:
            r = session.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(sym)}",
                            params={"range": "1mo", "interval": "1d"}, timeout=15)
            if r.status_code != 200:
                last = f"HTTP {r.status_code}"
                time.sleep(1)
                continue
            res = (r.json().get("chart") or {}).get("result") or []
            if not res:
                last = "no data"
                continue
            m, ts = res[0]["meta"], res[0].get("timestamp") or []
            closes = ((res[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
            pts = [(t, c) for t, c in zip(ts, closes) if c is not None and c > 0]
            drop = fx_spikes([c for t, c in pts], sym)
            pts = [p for i, p in enumerate(pts) if i not in drop]
            price = m.get("regularMarketPrice")
            if price is None and pts:
                price = pts[-1][1]
            at = m.get("regularMarketTime")
            # previous close: the last daily close before the latest price's trading day, with days counted in the
            # exchange's own time zone (Asian bars and Sunday-evening futures sessions start on the previous UTC day)
            off = m.get("gmtoffset") or 0
            local = lambda t: dt.datetime.fromtimestamp(t + off, dt.timezone.utc).date()
            day = local(at or 0)
            prev = next((c for t, c in reversed(pts) if local(t) < day), None)
            prev = prev if prev is not None else m.get("previousClose") or m.get("chartPreviousClose")
            per = (m.get("currentTradingPeriod") or {}).get("regular") or {}
            now = time.time()
            is_open = bool(per.get("start") and per.get("end") and per["start"] <= now <= per["end"] and at and now - at < 1800)
            return {"price": price, "prev": prev, "at": at, "open": is_open, "spark": [round(c, 4) for t, c in pts[-22:]],
                    "ccy": m.get("currency"), "src": "Yahoo"}, None
        except Exception as e:
            last = str(e)[:100]
    return None, last


# Second source: CNBC's quote service. Used to catch the two ways Yahoo goes wrong: a price that stops updating
# (the S&P 500 sat on the previous day's close for a whole session) and a futures series that has rolled to another
# contract month (Brent). Its official previous close also settles the day's change.
CNBC = {"PKR=X": "PKR=", "AEDPKR=X": "AEDPKR=", "SARPKR=X": "SARPKR=", "GBPPKR=X": "GBPPKR=", "EURPKR=X": "EURPKR=",
        "BZ=F": "@LCO.1", "CL=F": "@CL.1", "NG=F": "@NG.1", "GC=F": "@GC.1", "SI=F": "@SI.1", "HG=F": "@HG.1",
        "CT=F": "@CT.1", "ZW=F": "@W.1", "ZL=F": "@BO.1", "^N225": ".N225", "^HSI": ".HSI", "000001.SS": ".SSEC",
        "^BSESN": ".BSESN", "^KS11": ".KS11", "^TWII": ".TWII", "^AXJO": ".AXJO", "^STI": ".STI", "^JKSE": ".JKSE",
        "^TASI.SR": ".TASI", "DFMGI.AE": ".DFMGI", "^GSPC": ".SPX", "^DJI": ".DJI", "^IXIC": ".IXIC", "^VIX": ".VIX",
        "^FTSE": ".FTSE", "^GDAXI": ".GDAXI", "^FCHI": ".FCHI", "DX-Y.NYB": ".DXY", "EURUSD=X": "EUR=", "CNY=X": "CNY=",
        "INR=X": "INR=", "^TNX": "US10Y", "BTC-USD": "BTC.CM="}


def _num(v):
    try:
        return float(str(v).replace(",", "").replace("%", "").replace("+", ""))
    except Exception:
        return None


def cnbc_quotes(session):
    # futures: also the next contract month, so a series that has rolled forward is matched to the right month
    syms = list(CNBC.values()) + [v[:-2] + ".2" for v in CNBC.values() if v.startswith("@") and v.endswith(".1")]
    out = {}
    for i in range(0, len(syms), 12):
        try:
            r = session.get("https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol",
                            params={"symbols": "|".join(syms[i:i + 12]), "requestMethod": "itv", "noform": "1",
                                    "partnerId": "2", "fund": "1", "exthrs": "1", "output": "json"}, timeout=20)
            for x in ((r.json().get("FormattedQuoteResult") or {}).get("FormattedQuote") or []):
                lt = str(x.get("last_time") or "")
                if "T" not in lt:               # a bare date means no live quote for this market
                    continue
                try:
                    at = dt.datetime.fromisoformat(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", lt)).timestamp()
                except Exception:
                    continue
                last, prev = _num(x.get("last")), _num(x.get("previous_day_closing"))
                if last and prev and last > 0 and prev > 0:
                    ct = re.search(r"\(([A-Z][a-z]{2})'(\d\d)\)", str(x.get("name") or ""))
                    out[x.get("symbol")] = {"price": last, "prev": prev, "at": int(at),
                                            "open": x.get("curmktstatus") == "REG_MKT" and time.time() - at < 1800,
                                            **({"ct": f"{ct.group(1)} '{ct.group(2)}"} if ct else {})}
        except Exception:
            continue
    return out


def reconcile(sym, y, c, c2=None):
    """Pick the right figures from Yahoo (y) and CNBC (c; c2 = next futures month) for one market."""
    # Futures roll: near expiry the market (and Yahoo's continuous series) moves to the next month while CNBC's
    # ".1" still shows the expiring one (Brent Feb vs Mar can be ~$2 apart). Follow the month that is traded:
    # when Yahoo matches CNBC's next month, use that month's official figures.
    if c and c2 and y and abs(y["price"] / c["price"] - 1) > 0.006 and abs(y["price"] / c2["price"] - 1) <= 0.006:
        c = c2
    if not c:
        return y
    if not y:
        return {**c, "spark": [], "src": "CNBC"}
    tol = 0.006 if sym.endswith("=X") else 0.02 if sym in ("BTC-USD", "^VIX", "^TNX", "NG=F") else 0.012
    stale = c["at"] > (y.get("at") or 0) + 3 * 3600            # Yahoo stopped updating
    apart = abs(y["price"] / c["price"] - 1) > tol              # a different contract month, or a bad Yahoo price
    if stale or apart:
        return {**y, "price": c["price"], "prev": c["prev"], "at": c["at"], "open": c["open"],
                "spark": (y.get("spark") or [])[:-1] + [c["price"]] if not apart else [], "src": "CNBC",
                **({"ct": c["ct"]} if c.get("ct") else {})}
    # same price: take the official previous close when Yahoo's day counting disagrees with it
    ct = {"ct": c["ct"]} if c.get("ct") else {}
    if y.get("prev") and abs(y["prev"] / c["prev"] - 1) > 0.002 and abs(c["at"] - (y.get("at") or 0)) < 12 * 3600:
        return {**y, "prev": c["prev"], "src": "Yahoo, previous close CNBC", **ct}
    return {**y, **ct}


STALE_DAYS = 8          # a price not updated for this long (e.g. a delisted contract) is left out, never shown as live

# Richards Bay coal: the API4 benchmark (FOB Richards Bay, 6,000 kcal) is Argus/McCloskey data sold by subscription,
# and ICE's futures prices are not open to automated reading. So the price is kept in data/coal_api4.json and set
# with the "Set coal price" workflow (Actions -> Set coal price -> Run workflow). Long-running jobs re-read it every
# 10 minutes from the repo, so a new price shows everywhere without restarting anything.
COAL_FILE = "data/coal_api4.json"
_COAL = {"t": 0, "row": None}


def coal_richards_bay(session):
    if _COAL["row"] and time.time() - _COAL["t"] < 600:
        return dict(_COAL["row"])
    row = _coal_richards_bay(session)
    _COAL.update(t=time.time(), row=row)
    return dict(row)


_MON = "FGHJKMNQUVXZ"


def _coal_tv(session):
    """ICE API4 Richards Bay futures, nearest live contract, from TradingView's public (10-min delayed) quote list."""
    today = dt.date.today()
    tick = []
    for i in range(0, 4):
        y, m = today.year + (today.month - 1 + i) // 12, (today.month - 1 + i) % 12
        tick.append(f"ICEEUR:AFR{_MON[m]}{y}")
    r = session.post("https://scanner.tradingview.com/futures/scan", timeout=20,
                     json={"symbols": {"tickers": tick}, "columns": ["close", "change", "expiration", "time"]},
                     headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"})
    r.raise_for_status()
    rows = []
    for x in r.json().get("data", []):
        close, chg, exp, t = (x.get("d") or [None] * 4)[:4]
        if close is None or not exp:
            continue
        e = dt.date(int(str(exp)[:4]), int(str(exp)[4:6]), int(str(exp)[6:8]))
        if e < today:
            continue
        rows.append((e, float(close), chg, t, x["s"]))
    if not rows:
        raise RuntimeError("no live Richards Bay contract")
    e, close, chg, t, sym = min(rows)
    code = sym.split(":")[1][3:]
    mon = dt.date(int(code[1:]), _MON.index(code[0]) + 1, 1)
    return {"price": close, "chg": (chg / 100) if chg is not None else None, "at": int(t) if t else None,
            "ct": f"{mon:%b} '{mon:%y}", "exp": e.isoformat()}


def _coal_richards_bay(session):
    live = None
    try:
        live = _coal_tv(session)
    except Exception:
        live = None
    doc = None
    repo = os.environ.get("GITHUB_REPOSITORY")
    if repo:
        try:
            r = session.get(f"https://api.github.com/repos/{repo}/contents/{COAL_FILE}?ref=main", timeout=20,
                            headers={"Accept": "application/vnd.github.raw+json",
                                     **({"Authorization": "Bearer " + tok} if (tok := os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")) else {})})
            if r.ok:
                doc = r.json()
        except Exception:
            doc = None
    if doc is None:
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", COAL_FILE)
        with open(here, encoding="utf-8") as f:
            doc = json.load(f)
    pts = sorted(doc.get("history", []), key=lambda x: x["date"])
    if live:   # the nearest live futures contract, with its month shown beside the price
        at = live["at"] or int(time.time())
        d = dt.datetime.fromtimestamp(at, dt.timezone.utc).date()
        hist = [x["price"] for x in pts if x["date"] < d.isoformat()]
        prev = live["price"] / (1 + live["chg"]) if live["chg"] is not None else (hist[-1] if hist else None)
        yago = next((x["price"] for x in reversed(pts) if dt.date.fromisoformat(x["date"]) <= d - dt.timedelta(days=360)), None)
        m1 = next((x["price"] for x in reversed(pts) if dt.date.fromisoformat(x["date"]) <= d - dt.timedelta(days=28)), None)
        return {"g": "Commodities", "n": "Coal, Richards Bay API4", "s": "COAL-RB", "u": "$ per tonne", "d": 2,
                "price": live["price"], "prev": prev, "chg": live["chg"], "open": False, "at": at, "ct": live["ct"],
                "period": f"{live['ct']} contract", "asof": d.isoformat(),
                "m1": (live["price"] / m1 - 1) if m1 else None, "yoy": (live["price"] / yago - 1) if yago else None,
                "spark": (hist[-29:] + [live["price"]]) if hist else [x for x in (prev, live["price"]) if x],
                "src": f"ICE API4 Richards Bay futures, {live['ct']} contract (delayed)"}
    if not pts:
        raise RuntimeError("no Richards Bay coal price set")
    last = pts[-1]
    prev = pts[-2]["price"] if len(pts) > 1 else None
    d = dt.date.fromisoformat(last["date"])
    yago = next((x["price"] for x in reversed(pts) if dt.date.fromisoformat(x["date"]) <= d - dt.timedelta(days=360)), None)
    m1 = next((x["price"] for x in reversed(pts) if dt.date.fromisoformat(x["date"]) <= d - dt.timedelta(days=28)), None)
    return {"g": "Commodities", "n": f"Coal, Richards Bay API4 ({d:%d %b})", "s": "COAL-RB", "u": "$ per tonne", "d": 2,
            "price": float(last["price"]), "prev": prev, "chg": (last["price"] / prev - 1) if prev else None,
            "open": False, "freq": "benchmark", "period": f"{d:%d %b %Y}", "asof": last["date"],
            "m1": (last["price"] / m1 - 1) if m1 else None, "yoy": (last["price"] / yago - 1) if yago else None,
            "at": int(dt.datetime(d.year, d.month, d.day, 17, tzinfo=dt.timezone.utc).timestamp()),
            "spark": [x["price"] for x in pts[-30:]], "src": last.get("src") or doc.get("source") or "API4 Richards Bay"}


def history(session, sym, rng="10y"):
    """Daily closes for the Compare page: {"d": [...dates], "c": [...closes]}."""
    for host in ("query1", "query2"):
        try:
            r = session.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(sym)}",
                            params={"range": rng, "interval": "1d"}, timeout=30)
            if r.status_code != 200:
                continue
            res = ((r.json().get("chart") or {}).get("result") or [None])[0]
            if not res:
                continue
            ts = res.get("timestamp") or []
            cl = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
            off = (res.get("meta") or {}).get("gmtoffset") or 0
            out = {}
            for t, c in zip(ts, cl):
                if c is not None and c > 0:
                    out[dt.datetime.fromtimestamp(t + off, dt.timezone.utc).date().isoformat()] = round(c, 4)
            if len(out) > 20:
                ds = sorted(out)
                cs = [out[d] for d in ds]
                bad = fx_spikes(cs, sym)
                ds, cs = [d for i, d in enumerate(ds) if i not in bad], [c for i, c in enumerate(cs) if i not in bad]
                h = despike(sym, ds, cs)
                h["dropped"] += len(bad)
                return h
        except Exception:
            continue
    return None


SHORT = {"PKR=X": "USD/PKR", "AEDPKR=X": "AED/PKR", "SARPKR=X": "SAR/PKR", "GBPPKR=X": "GBP/PKR", "EURPKR=X": "EUR/PKR",
         "BZ=F": "Brent", "CL=F": "WTI", "NG=F": "Nat gas", "GC=F": "Gold", "SI=F": "Silver", "HG=F": "Copper", "CT=F": "Cotton",
         "ZW=F": "Wheat", "ZL=F": "Soy oil", "^N225": "Nikkei", "^HSI": "Hang Seng", "000001.SS": "Shanghai", "^BSESN": "Sensex",
         "^KS11": "KOSPI", "^TWII": "Taiwan", "^AXJO": "ASX 200", "^STI": "STI", "^JKSE": "Jakarta", "^TASI.SR": "Tadawul",
         "DFMGI.AE": "DFM", "^GSPC": "S&P 500", "^DJI": "Dow", "^IXIC": "Nasdaq", "^VIX": "VIX", "^FTSE": "FTSE 100",
         "^GDAXI": "DAX", "^FCHI": "CAC 40", "DX-Y.NYB": "DXY", "EURUSD=X": "EUR/USD", "CNY=X": "USD/CNY", "INR=X": "USD/INR",
         "^TNX": "US 10Y", "BTC-USD": "Bitcoin", "GOLD-PKR": "Gold/tola", "COAL-RB": "Coal RB"}


def despike(sym, ds, cs):
    """Yahoo's daily files carry occasional bad ticks (a rupee rate at 1% of its value for a day or two). A close
    more than a set distance from the median of the 11 days around it is dropped: 10% for currency rates, 300%
    for the VIX, bond yields and Bitcoin (they really do move that much), 40% for everything else."""
    thr = 0.10 if sym.endswith("=X") else 3.0 if sym in ("^VIX", "^TNX", "BTC-USD") else 0.40
    keep_d, keep_c = [], []
    for i, (d, c) in enumerate(zip(ds, cs)):
        w = sorted(cs[max(0, i - 5): i + 6])
        med = w[len(w) // 2]
        if med and abs(c / med - 1) > thr:
            continue
        keep_d.append(d)
        keep_c.append(c)
    return {"d": keep_d, "c": keep_c, "dropped": len(ds) - len(keep_d)}


def safe_key(sym):
    return re.sub(r"[^A-Za-z0-9]", "_", sym)


def histories():
    """Daily history of every market on the World-markets list (commodities, currencies, world indices),
    plus Richards Bay coal from its price file and gold per tola in rupees. Keyed by a file-safe symbol."""
    s = requests.Session()
    s.headers.update(UA)
    with ThreadPoolExecutor(6) as ex:
        got = list(ex.map(lambda w: (w, history(s, w[2])), WATCH))
    out = {}
    for (grp, label, sym, unit, dec), h in got:
        if h:
            out[safe_key(sym)] = {**h, "s": sym, "n": label, "sh": SHORT.get(sym, label), "g": grp, "u": unit, "dec": dec}
    g, p = out.get(safe_key("GC=F")), out.get(safe_key("PKR=X"))
    if g and p:
        pm = dict(zip(p["d"], p["c"]))
        ds, cs, last = [], [], None
        for d, c in zip(g["d"], g["c"]):
            last = pm.get(d, last)
            if last:
                ds.append(d)
                cs.append(round(c * last / 31.1035 * 11.6638, 0))
        out["GOLD_PKR"] = {"d": ds, "c": cs, "s": "GOLD-PKR", "n": "Gold per tola (international, in rupees)", "sh": "Gold/tola", "g": "Pakistan", "u": "Rs per tola", "dec": 0}
    try:
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", COAL_FILE)
        with open(here, encoding="utf-8") as f:
            pts = sorted(json.load(f).get("history", []), key=lambda x: x["date"])
        if len(pts) > 3:
            out["COAL_RB"] = {"d": [x["date"] for x in pts], "c": [float(x["price"]) for x in pts], "s": "COAL-RB",
                              "n": "Coal, Richards Bay API4", "sh": "Coal RB", "g": "Commodities", "u": "$ per tonne", "dec": 2}
    except Exception:
        pass
    return out


def collect():
    s = requests.Session()
    s.headers.update(UA)
    with ThreadPoolExecutor(6) as ex:
        cn = ex.submit(cnbc_quotes, s)
        got = list(ex.map(lambda w: (w, *quote(s, w[2])), WATCH))
        coal = ex.submit(coal_richards_bay, s)
    try:
        cq = cn.result()
    except Exception:
        cq = {}
    c2of = lambda sym: cq.get(CNBC[sym][:-2] + ".2") if CNBC.get(sym, "").startswith("@") else None
    got = [(w, reconcile(w[2], q, cq.get(CNBC.get(w[2], "")), c2of(w[2])), err if not cq.get(CNBC.get(w[2], "")) else None) for w, q, err in got]
    rows, errors = [], []
    for (grp, label, sym, unit, dec), q, err in got:
        if q is None or q.get("price") is None:
            errors.append(f"{sym}: {err}")
            continue
        if q.get("at") and time.time() - q["at"] > STALE_DAYS * 86400:
            errors.append(f"{sym}: stale (last price {dt.datetime.fromtimestamp(q['at'], dt.timezone.utc):%d %b %Y}) - left out")
            continue
        rows.append({"g": grp, "n": label, "s": sym, "u": unit, "d": dec, **q,
                     "chg": (q["price"] / q["prev"] - 1) if q.get("prev") else None})
    try:
        cr = coal.result()
        at = next((i for i, r in enumerate(rows) if r["g"] == "Commodities"), len(rows))
        rows.insert(at + sum(1 for r in rows if r["g"] == "Commodities"), cr)
    except Exception as e:
        errors.append(f"COAL-RB: {str(e)[:120]}")
    by = {r["s"]: r for r in rows}
    # gold per tola in rupees (international price converted; local bullion rates differ a little)
    if "GC=F" in by and "PKR=X" in by:
        g, p = by["GC=F"], by["PKR=X"]
        tola = lambda gold, pkr: gold * pkr / 31.1035 * 11.6638
        sp = [tola(a, b) for a, b in zip(g["spark"][-min(len(g["spark"]), len(p["spark"])):], p["spark"][-min(len(g["spark"]), len(p["spark"])):])]
        rows.insert(next(i for i, r in enumerate(rows) if r["g"] != "Pakistan") if any(r["g"] != "Pakistan" for r in rows) else len(rows),
                    {"g": "Pakistan", "n": "Gold per tola (international, in rupees)", "s": "GOLD-PKR", "u": "Rs per tola", "d": 0,
                     "price": tola(g["price"], p["price"]), "prev": tola(g["prev"], p["prev"]) if g.get("prev") and p.get("prev") else None,
                     "at": g["at"], "open": g["open"], "spark": [round(x, 0) for x in sp],
                     "chg": (tola(g["price"], p["price"]) / tola(g["prev"], p["prev"]) - 1) if g.get("prev") and p.get("prev") else None})
    return {"generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "rows": rows, "errors": errors}


def main(argv=None):
    argv = argv or sys.argv[1:]
    out = Path(argv[0])
    data = collect()
    out.parent.mkdir(parents=True, exist_ok=True)
    pw = os.environ.get("PORTAL_PASSWORD")
    if pw:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import vault
        out.write_text(vault.seal(data, pw), encoding="utf-8")
    else:
        out.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    print(f"{len(data['rows'])} markets read; {len(data['errors'])} missing{' (sealed)' if pw else ''}")
    for e in data["errors"]:
        print("  missing", e)
    for r in data["rows"]:
        if r["g"] in ("Pakistan", "Commodities"):
            print(f"  {r['n']}: {r['price']} ({(r['chg'] or 0)*100:+.2f}%)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
