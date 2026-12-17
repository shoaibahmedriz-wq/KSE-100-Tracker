"""One-off: dominant colours of a logo image (prints hex codes)."""
import io, sys, collections, requests
from PIL import Image
for url in sys.argv[1:]:
    r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    print(url, r.status_code, r.headers.get("content-type"), len(r.content))
    im = Image.open(io.BytesIO(r.content)).convert("RGBA")
    print("size", im.size)
    px = [p for p in im.getdata() if p[3] > 200]
    q = collections.Counter(((r // 8) * 8, (g // 8) * 8, (b // 8) * 8) for r, g, b, a in px)
    tot = sum(q.values())
    for (r_, g, b), n in q.most_common(12):
        print(f"  #{r_:02x}{g:02x}{b:02x}  {n / tot * 100:5.1f}%")
