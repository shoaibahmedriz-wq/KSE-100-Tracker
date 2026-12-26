"""Turns tracker state into the JSON files the portal reads (docs/data)."""
from __future__ import annotations

import datetime as dt
import re
import json
import os
from pathlib import Path

ITEMS = ["Revenue", "Gross profit", "Operating profit", "PBT", "PAT", "EPS"]


def _pct(a, b):
    if a is None or b in (None, 0):
        return None
    return round((a - b) / abs(b), 4)


def _best(rec):
    if not rec:
        return None, None, None
    if rec.get("cur_q") is not None:
        return rec["cur_q"], rec.get("prev_q"), "Quarter"
    return rec.get("cur_cum"), rec.get("prev_cum"), "Cumulative"


def _close(a, b, tol=0.015):
    return a is not None and b is not None and b != 0 and abs(a - b) / abs(b) <= tol


MONEY_ITEMS = ("Revenue", "Gross profit", "Operating profit", "PBT", "PAT")


def _scaled(stm, f):
    if f == 1:
        return stm
    out = {}
    for basis, items in (stm or {}).items():
        out[basis] = {}
        for k, r in items.items():
            out[basis][k] = {kk: (v * f if (v is not None and k in MONEY_ITEMS) else v) for kk, v in r.items()}
    return out


def _swapped(stm):
    out = {}
    for basis, items in (stm or {}).items():
        out[basis] = {k: {"cur_q": r.get("cur_cum"), "prev_q": r.get("prev_cum"),
                          "cur_cum": r.get("cur_q"), "prev_cum": r.get("prev_q")} if r.get("cur_q") is not None and r.get("cur_cum") is not None else r
                      for k, r in items.items()}
    return out


def fix_eps(stm, series):
    """OCR sometimes drops the decimal point in EPS (11.69 -> 1169). Repair a value by a power of
    ten when PSX's EPS (standalone) or the other EPS figures on the same line show the real size."""
    single, multi = _windows(series or [], "eps")
    psx_refs = single | multi
    out = {}
    for basis, items in (stm or {}).items():
        out[basis] = dict(items)
        r = items.get("EPS")
        if not r:
            continue
        r = dict(r)
        vals = {k: v for k, v in r.items() if v is not None}
        for k, v in vals.items():
            refs = psx_refs if basis == "Unconsolidated" else set()
            peers = [abs(x) for kk, x in vals.items() if kk != k and x not in (0, None) and abs(x) < abs(v) / 20]
            fixed = None
            for div in (100, 1000, 10):
                c = v / div
                if refs and any(_close(c, x, 0.03) for x in refs):
                    fixed = c; break
            if fixed is None and refs and any(_close(v, x, 0.03) for x in refs):
                continue
            if fixed is None and peers and float(v).is_integer() and abs(v) >= 100:
                med = sorted(peers)[len(peers) // 2]
                for div in (100, 1000, 10):
                    if med / 3 <= abs(v / div) <= med * 3:
                        fixed = v / div; break
            if fixed is not None:
                r[k] = round(fixed, 4)
        out[basis]["EPS"] = r
    return out


def sanitize_eps(stm, series):
    """For a verified document: unconsolidated EPS must agree with PSX (take PSX's figure for the
    quarter whose PAT matched); cumulative EPS must equal a sum of PSX quarters; consolidated EPS
    must be consistent with consolidated/standalone profit. Anything unconfirmed becomes None."""
    unc = (stm or {}).get("Unconsolidated") or {}
    pat, eps = unc.get("PAT") or {}, unc.get("EPS")
    if not eps:
        return stm
    eps = dict(eps)
    by_pat = {}
    for x in series:
        if x.get("pat") is not None:
            by_pat.setdefault(round(x["pat"], 1), x)
    ends = [series[i] for i in _ends(series)]
    def psx_q(v, prev=False):
        if v is None:
            return None
        for e in ends:
            if prev:
                y, qn = e["key"]
                cand = [x for x in series if tuple(x["key"]) == (y - 1, qn)]
            else:
                cand = [e]
            for x in cand:
                if _close(v, x.get("pat"), 0.015):
                    return x
        return None
    single, multi = _windows(series, "eps")
    for fk, pk in (("cur_q", "cur_q"), ("prev_q", "prev_q")):
        v = eps.get(fk)
        if v is None:
            continue
        q = psx_q(pat.get(pk), prev=(fk == "prev_q"))
        if q and q.get("eps") is not None:
            if not _close(v, q["eps"], 0.03):
                eps[fk] = q["eps"]          # PSX's EPS for the very quarter whose profit matched
        elif not any(_close(v, x, 0.03) for x in single):
            eps[fk] = None
    # profit per share, from the PSX-confirmed quarter: used to check EPS figures PSX can't confirm
    per_share = None
    if eps.get("cur_q") and pat.get("cur_q") and any(_close(eps["cur_q"], x, 0.03) for x in single):
        per_share = pat["cur_q"] / eps["cur_q"]
    for fk in ("cur_cum", "prev_cum", "prev_q"):
        v = eps.get(fk)
        if v is None or (fk != "prev_q" and single and any(_close(v, x, 0.03) for x in single | multi)):
            continue
        if fk == "prev_q" and v is not None and per_share is None:
            continue
        implied = pat.get(fk) / per_share if per_share and pat.get(fk) is not None else None
        if implied is not None and _close(v, implied, 0.12):
            continue                       # consistent with profit and share count
        if implied is None and fk != "prev_q" and not single:
            continue                       # nothing to check against
        eps[fk] = None
    out = {b: dict(items) for b, items in stm.items()}
    out["Unconsolidated"]["EPS"] = eps
    con = out.get("Consolidated") or {}
    ce, cp = con.get("EPS"), con.get("PAT") or {}
    if ce:
        ce = dict(ce)
        for fk in ("cur_q", "prev_q", "cur_cum", "prev_cum"):
            v, ue, up, cpv = ce.get(fk), eps.get(fk), pat.get(fk), cp.get(fk)
            if v is None:
                continue
            if None in (ue, up, cpv) or up == 0 or ue == 0:
                ce[fk] = None               # cannot be confirmed -> not shown
                continue
            expected = ue * cpv / up
            if expected == 0 or not (0.4 <= v / expected <= 2.5):
                ce[fk] = None
        con["EPS"] = ce
    return out


def sanitize_con(stm):
    """Consolidated figures can't be checked against PSX, so apply accounting sanity rules:
    group revenue >= half of standalone revenue, gross profit <= revenue, revenue not 0 or
    5x off last year. Failing values are hidden (None), never shown wrong."""
    con = (stm or {}).get("Consolidated")
    if not con:
        return stm
    unc = stm.get("Unconsolidated") or {}
    con = {k: dict(v) for k, v in con.items()}
    rev, urev, gp = con.get("Revenue"), unc.get("Revenue") or {}, con.get("Gross profit")
    pairs = (("cur_q", "prev_q"), ("cur_cum", "prev_cum"))
    if rev:
        for a, b in pairs:
            for f in (a, b):
                v, u = rev.get(f), urev.get(f)
                if v is not None and (v <= 0 or (u and u > 0 and v < 0.5 * u)):
                    rev[f] = None
            x, y = rev.get(a), rev.get(b)
            if x and y and not (0.2 <= x / y <= 5):
                rev[a] = rev[b] = None
    for item in ("Revenue", "PAT", "EPS", "PBT", "Gross profit"):
        cr, ur = con.get(item), unc.get(item) or {}
        if not cr:
            continue
        for a, b in pairs:
            x, y = cr.get(a), cr.get(b)
            ux, uy = ur.get(a), ur.get(b)
            if x is None or y in (None, 0):
                continue
            cy = (x - y) / abs(y)
            uyoy = (ux - uy) / abs(uy) if ux is not None and uy not in (None, 0) else None
            if abs(cy) > 3 and (uyoy is None or abs(cy - uyoy) > 1.5):
                cr[b] = None        # last-year comparative looks misread: don't show a bogus YoY
    if gp and rev:
        for f in ("cur_q", "prev_q", "cur_cum", "prev_cum"):
            if gp.get(f) is not None and rev.get(f) is not None and gp[f] > rev[f]:
                gp[f] = None
    out = dict(stm)
    out["Consolidated"] = con
    return out


def _rel(a, b):
    if a is None or b in (None, 0):
        return 9e9
    return abs(a - b) / abs(b)


def matched_end(series, pat):
    """The PSX quarter (among the latest two) that the document reports: closest PAT match,
    using both the quarter and the year-to-date figure."""
    best = None
    for x in series[-2:]:
        if pat.get("cur_q") is not None:
            err = _rel(pat.get("cur_q"), x.get("pat"))           # same tolerance as verification
        else:
            err = _rel(pat.get("cur_cum"), _fy_sum(series, *x["key"], "pat"))
        if err <= 0.015 and (best is None or err < best[0]):
            best = (err, x)
    return best[1] if best else None


def _q(series, y, qn):
    for x in series:
        if tuple(x["key"]) == (y, qn):
            return x
    return None


def _fy_sum(series, y, qn, key):
    vals = [(_q(series, y, j) or {}).get(key) for j in range(1, qn + 1)]
    return None if any(v is None for v in vals) else sum(vals)


def anchor_to_psx(stm, series):
    """Unconsolidated Revenue, PAT and EPS are published by PSX for every quarter. Once a document
    is verified, take those three lines straight from PSX (quarter, same quarter last year,
    year-to-date and last year's year-to-date), so they can never be misread."""
    unc = (stm or {}).get("Unconsolidated")
    if not unc or not series:
        return stm
    pat = unc.get("PAT") or {}
    end = matched_end(series, pat)
    if end is None:
        return stm
    y, qn = end["key"]
    has_q = any((unc.get(k) or {}).get("cur_q") is not None for k in ("PAT", "EPS", "Revenue"))
    has_c = any((unc.get(k) or {}).get("cur_cum") is not None for k in ("PAT", "EPS", "Revenue"))
    out = {b: {k: dict(v) for k, v in items.items()} for b, items in stm.items()}
    u = out["Unconsolidated"]
    for item, key in (("Revenue", "sales"), ("PAT", "pat"), ("EPS", "eps")):
        r = u.get(item) or {"cur_q": None, "prev_q": None, "cur_cum": None, "prev_cum": None}
        cq, pq = (_q(series, y, qn) or {}).get(key), (_q(series, y - 1, qn) or {}).get(key)
        cc, pc = _fy_sum(series, y, qn, key), _fy_sum(series, y - 1, qn, key)
        # PSX value where PSX has it; otherwise the report's own figure (the report's columns were
        # already verified against PSX, so its comparatives are reliable)
        def plausible(prev, cur):
            if prev is None or cur in (None, 0):
                return prev if cur is None else None
            if item == "EPS":
                return prev                    # already checked against profit per share in sanitize_eps
            ratio = abs(prev / cur)
            lo, hi = (0.2, 5) if item != "PAT" else (0.05, 20)
            return prev if lo <= ratio <= hi else None
        if has_q or not has_c:
            r["cur_q"] = cq if cq is not None else r.get("cur_q")
            r["prev_q"] = pq if pq is not None else plausible(r.get("prev_q"), r["cur_q"])
        if qn > 1 and has_c:
            r["cur_cum"] = cc if cc is not None else r.get("cur_cum")
            r["prev_cum"] = pc if pc is not None else plausible(r.get("prev_cum"), r["cur_cum"])
        if any(v is not None for v in r.values()):
            u[item] = r
    return out


def sanity_rows(stm):
    """Accounting sanity for every statement: revenue must be positive, gross profit can't exceed
    revenue. Values breaking these rules are hidden."""
    out = {}
    for b, items in (stm or {}).items():
        items = {k: dict(v) for k, v in items.items()}
        rev, gp = items.get("Revenue"), items.get("Gross profit")
        for f in ("cur_q", "prev_q", "cur_cum", "prev_cum"):
            if rev and rev.get(f) is not None and rev[f] <= 0:
                rev[f] = None
            if gp and gp.get(f) is not None and rev and rev.get(f) is not None and gp[f] > rev[f]:
                gp[f] = None
        # a comparison needs both sides: if one side was hidden, hide the other too
        for r in items.values():
            for a, c in (("cur_q", "prev_q"), ("cur_cum", "prev_cum")):
                if (r.get(a) is None) != (r.get(c) is None):
                    r[a] = r[c] = None
        out[b] = items
    return out


def calibrate(stm, series):
    """Returns (statements, check). Tries unit factors and a column swap so that the
    unconsolidated quarter PAT equals a PSX quarter and the cumulative PAT equals a sum of
    PSX quarters. check: 'verified', 'mismatch' or None (nothing to compare)."""
    if not (stm or {}).get("Unconsolidated") or not series:
        return sanity_rows(fix_eps(stm, series)), None
    first = None
    for variant in (stm, _swapped(stm)):
        for f in (1, 1e-3, 1e-6, 1e3, 1e-9):
            sc = _scaled(variant, f)
            sc = fix_eps(sc, series)
            r = _verify(sc.get("Unconsolidated") or {}, series)
            if r == "verified":
                return sanity_rows(sanitize_con(anchor_to_psx(sanitize_eps(sc, series), series))), "verified"
            first = first or r
    return sanity_rows(fix_eps(stm, series)), first or "mismatch"


def _ends(series):
    """Quarters a latest document may report: PSX's latest quarter, or the one before it."""
    return list(range(max(0, len(series) - 2), len(series)))


def _windows(series, key):
    """single = the end quarter's own value; multi = sums of consecutive quarters ending there
    (within one fiscal year: 2-4 quarters)."""
    single, multi = set(), set()
    for n in _ends(series):
        v = series[n].get(key)
        if v is not None:
            single.add(v)
        for k in (2, 3, 4):
            win = series[max(0, n - k + 1): n + 1]
            if len(win) == k and all(w.get(key) is not None for w in win):
                multi.add(sum(w[key] for w in win))
    return single, multi


def _verify(unc_stm, series):
    """'verified' when the quarter PAT equals PSX's latest quarter and the cumulative PAT equals
    the PSX quarters ending there (EPS used only when PAT is absent)."""
    for key, tol in (("PAT", 0.015), ("EPS", 0.03)):
        r = unc_stm.get(key) or {}
        q, c = r.get("cur_q"), r.get("cur_cum")
        if q is None and c is None:
            continue
        single, multi = _windows(series, key.lower())
        if not single:
            return None
        oks = []
        if q is not None:
            oks.append(any(_close(q, x, tol) for x in single))
        if c is not None:
            oks.append(any(_close(c, x, tol) for x in single | multi))
        return "verified" if oks and all(oks) else "mismatch"
    return None


_MONS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _period_end(lbl):
    """'Jul–Sep 2026' / 'Jul 2025–Mar 2026' -> (2026, 9)"""
    m = re.search(r"([A-Z][a-z]{2})\s*(\d{4})?\s*$", (lbl or "").split("–")[-1].strip())
    y = re.search(r"(\d{4})\s*$", lbl or "")
    if not m or not y or m.group(1) not in _MONS:
        return None
    return int(y.group(1)), _MONS.index(m.group(1)) + 1


def proofread(unc, con, check, g, psx_lbl, shares):
    """Last check of the headline figures before they are shown:
    - a report older than PSX's latest quarter is not shown as the latest: PSX's own figures are;
    - for the same quarter, PSX's published sales, profit and EPS win over figures read from a PDF;
    - an EPS that does not fit the quarter's profit (a year-to-date EPS beside a quarterly profit) is
      replaced by the quarter's own EPS worked out from profit and shares in issue."""
    gs, gp, ge = g.get("sales") or {}, g.get("pat") or {}, g.get("eps") or {}
    pm = ((psx_lbl or {}).get("latest") or {}).get("months")
    ly = ((psx_lbl or {}).get("ly") or {}).get("months")
    def psx_block():
        return {"rev": gs.get("cur"), "revYoY": gs.get("yoy"), "revLY": gs.get("prev_y"),
                "pat": gp.get("cur"), "patYoY": gp.get("yoy"), "patLY": gp.get("prev_y"),
                "eps": ge.get("cur"), "epsLY": ge.get("prev_y"), "epsYoY": ge.get("yoy"),
                "figures": f"PSX {g.get('latest_period')}", "period": pm, "cmpPeriod": ly, "source": "PSX"}
    if unc and pm and gp.get("cur") is not None and unc.get("period"):
        a, b = _period_end(pm), _period_end(unc["period"])
        if a and b and a > b:                       # PSX already has a newer quarter than the report read
            unc = psx_block()
            if con and _period_end(con.get("period")) != a:
                con = None
            check = "psx"
        elif unc.get("period") == pm and unc.get("figures") == "Quarter":
            fixed = []
            for k, blk in (("rev", gs), ("pat", gp), ("eps", ge)):
                v = blk.get("cur")
                if v is None:
                    continue
                cur = unc.get(k)
                bad = cur is None or (abs(v - cur) > 0.015 if k == "eps" else (cur == 0 or abs(v / cur - 1) > 0.015))
                if bad:
                    unc[k] = v
                    if blk.get("prev_y") is not None:
                        unc[k + "LY"] = blk["prev_y"]
                    unc[k + "YoY"] = _pct(unc[k], unc.get(k + "LY"))
                    fixed.append(k)
            if fixed:
                unc["psxFixed"] = fixed
    if unc and not pm and shares and unc.get("eps") and unc.get("pat"):
        f = unc["eps"] / (unc["pat"] * 1e6 / shares)          # no PSX figures to check against: units from EPS × shares
        for k in (1e-3, 1e-6):
            if 0.7 < f / k < 1.4:
                for x in ("rev", "revLY", "pat", "patLY"):
                    if isinstance(unc.get(x), (int, float)):
                        unc[x] = unc[x] * k
                break
    if unc and not pm and unc.get("eps") and unc.get("pat") and (unc["eps"] > 0) != (unc["pat"] > 0):
        unc = dict(unc, pat=None, patLY=None, patYoY=None)      # profit and EPS disagree in sign: a wrong line was read
    if con and unc and con.get("pat") and unc.get("pat") and not (0.02 < abs(con["pat"] / unc["pat"]) < 50):
        fit = next((k for k in (1e-3, 1e-6, 1e3) if 0.3 <= abs(con["pat"] * k / unc["pat"]) <= 3), None)
        con = {x: (v * fit if x in ("rev", "revLY", "pat", "patLY") and isinstance(v, (int, float)) else v) for x, v in con.items()} if fit else None
    if con and unc:                                             # group figures must be believable beside the company's
        if con.get("rev") and unc.get("rev") and con.get("period") == unc.get("period") and not (0.5 <= con["rev"] / unc["rev"] <= 60):
            con = dict(con, rev=None, revLY=None, revYoY=None)
        if con.get("eps") and unc.get("eps") and abs(unc["eps"]) > 0.2 and not (1 / 8 <= abs(con["eps"] / unc["eps"]) <= 8):
            con = dict(con, eps=None, epsLY=None, epsYoY=None)
    if unc and unc.get("figures") == "Quarter" and pm and unc.get("period") == pm and ge.get("cur") is None and shares and unc.get("eps") is not None and unc.get("pat") is not None:
        imp = unc["pat"] * 1e6 / shares
        if abs(imp) >= 0.01 and abs(unc["eps"] - imp) > 0.05 and abs(unc["eps"] / imp - 1) > 0.3:
            unc["eps"] = round(imp, 2)
            unc["epsLY"] = round(unc["patLY"] * 1e6 / shares, 2) if unc.get("patLY") is not None else None
            unc["epsYoY"] = _pct(unc["eps"], unc["epsLY"])
            unc["epsNote"] = "worked out from the quarter's profit and shares in issue"
    return unc, con, check


def _period_label(p):
    k, e = p.get("period_kind"), p.get("period_end")
    if not k and not e:
        return None
    try:
        e = dt.date.fromisoformat(e).strftime("%d %b %Y") if e else ""
    except ValueError:
        pass
    return f"{(k or '').title()} ended {e}".strip()


def _fill_checked(src, tgt):
    """A company-report reading may fill gaps only when it agrees with the figures already shown for the same period
    (money figures printed in rupees instead of thousands are scaled); otherwise it is not used."""
    money = ("rev", "revLY", "pat", "patLY")
    src = dict(src)
    for f in ("rev", "pat", "eps"):
        a, b = src.get(f), tgt.get(f)
        if a is None or b is None or b == 0:
            continue
        r = a / b
        if f != "eps" and abs(abs(r) - 1000) / 1000 < 0.03:
            src = {k: (v / 1000 if k in money and isinstance(v, (int, float)) else v) for k, v in src.items()}
            r /= 1000
        elif f != "eps" and abs(abs(r) - 1e-3) / 1e-3 < 0.03:
            src = {k: (v * 1000 if k in money and isinstance(v, (int, float)) else v) for k, v in src.items()}
            r *= 1000
        if not 0.97 <= r <= 1.03:
            return None                     # disagrees with a figure already shown: a different column or document
    rev, pat, eps = src.get("rev"), src.get("pat"), src.get("eps")
    if rev is not None and rev < 0.5:
        return None                         # revenue under Rs 0.5m: not read in the right unit
    if pat is not None and eps is not None and pat * eps < 0 and abs(pat) > 1:
        return None                         # profit and EPS of opposite sign
    if rev and pat is not None and not -20 < pat / rev < 3:
        return None
    return src


def _basis_summary(stm, basis):
    s = stm.get(basis) or {}
    if not s:
        return None
    rv, rvp, l1 = _best(s.get("Revenue"))
    pt, ptp, l2 = _best(s.get("PAT"))
    ep, epp, l3 = _best(s.get("EPS"))
    return {"rev": rv, "revYoY": _pct(rv, rvp), "revLY": rvp, "pat": pt, "patYoY": _pct(pt, ptp), "patLY": ptp,
            "eps": ep, "epsLY": epp, "epsYoY": _pct(ep, epp), "figures": l2 or l1 or l3}


def _chrono_grid(fin):
    """PSX grid -> oldest..newest lists."""
    if not fin or not fin.get("periods"):
        return None
    import kse100_tracker as k
    periods = fin["periods"]
    keys = [k.period_key(p) for p in periods]
    idx = list(range(len(periods)))
    if all(x is not None for x in keys):
        idx.sort(key=lambda i: keys[i])
    else:
        idx.reverse()  # PSX lists newest first
    out = {"periods": [periods[i] for i in idx]}
    for m in ("sales", "pat", "eps"):
        vals = fin.get(m) or []
        out[m] = [vals[i] if i < len(vals) else None for i in idx]
    return out


def _statement_rows(p):
    rows = {}
    for basis in ("Unconsolidated", "Consolidated"):
        s = (p.get("statements") or {}).get(basis)
        if not s:
            continue
        rows[basis] = []
        for it in ITEMS:
            r = s.get(it)
            if not r:
                continue
            rows[basis].append({"item": it, "curQ": r.get("cur_q"), "prevQ": r.get("prev_q"),
                                "yoyQ": _pct(r.get("cur_q"), r.get("prev_q")),
                                "curCum": r.get("cur_cum"), "prevCum": r.get("prev_cum"),
                                "yoyCum": _pct(r.get("cur_cum"), r.get("prev_cum"))})
    return rows


def _stale(label):
    """PSX's latest quarter more than ~9 months old -> flag (company hasn't filed recently)."""
    import re as _re, datetime as _dt
    m = _re.search(r"(\d{4})", label or "")
    if not m:
        return False
    return int(m.group(1)) < _dt.date.today().year - (0 if _dt.date.today().month > 9 else 1)


def _with_gaps(series):
    """Insert empty placeholders for quarters PSX doesn't publish, so charts never hide a gap."""
    if not series:
        return []
    out, by = [], {tuple(x["key"]): x for x in series}
    y, q = series[0]["key"]
    end = tuple(series[-1]["key"])
    while (y, q) <= end and len(out) < 40:
        out.append(by.get((y, q)) or {"key": [y, q], "label": f"Q{q} {y}", "sales": None, "pat": None,
                                        "eps": None, "derived": False, "missing": True})
        y, q = (y, q + 1) if q < 4 else (y + 1, 1)
    return out


def _fmt_date(iso):
    try:
        return _dt.date.fromisoformat(iso).strftime("%d %b %Y")
    except (TypeError, ValueError):
        return iso


def _stale_months(series, fy):
    """Latest PSX quarter ended more than 9 months ago -> stale."""
    if not series or not fy:
        return False
    ey, em = quarter_end(*series[-1]["key"], fy)
    today = _dt.date.today()
    return (today.year - ey) * 12 + (today.month - em) > 9


def _review_dividend(st):
    import re as _re
    for pt in st.get("review_points") or []:
        low = pt.lower()
        if "dividend" in low and _re.search(r"declar|announc|approv|recommend|pleased", low):
            rs = _re.search(r"(?:rs\.?|pkr|rupees?)\s*(\d+(?:\.\d+)?)", pt, _re.I)
            pc = _re.search(r"(\d+(?:\.\d+)?)\s*%", pt)
            kind = "Final" if "final" in low else "Interim" if "interim" in low else ""
            parts = ([f"Rs {float(rs.group(1)):g} per share"] if rs else []) + ([f"{float(pc.group(1)):g}%"] if pc else [])
            if parts:
                return f"{(kind + ' cash dividend').strip().capitalize()}: " + " (".join(parts) + (")" if len(parts) > 1 else "")
    return None


def _why_fields(st, res, verified_stm, dp=None):
    """Reasons (management), one-off items and numeric drivers for a company."""
    reasons, oneoffs = res.get("reasons") or [], res.get("one_offs") or []
    if not reasons and st.get("review_url"):
        rep = (st.get("history") or {}).get(st["review_url"]) or {}
        reasons, oneoffs = rep.get("reasons") or [], oneoffs or rep.get("one_offs") or []
    # re-check stored items with the strict one-off rules
    import kse100_tracker as _k
    year = _dt.date.today().year
    oneoffs = [dict(o, tag=_k.one_off_tag(o["text"], year)) for o in oneoffs if _k.one_off_tag(o["text"], year)]
    nd = numeric_drivers(verified_stm, st.get("sector")) if verified_stm else None
    if nd and dp:
        if nd["basis"] == "quarter":
            nd["basisLabel"] = f"{dp['curQ']} compared with {dp['prevQ']}"
        elif dp.get("curCum"):
            nd["basisLabel"] = f"{dp['curCum']} compared with {dp['prevCum']}"
    top = [i for i in (nd or {}).get("items", []) if i.get("effect") is not None][:2]
    short = ", ".join(f"{i['label']} {'+' if i['effect'] > 0 else '−'}{_fmt_m(i['effect'])}" for i in top) or \
            ", ".join(r["topic"] for r in reasons[:2]) or None
    flags = (nd or {}).get("flags", [])
    src = res if res.get("reasons") else ((st.get("history") or {}).get(st.get("review_url") or "") or {})
    sp = doc_periods(src) if src else None
    reasons_src = None
    if reasons or oneoffs:
        reasons_src = (f"Directors' review in the report for the {('quarter' if src.get('period_kind') == 'quarter' else (src.get('period_kind') or 'period'))} "
                       f"ended {sp['end']}" if sp else "Directors' review") + (f", filed {_fmt_date(src.get('date'))}" if src.get("date") else "")
    # profit direction this quarter (PSX's own figures)
    gp = (st.get("grid") or {}).get("pat") or {}
    d_now = (gp["cur"] - gp["prev_y"]) if gp.get("cur") is not None and gp.get("prev_y") is not None else (nd or {}).get("dPat")
    return {"why": short, "whyPeriod": (nd or {}).get("basisLabel"), "reasonsSource": reasons_src,
            "reasonText": _company_reason(st, src, reasons, d_now),
            "driverText": _driver_text(nd, d_now) or _psx_text(st),
            "oneOff": bool(oneoffs or flags),
            "oneOffNote": (flags[0] if flags else (oneoffs[0]["text"] if oneoffs else None)),
            "reasons": reasons, "oneOffs": oneoffs, "drivers": nd}


_GOOD = {"Gross profit": ("higher gross profit", "lower gross profit"), "Taxation": ("a lower tax charge", "a higher tax charge"),
         "Finance cost": ("lower finance cost", "higher finance cost"), "Other income": ("higher other income", "lower other income"),
         "Other expenses": ("lower other expenses", "higher other expenses"), "Provisions": ("lower provisions / reversals", "higher provisions"),
         "Net interest income": ("higher net interest income", "lower net interest income"),
         "Associates": ("a bigger share of associates' profit", "a smaller share of associates' profit"),
         "Operating expenses": ("lower operating expenses", "higher operating expenses"),
         "Non-interest income": ("higher fee and other income", "lower fee and other income")}


def _driver_text(nd, d_pat):
    """One plain sentence from the statement: what pushed profit up or down, in rupees."""
    if not nd:
        return None
    items = [i for i in nd.get("items", []) if i.get("effect") is not None and i.get("label") in _GOOD]
    if not items:
        return None
    d = d_pat if d_pat is not None else sum(i["effect"] for i in items)
    def words(i):
        return f"{_GOOD[i['label']][0 if i['effect'] > 0 else 1]} ({'+' if i['effect'] > 0 else '−'}{_fmt_m(i['effect'])})"
    with_ = sorted([i for i in items if (i["effect"] > 0) == (d >= 0)], key=lambda i: -abs(i["effect"]))[:2]
    against = sorted([i for i in items if (i["effect"] > 0) != (d >= 0)], key=lambda i: -abs(i["effect"]))[:1]
    if not with_:
        return None
    t = f"Profit {'rose' if d >= 0 else 'fell'} mainly because of " + " and ".join(words(i) for i in with_)
    if against and abs(against[0]["effect"]) >= 0.15 * abs(with_[0]["effect"]):
        t += f", partly offset by {words(against[0])}"
    gm = next((i for i in nd.get("items", []) if i.get("label") == "Gross margin" and i.get("text")), None)
    nums = [float(x) for x in re.findall(r"(-?\d+(?:\.\d+)?)%", (gm or {}).get("text") or "")]
    if gm and len(nums) >= 2 and abs(nums[0] - nums[1]) > 15:
        gm = None                          # a jump this large usually means the figures were misread
    t += "." + (f" {gm['text']}" if gm else "")
    if nd.get("basis") == "year-to-date":
        t += " (Year-to-date figures; the report gives no separate quarter.)"
    return t


def _psx_text(st):
    """When the report could not be read: what PSX's quarterly sales and profit figures imply."""
    g = st.get("grid") or {}
    s, p = (g.get("sales") or {}).get("yoy"), (g.get("pat") or {}).get("yoy")
    pc, pl = (g.get("pat") or {}).get("cur"), (g.get("pat") or {}).get("prev_y")
    if s is None or p is None or pc is None or pl is None or pl <= 0 or pc <= 0:
        return None
    noun = "income" if re.search(r"bank|modaraba|insurance|invest", st.get("sector") or "", re.I) else "sales"
    sw = f"{noun} {'up' if s >= 0 else 'down'} {abs(s) * 100:.0f}%"
    pw = f"profit {'up' if p >= 0 else 'down'} {abs(p) * 100:.0f}%"
    if s >= 0 and p < s - 0.05:
        why = f"so costs, finance charges or tax grew faster than {noun}"
    elif p > s + 0.05:
        why = "so margins improved or costs, finance charges or tax fell"
    else:
        why = f"so profit moved roughly in line with {noun}"
    return f"PSX figures: {sw}, {pw}, {why}."


def _company_reason(st, src, reasons, d_pat, n=2):
    """Up to two sentences in which the company explains the change, matching its direction."""
    import kse100_tracker as _k
    pool = list((src or {}).get("explain") or [])
    if not pool:                          # reports read before explanations were stored
        txt = "DIRECTORS' REVIEW\n" + "\n".join([r["text"] for r in reasons] + list(st.get("review_points") or []))
        pool = _k.profit_explanations(txt)
    want = "up" if (d_pat or 0) >= 0 else "down"
    other = "down" if want == "up" else "up"
    # a quote pointing the other way misleads: drop it if it is about profit, or (for a fall) if it only describes growth
    own = set(re.findall(r"[a-z]{3,}", (st.get("name") or "").lower())) - {"limited", "company", "the", "pakistan", "corporation"}
    def other_entity(t):                  # "Power Cement Limited reported…" in a holding company's review
        m = re.match(r"\s*((?:[A-Z][\w&.'-]*\s+){1,5})(Limited|Ltd\.?|plc|Inc\.?)\b", t)
        return bool(m) and not (set(re.findall(r"[a-z]{3,}", m.group(1).lower())) & own)
    pool = [e for e in pool if not other_entity(e["text"])]
    pool = [e for e in pool if not (e["dir"] == other and (want == "down" or re.search(r"\b(profit|earnings)\b", e["text"], re.I)))]
    for e in pool:
        e["_s"] = e["score"] + (2 if e["dir"] == want else 0 if e["dir"] == "mixed" else -2)
    uniq, seen = [], set()
    for e in sorted(pool, key=lambda e: -e["_s"]):
        k = re.sub(r"\W+", "", e["text"].lower())[-120:]
        if k not in seen:
            seen.add(k); uniq.append(e)
    best = uniq[:n]                       # most relevant first
    def tidy(t):
        t = re.sub(r"^(DIRECTORS['’]? REVIEW|Directors['’]? Review)\s*", "", t)
        t = re.sub(r"\s*\b(Directors['’]?\s+(Review|Report)|Quarterly\s+Report|Half[-\s]Yearly\s+Report|Annual\s+Report)\b[^.“”]{0,45}?\b20\d\d(?:[-–]\d\d(?:\d\d)?)?\b", "", t)
        return re.sub(r"\s{2,}", " ", t).strip()
    out = [tidy(e["text"]) for e in best if e["_s"] >= 3]
    return [t if len(t) <= 300 else t[:297].rsplit(" ", 1)[0] + "…" for t in out] or None


def relabel_group(stm, check, st):
    """A group's report where only one profit-or-loss statement was read and it does not match PSX's
    company-only figures: that statement is the group (consolidated) one under the wrong heading."""
    stm = stm or {}
    if check != "mismatch" or not stm.get("Unconsolidated") or stm.get("Consolidated"):
        return stm, False
    if not any(((h or {}).get("statements") or {}).get("Consolidated") for h in (st.get("history") or {}).values()):
        return stm, False
    u = _basis_summary(stm, "Unconsolidated") or {}
    gp = (((st.get("grid") or {}).get("pat")) or {}).get("cur")
    if not (gp and u.get("pat") and 0.2 < abs(u["pat"] / gp) < 20):
        return stm, False
    return {"Consolidated": stm["Unconsolidated"]}, True


_CLASS_RE = re.compile(r"\b(pref(erence)?|non[- ]?voting|right|convt|convertible|class [ab]|ordinary shares|nv)\b|\(pref\)|\(r\d?\)|\d+(\.\d+)?%", re.I)


def _issuers(rows, details):
    """Preference, non-voting and rights lines (ASLPS, ANLNV, ZALR...) have no reports of their own: they belong to the
    listed company that issued them. Returns {class symbol: issuer symbol} for lines without results of their own."""
    norm = lambda n: [w for w in re.sub(r"[^a-z0-9 ]", " ", (n or "").lower()).split()
                      if w not in {"limited", "ltd", "company", "co", "the", "pakistan", "pvt"}]
    with_res = {r["sym"]: norm(r["name"]) for r in rows if (details.get(r["sym"]) or {}).get("results")}
    out = {}
    for r in rows:
        sym, name = r["sym"], r.get("name") or ""
        if (details.get(sym) or {}).get("results"):
            continue
        if not (_CLASS_RE.search(name) or re.search(r"(PS|CPS|NV|PRS|R\d?|C)$", sym)):
            continue
        w = [x for x in norm(_CLASS_RE.sub(" ", name)) if not x.isdigit()][:2]
        cands = [p for p, pw in with_res.items() if p != sym and w and pw[:len(w)] == w]
        cands.sort(key=lambda p: (not sym.startswith(p), -len(p)))
        if cands and (sym.startswith(cands[0]) or len(w) >= 2):
            out[sym] = cands[0]
    return out


def _lines_for(p, cp):
    """Every statement line under the company's own wording, given the same unit, column order and basis
    as the checked figures (found by matching a key figure in the raw and the checked statements)."""
    raw, cal, L = p.get("statements") or {}, cp.get("statements") or {}, p.get("lines") or {}
    out = {}
    for b, items in cal.items():
        done = False
        for rb in raw:
            if not L.get(rb):
                continue
            for it in ("PAT", "PBT", "Revenue"):
                c, r = (items.get(it) or {}), (raw[rb].get(it) or {})
                for f in (1, 1e-3, 1e-6, 1e3, 1e-9):
                    for sw in (False, True):
                        a = (r.get("cur_cum"), r.get("cur_q")) if sw else (r.get("cur_q"), r.get("cur_cum"))
                        tgt = (c.get("cur_q"), c.get("cur_cum"))
                        pairs = [(x, y) for x, y in zip(a, tgt) if x is not None and y is not None]
                        if pairs and all(abs(x * f - y) <= max(abs(y) * 0.002, 0.01) for x, y in pairs):
                            def tf(l):
                                g = 1 if l.get("ps") else f
                                q, pq, cu, pc = l.get("cur_q"), l.get("prev_q"), l.get("cur_cum"), l.get("prev_cum")
                                if sw:
                                    q, pq, cu, pc = cu, pc, q, pq
                                m = lambda v: None if v is None else v * g
                                return {"label": l.get("label"), "ps": bool(l.get("ps")), "curQ": m(q), "prevQ": m(pq), "curCum": m(cu), "prevCum": m(pc)}
                            out[b] = [tf(l) for l in L[rb]]
                            done = True
                            break
                    if done: break
                if done: break
            if done: break
    return out


def calib_doc(p, st):
    stm, check = calibrate(p.get("statements") or {}, st.get("series") or [])
    stm, moved = relabel_group(stm, check, st)
    return dict(p, statements=stm, _check="relabelled" if moved else check)


# ---------------------------------------------------------------- periods in plain words
import datetime as _dt
import re as _re
_MON = {m: i for i, m in enumerate("january february march april may june july august september october "
                                    "november december".split(), 1)}
_ABBR = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_KIND_MONTHS = {"quarter": 3, "half year": 6, "nine months": 9, "year": 12}


def months_label(end_year, end_month, n):
    """'Jul–Sep 2026', 'Jan–Sep 2026', 'Jul 2025–Jun 2026'."""
    sm, sy = end_month - n + 1, end_year
    while sm <= 0:
        sm += 12
        sy -= 1
    if n == 1:
        return f"{_ABBR[end_month]} {end_year}"
    if sy == end_year:
        return f"{_ABBR[sm]}–{_ABBR[end_month]} {end_year}"
    return f"{_ABBR[sm]} {sy}–{_ABBR[end_month]} {end_year}"


def quarter_end(y, qn, fy_end):
    """PSX fiscal quarter (FY y, quarter qn) -> (year, month) the quarter ends in."""
    m, yy = fy_end - 3 * (4 - qn), y
    while m <= 0:
        m += 12
        yy -= 1
    return yy, m


def fy_name(y, qn, fy_end):
    if fy_end == 12:
        return f"Q{qn} {y}"
    return f"Q{qn} FY{str(y)[2:]} (year to {_ABBR[fy_end]} {y})"


# year-ends checked by hand on PSX's "Financial Reports" list, for companies with no recent filings to read
FY_END_KNOWN = {"KEL": 6}      # K-Electric: quarterly reports end Sep/Dec/Mar, annual report for the year to June


def fy_end_month(st, res, series, sym=None):
    """Company's financial year-end month: from verified figures, from 'year ended' titles,
    or from an annual document. None if unknown."""
    if (sym or "").upper() in FY_END_KNOWN:
        return FY_END_KNOWN[sym.upper()]
    pe = res.get("period_end") if res else None
    pat = (((res or {}).get("statements") or {}).get("Unconsolidated") or {}).get("PAT") or {}
    if pe and series:
        d = _dt.date.fromisoformat(pe)
        x = matched_end(series, pat)
        if x:
            return ((d.month + 3 * (4 - x["key"][1]) - 1) % 12) + 1
    for p in (st.get("history") or {}).values():
        if p.get("period_kind") == "year" and p.get("period_end"):
            return _dt.date.fromisoformat(p["period_end"]).month
    for a in st.get("announcements") or []:
        m = _re.search(r"(?<!half )(?<!half-)(?<!six months )\b(?:financial\s+)?year\s+ended\s*[-–:]?\s*(?:on\s+)?"
                       r"(?:\d{1,2}(?:st|nd|rd|th)?\s+)?([A-Za-z]+)", a.get("title") or "", _re.I)
        if m and m.group(1).lower() in _MON and not _re.search(r"half|six\s+months|quarter", (a.get("title") or "")[:m.start()], _re.I):
            return _MON[m.group(1).lower()]
    if pe and series:
        d = _dt.date.fromisoformat(pe)
        return ((d.month + 3 * (4 - series[-1]["key"][1]) - 1) % 12) + 1
    # no report could be read: a results filing's "period ended <Month> <day>, <year>" matched to PSX's latest quarter
    if series:
        q = series[-1]["key"][1]
        for a in st.get("announcements") or []:
            m = _re.search(r"(?:period|quarter|half[-\s]year|nine\s+months|months)\s+ended\s*(?:on\s+)?(?:\d{1,2}(?:st|nd|rd|th)?\s+)?"
                           r"([A-Za-z]+)\s*(?:\d{1,2})?,?\s*(\d{4})", a.get("title") or "", _re.I)
            if not m or m.group(1).lower() not in _MON or not a.get("date"):
                continue
            mon, yr = _MON[m.group(1).lower()], int(m.group(2))
            filed = _dt.date.fromisoformat(a["date"])
            if 0 <= (filed - _dt.date(yr, mon, 28)).days <= 120:      # a filing for PSX's latest quarter
                return ((mon + 3 * (4 - q) - 1) % 12) + 1
            break
    return None


def series_labels(series, fy_end):
    """Plain-words label for every PSX quarter."""
    out = []
    for x in series:
        y, qn = x["key"]
        if fy_end:
            ey, em = quarter_end(y, qn, fy_end)
            out.append({"months": months_label(ey, em, 3), "fq": fy_name(y, qn, fy_end),
                        "short": f"{_ABBR[em - 2 if em > 2 else em + 10]}–{_ABBR[em]} {str(ey)[2:]}"})
        else:
            out.append({"months": f"{x['label']} (PSX label)", "fq": x["label"], "short": x["label"]})
    return out


def doc_periods(p):
    """Plain-words periods of a document's four columns."""
    kind, pe = p.get("period_kind"), p.get("period_end")
    if not pe:
        return None
    d = _dt.date.fromisoformat(pe)
    n = _KIND_MONTHS.get(kind or "", None)
    out = {"curQ": months_label(d.year, d.month, 3), "prevQ": months_label(d.year - 1, d.month, 3),
           "end": d.strftime("%d %b %Y")}
    if n and n > 3:
        out["curCum"] = months_label(d.year, d.month, n)
        out["prevCum"] = months_label(d.year - 1, d.month, n)
        out["cumName"] = {6: "6 months", 9: "9 months", 12: "full year"}[n]
    return out


EXPENSE_LINES = ("Other expenses", "Finance cost", "Taxation", "Provisions")
DRIVER_LINES = ("Gross profit", "Other income", "Other expenses", "Finance cost", "Associates", "Provisions", "Taxation")


def _fmt_m(v):
    a = abs(v)
    return f"Rs {a/1000:,.1f}bn" if a >= 1000 else f"Rs {a:,.0f}m"


def numeric_drivers(stm, sector=None):
    """What the (verified, unconsolidated) statement itself shows about the profit change:
    gross margin, effective tax rate and each line's contribution to the change in profit."""
    u = (stm or {}).get("Unconsolidated") or {}
    pat = u.get("PAT") or {}
    for cur, prev, basis in (("cur_q", "prev_q", "quarter"), ("cur_cum", "prev_cum", "year-to-date")):
        if pat.get(cur) is not None and pat.get(prev) is not None:
            break
    else:
        return None
    pc, pp = pat[cur], pat[prev]
    d_pat = pc - pp
    rev = u.get("Revenue") or {}
    rc, rp = rev.get(cur), rev.get(prev)
    scale = max(abs(x) for x in (rc, rp, pc, pp) if x is not None) or 1
    items, flags = [], []

    gp = u.get("Gross profit") or {}
    if gp.get(cur) is not None and gp.get(prev) is not None and rc and rp and rc > 0 and rp > 0:
        mc, mp = gp[cur] / rc * 100, gp[prev] / rp * 100
        if 0 < mc < 100 and 0 < mp < 100 and abs(mc - mp) >= 1:
            items.append({"label": "Gross margin", "effect": None, "share": None,
                          "text": f"Gross margin {'improved' if mc > mp else 'narrowed'} from {mp:.1f}% to {mc:.1f}%."})
    effects = []
    lines = list(DRIVER_LINES)
    fc = u.get("Finance cost") or {}
    is_bank_like = (not (gp.get(cur) is not None)) and rc and rp and fc.get(cur) is not None and fc.get(prev) is not None \
        and abs(fc[cur]) > 0.3 * abs(rc)
    if is_bank_like:
        # banks / lenders: the core driver is net interest income = interest earned - interest expensed
        nii_c, nii_p = rc - abs(fc[cur]), rp - abs(fc[prev])
        effects.append(("Net interest income", nii_c - nii_p, nii_c, nii_p))
        lines = [l for l in lines if l not in ("Finance cost", "Gross profit")]
        if nii_c > 0 and nii_p > 0 and rc > 0 and rp > 0:
            items.append({"label": "Interest spread", "effect": None, "share": None,
                          "text": f"Net interest income was {nii_c / rc * 100:.0f}% of interest earned, "
                                  f"compared with {nii_p / rp * 100:.0f}% a year earlier."})
    for line in lines:
        r = u.get(line) or {}
        c, p_ = r.get(cur), r.get(prev)
        if c is None or p_ is None or max(abs(c), abs(p_)) > 3 * scale:
            continue
        if line in EXPENSE_LINES and c >= 0 and p_ >= 0:
            effect = -(c - p_)               # expense printed without brackets: higher = worse
        else:
            effect = c - p_                  # income, or expense printed in brackets (negative)
        if abs(effect) < 0.02 * max(abs(pp), abs(pc), 1):
            continue
        effects.append((line, effect, c, p_))
    effects.sort(key=lambda e: -abs(e[1]))
    residual = d_pat - sum(e[1] for e in effects)
    for line, effect, c, p_ in effects[:5]:
        mag_c, mag_p = abs(c), abs(p_)
        pct_chg = (mag_c - mag_p) / mag_p * 100 if mag_p else None
        if line in EXPENSE_LINES:
            word = "rose" if mag_c > mag_p else "fell"
        else:
            word = "rose" if c > p_ else "fell"
        share = effect / abs(d_pat) if d_pat else None
        pc_txt = f" {abs(pct_chg):.0f}%" if pct_chg is not None and abs(pct_chg) < 1000 else ""
        impact = f"{'adding' if effect > 0 else 'taking'} {_fmt_m(effect)} {'to' if effect > 0 else 'from'} profit"
        if (c < 0) != (p_ < 0) and c != 0 and p_ != 0:
            # sign changed: describe as a swing between a charge (negative) and a credit (positive)
            names = {"Provisions": ("a provision charge", "a net provision reversal"),
                     "Taxation": ("a tax charge", "a tax credit"),
                     "Associates": ("a loss from associates", "a profit from associates"),
                     "Other income": ("a net expense", "income"),
                     "Other expenses": ("an expense", "a net credit"),
                     "Finance cost": ("a finance cost", "a net finance income"),
                     "Gross profit": ("a gross loss", "a gross profit")}.get(line, ("a negative figure", "a positive figure"))
            frm = names[0] if p_ < 0 else names[1]
            to = names[0] if c < 0 else names[1]
            txt = f"{line} swung from {frm} of {_fmt_m(p_)} to {to} of {_fmt_m(c)}, {impact}"
        else:
            txt = f"{line} {word}{pc_txt} ({_fmt_m(mag_p)} → {_fmt_m(mag_c)}), {impact}"
        if share is not None and abs(d_pat) > 0.02 * max(abs(pp), 1):
            if abs(share) <= 1:
                txt += f" (about {abs(share)*100:.0f}% of the total profit change of {'+' if d_pat > 0 else '−'}{_fmt_m(d_pat)})"
            else:
                txt += (f" (more than the total profit change of {'+' if d_pat > 0 else '−'}{_fmt_m(d_pat)}; "
                        f"other lines moved the other way)")
        items.append({"label": line, "effect": effect, "share": share, "text": txt + "."})

    if effects and d_pat and abs(residual) > 0.25 * abs(d_pat) and abs(residual) > 0.02 * max(abs(pp), 1):
        bank = is_bank_like or bool(re.search(r"bank|modaraba|leasing|invest", sector or "", re.I))
        what = ("net interest income and other bank lines not read separately from the report" if bank and not is_bank_like
                else "other income/expense lines of the bank not read separately" if bank else
                "lines not read separately (e.g. distribution and administrative expenses, other charges)")
        items.append({"label": "Other lines", "effect": None, "share": None,
                      "text": f"The remaining {'+' if residual > 0 else '−'}{_fmt_m(residual)} of the profit change "
                              f"came from {what}."})
    pbt = u.get("PBT") or {}
    tax = u.get("Taxation") or {}
    if pbt.get(cur) and pbt.get(prev) and tax.get(cur) is not None and tax.get(prev) is not None and pbt[cur] > 0 and pbt[prev] > 0:
        tc, tp = abs(tax[cur]) / pbt[cur] * 100, abs(tax[prev]) / pbt[prev] * 100
        if tc < 80 and tp < 80 and abs(tc - tp) >= 3:
            items.append({"label": "Effective tax rate", "effect": None, "share": None,
                          "text": f"Effective tax rate {'rose' if tc > tp else 'fell'} from {tp:.0f}% to {tc:.0f}%."})
            if abs(tc - tp) >= 10:
                flags.append(f"Tax rate moved sharply ({tp:.0f}% → {tc:.0f}%): often a one-off such as super tax, "
                             f"prior-year tax or a deferred-tax adjustment.")
    # one-off style patterns in the numbers
    gpe = next((e for e in effects if e[0] in ("Gross profit", "Net interest income")), None)
    core_share = (gpe[1] / d_pat) if (gpe and d_pat) else 0     # >= 0.5: core business drove the change
    for line, effect, c, p_ in effects:
        share = effect / abs(d_pat) if d_pat else 0
        if line in ("Other income", "Associates", "Provisions") and d_pat and abs(share) >= 0.5 and core_share < 0.5 and \
                abs(effect) >= 0.1 * max(abs(pp), 1) and (effect > 0) == (d_pat > 0):
            what = {"Other income": "other income", "Associates": "its share of associates' results",
                    "Provisions": "lower provisions / provision reversals"}[line]
            core_name = gpe[0].lower() if gpe else "gross profit"
            flags.append(f"Profit {'rose' if d_pat > 0 else 'fell'} by {_fmt_m(d_pat)}, and {what} accounted for "
                         f"{_fmt_m(effect)} of that{'' if abs(share) <= 1 else ' (more than the whole change)'}, "
                         f"while {core_name} {'did not drive it' if core_share <= 0 else 'drove only part of it'}. "
                         f"Check whether this is a one-off.")
    if gpe and pp and abs(d_pat / pp) > 0.3 and (gpe[1] > 0) != (d_pat > 0):
        flags.append(f"Profit {'rose' if d_pat > 0 else 'fell'} although gross profit {'fell' if gpe[1] < 0 else 'rose'}: "
                     f"the change came from below the gross-profit line.")
    if pp and pc and (pp < 0) != (pc < 0):
        flags.append(f"Swung from a {'loss' if pp < 0 else 'profit'} to a {'profit' if pc > 0 else 'loss'} versus last year.")
    if not items and not flags:
        return None
    return {"basis": basis, "items": items, "flags": flags}


def _write(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str), encoding="utf-8")
    os.replace(tmp, path)


MODE_OVERRIDE = None                       # set by the scraper when it builds both public and private data


def _portal_mode():
    if MODE_OVERRIDE:
        return MODE_OVERRIDE
    import kse100_tracker as _k
    return _k.portal_mode()


INDEX_LABEL = {"KSE100": "KSE-100", "KSE100PR": "KSE-100 (price return)", "ALLSHR": "KSE All Share", "KSE30": "KSE-30",
               "KMI30": "KMI-30", "BKTI": "Banks Tradable", "OGTI": "Oil & Gas Tradable", "KMIALLSHR": "KMI All Share",
               "PSXDIV20": "PSX Dividend 20", "UPP9": "UBL Pakistan Enterprise", "NITPGI": "NIT Pakistan Gateway",
               "NBPPGI": "NBP Pakistan Growth", "MZNPI": "Meezan Pakistan", "JSMFI": "JS Momentum Factor",
               "ACI": "Alfalah Consumer", "JSGBKTI": "JS Global Banking Tradable", "HBLTTI": "HBL Total Treasury",
               "MII30": "Mahaana Islamic 30"}


def write_site_data(state, out_dir: Path):
    out_dir = Path(out_dir)
    comps = state.get("companies", {})
    cons = state.get("constituents") or [{"symbol": s} for s in comps]
    kse_set = {c["symbol"] for c in cons}
    uni = state.get("universe") or [dict(c, kse=True, idx=["KSE100"]) for c in cons]
    cinfo = {c["symbol"]: c for c in uni}
    for c in cons:                                  # KSE-100 figures (weights, index points) take precedence
        cinfo[c["symbol"]] = {**cinfo.get(c["symbol"], {}), **{k: v for k, v in c.items() if v is not None}}
    cname = {s: c.get("name") for s, c in cinfo.items()}
    order = [c["symbol"] for c in sorted(cons, key=lambda c: -(c.get("weight") or 0))]
    order += [c["symbol"] for c in uni if c["symbol"] not in kse_set]     # then every other listed share

    rows, details = [], {}
    try:                                   # figures read from companies' own reports for gaps (scraper/fill_fin.py)
        FILL = json.loads((Path(__file__).resolve().parent.parent / "data" / "fin_fill.json").read_text(encoding="utf-8"))
    except Exception:
        FILL = {}
    for sym in order:
        st = comps.get(sym, {})
        hist = st.get("history", {})
        res = hist.get(st.get("latest_result_url") or "", {})
        g = st.get("grid") or {}
        stm0 = dict(res.get("statements") or {})
        gp0 = ((g.get("pat") or {}).get("cur"))
        pq = lambda b: ((stm0.get(b) or {}).get("PAT") or {}).get("cur_q")
        if gp0 and pq("Consolidated") and pq("Unconsolidated") and abs(pq("Consolidated") / gp0 - 1) < 0.005 \
                and abs(pq("Unconsolidated") / gp0 - 1) > 0.02:
            stm0["Unconsolidated"], stm0["Consolidated"] = stm0["Consolidated"], stm0["Unconsolidated"]   # labels swapped: PSX's company profit is in the other table
        gs0 = ((g.get("sales") or {}).get("cur"))
        ur0 = ((stm0.get("Unconsolidated") or {}).get("Revenue") or {})
        if gs0 and ur0.get("cur_q") is None and ur0.get("cur_cum") and abs(ur0["cur_cum"] / gs0 - 1) < 0.03:
            # a single pair of columns that is in fact the quarter (its revenue is PSX's quarterly sales)
            stm0 = {b: {n: (dict(r, cur_q=r.get("cur_cum"), prev_q=r.get("prev_cum"), cur_cum=None, prev_cum=None)
                            if isinstance(r, dict) and r.get("cur_q") is None else r) for n, r in (v or {}).items()}
                    for b, v in stm0.items()}
        stm, check = calibrate(stm0, st.get("series") or [])
        res = dict(res, statements=stm)
        unc, con = _basis_summary(stm, "Unconsolidated"), _basis_summary(stm, "Consolidated")
        stm, moved = relabel_group(stm, check, st)
        if moved:
            res = dict(res, statements=stm)
            con, unc = _basis_summary(stm, "Consolidated"), None
            con["relabelled"] = True
        if check == "mismatch" and g.get("pat") and not (con or {}).get("relabelled"):
            gs = (g.get("sales") or {}).get("cur")
            gp = (g.get("pat") or {}).get("cur")
            lines_up = bool(unc and unc.get("rev") and gs and unc.get("figures") == "Quarter" and abs(unc["rev"] / gs - 1) < 0.03)
            company_read = bool(unc and unc.get("rev") and gs and 0.5 < unc["rev"] / gs < 2)
            if not company_read and con and con.get("figures") == "Quarter" and con.get("rev") and gs and con["rev"] / gs >= 0.9 \
                    and con.get("pat") and gp and 0.2 < abs(con["pat"] / gp) < 20:
                lines_up = True            # only the group statement was read, and it is in line with PSX's company figures
            unc = None                     # PSX's own figures are shown for the company
            if not lines_up:
                con = None                 # PDF layout not read reliably: never show doubtful group figures
            # (when the company's revenue in the PDF matches PSX's, the statement was read in the right columns,
            #  so its group figures are kept even though profit differs from PSX's)
        ref_k = "pat" if con and unc and con.get("pat") and unc.get("pat") else "rev"
        if con and unc and con.get(ref_k) and unc.get(ref_k) and abs(con[ref_k] / unc[ref_k]) > 300:
            for f_ in (1e-3, 1e-6):        # group statement printed in rupees while the company's is in thousands
                if 0.3 <= abs(con[ref_k] * f_ / unc[ref_k]) <= 30:
                    con = {k: (v * f_ if k in ("rev", "revLY", "pat", "patLY") and isinstance(v, (int, float)) else v) for k, v in con.items()}
                    break
        if con and unc and con.get("pat") and unc.get("pat") and not (0.02 < abs(con["pat"] / unc["pat"]) < 50):
            con = None                     # consolidated figures implausible against standalone
        if con and unc and con.get("rev") and unc.get("rev") and con.get("figures") == unc.get("figures") and not (0.9 <= con["rev"] / unc["rev"] <= 30):
            con = dict(con, rev=None, revLY=None, revYoY=None)   # group revenue below the company's own: a different line was read
            if con.get("pat") is None:
                con = None
        if con is None or con.get("pat") is None:                    # group figures for the same period from another document (report after the results notice)
            for p_ in sorted(hist.values(), key=lambda x: x.get("date") or "", reverse=True):
                if p_ is res or p_.get("period_end") != res.get("period_end") or not (p_.get("statements") or {}).get("Consolidated"):
                    continue
                s2, ck2 = calibrate(p_.get("statements", {}), st.get("series") or [])
                c2, u2 = _basis_summary(s2, "Consolidated"), _basis_summary(s2, "Unconsolidated")
                if c2 and c2.get("pat") is not None and ck2 != "mismatch" and not (u2 and u2.get("pat") and c2.get("pat") and not (0.02 < abs(c2["pat"] / u2["pat"]) < 50)):
                    con = c2               # a complete group statement replaces a partly read one
                    break
        if unc is None and g.get("pat"):
            # PDF unreadable: fall back to PSX's own standalone quarter (always available)
            gs, gp, ge = g.get("sales") or {}, g.get("pat") or {}, g.get("eps") or {}
            unc = {"rev": gs.get("cur"), "revYoY": gs.get("yoy"), "revLY": gs.get("prev_y"),
                   "pat": gp.get("cur"), "patYoY": gp.get("yoy"), "patLY": gp.get("prev_y"),
                   "eps": ge.get("cur"), "epsLY": ge.get("prev_y"), "epsYoY": ge.get("yoy"),
                   "figures": f"PSX {g.get('latest_period')}"}
            check = "psx" if check != "mismatch" else "psx-corrected"
        series = st.get("series") or []
        fy = fy_end_month(st, res, series, sym)
        disp = _with_gaps(series)
        labels = series_labels(disp, fy)
        dp = doc_periods(res) if res else None
        def lab_for(key):
            if not series or not fy:
                return None
            y, qn = key
            ey, em = quarter_end(y, qn, fy)
            return {"months": months_label(ey, em, 3), "fq": fy_name(y, qn, fy)}
        latest = labels[-1] if labels else None
        if series:
            y, qn = series[-1]["key"]
            prev_key = (y, qn - 1) if qn > 1 else (y - 1, 4)
            psx_lbl = {"latest": latest, "prev": lab_for(prev_key), "ly": lab_for((y - 1, qn))}
        else:
            psx_lbl = {"latest": None, "prev": None, "ly": None}
        def fig_period(fig):
            if not fig:
                return None, None
            if fig == "Quarter" and dp:
                return dp["curQ"], dp["prevQ"]
            if fig == "Cumulative" and dp and dp.get("curCum"):
                return dp["curCum"], dp["prevCum"]
            if fig.startswith("PSX") and psx_lbl["latest"]:
                return psx_lbl["latest"]["months"], (psx_lbl["ly"] or {}).get("months")
            return None, None
        ff = FILL.get(sym)
        if ff and (ff.get("unc") or ff.get("con")) and (not res.get("period_end") or ff.get("period_end") == res.get("period_end")):
            key = "unc" if ff.get("unc") else "con"
            src_b, tgt = ff[key], (unc if key == "unc" else con)
            if tgt is None:
                tgt = {"figures": src_b.get("figures")}
            src_b = _fill_checked(src_b, tgt)
            tf = tgt.get("figures") or ""
            if src_b and (tf in ("", src_b.get("figures")) or (tf.startswith("PSX") and src_b.get("figures") == "Quarter")):
                done = []
                for f in ff.get("fills") or []:
                    for kk in (f, f + "LY", f + "YoY"):
                        if tgt.get(kk) is None and src_b.get(kk) is not None:
                            tgt[kk] = src_b[kk]
                            done.append(kk)
                if done:
                    tgt["figures"] = tgt.get("figures") or src_b.get("figures")
                    tgt["filledFrom"] = ff.get("src")
                    tgt["filledUrl"] = ff.get("url")
                    if key == "unc":
                        unc = tgt
                    else:
                        con = tgt
        for b in (unc, con):
            if b:
                b["period"], b["cmpPeriod"] = fig_period(b.get("figures"))
                if b.get("filledFrom") and not b.get("period") and ff and ff.get("period_end"):
                    dpf = doc_periods(ff)
                    if dpf:
                        b["period"], b["cmpPeriod"] = (dpf["curQ"], dpf["prevQ"]) if b.get("figures") == "Quarter" else (dpf.get("curCum") or dpf["curQ"], dpf.get("prevCum") or dpf["prevQ"])
                b["source"] = "PSX" if (b.get("figures") or "").startswith("PSX") else "Company report"
        unc, con, check = proofread(unc, con, check, g, psx_lbl, (st.get("equity") or {}).get("shares"))
        if res and dp:
            kind_txt = {"quarter": "Quarter", "half year": "Half year", "nine months": "Nine months", "year": "Full year"}.get(res.get("period_kind") or "", "Period")
            report_period = f"{kind_txt} ended {dp['end']}"
        elif latest:
            report_period = f"No recent report: latest PSX figures are for {latest['months']}"
        else:
            report_period = None
        if st.get("error") and not re.search(r"Connection aborted|RemoteDisconnected|timed out|Max retries|ConnectionError", st["error"]):
            status = "Could not fetch from PSX on last run"
        elif res:
            status = res.get("status")
        elif st.get("updated"):
            status = "No results announcement found"
        else:
            status = "Not yet fetched"
        row = {
            "sym": sym, "name": st.get("name") or cname.get(sym) or sym, "sector": st.get("sector"),
            "weight": st.get("weight") if st.get("weight") is not None else cinfo.get(sym, {}).get("weight"),
            "price": st.get("price") if st.get("price") is not None else cinfo.get(sym, {}).get("price"),
            "dayChg": cinfo.get(sym, {}).get("chg_pct"),
            "mcap": st.get("mcap_m") if st.get("mcap_m") is not None else cinfo.get(sym, {}).get("mcap_m"),
            "announced": res.get("date"),
            "period": report_period,
            "fyEnd": _ABBR[fy] if fy else None,
            "docType": res.get("type"),
            "unc": unc, "con": con,
            "psx": {"latest": (latest or {}).get("months") or g.get("latest_period"),
                    "latestFq": (latest or {}).get("fq"),
                    "prevLabel": (psx_lbl["prev"] or {}).get("months"),
                    "lyLabel": (psx_lbl["ly"] or {}).get("months"),
                    **{f"{m}{k}": (g.get(m) or {}).get(src) for m in ("sales", "pat", "eps")
                       for k, src in (("", "cur"), ("QoQ", "qoq"), ("YoY", "yoy"), ("LY", "prev_y"), ("PQ", "prev_q"))}},
            "payout": res.get("current_dividend") or _review_dividend(st) or None,
            "fv": (st.get("equity") or {}).get("face_value"),
            "stale": _stale_months(series, fy) if fy else _stale(g.get("latest_period")),
            **_why_fields(st, res, stm if check == "verified" else None, dp),
            "status": status, "check": check, "pdf": res.get("url"), "hasReview": bool(st.get("review_points")),
            "kse": sym in kse_set, "idx": cinfo.get(sym, {}).get("idx") or st.get("idx") or (["KSE100"] if sym in kse_set else []),
            "flag": cinfo.get(sym, {}).get("flag") or st.get("flag"),
            "read": bool(hist) or bool(st.get("review_points")),
        }
        rows.append(row)

        hist_list = sorted((p for p in hist.values() if "other than" not in (p.get("title") or "").lower() and p.get("type") != "notice"),
                           key=lambda p: p.get("date") or "", reverse=True)
        detail = {
            **row,
            "pdfCheck": check,
            "results": [(lambda cp: {"date": p.get("date"), "period": _period_label(p), "periods": doc_periods(p), "title": p.get("title"),
                         "status": p.get("status"), "url": p.get("url"),
                         "type": p.get("type"), "source": p.get("source"),
                         "payout": p.get("current_dividend"), "check": cp.get("_check"),
                         "rows": _statement_rows(cp), "lines": _lines_for(p, cp)})(calib_doc(p, st)) for p in hist_list],
            "quarterly": ({"periods": [l["short"] for l in labels],
                           "months": [l["months"] for l in labels],
                           "fq": [l["fq"] for l in labels],
                           "sales": [x.get("sales") for x in disp],
                           "pat": [x.get("pat") for x in disp],
                           "eps": [x.get("eps") for x in disp],
                           "derived": [x.get("derived", False) for x in disp],
                           "missing": [x.get("missing", False) for x in disp]}
                          if disp else None),
            "review": {"title": st.get("review_title"), "date": st.get("review_date"),
                       "filed": ((st.get("history") or {}).get(st.get("review_url") or "") or {}).get("date"),
                       "periods": doc_periods((st.get("history") or {}).get(st.get("review_url") or "") or {}),
                       "url": st.get("review_url"), "points": st.get("review_points") or []},
            "announcements": st.get("announcements") or [],
            "profile": st.get("profile") or {},
            "equityInfo": {k: (st.get("equity") or {}).get(k) for k in ("shares", "face_value", "free_float_pct", "free_float_shares")},
            "quote": st.get("quote") if _portal_mode() == "private" else None,
            "updated": st.get("updated"),
        }
        detail["_fyLabels"] = (fy, labels)
        detail["_stm"] = (stm if check == "verified" else None, res.get("period_end"))
        details[sym] = detail
        for k in ("reasons", "oneOffs", "drivers"):      # keep the summary file light
            row.pop(k, None)

    # ---- second pass: fundamentals (need sector and index P/E) and technical summaries
    pe_by = {}
    for r in rows:
        q = (comps.get(r["sym"], {}).get("quote") or {})
        if q.get("pe_ttm") and q["pe_ttm"] > 0:
            pe_by.setdefault(r.get("sector") or "Other", []).append(q["pe_ttm"])
    for r in rows:                                    # first fundamentals without index P/E
        st = comps.get(r["sym"], {})
        fy, labels = details[r["sym"]]["_fyLabels"]
        details[r["sym"]]["fund"] = fundamentals(st, r, fy, labels, _median(pe_by.get(r.get("sector") or "Other", [])), None,
                                                 details[r["sym"]]["_stm"])
    rows_kse = [r for r in rows if r["kse"]]
    idx = index_summary(state, rows_kse, details)
    season = (idx.get("season") or {}).get("quarter")
    rank_rows(rows_kse, season)
    for r in rows:
        if not r["kse"]:
            r["score"] = r["rank"] = r["sectorRank"] = None
    # the same ranking inside each main index and across all listed shares
    groups = {"ALLSHR": rows}
    for name in ("KSE30", "KMI30", "KMIALLSHR"):
        groups[name] = [r for r in rows if name in (r.get("idx") or [])]
    for name, grp in groups.items():
        cp = [dict(r) for r in grp]
        rank_rows(cp, season)
        for r, c in zip(grp, cp):
            if c.get("rank") is not None:
                r.setdefault("ranks", {})[name] = [c["rank"], c["rankOf"], c["score"], c.get("sectorRank"), c.get("sectorOf")]
    for r in rows_kse:
        if r.get("rank") is not None:
            r.setdefault("ranks", {})["KSE100"] = [r["rank"], r["rankOf"], r["score"], r.get("sectorRank"), r.get("sectorOf")]
    # every PSX index: level (private), members, closing history
    ixs = state.get("indices") or {}
    mem, closes = ixs.get("members") or {}, ixs.get("closes") or {}
    names = [o["name"] for o in ixs.get("list") or []] or list(mem)
    idx["indices"] = []
    for name in names:
        o = next((x for x in ixs.get("list") or [] if x["name"] == name), {"name": name})
        ms = [s_ for s_ in (mem.get(name) or {})]
        rr = [r for r in rows if r["sym"] in set(ms)]
        ch = [r.get("dayChg") for r in rr if r.get("dayChg") is not None]
        idx["indices"].append({**o, "label": INDEX_LABEL.get(name, name), "members": len(ms),
                               "weights": mem.get(name) or {},
                               "up": sum(1 for x in ch if x > 0), "down": sum(1 for x in ch if x < 0),
                               "closes": dict(sorted((closes.get(name) or {}).items())[-260:])})
    idx["indicesAt"] = ixs.get("at")
    issuer = _issuers(rows, details)
    for r in rows:
        st = comps.get(r["sym"], {})
        d = details[r["sym"]]
        par = issuer.get(r["sym"])
        if par:                          # a preference / non-voting / rights line of a listed company: the issuer's results
            pd_ = details[par]
            for k in ("results", "quarterly", "drivers", "review", "profile"):
                if pd_.get(k) and not d.get(k):
                    d[k] = pd_[k]
            if not st.get("description") and comps.get(par, {}).get("description"):
                st = {**st, "description": comps[par]["description"]}
            prow = next((x for x in rows if x["sym"] == par), {})
            for k in ("fyEnd", "unc", "con", "psx", "period"):
                if k in ("fyEnd", "period") and prow.get(k) and not r.get(k):
                    r[k] = prow[k]              # the list row stays the class's own, so index totals don't count it twice
                if prow.get(k) and not d.get(k):
                    d[k] = prow[k]
            d["issuer"] = r["issuer"] = par
            d["issuerName"] = next((x["name"] for x in rows if x["sym"] == par), par)
        for k in ("score", "rank", "rankOf", "sectorRank", "sectorOf", "scoreParts"):
            d[k] = r.get(k)
        fym = _MON3.index(r["fyEnd"]) + 1 if r.get("fyEnd") in _MON3 else None
        dv = dividend_summary(st, fym, r.get("fv"), ((d.get("fund") or {}).get("ttmEps")), r.get("price") if _portal_mode() == "private" else None,
                              r.get("payout"))
        d["dividends"] = dv
        r["div"] = {k: dv.get(k) for k in ("ttm", "cycle", "payout", "yield", "latest", "fyWord", "lastFy")} if dv else None
        q = d.get("quarterly") or {}
        if q.get("pat"):
            r["spark"] = {"m": (q.get("months") or q.get("periods") or [])[-8:], "v": q["pat"][-8:]}
        fy, labels = d.pop("_fyLabels")
        d["fund"] = fundamentals(st, r, fy, labels, _median(pe_by.get(r.get("sector") or "Other", [])), idx.get("pe"),
                                 d.pop("_stm"))
        t = st.get("tech")
        d["tech"] = t
        d["description"] = st.get("description")
        f = d["fund"]
        r["pe"] = f.get("pe")
        r["sectorPe"] = f.get("sectorPe")
        if t:
            r["trend"] = t.get("trend")
            r["rsi"] = t.get("rsi14")
            r["ret1m"] = ((t.get("returns") or {}).get("1M") or {}).get("value")
            r["retYtd"] = ((t.get("returns") or {}).get("YTD") or {}).get("value")
            r["fromHigh"] = (t.get("high52") or {}).get("fromHigh")
            r["priceAsOf"] = t.get("asOf")
            r["avgVol20"] = t.get("avgVol20")
            r["upDown20"] = t.get("upDownVol20")
            r["break20"] = t.get("break20")
            r["streak"] = t.get("streak")
            # for the portfolio builder: risk and liquidity of each share
            r["vol30"] = t.get("vol30")
            r["beta"] = t.get("beta")
            r["ret1y"] = ((t.get("returns") or {}).get("1Y") or {}).get("value")
            r["maxDD"] = (((t.get("history") or {}).get("maxDD")) or {}).get("v")
            r["val20"] = t.get("valueTraded20")
            r["st"] = t.get("stats")
        live_vol = cinfo.get(r["sym"], {}).get("volume")
        r["volume"] = live_vol
        r["idxPts"] = cinfo.get(r["sym"], {}).get("idx_points")
        r["volX"] = (live_vol / t["avgVol20"]) if (t and live_vol and t.get("avgVol20")) else None
        if _portal_mode() != "private":
            for k in ("price", "mcap", "weight", "tech"):
                d.pop(k, None)
            f = d.get("fund") or {}
            for k in ("price", "mcapFull", "pePsx", "chg1y", "chgYtd", "peCalc", "pe", "earningsYield", "ps",
                      "sectorPe", "indexPe"):
                f.pop(k, None)
            f["summary"] = [x for x in f.get("summary") or [] if not x.startswith(("Price-to-earnings", "Market value"))]
            d["tech"] = None
        _write(out_dir / "companies" / f"{r['sym']}.json", d)

    runs = state.get("runs") or []
    last = runs[-1] if runs else {}
    mode = _portal_mode()
    if mode != "private":
        # public website: no PSX market data (prices, index levels, volumes, market values, P/E)
        for r in rows:
            for k in ("price", "dayChg", "mcap", "weight", "pe", "sectorPe", "trend", "rsi", "ret1m", "retYtd", "fromHigh", "priceAsOf",
                      "volume", "volX", "avgVol20", "upDown20", "break20", "streak", "idxPts", "vol30", "beta", "ret1y", "maxDD", "val20", "st"):
                r.pop(k, None)
        for k in ("tech", "liveChangePts", "liveLevel", "prevClose", "prevCloseDate", "breadth", "aboveSma50", "aboveSma200",
                  "withSma200", "withTech", "trendCounts", "rsiHigh", "rsiLow", "topUp", "topDown", "pe", "peMedian",
                  "peCount", "totalMcap", "totalFreeFloatMcap"):
            idx.pop(k, None)
        for sct in idx.get("sectors") or []:
            for k in ("weight", "dayChg", "ret1m", "retYtd", "peMedian"):
                sct.pop(k, None)
        for ix in idx.get("indices") or []:
            for k in ("level", "change", "pct", "high", "low", "closes", "up", "down", "note", "weights"):
                ix.pop(k, None)
        idx["summary"] = [x for x in idx.get("summary") or [] if x.startswith("Results for")]
    _write(out_dir / "announcements.json", announcement_feed(comps, rows))
    _write(out_dir / "events.json", events_feed(comps, rows))
    _write(out_dir / "summary.json", {
        "generated": dt.datetime.now(dt.timezone(dt.timedelta(hours=5))).isoformat(timespec="minutes"),
        "mode": mode, "lastRun": last, "runs": runs[-10:], "index": idx, "companies": rows})


# ================================================================ announcements
ANN_KINDS = [("Board meeting", r"other than financial results|board (of directors? )?meeting|meeting of the board"),
             ("Credit rating", r"\brating"),
             ("Results", r"financial result|results? for the|quarterly report|half[- ]?yearly|annual report|accounts for|transmission of (quarterly|annual|half)"),
             ("Payouts", r"dividend|bonus|right (shares?|issue)|rights? issue|book closure|closure of share transfer|entitlement"),
             ("Takeover / shareholding", r"intention to acquire|public announcement of (intention|offer)|takeover|acquisition|merger|amalgamation|scheme of arrangement|substantial shareholding|buy-?back"),
             ("Director dealing", r"disclosure of interest by a director|director.{0,30}(purchase|sale|sell|buy|transaction)|shares? (purchased|sold) by"),
             ("Unusual price / volume", r"unusual movement|psx letter"),
             ("Material information", r"material (information|decision)|price sensitive|disclosure of (inside|material)|discovery"),
             ("General meeting", r"\bagm\b|\beogm\b|general meeting|election of directors"),
             ("Management", r"change of (director|ceo|chief|company secretary|auditor|cfo)|appointment of|resignation"),
             ("Briefing", r"corporate briefing|analyst briefing")]


def events_feed(comps, rows, back=60, ahead=120):
    """Corporate calendar: board meetings, AGMs/EOGMs, book closures and payouts read from PSX notices."""
    name = {r["sym"]: r.get("name") for r in rows}
    kse = {r["sym"] for r in rows if r.get("kse")}
    lo = (dt.date.today() - dt.timedelta(days=back)).isoformat()
    hi = (dt.date.today() + dt.timedelta(days=ahead)).isoformat()
    best = {}
    for sym, st in comps.items():
        for url, x in (st.get("events_read") or {}).items():
            for e in x.get("ev") or []:
                d = e.get("date")
                if not d or d < lo or d > hi:
                    continue
                k = (sym, e["type"], d)
                ev = {"sym": sym, "name": name.get(sym) or st.get("name"), "kse": sym in kse, **e,
                      "url": url, "title": x.get("title"), "filed": x.get("date")}
                if k not in best or (ev.get("filed") or "") >= (best[k].get("filed") or ""):
                    old = best.get(k)
                    if old and old.get("status") == "held":
                        ev["status"] = "held"
                    if old:                                   # newer notice wins, but keep details only the other one had
                        rich = lambda b: sum(len(i.get("d") or "") + 5 for i in (b or []))
                        if rich(old.get("business")) > rich(ev.get("business")):
                            ev["business"] = old["business"]
                        if (ev.get("to") or ev["date"]) == ev["date"] and (old.get("to") or old["date"]) > old["date"]:
                            ev["to"] = old["to"]
                        for f in ("time", "venue"):
                            if not ev.get(f) and old.get(f):
                                ev[f] = old[f]
                    best[k] = ev
                else:                                         # older notice: lend its details to the kept one
                    keep = best[k]
                    rich = lambda b: sum(len(i.get("d") or "") + 5 for i in (b or []))
                    if rich(ev.get("business")) > rich(keep.get("business")):
                        keep["business"] = ev["business"]
                    if (keep.get("to") or keep["date"]) == keep["date"] and (ev.get("to") or ev["date"]) > ev["date"]:
                        keep["to"] = ev["to"]
    out = sorted(best.values(), key=lambda e: (e["date"], e.get("time") or "", e["sym"]))
    return {"generated": dt.datetime.now(dt.timezone(dt.timedelta(hours=5))).isoformat(timespec="minutes"), "events": out}


def announcement_feed(comps, rows, days=30, cap=1000):
    """Every company's PSX announcements of the last ~6 weeks in one list, newest first, each with its kind
    (results, dividend, board meeting, material information...) and when it was first seen here."""
    import re as _r
    name = {r["sym"]: r.get("name") for r in rows}
    kse = {r["sym"] for r in rows if r.get("kse")}
    cut = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    out = []
    for sym, st in comps.items():
        for a in st.get("announcements") or []:
            if not a.get("url") or (a.get("date") or "") < cut:
                continue
            t = a.get("title") or ""
            kind = next((k for k, rx in ANN_KINDS if _r.search(rx, t, _r.I)), "Other")
            out.append({"sym": sym, "name": name.get(sym) or st.get("name"), "kse": sym in kse, "date": a.get("date"),
                        "seen": a.get("seen"), "title": t, "url": a["url"], "kind": kind})
    out.sort(key=lambda a: (a["date"] or "", a["seen"] or ""), reverse=True)
    return {"generated": dt.datetime.now(dt.timezone(dt.timedelta(hours=5))).isoformat(timespec="minutes"), "items": out[:cap]}


# ================================================================ dividends
_MON3 = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _fy_word(fy, fy_end):
    if not fy:
        return ""
    return str(fy) if fy_end in (None, 12) else f"FY{str(fy)[2:]}"


def dividend_summary(st, fy_end, fv, eps_ttm, price=None, stated_text=None):
    """Cash dividends from the latest report (and any newer results announcement): latest, last 12 months,
    cycle and payout ratio. Returns None when no document with dividend information has been read yet."""
    hist = st.get("history") or {}
    rep = hist.get(st.get("review_url") or "") or {}
    import dividends as _dv
    ok = lambda h: "div_events" in h and h.get("div_v", 0) >= getattr(_dv, "MIN_SHOWN", _dv.VERSION)
    if not ok(rep):
        return None                                # latest report not yet read with the current dividend rules
    rep_date = rep.get("date") or ""
    cutoff = (_dt.date.fromisoformat(rep_date) - _dt.timedelta(days=430)).isoformat() if rep_date else ""
    # latest report, the annual report and any newer results announcement (all from the last ~14 months)
    docs = [rep] + [h for h in hist.values() if h is not rep and ok(h) and (h.get("date") or "") >= cutoff and h.get("type") != "notice"
                    and (h.get("type") == "report" or (h.get("date") or "") > rep_date)]
    notices = [h for h in hist.values() if h.get("type") == "notice" and "div_events" in h and (h.get("date") or "") >= cutoff]
    series = st.get("series") or []
    key = (series[-1].get("key") if series else None) or [None, None]
    cfy, q = key[0], key[1]                         # current financial year and latest reported quarter in it
    fv = fv or 10.0
    prev_fy = (cfy - 1) if cfy else None
    raw = []
    for doc in docs:
        for e in doc.get("div_events") or []:
            e = dict(e)
            if e.get("dps") is None and e.get("pct"):
                e["dps"] = round(e["pct"] * fv / 100, 4)
            if not e.get("dps"):
                continue
            if e.get("periodEnd") and fy_end:
                y, mo = map(int, e["periodEnd"].split("-"))
                if e.get("fy") is None:
                    e["fy"] = y if mo <= fy_end else y + 1
                if e["kind"] == "interim" and not e.get("n"):
                    e["n"] = ((mo - fy_end - 1) % 12) // 3 + 1
            e["undated"] = e.get("fy") is None
            pe_ = doc.get("period_end") or ""
            if e["undated"] and e.get("new") and fy_end and re.match(r"\d{4}-\d{2}", pe_):
                # a declaration with no year belongs to the year of the document it was read from
                y, mo = int(pe_[:4]), int(pe_[5:7])
                e["fy"] = y if mo <= fy_end else y + 1
            elif e["undated"] and e.get("new"):
                e["fy"] = (prev_fy if (q or 4) < 4 else cfy) if e["kind"] == "final" else cfy
            if e.get("fy") is None:
                continue
            raw.append(e)
    # the dividend stated with the latest results (results announcement or report) if the statements gave nothing for this year
    stated = None
    texts = [stated_text] + [h.get("current_dividend") for h in sorted(hist.values(), key=lambda h: h.get("date") or "", reverse=True)
                             if (h.get("date") or "") >= (rep_date or "") and h.get("type") != "notice"]
    for t in [t for t in texts if t][:1]:
        kind = re.search(r"\b(final|interim)\b", t, re.I)
        a = re.search(r"rs\s*([\d.]+)\s*per\s+share", t, re.I)
        pc = re.search(r"([\d.]+)\s*%", t)
        dps = float(a.group(1)) if a else (round(float(pc.group(1)) * fv / 100, 4) if pc else None)
        if dps:
            k = (kind.group(1) if kind else "interim").lower()
            stated = {"fy": cfy if k != "final" else (prev_fy if (q or 4) < 4 else cfy), "kind": k, "n": None, "dps": dps,
                      "new": True, "undated": True, "stmt": False, "kindSaid": bool(kind)}
    if stated and not any(e.get("new") and abs(e["dps"] - stated["dps"]) < 1e-6 for e in raw):
        raw.append(stated)
    same = lambda a, b: abs(a - b) < 1e-6
    # 0) a group's statements also list its subsidiaries' dividends (e.g. POL's list CAPGAS's). The company's own
    #    dividends repeat across its statements and reports; a subsidiary's appear once. When two versions of a
    #    year's interims or final disagree, keep the one that recurs.
    from collections import Counter
    seen_n = Counter((e["fy"], e["kind"], round(e["dps"], 4)) for e in raw)
    for fy in {e["fy"] for e in raw}:
        N = [e for e in raw if e["fy"] == fy and e["kind"] == "interim" and e.get("n") and not e.get("new")]
        L = [e for e in raw if e["fy"] == fy and e["kind"] == "interim" and not e.get("n")]
        if N and L and not any(same(a["dps"], b["dps"]) for a in N for b in L) and len(L) > len(N):
            raw = [e for e in raw if not any(e is x for x in N)]
    # 1) one final per year (the most repeated amount, statement figure preferred)
    finals = {}
    for e in sorted(raw, key=lambda e: (-seen_n[(e["fy"], e["kind"], round(e["dps"], 4))], not e.get("stmt"), e.get("undated", False))):
        if e["kind"] == "final":
            finals.setdefault(e["fy"], e)
    # 2) numbered interims: one per year and number
    numbered = {}
    for e in sorted(raw, key=lambda e: (not e.get("stmt"), e.get("undated", False))):
        if e["kind"] == "interim" and e.get("n"):
            numbered.setdefault((e["fy"], e["n"]), e)
    # 3) unnumbered interims: drop repeats of a numbered/listed one with the same amount
    loose = []
    for e in raw:
        if e["kind"] != "interim" or e.get("n"):
            continue
        dup = any(same(x["dps"], e["dps"]) and x["fy"] == e["fy"] for x in numbered.values()) \
            or any(same(x["dps"], e["dps"]) and x["fy"] == e["fy"] for x in loose) \
            or (not e.get("kindSaid", True) and any(same(x["dps"], e["dps"]) and x["fy"] == e["fy"] for x in finals.values()))
        if e.get("new") and e.get("undated"):
            # a new declaration with no year/quarter: if the same amount is already listed (e.g. the final), it is that one
            dup = dup or any(same(x["dps"], e["dps"]) for x in list(finals.values()) if x["fy"] in (cfy, prev_fy))
            if not dup:
                e["n"] = max([k[1] for k in numbered if k[0] == e["fy"]] or [0]) + 1
                numbered[(e["fy"], e["n"])] = e
                continue
        if not dup:
            loose.append(e)
    evs = list(finals.values()) + list(numbered.values()) + loose
    # 4) PSX's own notices that a dividend was credited, one per payment: where they show more payments of an amount
    #    in a year than the reports gave, the missing ones are added
    from collections import defaultdict
    nn = defaultdict(list)
    for h in notices:
        cand = None
        for e in h.get("div_events") or []:
            dps = e.get("dps") or (round(e["pct"] * fv / 100, 4) if e.get("pct") else None)
            if dps and e.get("kind") in ("interim", "final"):
                cand = (e.get("fy"), e["kind"], dps, e.get("periodEnd"))
                break
        if not cand and h.get("current_dividend"):      # "Final cash dividend @ 150%", "Interim ... @ Rs. 20.00"
            t = h["current_dividend"]
            a_ = re.search(r"rs\.?\s*([\d.]+)", t, re.I)
            pc = re.search(r"([\d.]+)\s*%", t)
            dps = float(a_.group(1)) if a_ else (round(float(pc.group(1)) * fv / 100, 4) if pc else None)
            if dps:
                cand = (None, "final" if re.search(r"final", t + " " + (h.get("title") or ""), re.I) else "interim", dps, None)
        if not cand:
            continue
        fy_, kind, dps, pe = cand
        if fy_ is None and pe and fy_end:
            y, mo = map(int, pe.split("-"))
            fy_ = y if mo <= fy_end else y + 1
        if fy_ is None and fy_end and re.match(r"\d{4}-\d{2}", h.get("date") or ""):
            y, mo = int(h["date"][:4]), int(h["date"][5:7])
            if kind == "interim":                       # paid during the year it belongs to
                fy_ = y if mo <= fy_end else y + 1
            else:                                       # a final is paid after its year has ended
                fy_ = y if mo > fy_end else y - 1
        if fy_:
            nn[(fy_, kind, round(dps, 4))].append(h.get("date") or "")
    def payments(dates):                                # notices of one payment come within days of each other
        ds = sorted(_dt.date.fromisoformat(d) for d in dates if d)
        n, last = 0, None
        for d in ds:
            if last is None or (d - last).days > 20:
                n += 1
            last = d
        return n or 1
    # 5) a report whose dividend sentence was summarised ("Final cash dividend: 10%", "Interim cash dividend: Rs 3 per
    #    share") but gave no dated event: the payment belongs to the year of that report
    for h in hist.values():
        if h.get("type") != "report" or (h.get("date") or "") < cutoff or h.get("div_events") or not h.get("current_dividend"):
            continue
        t, pe_ = h["current_dividend"], h.get("period_end") or ""
        if not re.match(r"\d{4}-\d{2}", pe_) or not fy_end or re.search(r"\bnil\b|\bno\b", t, re.I) or not re.search(r"final|interim", t, re.I):
            continue
        a_ = re.search(r"rs\.?\s*([\d.]+)", t, re.I)
        pc = re.search(r"([\d.]+)\s*%", t)
        dps = float(a_.group(1)) if a_ else (round(float(pc.group(1)) * fv / 100, 4) if pc and fv else None)
        if not dps or dps > (fv or 10) * 30:
            continue
        y, mo = int(pe_[:4]), int(pe_[5:7])
        kind = "final" if re.search(r"final", t, re.I) else "interim"
        nn[(y if mo <= fy_end else y + 1, kind, round(dps, 4))].append(h.get("date") or "")
    for (fy_, kind, dps), dates in nn.items():
        have = [e for e in evs if e["fy"] == fy_ and e["kind"] == kind and same(e["dps"], dps)]
        if kind == "final":
            if not any(e["fy"] == fy_ and e["kind"] == "final" for e in evs):
                evs.append({"fy": fy_, "kind": "final", "n": None, "dps": dps, "new": False, "notice": True})
            continue
        for _ in range(payments(dates) - len(have)):
            evs.append({"fy": fy_, "kind": "interim", "n": None, "dps": dps, "new": False, "notice": True})
    slot = lambda e: 4 if e["kind"] == "final" else (e.get("n") or 2)
    evs.sort(key=lambda e: (e["fy"], slot(e)))
    if cfy is None and evs:
        cfy = max(e["fy"] for e in evs)
    q = q or 4
    cur = [e for e in evs if e["fy"] == cfy]
    prev = [e for e in evs if e["fy"] == (cfy or 0) - 1]
    ttm_ev = cur + ([e for e in prev if slot(e) > q] if q < 4 else [])
    ttm = round(sum(e["dps"] for e in ttm_ev), 2)
    def cyc(events):
        n = len(events)
        return {0: None, 1: "Once a year", 2: "Twice a year", 3: "Three times a year"}.get(n, "Quarterly")
    # cycle: last full year's pattern, or this year's interims so far plus last year's final if that shows more payments
    prev_n = len(prev)
    cur_int = [e for e in cur if e["kind"] == "interim"]
    pattern = cur_int + [e for e in prev if e["kind"] == "final"]
    if len(pattern) > prev_n:
        basis, label_fy = pattern, cfy
    else:
        basis, label_fy = (prev or cur), ((cfy or 0) - 1 if prev else cfy)
    # only claim a cycle when the year's history was read (not just the one dividend just declared)
    cycle = cyc(basis) if (len(basis) >= 2 or any(not e.get("new") for e in basis)) else None
    names = sorted(basis, key=slot)
    when = ", ".join(("final" if e["kind"] == "final" else f"{['', '1st', '2nd', '3rd', '4th'][min(e.get('n') or 0, 4)] or 'interim'}") for e in names)
    news = [e for e in evs if e.get("new")]
    latest = max(news, key=lambda e: (e["fy"], slot(e))) if news else (evs[-1] if evs else None)
    out = {
        "fy": cfy, "fyWord": _fy_word(cfy, fy_end), "quarter": q,
        "ttm": ttm if evs else 0.0, "ttmCount": len(ttm_ev),
        "ttmItems": [{"fy": e["fy"], "kind": e["kind"], "n": e.get("n"), "dps": e["dps"]} for e in ttm_ev],
        "cycle": cycle, "cycleBasis": (_fy_word(label_fy, fy_end) + (" (interims so far + last year's final)" if basis is pattern else "")) if basis else None,
        "cycleWhen": when or None,
        "lastFy": {"fy": (cfy or 0) - 1, "word": _fy_word((cfy or 0) - 1, fy_end), "total": round(sum(e["dps"] for e in prev), 2),
                   "count": len(prev)} if prev else None,
        "thisFy": {"fy": cfy, "word": _fy_word(cfy, fy_end), "total": round(sum(e["dps"] for e in cur), 2), "count": len(cur)} if cur else None,
        "latest": {"fy": latest["fy"], "word": _fy_word(latest["fy"], fy_end), "kind": latest["kind"], "n": latest.get("n"),
                   "dps": latest["dps"], "pct": round(latest["dps"] / fv * 100, 1) if fv else None, "new": bool(latest.get("new"))} if latest else None,
        "events": [{"fy": e["fy"], "word": _fy_word(e["fy"], fy_end), "kind": e["kind"], "n": e.get("n"), "dps": e["dps"]} for e in evs][-12:],
        "payout": round(ttm / eps_ttm, 3) if evs and eps_ttm and eps_ttm > 0 else None,
        "yield": round(ttm / price, 4) if evs and price else None,
    }
    return out


# ================================================================ financial performance ranking
SCORE_WEIGHTS = (("profitGrowth", 0.30, "Profit growth vs same quarter last year", "index"),
                 ("salesGrowth", 0.20, "Sales / income growth vs last year", "index"),
                 ("margin", 0.20, "Profit margin (profit ÷ sales), against sector peers", "sector"),
                 ("marginChange", 0.15, "Margin change vs last year", "index"),
                 ("profitQoQ", 0.15, "Profit growth vs previous quarter", "index"))


def _growth(now, ly):
    """Growth that stays sensible when either year is a loss; capped so one extreme value can't dominate."""
    if now is None or ly is None:
        return None
    if ly <= 0:
        return 2.0 if now > 0 else (0.5 if now > ly else -1.0)   # to profit / loss smaller / loss wider
    return max(-2.0, min(2.0, (now - ly) / ly))


def _pctile(values):
    """{key: 0..100 percentile} for {key: value}, ties share the average rank."""
    items = sorted((v, k) for k, v in values.items() if v is not None)
    n = len(items)
    out, i = {}, 0
    while i < n:
        j = i
        while j + 1 < n and items[j + 1][0] == items[i][0]:
            j += 1
        p = 100.0 * ((i + j) / 2) / (n - 1) if n > 1 else 50.0
        for t in range(i, j + 1):
            out[items[t][1]] = p
        i = j + 1
    return out


def rank_rows(rows, season):
    """Score (0-100) and rank every company that has reported the current quarter, from PSX's quarterly figures."""
    m = {}
    for r in rows:
        q = r.get("psx") or {}
        if not season or q.get("latest") != season or q.get("pat") is None:
            continue
        pat, patly, sal, sally = q.get("pat"), q.get("patLY"), q.get("sales"), q.get("salesLY")
        mg = pat / sal if sal and sal > 0 else None
        mgly = patly / sally if patly is not None and sally and sally > 0 else None
        prev_q = q.get("patPQ")
        m[r["sym"]] = {"profitGrowth": _growth(pat, patly), "salesGrowth": _growth(sal, sally) if sal and sally else None,
                       "margin": max(-1.0, min(1.0, mg)) if mg is not None else None,
                       "marginChange": max(-0.5, min(0.5, mg - mgly)) if mg is not None and mgly is not None else None,
                       "profitQoQ": _growth(pat, prev_q),
                       "_sector": r.get("sector") or "Other"}
    pct = {}
    for key, _, _, scope in SCORE_WEIGHTS:
        if scope == "index":
            pct[key] = _pctile({s: v[key] for s, v in m.items()})
        else:
            pct[key] = {}
            for sec in {v["_sector"] for v in m.values()}:
                peers = {s: v[key] for s, v in m.items() if v["_sector"] == sec}
                if sum(x is not None for x in peers.values()) >= 3:
                    pct[key].update(_pctile(peers))
                else:                                       # too few peers: compare with the whole index
                    allp = _pctile({s: v[key] for s, v in m.items()})
                    pct[key].update({s: allp.get(s) for s in peers})
    scores = {}
    for s in m:
        parts, tot, wsum = [], 0.0, 0.0
        for key, w, label, scope in SCORE_WEIGHTS:
            p = pct[key].get(s)
            parts.append({"key": key, "label": label, "weight": w, "pctile": None if p is None else round(p),
                          "value": m[s][key]})
            if p is not None:
                tot += w * p
                wsum += w
        if wsum >= 0.449:                                    # at least both profit-growth measures
            scores[s] = (round(tot / wsum, 1), parts)
    order = sorted(scores, key=lambda s: -scores[s][0])
    by_sec = {}
    for s in order:
        by_sec.setdefault(m[s]["_sector"], []).append(s)
    for r in rows:
        s = r["sym"]
        if s in scores:
            r["score"], r["scoreParts"] = scores[s]
            r["rank"], r["rankOf"] = order.index(s) + 1, len(order)
            sec = by_sec[m[s]["_sector"]]
            r["sectorRank"], r["sectorOf"] = sec.index(s) + 1, len(sec)
        else:
            r["score"] = r["rank"] = r["sectorRank"] = None


# ================================================================ fundamentals & index summary
def _median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _annual_cols(st):
    a = st.get("annual") or {}
    per = a.get("periods") or []
    yrs = []
    for i, p in enumerate(per):
        m = _re.search(r"(20\d\d)", p or "")
        if m:
            yrs.append((int(m.group(1)), i))
    yrs.sort()
    return a, yrs


def _ttm_from_report(st, fy, stm_pe, key, item):
    """Last 12 months = last full financial year + this year-to-date - same period last year
    (company report, verified against PSX). Returns (value, label) or (None, None)."""
    if not stm_pe or not fy:
        return None, None
    stm, pe = stm_pe
    r = ((stm or {}).get("Unconsolidated") or {}).get(item) or {}
    cc, pc = r.get("cur_cum"), r.get("prev_cum")
    if cc is None or pc is None or not pe:
        if r.get("cur_q") is not None and r.get("prev_q") is not None and pe:
            cc, pc = r["cur_q"], r["prev_q"]          # first quarter of the year: quarter = year to date
        else:
            return None, None
    end = _dt.date.fromisoformat(pe)
    a, yrs = _annual_cols(st)
    best = None
    for y, i in yrs:
        fy_end = _dt.date(y, fy, 28)
        if fy_end < end and (best is None or y > best[0]):
            best = (y, i)
    if not best:
        return None, None
    av = (a.get(key) or [None] * 9)[best[1]]
    if av is None:
        return None, None
    av = av if key == "eps" else av / 1000.0
    return av + cc - pc, months_label(end.year, end.month, 12)


def fundamentals(st, row, fy, labels, sector_pe, index_pe, stm_pe=None):
    import analysis as an
    series = st.get("series") or []
    q, eqp, ratios = st.get("quote") or {}, st.get("equity") or {}, st.get("ratios") or {}
    price = row.get("price") or (st.get("tech") or {}).get("close")
    shares = eqp.get("shares")
    mcap_full = (price * shares / 1e6) if price and shares else (eqp.get("mcap_000") / 1e3 if eqp.get("mcap_000") else None)
    out = {"price": price, "mcapFull": mcap_full, "shares": shares, "freeFloatPct": eqp.get("free_float_pct"),
           "faceValue": eqp.get("face_value"), "pePsx": q.get("pe_ttm"), "chg1y": q.get("chg_1y"), "chgYtd": q.get("chg_ytd")}
    ttm_eps, last = an.ttm(series, "eps")
    ttm_pat, _ = an.ttm(series, "pat")
    ttm_sales, _ = an.ttm(series, "sales")
    if last and fy:
        ey, em = quarter_end(*last["key"], fy)
        out["ttmPeriod"] = months_label(ey, em, 12)
    elif last:
        out["ttmPeriod"] = f"4 quarters to {last['label']} (PSX label)"
    out["ttmMethod"] = "sum of the last four quarters published on PSX"
    out.setdefault("ttmPeriod", None)
    if ttm_eps is None or ttm_pat is None:
        e2, lab = _ttm_from_report(st, fy, stm_pe, "eps", "EPS")
        p2, _ = _ttm_from_report(st, fy, stm_pe, "pat", "PAT")
        s2, _ = _ttm_from_report(st, fy, stm_pe, "sales", "Revenue")
        if e2 is not None or p2 is not None:
            ttm_eps, ttm_pat, ttm_sales = e2, p2, s2 if ttm_sales is None else ttm_sales
            out["ttmPeriod"] = lab
            out["ttmMethod"] = "last full year + this year to date − same period last year"
    out["ttmEps"], out["ttmPat"], out["ttmSales"] = ttm_eps, ttm_pat, ttm_sales
    out["peCalc"] = price / ttm_eps if price and ttm_eps and ttm_eps > 0 else None
    pe = out["pePsx"] if out["pePsx"] and out["pePsx"] > 0 else out["peCalc"]
    out["pe"] = pe
    out["earningsYield"] = 1 / pe if pe else None
    out["ps"] = mcap_full / ttm_sales if mcap_full and ttm_sales and ttm_sales > 0 else None
    out["netMarginTtm"] = ttm_pat / ttm_sales if ttm_pat is not None and ttm_sales else None
    out["sectorPe"], out["indexPe"] = sector_pe, index_pe

    a, yrs = _annual_cols(st)
    fyl = lambda y: (f"FY{str(y)[2:]} (year to {_ABBR[fy]} {y})" if fy and fy != 12 else f"{y}") if y else None
    if len(yrs) >= 2:
        y0, i0 = yrs[0]
        y1, i1 = yrs[-1]
        n = y1 - y0
        s0, s1 = (a.get("sales") or [None] * 9)[i0], (a.get("sales") or [None] * 9)[i1]
        p0, p1 = (a.get("pat") or [None] * 9)[i0], (a.get("pat") or [None] * 9)[i1]
        out["salesCagr"] = an.cagr(s0, s1, n)
        out["patCagr"] = an.cagr(p0, p1, n)
        out["cagrPeriod"] = f"{fyl(y0)} to {fyl(y1)}"
        out["annual"] = [{"year": fyl(y), "sales": ((a.get("sales") or [None] * 9)[i] or 0) / 1000 if (a.get("sales") or [None] * 9)[i] is not None else None,
                          "pat": ((a.get("pat") or [None] * 9)[i] or 0) / 1000 if (a.get("pat") or [None] * 9)[i] is not None else None,
                          "eps": (a.get("eps") or [None] * 9)[i]} for y, i in yrs]
    def ratio(name):
        r = ratios.get(name) or {}
        ks = sorted(r, key=lambda x: int(x) if x.isdigit() else 0)
        return [{"year": fyl(int(k)) if k.isdigit() else k, "value": r[k]} for k in ks]
    out["grossMargin"] = ratio("Gross Profit Margin (%)")
    out["netMargin"] = ratio("Net Profit Margin (%)")
    out["epsGrowth"] = ratio("EPS Growth (%)")
    losses = [x for x in series if x.get("pat") is not None and x["pat"] < 0]
    out["lossQuarters"] = len(losses)
    out["quartersSeen"] = len([x for x in series if x.get("pat") is not None])
    out["summary"] = fund_summary(out, row, st)
    return out


def fund_summary(f, row, st):
    s = []
    if f.get("pe"):
        comp = []
        if f.get("sectorPe"):
            comp.append(f"the {(row.get('sector') or 'sector').title()} sector median of {f['sectorPe']:.1f}x")
        if f.get("indexPe"):
            comp.append(f"the KSE-100's {f['indexPe']:.1f}x")
        src = "as published by PSX" if f.get("pePsx") and f["pe"] == f["pePsx"] else "calculated from the share price and EPS"
        s.append(f"Price-to-earnings (P/E) is {f['pe']:.1f}x ({src}) on earnings for the 12 months "
                 f"{('(' + f['ttmPeriod'] + ')') if f.get('ttmPeriod') else ''}"
                 + (f", compared with {' and '.join(comp)}" if comp else "") +
                 f". Put differently, each Rs 100 invested buys about Rs {100 / f['pe']:.1f} of annual earnings.")
    elif f.get("ttmEps") is not None and f["ttmEps"] <= 0:
        s.append(f"The company made a loss over the last 12 months{(' (' + f['ttmPeriod'] + ')') if f.get('ttmPeriod') else ''}, "
                 f"so a P/E ratio is not meaningful.")
    if f.get("patCagr") is not None or f.get("salesCagr") is not None:
        parts = []
        for key, name in (("salesCagr", "sales"), ("patCagr", "profit after tax")):
            v = f.get(key)
            if v is not None:
                parts.append(f"{name} {'grew' if v >= 0 else 'fell'} by an average of {abs(v) * 100:.1f}% a year")
        s.append(f"From {f['cagrPeriod']}, " + " and ".join(parts) + " (company-only figures published on PSX).")
    gm, nm = f.get("grossMargin") or [], f.get("netMargin") or []
    if gm and nm and gm[-1]["value"] is not None and nm[-1]["value"] is not None:
        txt = f"In {gm[-1]['year']} the gross margin was {gm[-1]['value']:.1f}% and the net margin {nm[-1]['value']:.1f}%"
        if len(nm) > 1 and nm[-2]["value"] is not None:
            txt += f" (net margin {nm[-2]['value']:.1f}% the year before)"
        s.append(txt + ".")
    if f.get("ps"):
        s.append(f"Market value is {f['ps']:.1f}x the last 12 months' sales (price-to-sales).")
    if f.get("quartersSeen"):
        lq = f["lossQuarters"]
        s.append(f"Profitable in {f['quartersSeen'] - lq} of the last {f['quartersSeen']} quarters published on PSX."
                 if lq else f"Profitable in all of the last {f['quartersSeen']} quarters published on PSX.")
    if f.get("freeFloatPct"):
        s.append(f"{f['freeFloatPct'] * 100:.0f}% of the shares are free float (available for trading).")
    return s


def index_summary(state, rows, details):
    """Whole-index picture: level, breadth, movers, valuation, earnings season, sectors."""
    cons = {c["symbol"]: c for c in state.get("constituents") or []}
    comps = state.get("companies", {})
    it = ((state.get("index") or {}).get("tech")) or None
    out = {"tech": it}
    pts = [c.get("idx_points") for c in cons.values() if c.get("idx_points") is not None]
    if it:
        today = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=5))).date().isoformat()
        out["liveChangePts"] = sum(pts) if pts else None
        out["liveLevel"] = it["close"] if it["asOf"] == today else (it["close"] + sum(pts) if pts else None)
        out["prevClose"] = it["close"] if it["asOf"] != today else it.get("prevClose")
        out["prevCloseDate"] = it["asOf"] if it["asOf"] != today else None
    ch = [c.get("chg_pct") for c in cons.values() if c.get("chg_pct") is not None]
    out["breadth"] = {"up": sum(1 for x in ch if x > 0), "down": sum(1 for x in ch if x < 0),
                      "flat": sum(1 for x in ch if x == 0), "total": len(ch)}
    techs = [(s, comps.get(s, {}).get("tech")) for s in cons]
    t_ok = [(s, t) for s, t in techs if t]
    out["aboveSma50"] = sum(1 for _, t in t_ok if t.get("sma50") and t["close"] > t["sma50"])
    out["aboveSma200"] = sum(1 for _, t in t_ok if t.get("sma200") and t["close"] > t["sma200"])
    out["withSma200"] = sum(1 for _, t in t_ok if t.get("sma200"))
    out["withTech"] = len(t_ok)
    out["trendCounts"] = {k: sum(1 for _, t in t_ok if t.get("trend") == k) for k in ("Uptrend", "Downtrend", "Mixed / sideways")}
    out["rsiHigh"] = sorted([s for s, t in t_ok if (t.get("rsi14") or 0) >= 70])
    out["rsiLow"] = sorted([s for s, t in t_ok if t.get("rsi14") is not None and t["rsi14"] <= 30])
    name = {r["sym"]: r["name"] for r in rows}
    mov = sorted([(c.get("idx_points"), s) for s, c in cons.items() if c.get("idx_points") is not None])
    out["topUp"] = [{"sym": s, "name": name.get(s), "points": p, "chg": cons[s].get("chg_pct")} for p, s in reversed(mov[-5:]) if p > 0]
    out["topDown"] = [{"sym": s, "name": name.get(s), "points": p, "chg": cons[s].get("chg_pct")} for p, s in mov[:5] if p < 0]
    # valuation (full market value / implied earnings)
    caps, earns, pes = 0.0, 0.0, []
    for r in rows:
        f = (details.get(r["sym"]) or {}).get("fund") or {}
        pe, mc = f.get("pe"), r.get("mcap")          # free-float market value: the index's own weighting
        if pe and pe > 0 and mc:
            caps += mc
            earns += mc / pe
            pes.append(pe)
    out["pe"] = caps / earns if earns else None
    out["peMedian"] = _median(pes)
    out["peCount"] = len(pes)
    out["totalMcap"] = sum(((details.get(r["sym"]) or {}).get("fund") or {}).get("mcapFull") or 0 for r in rows) or None
    out["totalFreeFloatMcap"] = sum(r.get("mcap") or 0 for r in rows) or None
    # earnings season: companies whose latest PSX quarter is the most common one
    latest = collections_counter([r["psx"].get("latest") for r in rows if r["psx"].get("latest")])
    season = latest[0][0] if latest else None
    agg = {"pat": [0.0, 0.0], "sales": [0.0, 0.0]}
    up = down = n = 0
    for r in rows:
        if r["psx"].get("latest") != season:
            continue
        g = (comps.get(r["sym"], {}).get("grid")) or {}
        p, s = g.get("pat") or {}, g.get("sales") or {}
        if p.get("cur") is not None and p.get("prev_y") is not None:
            n += 1
            agg["pat"][0] += p["cur"]
            agg["pat"][1] += p["prev_y"]
            up += p["cur"] > p["prev_y"]
            down += p["cur"] < p["prev_y"]
        if s.get("cur") is not None and s.get("prev_y") is not None:
            agg["sales"][0] += s["cur"]
            agg["sales"][1] += s["prev_y"]
    lyl = next((r["psx"].get("lyLabel") for r in rows if r["psx"].get("latest") == season and r["psx"].get("lyLabel")), None)
    out["season"] = {"quarter": season, "compare": lyl, "reported": sum(1 for r in rows if r["psx"].get("latest") == season),
                     "withLy": n, "up": up, "down": down,
                     "patGrowth": (agg["pat"][0] / agg["pat"][1] - 1) if agg["pat"][1] > 0 else None,
                     "salesGrowth": (agg["sales"][0] / agg["sales"][1] - 1) if agg["sales"][1] > 0 else None,
                     "pat": agg["pat"][0], "patLy": agg["pat"][1]}
    # sectors
    sec = {}
    for r in rows:
        k = r.get("sector") or "Other"
        c = cons.get(r["sym"], {})
        t = comps.get(r["sym"], {}).get("tech") or {}
        f = (details.get(r["sym"]) or {}).get("fund") or {}
        g = comps.get(r["sym"], {}).get("grid") or {}
        d = sec.setdefault(k, {"sector": k, "count": 0, "weight": 0.0, "dayW": 0.0, "dayWt": 0.0, "r1m": [0.0, 0.0],
                               "rytd": [0.0, 0.0], "pat": [0.0, 0.0], "pes": [], "syms": []})
        d["count"] += 1
        d["syms"].append(r["sym"])
        w = c.get("weight") or 0
        d["weight"] += w
        if c.get("chg_pct") is not None and w:
            d["dayW"] += c["chg_pct"] * w
            d["dayWt"] += w
        mc = r.get("mcap") or 0
        for key, rk in (("r1m", "1M"), ("rytd", "YTD")):
            v = ((t.get("returns") or {}).get(rk) or {}).get("value")
            if v is not None and mc:
                d[key][0] += v * mc
                d[key][1] += mc
        p = g.get("pat") or {}
        if r["psx"].get("latest") == season and p.get("cur") is not None and p.get("prev_y") is not None:
            d["pat"][0] += p["cur"]
            d["pat"][1] += p["prev_y"]
        if f.get("pe") and f["pe"] > 0:
            d["pes"].append(f["pe"])
    out["sectors"] = sorted([{
        "sector": d["sector"], "count": d["count"], "weight": d["weight"], "syms": d["syms"],
        "dayChg": d["dayW"] / d["dayWt"] if d["dayWt"] else None,
        "ret1m": d["r1m"][0] / d["r1m"][1] if d["r1m"][1] else None,
        "retYtd": d["rytd"][0] / d["rytd"][1] if d["rytd"][1] else None,
        "patGrowth": (d["pat"][0] / d["pat"][1] - 1) if d["pat"][1] > 0 else None,
        "peMedian": _median(d["pes"])} for d in sec.values()], key=lambda x: (-x["weight"], -x["count"], x["sector"]))
    out["summary"] = index_text(out)
    return out


def collections_counter(xs):
    import collections
    return collections.Counter(xs).most_common()


def index_text(o):
    s = []
    it = o.get("tech")
    if it:
        r = it.get("returns") or {}
        def rv(k):
            v = (r.get(k) or {}).get("value")
            return f"{v * 100:+.1f}%" if v is not None else "n/a"
        s.append(f"The KSE-100 closed at {it['close']:,.0f} on {_fmt_date(it['asOf'])}: {rv('1W')} over one week, "
                 f"{rv('1M')} over one month, {rv('YTD')} since the start of {it['asOf'][:4]} and {rv('1Y')} over one year.")
        s.append(f"It is {abs(it['high52']['fromHigh']) * 100:.1f}% below its 52-week high of {it['high52']['value']:,.0f} "
                 f"({_fmt_date(it['high52']['date'])}) and {it['low52']['fromLow'] * 100:.1f}% above its 52-week low of "
                 f"{it['low52']['value']:,.0f} ({_fmt_date(it['low52']['date'])}).")
    b = o.get("breadth") or {}
    if b.get("total"):
        s.append(f"In the latest session {b['up']} index stocks rose, {b['down']} fell and {b['flat']} were unchanged.")
    if o.get("withSma200"):
        s.append(f"{o['aboveSma200']} of {o['withSma200']} stocks trade above their 200-day average and "
                 f"{o['aboveSma50']} of {o['withTech']} above their 50-day average.")
    if o.get("pe"):
        s.append(f"On the last 12 months' earnings the index trades at {o['pe']:.1f}x (weighted by free-float market value, as the index is; "
                 f"median stock {o['peMedian']:.1f}x, {o['peCount']} profitable companies).")
    se = o.get("season") or {}
    if se.get("patGrowth") is not None:
        s.append(f"Results for {se['quarter']}: {se['reported']} companies have reported; combined company-only profit after tax "
                 f"is {se['patGrowth'] * 100:+.1f}% versus {se['compare']} and combined sales {se['salesGrowth'] * 100:+.1f}%; "
                 f"{se['up']} companies grew profit and {se['down']} saw it fall.")
    return s
