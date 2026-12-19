"""One-off: why group (consolidated) figures are missing for some companies."""
import os, sys, re, json
os.environ.setdefault("PORTAL_MODE", "private")
sys.path.insert(0, "scraper")
import kse100_tracker as k
h = k.Http()
docs = {"PTC": "288113", "PSO": "287807", "NBP": "287533", "UBL": "287948", "FATIMA": "287909", "CNERGY": "284880"}
for sym, d in docs.items():
    data = h.get(f"https://dps.psx.com.pk/download/document/{d}.pdf", binary=True, timeout=240)
    pages = k.refine_statement_pages(data, k.pdf_pages(data, max_pages=k.MAX_REPORT_PAGES))
    text = "\n".join(pages)
    print(f"===== {sym} pages={len(pages)} chars={len(text)} cons_word={bool(k.CONS_WORD.search(text))}")
    n = 0
    for m in k.HEAD_RE.finditer(text):
        pre = m.group("pre")
        if re.search(r"other\s+comprehensive|changes\s+in\s+equity|cash\s+flow", pre + m.group(0), re.I):
            continue
        basis = "U" if k.UNCONS_WORD.search(pre) else "C" if k.CONS_WORD.search(pre) else "U?"
        nxt = k.ANY_STMT_RE.search(text, m.end() + 1)
        end = min(m.start() + 7000, nxt.start() if nxt else len(text))
        chunk = text[m.start():end]
        if len(chunk) < 400:
            continue
        stm, lay = k.parse_statement(chunk, k.detect_unit_factor(chunk[:1500]), "cum_only")
        n += 1
        print(f"--- match {n} basis={basis} pre={pre[-80:]!r} layout={lay} items={sorted(stm)}")
        print("    PAT", stm.get("PAT"), "REV", stm.get("Revenue"))
        if n <= 6:
            print(chunk[:1700].replace("\n", " ⏎ "))
        if n >= 8:
            break
