import requests, json, re, datetime as dt
H={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36","Accept-Language":"en-US,en;q=0.9"}
months="FGHJKMNQUVXZ"
today=dt.date.today()
codes=[]
for i in range(-1,4):
    y=today.year+((today.month-1+i)//12); m=(today.month-1+i)%12
    codes.append((months[m],y))
# TradingView scanner
try:
    tick=[f"ICEEUR:AFR{c}{y}" for c,y in codes]+["ICEEUR:AFR1!"]
    r=requests.post("https://scanner.tradingview.com/futures/scan",json={"symbols":{"tickers":tick},"columns":["close","change","description","expiration","update_mode","time"]},headers=H,timeout=20)
    print("TV",r.status_code,r.text[:1500])
except Exception as e: print("TV err",e)
# Barchart
try:
    s=requests.Session(); s.headers.update(H)
    p=s.get("https://www.barchart.com/futures/quotes/LV*0",timeout=20); print("BC page",p.status_code,len(p.text))
    tok=requests.utils.unquote(s.cookies.get("XSRF-TOKEN",""))
    syms=",".join(f"LV{c}{str(y)[2:]}" for c,y in codes)
    q=s.get("https://www.barchart.com/proxies/core-api/v1/quotes/get",params={"symbols":syms,"fields":"symbol,contractName,lastPrice,priceChange,previousPrice,tradeTime,expirationDate,volume,openInterest","raw":"1"},headers={"X-XSRF-TOKEN":tok,"Referer":"https://www.barchart.com/futures/quotes/LV*0"},timeout=20)
    print("BC",q.status_code,q.text[:2000])
except Exception as e: print("BC err",e)
