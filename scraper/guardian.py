"""Guardian: watches the whole portal every 2 minutes and repairs what it can at once.

What it checks, and what it does when something is wrong:
  live prices      newest 15-second price slot during market hours      -> start / restart the live feed
  news & markets   newest news/world-markets publish                      -> start / restart the keeper, run the news job
  keeper           the background updater is running                     -> start it
  data store       hourly portal data refresh (prices, results, flows)   -> run the data update
  website          the published site answers and carries the latest build -> re-run a failed build or rebuild
  failed jobs      any failed run of the portal's jobs in the last 3 hours -> re-run its failed steps once
  price feed       PSX numbers actually changing during the session      -> restart the live feed
  data checks      world-market file complete, flows and economy current -> refresh the source
  speed            size and download time of the files the page loads    -> reported

Everything it sees and does is written to watch.json on the 'watch' branch (flags, ages and actions only: no
prices), which the portal shows behind the 🛡 button. Runs as one long job that starts its own next copy.

    python scraper/guardian.py            (needs GH_TOKEN, GITHUB_REPOSITORY, PORTAL_PASSWORD)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault  # noqa: E402

REPO = os.environ.get("GITHUB_REPOSITORY", "shoaibahmedriz-wq/PSX-Tracker")
TOKEN = os.environ.get("GH_TOKEN", "")
PW = os.environ.get("PORTAL_PASSWORD", "")
SITE = f"https://{REPO.split('/')[0]}.github.io/{REPO.split('/')[1]}/"
RAW = f"https://raw.githubusercontent.com/{REPO}/"
API = f"https://api.github.com/repos/{REPO}"
PKT = dt.timezone(dt.timedelta(hours=5))
EVERY = 120                      # seconds between rounds
LEG = 5 * 3600 + 40 * 60         # one run's length before it hands over to the next
RERUN_OK = {"update.yml", "news.yml", "keeper.yml", "live.yml", "logos.yml", "coal.yml", "chart-audit.yml"}

H = requests.Session()
H.headers.update({"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json", "User-Agent": "kse100-guardian"})
P = requests.Session()
P.headers["User-Agent"] = "Mozilla/5.0 kse100-guardian"

STATE = {"incidents": [], "cool": {}, "tries": {}, "reran": set(), "idx": None, "site_bad": 0}


def now():
    return dt.datetime.now(PKT)


def log(msg):
    print(f"{now():%H:%M:%S} {msg}", flush=True)


def _trading(t):
    try:
        import psx_calendar
        return psx_calendar.is_trading_day(t.date())
    except Exception:
        return t.weekday() < 5


def market_open(t=None):
    t = t or now()
    return _trading(t) and (9 * 60 + 32) <= t.hour * 60 + t.minute <= (15 * 60 + 30)


def feed_hours(t=None):            # the live job is meant to be running
    t = t or now()
    return _trading(t) and (9 * 60 + 12) <= t.hour * 60 + t.minute <= (16 * 60 + 30)


# ---------------- GitHub helpers ----------------
def gh(method, path, **kw):
    r = H.request(method, API + path, timeout=30, **kw)
    if r.status_code >= 400 and r.status_code != 404:
        log(f"GitHub {method} {path}: HTTP {r.status_code}")
    return r


def runs(wf, status=None, n=5):
    q = f"/actions/workflows/{wf}/runs?per_page={n}" + (f"&status={status}" if status else "")
    r = gh("GET", q)
    return r.json().get("workflow_runs", []) if r.ok else []


def active(wf):
    return [x for x in runs(wf, n=6) if x["status"] != "completed" and str(x["id"]) != os.environ.get("GITHUB_RUN_ID")]


def may(key, minutes, per_hour=3):
    """Rate limit on repairs: no more than per_hour of one kind an hour, at least `minutes` apart."""
    t = time.time()
    if t - STATE["cool"].get(key, 0) < minutes * 60:
        return False
    tries = [x for x in STATE["tries"].get(key, []) if t - x < 3600]
    if len(tries) >= per_hour:
        return False
    STATE["cool"][key] = t
    STATE["tries"][key] = tries + [t]
    return True


def incident(what, action, level="fix"):
    STATE["incidents"].insert(0, {"t": now().isoformat(timespec="seconds"), "what": what, "action": action, "level": level})
    del STATE["incidents"][40:]
    log(f"{level.upper()}: {what} -> {action}")


def dispatch(wf):
    return gh("POST", f"/actions/workflows/{wf}/dispatches", json={"ref": "main"}).status_code == 204


def cancel(run_id):
    gh("POST", f"/actions/runs/{run_id}/cancel")
    for _ in range(20):
        time.sleep(6)
        r = gh("GET", f"/actions/runs/{run_id}")
        if r.ok and r.json().get("status") == "completed":
            return True
    return False


def restart(wf, why):
    act = active(wf)
    for a in act:
        cancel(a["id"])
    ok = dispatch(wf)
    incident(why, f"{'restarted' if act else 'started'} {wf.replace('.yml', '')}" + ("" if ok else " (could not start it)"),
             "fix" if ok else "alert")
    return ok


def heads(pattern):
    out = subprocess.run(["git", "ls-remote", "--heads", f"https://github.com/{REPO}.git", pattern],
                         capture_output=True, text=True, timeout=60).stdout
    return [l.split("refs/heads/")[1] for l in out.split() if l.startswith("refs/heads/")]


def slot_age(names, prefix, fmt):
    """Minutes since the newest slot branch (named after Pakistan time HHMM or HHMMSS)."""
    t = now()
    best = None
    for n in names:
        s = n[len(prefix):]
        try:
            hh, mm, ss = int(s[:2]), int(s[2:4]), int(s[4:6]) if len(s) >= 6 else 0
        except ValueError:
            continue
        d = t.replace(hour=hh, minute=mm, second=ss, microsecond=0)
        if d > t + dt.timedelta(minutes=2):
            d -= dt.timedelta(days=1)
        age = (t - d).total_seconds() / 60
        best = age if best is None else min(best, age)
    return best


def branch_age(branch):
    r = gh("GET", f"/commits/{branch}")
    if not r.ok:
        return None
    d = dt.datetime.fromisoformat(r.json()["commit"]["committer"]["date"].replace("Z", "+00:00"))
    return (dt.datetime.now(dt.timezone.utc) - d).total_seconds() / 60


def fetch(url, timeout=30):
    """GitHub's file hosts now and then drop a request or answer 503 for a moment: try up to three times."""
    r = None
    for i in range(3):
        t = time.time()
        try:
            r = P.get(url, timeout=timeout)
            if r.status_code < 500 and r.status_code != 429:
                return r, time.time() - t
        except Exception as e:
            r = None
            print(f"fetch failed {url[:80]}: {type(e).__name__} {str(e)[:120]}", flush=True)
        time.sleep(3 * (i + 1))
    if r is not None:
        print(f"fetch gave {r.status_code} {url[:80]}", flush=True)
    return r, time.time() - t


# ---------------- checks ----------------
def chk(id_, name, status, detail):
    return {"id": id_, "name": name, "status": status, "detail": detail}


def check_live():
    if not feed_hours():
        return chk("live", "Live share prices", "idle", "Market closed: the live feed runs 9:12 AM – 4:30 PM on weekdays")
    age = slot_age(heads("lv/*"), "lv/", "HHMMSS")
    act = active("live.yml")
    if not act:
        if may("live", 6):
            restart("live.yml", "Live price feed was not running in market hours")
        return chk("live", "Live share prices", "fixing", "The live feed was not running: started it")
    if age is None or age > 5:
        started = dt.datetime.fromisoformat(act[0]["created_at"].replace("Z", "+00:00"))
        if (dt.datetime.now(dt.timezone.utc) - started).total_seconds() > 420 and may("live", 8):
            restart("live.yml", f"Live prices stopped updating ({'none published' if age is None else f'{age:.0f} min old'})")
            return chk("live", "Live share prices", "fixing", "Prices had stopped updating: restarted the live feed")
        return chk("live", "Live share prices", "warn", "Live feed is starting up")
    return chk("live", "Live share prices", "ok", f"Updating every 15 seconds (newest {age * 60:.0f} s ago)")


def check_feed_values():
    """PSX numbers that stop changing during the session mean the exchange feed is stuck even though files publish."""
    if not market_open() or not PW:
        return None
    r, _ = fetch(RAW + "live/live.enc")
    if not r or not r.ok:
        return chk("feed", "PSX price feed", "warn", "Could not read the live price file")
    try:
        L = vault.open_sealed(r.text, PW)
    except Exception:
        return chk("feed", "PSX price feed", "warn", "Could not open the live price file")
    n = len(L.get("stocks") or {})
    lv = (L.get("index") or {}).get("level")
    sig = (lv, sum(1 for v in (L.get("stocks") or {}).values() if v and v[2]))
    prev = STATE["idx"]
    STATE["idx"] = (sig, prev[1] if prev and prev[0] == sig else time.time())
    frozen = (time.time() - STATE["idx"][1]) / 60
    if sig[1] == 0 and n >= 300:
        return chk("feed", "PSX price feed", "idle", "No shares have traded today yet (pre-open or a market holiday)")
    if n < 300:
        if may("feed", 15, 2):
            restart("live.yml", f"Only {n} shares in the live file (normally 500+)")
        return chk("feed", "PSX price feed", "fixing", f"Only {n} shares were coming through: restarted the live feed")
    if frozen > 12 and time.time() - STATE["idx"][1] < 4 * 3600:
        if may("feed", 20, 2):
            restart("live.yml", f"PSX numbers unchanged for {frozen:.0f} minutes")
        return chk("feed", "PSX price feed", "fixing", f"Numbers had not changed for {frozen:.0f} min: restarted the feed")
    return chk("feed", "PSX price feed", "ok", f"{n} shares coming through, numbers moving")


def check_news():
    age = slot_age(heads("nw/*"), "nw/", "HHMM") if feed_hours() else None
    if age is None or age > 30:
        age = branch_age("news")
    keeper = active("keeper.yml")
    limit = 8 if feed_hours() else 25
    if not keeper:
        if may("keeper", 10):
            restart("keeper.yml", "The background updater (keeper) was not running")
    if age is None or age > limit:
        if may("news", 15):
            dispatch("news.yml")
            if keeper and age and age > limit * 2:
                restart("keeper.yml", f"News and world markets {age:.0f} min old")
            else:
                incident(f"News and world markets {age:.0f} min old" if age else "News and world markets not found", "ran the news job")
        return chk("news", "News and world markets", "fixing", f"{age:.0f} min old: refreshing" if age else "Refreshing")
    return chk("news", "News and world markets", "ok",
               f"Updated {age:.0f} min ago" + ("" if keeper else " · keeper being restarted"))


def check_markets():
    if not PW:
        return None
    r, _ = fetch(RAW + "news/markets.enc")
    if not r or not r.ok:
        return chk("mkts", "World markets data", "warn", "Could not read the world markets file")
    try:
        D = vault.open_sealed(r.text, PW)
    except Exception:
        return chk("mkts", "World markets data", "warn", "Could not open the world markets file")
    rows, errs = D.get("rows") or [], D.get("errors") or []
    big = [x["s"] for x in rows if x.get("chg") is not None and abs(x["chg"]) > (0.25 if x["s"] in ("BTC-USD", "^VIX", "NG=F") else 0.08)]
    bad = []
    if len(rows) < 36:
        bad.append(f"only {len(rows)} of 41 markets")
    if errs:
        bad.append(f"{len(errs)} not read")
    if big:
        bad.append("unusual moves: " + ", ".join(big[:4]))
    if bad:
        if may("mkts", 30, 2):
            dispatch("news.yml")
            incident("World markets: " + "; ".join(bad), "re-read all world prices", "warn")
        return chk("mkts", "World markets data", "warn", "; ".join(bad) + " (re-reading)")
    return chk("mkts", "World markets data", "ok", f"All {len(rows)} markets read and checked")


def check_store():
    age = branch_age("store")
    t = now()
    busy = t.weekday() < 5 and 9 <= t.hour <= 21
    limit = 100 if busy else 26 * 60
    upd = active("update.yml")
    if age is not None and age > limit and not upd:
        if may("store", 60, 2):
            dispatch("update.yml")
            incident(f"Portal data last refreshed {age / 60:.1f} h ago", "ran the full data update")
        return chk("store", "Portal data (prices, results, flows)", "fixing", f"Last refresh {age / 60:.1f} h ago: refreshing now")
    return chk("store", "Portal data (prices, results, flows)", "ok",
               f"Refreshed {age:.0f} min ago" if age is not None and age < 120 else f"Refreshed {age / 60:.1f} h ago" if age else "Unknown")


def check_sources():
    out = []
    r, _ = fetch(RAW + "store/docs/data/flows.json")
    try:
        F = r.json()
        last = dt.date.fromisoformat(F["days"][-1]["d"])
        lag = sum(1 for i in range(1, (now().date() - last).days + 1) if _trading(dt.datetime.combine(last + dt.timedelta(days=i), dt.time())))
        if now().hour < 19:
            lag = max(0, lag - 1)            # NCCPL posts the day's figures in the evening
        if lag > 1:
            if may("flows", 180, 1) and not active("update.yml"):
                dispatch("update.yml")
                incident(f"Foreign/local flows {lag} trading days behind", "ran the data update to read NCCPL again", "warn")
            out.append(chk("flows", "Foreign & local flows (NCCPL)", "warn", f"Latest day {last:%d %b}: {lag} trading days behind"))
        else:
            out.append(chk("flows", "Foreign & local flows (NCCPL)", "ok", f"Latest day {last:%d %b %Y}"))
    except Exception:
        out.append(chk("flows", "Foreign & local flows (NCCPL)", "warn", "Could not read the flows file"))
    r, _ = fetch(RAW + "store/docs/data/macro.json")
    try:
        M = r.json()
        cpi, res = max(M.get("cpi") or {"": 0}), max(M.get("reserves") or {"": 0})
        cm = dt.date.fromisoformat(cpi + "-01")
        late = (now().date().year - cm.year) * 12 + now().date().month - cm.month > 2
        out.append(chk("macro", "Economy (CPI, reserves)", "warn" if late else "ok",
                       f"CPI to {cm:%b %Y}, reserves to {dt.date.fromisoformat(res):%d %b %Y}" + (" (CPI late)" if late else "")))
    except Exception:
        out.append(chk("macro", "Economy (CPI, reserves)", "warn", "Could not read the economy file"))
    return out


def check_site():
    ok = lambda r: r is not None and r.status_code == 200 and "Forward Edge" in r.text
    r, sec = fetch(SITE + f"?g={int(time.time())}")
    for wait in (5, 15):                     # one slow or dropped reply is common: ask again before calling it a problem
        if ok(r):
            break
        time.sleep(wait)
        r, sec = fetch(SITE + f"?g={int(time.time())}")
    if not ok(r):
        STATE["site_bad"] += 1
        why = f"{r.status_code}" if r is not None else "no reply"
        print(f"site check failed ({why}) {SITE}", flush=True)
        if STATE["site_bad"] >= 2 and may("site", 45, 2) and not active("update.yml"):
            dispatch("update.yml")
            incident(f"Website not answering properly ({why})", "rebuilt and redeployed the site", "alert")
        if STATE["site_bad"] < 2:
            return chk("site", "Website", "warn", f"Slow to answer once ({why}); checking again")
        return chk("site", "Website", "alert", f"Not answering properly ({why})")
    STATE["site_bad"] = 0
    head = gh("GET", "/commits/main")
    dep = gh("GET", "/deployments?per_page=1")
    try:
        hs, ds = head.json()["sha"], dep.json()[0]["sha"]
        hage = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(head.json()["commit"]["committer"]["date"].replace("Z", "+00:00"))).total_seconds() / 60
    except Exception:
        return chk("site", "Website", "ok", f"Up, answered in {sec:.1f} s")
    if hs != ds and hage > 20 and not active("update.yml"):
        last = [x for x in runs("update.yml", n=10) if x["head_sha"] == hs]
        if may("deploy", 30, 2):
            if last and last[0]["conclusion"] == "failure":
                gh("POST", f"/actions/runs/{last[0]['id']}/rerun-failed-jobs")
                incident("The latest site build failed", "re-ran the failed build")
            else:
                dispatch("update.yml")
                incident("The website is behind the latest changes", "rebuilt and redeployed the site")
        return chk("site", "Website", "fixing", "Behind the latest changes: redeploying")
    return chk("site", "Website", "ok" if sec < 4 else "warn", f"Up to date, answered in {sec:.1f} s")


def check_failed():
    r = gh("GET", "/actions/runs?per_page=40&status=failure")
    if not r.ok:
        return chk("jobs", "Background jobs", "warn", "Could not list the jobs")
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)
    fails, fixed = [], 0
    for x in r.json().get("workflow_runs", []):
        when = dt.datetime.fromisoformat(x["updated_at"].replace("Z", "+00:00"))
        wf = x["path"].split("/")[-1]
        if when < since or x["head_branch"] != "main":
            continue
        fails.append(x["name"])
        if wf in RERUN_OK and x["id"] not in STATE["reran"] and x.get("run_attempt", 1) < 3:
            # a newer successful run of the same job makes a re-run pointless
            newer = [y for y in runs(wf, n=3) if y["id"] > x["id"] and y["conclusion"] == "success"]
            STATE["reran"].add(x["id"])
            if newer:
                continue
            if gh("POST", f"/actions/runs/{x['id']}/rerun-failed-jobs").status_code == 201:
                fixed += 1
                incident(f"Job failed: {x['name']}", "re-ran its failed steps")
        elif wf == "deliver.yml" and x["id"] not in STATE["reran"]:
            STATE["reran"].add(x["id"])
            incident("Scheduled email/WhatsApp send failed", "not re-sent automatically (to avoid duplicates)", "alert")
    if not fails:
        return chk("jobs", "Background jobs", "ok", "No failures in the last 3 hours")
    return chk("jobs", "Background jobs", "fixing" if fixed else "warn", f"{len(fails)} failure(s) in 3 h" + (f", {fixed} re-run" if fixed else ""))


def check_speed():
    parts = []
    st = "ok"
    for name, url, kb_warn in (("live prices", RAW + "live/live.enc", 160), ("vault", RAW + "store/docs/data/vault.enc", 900)):
        r, sec = fetch(url)
        if r and r.ok:
            kb = len(r.content) / 1024
            parts.append(f"{name} {kb:.0f} KB in {sec:.1f} s")
            if kb > kb_warn or sec > 5:
                st = "warn"
    return chk("speed", "Loading speed", st, " · ".join(parts) or "Not measured")


# ---------------- publish ----------------
def publish(checks):
    rank = {"ok": 0, "idle": 0, "warn": 1, "fixing": 1, "alert": 2}
    worst = max((rank.get(c["status"], 1) for c in checks), default=0)
    doc = {"t": now().isoformat(timespec="seconds"), "overall": ["ok", "warn", "alert"][worst], "every": EVERY,
           "checks": checks, "incidents": STATE["incidents"][:40]}
    with tempfile.TemporaryDirectory() as d:
        Path(d, "watch.json").write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        g = lambda *a: subprocess.run(["git", *a], cwd=d, capture_output=True, text=True)
        g("init", "-q", "-b", "watch")
        g("add", "watch.json")
        g("-c", "user.name=kse100-guardian", "-c", "user.email=kse100-bot@users.noreply.github.com", "commit", "-qm", "watch")
        for i in range(3):
            r = g("push", "-q", "-f", f"https://x-access-token:{TOKEN}@github.com/{REPO}.git", "HEAD:refs/heads/watch")
            if r.returncode == 0:
                break
            time.sleep(5 * (i + 1))


def load_previous():
    r, _ = fetch(RAW + "watch/watch.json")
    try:
        STATE["incidents"] = r.json().get("incidents", [])[:40]
    except Exception:
        pass


def round_():
    checks = []
    for f in (check_live, check_feed_values, check_news, check_markets, check_store, check_site, check_failed, check_speed):
        try:
            c = f()
            if c:
                checks.append(c)
        except Exception as e:
            log(f"{f.__name__} failed: {e}")
    try:
        checks += check_sources()
    except Exception as e:
        log(f"check_sources failed: {e}")
    publish(checks)
    log(" | ".join(f"{c['id']}:{c['status']}" for c in checks))


def main():
    for _ in range(18):                     # a run that just handed over may still be finishing
        others = active("guardian.yml")
        if not others:
            break
        time.sleep(10)
    if active("guardian.yml"):
        log("Another guardian is already running - nothing to do")
        return 0
    load_previous()
    start = time.time()
    once = "--once" in sys.argv
    while True:
        t = time.time()
        round_()
        if once:
            return 0
        if time.time() - start > LEG:
            ok = dispatch("guardian.yml")
            log(f"Handing over to the next guardian run: {'ok' if ok else 'FAILED'}")
            return 0
        time.sleep(max(10, EVERY - (time.time() - t)))


if __name__ == "__main__":
    sys.exit(main())
