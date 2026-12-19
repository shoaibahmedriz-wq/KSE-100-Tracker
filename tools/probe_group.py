"""One-off: show the group profit-or-loss pages of listed reports, as the reader sees them."""
import sys, re
sys.path.insert(0, "scraper")
import kse100_tracker as k
http = k.Http()
for item in sys.argv[1].split(";"):
    if not item.strip(): continue
    sym, url = item.split()
    print("\n" + "=" * 30, sym, url)
    try:
        data = http.get(url, binary=True, timeout=240)
        pages = k.pdf_pages(data, max_pages=k.MAX_REPORT_PAGES)
        pages = k.refine_statement_pages(data, pages)
        text = "\n".join(pages)
        print("pages", len(pages), "chars", len(text), "unit", k.detect_unit_factor(text))
        p = k.parse_financial_text(text)
        for b, s in p["statements"].items():
            print(" ", b, p["layouts"].get(b), {n: (v.get("cur_q"), v.get("cur_cum")) for n, v in s.items() if n in ("Revenue", "PBT", "PAT", "EPS")})
        shown = 0
        for m in k.HEAD_RE.finditer(text):
            pre = text[max(0, m.start() - 250): m.start()]
            if not re.search(r"consolidated", pre + m.group(0), re.I) or re.search(r"un-?\s?consolidated", (pre[-120:] + m.group(0)), re.I):
                continue
            chunk = text[m.start(): m.start() + 4000].splitlines()
            if sum(1 for l in chunk if len(k.line_numbers(l)) >= 2) < 6:
                continue
            print("  --- pre:", re.sub(r"\s+", " ", pre[-160:]))
            for l in chunk[:45]:
                if l.strip(): print("  |", l[:170])
            shown += 1
            if shown >= 1: break
    except Exception as e:
        print("fail", repr(e)[:200])
