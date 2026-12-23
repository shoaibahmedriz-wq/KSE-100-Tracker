"""Audit of the World markets panel: reads the published (sealed) markets file, checks freshness and compares each
price with an independent source (stooq.com) and with cross-rates. Prints only flags, ages and % differences."""
import json, os, sys, time, datetime as dt, requests
sys.path.insert(0, "scraper")
import vault
REPO = "shoaibahmedriz-wq/KSE-100-Tracker"
pw = os.environ["PORTAL_PASSWORD"]
S = requests.Session(); S.headers["User-Agent"] = "Mozilla/5.0"
txt = S.get(f"https://raw.githubusercontent.com/{REPO}/news/markets.enc", timeout=30).text
D = vault.open_sealed(txt, pw)
now = time.time()
gen = dt.datetime.fromisoformat(D["generated"].replace("Z", "+00:00"))
print(f"file generated {gen:%Y-%m-%d %H:%M} UTC, {(now-gen.timestamp())/60:.1f} min ago; rows {len(D['rows'])}; problems: {D['errors']}")
ST = {"PKR=X":"usdpkr","AEDPKR=X":"aedpkr","SARPKR=X":"sarpkr","GBPPKR=X":"gbppkr","EURPKR=X":"eurpkr","BZ=F":"cb.f","CL=F":"cl.f",
      "NG=F":"ng.f","GC=F":"gc.f","SI=F":"si.f","HG=F":"hg.f","CT=F":"ct.f","ZW=F":"zw.f","ZL=F":"zl.f","^N225":"^nkx","^HSI":"^hsi",
      "000001.SS":"^shc","^BSESN":"^sen","^KS11":"^kospi","^TWII":"^twse","^STI":"^sti","^JKSE":"^jci","^GSPC":"^spx","^DJI":"^dji",
      "^IXIC":"^ndq","^FTSE":"^ukx","^GDAXI":"^dax","^FCHI":"^cac","DX-Y.NYB":"dx.f","EURUSD=X":"eurusd","CNY=X":"usdcny",
      "INR=X":"usdinr","^TNX":"10usy.b","BTC-USD":"btcusd","^AXJO":"^aor"}
def stooq(sym):
    try:
        r = S.get(f"https://stooq.com/q/l/?s={sym}&f=sd2t2c&h&e=csv", timeout=20).text.strip().splitlines()
        v = r[1].split(","); return float(v[4]), v[1]
    except Exception: return None, None
by = {r["s"]: r for r in D["rows"]}
def yq(sym):
    try:
        m = S.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(sym)}", params={"range":"5d","interval":"1d"}, timeout=20).json()["chart"]["result"][0]["meta"]
        return m.get("regularMarketPrice"), m.get("regularMarketTime")
    except Exception: return None, None
print(f"{'symbol':12} {'age':>9} {'open':>5} {'chg%':>7} {'vsStooq%':>9} {'vsYahooNow%':>11}  flag")
bad = 0
for r in D["rows"]:
    s = r["s"]; age = (now - (r.get("at") or 0)) / 3600
    tol = 0.6 if s.endswith("=X") else 2.0 if s in ("BTC-USD", "^VIX", "^TNX", "NG=F") else 1.2
    sv, sd = stooq(ST[s]) if s in ST else (None, None)
    dv = (r["price"] / sv - 1) * 100 if sv else None
    yv, yt = yq(s) if s not in ("GOLD-PKR", "COAL-RB") else (None, None)
    yd = (r["price"] / yv - 1) * 100 if yv else None
    flags = []
    if dv is not None and abs(dv) > tol: flags.append("DIFF-vs-stooq")
    if yd is not None and abs(yd) > tol: flags.append("BEHIND-yahoo-now")
    if r.get("chg") is not None and abs(r["chg"]) > (0.25 if s in ("BTC-USD","^VIX","NG=F") else 0.08): flags.append("BIG-CHANGE?")
    if s not in ("COAL-RB",) and age > 80: flags.append("OLD")
    bad += bool(flags)
    print(f"{s:12} {age:8.1f}h {str(bool(r.get('open'))):>5} {((r.get('chg') or 0)*100):+7.2f} {('%+9.2f'%dv) if dv is not None else '        –'} {('%+11.2f'%yd) if yd is not None else '          –'}  {' '.join(flags)}")
p = by.get("PKR=X", {}).get("price")
def cx(name, a, b):
    if a and b: print(f"cross-check {name}: {(a/b-1)*100:+.2f}%")
if p:
    cx("AED/PKR vs USD/PKR÷3.6725", by.get("AEDPKR=X",{}).get("price"), p/3.6725)
    cx("SAR/PKR vs USD/PKR÷3.75", by.get("SARPKR=X",{}).get("price"), p/3.75)
    if by.get("EURUSD=X"): cx("EUR/PKR vs USD/PKR×EUR/USD", by.get("EURPKR=X",{}).get("price"), p*by["EURUSD=X"]["price"])
    if by.get("GC=F"): cx("Gold/tola vs formula", by.get("GOLD-PKR",{}).get("price"), by["GC=F"]["price"]*p/31.1035*11.6638)
print("rows flagged:", bad)
