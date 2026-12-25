"""Scheduled delivery of the Forward Edge market snapshot by email and WhatsApp.

Runs on GitHub Actions (deliver.yml), so it works while the owner's computer is off.
  python scraper/deliver.py check            -> prints the schedules that are due now (for the workflow)
  python scraper/deliver.py send [--test ID]  -> builds the snapshot PDF in a headless browser and sends it

Contacts and schedules live in data/delivery.enc, encrypted with the portal password (set from the portal's
"Auto-send" panel). Sending uses GitHub secrets:
  email:    SMTP_USER, SMTP_PASS  (Gmail: an app password)  [SMTP_HOST, SMTP_PORT, SMTP_FROM optional]
  WhatsApp: WA_TOKEN, WA_PHONE_ID (Meta WhatsApp Cloud API)   [WA_TEMPLATE, WA_LANG optional]
Logs never print email addresses or phone numbers in full.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import smtplib
import sys
import time
from email.message import EmailMessage
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CFG_FILE = ROOT / "data" / "delivery.enc"
STATE_FILE = Path(os.environ.get("DELIVERY_STATE", "state/state.json"))
_R = os.environ.get("GITHUB_REPOSITORY", "shoaibahmedriz-wq/PSX-Tracker")
SITE = os.environ.get("SITE_URL", f"https://{_R.split('/')[0]}.github.io/{_R.split('/')[1]}/")
PKT = dt.timezone(dt.timedelta(hours=5))
WINDOW_MIN = 20           # the sender checks every minute; a time missed by more than 20 minutes is not sent late


def now_pkt():
    return dt.datetime.now(PKT)


def mask_email(e):
    u, _, d = e.partition("@")
    return (u[:1] + "***@" + d) if d else "***"


def mask_phone(p):
    return p[:4] + "****" + p[-3:] if len(p) > 7 else "****"


def norm_phone(p):
    d = re.sub(r"\D", "", p or "")
    if d.startswith("00"):
        d = d[2:]
    if d.startswith("03") and len(d) == 11:          # Pakistani mobile written locally
        d = "92" + d[1:]
    return d


KEY_FILE = ROOT / "data" / "delivery_key.enc"     # private key, sealed with the portal password
PUB_FILE = ROOT / "data" / "delivery_pub.pem"     # public key: lets settings be saved without knowing the password


def _private_key():
    from cryptography.hazmat.primitives import serialization
    pem = vault.open_sealed(KEY_FILE.read_text(), os.environ["PORTAL_PASSWORD"])["pem"].encode()
    return serialization.load_pem_private_key(pem, password=None)


def open_pk(box):
    """Settings written with the public key: RSA-OAEP(SHA-256) wraps an AES-256-GCM key over gzip JSON."""
    import gzip
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    d = base64.b64decode
    k = _private_key().decrypt(d(box["ek"]), padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    return json.loads(gzip.decompress(AESGCM(k).decrypt(d(box["iv"]), d(box["data"]), None)))


def seal_pk(obj, pub_pem: bytes) -> str:
    import gzip
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    pub = serialization.load_pem_public_key(pub_pem)
    k, iv = os.urandom(32), os.urandom(12)
    ct = AESGCM(k).encrypt(iv, gzip.compress(json.dumps(obj, ensure_ascii=False).encode()), None)
    ek = pub.encrypt(k, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    e = lambda b: base64.b64encode(b).decode()
    return json.dumps({"v": "pk1", "ek": e(ek), "iv": e(iv), "data": e(ct)})


def cmd_keygen():
    if KEY_FILE.exists() and PUB_FILE.exists():
        print("Delivery key already exists.")
        return
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(vault.seal({"pem": pem}, os.environ["PORTAL_PASSWORD"]))
    PUB_FILE.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    print("Delivery key created.")


def load_cfg():
    if not CFG_FILE.exists():
        return {"contacts": [], "schedules": []}
    box = json.loads(CFG_FILE.read_text())
    if box.get("v") == "pk1":
        return open_pk(box)
    return vault.open_sealed(CFG_FILE.read_text(), os.environ["PORTAL_PASSWORD"])


def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def save_state(st):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    st["log"] = st.get("log", [])[-60:]
    STATE_FILE.write_text(json.dumps(st, indent=1))


def channels():
    return {"email": bool(os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASS")),
            "whatsapp": bool(os.environ.get("WA_TOKEN") and os.environ.get("WA_PHONE_ID"))}


def slot_hm(t, now):
    """'close' = after the PSX close: 4:15 PM, or 4:45 PM on Fridays (the market closes at 4:30 PM then)."""
    if t == "close":
        return (16, 45) if now.isoweekday() == 5 else (16, 15)
    h, m = map(int, t.split(":"))
    return h, m


def due(cfg, st, now):
    out, today = [], now.date().isoformat()
    for s in cfg.get("schedules", []):
        if not s.get("on") or now.isoweekday() not in (s.get("days") or []):
            continue
        try:
            h, m = slot_hm(s["time"], now)
        except Exception:
            continue
        at = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if at <= now < at + dt.timedelta(minutes=WINDOW_MIN) and st.get("sent", {}).get(s["id"], "")[:10] != today:
            out.append(s)
    return out


def recipients(cfg, s):
    cs = cfg.get("contacts", [])
    return cs if s.get("to") == "all" else [c for c in cs if c.get("id") in (s.get("to") or [])]


# --------------------------------------------------------------------------- build the snapshot
def build_snapshot():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1300, "height": 1000})
        pg.goto(SITE, wait_until="domcontentloaded", timeout=90000)
        pg.evaluate("pw => localStorage.setItem('kse100.pw', pw)", os.environ["PORTAL_PASSWORD"])
        pg.goto(SITE, wait_until="domcontentloaded", timeout=90000)
        pg.wait_for_function("window.feReady && window.feReady()", timeout=180000)
        pg.wait_for_timeout(4000)
        snap = pg.evaluate("window.feSnapshotExport()")
        b.close()
    snap["pdf_bytes"] = base64.b64decode(snap.pop("pdf").split(",", 1)[1])
    return snap


# --------------------------------------------------------------------------- senders
def send_email(to, snap):
    host = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.environ.get("SMTP_PORT") or 465)
    user, pw = os.environ["SMTP_USER"], os.environ["SMTP_PASS"]
    sender = os.environ.get("SMTP_FROM") or f"Forward Edge <{user}>"
    stamp = now_pkt().strftime("%d %b %Y, %I:%M %p")
    m = EmailMessage()
    m["Subject"] = f"Forward Edge — {snap['title']} — {stamp} PKT"
    m["From"], m["To"] = sender, to
    esc = lambda t: (t or "").replace("&", "&amp;").replace("<", "&lt;").replace("\n", "<br>")
    plain = f"{snap['title']} — {stamp} PKT\n\nNOW\n{snap['now']}\n\nNEXT\n{snap['next']}\n\nThe full one-page report is attached (PDF).\nFor information only — not investment advice."
    m.set_content(plain)
    m.add_alternative(f"""<div style="font-family:Segoe UI,Arial,sans-serif;max-width:620px;color:#14213d">
      <div style="background:#14213d;color:#fff;padding:12px 16px;border-bottom:3px solid #da2862"><b style="font-size:17px">Forward Edge</b>
      <span style="opacity:.8"> · {esc(snap['title'])} · {stamp} PKT</span></div>
      <div style="padding:12px 16px;border:1px solid #e2e8f0;border-top:0">
      <p style="margin:0 0 4px;font-size:11px;letter-spacing:.06em;color:#da2862"><b>WHAT'S HAPPENING NOW</b></p><p style="margin:0 0 12px">{esc(snap['now'])}</p>
      <p style="margin:0 0 4px;font-size:11px;letter-spacing:.06em;color:#862878"><b>WHAT TO EXPECT NEXT</b></p><p style="margin:0 0 12px">{esc(snap['next'])}</p>
      <p style="margin:0;color:#64748b;font-size:12px">The full one-page report is attached (PDF). For information only — not investment advice.</p></div></div>""",
                    subtype="html")
    m.add_attachment(snap["pdf_bytes"], maintype="application", subtype="pdf", filename=snap["name"])
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=60) as s:
            s.login(user, pw)
            s.send_message(m)
    else:
        with smtplib.SMTP(host, port, timeout=60) as s:
            s.starttls()
            s.login(user, pw)
            s.send_message(m)


_WA_MEDIA = {}


def send_whatsapp(phone, snap):
    import requests
    tok, pid = os.environ["WA_TOKEN"], os.environ["WA_PHONE_ID"]
    api = f"https://graph.facebook.com/v21.0/{pid}"
    hdr = {"Authorization": f"Bearer {tok}"}
    if "id" not in _WA_MEDIA:
        r = requests.post(f"{api}/media", headers=hdr, timeout=60, data={"messaging_product": "whatsapp", "type": "application/pdf"},
                          files={"file": (snap["name"], snap["pdf_bytes"], "application/pdf")})
        r.raise_for_status()
        _WA_MEDIA["id"] = r.json()["id"]
    stamp = now_pkt().strftime("%d %b %Y, %I:%M %p")
    summary = f"{snap['title']} · {stamp} PKT"
    doc = {"id": _WA_MEDIA["id"], "filename": snap["name"]}
    tpl = os.environ.get("WA_TEMPLATE")
    if tpl:     # needed to message people who have not written to the business number in the last 24 hours
        body = {"messaging_product": "whatsapp", "to": phone, "type": "template",
                "template": {"name": tpl, "language": {"code": os.environ.get("WA_LANG") or "en"},
                             "components": [{"type": "header", "parameters": [{"type": "document", "document": doc}]},
                                            {"type": "body", "parameters": [{"type": "text", "text": summary}]}]}}
    else:
        now_txt = re.sub(r"\s+", " ", snap.get("now") or "")[:700]
        body = {"messaging_product": "whatsapp", "to": phone, "type": "document",
                "document": {**doc, "caption": f"Forward Edge — {summary}\n\nNow: {now_txt}"}}
    r = requests.post(f"{api}/messages", headers={**hdr, "Content-Type": "application/json"}, json=body, timeout=60)
    if not r.ok:
        err = (r.json().get("error") or {}) if r.headers.get("content-type", "").startswith("application/json") else {}
        raise RuntimeError(f"{r.status_code} {err.get('message') or r.text[:150]}")


# --------------------------------------------------------------------------- main
def cmd_check():
    cfg, st = load_cfg(), load_state()
    d = due(cfg, st, now_pkt())
    print(f"{len(cfg.get('schedules', []))} schedules, {len(cfg.get('contacts', []))} contacts; due now: {[s.get('name') for s in d]}")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"due={'yes' if d else 'no'}\n")
    st["channels"] = channels()
    save_state(st)
    return bool(d)


def cmd_send(test_id=None):
    cfg, st, now = load_cfg(), load_state(), now_pkt()
    st["channels"] = ch = channels()
    if test_id:
        slots = [s for s in cfg.get("schedules", []) if s.get("id") == test_id] or cfg.get("schedules", [])[:1]
    else:
        slots = due(cfg, st, now)
    if not slots and test_id:
        snap = build_snapshot()
        print(f"Test build only (no schedules yet): {snap['title']}, {len(snap['pdf_bytes']) // 1024} KB, prices as of {snap.get('asOf')}")
        save_state(st)
        return
    if not slots:
        print("Nothing due.")
        save_state(st)
        return
    snap = build_snapshot()
    print(f"Snapshot built: {snap['title']}, {len(snap['pdf_bytes']) // 1024} KB, prices as of {snap.get('asOf')}, traded today: {snap.get('traded')}")
    stamp = now.strftime("%d %b %H:%M")
    for s in slots:
        name = s.get("name") or "Schedule"
        if not test_id and s.get("tradingOnly") and (lambda hm: hm[0] * 60 + hm[1])(slot_hm(s["time"], now)) >= 9 * 60 + 45 and not snap.get("traded"):
            st.setdefault("sent", {})[s["id"]] = now.date().isoformat() + " skipped"
            st.setdefault("log", []).append({"at": stamp, "name": name, "msg": "skipped — PSX did not trade today"})
            print(f"{name}: skipped (no trading today)")
            continue
        ok_e = ok_w = 0
        errs = []
        for c in recipients(cfg, s):
            if s.get("email") and c.get("email"):
                if not ch["email"]:
                    errs.append("email not set up")
                else:
                    try:
                        send_email(c["email"], snap)
                        ok_e += 1
                        print(f"  email -> {mask_email(c['email'])}: sent")
                    except Exception as e:
                        errs.append(f"email {mask_email(c['email'])}: {str(e)[:120]}")
            if s.get("wa") and c.get("phone"):
                if not ch["whatsapp"]:
                    errs.append("WhatsApp not set up")
                else:
                    ph = norm_phone(c["phone"])
                    try:
                        send_whatsapp(ph, snap)
                        ok_w += 1
                        print(f"  WhatsApp -> {mask_phone(ph)}: sent")
                    except Exception as e:
                        errs.append(f"WhatsApp {mask_phone(ph)}: {str(e)[:150]}")
            time.sleep(1)
        # the delivery log is public (scrambled settings are not): keep addresses and numbers out of it
        errs = list(dict.fromkeys(re.sub(r"\S+@\S+|\+?\d[\d*]{6,}", "•••", e) for e in errs))
        msg = f"{'TEST · ' if test_id else ''}{ok_e} email{'s' if ok_e != 1 else ''}, {ok_w} WhatsApp" + (f" · problems: {'; '.join(errs[:3])}" if errs else "")
        print(f"{name}: {msg}")
        if not test_id:
            st.setdefault("sent", {})[s["id"]] = now.strftime("%Y-%m-%d %H:%M")
        st.setdefault("log", []).append({"at": stamp, "name": name, "msg": msg})
    save_state(st)


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] == "check":
        sys.exit(0 if cmd_check() or "--exit" not in a else 3)
    elif a[0] == "keygen":
        cmd_keygen()
    elif a[0] == "send":
        cmd_send(a[a.index("--test") + 1] if "--test" in a and len(a) > a.index("--test") + 1 and a[a.index("--test") + 1] else None)
