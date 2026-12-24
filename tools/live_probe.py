"""Times only: what the live loop's own files carry for today's minute series."""
import os, sys, subprocess, json
sys.path.insert(0, "scraper"); import vault
pw=os.environ["PORTAL_PASSWORD"]
subprocess.run(["git","fetch","-q","--depth","1","origin","live"],check=True)
files=subprocess.run(["git","ls-tree","-r","--name-only","FETCH_HEAD"],capture_output=True,text=True).stdout.split()
print("files", files)
def ranges(ts):
    out=[]; prev=start=None
    for t in ts:
        m=int(t[:2])*60+int(t[3:5])
        if prev is not None and m-prev<=1: prev=m; continue
        if start is not None: out.append(f"{start//60:02d}:{start%60:02d}-{prev//60:02d}:{prev%60:02d}")
        start=prev=m
    if start is not None: out.append(f"{start//60:02d}:{start%60:02d}-{prev//60:02d}:{prev%60:02d}")
    return out
for f in files:
    L=vault.open_sealed(subprocess.run(["git","show","FETCH_HEAD:"+f],capture_output=True,text=True).stdout,pw)
    I=L.get("intraday")
    print(f, L.get("at"), "intraday:", None if not I else (I.get("date"), len(I.get("t") or []), ranges(I.get("t") or [])[:30]))
