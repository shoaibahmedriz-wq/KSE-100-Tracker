"""Seed the 'intra' branch with today's full minute series from the live loop's own files (repairs today's chart)."""
import os, sys, subprocess, tempfile, pathlib
sys.path.insert(0, "scraper"); import vault
pw=os.environ["PORTAL_PASSWORD"]
subprocess.run(["git","fetch","-q","--depth","1","origin","live"],check=True)
files=[f for f in subprocess.run(["git","ls-tree","-r","--name-only","FETCH_HEAD"],capture_output=True,text=True).stdout.split() if f.endswith(".enc")]
best=None
for f in files:
    L=vault.open_sealed(subprocess.run(["git","show","FETCH_HEAD:"+f],capture_output=True,text=True).stdout,pw); I=L.get("intraday")
    if I and (not best or len(I.get("t") or [])>len(best.get("t") or [])): best=I
d=best.pop("date"); print("day", d, "minutes", len(best["t"]), "series", len(best.get("px") or {}))
data={d:best}
w=pathlib.Path(tempfile.mkdtemp()); (w/"intraday.enc").write_text(vault.seal(data,pw),encoding="utf-8")
url=subprocess.run(["git","remote","get-url","origin"],capture_output=True,text=True).stdout.strip()
hdr=[l.split(" ",1) for l in subprocess.run(["git","config","--get-regexp",r"^http\..*\.extraheader$"],capture_output=True,text=True).stdout.splitlines()]
g=lambda *a: subprocess.run(["git",*a],cwd=w,capture_output=True,text=True)
g("init","-q","-b","intra"); [g("config",k,v) for k,v in hdr]; g("add","intraday.enc"); g("-c","user.name=kse100-bot","-c","user.email=kse100-bot@users.noreply.github.com","commit","-qm","intraday")
r=g("push","-q","-f",url,"HEAD:refs/heads/intra"); print("push", r.returncode, r.stderr[:200])
