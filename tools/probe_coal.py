"""One-off: does ICE's public API4 Richards Bay product page carry the delayed contract prices in its HTML?"""
import requests, re
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36", "Accept": "text/html"})
r = s.get("https://www.ice.com/products/241/API4-Richards-Bay-Coal-Futures/data", timeout=40)
t = r.text; print("STATUS", r.status_code, len(t))
for m in re.finditer(r"(Dec26|Jan27|Feb27|Last Update|marketId|\b1[0-9]{2}\.[0-9]{2,3}\b)", t):
    print("HIT", t[max(0, m.start()-150):m.start()+200].replace("\n", " ")); 
    if m.start() > 0 and m.group(0) == "Feb27": break
print("JSON-ish", re.findall(r'"(?:lastPrice|settlementPrice|marketStrip|change)"\s*:\s*[^,}]+', t)[:20])
print("SCRIPTS", re.findall(r'<script[^>]+src="([^"]+)"', t)[:10])
