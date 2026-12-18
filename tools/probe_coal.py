"""One-off: ICE public End of Day report page for Richards Bay."""
import requests, re
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"})
for u in ["https://www.ice.com/report/10", "https://www.ice.com/marketdata/reports/10",
          "https://www.ice.com/products/241/API4-Richards-Bay-Coal-Futures/data?marketId=&span=1"]:
    try:
        r = s.get(u, timeout=30); t = r.text
        print("URL", u, r.status_code, len(t))
        for k in ["settle", "Settle", "exchangeCode", "productId", "reportId", "api/", "Richards", "selectedDate", "criteria", ".csv", "download"]:
            for m in list(re.finditer(re.escape(k), t))[:3]:
                print("HIT", k, "|", t[max(0,m.start()-150):m.start()+200].replace("\n"," "))
    except Exception as e:
        print("URL", u, "ERR", e)
