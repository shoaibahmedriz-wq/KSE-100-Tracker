"""Foreign and local investors' portfolio flows on PSX (FIPI / LIPI).

The figures are NCCPL's (National Clearing Company of Pakistan). NCCPL's own site sits behind a browser check that
automated readers cannot pass, so they are read from investify.pk's FIPI/LIPI page, which republishes NCCPL's daily
figures, and checked for consistency (foreign and local net flows must cancel; the latest day's investor types must
add up to the day's total). History is kept in docs/data/flows.json and extended each day.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import requests

URL = "https://www.investify.pk/fipi-lipi"
PERIODS = [("latest", "Latest day"), ("week", "This week"), ("month", "This month"), ("fy", "Fiscal year to date")]
PKT = dt.timezone(dt.timedelta(hours=5))


def _objs(text):
    t = text.replace('\\"', '"')
    for m in re.finditer(r'\{"[a-zA-Z_]+":[^{}]{0,600}\}', t):
        try:
            yield json.loads(m.group(0))
        except Exception:
            continue


def read(session):
    r = session.get(URL, timeout=60)
    r.raise_for_status()
    days, sides, types, secs, seclabel = {}, {}, [], [], {}
    for o in _objs(r.text):
        k = set(o)
        if k == {"date", "usd", "pkr", "close"} and re.match(r"\d{4}-\d{2}-\d{2}$", str(o["date"])):
            days[o["date"]] = {"d": o["date"], "usd": o["usd"], "pkr": o["pkr"], "close": o["close"]}
        elif k == {"key", "label", "side"}:
            sides[o["key"]] = (o["label"], o["side"])
        elif k == {"key", "label", "usd"}:
            types.append(o)
        elif k == {"client", "sector", "usd", "pkr"}:
            secs.append(o)
        elif k == {"key", "label"}:
            seclabel[o["key"]] = o["label"]
    if len(days) < 20:
        raise ValueError(f"only {len(days)} daily figures found")
    out = {"days": sorted(days.values(), key=lambda x: x["d"])}
    last = out["days"][-1]
    # investor types: one block per period, in the page's order
    n = len(sides) or 11
    blocks = [types[i:i + n] for i in range(0, len(types) - n + 1, n)][:len(PERIODS)]
    tp = {}
    for (pk, label), blk in zip(PERIODS, blocks):
        rows = [{"type": b["label"], "key": b["key"], "side": (sides.get(b["key"]) or ("", "local"))[1], "usd": b["usd"]} for b in blk]
        f = sum(x["usd"] for x in rows if x["side"] == "foreign")
        l = sum(x["usd"] for x in rows if x["side"] != "foreign")
        if abs(f + l) > max(50_000, 0.02 * (abs(f) + abs(l))):
            continue                                   # foreign and local must cancel: skip a block that doesn't
        tp[pk] = {"label": label, "rows": rows, "foreign": f}
    if "latest" in tp and abs(tp["latest"]["foreign"] - last["usd"]) > max(20_000, 0.03 * abs(last["usd"])):
        raise ValueError("latest investor types do not add up to the day's foreign total")
    if "latest" in tp:
        tp["latest"]["when"] = dt.date.fromisoformat(last["d"]).strftime("%A %d %B %Y").replace(" 0", " ")
    out["types"] = tp
    # sector-wise: one block per period; a block ends when a (client, sector) pair repeats
    chunks, cur, seen = [], [], set()
    for o in secs:
        key = (o["client"], o["sector"])
        if key in seen:
            chunks.append(cur)
            cur, seen = [], set()
        cur.append(o)
        seen.add(key)
    if cur:
        chunks.append(cur)
    fside = {k for k, v in sides.items() if v[1] == "foreign"}
    sec_out = {}
    for (pk, label), ch in zip(PERIODS, chunks):
        agg = {}
        for o in ch:
            a = agg.setdefault(o["sector"], {"sector": seclabel.get(o["sector"]) or o["sector"].replace("-", " ").capitalize(), "foreign": 0, "local": 0})
            a["foreign" if o["client"] in fside else "local"] += o["usd"]
        tot = sum(a["foreign"] for a in agg.values())
        if pk in tp and abs(tot - tp[pk]["foreign"]) > max(50_000, 0.05 * abs(tp[pk]["foreign"])):
            continue                                   # sector split must match that period's foreign total
        sec_out[pk] = sorted(agg.values(), key=lambda a: a["foreign"])
    out["sectors"] = sec_out
    return out


def update(path: Path, min_hours=3):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    now = dt.datetime.now(PKT)
    if data.get("updated"):
        try:
            if now - dt.datetime.fromisoformat(data["updated"]) < dt.timedelta(hours=min_hours):
                return "flows: read recently, skipped"
        except Exception:
            pass
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (KSE-100 tracker; daily FIPI/LIPI)"})
    got = read(s)
    days = {x["d"]: x for x in data.get("days", [])}
    days.update({x["d"]: x for x in got["days"]})
    data["days"] = sorted(days.values(), key=lambda x: x["d"])
    if got["types"]:
        data["types"] = got["types"]
    if got["sectors"]:
        data["sectors"] = got["sectors"]
    data["updated"] = now.isoformat(timespec="minutes")
    data["source"] = {"data": "NCCPL", "via": URL}
    path.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    return f"flows: {len(data['days'])} days to {data['days'][-1]['d']}, types {list(got['types'])}, sectors {list(got['sectors'])}"


if __name__ == "__main__":
    import sys
    print(update(Path(sys.argv[1] if len(sys.argv) > 1 else "docs/data/flows.json"), 0))
