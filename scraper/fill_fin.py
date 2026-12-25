"""Fill missing financial figures (sales, profit, EPS) from each company's own reports.

For every company whose latest sales, profit or EPS is missing from both the report the portal read and PSX's own
figures, this reads (1) the company's latest PSX report again with the newer reader, then (2) the financial reports
section of the company's own website, and keeps the figures it can read for the same period. The result goes to
data/fin_fill.json, which the site build uses only to fill gaps (it never replaces a figure already shown).

Run by .github/workflows/fill.yml. Prints a short report for each company.
"""
import datetime as dt
import io
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kse100_tracker as k  # noqa: E402
import site_data as sd      # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "fin_fill.json"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.8"}
PREF = re.compile(r"(PS|PRS|CPS|NCPS|NV|PA|R\d?|CR\d)$")
NAV = re.compile(r"investor|financial|report|result|quarter|accounts|annual|stakeholder|shareholder|corporate|disclosure|"
                 r"information|download|publication|statement", re.I)
PDFWORD = re.compile(r"quarter|half|annual|accounts|financial|statement|report|result|interim|sept|sep|june|march|dec|q[1-4]|"
                     r"first|second|third|nine|six|three|months", re.I)
FIELDS = ("rev", "pat", "eps")
MAX_PDF = 25 * 1024 * 1024


def log(*a):
    print(*a, flush=True)


def gaps(summary):
    out = {}
    for c in summary.get("companies", []):
        sym = c["sym"]
        if len(sym) > 4 and PREF.search(sym):
            continue                     # preference shares and rights publish no accounts of their own
        u, cn, p = c.get("unc") or {}, c.get("con") or {}, c.get("psx") or {}
        m = [f for f in FIELDS if u.get(f) is None and cn.get(f) is None and p.get({"rev": "sales"}.get(f, f)) is None]
        if m:
            out[sym] = m
    return out


def get(sess, url, timeout=25, stream=False):
    try:
        r = sess.get(url, timeout=timeout, allow_redirects=True, stream=stream, verify=False)
        return r if r.status_code == 200 else None
    except Exception:
        return None


def pdf_bytes(sess, url):
    r = get(sess, url, timeout=40, stream=True)
    if not r:
        return None
    data = io.BytesIO()
    for chunk in r.iter_content(65536):
        data.write(chunk)
        if data.tell() > MAX_PDF:
            return None
    b = data.getvalue()
    return b if b[:5] == b"%PDF-" else None


def year_of(s):
    ys = [int(y) for y in re.findall(r"(20[1-3]\d)", s)]
    return max(ys) if ys else 0


def website_pdfs(sess, site, budget=70):
    """PDF links from the site's investor / financial reports pages, newest first."""
    end = time.time() + budget
    base = site if site.startswith("http") else "https://" + site.strip("/")
    home = get(sess, base) or get(sess, base.replace("https://", "http://"))
    if not home:
        return []
    dom = urlparse(home.url).netloc.replace("www.", "")
    seen, pdfs, queue = {home.url}, {}, [(home.url, home.text, 0)]
    while queue and time.time() < end:
        url, html, depth = queue.pop(0)
        try:
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            continue
        links = []
        for a in soup.find_all("a", href=True):
            href = urljoin(url, a["href"].strip())
            text = " ".join((a.get_text(" ") or "").split())[:160]
            if not href.startswith("http"):
                continue
            links.append((href, text))
        for href, text in links:
            low = href.lower()
            if ".pdf" in low or "pdf" in text.lower():
                if PDFWORD.search(text + " " + low) and not re.search(r"proxy|notice\s+of|form|policy|code\s+of|brochure|catalog|profile", text + low, re.I):
                    pdfs.setdefault(href, text)
            elif depth < 2 and urlparse(href).netloc.replace("www.", "") == dom and href not in seen and NAV.search(text + " " + low):
                seen.add(href)
                r = get(sess, href, timeout=20)
                if r and "html" in (r.headers.get("content-type") or ""):
                    queue.append((r.url, r.text, depth + 1))
                if len(seen) > 25:
                    break
    def score(item):
        href, text = item
        s = year_of(text + " " + href) * 10
        t = (text + " " + href).lower()
        s += 4 if re.search(r"quarter|q[1-3]\b|sept|sep\b|1st|first|interim|half|nine", t) else 0
        s += 2 if re.search(r"annual|year", t) else 0
        s -= 3 if re.search(r"urdu|presentation|briefing|transcript|notice", t) else 0
        return s
    return sorted(pdfs.items(), key=score, reverse=True)[:6]


def read_pdf(data):
    best = None
    for fn in (k.parse_report_pdf, k.parse_results_pdf):
        try:
            p = fn(data)
        except Exception as e:
            log("   reader failed:", type(e).__name__, str(e)[:80])
            continue
        n = sum(len(v) for v in (p.get("statements") or {}).values())
        if p.get("statements") and (best is None or n > best[0]):
            best = (n, p)
        if n >= 6:
            break
    return best[1] if best else None


def figures(p, st):
    stm, check = sd.calibrate(p.get("statements") or {}, st.get("series") or [])
    unc, con = sd._basis_summary(stm, "Unconsolidated"), sd._basis_summary(stm, "Consolidated")
    return unc, con, check


def plausible(b, st):
    """Same scale as PSX's own figures for the company, where PSX has any."""
    g = st.get("grid") or {}
    gp = (g.get("pat") or {}).get("cur")
    if b and b.get("pat") and gp and not (0.05 < abs(b["pat"] / gp) < 20):
        return False
    if b and b.get("eps") is not None and abs(b["eps"]) > 2000:
        return False
    return True


def main():
    state = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    summary = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    only = set(sys.argv[3].split(",")) if len(sys.argv) > 3 and sys.argv[3] else None
    budget = float(os.environ.get("FILL_MINUTES", "150")) * 60
    import urllib3
    urllib3.disable_warnings()
    sess = requests.Session()
    sess.headers.update(UA)
    try:
        prev = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        prev = {}
    out = dict(prev)
    todo = gaps(summary)
    if only:
        todo = {s: m for s, m in todo.items() if s in only}
    log(f"{len(todo)} companies with missing figures")
    t0, got, tried = time.time(), 0, 0
    for sym, missing in todo.items():
        if time.time() - t0 > budget:
            log("time budget used up - the rest next run")
            break
        st = (state.get("companies") or {}).get(sym) or {}
        hist = st.get("history") or {}
        res = hist.get(st.get("latest_result_url") or "") or {}
        want_end = res.get("period_end")
        tried += 1
        found = None
        cands = []
        if st.get("latest_result_url"):
            cands.append(("PSX report (read again)", st["latest_result_url"]))
        site = ((st.get("profile") or {}).get("website") or "").strip()
        if site:
            try:
                cands += [("Company website", u) for u, _ in website_pdfs(sess, site)]
            except Exception as e:
                log(f"   {sym}: website not readable ({type(e).__name__})")
        log(f"   {sym}: {len(cands)} reports to try" + (f" (site {site})" if site else ""))
        for src, url in cands:
            data = pdf_bytes(sess, url)
            if not data:
                log(f"     - {url[-70:]}: not a PDF / not reachable")
                continue
            p = read_pdf(data)
            if not p:
                log(f"     - {url[-70:]}: no statements read")
                continue
            unc, con, check = figures(p, st)
            pe = p.get("period_end")
            bb = unc or con or {}
            log(f"     - {url[-70:]}: period {pe}, read " + ", ".join(f"{f}={bb.get(f)}" for f in FIELDS) + f" [{bb.get('figures')}]")
            if want_end and pe and pe < want_end:
                continue                 # an older report: not the period the portal shows
            b = unc or con
            if not b or not plausible(b, st):
                continue
            fill = {f: b.get(f) for f in missing if b.get(f) is not None}
            if not fill:
                continue
            found = {"period_end": pe, "period_kind": p.get("period_kind"), "basis": "unc" if unc else "con",
                     "figures": b.get("figures"), "src": src, "url": url, "read": dt.date.today().isoformat(),
                     "unc": unc, "con": con, "fills": sorted(fill)}
            if set(fill) == set(missing):
                break
        if found:
            out[sym] = found
            got += 1
            log(f"{sym}: filled {', '.join(found['fills'])} of {', '.join(missing)} from {found['src']} ({found['period_end']})")
        else:
            log(f"{sym}: {', '.join(missing)} not found" + ("" if site else " (no website on PSX)"))
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True), encoding="utf-8")
    log(f"done: {got} of {tried} companies filled, {len(out)} kept in all")


if __name__ == "__main__":
    main()
