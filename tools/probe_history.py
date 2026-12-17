"""One-off: does the public Historical page's form return KSE-100 index history?"""
import sys, re
sys.path.insert(0, "scraper")
import kse100_tracker as k
h = k.Http()
js = h.get(k.BASE + "/static/script.js?v=1.83")
for m in re.finditer(r"historical", js):
    print("JS", js[max(0, m.start()-300):m.start()+400].replace("\n", " "))
    print("----")
for sym in ("KSE100", "OGDC"):
    for data in ({"month": "1", "year": "2015", "symbol": sym}, {"month": "01", "year": "2015", "symbol": sym}):
        r = h.s.post(k.BASE + "/historical", data=data, headers={"X-Requested-With": "XMLHttpRequest", "Referer": k.BASE + "/historical"}, timeout=40)
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, re.S)
        print(sym, data, r.status_code, len(r.text), "rows", len(rows), [re.sub(r"<[^>]+>", " ", x).split() for x in rows[:3]])
