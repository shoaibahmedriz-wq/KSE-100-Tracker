"""Brent check: our published figure vs CNBC front/second month and Yahoo. Our figure is shown only as % difference."""
import os, sys, json, datetime as dt, requests
sys.path.insert(0, "scraper"); import vault
S = requests.Session(); S.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0"
D = vault.open_sealed(S.get("https://raw.githubusercontent.com/shoaibahmedriz-wq/KSE-100-Tracker/news/markets.enc", timeout=30).text, os.environ["PORTAL_PASSWORD"])
ours = next((r for r in D["rows"] if r["s"] == "BZ=F"), None)
print("published at", D.get("at") or D.get("t"), "| our src:", ours and ours.get("src"), "| at:", ours and dt.datetime.utcfromtimestamp(ours.get("at") or 0).strftime("%d %b %H:%M UTC"))
r = S.get("https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol", params={"symbols": "@LCO.1|@LCO.2|@LCO.3|@CL.1", "requestMethod": "itv", "noform": "1", "partnerId": "2", "fund": "1", "exthrs": "1", "output": "json"}, timeout=30).json()
num = lambda v: float(str(v).replace(",", "").replace("+", "").replace("%", ""))
for x in r["FormattedQuoteResult"]["FormattedQuote"]:
    last = num(x["last"])
    print(f'{x["symbol"]:7} {x.get("name","")[:40]:40} last {last} prev {x.get("previous_day_closing")} time {x.get("last_time")} status {x.get("curmktstatus")} expiry {x.get("ExpirationDate") or x.get("expiration") or ""}',
          f'| ours vs this {(ours["price"]/last-1)*100:+.2f}%' if ours else "")
for sym in ["BZ=F", "BZG27.NYM", "BZH27.NYM"]:
    try:
        m = S.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}", params={"range": "5d", "interval": "1d"}, timeout=20).json()["chart"]["result"][0]["meta"]
        print("Yahoo", sym, m.get("regularMarketPrice"), m.get("shortName") or m.get("symbol"), dt.datetime.utcfromtimestamp(m["regularMarketTime"]).strftime("%d %b %H:%M"))
    except Exception as e: print("Yahoo", sym, "err", str(e)[:60])
