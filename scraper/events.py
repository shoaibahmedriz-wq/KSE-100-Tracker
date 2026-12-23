"""Corporate events read from PSX notices: board meetings, general meetings (AGM / EOGM), book closures and payouts.

PSX titles rarely carry the date ("Board Meeting"), so the notice itself is read (text, or OCR for scanned
letters) and its dates picked out, e.g.
  "a meeting of the Board of Directors of the Company will be held on Thursday December 31, 2026 at 12:00 noon
   ... to consider and approve the Annual Accounts for the year ended September 30, 2026"
  "the Extra Ordinary General Meeting ("EOGM") ... will be held on January 13, 2027, at 10:00 a.m. at Zaver Hall"
  "the share transfer books of the Company will remain closed from December 30, 2026 to January 5, 2027"
Each notice gives a list of events: {"type", "date", "time", "status", "purpose", "period", "agenda", ...}.
"""
from __future__ import annotations

import datetime as dt
import re

VERSION = 1

MONTHS = {m: i for i, m in enumerate("january february march april may june july august september october november december".split(), 1)}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})
MONTHS["sept"] = 9
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_SUP = r"(?:st|nd|rd|th|[°º\"'!¢™*’”‘`^]{1,3}|[a-z]{0,2}[°º\"'!¢™*’”‘`^])?"
DATE_RX = re.compile(
    r"(?P<a>" + _MON + r")\.?\s+(?P<ad>\d{1,2})" + _SUP + r"\s*,?\s*(?P<ay>20\d\d)"                 # December 31, 2026
    r"|(?P<bd>\d{1,2})" + _SUP + r"\s*(?:day\s+of\s+)?(?P<b>" + _MON + r")\.?\s*,?\s*(?P<by>20\d\d)"   # 30th December 2026
    r"|(?P<cd>\d{1,2})[-/.](?P<cm>\d{1,2})[-/.](?P<cy>20\d\d)", re.I)                                # 30-12-2026
TIME_RX = re.compile(r"(\d{1,2}(?:[:.]\s?\d{2})?\s*(?:a\.?\s?m\.?|p\.?\s?m\.?)|12[:.]?0?0?\s*noon|\bnoon\b|\d{4}\s*hours)", re.I)


def _date(m):
    try:
        if m.group("a"):
            return dt.date(int(m.group("ay")), MONTHS[m.group("a").lower()[:3]], int(m.group("ad")))
        if m.group("b"):
            return dt.date(int(m.group("by")), MONTHS[m.group("b").lower()[:3]], int(m.group("bd")))
        return dt.date(int(m.group("cy")), int(m.group("cm")), int(m.group("cd")))
    except (ValueError, KeyError):
        return None


def _dates_after(text, pos, span):
    out = []
    for m in DATE_RX.finditer(text, pos, min(len(text), pos + span)):
        d = _date(m)
        if d:
            out.append((m.start(), m.end(), d))
    return out


def _time_near(text, pos, span=90):
    m = TIME_RX.search(text, pos, min(len(text), pos + span))
    if not m:
        return None
    t = m.group(1).lower().replace(" ", "")
    if "noon" in t:
        return "12:00 noon"
    if "hours" in t:
        h = re.sub(r"\D", "", t)
        return f"{int(h[:2])}:{h[2:]}"
    t = re.sub(r"\.(?=\d)", ":", t)
    t = t.replace("a.m.", " am").replace("p.m.", " pm").replace("a.m", " am").replace("p.m", " pm").replace("am", " am").replace("pm", " pm")
    return re.sub(r"\s+", " ", t).strip().rstrip(".")


def _clean(t):
    t = re.sub(r"\s+", " ", t or "")
    return t.replace("’", "'").replace("“", '"').replace("”", '"')


PERIOD_RX = re.compile(r"(?P<k>(?:1st|first|2nd|second|3rd|third)\s+quarter|quarter|half[- ]?year(?:ly)?|six months|nine months|nine-month|"
                       r"year|financial year|period)\s+(?:ended|ending)\s+(?:on\s+)?", re.I)
RESULTS_RX = re.compile(r"(financial (?:statements|results)|accounts|annual audited|audited financial|condensed interim|quarterly|"
                        r"half[- ]?yearly|results for|q[1-4]\b)", re.I)
OTHER_RX = re.compile(r"other than (?:the )?financial", re.I)


def _period(text, pos):
    m = PERIOD_RX.search(text, pos, pos + 400)
    if not m:
        return None, None
    ds = _dates_after(text, m.end(), 40)
    if not ds:
        return None, None
    k = m.group("k").lower()
    kind = ("quarter" if "quarter" in k else "half year" if ("half" in k or "six" in k) else "nine months" if "nine" in k
            else "year" if "year" in k else "period")
    return kind, ds[0][2].isoformat()


def _agenda(text, pos):
    m = re.search(r"\b(?:to consider|for consideration of|to approve|to discuss|primarily to|to transact)\b(.{10,200}?)(?:\.\s|$|;| the company has declared| closed period)", text[pos:pos + 600], re.I)
    if not m:
        return None
    a = _clean(m.group(0)).strip(" ,.")
    return a[:180]


def _board(text, title, notice):
    out = []
    low = text.lower()
    if re.search(r"(meeting|board).{0,40}\bin progress\b|\bstill in progress\b", low):
        return out                                            # a status update, not a new date
    pats = [(r"(?:will|shall)\s+(?:now\s+)?be\s+held|is\s+scheduled|scheduled\s+to\s+be\s+held|to\s+be\s+held|has\s+been\s+(?:re)?scheduled|will\s+(?:now\s+)?take\s+place|will\s+meet", "upcoming"),
            (r"(?:was\s+|meeting\s+)?held\s+on|\bheld\b|\bmet\b", "held")]
    for rx, status in pats:
        for m in re.finditer(rx, text, re.I):
            # the sentence must be about a board meeting
            ctx = low[max(0, m.start() - 260): m.start() + 40]
            if "board" not in ctx and "directors" not in ctx:
                continue
            ds = [d for d in _dates_after(text, m.end(), 110)]
            if not ds:
                continue
            s, e, d = ds[0]
            if notice and status == "upcoming" and d < notice - dt.timedelta(days=1):
                continue
            agenda = _agenda(text, m.start())
            other = bool(OTHER_RX.search(text) or OTHER_RX.search(title or ""))
            results = not other and bool(RESULTS_RX.search(agenda or "") or RESULTS_RX.search(text[m.start():m.start() + 500]))
            pk, pe = _period(text, m.start()) if results else (None, None)
            ev = {"type": "board", "date": d.isoformat(), "time": _time_near(text, max(0, m.start() - 60), 260), "status": status,
                  "purpose": "results" if results else "other", "period": pk, "period_end": pe, "agenda": agenda}
            if re.search(r"resched|postpon|change in (?:time|date)", (title or "") + " " + low[:600], re.I):
                ev["note"] = "rescheduled"
            out.append(ev)
            return out
    return out


def _general(text, title):
    out = []
    low = text.lower()
    km = re.search(r"(annual general meeting|extra[\s-]?ordinary general meeting|\beogm\b|\bagm\b|general meeting)", text, re.I)
    if not km:
        return out
    gtype = "eogm" if re.search(r"extra[\s-]?ordinary|eogm", km.group(1), re.I) else "agm"
    for rx, status in ((r"(?:will|shall)\s+be\s+held|is\s+scheduled|to\s+be\s+held|will\s+be\s+convened", "upcoming"), (r"\bheld\b", "held")):
        for m in re.finditer(rx, text, re.I):
            if m.start() < km.start() - 400:
                continue
            ds = _dates_after(text, m.end(), 110)
            if not ds:
                continue
            s, e, d = ds[0]
            venue = None
            text_v = re.sub(r"\b(No|Nos)\.", r"\1", text[e:e + 300])
            vm = re.search(r"\bat\s+(?!\d)(?!the\s+(?:rate|time))([^.;]{6,110}?)(?:,?\s+(?:as well as|and|including)\s+(?:through|via)|\s+to\s+transact|\.|;)", text_v[:260], re.I)
            if vm:
                venue = _clean(vm.group(1)).strip(" ,")
                if TIME_RX.fullmatch(venue.split(" ")[0] or ""):
                    venue = None
            out.append({"type": gtype, "date": d.isoformat(), "time": _time_near(text, e, 60), "status": status,
                        "venue": venue[:100] if venue else None, "agenda": None,
                        "election": bool(re.search(r"election of directors", low))})
            return out
    return out


CLOSE_RX = re.compile(r"(?:share\s+transfer\s+books?|transfer\s+books?|books?)\b.{0,120}?\b(?:will|shall)?\s*(?:remain\s+)?closed?\s+(?:from\s+)?", re.I)
CLOSE2_RX = re.compile(r"book\s+closure.{0,80}?from\s+", re.I)


def _closure(text, title):
    out = []
    for rx in (CLOSE_RX, CLOSE2_RX):
        for m in rx.finditer(text):
            ds = _dates_after(text, m.end() - 5, 120)
            if len(ds) >= 1:
                a = ds[0][2]
                b = ds[1][2] if len(ds) > 1 and ds[1][0] - ds[0][1] < 25 and ds[1][2] >= a else a
                if (b - a).days > 40:
                    b = a
                ctx = text[max(0, m.start() - 400): m.start() + 400]
                purpose = ("dividend" if re.search(r"dividend", ctx, re.I) else "bonus" if re.search(r"bonus", ctx, re.I)
                           else "right" if re.search(r"right", ctx, re.I) else "meeting" if re.search(r"general meeting|agm|eogm", ctx, re.I)
                           else "other")
                ev = {"type": "closure", "date": a.isoformat(), "to": b.isoformat(), "purpose": purpose, "status": "upcoming"}
                ev.update(_payout(text))
                if ev.get("div"):
                    ev["purpose"] = "dividend"
                elif ev.get("bonus_pct") and ev["purpose"] in ("meeting", "other"):
                    ev["purpose"] = "bonus"
                out.append(ev)
                return out
    return out


def _payout(text):
    out = {}
    m = re.search(r"(final|interim|\d(?:st|nd|rd|th)\s+interim|first interim|second interim|third interim)?\s*cash\s+dividend[^.]{0,80}?"
                  r"(?:rs\.?|pkr|rupees)\s*(\d{1,4}(?:\.\d{1,2})?)(?:\s*/-)?\s*(?:per\s+share)?\s*(?:\(?\s*(\d{1,4}(?:\.\d{1,2})?)\s*%\s*\)?)?", text, re.I)
    if m:
        out["div"] = float(m.group(2))
        out["div_kind"] = (m.group(1) or "").strip().lower() or None
    b = re.search(r"(\d{1,3}(?:\.\d{1,2})?)\s*%\s*\(?[^.]{0,30}?\bbonus\b|bonus\s+(?:shares?|issue)[^.]{0,40}?(\d{1,3}(?:\.\d{1,2})?)\s*%", text, re.I)
    if b:
        out["bonus_pct"] = float(b.group(1) or b.group(2))
    r = re.search(r"right\s+(?:shares?|issue)[^.]{0,60}?(\d{1,3}(?:\.\d{1,2})?)\s*%", text, re.I)
    if r:
        out["right_pct"] = float(r.group(1))
    e = re.search(r"(?:entitlement|record)\s+date[^.]{0,30}?", text, re.I)
    if e:
        ds = _dates_after(text, e.end() - 2, 60)
        if ds:
            out["entitlement"] = ds[0][2].isoformat()
    return out


def read_notice(text, title="", kind="", notice_date=None):
    """All events one notice announces."""
    text = _clean(text)
    title = _clean(title)
    nd = dt.date.fromisoformat(notice_date) if isinstance(notice_date, str) and notice_date else notice_date
    evs = []
    low_t = title.lower()
    if kind == "Board meeting" or re.search(r"board (of directors )?meeting|meeting of (the )?board", low_t):
        evs += _board(text, title, nd)
    if kind == "General meeting" or re.search(r"general meeting|\bagm\b|\beogm\b", low_t):
        evs += _general(text, title)
    if kind in ("Payouts", "Results", "General meeting") or re.search(r"closure|book|dividend|bonus|right", low_t):
        if not re.search(r"unclaimed", low_t + " " + text[:600].lower()):
            evs += _closure(text, title)
    if kind == "Results":
        p = _payout(text)
        if p.get("div") or p.get("bonus_pct"):
            evs.append({"type": "payout", "date": nd.isoformat() if nd else None, "status": "declared", **p})
    # one event per type and date
    seen, out = set(), []
    for e in evs:
        k = (e["type"], e.get("date"))
        if e.get("date") and k not in seen:
            seen.add(k)
            out.append(e)
    return out
