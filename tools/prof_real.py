"""CPU profile of the live portal (function names + ms only)."""
import asyncio, os, time, collections
from playwright.async_api import async_playwright
SITE="https://shoaibahmedriz-wq.github.io/KSE-100-Tracker/"
def agg(prof, top=28):
    nodes={n["id"]:n for n in prof["nodes"]}; self=collections.Counter(); tot=collections.Counter()
    dt=prof.get("timeDeltas",[]); samples=prof.get("samples",[])
    for sid,d in zip(samples,dt): 
        n=nodes[sid]; cf=n["callFrame"]; self[f'{cf["functionName"] or "(anon)"}:{cf["lineNumber"]}']+=d/1000
    parent={}
    for n in prof["nodes"]:
        for c in n.get("children",[]): parent[c]=n["id"]
    for sid,d in zip(samples,dt):
        seen=set(); x=sid
        while x is not None:
            cf=nodes[x]["callFrame"]; k=f'{cf["functionName"] or "(anon)"}:{cf["lineNumber"]}'
            if k not in seen: tot[k]+=d/1000; seen.add(k)
            x=parent.get(x)
    print(" SELF:", [(k,round(v)) for k,v in self.most_common(top)])
    print(" TOTAL:", [(k,round(v)) for k,v in tot.most_common(top) if not k.startswith("(root)") and not k.startswith("(program)")][:top])
async def prof(cdp, label, coro):
    await cdp.send("Profiler.start"); await coro; p=(await cdp.send("Profiler.stop"))["profile"]; print("==", label); agg(p)
async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch(); ctx=await b.new_context(viewport={'width':1366,'height':860}); pg=await ctx.new_page(); cdp=await ctx.new_cdp_session(pg)
        await cdp.send('Emulation.setCPUThrottlingRate',{'rate':4}); await cdp.send("Profiler.enable"); await cdp.send("Profiler.setSamplingInterval",{"interval":200})
        await pg.goto(SITE); await pg.evaluate("pw=>localStorage.setItem('kse100.pw',pw)", os.environ["PORTAL_PASSWORD"])
        async def load(): 
            await pg.reload(); await pg.wait_for_function("typeof S!=='undefined'&&S.data&&S.vault&&document.querySelector('#app .card')",timeout=120000); await pg.wait_for_timeout(6000)
        await prof(cdp,"LOAD+6s",load())
        await prof(cdp,"HOME idle 45s",pg.wait_for_timeout(45000))
        async def go(h,w):
            await pg.evaluate(f"location.hash='{h}'"); await pg.wait_for_timeout(w)
        await prof(cdp,"to COMPANIES",go('#/companies',4000))
        await prof(cdp,"COMPANIES idle 45s",pg.wait_for_timeout(45000))
        await prof(cdp,"to MARKET",go('#/market',4000))
        await prof(cdp,"to FLOWS",go('#/analysis/flows',8000))
        await b.close()
asyncio.run(main())
