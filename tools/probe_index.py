"""One-off: find a source of official daily KSE-100 closes."""
import sys, datetime as dt, requests
sys.path.insert(0, "scraper")
import markets as m
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0"})
for sym in ["^KSE", "^KSE100", "KSE100.KA", "^KSE-100", "KSE.KA", "^KSE100.KA"]:
    for host in ("query1", "query2"):
        try:
            r = s.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(sym)}",
                      params={"range": "max", "interval": "1d"}, timeout=30)
            j = r.json()["chart"]
            res = (j.get("result") or [None])[0]
            if not res:
                print(sym, host, r.status_code, j.get("error")); continue
            ts, cl = res.get("timestamp") or [], res["indicators"]["quote"][0].get("close") or []
            pts = [(dt.datetime.utcfromtimestamp(t).date(), c) for t, c in zip(ts, cl) if c]
            print(sym, host, "points", len(pts), "first", pts[:2], "last", pts[-3:], "max", max(pts, key=lambda p: p[1]) if pts else None)
            yrs = {}
            for d, c in pts: yrs[d.year] = c
            print("   year-end:", {y: round(c) for y, c in yrs.items()})
            break
        except Exception as e:
            print(sym, host, "ERR", e)
for url in ["https://stooq.com/q/d/l/?s=^kse&i=d", "https://stooq.com/q/d/l/?s=kse100&i=d"]:
    try:
        r = s.get(url, timeout=30); print(url, r.status_code, r.text[:200].replace("\n", " | "), "lines", r.text.count("\n"))
    except Exception as e:
        print(url, "ERR", e)
