import requests, time, os
for u in ["https://raw.githubusercontent.com/shoaibahmedriz-wq/PSX-Tracker/store/docs/data/flows.json","https://raw.githubusercontent.com/shoaibahmedriz-wq/PSX-Tracker/store/data/market.enc","https://raw.githubusercontent.com/shoaibahmedriz-wq/PSX-Tracker/watch/watch.json"]:
    for i in range(3):
        t=time.time()
        try:
            r=requests.get(u,timeout=30); print(u.split('/')[-1], r.status_code, len(r.content), round(time.time()-t,2), r.headers.get('content-type'))
        except Exception as e: print(u.split('/')[-1],'ERR',type(e).__name__,str(e)[:150])
print(os.environ.get('GITHUB_REPOSITORY'))
