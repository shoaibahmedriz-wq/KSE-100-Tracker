import requests, io, re
s=requests.Session(); s.headers.update({"User-Agent":"Mozilla/5.0 (KSE-100 tracker; economic data)"})
for u in ["https://www.sbp.org.pk/Ecodata/forex.pdf","https://www.sbp.org.pk/ecodata/Forex.pdf","https://www.sbp.org.pk/Ecodata/Forex.pdf","https://www.sbp.org.pk/assets/document/Forex.pdf"]:
    r=s.get(u,timeout=60,allow_redirects=True); print(u, r.status_code, r.headers.get("content-type"), len(r.content), r.url)
    if r.content[:4]==b"%PDF":
        import pdfplumber
        with pdfplumber.open(io.BytesIO(r.content)) as pdf: t="\n".join(p.extract_text() or "" for p in pdf.pages)
        i=t.find("WEEK"); print(t[i:i+700] if i>=0 else t[-700:])
