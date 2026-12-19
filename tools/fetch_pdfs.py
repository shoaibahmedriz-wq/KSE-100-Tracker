"""One-off: download listed report PDFs into pdfs/ (for building the statement reader)."""
import sys, os, sys
sys.path.insert(0, "scraper")
import kse100_tracker as k
os.makedirs("pdfs", exist_ok=True)
http = k.Http() if hasattr(k, "Http") else None
for item in sys.argv[1].split(";"):
    if not item.strip(): continue
    sym, url = item.split()
    try:
        data = http.get(url, binary=True, timeout=240)
        open(f"pdfs/{sym}.pdf", "wb").write(data); print(sym, len(data))
    except Exception as e:
        print(sym, "fail", e)
