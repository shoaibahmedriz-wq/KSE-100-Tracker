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
            pts = [(t, c) for t, c in zip(ts, closes) if c is not None]
            price = m.get("regularMarketPrice")
            if price is None and pts:
                price = pts[-1][1]
            at = m.get("regularMarketTime")
            # previous close: the last daily close before the latest price's day
            day = dt.datetime.fromtimestamp(at or 0, dt.timezone.utc).date()
            prev = next((c for t, c in reversed(pts) if dt.datetime.fromtimestamp(t, dt.timezone.utc).date() < day), None)
            prev = prev if prev is not None else m.get("previousClose") or m.get("chartPreviousClose")
            per = (m.get("currentTradingPeriod") or {}).get("regular") or {}
            now = time.time()
            is_open = bool(per.get("start") and per.get("end") and per["start"] <= now <= per["end"] and at and now - at < 1800)
            return {"price": price, "prev": prev, "at": at, "open": is_open, "spark": [round(c, 4) for t, c in pts[-22:]],
                    "ccy": m.get("currency")}, None
        except Exception as e:
            last = str(e)[:100]
    return None, last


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


def _coal_richards_bay(session):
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
                return despike(sym, ds, [out[d] for d in ds])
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
        got = list(ex.map(lambda w: (w, *quote(s, w[2])), WATCH))
        coal = ex.submit(coal_richards_bay, s)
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
