"""One-off check: print the dividend sentences found in the latest report of some companies."""
import json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scraper"))
import kse100_tracker as k
syms = sys.argv[1].split(",")
st = json.loads(Path("data/state.json").read_text())["companies"]
http = k.Http()
for s in syms:
    c = st.get(s) or {}
    url = c.get("review_url") or c.get("latest_result_url")
    print(f"===== {s} {url}")
    if not url:
        continue
    try:
        data = http.get(url, binary=True, timeout=240)
        pages = k.pdf_pages(data, max_pages=200)
    except Exception as e:
        print("  fetch failed", e); continue
    seen = set()
    for i, t in enumerate(pages):
        t = re.sub(r"\s+", " ", t)
        for m in re.finditer(r"[^.]{0,220}\b(dividend|bonus\s+shares?|bonus\s+issue)\b[^.]{0,220}", t, re.I):
            x = m.group(0).strip()
            key = x.lower()[:90]
            if key in seen or len(x) < 30:
                continue
            seen.add(key)
            print(f"  p{i+1}: {x[:400]}")
