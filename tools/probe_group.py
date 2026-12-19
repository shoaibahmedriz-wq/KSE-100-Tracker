"""One-off: re-read reports with the improved statement reader and show company-only and group figures."""
import os, sys, json
os.environ.setdefault("PORTAL_MODE", "private")
sys.path.insert(0, "scraper")
import kse100_tracker as k
h = k.Http()
ids = json.loads(sys.argv[1])
for sym, d in ids.items():
    try:
        data = h.get(f"https://dps.psx.com.pk/download/document/{d}.pdf", binary=True, timeout=240)
        pages = k.refine_statement_pages(data, k.pdf_pages(data, max_pages=k.MAX_REPORT_PAGES))
        p = k.parse_financial_text("\n".join(pages))
        st = p.get("statements") or {}
        row = {b: {x: (st.get(b) or {}).get(x) for x in ("Revenue", "PAT", "EPS")} for b in ("Unconsolidated", "Consolidated")}
        print("RES", sym, p.get("period_kind"), p.get("period_end"), json.dumps(row))
    except Exception as e:
        print("RES", sym, "ERROR", e)
