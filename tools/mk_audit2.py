"""Second source for the World markets audit: CNBC quotes. Prints % differences and times only."""
import json, os, sys, time, datetime as dt, requests
sys.path.insert(0, "scraper"); import vault
S = requests.Session(); S.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0"
D = vault.open_sealed(S.get("https://raw.githubusercontent.com/shoaibahmedriz-wq/KSE-100-Tracker/news/markets.enc", timeout=30).text, os.environ["PORTAL_PASSWORD"])
CN = {"PKR=X":"PKR=","AEDPKR=X":"AEDPKR=","SARPKR=X":"SARPKR=","GBPPKR=X":"GBPPKR=","EURPKR=X":"EURPKR=","BZ=F":"@LCO.1","CL=F":"@CL.1","NG=F":"@NG.1",
 "GC=F":"@GC.1","SI=F":"@SI.1","HG=F":"@HG.1","CT=F":"@CT.1","ZW=F":"@W.1","ZL=F":"@BO.1","^N225":".N225","^HSI":".HSI","000001.SS":".SSEC","^BSESN":".BSESN",
 "^KS11":".KS11","^TWII":".TWII","^AXJO":".AXJO","^STI":".STI","^JKSE":".JKSE","^TASI.SR":".TASI","DFMGI.AE":".DFMGI","^GSPC":".SPX","^DJI":".DJI","^IXIC":".IXIC",
 "^VIX":".VIX","^FTSE":".FTSE","^GDAXI":".GDAXI","^FCHI":".FCHI","DX-Y.NYB":".DXY","EURUSD=X":"EUR=","CNY=X":"CNY=","INR=X":"INR=","^TNX":"US10Y","BTC-USD":"BTC.CM="}
q = {}
syms = list(CN.values())
for i in range(0, len(syms), 12):
    try:
        r = S.get("https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol", params={"symbols": "|".join(syms[i:i+12]), "requestMethod": "itv", "noform": "1", "partnerId": "2", "fund": "1", "exthrs": "1", "output": "json"}, timeout=30).json()
        for x in r["FormattedQuoteResult"]["FormattedQuote"]: q[x.get("symbol")] = x
    except Exception as e: print("cnbc error", str(e)[:120])
num = lambda v: float(str(v).replace(",", "").replace("%", "").replace("+", "")) if v not in (None, "", "UNCH") else None
print(f"{'symbol':11} {'ours chg%':>9} {'cnbc chg%':>9} {'price diff%':>11} {'prevclose diff%':>15}  cnbc time")
for r in D["rows"]:
    c = q.get(CN.get(r["s"], "")); 
    if not c: print(f"{r['s']:11} {(r.get('chg') or 0)*100:+9.2f}   (no second source)"); continue
    try:
        last, pc = num(c.get("last")), num(c.get("previous_day_closing"))
        if r["s"] == "^TNX": last, pc = (last, pc)  # both in %
        dp = (r["price"]/last-1)*100 if last else None; dpc = (r["prev"]/pc-1)*100 if pc and r.get("prev") else None
        print(f"{r['s']:11} {(r.get('chg') or 0)*100:+9.2f} {num(c.get('change_pct')) or 0:+9.2f} {dp:+11.2f} {('%+15.2f'%dpc) if dpc is not None else '              –'}  {c.get('last_time','')[:16]}")
    except Exception as e: print(r["s"], "err", str(e)[:80])
# Yahoo detail for suspicious ones
for sym in ["PKR=X", "EURPKR=X", "BZ=F", "^GSPC", "^DJI", "^TWII"]:
    try:
        res = S.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(sym)}", params={"range": "1mo", "interval": "1d"}, timeout=20).json()["chart"]["result"][0]
        m = res["meta"]; ts = res["timestamp"]; cl = res["indicators"]["quote"][0]["close"]
        last = m["regularMarketPrice"]
        days = [f"{dt.datetime.utcfromtimestamp(t):%d%b}:{(c/last-1)*100:+.1f}" for t, c in zip(ts[-7:], cl[-7:]) if c]
        print(sym, "marketTime", dt.datetime.utcfromtimestamp(m["regularMarketTime"]).strftime("%d %b %H:%M"), "prevClose vs now", f"{(m.get('chartPreviousClose') or 0)/last*100-100:+.2f}%", "last 7 daily closes vs now:", " ".join(days))
    except Exception as e: print(sym, "yahoo err", str(e)[:80])
