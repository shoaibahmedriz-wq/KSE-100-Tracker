"""One-off: ICE public delayed data for Richards Bay (market-data product 519)."""
import requests, re, json
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36", "Accept": "application/json, text/plain, */*", "Referer": "https://www.ice.com/products/241/API4-Richards-Bay-Coal-Futures/data"})
for u in ["https://www.ice.com/marketdata/api/productguide/charting/contract-data?productId=519&hubId=",
          "https://www.ice.com/marketdata/api/productguide/charting/contract-data?productId=519",
          "https://www.ice.com/marketdata/api/productguide/charting/hub-data?productId=519",
          "https://www.ice.com/api/sites/ice/proxy/marketdata/api/productguide/charting/contract-data?productId=519&hubId="]:
    try:
        r = s.get(u, timeout=30); print("URL", u, r.status_code, r.text[:700].replace("\n"," "))
        if r.ok and r.text.strip().startswith("["):
            d = r.json()
            if d and isinstance(d, list):
                hub = d[0].get("hubId") or d[0].get("hub_id"); mid = d[0].get("marketId")
                print("FIRST", json.dumps(d[0])[:400])
                if mid:
                    for u2 in [f"https://www.ice.com/marketdata/api/productguide/charting/data/historical?marketId={mid}&historicalSpan=1",
                               f"https://www.ice.com/marketdata/api/productguide/charting/data/current-day?marketId={mid}"]:
                        r2 = s.get(u2, timeout=30); print("URL2", u2, r2.status_code, r2.text[:500])
    except Exception as e:
        print("URL", u, "ERR", e)
