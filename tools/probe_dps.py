"""One-off: structure of dps pages needed for all shares / all indices / company sections."""
import re, requests, json
from bs4 import BeautifulSoup
B = "https://dps.psx.com.pk"
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"})
def get(u):
    r = s.get(B + u, timeout=40); print("GET", u, r.status_code, len(r.text), r.headers.get("content-type")); return r
r = get("/indices"); soup = BeautifulSoup(r.text, "lxml")
links = sorted(set(a["href"] for a in soup.find_all("a", href=re.compile(r"^/indices/[A-Z0-9]+"))))
print("INDEX LINKS", links)
for t in soup.find_all("table"):
    print("IDX TABLE HEAD", [th.get_text(" ", strip=True) for th in t.find_all("th")][:12])
    for tr in t.find_all("tr")[1:40]: print("  ", [td.get_text(" ", strip=True) for td in tr.find_all("td")][:8])
for u in ["/indices/KSE30", "/indices/KMI30", "/indices/ALLSHR"]:
    r = get(u); sp = BeautifulSoup(r.text, "lxml"); syms = set(re.findall(r"/company/([A-Z0-9\-]+)", r.text)); print("  members", len(syms), sorted(syms)[:8])
    th = sp.find("thead"); print("  head", [x.get_text(" ", strip=True) for x in th.find_all("th")] if th else None)
r = get("/market-watch"); sp = BeautifulSoup(r.text, "lxml")
th = sp.find("thead"); print("MW head", [x.get_text(" ", strip=True) for x in th.find_all("th")] if th else None)
trs = sp.find_all("tr"); print("MW rows", len(trs)); 
for tr in trs[1:4]: print("  ", [td.get_text(" ", strip=True) for td in tr.find_all("td")], tr.attrs)
r = get("/symbols")
try:
    j = r.json(); print("SYMBOLS", len(j), j[:3]); print("  fields", set(k for x in j for k in x)); print("  debt/etf flags", sum(1 for x in j if x.get("isDebt")), sum(1 for x in j if x.get("isETF")))
except Exception as e: print("symbols not json", r.text[:200])
r = get("/company/OGDC"); sp = BeautifulSoup(r.text, "lxml")
print("SECTION IDS", [x.get("id") for x in sp.find_all(id=True)][:80])
for sel in ["#payouts", "#profile", "#equity", "#announcementsTab", "#financialTab", ".quote__details", ".stats"]:
    el = sp.select_one(sel)
    print("SEL", sel, bool(el), (el.get_text(" | ", strip=True)[:900] if el else ""))
for item in sp.select(".stats_item")[:40]: print("  STAT", item.get_text(" ", strip=True)[:120])
pp = sp.select_one("#profile")
if pp:
    for it in pp.select(".profile__item")[:12]: print("  PROF", it.get_text(" | ", strip=True)[:300])
for tab in sp.select(".tabs__list__item, [data-name]")[:40]: print("  TAB", tab.get("data-name"), tab.get_text(" ", strip=True)[:60])
for u in ["/timeseries/int/OGDC", "/company/reports/OGDC"]:
    pass
