"""PSX trading calendar: weekends plus the exchange's holidays.

Fixed-date holidays are listed for the coming years. Islamic holidays depend on the moon and are only known a few
days ahead, so the live loop also detects a closed market by itself (nothing trades after the open) and the
website does the same. Keep this list in step with PSX_HOL in docs/index.html."""
import datetime as dt

HOLIDAYS = {
    # 2026 (PSX notice N-89 and later notices; confirmed against the days NCCPL published flows)
    "2026-02-05": "Kashmir Day", "2026-03-20": "Eid-ul-Fitr", "2026-03-23": "Pakistan Day", "2026-05-01": "Labour Day",
    "2026-05-26": "Eid-ul-Adha", "2026-05-27": "Eid-ul-Adha", "2026-05-28": "Eid-ul-Adha / Youm-e-Takbeer",
    "2026-06-25": "Ashura", "2026-06-26": "Ashura", "2026-08-14": "Independence Day", "2026-08-26": "Eid Milad-un-Nabi",
    "2026-11-09": "Iqbal Day", "2026-12-25": "Quaid-e-Azam Day",
    # 2027 fixed-date holidays on weekdays (Eid, Ashura and Milad dates are added when PSX announces them)
    "2027-02-05": "Kashmir Day", "2027-03-23": "Pakistan Day", "2027-05-28": "Youm-e-Takbeer", "2027-11-09": "Iqbal Day",
}


def _day(d):
    if isinstance(d, dt.datetime):
        return d.date()
    return d if isinstance(d, dt.date) else dt.date.fromisoformat(str(d)[:10])


def holiday_name(d):
    return HOLIDAYS.get(_day(d).isoformat())


def is_trading_day(d):
    d = _day(d)
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS


def prev_trading_day(d):
    d = d - dt.timedelta(days=1)
    while not is_trading_day(d):
        d -= dt.timedelta(days=1)
    return d
