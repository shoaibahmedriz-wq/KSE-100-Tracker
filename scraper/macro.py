"""Pakistan's economy for the Economic dashboard, from official sources:
- CPI inflation: Pakistan Bureau of Statistics' SDMX data feed (https://www.pbs.gov.pk/cpi), national CPI index, base 2015-16
- Liquid foreign exchange reserves: State Bank of Pakistan's weekly release (https://www.sbp.org.pk/assets/document/forex.pdf)
History is kept in docs/data/macro.json and extended each run (the reserves file only lists recent weeks).
The policy rate comes from the dated events list (docs/events.json); the rupee and oil from the market histories."""
from __future__ import annotations

import datetime as dt
import io
import json
import re
from pathlib import Path

import requests

UA = {"User-Agent": "Mozilla/5.0 (KSE-100 tracker; economic data)"}
CPI_URL = "https://www.pbs.gov.pk/cpi"
FX_URLS = ["https://www.sbp.org.pk/assets/document/forex.pdf", "https://www.sbp.org.pk/assets/document/Forex.pdf", "https://www.sbp.org.pk/Ecodata/forex.pdf"]
FX_URL = FX_URLS[0]
MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def cpi(session):
    """{'YYYY-MM': index} for the national CPI (all items)."""
    r = session.get(CPI_URL, timeout=60)
    r.raise_for_status()
    from lxml import etree
    root = etree.fromstring(r.content)
    out = {}
    for s in root.iter():
        if not str(s.tag).endswith("Series") or s.get("INDICATOR") != "PCPI_IX":
            continue
        for o in s:
            t, v = o.get("TIME_PERIOD"), o.get("OBS_VALUE")
            if t and v:
                try:
                    out[t[:7]] = round(float(v), 4)
                except ValueError:
                    pass
    return out


def reserves(session):
    """{'YYYY-MM-DD': [sbp, banks, total]} in US$ million, week-end and month-end levels listed in the release."""
    import pdfplumber
    text = ""
    for u in FX_URLS:                                   # the State Bank serves the release under two addresses; read both
        try:
            r = session.get(u, timeout=60)
            if r.ok and r.content[:4] == b"%PDF":
                with pdfplumber.open(io.BytesIO(r.content)) as pdf:
                    for p in pdf.pages:
                        text += (p.extract_text() or "") + "\n"
        except Exception:
            continue
    if not text:
        raise ValueError("reserves release not available")
    # the PDF text sometimes splits a number after its first digit ("1 7,215.2", "5 ,456.5"): join them back
    text = re.sub(r"(?<=\s)(\d) (?=\d{1,3}(?:,\d{3})*\.\d)", r"\1", text)
    text = re.sub(r"(?<=\s)(\d) (?=,\d{3}\.\d)", r"\1", text)
    out = {}
    num = r"(-?[\d,]+\.\d)"
    for m in re.finditer(r"(?<![\d.,])(\d{1,2})-([A-Za-z]{3})-(\d{2,4})\s*(?:R|P|\*|1/)?\s+" + num + r"\s+" + num + r"\s+" + num, text):   # week-end: 19-Sep-25
        d, mo, y = int(m.group(1)), MON.get(m.group(2).lower()), int(m.group(3))
        y = y + 2000 if y < 100 else y
        if mo and 1 <= d <= 31:
            try:
                out[dt.date(y, mo, d).isoformat()] = [float(m.group(k).replace(",", "")) for k in (4, 5, 6)]
            except ValueError:
                pass
    for m in re.finditer(r"\b(20\d{2})-(\d{2})\s*R?\s+" + num + r"\s+" + num + r"\s+" + num, text):   # fiscal year-end (30 June): 2024-25
        out.setdefault(f"{int(m.group(1)) + 1}-06-30", [float(m.group(k).replace(",", "")) for k in (3, 4, 5)])
    for m in re.finditer(r"\b([A-Za-z]{3})\w*,?\s*(\d{2})\s*R?\s+" + num + r"\s+" + num + r"\s+" + num, text):   # month-end: Aug 25
        mo, y = MON.get(m.group(1).lower()), 2000 + int(m.group(2))
        if not mo:
            continue
        last = (dt.date(y + (mo == 12), mo % 12 + 1, 1) - dt.timedelta(days=1)).isoformat()
        out.setdefault(last, [float(m.group(k).replace(",", "")) for k in (3, 4, 5)])
    return out


def update(path: Path):
    """Merge the latest official figures into the saved history; keep whatever was there if a source is down."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    s = requests.Session()
    s.headers.update(UA)
    notes = []
    try:
        c = cpi(s)
        if len(c) >= 13:
            data.setdefault("cpi", {}).update(c)
            notes.append(f"CPI {len(c)} months to {max(c)}")
    except Exception as e:
        notes.append(f"CPI not read: {e}")
    try:
        f = reserves(s)
        if f:
            data.setdefault("reserves", {}).update({k: v for k, v in f.items() if 2000 < v[2] < 60000 and abs(v[0] + v[1] - v[2]) < 2})   # total must equal State Bank + banks
            notes.append(f"reserves {len(f)} points to {max(f)}")
    except Exception as e:
        notes.append(f"reserves not read: {e}")
    if data:
        data["updated"] = dt.datetime.now(dt.timezone(dt.timedelta(hours=5))).isoformat(timespec="minutes")
        data["sources"] = {"cpi": CPI_URL, "reserves": FX_URLS[0]}
        path.write_text(json.dumps(data, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    return "; ".join(notes)


if __name__ == "__main__":
    import sys
    print(update(Path(sys.argv[1] if len(sys.argv) > 1 else "docs/data/macro.json")))
