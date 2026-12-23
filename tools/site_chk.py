import requests,time
for u in ["https://shoaibahmedriz-wq.github.io/KSE-100-Tracker/","https://shoaibahmedriz-wq.github.io/KSE-100-Tracker/?x=%d"%time.time()]:
    r=requests.get(u,timeout=30); print(u[-14:], r.status_code, "Tracked since" in r.text, "ft-kv" in r.text, r.headers.get("cache-control"), r.headers.get("age"), r.headers.get("last-modified"))
