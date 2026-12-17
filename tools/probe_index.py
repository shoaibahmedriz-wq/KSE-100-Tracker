"""One-off: does PSX's own daily download set include the KSE-100 index level?"""
import sys, re
sys.path.insert(0, "scraper")
import kse100_tracker as k
h = k.Http()
import time
for d in ("2017-05-24", "2024-12-02"):
    try:
        t = "\n".join(k._summary_text(h.get(f"{k.BASE}/download/mkt_summary/{d}.Z", binary=True)))
        print(d, [l for l in t.splitlines() if re.search(r"KSE|INDEX|KMI|ALLSHR", l, re.I)][:8])
    except Exception as e:
        print(d, "ERR", str(e)[-60:])
    time.sleep(3)
for path in ("indices", "index_summary", "indhist", "index", "kse100", "mkt_summary_indices"):
    try:
        b = h.get(f"{k.BASE}/download/{path}/2024-12-02.Z", binary=True, tries=1, timeout=30)
        print(path, "OK", len(b), b[:40])
        print("\n".join(k._summary_text(b))[:1500])
    except Exception as e:
        print(path, "x", str(e)[-30:])
