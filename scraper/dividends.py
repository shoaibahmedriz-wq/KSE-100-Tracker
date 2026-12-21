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

MIN_SHOWN = 6        # documents read with this version or later are shown while newer reading catches up
VERSION = 9          # 9: "Final cash dividend - December 31, 2025 declared ..." (banks); 8: 8: "1st & 2nd interim @ Rs 20 & Rs 5", per-unit payouts (REITs, funds); 7: 7: "@ 5.00 per share" without Rs, NCI blocks end at "transactions with owners", "at Rs 5.00" declarations; bump when the reading rules change, so documents are read again

ORD = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}
MON = {m: i for i, m in enumerate("january february march april may june july august september october november december".split(), 1)}

_AMT = r"(?:@|at\s+the\s+rate\s+of|of|:|-|–|amounting\s+to|being)?\s*(?:rs\.?|re\.?|pkr|rupees?)\s*(\d{1,4}(?:\.\d{1,2})?)(?![\d,]|\.\d)\s*(?:/-)?\s*(?:per\s+(?:ordinary\s+)?share)?\s*(?:\(?\s*(\d{1,4}(?:\.\d{1,2})?)\s*%\s*\)?)?"
_PCT_ONLY = r"(?:@|at\s+the\s+rate\s+of|of)\s*(\d{1,4}(?:\.\d{1,2})?)\s*%"
DIV_RE = re.compile(
    r"(?P<head>(?:(?P<ord>first|second|third|fourth|1st|2nd|3rd|4th)\s+)?(?P<kind>final|interim)?\s*(?:cash\s+)?dividend)"
    r"(?P<mid>(?:(?!dividend)[^.;]){0,90}?)" + r"(?:" + _AMT + r"|" + _PCT_ONLY + r"|@\s*(\d{1,4}(?:\.\d{1,2})?)(?![\d,%]|\.\d)(?=\s*(?:\(\s*20\d\d[^)]{0,30}\)\s*)?(?:per\s+(?:ordinary\s+)?share|/-)))", re.I)
YEAR_IN = re.compile(
    r"^\s*[:\-–]?\s*(?P<lead>20\d\d)\b(?!\s*[-–/]\s*\d)"                                   # "Final dividend 2025: Rs 8.50"
    r"|(?:year|fy|period)\s*(?:ended|ending)?\s*(?:on\s+)?(?:(?:\d{1,2}(?:st|nd|rd|th)?\s+)?[a-z]+\s*(?:\d{1,2})?,?\s*)?"
    r"(?P<y>20\d\d)(?:\s*[-–/]\s*(?P<y2>\d{2,4}))?"                                            # "year ended June 30, 2026", "FY 2025-26"
    r"|\b(?P<ra>20\d\d)\s*[-–/]\s*(?P<rb>\d{2})\b"                                              # "2025-26"
    r"|\bq[1-4]\s*(?P<q>20\d\d)", re.I)
NOT_DECLARED = re.compile(r"\b(dividend\s+income|dividend\s+received|dividend\s+paid|dividends?\s+payable|unclaimed|unpaid|receivable|"
                          r"non[-\s]?controlling|\bnci\b|by\s+subsidiar|from\s+(?:subsidiar|associat)|discount\s+model|policy|preference|"
                          r"dividend\s+per\s+share|dividends?\s+to\s+shareholders|dividend\s+distribution|distributed|total\s+(?:cash\s+)?dividend|"
                          r"aggregat|bringing|cumulative|payout\s+ratio|withholding|instead\s+of|filer|tax\s+rate|record\s+annual|"
                          r"last\s+\w+\s+(?:fiscal\s+)?years|highest[-\s]ever\s+annual|taking|takes|to\s+date|so\s+far|already|in\s+addition|"
                          r"\w+[-\s]months?\s+dividends|subsidiar\w*|dividend\s*[-–]\s*cash|cash\s*\(per\s+share\))\b", re.I)
PER_SHARE = re.compile(r"^\s*(?:\(\s*20\d\d[^)]{0,30}\)\s*)?(?:/-|/–)?\s*(?:\(?\d{1,4}(?:\.\d+)?\s*%\)?\s*)?(?:per\s+(?:ordinary\s+)?share|/share|/-|\(\s*\d)", re.I)
BIG_AMOUNT = re.compile(r"^\s*(?:,\d{3}|\s*(?:million|billion|bn|mn|crore)\b)", re.I)
STATEMENT_ROW = re.compile(r"\(\d{1,3}(?:,\d{3})+\)|(?:-\s+){2,}-|(?:–\s+){2,}–")


def _fy_of(mid, fy_end_month=None):
    """Financial year a dividend belongs to, from words like 'for the year ended June 30, 2026', 'FY 2025-26', '2025:'."""
    m = YEAR_IN.search(mid)
    if not m:
        return None
    if m.group("lead"):
        return int(m.group("lead"))
    if m.group("y"):
        y, y2 = int(m.group("y")), m.group("y2")
        if y2:
            y2 = int(y2) if len(y2) == 4 else 2000 + int(y2)
            return y2 if y2 == y + 1 else y
        return y
    if m.group("ra"):
        ra, rb = int(m.group("ra")), int(m.group("rb"))
        return 2000 + rb if rb == (ra + 1) % 100 else ra
    if m.group("q"):
        return int(m.group("q"))
    return None


def dividend_events(text, fv=10.0, fy_end_month=None):
    """All cash dividends mentioned as declared/paid for the company itself."""
    body = re.sub(r"\s+", " ", text or "")
    out, last_final_fy, last_fy, prev_end, nci = [], None, None, 0, False
    # "1st & 2nd interim cash dividend @ Rs. 20 & Rs. 5 per share for the six months ended March 31, 2026": two payments
    pair = re.compile(r"(first|1st)\s*(?:&|and)\s*(second|2nd)\s+interim\s+(?:cash\s+)?dividends?\s*(?:@|of|at\s+the\s+rate\s+of)?\s*(?:rs\.?|pkr)\s*(\d{1,4}(?:\.\d{1,2})?)\s*(?:/-)?\s*(?:&|and)\s*(?:rs\.?|pkr)\s*(\d{1,4}(?:\.\d{1,2})?)", re.I)
    for pm in pair.finditer(body):
        after = body[pm.end(): pm.end() + 120]
        fy = _fy_of(after, fy_end_month)
        pe = re.search(r"(?:period|months|quarter|half[-\s]year)\s+(?:ended|ending)\s+(?:(\d{1,2})(?:st|nd|rd|th)?\s+)?([a-z]+)\s*(\d{1,2})?,?\s*(20\d\d)", after, re.I)
        pe_s = f"{pe.group(4)}-{MON.get(pe.group(2).lower(), 0):02d}" if pe and pe.group(2).lower() in MON else None
        if pe_s:
            fy = None                                   # the year is worked out from the date and the year-end later
        if fy is None and not pe_s:
            continue
        for n_, amt in ((1, pm.group(3)), (2, pm.group(4))):
            out.append({"fy": fy, "explicit": True, "stmt": bool(STATEMENT_ROW.search(after[:90])), "kind": "interim", "kindSaid": True, "n": n_,
                        "dps": float(amt), "pct": None, "new": False, "periodEnd": pe_s, "text": body[pm.start(): pm.end() + 40][:220]})
    if out:
        body = pair.sub(lambda m: " " * len(m.group(0)), body)
    for m in DIV_RE.finditer(body):
        gap = body[prev_end: m.start()] if prev_end else body[max(0, m.start() - 200): m.start()]
        # a block of dividends paid by a subsidiary to its minority holders (NCI) - it ends where the owners' own
        # transactions start, so whichever of the two was mentioned last decides
        g = gap[-500:] + " " + m.group("head") + m.group("mid")
        n_at = max((x.end() for x in re.finditer(r"non[-\s]?controlling|\bNCI\b|minority", g, re.I)), default=-1)
        r_at = max((x.end() for x in re.finditer(r"transactions\s+with\s+owners|balance\s+(?:as\s+)?at|owners\s+of\s+the|[A-Z]{2,}\s+dividends?\s*:|statement\s+of|directors|board", g, re.I)), default=-1)
        if n_at > r_at:
            nci = True
        elif r_at >= 0 or len(gap) > 400:
            nci = False
        if nci:
            prev_end = m.end()
            continue
        if re.search(r"already|in\s+addition", body[max(0, m.start() - 70): m.start()], re.I):
            prev_end = m.end()
            continue
        ctx = body[max(0, m.start() - 60): m.end() + 40]
        # look back only within this line/sentence: not past the previous dividend or a full stop
        lo = max(prev_end, m.start() - 110)
        dot = body.rfind(". ", lo, m.start())
        lo = dot + 2 if dot >= 0 else lo
        prev_end = m.end()
        own = None
        for own in re.finditer(r"transactions\s+with\s+owners|in\s+their\s+capacity\s+as\s+owners", body[lo: m.start()], re.I):
            pass
        if own:                                          # the owners' own dividends start here: earlier words don't apply
            lo += own.end()
        if NOT_DECLARED.search(body[lo: m.start() + len(m.group("head")) + len(m.group("mid")) + 12]):
            continue
        tail = body[m.end(): m.end() + 40]
        if m.group(5) and BIG_AMOUNT.search(tail):
            continue                                        # "Rs 21,505 million" is a total, not per share
        # the amount must be stated per share: "@ Rs 7", "Rs 6 per share", "Rs 18.7/-", "Rs 8 (80%)"
        if m.group(5) and not (m.group(6) or re.search(r"@|at\s+the\s+rate|\bat\s+(?:rs|pkr|re)\b|per\s+(?:ordinary\s+)?(?:share|unit)|/share|/-|/–", m.group(0) + tail[:25], re.I)):
            continue
        if not m.group(5) and not m.group(8) and not re.search(r"\b(declar|recommend|approv|propos|announc)\w*", body[max(0, m.start() - 160): m.end()], re.I):
            continue                                        # bare percentage without a declaration
        stmt = bool(STATEMENT_ROW.search(body[m.end(): m.end() + 90]))
        if re.search(r"\b(?:no|nil|not)\b[^.]{0,30}dividend|dividend[^.]{0,20}\b(?:nil|not\s+declared)", re.sub(r"\(\s*20\d\d[^)]{0,40}\)", " ", ctx), re.I):
            continue
        dps = float(m.group(5)) if m.group(5) else (float(m.group(8)) if m.group(8) else None)
        pct = float(m.group(6)) if m.group(6) else (float(m.group(7)) if m.group(7) else None)
        if dps is None:                                    # "@ 725% (Rs 72.50 per share)" / "@ 75% i.e. Rs 7.50"
            r2 = re.match(r"\s*\(?\s*(?:i\.?\s*e\.?,?\s*)?(?:rs\.?|re\.?|pkr)\s*(\d{1,4}(?:\.\d{1,2})?)(?![\d,]|\.\d)", body[m.end(): m.end() + 30], re.I)
            if r2:
                dps = float(r2.group(1))
        if dps is None and pct is not None and fv:
            dps = round(pct * fv / 100, 4)
        if (dps is None and not pct) or (dps is not None and (dps <= 0 or dps > 2000)):
            continue
        kind = (m.group("kind") or "").lower() or None
        km = re.match(r"\s*[-–]?\s*(final|interim)\b", m.group("mid"), re.I)      # "Dividend - final 2024 @ Rs 2.5"
        if not kind and km:
            kind = km.group(1).lower()
        kind_said = kind is not None
        n = ORD.get((m.group("ord") or "").lower())
        qn = re.search(r"\b([1-4])\s*q\b|\bq\s*([1-4])\b", m.group("mid"), re.I)
        if not n and qn and kind != "final":
            n = int(qn.group(1) or qn.group(2))
        after = body[m.end(): m.end() + 110]
        nxt = re.search(r"dividend|\.\s+[A-Z]", after)
        after = after[: nxt.start()] if nxt else after          # stop at the next dividend line or sentence
        mid = re.sub(r"\(\s*20\d\d[^)]{0,40}\)", " ", m.group("mid") + " " + after)   # drop comparatives "(2024-25: 25%)"
        mid = re.sub(r"^\s*[-–]?\s*(?:final|interim)\s*", " ", mid, flags=re.I)
        sub = re.search(r"subsequent\s+to\s+the\s+year\s+ended\s+(?:\w+\s+\d{1,2},?\s+)?(20\d\d)", mid, re.I)
        fy = int(sub.group(1)) if sub else _fy_of(mid, fy_end_month)
        pe = re.search(r"(?:quarter|period|half[-\s]year|nine\s+months|three\s+months|six\s+months)\s+(?:ended|ending)\s+(?:on\s+)?(?:(\d{1,2})(?:st|nd|rd|th)?\s+)?([a-z]+)\s*(\d{1,2})?,?\s*(20\d\d)", mid, re.I) \
            or re.match(r"\s*\)?\s*(?:per\s+share\s*\)?\s*)?[-–]\s*(?:(\d{1,2})\s+)?([A-Za-z]+)\s+(\d{1,2})?,?\s*(20\d\d)", after) \
            or re.match(r"\s*[-–:]\s*(?:(\d{1,2})\s+)?([A-Za-z]+)\s+(\d{1,2})?,?\s*(20\d\d)\b", m.group("mid"))   # "Interim cash dividend - March 31, 2025 declared at Rs. 11"
        if pe and pe.group(2).lower() not in MON:
            pe = None
        qw = re.search(r"\b(first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter\b", mid, re.I)
        if not n and qw and kind != "final":
            n = ORD[qw.group(1).lower()]
        if fy is None and pe and pe.group(2).lower() in MON and fy_end_month:
            mon, yr = MON[pe.group(2).lower()], int(pe.group(4))
            fy = yr if mon <= fy_end_month else yr + 1
            if not n and kind != "final" and not sub:   # the quarter it was paid for gives its number
                n = (mon - fy_end_month - 1) % 12 // 3 + 1
        if sub and not kind:
            kind = "final"
        if kind == "final" and fy:
            last_final_fy = fy
        if pe and not sub and not re.search(r"(?:year|fy)\s*(?:ended|ending)?\s*(?:on\s+)?\S*\s*\S*\s*20\d\d|\b20\d\d\s*[-–]\s*\d\d", m.group("mid"), re.I):
            fy = None                                # a dated row: the year is worked out from the date and the year-end later
        explicit = fy is not None or bool(pe)
        if fy is None and stmt and not pe:                      # undated line inside a statement table: follows the last dated one
            fy = (last_final_fy + 1) if (kind != "final" and last_final_fy and (last_fy is None or last_fy <= last_final_fy)) else last_fy
        if fy:
            last_fy = fy
        sent = body[max(0, m.start() - 220): m.start()]
        sent = sent[max(sent.rfind(". "), 0):]                  # same sentence only
        declared = bool(re.search(r"\b(board|directors)\b", sent, re.I) and re.search(r"declar|approv|announc|recommend|propos|pleased", sent, re.I)
                        and not re.search(r"subsequent\s+to", mid, re.I))
        if fy is None and not declared and not pe:
            continue                                 # no year, not a new declaration: can't place it
        out.append({"fy": fy, "explicit": explicit, "stmt": stmt, "kind": kind or "interim", "kindSaid": kind_said, "n": n, "dps": round(dps, 4) if dps else None, "pct": pct,
                    "new": declared, "periodEnd": f"{pe.group(4)}-{MON.get(pe.group(2).lower(), 0):02d}" if pe and pe.group(2).lower() in MON else None, "text": body[max(0, m.start() - 10): m.end() + 30][:220]})
    return out
