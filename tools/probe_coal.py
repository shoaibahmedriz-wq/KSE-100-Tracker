"""One-off: World Bank Pink Sheet monthly data - Coal, South African (FOB Richards Bay)."""
import requests, io
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0"})
for u in ["https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/CMO-Historical-Data-Monthly.xlsx",
          "https://thedocs.worldbank.org/en/doc/18675f1d1639c7a34d463f59263ba0a2-0050012025/related/CMO-Historical-Data-Monthly.xlsx",
          "https://www.worldbank.org/en/research/commodity-markets"]:
    try:
        r = s.get(u, timeout=60); print("URL", u, r.status_code, len(r.content), r.headers.get("content-type"))
        if u.endswith(".xlsx") and r.ok:
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(r.content), read_only=True, data_only=True)
            ws = wb["Monthly Prices"]; rows = list(ws.iter_rows(values_only=True))
            hdr = next(i for i, rr in enumerate(rows) if rr and any(isinstance(c, str) and "Coal" in c for c in rr))
            cols = rows[hdr]; ci = next(i for i, c in enumerate(cols) if isinstance(c, str) and "South Afric" in c)
            data = [(rr[0], rr[ci]) for rr in rows[hdr+1:] if rr and rr[0] and rr[ci] not in (None, "..", "…")]
            print("COL", cols[ci], "| last rows", data[-6:])
            print("UPDATED", [rr for rr in rows[:hdr] if rr and any(c for c in rr)][:4])
        if u.endswith("commodity-markets") and r.ok:
            import re
            print("LINKS", sorted(set(re.findall(r'https?://thedocs\.worldbank\.org[^"\']+?(?:Monthly|Pink-Sheet)[^"\']*', r.text)))[:6])
    except Exception as e:
        print("URL", u, "ERR", e)
