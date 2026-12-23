import sys, time, requests
sys.path.insert(0, "scraper"); import markets as M
D = M.collect(); s = requests.Session(); s.headers.update(M.UA); C = M.cnbc_quotes(s)
print("problems:", D["errors"]); print(f"{'symbol':11} {'source':28} {'age h':>6} {'open':>5} {'chg%':>7} {'cnbc chg%':>9}")
for r in D["rows"]:
    c = C.get(M.CNBC.get(r["s"], "")); cc = (c["price"]/c["prev"]-1)*100 if c else None
    print(f"{r['s']:11} {str(r.get('src','')):28} {(time.time()-(r.get('at') or 0))/3600:6.1f} {str(bool(r.get('open'))):>5} {(r.get('chg') or 0)*100:+7.2f} {('%+9.2f'%cc) if cc is not None else '        –'}")
