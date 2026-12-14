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


def _verify(unc_stm, series):
    """'verified' when the PDF's unconsolidated PAT or EPS matches a PSX quarter (or the sum of
    quarters for cumulative figures); 'mismatch' when PSX has the period but numbers differ;
    None when there is nothing to compare."""
    if not unc_stm or not series:
        return None
    pats = [x.get("pat") for x in series]
    epss = [x.get("eps") for x in series]
    cands_pat, cands_eps = set(), set()
    for n in range(len(series)):
        for k in (1, 2, 3, 4):
            win = series[max(0, n - k + 1): n + 1]
            if len(win) == k and all(w.get("pat") is not None for w in win):
                cands_pat.add(sum(w["pat"] for w in win))
            if len(win) == k and all(w.get("eps") is not None for w in win):
                cands_eps.add(round(sum(w["eps"] for w in win), 2))
    vals = []
    for key, cands in (("PAT", cands_pat), ("EPS", cands_eps)):
        r = unc_stm.get(key) or {}
        for v in (r.get("cur_q"), r.get("cur_cum")):
            if v is not None:
                vals.append(any(_close(v, c, 0.015 if key == "PAT" else 0.02) for c in cands))
    if not vals:
        return None
    return "verified" if any(vals) else "mismatch"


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
        stm = res.get("statements", {})
        unc, con = _basis_summary(stm, "Unconsolidated"), _basis_summary(stm, "Consolidated")
        g = st.get("grid") or {}
        check = _verify(stm.get("Unconsolidated") or {}, st.get("series") or [])
        if unc is None and g.get("pat"):
            # PDF unreadable: fall back to PSX's own standalone quarter (always available)
            gs, gp, ge = g.get("sales") or {}, g.get("pat") or {}, g.get("eps") or {}
            unc = {"rev": gs.get("cur"), "revYoY": gs.get("yoy"), "pat": gp.get("cur"), "patYoY": gp.get("yoy"),
                   "eps": ge.get("cur"), "epsLY": ge.get("prev_y"), "epsYoY": ge.get("yoy"),
                   "figures": f"PSX {g.get('latest_period')}"}
            check = "psx"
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
            "announced": res.get("date"), "period": _period_label(res) if res else None,
            "docType": res.get("type"),
            "unc": unc, "con": con,
            "psx": {"latest": g.get("latest_period"),
                    **{f"{m}{k}": (g.get(m) or {}).get(src) for m in ("sales", "pat", "eps")
                       for k, src in (("", "cur"), ("QoQ", "qoq"), ("YoY", "yoy"))}},
            "payout": "; ".join((res.get("dividends") or []) + (res.get("bonus") or [])) or None,
            "status": status, "check": check, "pdf": res.get("url"), "hasReview": bool(st.get("review_points")),
        }
        rows.append(row)

        hist_list = sorted(hist.values(), key=lambda p: p.get("date") or "", reverse=True)
        detail = {
            **row,
            "results": [{"date": p.get("date"), "period": _period_label(p), "title": p.get("title"),
                         "status": p.get("status"), "url": p.get("url"),
                         "type": p.get("type"), "source": p.get("source"),
                         "payout": "; ".join((p.get("dividends") or []) + (p.get("bonus") or [])) or None,
                         "rows": _statement_rows(p)} for p in hist_list],
            "quarterly": ({"periods": [x["label"] for x in st["series"]],
                           "sales": [x.get("sales") for x in st["series"]],
                           "pat": [x.get("pat") for x in st["series"]],
                           "eps": [x.get("eps") for x in st["series"]],
                           "derived": [x.get("derived", False) for x in st["series"]]}
                          if st.get("series") else None),
            "review": {"title": st.get("review_title"), "date": st.get("review_date"),
                       "url": st.get("review_url"), "points": st.get("review_points") or []},
            "announcements": st.get("announcements") or [],
            "updated": st.get("updated"),
        }
        _write(out_dir / "companies" / f"{sym}.json", detail)

    runs = state.get("runs") or []
    last = runs[-1] if runs else {}
    _write(out_dir / "summary.json", {
        "generated": dt.datetime.now(dt.timezone(dt.timedelta(hours=5))).isoformat(timespec="minutes"),
        "lastRun": last, "runs": runs[-10:], "companies": rows})
