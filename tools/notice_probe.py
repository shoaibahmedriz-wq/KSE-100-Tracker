import json, sys, re
sys.path.insert(0, "scraper")
import requests
from kse100_tracker import pdf_text, ocr_text
it = json.load(open("tools/ann_sample.json"))["items"]
pick = []
for k, n in (("Board meeting", 22), ("General meeting", 8), ("Payouts", 12)):
    pick += [x for x in it if x["kind"] == k][:n]
s = requests.Session(); s.headers["User-Agent"] = "Mozilla/5.0"
for x in pick:
    try:
        d = s.get(x["url"], timeout=40).content
        t = pdf_text(d, 2)
        if len(re.sub(r"\W", "", t.replace("CamScanner", ""))) < 80: t = "[OCR] " + ocr_text(d, 2)
        t = re.sub(r"\s+", " ", t)
    except Exception as e:
        t = "ERR " + str(e)[:80]
    print("=====", x["kind"], x["sym"], x["title"][:70]); print(t[:700])
