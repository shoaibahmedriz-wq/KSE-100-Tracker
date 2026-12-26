"""Technical and fundamental analysis helpers (pure Python, no third-party libraries).

Everything here is descriptive: it states what the numbers are and how analysts commonly read
them. Nothing here is a recommendation to buy or sell.
"""
from __future__ import annotations

import datetime as dt
import math
import statistics

PKT = dt.timezone(dt.timedelta(hours=5))


# ---------------------------------------------------------------- basic series maths
def sma(vals, n):
    out, s = [], 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out


def ema(vals, n):
    out, k, e = [], 2 / (n + 1), None
    for i, v in enumerate(vals):
        if i < n - 1:
            out.append(None)
            continue
        if e is None:
            e = sum(vals[i - n + 1: i + 1]) / n
        else:
            e = v * k + e * (1 - k)
        out.append(e)
    return out


def rsi(vals, n=14):
    """Wilder's RSI."""
    if len(vals) <= n:
        return [None] * len(vals)
    out = [None] * len(vals)
    gains = [max(vals[i] - vals[i - 1], 0) for i in range(1, n + 1)]
    losses = [max(vals[i - 1] - vals[i], 0) for i in range(1, n + 1)]
    ag, al = sum(gains) / n, sum(losses) / n
    out[n] = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(vals)):
        ch = vals[i] - vals[i - 1]
        ag = (ag * (n - 1) + max(ch, 0)) / n
        al = (al * (n - 1) + max(-ch, 0)) / n
        out[i] = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def macd(vals, fast=12, slow=26, sig=9):
    ef, es = ema(vals, fast), ema(vals, slow)
    line = [a - b if a is not None and b is not None else None for a, b in zip(ef, es)]
    start = next((i for i, v in enumerate(line) if v is not None), None)
    signal = [None] * len(vals)
    if start is not None and len(vals) - start >= sig:
        s = ema([v for v in line[start:]], sig)
        signal[start:] = s
    hist = [a - b if a is not None and b is not None else None for a, b in zip(line, signal)]
    return line, signal, hist


def daily_returns(vals):
    return [vals[i] / vals[i - 1] - 1 for i in range(1, len(vals)) if vals[i - 1]]


# ---------------------------------------------------------------- price history
def clean_eod(raw, today=None):
    """PSX EOD rows [unix, close, volume, open] (newest first) -> ascending list of dicts,
    one per trading day, excluding today's still-forming bar before 5 PM Pakistan time."""
    now = dt.datetime.now(PKT)
    today = today or now.date()
    rows = {}
    for r in raw or []:
        try:
            d = dt.datetime.fromtimestamp(int(r[0]), PKT).date()
            c = float(r[1])
        except (TypeError, ValueError, IndexError):
            continue
        if c <= 0:
            continue
        if d == today and now.hour < 17:
            continue
        rows[d] = {"d": d.isoformat(), "c": c, "v": float(r[2]) if len(r) > 2 and r[2] is not None else 0.0}
    return [rows[k] for k in sorted(rows)]


def _ret(closes, dates, days_back, end_date):
    """Return over a calendar window ending on the last close."""
    target = end_date - dt.timedelta(days=days_back)
    idx = None
    for i in range(len(dates) - 1, -1, -1):
        if dates[i] <= target:
            idx = i
            break
    if idx is None:
        return None, None
    return closes[-1] / closes[idx] - 1, dates[idx].isoformat()


def _pivots(closes, dates, lookback=120, width=5):
    """Swing highs/lows over the last `lookback` sessions."""
    n = len(closes)
    start = max(width, n - lookback)
    highs, lows = [], []
    for i in range(start, n - width):
        win = closes[i - width: i + width + 1]
        if closes[i] == max(win):
            highs.append((closes[i], dates[i].isoformat()))
        if closes[i] == min(win):
            lows.append((closes[i], dates[i].isoformat()))
    return highs, lows


def _last_cross(a, b, dates):
    """Most recent date when series a crossed series b, and the direction."""
    for i in range(len(a) - 1, 0, -1):
        if None in (a[i], b[i], a[i - 1], b[i - 1]):
            break
        if (a[i] - b[i]) * (a[i - 1] - b[i - 1]) < 0:
            return dates[i].isoformat(), ("above" if a[i] > b[i] else "below")
    return None, None


def technicals(eod, index_eod=None, noun="share price", cur="Rs "):
    """Indicators for one price series. Returns None when there is too little history."""
    if len(eod) < 30:
        return None
    closes = [r["c"] for r in eod]
    vols = [r["v"] for r in eod]
    dates = [dt.date.fromisoformat(r["d"]) for r in eod]
    last, last_d = closes[-1], dates[-1]
    s20, s50, s200 = sma(closes, 20), sma(closes, 50), sma(closes, 200)
    r14 = rsi(closes)
    m_line, m_sig, m_hist = macd(closes)

    out = {"asOf": last_d.isoformat(), "close": round(last, 2),
           "prevClose": round(closes[-2], 2) if len(closes) > 1 else None}
    out["dayChange"] = (last / closes[-2] - 1) if len(closes) > 1 else None
    rets = {}
    # like PSX's data portal: windows count back from today's date (the last close is usually yesterday's)
    today = (dt.datetime.utcnow() + dt.timedelta(hours=5)).date()
    ref = today if last_d <= today <= last_d + dt.timedelta(days=4) else last_d
    for key, days in (("1W", 7), ("1M", 30), ("3M", 91), ("6M", 182), ("1Y", 365)):
        r, since = _ret(closes, dates, days, ref)
        rets[key] = {"value": r, "since": since}
    ytd_start = None
    for i in range(len(dates) - 1, -1, -1):
        if dates[i].year < last_d.year:
            ytd_start = i
            break
    rets["YTD"] = {"value": (last / closes[ytd_start] - 1) if ytd_start is not None else None,
                   "since": dates[ytd_start].isoformat() if ytd_start is not None else None}
    out["returns"] = rets

    yr = [(c, d) for c, d in zip(closes, dates) if d > last_d - dt.timedelta(days=365)]
    hi = max(yr, key=lambda x: x[0])
    lo = min(yr, key=lambda x: x[0])
    out["high52"] = {"value": round(hi[0], 2), "date": hi[1].isoformat(), "fromHigh": last / hi[0] - 1}
    out["low52"] = {"value": round(lo[0], 2), "date": lo[1].isoformat(), "fromLow": last / lo[0] - 1}

    def lastv(s):
        return round(s[-1], 2) if s and s[-1] is not None else None
    out["sma20"], out["sma50"], out["sma200"] = lastv(s20), lastv(s50), lastv(s200)
    out["rsi14"] = round(r14[-1], 1) if r14[-1] is not None else None
    out["macd"] = {"line": lastv(m_line), "signal": lastv(m_sig), "hist": lastv(m_hist)}
    out["macdCross"] = dict(zip(("date", "dir"), _last_cross(m_line, m_sig, dates)))
    out["goldenCross"] = dict(zip(("date", "dir"), _last_cross(s50, s200, dates)))

    # trend
    slope50 = (s50[-1] - s50[-11]) / s50[-11] if len(s50) > 11 and s50[-1] and s50[-11] else None
    if out["sma50"] and out["sma200"]:
        if last > out["sma50"] > out["sma200"] and (slope50 or 0) > 0:
            trend = "Uptrend"
        elif last < out["sma50"] < out["sma200"] and (slope50 or 0) < 0:
            trend = "Downtrend"
        else:
            trend = "Mixed / sideways"
    elif out["sma50"]:
        trend = "Uptrend" if last > out["sma50"] and (slope50 or 0) > 0 else \
                "Downtrend" if last < out["sma50"] and (slope50 or 0) < 0 else "Mixed / sideways"
    else:
        trend = None
    out["trend"] = trend
    out["sma50Slope10d"] = slope50

    # volatility, beta, volume
    dr = daily_returns(closes[-61:])
    out["vol30"] = statistics.pstdev(dr[-30:]) * math.sqrt(250) if len(dr) >= 30 else None
    if index_eod and len(index_eod) > 60:
        idx_map = {r["d"]: r["c"] for r in index_eod}
        pairs = [(eod[i]["c"] / eod[i - 1]["c"] - 1, idx_map[eod[i]["d"]] / idx_map[eod[i - 1]["d"]] - 1)
                 for i in range(max(1, len(eod) - 250), len(eod))
                 if eod[i]["d"] in idx_map and eod[i - 1]["d"] in idx_map]
        if len(pairs) >= 60:
            xs, ys = [p[1] for p in pairs], [p[0] for p in pairs]
            mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
            var = sum((x - mx) ** 2 for x in xs)
            out["beta"] = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var if var else None
            # risk & return statistics on the same days (daily returns, last ~250 sessions)
            n = len(xs)
            vs = sum((y - my) ** 2 for y in ys) / (n - 1)
            vm = var / (n - 1)
            cv = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (n - 1)
            dn = [min(y, 0.0) for y in ys]
            srt = sorted(ys)
            k = max(0, int(0.05 * n) - 1)
            out["stats"] = {
                "n": n, "from": eod[len(eod) - n]["d"] if isinstance(eod[len(eod) - n]["d"], str) else str(eod[len(eod) - n]["d"]),
                "to": str(eod[-1]["d"]),
                "mS": round(my, 7), "mM": round(mx, 7),          # mean daily return: share, KSE-100
                "vS": round(vs, 9), "vM": round(vm, 9),          # daily variance: share, KSE-100
                "cv": round(cv, 9),                              # daily covariance share vs KSE-100
                "dd": round(math.sqrt(sum(d * d for d in dn) / n), 7),   # daily downside deviation
                "var95": round(srt[k], 5),                       # worst 5% daily return (historical VaR)
                "up": sum(1 for y in ys if y > 0),
            }
    v20 = sum(vols[-20:]) / min(20, len(vols))
    v90 = sum(vols[-90:]) / min(90, len(vols))
    out["avgVol20"], out["avgVol90"] = round(v20), round(v90)
    out["volRatio"] = v20 / v90 if v90 else None
    out.update(volume_profile(eod, closes, vols, dates))

    highs, lows = _pivots(closes, dates)
    above = sorted([h for h in highs if h[0] > last * 1.005], key=lambda x: x[0])
    below = sorted([l for l in lows if l[0] < last * 0.995], key=lambda x: -x[0])
    out["resistance"] = {"value": round(above[0][0], 2), "date": above[0][1]} if above else None
    out["support"] = {"value": round(below[0][0], 2), "date": below[0][1]} if below else None

    out["history"] = long_term(closes, dates)
    # chart series: the full daily history (PSX closing files go back to early 2014), with open/high/low and
    # volume for candles; the page groups old days into weekly or monthly candles for long ranges
    k = 0
    r2 = lambda x: round(x, 2) if x is not None else None
    out["chart"] = {"d": [r["d"] for r in eod[k:]], "c": [round(c, 2) for c in closes[k:]],
                    "o": [r2(r.get("o")) for r in eod[k:]], "h": [r2(r.get("h")) for r in eod[k:]],
                    "l": [r2(r.get("l")) for r in eod[k:]], "v": [int(r["v"]) if r.get("v") else 0 for r in eod[k:]],
                    "s20": [r2(x) for x in s20[k:]],
                    "s50": [r2(x) for x in s50[k:]],
                    "s200": [r2(x) for x in s200[k:]],
                    "rsi": [round(x, 1) if x else None for x in r14[k:]]}
    out["summary"] = tech_summary(out, noun, cur)
    return out


def long_term(closes, dates):
    """Long-run record from the full daily history: returns over 3/5/10 years and since the first day
    (with yearly compound rates), all-time high and low, the deepest fall from a peak and calendar-year returns."""
    n = len(closes)
    if n < 30:
        return None
    last, last_d = closes[-1], dates[-1]
    out = {"since": dates[0].isoformat(), "sessions": n}
    rets = {}
    for key, yrs in (("3Y", 3), ("5Y", 5), ("10Y", 10)):
        tgt = last_d - dt.timedelta(days=round(365.25 * yrs))
        if dates[0] > tgt + dt.timedelta(days=10):
            continue
        i = max((j for j in range(n) if dates[j] <= tgt), default=0)
        if closes[i]:
            r = last / closes[i] - 1
            rets[key] = {"value": r, "cagr": (last / closes[i]) ** (1 / yrs) - 1, "since": dates[i].isoformat()}
    yrs_all = (last_d - dates[0]).days / 365.25
    if closes[0] and yrs_all >= 1:
        rets["All"] = {"value": last / closes[0] - 1, "cagr": (last / closes[0]) ** (1 / yrs_all) - 1,
                       "since": dates[0].isoformat()}
    out["returns"] = rets
    hi = max(range(n), key=lambda j: closes[j])
    lo = min(range(n), key=lambda j: closes[j])
    out["ath"] = {"v": round(closes[hi], 2), "d": dates[hi].isoformat()}
    out["atl"] = {"v": round(closes[lo], 2), "d": dates[lo].isoformat()}
    out["fromATH"] = last / closes[hi] - 1 if closes[hi] else None
    peak, peak_i, dd = closes[0], 0, (0.0, 0, 0)
    for j in range(1, n):
        if closes[j] > peak:
            peak, peak_i = closes[j], j
        elif peak and closes[j] / peak - 1 < dd[0]:
            dd = (closes[j] / peak - 1, peak_i, j)
    if dd[0] < 0:
        rec = next((dates[j].isoformat() for j in range(dd[2], n) if closes[j] >= closes[dd[1]]), None)
        out["maxDD"] = {"v": dd[0], "peak": dates[dd[1]].isoformat(), "trough": dates[dd[2]].isoformat(), "recovered": rec}
    yearly, prev_close = [], None
    for j in range(n):
        if j == n - 1 or dates[j + 1].year != dates[j].year:
            base = prev_close
            if base is None:                              # first (partial) year: from its first day
                base = closes[next(i for i in range(n) if dates[i].year == dates[j].year)]
            yearly.append({"y": dates[j].year, "r": closes[j] / base - 1 if base else None,
                           "part": prev_close is None or j == n - 1})
            prev_close = closes[j]
    out["yearly"] = yearly
    return out


def volume_profile(eod, closes, vols, dates):
    """How shares have been traded: volume against its average, buying vs selling pressure, value traded,
    recent unusual-volume days and price-action facts (streaks, 20-day breakouts, last day's range)."""
    out = {}
    n = len(closes)
    if n < 22:
        return out
    last_v = vols[-1]
    avg20_prev = sum(vols[-21:-1]) / 20
    out["lastVol"] = int(last_v)
    out["lastVolRatio"] = last_v / avg20_prev if avg20_prev else None
    # up-volume vs down-volume over 20 sessions (accumulation / distribution)
    up = sum(vols[i] for i in range(n - 20, n) if closes[i] > closes[i - 1])
    dn = sum(vols[i] for i in range(n - 20, n) if closes[i] < closes[i - 1])
    out["upDownVol20"] = up / dn if dn else None
    # on-balance volume: direction over 20 sessions
    obv, series = 0, []
    for i in range(1, n):
        obv += vols[i] if closes[i] > closes[i - 1] else -vols[i] if closes[i] < closes[i - 1] else 0
        series.append(obv)
    if len(series) > 21:
        rng = max(series[-60:]) - min(series[-60:]) or 1
        out["obvTrend20"] = (series[-1] - series[-21]) / rng
    out["valueTraded20"] = sum(c * v for c, v in zip(closes[-20:], vols[-20:])) / 20
    # unusual volume days in the last 3 months (2x their own previous 20-day average)
    spikes = []
    for i in range(max(21, n - 63), n):
        base = sum(vols[i - 20:i]) / 20
        if base and vols[i] >= 2 * base:
            spikes.append({"d": dates[i].isoformat(), "x": round(vols[i] / base, 1), "v": int(vols[i]),
                           "chg": closes[i] / closes[i - 1] - 1})
    out["volSpikes"] = sorted(spikes, key=lambda s: -s["x"])[:6]
    # price action
    streak, i = 0, n - 1
    while i > 0 and closes[i] != closes[i - 1] and ((closes[i] > closes[i - 1]) == (closes[-1] > closes[-2])):
        streak += 1
        i -= 1
    out["streak"] = streak if closes[-1] > closes[-2] else -streak
    hi20, lo20 = max(closes[-21:-1]), min(closes[-21:-1])
    out["break20"] = "up" if closes[-1] > hi20 else "down" if closes[-1] < lo20 else None
    last = eod[-1]
    if last.get("h") and last.get("l"):
        out["dayRange"] = {"h": last["h"], "l": last["l"], "o": last.get("o"),
                           "pos": (last["c"] - last["l"]) / (last["h"] - last["l"]) if last["h"] > last["l"] else None}
        rngs = [(r["h"] - r["l"]) / r["c"] for r in eod[-20:] if r.get("h") and r.get("l") and r.get("c")]
        out["avgRange20"] = sum(rngs) / len(rngs) if rngs else None
    return out


def _pct(x, d=1):
    return f"{x * 100:+.{d}f}%"


def _d(iso):
    try:
        return dt.date.fromisoformat(iso).strftime("%d %b %Y")
    except (TypeError, ValueError):
        return iso


def tech_summary(t, noun="share price", cur="Rs "):
    """Plain-language description of the technical picture."""
    s = []
    last = t["close"]
    m = lambda v: f"{cur}{v:,.2f}" if cur else f"{v:,.0f}"
    The = noun[0].upper() + noun[1:]
    s.append(f"Closed at {m(last)} on {_d(t['asOf'])}.")
    pos = []
    for key, name in (("sma50", "50-day"), ("sma200", "200-day")):
        if t.get(key):
            pos.append(f"{'above' if last > t[key] else 'below'} its {name} average ({m(t[key])})")
    if pos:
        s.append(f"The {noun} is " + " and ".join(pos) + ".")
    if t.get("trend"):
        s.append({"Uptrend": f"Trend: uptrend ({noun} above a rising 50-day average, which is above the 200-day).",
                  "Downtrend": f"Trend: downtrend ({noun} below a falling 50-day average, which is below the 200-day).",
                  "Mixed / sideways": "Trend: mixed / sideways (the averages do not line up in one direction)."}[t["trend"]])
    gc = t.get("goldenCross") or {}
    if gc.get("date"):
        s.append(f"The 50-day average last crossed {gc['dir']} the 200-day average on {_d(gc['date'])} "
                 f"({'a so-called golden cross' if gc['dir'] == 'above' else 'a so-called death cross'}).")
    if t.get("rsi14") is not None:
        r = t["rsi14"]
        zone = (f"in the overbought zone (above 70), which technical analysts read as the {noun} being stretched after a strong run"
                if r >= 70 else
                f"in the oversold zone (below 30), which technical analysts read as the {noun} being stretched after a sharp fall"
                if r <= 30 else "in the neutral range (30–70)")
        s.append(f"14-day RSI is {r:.0f}, {zone}.")
    mc_ = t.get("macd") or {}
    if mc_.get("hist") is not None:
        mc = t.get("macdCross") or {}
        s.append(f"MACD is {'above' if mc_['hist'] > 0 else 'below'} its signal line"
                 + (f" (crossed on {_d(mc['date'])})" if mc.get("date") else "") +
                 f", i.e. short-term momentum is {'positive' if mc_['hist'] > 0 else 'negative'}.")
    h, l = t["high52"], t["low52"]
    s.append(f"52-week range: {m(l['value'])} ({_d(l['date'])}) to {m(h['value'])} ({_d(h['date'])}); "
             f"the {noun} is {abs(h['fromHigh']) * 100:.1f}% below the high and {l['fromLow'] * 100:.1f}% above the low.")
    if t.get("support") or t.get("resistance"):
        parts = []
        if t.get("support"):
            parts.append(f"nearest support {m(t['support']['value'])} (a swing low on {_d(t['support']['date'])})")
        if t.get("resistance"):
            parts.append(f"nearest resistance {m(t['resistance']['value'])} (a swing high on {_d(t['resistance']['date'])})")
        s.append("Over the last six months: " + "; ".join(parts) + ".")
    if t.get("volRatio"):
        vr = t["volRatio"]
        if vr >= 1.3 or vr <= 0.7:
            s.append(f"Trading volume over the last 20 sessions is {'higher' if vr > 1 else 'lower'} than usual "
                     f"({vr:.1f}× the 90-session average).")
    if t.get("beta") is not None:
        b = t["beta"]
        s.append(f"Beta against the KSE-100 over the past year is {b:.2f} "
                 f"({'moves more than the index' if b > 1.1 else 'moves less than the index' if b < 0.9 else 'moves roughly with the index'}).")
    return s


# ---------------------------------------------------------------- fundamentals
def ttm(series, key):
    """Sum of the latest four consecutive quarters (None if any missing)."""
    if not series or len(series) < 4:
        return None, None
    last4 = series[-4:]
    keys = [tuple(x["key"]) for x in last4]
    for a, b in zip(keys, keys[1:]):
        exp = (a[0], a[1] + 1) if a[1] < 4 else (a[0] + 1, 1)
        if b != exp:
            return None, None
    vals = [x.get(key) for x in last4]
    if any(v is None for v in vals):
        return None, None
    return sum(vals), last4[-1]


def cagr(first, last, years):
    if not first or not last or first <= 0 or last <= 0 or years <= 0:
        return None
    return (last / first) ** (1 / years) - 1
