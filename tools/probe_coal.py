"""One-off: ICE's public delayed-quote data for API4 Richards Bay coal (product 241); also re-check Yahoo MTF=F."""
import requests, json
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "application/json, text/plain, */*", "Referer": "https://www.ice.com/products/241/API4-Richards-Bay-Coal-Futures/data"})
urls = [
 "https://www.ice.com/marketdata/DelayedMarkets.shtml?getContractsAsJson=&productId=241&hubId=",
 "https://www.ice.com/marketdata/api/productguide/charting/contract-data?productId=241&hubId=",
 "https://www.ice.com/products/241/API4-Richards-Bay-Coal-Futures/data?marketId=&span=1",
 "https://www.ice.com/marketdata/DelayedMarkets.shtml?getHubsAsJson=&productId=241",
 "https://www.ice.com/api/productguide/info/product/241",
]
for u in urls:
    try:
        r = s.get(u, timeout=30); t = r.text
        print("URL", u, r.status_code, len(t), t[:600].replace("\n", " "))
    except Exception as e:
        print("URL", u, "ERR", e)
r = s.get("https://query2.finance.yahoo.com/v8/finance/chart/MTF=F", params={"range": "3mo", "interval": "1d"}, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
res = r.json()["chart"]["result"][0]; cl = [c for c in res["indicators"]["quote"][0].get("close") or [] if c]
print("MTF", res["meta"].get("regularMarketPrice"), res["meta"].get("regularMarketTime"), len(cl), cl[-5:])
