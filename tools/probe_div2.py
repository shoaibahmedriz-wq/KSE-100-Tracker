import sys, re
sys.path.insert(0, "scraper")
import kse100_tracker as k, dividends
http = k.Http()
for u in sys.argv[1].split(";"):
    data = http.get(u, binary=True, timeout=200)
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data); text = "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    body = re.sub(r"\s+", " ", text)
    print("=====", u, len(body))
    for m in re.finditer(r"dividend", body, re.I):
        print("..", body[max(0, m.start()-220): m.end()+200].replace("\n"," "))
    print("EVENTS", dividends.dividend_events(text))
