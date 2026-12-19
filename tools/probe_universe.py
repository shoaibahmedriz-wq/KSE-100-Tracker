"""One-off: check the new all-share / index / company parsers against live dps."""
import os, sys, json
os.environ.setdefault("PORTAL_MODE", "private")
sys.path.insert(0, "scraper")
import kse100_tracker as k
h = k.Http()
u = k.get_allshare(h); print("ALLSHARE", len(u)); print(json.dumps(u[:3]))
print("FLAGS", sorted({x["flag"] for x in u if x["flag"]}), sum(1 for x in u if x["price"] is None), "not traded")
ov = k.index_overview(h); print("OVERVIEW", len(ov)); print(json.dumps(ov[:3])); print([o["name"] for o in ov])
m = k.index_members(h, "KSE30"); print("KSE30", len(m), list(m.items())[:3])
c = k.scrape_company(h, "OGDC"); print("QUOTE", json.dumps(c["quote"])); print("PROFILE", json.dumps(c["profile"])[:900]); print("DOCS", len(c["docs"]))
c = k.scrape_company(h, "AABS"); print("AABS", c["name"], c["sector"], json.dumps(c["quote"])[:300], json.dumps(c["profile"])[:300], bool(c["quarterly"]), len(c["docs"]))
