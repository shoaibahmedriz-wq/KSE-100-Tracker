"""One-off: compare old and new statement reader on the same reports."""
import os, sys, json, subprocess, importlib.util
os.environ.setdefault("PORTAL_MODE", "private")
sys.path.insert(0, "scraper")
import kse100_tracker as k
old_src = subprocess.run(["git", "show", "origin/main:scraper/kse100_tracker.py"], capture_output=True, text=True).stdout
open("/tmp/k_old.py", "w").write(old_src)
spec = importlib.util.spec_from_file_location("k_old", "/tmp/k_old.py"); ko = importlib.util.module_from_spec(spec); spec.loader.exec_module(ko)
h = k.Http()
ids = json.loads(sys.argv[1])
def brief(p):
    st = p.get("statements") or {}
    return {b[0]: {x: [(st.get(b) or {}).get(x, {}).get(c) for c in ("cur_q", "cur_cum")] for x in ("Revenue", "PAT")} for b in ("Unconsolidated", "Consolidated") if st.get(b)}
for sym, d in ids.items():
    try:
        data = h.get(f"https://dps.psx.com.pk/download/document/{d}.pdf", binary=True, timeout=240)
        a = k.parse_report_pdf(data); b = ko.parse_report_pdf(data)
        print("NEW", sym, a.get("period_kind"), json.dumps(brief(a)))
        print("OLD", sym, b.get("period_kind"), json.dumps(brief(b)))
    except Exception as e:
        print("NEW", sym, "ERROR", e)
