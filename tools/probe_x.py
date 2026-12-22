import sys, json, pathlib
sys.path.insert(0, "scraper")
import macro, flows
print("MACRO", macro.update(pathlib.Path("/tmp/macro.json")))
d = json.load(open("/tmp/macro.json")); f = d.get("reserves", {})
print("RES", len(f), sorted(f.items())[:4], sorted(f.items())[-6:])
print("FLOWS", flows.update(pathlib.Path("/tmp/flows.json"), 0))
F = json.load(open("/tmp/flows.json"))
print("days", F["days"][:2], F["days"][-2:])
for k, v in F["types"].items(): print("TYPE", k, v.get("label"), v.get("when"), round(v["foreign"]), [(r["type"], r["side"], r["usd"]) for r in v["rows"]])
for k, v in F.get("sectors", {}).items(): print("SEC", k, len(v), v[:3], v[-2:])
