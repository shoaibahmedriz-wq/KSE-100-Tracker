import requests
B = "https://dps.psx.com.pk"
s = requests.Session(); s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36", "X-Requested-With": "XMLHttpRequest", "Referer": B + "/company/OGDC"})
for sym in ["OGDC", "AABS"]:
    r = s.post(B + "/company/payouts", data={"symbol": sym}, timeout=40)
    print("PAYOUT", sym, r.status_code, len(r.text)); print("BODY", r.text[:1500].replace("\n", " "))
r = s.get(B + "/indices/BKTI", timeout=40); print("BKTI", r.status_code, r.text.count("/company/"))
r = s.get(B + "/indices/KSE100PR", timeout=40); print("KSE100PR", r.status_code, r.text.count("/company/"))
r = s.get(B + "/indices/HBLTTI", timeout=40); print("HBLTTI", r.status_code, r.text.count("/company/"))
