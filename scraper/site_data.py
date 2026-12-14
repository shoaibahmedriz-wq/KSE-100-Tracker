"""Turns tracker state into the JSON files the portal reads (docs/data)."""
from __future__ import annotations

import datetime as dt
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
    for fk, pk, ck, cpk in (("cur_cum", "cur_cum", "prev_cum", "prev_cum"), ("prev_cum", "prev_cum", "cur_cum", "cur_cum")):
        v = eps.get(fk)
        if v is None or not single or any(_close(v, x, 0.03) for x in single | multi):
            continue
        # not confirmable from PSX: keep only if consistent with profit (share count roughly unchanged)
        oe, op_, mp = eps.get(ck), pat.get(cpk), pat.get(pk)
        if oe and op_ and mp and op_ != 0 and _close(v, oe * mp / op_, 0.15):
            continue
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


def _period_label(p):
    k, e = p.get("period_kind"), p.get("period_end")
    if not k and not e:
        return None
    try:
        e = dt.date.fromisoformat(e).strftime("%d %b %Y") if e else ""
    except ValueError:
        pass
    return f"{(k or '').title()} ended {e}".strip()


def _basis_summary(stm, basis):
    s = stm.get(basis) or {}
    if not s:
        return None
    rv, rvp, l1 = _best(s.get("Revenue"))
    pt, ptp, l2 = _best(s.get("PAT"))
    ep, epp, l3 = _best(s.get("EPS"))
    return {"rev": rv, "revYoY": _pct(rv, rvp), "pat": pt, "patYoY": _pct(pt, ptp),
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
    nd = numeric_drivers(verified_stm) if verified_stm else None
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
    return {"why": short, "whyPeriod": (nd or {}).get("basisLabel"), "reasonsSource": reasons_src,
            "oneOff": bool(oneoffs or flags),
            "oneOffNote": (flags[0] if flags else (oneoffs[0]["text"] if oneoffs else None)),
            "reasons": reasons, "oneOffs": oneoffs, "drivers": nd}


def calib_doc(p, st):
    stm, _ = calibrate(p.get("statements") or {}, st.get("series") or [])
    return dict(p, statements=stm)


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


def fy_end_month(st, res, series):
    """Company's financial year-end month: from verified figures, from 'year ended' titles,
    or from an annual document. None if unknown."""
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


def numeric_drivers(stm):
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
    for line in DRIVER_LINES:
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
    for line, effect, c, p_ in effects[:5]:
        mag_c, mag_p = abs(c), abs(p_)
        pct_chg = (mag_c - mag_p) / mag_p * 100 if mag_p else None
        if line in EXPENSE_LINES:
            word = "rose" if mag_c > mag_p else "fell"
        else:
            word = "rose" if c > p_ else "fell"
        share = effect / abs(d_pat) if d_pat else None
        pc_txt = f" {abs(pct_chg):.0f}%" if pct_chg is not None and abs(pct_chg) < 1000 else ""
        txt = (f"{line} {word}{pc_txt} ({_fmt_m(mag_p)} → {_fmt_m(mag_c)}), "
               f"{'adding' if effect > 0 else 'taking'} {_fmt_m(effect)} {'to' if effect > 0 else 'from'} profit")
        if share is not None and abs(d_pat) > 0.02 * max(abs(pp), 1) and abs(share) <= 5:
            txt += f" ({abs(share)*100:.0f}% of the change)"
        items.append({"label": line, "effect": effect, "share": share, "text": txt + "."})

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
    for line, effect, c, p_ in effects:
        share = effect / abs(d_pat) if d_pat else 0
        if line in ("Other income", "Associates", "Provisions") and d_pat and abs(share) >= 0.5 and \
                abs(effect) >= 0.1 * max(abs(pp), 1) and (effect > 0) == (d_pat > 0):
            flags.append(f"{abs(share)*100:.0f}% of the profit {'increase' if d_pat > 0 else 'decrease'} came from "
                         f"{line.lower()}, not core operations; check whether it is one-off.")
    gpe = next((e for e in effects if e[0] == "Gross profit"), None)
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


def write_site_data(state, out_dir: Path):
    out_dir = Path(out_dir)
    comps = state.get("companies", {})
    cons = state.get("constituents") or [{"symbol": s} for s in comps]
    cname = {c["symbol"]: c.get("name") for c in cons}
    cinfo = {c["symbol"]: c for c in cons}
    order = [c["symbol"] for c in sorted(cons, key=lambda c: -(c.get("weight") or 0))]

    rows = []
    for sym in order:
        st = comps.get(sym, {})
        hist = st.get("history", {})
        res = hist.get(st.get("latest_result_url") or "", {})
        g = st.get("grid") or {}
        stm, check = calibrate(res.get("statements", {}), st.get("series") or [])
        res = dict(res, statements=stm)
        unc, con = _basis_summary(stm, "Unconsolidated"), _basis_summary(stm, "Consolidated")
        if check == "mismatch" and g.get("pat"):
            unc, con = None, None          # PDF layout not read reliably: never show doubtful figures
        if con and unc and con.get("pat") and unc.get("pat") and not (0.02 < abs(con["pat"] / unc["pat"]) < 50):
            con = None                     # consolidated figures implausible against standalone
        if unc is None and g.get("pat"):
            # PDF unreadable: fall back to PSX's own standalone quarter (always available)
            gs, gp, ge = g.get("sales") or {}, g.get("pat") or {}, g.get("eps") or {}
            unc = {"rev": gs.get("cur"), "revYoY": gs.get("yoy"), "pat": gp.get("cur"), "patYoY": gp.get("yoy"),
                   "eps": ge.get("cur"), "epsLY": ge.get("prev_y"), "epsYoY": ge.get("yoy"),
                   "figures": f"PSX {g.get('latest_period')}"}
            check = "psx" if check != "mismatch" else "psx-corrected"
        series = st.get("series") or []
        fy = fy_end_month(st, res, series)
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
        for b in (unc, con):
            if b:
                b["period"], b["cmpPeriod"] = fig_period(b.get("figures"))
                b["source"] = "PSX" if (b.get("figures") or "").startswith("PSX") else "Company report"
        if res and dp:
            kind_txt = {"quarter": "Quarter", "half year": "Half year", "nine months": "Nine months", "year": "Full year"}.get(res.get("period_kind") or "", "Period")
            report_period = f"{kind_txt} ended {dp['end']}"
        elif latest:
            report_period = f"No recent report: latest PSX figures are for {latest['months']}"
        else:
            report_period = None
        if st.get("error"):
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
                       for k, src in (("", "cur"), ("QoQ", "qoq"), ("YoY", "yoy"))}},
            "payout": res.get("current_dividend") or _review_dividend(st) or None,
            "stale": _stale_months(series, fy) if fy else _stale(g.get("latest_period")),
            **_why_fields(st, res, stm if check == "verified" else None, dp),
            "status": status, "check": check, "pdf": res.get("url"), "hasReview": bool(st.get("review_points")),
        }
        rows.append(row)

        hist_list = sorted((p for p in hist.values() if "other than" not in (p.get("title") or "").lower()),
                           key=lambda p: p.get("date") or "", reverse=True)
        detail = {
            **row,
            "pdfCheck": check,
            "results": [{"date": p.get("date"), "period": _period_label(p), "periods": doc_periods(p), "title": p.get("title"),
                         "status": p.get("status"), "url": p.get("url"),
                         "type": p.get("type"), "source": p.get("source"),
                         "payout": p.get("current_dividend"),
                         "rows": _statement_rows(calib_doc(p, st))} for p in hist_list],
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
            "updated": st.get("updated"),
        }
        _write(out_dir / "companies" / f"{sym}.json", detail)
        for k in ("reasons", "oneOffs", "drivers"):      # keep the summary file light
            row.pop(k, None)

    runs = state.get("runs") or []
    last = runs[-1] if runs else {}
    _write(out_dir / "summary.json", {
        "generated": dt.datetime.now(dt.timezone(dt.timedelta(hours=5))).isoformat(timespec="minutes"),
        "lastRun": last, "runs": runs[-10:], "companies": rows})
