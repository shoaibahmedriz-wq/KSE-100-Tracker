import sys, json
sys.path.insert(0, "scraper")
import kse100_tracker as k
http = k.Http()
for code in sys.argv[1].split(";"):
    for url in (f"{k.BASE}/timeseries/eod/{code}", f"{k.BASE}/timeseries/int/{code}"):
        try:
            t = http.get(url, timeout=60)
            j = json.loads(t)
            data = j.get("data") if isinstance(j, dict) else j
            print("OK", url, type(j).__name__, (list(j.keys()) if isinstance(j, dict) else ""), "rows", len(data or []),
                  "first", (data or [None])[-1] and str((data or [])[-1])[:60], "last", data and str(data[0])[:60])
        except Exception as e:
            print("FAIL", url, str(e)[:120])
