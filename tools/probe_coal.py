"""One-off: find a Richards Bay (API4) coal price on Yahoo Finance."""
import requests, datetime as dt
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0"})
for q in ["richards bay coal", "API4 coal", "coal futures", "richards bay"]:
    try:
        r = s.get("https://query2.finance.yahoo.com/v1/finance/search", params={"q": q, "quotesCount": 15, "newsCount": 0}, timeout=30)
        print("SEARCH", q, [(x.get("symbol"), x.get("shortname") or x.get("longname"), x.get("exchange")) for x in r.json().get("quotes", [])])
    except Exception as e:
        print("SEARCH", q, "ERR", e)
for sym in ["AFR=F", "MRB=F", "MRS=F", "MFF=F", "MTF=F", "NCF=F", "QL=F", "RBC=F", "ATW=F", "MQP=F"]:
    try:
        r = s.get(f"https://query2.finance.yahoo.com/v8/finance/chart/{sym}", params={"range": "1mo", "interval": "1d"}, timeout=30)
        res = (r.json()["chart"].get("result") or [None])[0]
        if not res: print(sym, "none"); continue
        m = res["meta"]; cl = [c for c in res["indicators"]["quote"][0].get("close") or [] if c]
        print(sym, m.get("longName") or m.get("shortName"), m.get("exchangeName"), "price", m.get("regularMarketPrice"), "pts", len(cl), cl[-3:])
    except Exception as e:
        print(sym, "ERR", e)
