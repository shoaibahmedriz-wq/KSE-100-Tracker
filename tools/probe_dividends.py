"""One-off check: read the latest report and annual report of some companies and print the dividends found."""
import json, re, sys, datetime as dt
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scraper"))
import kse100_tracker as k, dividends as dv, site_data as sd
syms = sys.argv[1].split(",")
st = json.loads(Path("data/state.json").read_text())["companies"]
http = k.Http()
for s in syms:
    c = st.get(s) or {}
    docs = [(u, h) for u, h in (c.get("history") or {}).items() if h.get("type") == "report"]
    docs.sort(key=lambda x: x[1].get("date") or "", reverse=True)
    print(f"===== {s}")
    hist = {}
    for u, h in docs[:2]:
        try:
            pages = k.pdf_pages(http.get(u, binary=True, timeout=300), max_pages=k.MAX_REPORT_PAGES)
        except Exception as e:
            print("  fetch failed", e); continue
        ev = dv.dividend_events("\n".join(pages), None)
        hist[u] = dict(h, div_events=ev, div_v=dv.VERSION)
        print(f"  [{h.get('date')}] {(h.get('title') or '')[:70]}")
        for e in ev:
            print(f"     fy{e['fy']} {e['kind'][:3]} n{e['n']} Rs{e['dps']} {e['pct'] or ''}% {'NEW' if e['new'] else ''} :: {e['text'][:120]}")
    c2 = dict(c, history=hist, review_url=docs[0][0] if docs else None)
    fe = {"Jan":1,"Feb":2,"Mar":3,"Apr":4,"May":5,"Jun":6,"Jul":7,"Aug":8,"Sep":9,"Oct":10,"Nov":11,"Dec":12}
    eq = c.get("equity") or {}
    rows = {r["sym"]: r for r in json.loads(Path("docs/data/summary.json").read_text())["companies"]}
    fye = fe.get((rows.get(s) or {}).get("fyEnd"))
    summ = sd.dividend_summary(c2, fye, eq.get("face_value"), None)
    if summ:
        L = summ['latest'] or {}
        print(f"  => FYend {fye} | TTM Rs {summ['ttm']} = {[(e['fy'], e['kind'][:3], e['n'], e['dps']) for e in summ['ttmItems']]} | {summ['cycle']} ({summ['cycleBasis']}: {summ['cycleWhen']}) | latest {L.get('word')} {L.get('kind')} {L.get('n')} Rs {L.get('dps')} | last FY {summ['lastFy']}")
