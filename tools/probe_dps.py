import re, requests
B = "https://dps.psx.com.pk"
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"})
js = s.get(B + "/static/script.js?v=1.83", timeout=40).text
print("JS len", len(js))
for k in ["payout", "sector", "indices", "timeseries", "symbols", "announcements", "calendar"]:
    for m in list(re.finditer(k, js, re.I))[:6]:
        print("JS", k, "|", js[max(0, m.start()-160):m.start()+200].replace("\n", " "))
r = s.get(B + "/payouts", timeout=40); t = r.text
print("PAYOUTS page", r.status_code, len(t))
i = t.find("<form"); print("FORM", t[i:i+1500].replace("\n"," ") if i>=0 else None)
i = t.find("<table"); print("TABLE", t[i:i+1500].replace("\n"," ") if i>=0 else None)
