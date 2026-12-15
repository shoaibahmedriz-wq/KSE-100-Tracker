"""Cash dividends declared, read from a company's report or results announcement.

Reports list every dividend recognised in the period (statement of changes in equity) and the
board's new declaration (directors' review / events after the reporting date), e.g.
  "Final cash dividend for the year 2025 @ Rs 7 per share"
  "First interim dividend 2026: Rs 8.50 per share"
  "Final cash dividend - Rs 6.00 per share declared subsequent to the year ended December 31, 2025"
  "The Board ... declared an interim cash dividend of Rs 6 per share (60%) for the quarter ended September 30, 2026"
Each becomes {"fy": 2026, "kind": "interim"|"final", "n": 1..4|None, "dps": 6.0, "pct": 60, "text": ...}.
"""
from __future__ import annotations

import re

ORD = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}
MON = {m: i for i, m in enumerate("january february march april may june july august september october november december".split(), 1)}

_AMT = r"(?:@|at\s+the\s+rate\s+of|of|:|-|–|amounting\s+to|being)?\s*(?:rs\.?|pkr|rupees)\s*(\d{1,4}(?:\.\d{1,2})?)\s*(?:/-)?\s*(?:per\s+(?:ordinary\s+)?share)?\s*(?:\(?\s*(\d{1,4}(?:\.\d{1,2})?)\s*%\s*\)?)?"
_PCT_ONLY = r"(?:@|at\s+the\s+rate\s+of|of)\s*(\d{1,4}(?:\.\d{1,2})?)\s*%"
DIV_RE = re.compile(
    r"(?P<head>(?:(?P<ord>first|second|third|fourth|1st|2nd|3rd|4th)\s+)?(?P<kind>final|interim)?\s*(?:cash\s+)?dividend)"
    r"(?P<mid>[^.;]{0,90}?)" + r"(?:" + _AMT + r"|" + _PCT_ONLY + r")", re.I)
YEAR_IN = re.compile(
    r"^\s*[:\-–]?\s*(?P<lead>20\d\d)\b(?!\s*[-–/]\s*\d)"                                   # "Final dividend 2025: Rs 8.50"
    r"|(?:year|fy|period)\s*(?:ended|ending)?\s*(?:on\s+)?(?:(?:\d{1,2}(?:st|nd|rd|th)?\s+)?[a-z]+\s*(?:\d{1,2})?,?\s*)?"
    r"(?P<y>20\d\d)(?:\s*[-–/]\s*(?P<y2>\d{2,4}))?"                                            # "year ended June 30, 2026", "FY 2025-26"
    r"|\b(?P<ra>20\d\d)\s*[-–/]\s*(?P<rb>\d{2})\b"                                              # "2025-26"
    r"|\bq[1-4]\s*(?P<q>20\d\d)", re.I)
NOT_DECLARED = re.compile(r"\b(dividend\s+income|dividend\s+received|dividend\s+paid|dividends?\s+payable|unclaimed|unpaid|receivable|"
                          r"to\s+non[-\s]?controlling|by\s+subsidiar|from\s+(?:subsidiar|associat)|discount\s+model|policy|preference)\b", re.I)


def _fy_of(mid, fy_end_month=None):
    """Financial year a dividend belongs to, from words like 'for the year ended June 30, 2026', 'FY 2025-26', '2025:'."""
    m = YEAR_IN.search(mid)
    if not m:
        return None
    if m.group("lead"):
        return int(m.group("lead"))
    if m.group("y"):
        y2 = m.group("y2")
        return (int(y2) if len(y2) == 4 else 2000 + int(y2)) if y2 else int(m.group("y"))
    if m.group("ra"):
        return 2000 + int(m.group("rb"))
    if m.group("q"):
        return int(m.group("q"))
    return None


def dividend_events(text, fv=10.0, fy_end_month=None):
    """All cash dividends mentioned as declared/paid for the company itself."""
    body = re.sub(r"\s+", " ", text or "")
    out, last_final_fy, last_fy = [], None, None
    for m in DIV_RE.finditer(body):
        ctx = body[max(0, m.start() - 60): m.end() + 40]
        if NOT_DECLARED.search(body[max(0, m.start() - 40): m.start() + len(m.group("head")) + 25]):
            continue
        if re.search(r"\b(?:no|nil|not)\b[^.]{0,30}dividend|dividend[^.]{0,20}\b(?:nil|not\s+declared)", ctx, re.I):
            continue
        dps = float(m.group(5)) if m.group(5) else None
        pct = float(m.group(6)) if m.group(6) else (float(m.group(7)) if m.group(7) else None)
        if dps is None and pct is not None and fv:
            dps = round(pct * fv / 100, 4)
        if (dps is None and not pct) or (dps is not None and (dps <= 0 or dps > 2000)):
            continue
        kind = (m.group("kind") or "").lower() or None
        n = ORD.get((m.group("ord") or "").lower())
        qn = re.search(r"\b([1-4])\s*q\b|\bq\s*([1-4])\b", m.group("mid"), re.I)
        if not n and qn and kind != "final":
            n = int(qn.group(1) or qn.group(2))
        after = body[m.end(): m.end() + 110]
        nxt = re.search(r"dividend", after, re.I)
        after = after[: nxt.start()] if nxt else after          # stop at the next dividend line
        mid = m.group("mid") + " " + after
        sub = re.search(r"subsequent\s+to\s+the\s+year\s+ended\s+(?:\w+\s+\d{1,2},?\s+)?(20\d\d)", mid, re.I)
        fy = int(sub.group(1)) if sub else _fy_of(mid, fy_end_month)
        pe = re.search(r"(?:quarter|period|half[-\s]year|nine\s+months|three\s+months|six\s+months)\s+ended\s+(?:on\s+)?(?:(\d{1,2})(?:st|nd|rd|th)?\s+)?([a-z]+)\s*(\d{1,2})?,?\s*(20\d\d)", mid, re.I)
        if fy is None and pe and pe.group(2).lower() in MON and fy_end_month:
            mon, yr = MON[pe.group(2).lower()], int(pe.group(4))
            fy = yr if mon <= fy_end_month else yr + 1
        if sub and not kind:
            kind = "final"
        if kind == "final" and fy:
            last_final_fy = fy
        if fy is None:                               # undated line inside a statement block: follows the last dated one
            fy = (last_final_fy + 1) if (kind != "final" and last_final_fy and (last_fy is None or last_fy <= last_final_fy)) else last_fy
        if fy:
            last_fy = fy
        sent = body[max(0, m.start() - 220): m.start()]
        sent = sent[max(sent.rfind(". "), 0):]                  # same sentence only
        declared = bool(re.search(r"\b(board|directors)\b", sent, re.I) and re.search(r"declar|approv|announc|recommend|propos|pleased", sent, re.I)
                        and not re.search(r"subsequent\s+to", mid, re.I))
        out.append({"fy": fy, "kind": kind or "interim", "n": n, "dps": round(dps, 4) if dps else None, "pct": pct,
                    "new": declared, "periodEnd": f"{pe.group(4)}-{MON.get(pe.group(2).lower(), 0):02d}" if pe and pe.group(2).lower() in MON else None, "text": body[max(0, m.start() - 10): m.end() + 30][:220]})
    return out
