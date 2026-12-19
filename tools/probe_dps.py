import re, requests
from bs4 import BeautifulSoup
B = "https://dps.psx.com.pk"
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"})
r = s.get(B + "/company/OGDC", timeout=40); t = r.text
for m in re.finditer(r"payout", t, re.I):
    print("PAY", t[max(0, m.start()-200):m.start()+250].replace("\n", " ")[:450])
for m in re.finditer(r"(fetch|ajax|\$\.get|url:)\s*\(?['\"`]([^'\"`]+)", t):
    print("XHR", m.group(2))
for sc in re.findall(r'<script[^>]+src="([^"]+)"', t): print("SCRIPT", sc)
sp = BeautifulSoup(s.get(B + "/indices", timeout=40).text, "lxml")
for tb in sp.find_all("table"):
    rows = tb.find_all("tr"); print("TABLE rows", len(rows), [th.get_text(" ", strip=True) for th in rows[0].find_all(["th","td"])][:8] if rows else None)
    for tr in rows[1:60]: 
        c=[td.get_text(" ", strip=True) for td in tr.find_all("td")]
        if c: print("  ", c[:6])
r = s.get(B + "/indices/ALLSHR", timeout=40); sp = BeautifulSoup(r.text, "lxml")
for tr in sp.find("tbody").find_all("tr")[:3]: print("ALL", [td.get_text(" ", strip=True) for td in tr.find_all("td")])
print("ALL rows", len(sp.find("tbody").find_all("tr")))
for u in ["/payouts/OGDC", "/company/payouts/OGDC", "/listings"]:
    rr = s.get(B + u, timeout=40); print("TRY", u, rr.status_code, len(rr.text), rr.text[:150].replace("\n"," "))
