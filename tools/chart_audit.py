"""Proof-reads every price history the charts and the Compare page use. Runs in GitHub Actions with the portal
password, reads the sealed files and prints ONLY check results (symbol, check, date, size of the problem in %) -
never prices or index levels, because the repository's logs are public.

Checks
  S1 dates in order, no duplicates, no weekend dates            S2 no zero/negative closes; low <= close <= high
  S3 one-day moves beyond PSX's circuit limits (a bonus/split not adjusted, or a bad print)
  S4 chart's last close vs today's price on the portal          S5 long gaps in an actively traded share
  K1 KSE-100 chart vs PSX's official closes                     K2 KSE-100 one-day moves over 8%
  I1 each rebuilt index vs its recorded PSX closes (tracking)   I2 rebuilt index's latest level vs PSX's latest level
  M1 market history is current (last date)                      M2 market one-day jumps (futures roll / bad data)
  M3 market history's last close vs the live World-markets price
Usage: PORTAL_PASSWORD=... python tools/chart_audit.py <store checkout>
"""
import datetime as dt
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scraper"))
import vault  # noqa: E402

root = Path(sys.argv[1])
pw = os.environ["PORTAL_PASSWORD"]
CH = root / "docs/data/charts"
opened = lambda p: vault.open_sealed(p.read_text(encoding="utf-8"), pw)
bundle = opened(root / "docs/data/vault.enc")["files"]
summary = bundle.get("summary.json") or {}
price_now = {r["sym"]: r.get("price") for r in summary.get("companies") or summary.get("all") or [] if r.get("price")}
for r in summary.get("all") or []:
    if r.get("price"):
        price_now[r["sym"]] = r["price"]
flags = defaultdict(list)
P = None
pe = root / "data/prices.enc"
if pe.exists():
    try:
        P = opened(pe)
    except Exception as e:
        print("prices store not opened:", e)


def pct(a, b):
    return (a / b - 1) * 100 if b else 0.0


def wk(d):
    return dt.date.fromisoformat(d).weekday() >= 5


stocks = [p for p in CH.glob("*.enc") if not p.name.startswith(("IX_", "MK_", "KSE100", "_"))]
n_ok = 0
big_moves = Counter()
for p in sorted(stocks):
    sym = p.stem
    try:
        c = opened(p)
    except Exception as e:
        flags["S0"].append((sym, "", f"cannot open: {e}"))
        continue
    d, cl, hi, lo = c.get("d") or [], c.get("c") or [], c.get("h") or [], c.get("l") or []
    bad = False
    if any(b <= a for a, b in zip(d, d[1:])):
        flags["S1"].append((sym, "", "dates out of order or repeated")); bad = True
    wkend = [x for x in d if wk(x)]
    if wkend:
        flags["S1"].append((sym, wkend[-1], f"{len(wkend)} weekend dates")); bad = True
    if any(v is None or v <= 0 for v in cl):
        flags["S2"].append((sym, "", "zero/negative close")); bad = True
    hl = [d[i] for i in range(len(cl)) if i < len(hi) and hi[i] and lo[i] and not (lo[i] * 0.999 <= cl[i] <= hi[i] * 1.001)]
    if hl:
        flags["S2"].append((sym, hl[-1], f"{len(hl)} days close outside the day's high-low")); bad = True
    for i in range(1, len(cl)):
        if cl[i] and cl[i - 1]:
            m = pct(cl[i], cl[i - 1])
            # PSX circuit: 10% (or Rs 1 for shares under Rs 10); allow a margin
            lim = max(11.0, 100 * 1.05 / cl[i - 1]) if cl[i - 1] < 10 else 11.0
            if abs(m) > lim:
                big_moves[sym] += 1
                if abs(m) > 30:
                    flags["S3"].append((sym, d[i], f"{m:+.0f}% in one day"))
                    bad = True
    if sym in price_now and cl:
        gap = pct(price_now[sym], cl[-1])
        if abs(gap) > 12:
            flags["S4"].append((sym, d[-1], f"latest price differs from chart's last close by {gap:+.1f}%")); bad = True
    if len(d) > 60:
        recent = d[-250:]
        for a, b in zip(recent, recent[1:]):
            gapd = (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days
            if gapd > 21:
                flags["S5"].append((sym, b, f"{gapd}-day gap in the last year")); break
    n_ok += not bad

# KSE-100
try:
    k = opened(CH / "KSE100.enc")
    off = {d: v for d, v in ((P or {}).get("index") or {}).items() if v}
    since, until = (P or {}).get("indexOfficialSince"), (P or {}).get("indexOfficialUntil")
    mism = [(d, pct(v, off[d])) for d, v in zip(k["d"], k["c"]) if d in off and since and since <= d <= (until or "9999") and abs(pct(v, off[d])) > 0.05]
    print(f"KSE-100: {len(k['d'])} days ({k['d'][0]} to {k['d'][-1]}); official closes {since} to {until}; {len(mism)} days differ from official by >0.05%")
    for d, m in mism[:15]:
        flags["K1"].append(("KSE100", d, f"{m:+.2f}% vs official"))
    for i in range(1, len(k["c"])):
        m = pct(k["c"][i], k["c"][i - 1])
        if abs(m) > 8:
            flags["K2"].append(("KSE100", k["d"][i], f"{m:+.1f}% in one day"))
    if any(wk(x) for x in k["d"]):
        flags["K2"].append(("KSE100", "", "weekend dates present"))
except Exception as e:
    flags["K0"].append(("KSE100", "", str(e)))

# rebuilt indices
state = json.load(open(root / "data/state.json"))
ixs = state.get("indices") or {}
rec = ixs.get("closes") or {}
for p in sorted(CH.glob("IX_*.enc")):
    code = p.stem[3:]
    try:
        x = opened(p)
    except Exception as e:
        flags["I0"].append((code, "", str(e))); continue
    s = dict(zip(x["d"], x["c"]))
    r = {d: v for d, v in (rec.get(code) or {}).items() if v and d in s}
    errs = [abs(pct(s[d], v)) for d, v in r.items()]
    print(f"{code}: {len(x['d'])} days from {x['d'][0]}; recorded PSX closes to check against: {len(r)}"
          + (f"; max gap {max(errs):.2f}%" if errs else ""))
    if errs and max(errs) > 0.5:
        flags["I1"].append((code, max(r, key=lambda d: abs(pct(s[d], r[d]))), f"rebuilt differs from PSX close by up to {max(errs):.2f}%"))
    moves = [(x["d"][i], pct(x["c"][i], x["c"][i - 1])) for i in range(1, len(x["c"]))]
    for d, m in moves:
        if abs(m) > 10:
            flags["I2"].append((code, d, f"{m:+.1f}% in one day"))

# I3: how well the rebuild method tracks a real index - rebuild the KSE-100 the same way and compare with its
#     official closes (returns over 1, 3 and 5 years; daily-move correlation)
try:
    w = (ixs.get("members") or {}).get("KSE100") or {}
    hist = {}
    for sym in w:
        f = CH / f"{sym}.enc"
        if f.exists():
            c = opened(f)
            hist[sym] = dict(zip(c["d"], c["c"]))
    q = {s_: w[s_] / h[max(h)] for s_, h in hist.items() if w.get(s_) and h}
    kd = k["d"]
    reb = [1.0]
    for p_d, d in zip(kd, kd[1:]):
        a = b = 0.0
        for s_, f in q.items():
            x, y = hist[s_].get(p_d), hist[s_].get(d)
            if x and y:
                a += f * x; b += f * y
        reb.append(reb[-1] * (b / a if a else 1.0))
    off_ = k["c"]
    for yrs in (1, 3, 5):
        n = min(len(kd) - 1, 250 * yrs)
        ro, rr = off_[-1] / off_[-1 - n] - 1, reb[-1] / reb[-1 - n] - 1
        print(f"I3 rebuild check, KSE-100 over {yrs}y: official {ro*100:+.1f}%, rebuilt from today's members {rr*100:+.1f}% (gap {(rr-ro)*100:+.1f} pts)")
    import statistics
    do = [off_[i] / off_[i - 1] - 1 for i in range(len(kd) - 250, len(kd))]
    dr = [reb[i] / reb[i - 1] - 1 for i in range(len(kd) - 250, len(kd))]
    print(f"I3 daily-move correlation, last year: {statistics.correlation(do, dr):.3f}")
except Exception as e:
    print("I3 not run:", e)

# markets
mk_live = {}
try:
    mk_live = {r["s"]: r for r in opened(root / "docs/data/markets.enc").get("rows", [])}
except Exception:
    pass
today = dt.date.today()
for p in sorted(CH.glob("MK_*.enc")):
    if p.name == "MK__list.enc":
        continue
    try:
        x = opened(p)
    except Exception as e:
        flags["M0"].append((p.stem, "", str(e))); continue
    name = x.get("sh") or p.stem
    age = (today - dt.date.fromisoformat(x["d"][-1])).days
    if age > 7 and x.get("s") != "COAL-RB":
        flags["M1"].append((name, x["d"][-1], f"last close {age} days old"))
    for i in range(1, len(x["c"])):
        m = pct(x["c"][i], x["c"][i - 1])
        if abs(m) > (40 if x.get("s") in ("NG=F", "BTC-USD", "^VIX") else 20):
            flags["M2"].append((name, x["d"][i], f"{m:+.0f}% in one day"))
    lv = mk_live.get(x.get("s"))
    if lv and lv.get("price"):
        g = pct(lv["price"], x["c"][-1])
        if abs(g) > 6:
            flags["M3"].append((name, x["d"][-1], f"live price differs from history's last close by {g:+.1f}%"))
    print(f"market {name}: {len(x['d'])} days {x['d'][0]} to {x['d'][-1]}")

print(f"\nSHARES: {len(stocks)} histories, {n_ok} with no flags; shares with any one-day move beyond the circuit limit: {len(big_moves)}")
for code in sorted(flags):
    print(f"== {code}: {len(flags[code])}")
    for sym, d, msg in flags[code][:300]:
        print(f"   {sym:10} {d:10} {msg}")
