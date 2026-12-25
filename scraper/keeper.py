"""Keeps every part of the portal updating by itself, without relying on GitHub's schedules (which are
sometimes skipped or delayed).

Runs for ~5.5 hours, then starts a fresh copy of itself, so it is always running:
  - news headlines and world markets: refreshed every 2 minutes (in market hours the live price job does it)
  - live prices: makes sure the minute-by-minute price job is running during market hours
  - results and announcements: checked every 15 minutes on weekdays 9 AM - 10 PM, hourly otherwise
GitHub's own schedules stay in place as a backup that restarts this keeper if the chain is ever broken.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
REPO = os.environ["GITHUB_REPOSITORY"]
RUN_ID = os.environ.get("GITHUB_RUN_ID", "")
API = f"https://api.github.com/repos/{REPO}"
H = {"Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": "application/vnd.github+json"}
LIFETIME_MIN = int(os.environ.get("KEEPER_MINUTES", "330"))
PKT = dt.timezone(dt.timedelta(hours=5))


def log(msg):
    print(dt.datetime.now(PKT).strftime("%H:%M"), msg, flush=True)


def runs(wf, n=10):
    r = requests.get(f"{API}/actions/workflows/{wf}/runs", headers=H, params={"per_page": n}, timeout=30)
    r.raise_for_status()
    return r.json().get("workflow_runs") or []


def active(wf):
    return [x for x in runs(wf) if x["status"] != "completed" and str(x["id"]) != RUN_ID]


def dispatch(wf):
    r = requests.post(f"{API}/actions/workflows/{wf}/dispatches", headers=H, json={"ref": "main"}, timeout=30)
    log(f"started {wf}" if r.status_code == 204 else f"could not start {wf}: HTTP {r.status_code} {r.text[:150]}")


def when(x):
    return dt.datetime.fromisoformat(x["created_at"].replace("Z", "+00:00"))


def market_hours(now):
    t = now.hour * 60 + now.minute
    try:
        import psx_calendar
        trading = psx_calendar.is_trading_day(now.date())
    except Exception:
        trading = now.weekday() < 5
    return trading and 9 * 60 + 5 <= t <= 16 * 60 + 30


def check_live(now):
    if market_hours(now) and not active("live.yml"):
        log("live price job not running during market hours")
        dispatch("live.yml")


def check_results(now):
    """Results and announcements: a check (about 5 minutes long) every 15 minutes on weekdays 9 AM - 10 PM,
    when most results are announced; hourly at other times. GitHub's own schedule stays as a backup."""
    if active("update.yml"):
        return
    done = [x for x in runs("update.yml", 15) if x["status"] == "completed"]
    last = max((when(x) for x in done), default=None)
    age = (dt.datetime.now(dt.timezone.utc) - last).total_seconds() / 60 if last else 1e9
    t = now.hour * 60 + now.minute
    busy_day = now.weekday() < 5 and 9 * 60 <= t <= 22 * 60
    if age > (15 if busy_day else 60):
        log(f"results check due (last {age:.0f} min ago)")
        dispatch("update.yml")


def news_refs(git, now):
    """Push targets for the news commit: the 'news' branch plus nw/HHMM named after its 2-minute slot (a branch name
    never asked for before is served fresh by GitHub's file host at once). Slots older than ~12 minutes are deleted."""
    slot = f"{now:%H}{now.minute // 2 * 2:02d}"
    keep = {f"{(now - dt.timedelta(minutes=2 * i)):%H}{(now - dt.timedelta(minutes=2 * i)).minute // 2 * 2:02d}" for i in range(6)}
    old = []
    try:
        old = [l.split("refs/heads/nw/")[1] for l in git("ls-remote", "--heads", "origin", "nw/*").stdout.split()
               if l.startswith("refs/heads/nw/")]
    except Exception:
        pass
    return ["HEAD:refs/heads/news", f"HEAD:refs/heads/nw/{slot}"] + [f":refs/heads/nw/{o}" for o in old if o not in keep]


def publish_news():
    sys.path.insert(0, str(ROOT / "scraper"))
    import markets
    import news
    import vault
    work = ROOT / ".newsbranch"
    work.mkdir(exist_ok=True)
    nd = news.collect(ROOT / "docs" / "data" / "summary.json")
    (work / "news.json").write_text(json.dumps(nd, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    files = ["news.json"]
    pw = os.environ.get("PORTAL_PASSWORD")
    if pw:
        md = markets.collect()
        coal = next((r for r in md["rows"] if r["s"] == "COAL-RB"), None)
        print(f"markets: {len(md['rows'])} rows; Richards Bay coal {coal['price'] if coal else 'MISSING'}"
              f"{' ' + str(coal.get('period') or '') if coal else ''}; problems: {md['errors'][:3]}", flush=True)
        (work / "markets.enc").write_text(vault.seal(md, pw), encoding="utf-8")
        files.append("markets.enc")
    git = lambda *a: subprocess.run(["git", *a], cwd=work, capture_output=True, text=True)
    if not (work / ".git").exists():
        git("init", "-q")
    git("checkout", "-q", "--orphan", f"t{int(time.time())}")
    git("add", *files)
    git("-c", "user.name=kse100-bot", "-c", "user.email=kse100-bot@users.noreply.github.com", "commit", "-q", "-m", "news")
    url = f"https://x-access-token:{os.environ['GH_TOKEN']}@github.com/{REPO}.git"
    if not git("remote").stdout.strip():
        git("remote", "add", "origin", url)
    else:
        git("remote", "set-url", "origin", url)
    for i in range(3):                                  # another publisher may be pushing at the same moment
        r = git("push", "-q", "-f", "origin", *news_refs(git, dt.datetime.now(PKT)))
        if not r.returncode:
            break
        time.sleep(5 * (i + 1))
    log(f"news {len(nd['items'])} headlines" + (f", markets {len(md['rows'])} prices" if pw else "") + (" - publish FAILED " + r.stderr[:150] if r.returncode else ""))


def main():
    # a copy that was just started by the previous keeper waits for it to hand over;
    # a second copy (e.g. a backup schedule firing while a keeper runs) stops
    me = dt.datetime.now(dt.timezone.utc)
    try:
        r = requests.get(f"{API}/actions/runs/{RUN_ID}", headers=H, timeout=30)
        me = when(r.json())
    except Exception:
        pass
    for _ in range(8):
        older = [x for x in active("keeper.yml") if (when(x), x["id"]) < (me, int(RUN_ID or 0))]
        if not older:                  # nobody started before this one is still running
            break
        time.sleep(20)
    else:
        log("another keeper is already running - nothing to do")
        return 0
    start = time.time()
    last_news = last_check = 0.0
    log("keeper started")
    while (time.time() - start) / 60 < LIFETIME_MIN:
        now = dt.datetime.now(PKT)
        if time.time() - last_check >= 60:
            last_check = time.time()
            for f in (check_live, check_results):
                try:
                    f(now)
                except Exception as e:
                    log(f"{f.__name__} failed: {e}")
        gap = time.time() - last_news
        if gap >= 120 and (gap >= 600 or not (market_hours(now) and active("live.yml"))):
            last_news = time.time()
            try:
                publish_news()
            except Exception as e:
                log(f"news/markets failed: {e}")
        time.sleep(30)
    dispatch("keeper.yml")            # hand over to a fresh copy
    log("keeper handed over")
    return 0


if __name__ == "__main__":
    sys.exit(main())
