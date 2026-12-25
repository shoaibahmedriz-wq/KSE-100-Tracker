"""Speed check of the live portal with the real data. Prints timings only."""
import asyncio, os, time
from playwright.async_api import async_playwright
SITE="https://shoaibahmedriz-wq.github.io/PSX-Tracker/"
PROBE=r"""(()=>{ const out={}; const wrap=(n)=>{ const f=window[n]; if(typeof f!=='function') return; window[n]=function(...a){ const t=performance.now(); let r; try{ r=f.apply(this,a); } finally{ const d=performance.now()-t; const o=out[n]=out[n]||{n:0,ms:0,max:0}; o.n++; o.ms+=d; o.max=Math.max(o.max,d); } return r; }; };
 ['route','applyLive','liveRefresh','drawNews','drawMkt','screensCheck','checkAlerts','buildTape','hlDot','normData','uniApply','drawTable','tidyPage','annBadge','loadNews','loadMkt'].forEach(wrap); window.__PF=out; })()"""
async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch(); ctx=await b.new_context(viewport={'width':1366,'height':860}); pg=await ctx.new_page(); cdp=await ctx.new_cdp_session(pg); await cdp.send('Emulation.setCPUThrottlingRate',{'rate':4})
        await pg.add_init_script("window.__LT=[];new PerformanceObserver(l=>l.getEntries().forEach(e=>window.__LT.push([Math.round(e.startTime),Math.round(e.duration),(e.attribution&&e.attribution[0]&&e.attribution[0].containerSrc)||'']))).observe({type:'longtask',buffered:true});")
        await pg.goto(SITE); await pg.evaluate("pw=>localStorage.setItem('kse100.pw',pw)", os.environ["PORTAL_PASSWORD"])
        t=time.time(); await pg.reload(); await pg.wait_for_function("typeof S!=='undefined'&&S.data&&S.vault&&document.querySelector('#app .card')",timeout=120000); print('load+unlock s', round(time.time()-t,2))
        print('resources', await pg.evaluate("JSON.stringify(performance.getEntriesByType('resource').concat(performance.getEntriesByType('navigation')).map(e=>[e.name.split('/').slice(-2).join('/').slice(0,40),Math.round((e.transferSize||0)/1024),Math.round((e.decodedBodySize||0)/1024),Math.round(e.duration)]).sort((a,b)=>b[2]-a[2]).slice(0,18))"))
        print('readyMs', await pg.evaluate("S.readyMs"), 'FCP', await pg.evaluate("Math.round((performance.getEntriesByName('first-contentful-paint')[0]||{}).startTime||0)"))
        print('companies all', await pg.evaluate("(S.data.all||[]).length"), 'DOM nodes', await pg.evaluate("document.getElementsByTagName('*').length"))
        lt=await pg.evaluate("__LT.splice(0)"); print('load long tasks ms', sum(x[1] for x in lt), sorted(lt,key=lambda x:-x[1])[:6])
        await pg.evaluate(PROBE)
        await pg.wait_for_timeout(60000); lt=await pg.evaluate("__LT.splice(0)"); print('HOME idle 60s: long tasks', len(lt), 'ms', sum(x[1] for x in lt), sorted(lt,key=lambda x:-x[1])[:8])
        print('fn', await pg.evaluate("JSON.stringify(Object.entries(__PF).map(([k,v])=>[k,v.n,Math.round(v.ms),Math.round(v.max)]))")); await pg.evaluate("for(const k in __PF) delete __PF[k]")
        for h,sel in [('#/companies',"document.querySelectorAll('#app tr').length>20"),('#/market',"document.querySelector('#app .card')"),('#/sectors',"document.querySelector('#app .card')"),('#/analysis/flows',"document.querySelector('#fl-track')"),('#/analysis/screener',"document.querySelector('#app .card')"),('#/c/LUCK/summary',"document.querySelector('.cobar')"),('#/compare',"document.querySelector('#cmpChart svg')")]:
            t=time.time(); await pg.evaluate(f"location.hash='{h}'"); await pg.wait_for_function(sel,timeout=60000); d=round(time.time()-t,2); await pg.wait_for_timeout(5000); lt=await pg.evaluate("__LT.splice(0)")
            print(h,'shown s',d,'long tasks ms',sum(x[1] for x in lt),sorted(lt,key=lambda x:-x[1])[:5], 'DOM', await pg.evaluate("document.getElementsByTagName('*').length"))
        await pg.evaluate("for(const k in __PF) delete __PF[k]")
        await pg.evaluate("location.hash='#/companies'"); await pg.wait_for_timeout(60000); lt=await pg.evaluate("__LT.splice(0)"); print('COMPANIES idle 60s: long tasks', len(lt), 'ms', sum(x[1] for x in lt), sorted(lt,key=lambda x:-x[1])[:8])
        print('fn', await pg.evaluate("JSON.stringify(Object.entries(__PF).map(([k,v])=>[k,v.n,Math.round(v.ms),Math.round(v.max)]))"))
        await pg.evaluate("location.hash='#/'"); await pg.wait_for_timeout(3000); await pg.evaluate("__LT.splice(0)")
        for i in range(12): await pg.mouse.wheel(0,700); await pg.wait_for_timeout(120)
        await pg.wait_for_timeout(1500); lt=await pg.evaluate("__LT.splice(0)"); print('home scroll long tasks', len(lt), sum(x[1] for x in lt), sorted(lt,key=lambda x:-x[1])[:5])
        t=time.time(); await pg.evaluate("openSnapshot()"); await pg.wait_for_function("document.querySelector('#snap')",timeout=60000); print('snapshot s', round(time.time()-t,2))
        await b.close()
asyncio.run(main())
