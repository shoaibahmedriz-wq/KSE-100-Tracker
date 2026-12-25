import sys, re, requests, urllib3
urllib3.disable_warnings()
sys.path.insert(0,'scraper')
import kse100_tracker as k
H={"User-Agent":"Mozilla/5.0"}
U={"EFUG":"https://www.efuinsurance.com/resource/financials/financial-reports/3rd_qtr_2026.pdf",
   "PNSC":"https://dps.psx.com.pk/download/document/288109.pdf",
   "TPL":"https://tplcorp.com/wp-content/uploads/2026/04/TPL-CORP_QUARTERLY-REPORT_MAR_2026.pdf"}
for s,u in U.items():
    try:
        d=requests.get(u,headers=H,timeout=60,verify=False).content
        pages=k.pdf_pages(d, max_pages=k.MAX_REPORT_PAGES)
        print("==",s,len(d),"pages",len(pages),"chars",[len(p) for p in pages][:30])
        txt="\n".join(pages)
        for ln in txt.split("\n"):
            if re.search(r"revenue|premium|per share|earnings", ln, re.I) and len(ln)<160: print("  |",ln.strip()[:150])
    except Exception as e: print(s,"ERR",e)
