import sys, re, json
sys.path.insert(0, "scraper")
import kse100_tracker as k, dividends
http = k.Http()
for u in sys.argv[1].split(";"):
    data = http.get(u, binary=True, timeout=200)
    pages = k.pdf_pages(data, max_pages=k.MAX_REPORT_PAGES)
    body = re.sub(r"\s+", " ", "\n".join(pages))
    print("=====", u, len(body))
    for m in re.finditer(r"dividend", body, re.I):
        print("CTX", body[max(0, m.start()-160): m.end()+160])
