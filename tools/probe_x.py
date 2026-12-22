import sys, json, pathlib
sys.path.insert(0, "scraper"); import flows
print(flows.update(pathlib.Path("/tmp/flows.json"), 0))
F=json.load(open("/tmp/flows.json"))
for k,p in F["periods"].items():
    print("PERIOD",k,p["label"],"fipi",p["fipi"],"| kse",p.get("kse"))
    print("  types",[(r["key"],r["usd"],r.get("vol"),r.get("buyUsd")) for r in p["types"]][:4], len(p["types"]))
    print("  sectors",len(p["sectors"]),[(s["key"],s["foreign"]["usd"],s["local"]["usd"]) for s in p["sectors"]][:3])
    print("  grid",len(p["grid"]))
for k,p in sorted(F["months"].items()): print("MONTH",k,p["fipi"]["usd"],len(p["types"]),len(p["sectors"]),len(p["grid"]),p.get("kse"))
print("days",len(F["days"]),F["days"][0]["d"]); print("sizes", len(json.dumps(F)))
