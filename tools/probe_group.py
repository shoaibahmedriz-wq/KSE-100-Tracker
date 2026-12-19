"""One-off: run the report reader on listed reports and show both statements' key figures."""
import sys, re, time
sys.path.insert(0, "scraper")
import kse100_tracker as k
http = k.Http()
for item in sys.argv[1].split(";"):
    if not item.strip(): continue
    sym, url = item.split()
    t0 = time.time()
    try:
        data = http.get(url, binary=True, timeout=240)
        p = k.parse_report_pdf(data)
        print("==", sym, p.get("status"), p.get("source"), f"{time.time()-t0:.0f}s")
        for b, s in (p.get("statements") or {}).items():
            print("   ", b[:5], (p.get("layouts") or {}).get(b), {n: tuple(None if x is None else round(x, 3) for x in (v.get("cur_q"), v.get("cur_cum"))) for n, v in s.items() if n in ("Revenue", "PBT", "PAT", "EPS")})
    except Exception as e:
        print("==", sym, "fail", repr(e)[:200])
