import re, json, requests
s=requests.Session(); s.headers.update({"User-Agent":"Mozilla/5.0 (KSE-100 tracker)"})
def objs(t):
    t=t.replace('\\"','"')
    for m in re.finditer(r'\{"[a-zA-Z_]+":[^{}]{0,600}\}', t):
        try: yield m.start(), json.loads(m.group(0))
        except Exception: pass
for u in ["https://www.investify.pk/fipi-lipi","https://www.investify.pk/fipi-lipi/2026-11","https://www.investify.pk/fipi-lipi/2026-07"]:
    t=s.get(u,timeout=60).text
    print("="*30,u,len(t))
    seq=[]
    for pos,o in objs(t):
        k=",".join(sorted(o))
        if k in ("children,className","children,className,scope","background","children,className,href","d","async,nonce,src","fill,height,opacity,rx,width,x,y","children,className,textAnchor,x,y","content,name","children","background,width","children,className,id","content,property","children,href,nonce,precedence","href,rel,sizes,type","p,r,v"): continue
        seq.append((pos,k,o))
    last=None; run=0
    for pos,k,o in seq:
        if k==last: run+=1
        else:
            if last: print(f"   ... x{run}")
            print(pos,k,json.dumps(o)[:220]); last=k; run=1
    print(f"   ... x{run}")
    # month list links
    print("MONTHS", sorted(set(re.findall(r'/fipi-lipi/(20\d\d-\d\d)', t))))
