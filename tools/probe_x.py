import sys, json, pathlib, re, requests
sys.path.insert(0, "scraper"); import flows
s=requests.Session(); s.headers.update({"User-Agent":"Mozilla/5.0"})
t=s.get(flows.BASE,timeout=60).text
types, sectors, days, labelled, blocks = flows._parse(t)
for b in blocks:
    if b["gross"]:
        print("TOT", [x["usd"] for x in b["tot"]])
        print("GROSS", [x["buyUsd"]-x["sellUsd"] for x in b["gross"]])
print(flows.update(pathlib.Path("/tmp/flows.json"), 0))
F=json.load(open("/tmp/flows.json"))
for k in ("month","fy"): p=F["periods"][k]; print(k, p["fipi"].get("buyUsd"), [(r["key"],r.get("buyUsd"),r.get("sellUsd")) for r in p["types"]][:4])
print("M", {k:(v["fipi"].get("buyUsd") is not None) for k,v in F["months"].items()})
