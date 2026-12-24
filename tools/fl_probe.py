"""Which investify URLs give a single past day's FIPI sector split? Public NCCPL data only."""
import sys, re, requests
sys.path.insert(0, "scraper"); import flows as F
S = requests.Session(); S.headers["User-Agent"] = "Mozilla/5.0 (KSE-100 tracker; daily FIPI/LIPI)"
for u in ["https://www.investify.pk/fipi-lipi/2026-12-15", "https://www.investify.pk/fipi-lipi/2026-12-15/2026-12-15",
          "https://www.investify.pk/fipi-lipi?date=2026-12-15", "https://www.investify.pk/fipi-lipi?from=2026-12-15&to=2026-12-15",
          "https://www.investify.pk/fipi-lipi/daily/2026-12-15", "https://www.investify.pk/fipi-lipi/2026-12"]:
    try:
        r = S.get(u, timeout=40); t = r.text
        res, days = F.read_page(S, u, [("a", "a"), ("b", "b"), ("c", "c"), ("d", "d")])
        tot = {k: (v["fipi"]["usd"], len(v.get("sectors") or [])) for k, v in res.items()}
        print("URL", u, r.status_code, len(t), "blocks", tot, "| dates:", sorted(set(re.findall(r"20\d\d-\d\d-\d\d", t)))[-4:], "| title:", (re.search(r"<title>(.*?)</title>", t) or [None, ""])[1][:90])
    except Exception as e:
        print("URL", u, "ERR", str(e)[:120])
t = S.get("https://www.investify.pk/fipi-lipi", timeout=40).text
print("LINKS", sorted(set(re.findall(r'(/fipi-lipi[A-Za-z0-9\-_/?=&]*)', t)))[:60])
print("APIS", sorted(set(re.findall(r'(https?://[a-z0-9.\-]+/api[^"\'\s]{0,80})', t)))[:20])
