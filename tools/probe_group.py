"""One-off: statement reader (v3) against PSX's quarterly figures."""
import os, sys, json
os.environ.setdefault("PORTAL_MODE", "private")
sys.path.insert(0, "scraper")
import kse100_tracker as k
h = k.Http()
for sym, (d, psx_pat, psx_rev) in json.loads(sys.argv[1]).items():
    try:
        p = k.parse_report_pdf(h.get(f"https://dps.psx.com.pk/download/document/{d}.pdf", binary=True, timeout=240))
        st = p.get("statements") or {}
        g = lambda b, x: (st.get(b) or {}).get(x, {}).get("cur_q")
        print("RES", sym, "| PSX rev", psx_rev, "pat", psx_pat, "| company rev", g("Unconsolidated", "Revenue"), "pat", g("Unconsolidated", "PAT"),
              "| group rev", g("Consolidated", "Revenue"), "pat", g("Consolidated", "PAT"))
    except Exception as e:
        print("RES", sym, "ERROR", e)
