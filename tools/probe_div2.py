import sys, re, json
sys.path.insert(0, "scraper")
import kse100_tracker as k, dividends
http = k.Http()
for u in sys.argv[1].split(";"):
    data = http.get(u, binary=True, timeout=200)
    pages = k.pdf_pages(data, max_pages=k.MAX_REPORT_PAGES)
    text = "\n".join(pages)
    for m in re.finditer(r"Transactions with owners", text):
        w = text[m.start()-300: m.start()+1500]
        print("WIN", json.dumps(w))
        print("EV", [(e["fy"],e["kind"],e["n"],e["dps"]) for e in dividends.dividend_events(w)])
    print("ALL", [(e["fy"],e["kind"],e["n"],e["dps"]) for e in dividends.dividend_events(text)])
