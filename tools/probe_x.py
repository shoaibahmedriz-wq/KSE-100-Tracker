import re, sys, json, io, requests, collections
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0 (KSE-100 tracker)"})
for u in sys.argv[1].split(","):
    r = s.get(u, timeout=40); t = r.text.replace('\\"', '"')
    print("=" * 80, "\n", u, r.status_code, len(t))
    keys = collections.Counter()
    ex = {}
    for m in re.finditer(r'\{"[a-zA-Z_]+":[^{}]{0,600}\}', t):
        try: o = json.loads(m.group(0))
        except Exception: continue
        k = ",".join(sorted(o)); keys[k] += 1; ex.setdefault(k, m.group(0)[:400])
    for k, n in keys.most_common(25): print(n, k, "|", ex[k])
if len(sys.argv) > 2:
    import pdfplumber
    r = s.get("https://www.sbp.org.pk/assets/document/forex.pdf", timeout=60)
    with pdfplumber.open(io.BytesIO(r.content)) as pdf:
        print("PDFTEXT", "\n".join((p.extract_text() or "") for p in pdf.pages)[:5000])
