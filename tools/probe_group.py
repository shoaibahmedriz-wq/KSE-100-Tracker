"""One-off: raw vs rejoined profit lines on statement pages."""
import sys, re, io
sys.path.insert(0, "scraper")
import kse100_tracker as k, pdfplumber
http = k.Http()
RX = re.compile(r"before\s+tax|after\s+tax|for\s+the\s+period|^\s*(net\s+)?(sales|revenue|turnover)|gross\s+profit", re.I)
for item in sys.argv[1].split(";"):
    if not item.strip(): continue
    sym, url = item.split()
    data = http.get(url, binary=True, timeout=240)
    pages = k.pdf_pages(data, max_pages=k.MAX_REPORT_PAGES)
    want = [i for i, t in enumerate(pages) if k.HEAD_RE.search(t) and len(k.NUM_RE.findall(t)) > 15][:12]
    print("==", sym, want)
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for i in want:
            t = pdf.pages[i].extract_text(x_tolerance=1.5, y_tolerance=3) or ""
            print(" -- page", i, "split signs", len(k.SPLIT_SIGN_RE.findall(t)), "| pdfium head:", re.sub(r"\s+", " ", pages[i][:90]))
            for a, b in zip(pages[i].splitlines(), []): pass
            for l in t.splitlines():
                if RX.search(l):
                    f = k.fix_split_numbers(l)
                    print("    raw:", l[:150]); 
                    if f != l: print("    fix:", f[:150])
            for l in pages[i].splitlines():
                if RX.search(l): print("    pdfium:", l[:150])
