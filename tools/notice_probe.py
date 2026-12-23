import json, sys, re
sys.path.insert(0, "scraper")
import requests
from kse100_tracker import pdf_text
it = json.load(open("tools/ann_sample.json"))["items"]
pick = []
for k, n in (("Board meeting", 14), ("General meeting", 8), ("Payouts", 10)):
    pick += [x for x in it if x["kind"] == k][:n]
s = requests.Session(); s.headers["User-Agent"] = "Mozilla/5.0"
for x in pick:
    try:
        d = s.get(x["url"], timeout=40).content
        t = re.sub(r"\s+", " ", pdf_text(d, 2))
    except Exception as e:
        t = "ERR " + str(e)[:80]
    print("=====", x["kind"], x["sym"], x["title"][:70]); print(t[:900])
