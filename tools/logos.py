"""Company logos for the portal: from each company's own latest report first (logo image on the cover),
otherwise from its website. Saved to docs/logos/{SYM}.png|svg with index.json (which file each company has)
and sources.json (where it came from). Only companies without a logo are fetched."""
import concurrent.futures as cf, json, os, sys, time, requests
from pathlib import Path
sys.path.insert(0, "scraper")
import kse100_tracker as k
sys.path.insert(0, "tools")

state = json.load(open(sys.argv[1], encoding="utf-8"))
D = Path("docs/logos"); D.mkdir(parents=True, exist_ok=True)
rd = lambda f: json.loads((D / f).read_text(encoding="utf-8")) if (D / f).exists() else {}
index, sources = rd("index.json"), rd("sources.json")
C = state.get("companies") or {}
names = {u["symbol"]: u.get("name") for u in state.get("universe") or []}
end = time.time() + float(os.environ.get("MINUTES", "50")) * 60
# logos checked by eye and turned down: the same picture is never taken again (any company may still get a right one)
import io
import logo_polish as P
from PIL import Image
rejected = rd("rejected.json") or {"symbols": [], "dhash": []}
BANNED = set(json.loads(os.environ.get("LOGO_REDO", "[]")))   # logos to fetch again
for sym in BANNED:
    for e in ("png", "svg"):
        (D / f"{sym}.{e}").unlink(missing_ok=True)
    index.pop(sym, None); sources.pop(sym, None)
seen = {}
for sym in index:
    try:
        seen[sym] = P.dhash(Image.open(D / f"{sym}.png"))
    except Exception:
        pass
print(f"{len(index)} saved logos")
todo = [s for s in C if s not in index]
print(f"{len(todo)} companies without a logo")

def keep(sym, ext, data, how):
    """Tidy the logo (plain background cut away, margins trimmed, smooth common height) and save it, unless it is a
    picture already turned down or the same picture another company has (a group or portal logo, not this company's)."""
    try:
        im, note = P.polish(P.to_image(data, ext))
    except Exception:
        return False
    if im is None:
        return False
    h = P.dhash(im)
    if any(P.close(h, r) for r in rejected.get("dhash", [])) or any(P.close(h, v) for s2, v in seen.items() if s2 != sym):
        return False
    for e in ("png", "svg"):
        (D / f"{sym}.{e}").unlink(missing_ok=True)
    im.save(D / f"{sym}.png", "PNG")
    index[sym], sources[sym], seen[sym] = "png", how, h
    return True

# 1) the company's own report (PSX), three at a time
def fetch_report(sym):                 # downloads run three at a time; the PDF library reads one at a time
    url = C[sym].get("review_url") or C[sym].get("latest_result_url")
    if not url or time.time() > end:
        return sym, None
    try:
        return sym, k.Http().get(url, binary=True, tries=2, timeout=120)
    except Exception:
        return sym, None
done = 0
with cf.ThreadPoolExecutor(3) as ex:
    for sym, data in ex.map(fetch_report, todo):
        done += 1
        if data:
            try:
                png = k.logo_from_pdf(data, name=names.get(sym) or C[sym].get("name") or "")
            except Exception:
                png = None
            if png:
                keep(sym, "png", png, "report")
        if done % 25 == 0:
            print(f"reports read {done}/{len(todo)}, logos {len(index)}", flush=True)
print(f"from reports: {sum(1 for v in sources.values() if v == 'report')}")

# 2) the company's website, eight at a time
sess_h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
          "Accept": "text/html,application/xhtml+xml,image/avif,image/webp,image/*,*/*;q=0.8"}
def from_site(sym):
    """All possible logos from the company's website (tried in order by the caller)."""
    site = ((C[sym].get("profile") or {}).get("website") or "").strip()
    if not site or time.time() > end:
        return sym, []
    s = requests.Session(); s.headers.update(sess_h)
    try:
        return sym, list(k.fetch_logo_candidates(s, site))
    except Exception:
        return sym, []
rest = [s for s in todo if s not in index]
with cf.ThreadPoolExecutor(8) as ex:
    for sym, cands in ex.map(from_site, rest):
        for ext, data in cands:
            if keep(sym, ext, data, "website"):
                break
(D / "index.json").write_text(json.dumps(index, sort_keys=True), encoding="utf-8")
(D / "sources.json").write_text(json.dumps(sources, sort_keys=True), encoding="utf-8")
print(f"LOGOS {len(index)} in all ({sum(1 for v in sources.values() if v == 'report')} from reports, "
      f"{sum(1 for v in sources.values() if v == 'website')} from websites); {len([s for s in C if s not in index])} still without")
