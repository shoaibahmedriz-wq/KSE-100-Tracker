"""One-off: how far back PSX's public data portal keeps daily prices."""
import json, sys, datetime as dt
sys.path.insert(0, "scraper")
import kse100_tracker as k

h = k.Http()
for path in ["/timeseries/eod/OGDC", "/timeseries/eod/KSE100", "/timeseries/int/OGDC"]:
    try:
        t = h.get(k.BASE + path, xhr=True, tries=2, timeout=60)
        j = json.loads(t)
        d = j.get("data") if isinstance(j, dict) else j
        print(path, "rows", len(d), "first", d[-1] if d else None, "last", d[0] if d else None, "keys", list(j)[:5] if isinstance(j, dict) else "")
        if d:
            ts = sorted(r[0] for r in d)
            print("   range", dt.datetime.utcfromtimestamp(ts[0]).date(), "->", dt.datetime.utcfromtimestamp(ts[-1]).date())
    except Exception as e:
        print(path, "ERR", e)
for day in ["1995-01-03", "2000-01-04", "2003-01-02", "2005-01-04", "2007-01-03", "2008-01-02", "2010-01-04",
            "2012-01-03", "2014-01-02", "2016-01-04", "2018-01-02", "2020-01-02", "2022-01-03", "2024-01-02"]:
    try:
        data = h.get(f"{k.BASE}/download/mkt_summary/{day}.Z", binary=True, tries=1, timeout=40)
        rows = k.parse_market_summary(data, {"OGDC", "HUBC", "LUCK", "PSO", "MCB"})
        print(day, "bytes", len(data), "rows", rows)
    except Exception as e:
        print(day, "ERR", e)
