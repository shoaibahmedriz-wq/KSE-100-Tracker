"""Proof-reads every company's figures on the portal against independent sources and its own arithmetic.

Financials (latest quarter):
  F1 report figures vs PSX's published figures (sales, profit, EPS) for the same period
  F2 EPS vs profit / shares in issue
  F3 year-on-year changes recomputed from the two figures shown
  F4 group vs company figures within a believable range
  F5 the statement lines used for the earnings analysis agree with the headline figures
  F6 the quarterly chart's last quarter agrees with the headline figures
Dividends:
  D1 cash-dividend credits announced on PSX in the last 12 months vs dividends counted by the portal
  D2 payout and amounts believable (payout ratio, Rs per share vs face value %)
  D3 a dividend announced on PSX in the last 4 months but none shown
Usage: python tools/audit.py <store checkout dir> [out.json]
"""
import datetime as dt
import json
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
S = json.load(open(root / "docs/data/summary.json"))
state = json.load(open(root / "data/state.json"))
C = state["companies"]
rows = {r["sym"]: r for r in S["companies"]}
det = {p.stem: json.load(open(p)) for p in (root / "docs/data/companies").glob("*.json")}
today = dt.date.today()
issues = []


def add(sym, code, msg, sev="check"):
    issues.append({"sym": sym, "code": code, "sev": sev, "msg": msg})


def off(a, b, tol):
    return a is not None and b is not None and b != 0 and abs(a / b - 1) > tol


for sym, r in rows.items():
    d = det.get(sym, {})
    u, p, c = r.get("unc") or {}, r.get("psx") or {}, r.get("con") or {}
    same = u and p and u.get("period") and u.get("period") == p.get("latest")
    # F1
    if same:
        for k, pk in (("rev", "sales"), ("pat", "pat"), ("eps", "eps")):
            if off(u.get(k), p.get(pk), 0.015) and not (k == "eps" and abs((u.get(k) or 0) - (p.get(pk) or 0)) < 0.015):
                add(sym, "F1", f"{k}: report {u.get(k)} vs PSX {p.get(pk)} ({u.get('period')})", "error")
    # F2
    sh = ((d.get("equityInfo") or {}).get("shares")) or ((C.get(sym) or {}).get("equity") or {}).get("shares")
    if sh and u.get("pat") is not None and u.get("eps") and u.get("figures") == "Quarter" and not (p.get("eps") is not None and abs(p["eps"] - u["eps"]) < 0.015):
        calc = u["pat"] * 1e6 / sh
        if abs(calc) > 0.05 and off(calc, u["eps"], 0.2) and abs(calc - u["eps"]) > 0.1:
            add(sym, "F2", f"EPS {u['eps']} but profit/shares = {calc:.2f} (shares {sh/1e6:.1f}m)")
    # F3
    for blk, name in ((u, "company"), (c, "group")):
        for k in ("rev", "pat", "eps"):
            a, b, y = blk.get(k), blk.get(k + "LY"), blk.get(k + "YoY")
            if a is not None and b and y is not None and (a > 0) == (b > 0) and abs((a - b) / abs(b) - y) > 0.006:
                add(sym, "F3", f"{name} {k} change {y:+.3f} but {a} vs {b} gives {(a-b)/abs(b):+.3f}", "error")
    # F4
    if c and u and c.get("period") == u.get("period"):
        if c.get("rev") and u.get("rev") and (c["rev"] < 0.5 * u["rev"] or c["rev"] > 60 * u["rev"]):
            add(sym, "F4", f"group sales {c['rev']} vs company {u['rev']}")
        if c.get("eps") and u.get("eps") and abs(u["eps"]) > 0.2 and (abs(c["eps"]) > 8 * abs(u["eps"]) or abs(c["eps"]) < abs(u["eps"]) / 8):
            add(sym, "F4", f"group EPS {c['eps']} vs company {u['eps']}")
    # F5
    res = [x for x in d.get("results") or [] if x.get("lines")]
    if res and u.get("pat") is not None:
        L = res[0]["lines"].get("Unconsolidated") or []
        k1 = "curQ" if any(x.get("curQ") is not None for x in L) else "curCum"
        patl = next((x for x in L if not x.get("ps") and re.search(r"after tax|after taxation|profit (?:/ \(loss\) )?for the (period|quarter|year)|net (profit|loss)", x["label"], re.I)
                     and not re.search(r"attributable|owners|non-controlling|comprehensive|before", x["label"], re.I) and x.get(k1) is not None), None)
        epsl = next((x for x in L if x.get("ps") and x.get(k1) is not None), None)
        if patl and k1 == "curQ" and u.get("figures") == "Quarter" and off(patl[k1], u["pat"], 0.02):
            add(sym, "F5", f"statement line '{patl['label']}' {patl[k1]} vs profit {u['pat']}", "error")
        if epsl and k1 == "curQ" and u.get("eps") and off(epsl[k1], u["eps"], 0.05) and abs(epsl[k1] - u["eps"]) > 0.05:
            add(sym, "F5", f"statement EPS line '{epsl['label']}' {epsl[k1]} vs EPS {u['eps']}", "error")
    # F6
    q = d.get("quarterly") or {}
    if q.get("pat") and p.get("pat") is not None and q["pat"][-1] is not None and off(q["pat"][-1], p["pat"], 0.01):
        add(sym, "F6", f"quarterly chart last profit {q['pat'][-1]} vs PSX {p['pat']}")
    # dividends
    st = C.get(sym) or {}
    ann = [a for a in st.get("announcements") or [] if a.get("date")]
    credits = [a for a in ann if re.search(r"credit of .{0,30}cash dividend|cash dividend .{0,20}credit", a["title"], re.I)
               and (today - dt.date.fromisoformat(a["date"])).days <= 365]
    declared = [a for a in ann if re.search(r"dividend", a["title"], re.I) and (today - dt.date.fromisoformat(a["date"])).days <= 120]
    dv = d.get("dividends") or {}
    items = dv.get("ttmItems") or []
    if credits and dv and len(items) < len(credits) - 0:
        add(sym, "D1", f"PSX shows {len(credits)} cash-dividend credits in 12 months ({', '.join(a['date'] for a in credits)}); portal counts {len(items)} ({dv.get('ttm')} Rs)", "error")
    if dv and len(items) > len(credits) + 1 and credits:
        add(sym, "D1", f"portal counts {len(items)} dividends in 12 months but PSX shows {len(credits)} credits")
    if dv.get("payout") and dv["payout"] > 1.6:
        add(sym, "D2", f"payout ratio {dv['payout']:.2f} (dividends {dv.get('ttm')} vs earnings)")
    fv = r.get("fv") or 10
    for e in dv.get("events") or []:
        if e.get("dps") and e["dps"] > fv * 30:
            add(sym, "D2", f"{e.get('word')} {e.get('kind')} Rs {e['dps']} vs face value Rs {fv}")
    if declared and not dv.get("events") and any(re.search(r"credit of|cash dividend", a["title"], re.I) for a in declared):
        add(sym, "D3", f"dividend announcements on PSX ({declared[0]['date']}: {declared[0]['title'][:60]}) but no dividend shown")

out = sys.argv[2] if len(sys.argv) > 2 else None
by = {}
for i in issues:
    by.setdefault(i["code"], []).append(i)
for code in sorted(by):
    print(f"== {code}: {len(by[code])}")
    for i in by[code][:400]:
        print(f"  {i['sym']:9} {i['msg']}")
if out:
    json.dump(issues, open(out, "w"), indent=1)
