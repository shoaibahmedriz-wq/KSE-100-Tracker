"""Print the text of a few public PSX notices (public documents)."""
import sys, re
sys.path.insert(0, "scraper")
import kse100_tracker as K
http = K.Http() if hasattr(K, "Http") else None
U = ["https://dps.psx.com.pk/download/document/290706.pdf"]
U0 = ["https://dps.psx.com.pk/download/document/290481.pdf", "https://dps.psx.com.pk/download/document/290706.pdf",
     "https://dps.psx.com.pk/download/document/291121.pdf", "https://dps.psx.com.pk/download/document/291004.pdf",
     "https://dps.psx.com.pk/download/document/289290.pdf"]
for u in U:
    try:
        data = http.get(u, binary=True, timeout=90)
        t = K.pdf_text(data, 4)
        if len(re.sub(r"\W", "", t)) < 80: t = K.ocr_text(data, 4)
        t = re.sub(r"\s+", " ", t)
        print("=====", u, len(t))
        for m in re.finditer(r"bonus|notes?\s*:|statement (?:of material|under section)", t, re.I): print("  @", m.start(), t[max(0,m.start()-250):m.start()+200])
    except Exception as e:
        print("=====", u, "ERR", e)
