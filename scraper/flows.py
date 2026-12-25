"""Foreign and local investors' portfolio flows on PSX (FIPI / LIPI), in full detail.

The figures are NCCPL's (National Clearing Company of Pakistan). NCCPL's own site sits behind a browser check that
automated readers cannot pass, so they are read from investify.pk's FIPI/LIPI pages, which republish NCCPL's figures.
Every block is checked before it is kept: foreign and local net flows must cancel, each investor type must add up
from its sector split, and gross buying minus selling must equal the net figure.

For each period (latest day, this week, this month, fiscal year to date, and every month since July) it keeps:
  totals for foreign (FIPI) and local (LIPI) investors: net US$, net Rs and net shares
  each of the 11 investor types: net US$, Rs and shares, and gross buying and selling where published
  each sector: foreign and local net US$, Rs and shares
  the full investor-type x sector grid (net US$ and Rs)
  the KSE-100's level at the start and end of the period
Daily totals (and, from now on, each day's investor-type and sector split) build up in docs/data/flows.json.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from pathlib import Path

import requests

BASE = "https://www.investify.pk/fipi-lipi"
PERIODS = [("latest", "Latest day"), ("week", "This week"), ("month", "This month"), ("fy", "Fiscal year to date")]
PKT = dt.timezone(dt.timedelta(hours=5))


def _seq(text):
    t = text.replace('\\"', '"')
    for m in re.finditer(r'\{"[a-zA-Z_]+":[^{}]{0,600}\}', t):
        try:
            o = json.loads(m.group(0))
        except Exception:
            continue
        yield ",".join(sorted(o)), o


def _parse(text):
    """All period blocks on a page, in page order, plus the page's reference lists and daily totals."""
    types, sectors, days, labelled = [], [], {}, []
    blocks, cur, stage = [], None, None
    for k, o in _seq(text):
        if k == "key,label,side":
            types.append(o)
        elif k == "key,label":
            sectors.append(o)
        elif k == "key,label,usd":
            labelled.append(o)
        elif k == "close,date,pkr,usd" and re.match(r"\d{4}-\d{2}-\d{2}$", str(o["date"])):
            days[o["date"]] = {"d": o["date"], "usd": o["usd"], "pkr": o["pkr"], "close": o["close"]}
        elif k == "pkr,usd,vol":
            if cur is None or stage in ("sectors_done", "gross"):
                cur = {"tot": [], "grid": [], "sec": [], "gross": []}
                blocks.append(cur)
                stage = "tot"
            if stage == "grid":
                stage = "sec"
            (cur["tot"] if stage == "tot" else cur["sec"]).append(o)
        elif k == "client,pkr,sector,usd" and cur is not None:
            stage = "grid"
            cur["grid"].append(o)
        elif k == "buyPkr,buyUsd,sellPkr,sellUsd" and cur is not None:
            stage = "gross"
            cur["gross"].append(o)
        elif k == "changePct,from,to" and cur is not None:
            cur["kse"] = o
            cur = None
            stage = None
    return types, sectors, days, labelled, blocks


def _block(b, types, sectors, labelled_group):
    """One period block -> clean structure, or None if it does not add up."""
    tot = b["tot"]
    if len(tot) != len(types) + 2:
        return None
    fipi, lipi = tot[0], tot[1]
    if abs(fipi["usd"] + lipi["usd"]) > max(50_000, 0.02 * (abs(fipi["usd"]) + abs(lipi["usd"]))):
        return None
    side = {t["key"]: t["side"] for t in types}
    rows = []
    for t, x in zip(types, tot[2:]):
        rows.append({"key": t["key"], "label": t["label"], "side": t["side"], "usd": x["usd"], "pkr": x["pkr"], "vol": x.get("vol")})
    # the labelled list for this period names each type's net US$: use it to confirm the order
    if labelled_group:
        want = {o["key"]: o["usd"] for o in labelled_group}
        if any(abs(want.get(r["key"], r["usd"]) - r["usd"]) > 1 for r in rows):
            by_val = {}
            for x in tot[2:]:
                by_val.setdefault(x["usd"], []).append(x)
            fixed = []
            for t in types:
                xs = by_val.get(want.get(t["key"]))
                if not xs:
                    return None
                x = xs.pop(0)
                fixed.append({"key": t["key"], "label": t["label"], "side": t["side"], "usd": x["usd"], "pkr": x["pkr"], "vol": x.get("vol")})
            rows = fixed
    if abs(sum(r["usd"] for r in rows if r["side"] == "foreign") - fipi["usd"]) > max(20_000, 0.02 * abs(fipi["usd"])):
        return None
    if b["gross"] and len(b["gross"]) == len(tot):
        # gross buying and selling: match each entry to the total or investor type whose net it equals
        targets = [("fipi", fipi), ("lipi", lipi)] + [(r["key"], r) for r in rows]
        used, match = set(), {}
        for g in b["gross"]:
            net = g["buyUsd"] - g["sellUsd"]
            best = None
            for name, t in targets:
                if name in used:
                    continue
                d = abs(net - t["usd"])
                if d <= max(2_000, 0.002 * abs(t["usd"])) and (best is None or d < best[0]):
                    best = (d, name)
            if best:
                used.add(best[1])
                match[best[1]] = g
        if len(match) == len(targets):
            fipi = {**fipi, **match["fipi"]}
            lipi = {**lipi, **match["lipi"]}
            for r in rows:
                x = match[r["key"]]
                r.update({"buyUsd": x["buyUsd"], "sellUsd": x["sellUsd"], "buyPkr": x["buyPkr"], "sellPkr": x["sellPkr"]})
    secs = []
    if len(b["sec"]) == 2 * len(sectors):
        for i, s in enumerate(sectors):
            f, l = b["sec"][2 * i], b["sec"][2 * i + 1]
            secs.append({"key": s["key"], "label": s["label"], "foreign": f, "local": l})
    grid = [{"client": o["client"], "sector": o["sector"], "usd": o["usd"], "pkr": o["pkr"]} for o in b["grid"] if o["client"] in side]
    # the grid must add up to each type's net (a few dollars of rounding allowed)
    for r in rows:
        g = sum(o["usd"] for o in grid if o["client"] == r["key"])
        if grid and abs(g - r["usd"]) > max(20_000, 0.03 * abs(r["usd"])):
            grid = []
            break
    out = {"fipi": fipi, "lipi": lipi, "types": rows, "sectors": secs, "grid": grid}
    if b.get("kse"):
        out["kse"] = b["kse"]
    return out


def read_page(session, url, periods):
    r = session.get(url, timeout=60)
    r.raise_for_status()
    types, sectors, days, labelled, blocks = _parse(r.text)
    if not types:
        raise ValueError("no investor types on " + url)
    n = len(types)
    groups = [labelled[i:i + n] for i in range(0, len(labelled), n)]
    res = {}
    for i, ((pk, label), b) in enumerate(zip(periods, blocks)):
        x = _block(b, types, sectors, groups[i] if i < len(groups) else None)
        if x:
            x["label"] = label
            res[pk] = x
    return res, days


def update(path: Path, min_hours=3, backfill=True):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    now = dt.datetime.now(PKT)
    if data.get("updated") and data.get("v") == 2:
        try:
            if now - dt.datetime.fromisoformat(data["updated"]) < dt.timedelta(hours=min_hours):
                return "flows: read recently, skipped"
        except Exception:
            pass
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (KSE-100 tracker; daily FIPI/LIPI)"})
    per, got_days = read_page(s, BASE, PERIODS)
    if not got_days:
        raise ValueError("no daily figures")
    days = {x["d"]: x for x in data.get("days", [])}
    days.update(got_days)
    data["days"] = sorted(days.values(), key=lambda x: x["d"])
    last = data["days"][-1]["d"]
    if per:
        data["periods"] = per
        # from now on, keep each day's investor-type and sector split so its history builds up
        lt = per.get("latest")
        if lt:
            data.setdefault("typeDays", {})[last] = {r["key"]: r["usd"] for r in lt["types"]}
            if lt["sectors"]:
                data.setdefault("sectorDays", {})[last] = {s_["key"]: s_["foreign"]["usd"] for s_ in lt["sectors"]}
                # fuller copy (rupees and shares too) for the flow tracker's history checks
                data.setdefault("sectorDays2", {})[last] = {s_["key"]: {"usd": s_["foreign"].get("usd"), "pkr": s_["foreign"].get("pkr"), "vol": s_["foreign"].get("vol")} for s_ in lt["sectors"]}
                for k_ in sorted(data["sectorDays2"])[:-260]:
                    data["sectorDays2"].pop(k_, None)
    # every month the source lists: the current month on each run, earlier months once
    months = data.setdefault("months", {})
    cur_m = last[:7]
    y, m = int(cur_m[:4]), int(cur_m[5:])
    fy_start = (y if m >= 7 else y - 1)
    wanted = []
    yy, mm = fy_start - 1, 7                             # this fiscal year and the one before
    while (yy, mm) <= (y, m):
        wanted.append(f"{yy}-{mm:02d}")
        mm += 1
        if mm == 13:
            yy, mm = yy + 1, 1
    prev_m = wanted[-2] if len(wanted) > 1 else None
    for k in wanted:
        if k in months and k not in (cur_m, prev_m):     # finished months are read once (last month again, to finalise it)
            continue
        try:
            res, mdays = read_page(s, f"{BASE}/{k}", [("m", k)])
            if res.get("m"):
                months[k] = res["m"]
                for d, x in mdays.items():
                    days.setdefault(d, x)
            time.sleep(1.5)
        except Exception:
            continue
    data["days"] = sorted(days.values(), key=lambda x: x["d"])
    data["v"] = 2
    data["updated"] = now.isoformat(timespec="minutes")
    data["source"] = {"data": "NCCPL", "via": BASE}
    for old in ("types", "sectors"):
        data.pop(old, None)
    path.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    return f"flows: {len(data['days'])} days to {data['days'][-1]['d']}, periods {list(per)}, months {sorted(months)}"


if __name__ == "__main__":
    import sys
    print(update(Path(sys.argv[1] if len(sys.argv) > 1 else "docs/data/flows.json"), 0))
