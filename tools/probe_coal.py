"""One-off: look for contract rows (e.g. Dec26 / Jan27) in ICE's public API4 page HTML."""
import requests, re
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36", "Accept": "text/html"})
t = s.get("https://www.ice.com/products/241/API4-Richards-Bay-Coal-Futures/data", timeout=40).text
print("STATUS", len(t))
for pat in [r"Dec2?6", r"Jan2?7", r"Last Update", r"settle", r"marketId", r"api/", r"\.json"]:
    hits=[m.start() for m in re.finditer(pat, t)][:3]
    for h in hits: print("HIT", pat, "|", re.sub(r"\s+"," ",t[max(0,h-200):h+250]))
txt = re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style|svg)[\s\S]*?</\1>", " ", t)); txt=re.sub(r"\s+"," ",txt)
i = txt.find("Contract"); print("TEXT", txt[i:i+800] if i>=0 else txt[:800])
