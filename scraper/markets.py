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
    ("Commodities", "Coal (Rotterdam)", "MTF=F", "$ per tonne", 2),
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


def collect():
    s = requests.Session()
    s.headers.update(UA)
    with ThreadPoolExecutor(6) as ex:
        got = list(ex.map(lambda w: (w, *quote(s, w[2])), WATCH))
    rows, errors = [], []
    for (grp, label, sym, unit, dec), q, err in got:
        if q is None or q.get("price") is None:
            errors.append(f"{sym}: {err}")
            continue
        rows.append({"g": grp, "n": label, "s": sym, "u": unit, "d": dec, **q,
                     "chg": (q["price"] / q["prev"] - 1) if q.get("prev") else None})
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
    for r in data["rows"][:6]:
        print(f"  {r['n']}: {r['price']} ({(r['chg'] or 0)*100:+.2f}%)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
