"""Flow tracker v2 on the real data. Prints symbols, scores and percentages only (no prices or amounts)."""
import asyncio, os, json, re
from playwright.async_api import async_playwright
SITE="https://shoaibahmedriz-wq.github.io/KSE-100-Tracker/"
src=open("tools/new_index.html",encoding="utf-8").read()
blk=src[src.index("/* Matching v2"):src.index("async function ftFill(F){")]
RUN=r"""(async()=>{ try{ const F=AN.flData||await anGet("flows.json"); if(!F) return ["noflows"]; const out=[]; for(const per of ["latest","week","month"]) for(const sec of ftSectors(F)){
  let o=null; try{ o=await __old(sec,F,per); }catch(e){}
  let M=null; try{ M=await ftMatch(sec,F,per); }catch(e){ out.push({err:String(e.stack).slice(0,600)}); continue; } if(!M) continue;
  out.push({per,sec:sec.key,flowSign:Math.sign(M.flow),fp:M.fpUse,conf:M.conf,footPct:M.foot&&+(M.foot*100).toFixed(2),
    v2:M.list.slice(0,4).map(x=>[x.r.sym,x.score,+(x.sh*100).toFixed(0)+"%flow",+(x.ofTV*100).toFixed(0)+"%TV","act"+(x.act&&x.act.toFixed(2)),"xr"+(x.xr!=null?(x.xr*100).toFixed(1):"-"),"t"+(x.ht!=null?x.ht.toFixed(1):"-")]),
    old:o?o.list.slice(0,4).map(x=>[x.r.sym,x.score]):null}); } return out; }catch(e){ return [{top:String(e.stack).slice(0,800)}]; } })()"""
async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch(); pg=await b.new_page(viewport={'width':1366,'height':860}); errs=[]; pg.on('pageerror',lambda e:errs.append(str(e)[:200]))
        await pg.goto(SITE); await pg.evaluate("pw=>localStorage.setItem('kse100.pw',pw)", os.environ["PORTAL_PASSWORD"])
        await pg.reload(); await pg.wait_for_function("typeof S!=='undefined'&&S.data&&S.vault&&document.querySelector('#app .card')",timeout=120000)
        await pg.evaluate("location.hash='#/analysis/flows'"); await pg.wait_for_function("document.querySelector('#fl-track')",timeout=90000); await pg.wait_for_timeout(8000)
        print("has flData", await pg.evaluate("!!(AN.flData&&AN.flData.periods)"))
        await pg.evaluate("window.__old=ftMatch;0")
        await pg.add_script_tag(content=blk.replace("const FT_KSE=","var FT_KSE=").replace("async function ftMatch(","window.ftMatch=async function(") )
        print(await pg.evaluate("typeof ftMatch"))
        for x in await pg.evaluate(RUN): print(json.dumps(x))
        print("errors", errs); await b.close()
asyncio.run(main())
