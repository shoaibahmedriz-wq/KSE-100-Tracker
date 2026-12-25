import sys, json, requests
sys.path.insert(0,'scraper')
import markets
s=requests.Session()
r=markets.coal_richards_bay(s)
print(json.dumps(r)[:800])
