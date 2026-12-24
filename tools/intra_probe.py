"""Times only: which minutes today's intraday series has, and what PSX's own intraday index series offers."""
import os, sys, json, datetime as dt, requests
sys.path.insert(0, "scraper"); import vault
S = requests.Session(); S.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0"
def ranges(ts):
    out=[]; prev=None; start=None
    for t in ts:
        m=int(t[:2])*60+int(t[3:5])
        if prev is not None and m-prev<=1: prev=m; continue
        if start is not None: out.append(f"{start//60:02d}:{start%60:02d}-{prev//60:02d}:{prev%60:02d}")
        start=prev=m
    if start is not None: out.append(f"{start//60:02d}:{start%60:02d}-{prev//60:02d}:{prev%60:02d}")
    return out
pw=os.environ["PORTAL_PASSWORD"]
import time
for k in range(8):
    L=vault.open_sealed(S.get("https://raw.githubusercontent.com/shoaibahmedriz-wq/PSX-Tracker/live/live.enc?x=%d"%time.time(), timeout=30).text,pw)
    if L.get("intraday"): break
    time.sleep(20)
I=L.get("intraday") or {}
print("live at", L.get("at"), "intraday date", I.get("date"), "points", len(I.get("t") or []), "idx non-null", sum(v is not None for v in I.get("idx") or []))
print("covered live:", ranges(I.get("t") or []))
try:
    D=vault.open_sealed(S.get("https://raw.githubusercontent.com/shoaibahmedriz-wq/PSX-Tracker/store/docs/data/charts/_intraday.enc",timeout=30).text,pw)
    for d,x in sorted(D.items()): print("store", d, len(x.get("t") or []), "covered:", ranges(x.get("t") or []))
except Exception as e: print("store ERR", e)
for u in ["https://dps.psx.com.pk/timeseries/int/KSE100","https://dps.psx.com.pk/timeseries/int/LUCK"]:
    try:
        j=S.get(u,timeout=30).json(); d=j.get("data") or []
        ts=sorted(x[0] for x in d)
        f=lambda s: dt.datetime.fromtimestamp(s, dt.timezone(dt.timedelta(hours=5))).strftime("%H:%M:%S")
        print(u, "status", j.get("status"), "points", len(d), "from", f(ts[0]) if ts else "-", "to", f(ts[-1]) if ts else "-", "sample fields", len(d[0]) if d else 0)
        mins=sorted({f(x)[:5] for x in ts}); print("  minutes covered:", ranges(mins)[:12])
    except Exception as e: print(u, "ERR", str(e)[:100])
