"""Visit every page of the live portal: errors, failed requests, timings, empty sections. No prices printed."""
import asyncio, os, json, time, re
from playwright.async_api import async_playwright
SITE="https://shoaibahmedriz-wq.github.io/PSX-Tracker/"
ROUTES=["#/","#/market","#/companies","#/sectors","#/indices","#/analysis","#/analysis/screener","#/analysis/rotation","#/analysis/breadth","#/analysis/flows",
 "#/analysis/economy","#/announcements","#/announcements/calendar","#/announcements/results","#/announcements/dividends","#/create","#/help",
 "#/compare","#/c/LUCK","#/c/LUCK/tech","#/c/LUCK/fin","#/c/LUCK/why","#/c/OGDC","#/c/HBL","#/c/SYS/tech"]
async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch(); ctx=await b.new_context(viewport={'width':1366,'height':860}); pg=await ctx.new_page()
        errs=[]; bad=[]; cons=[]
        pg.on('pageerror',lambda e:errs.append((pg.url.split('#')[-1],str(e)[:160])))
        pg.on('console',lambda m:cons.append((pg.url.split('#')[-1],m.text[:160])) if m.type=="error" else None)
        pg.on('response',lambda r:bad.append((pg.url.split('#')[-1],r.status,re.sub(r"\?.*","",r.url)[-90:])) if r.status>=400 else None)
        pg.on('requestfailed',lambda r:bad.append((pg.url.split('#')[-1],'FAIL',re.sub(r"\?.*","",r.url)[-90:])))
        await pg.goto(SITE); await pg.evaluate("pw=>localStorage.setItem('kse100.pw',pw)", os.environ["PORTAL_PASSWORD"])
        t=time.time(); await pg.reload(); await pg.wait_for_function("typeof S!=='undefined'&&S.data&&S.vault&&document.querySelector('#app .card')",timeout=120000)
        print("unlock s", round(time.time()-t,2)); await pg.wait_for_timeout(5000)
        await pg.evaluate("loadIntraAll()"); await pg.wait_for_timeout(4000)
        print("INTRA", await pg.evaluate("(()=>{ const V=S.vault['intraday.json']||{}; return {stored:Object.fromEntries(Object.entries(V).map(([d,x])=>[d,(x.t||[]).length])), live:S.liveIntra?[S.liveIntra.date,(S.liveIntra.t||[]).length]:null, build:(document.querySelector('meta[name=fe-build]')||{}).content}; })()"))
        for h in ROUTES:
            t=time.time(); await pg.evaluate(f"location.hash='{h}'")
            try: await pg.wait_for_function("document.querySelector('#app') && document.querySelector('#app').innerText.length>200",timeout=20000)
            except Exception: pass
            await pg.wait_for_timeout(2500)
            info=await pg.evaluate("""(()=>{ const a=document.querySelector('#app'); const txt=a?a.innerText:''; 
              const empty=[...a.querySelectorAll('.card')].filter(c=>c.innerText.trim().length<25).length;
              const loading=(txt.match(/Loading|loading…|Loading…/g)||[]).length; const nodata=(txt.match(/No data|not available|couldn.t|Could not|failed/gi)||[]).length;
              const h=(a.querySelector('h1,h2')||{}).textContent||''; return {len:txt.length, empty, loading, nodata, h:h.trim().slice(0,40)} })()""")
            print("ROUTE", h, round(time.time()-t,2), json.dumps(info))
        print("PAGEERR", json.dumps(errs[:40]))
        print("CONSOLE", json.dumps(cons[:40]))
        print("BADREQ", json.dumps(bad[:60]))
        await b.close()
asyncio.run(main())
