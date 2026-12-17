"""One-off: old closing-file format, and how PSX records a bonus issue (MARI, late 2024)."""
import sys, io, gzip, zipfile, datetime as dt
sys.path.insert(0, "scraper")
import kse100_tracker as k
h = k.Http()
def text(b):
    if b[:2] == b"\x1f\x8b":
        return gzip.decompress(b).decode("latin-1")
    with zipfile.ZipFile(io.BytesIO(b)) as z:
        return z.read(z.namelist()[0]).decode("latin-1")
for d in ["2014-01-06", "2017-04-03", "2024-01-02"]:
    t = text(h.get(f"{k.BASE}/download/mkt_summary/{d}.Z", binary=True))
    ls = t.splitlines()
    print("==", d, len(ls), "lines"); [print("  ", l) for l in ls[:4]]
    [print("  ", l) for l in ls if "|OGDC|" in l or "|MARI|" in l or "|LUCK|" in l]
d = dt.date(2024, 9, 1)
while d <= dt.date(2024, 11, 30):
    if d.weekday() < 5:
        try:
            t = text(h.get(f"{k.BASE}/download/mkt_summary/{d}.Z", binary=True, tries=1))
            print(d, [l for l in t.splitlines() if "|MARI|" in l])
        except Exception as e:
            print(d, "x")
    d += dt.timedelta(days=1)
