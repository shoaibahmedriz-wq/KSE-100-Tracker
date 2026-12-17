"""One-off: how far back PSX's daily closing files go and what format the older ones use."""
import sys, datetime as dt
sys.path.insert(0, "scraper")
import kse100_tracker as k

h = k.Http()
def bday(y, m):
    d = dt.date(y, m, 3)
    while d.weekday() >= 4: d += dt.timedelta(days=1)
    return d
res = {}
for y in range(2008, 2021):
    for m in (1, 4, 7, 10):
        d = bday(y, m)
        try:
            b = h.get(f"{k.BASE}/download/mkt_summary/{d}.Z", binary=True, tries=1, timeout=40)
            res[d] = b
            print(d, len(b), b[:12].hex(), repr(b[:60]))
        except Exception as e:
            print(d, "ERR", str(e)[-20:])
# full look at one old file
old = [d for d, b in res.items() if not b.startswith(b"PK")]
if old:
    b = res[old[-1]]
    print("OLD SAMPLE", old[-1])
    try:
        import unlzw3
        t = unlzw3.unlzw(b).decode("latin-1")
        print("LZW OK"); print(t[:1500])
    except Exception as e:
        print("lzw fail", e); print(b[:1500])
