"""Texting (Twilio Verify), email (SMTP), throttling, name search and list parsing."""
import base64
import csv
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import smtplib
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from email.message import EmailMessage

from . import db

log = logging.getLogger("wedding")

# ---------------------------------------------------------------- phones & names


def normalize_phone(raw):
    """Return +1XXXXXXXXXX for US numbers, +<digits> for international, '' if unusable."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("00"):   # international dialled with 00 instead of +
        raw, digits = "+" + digits[2:], digits[2:]
    if raw.startswith("+") and 8 <= len(digits) <= 15:
        return "+" + digits
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return ""


def mask_phone(phone):
    d = re.sub(r"\D", "", phone or "")
    return f"(•••) •••-{d[-4:]}" if len(d) >= 4 else ""


def pretty_phone(phone):
    d = re.sub(r"\D", "", phone or "")
    if len(d) == 11 and d.startswith("1"):
        return f"({d[1:4]}) {d[4:7]}-{d[7:]}"
    return phone or ""


def fold(text):
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split()


NICKNAMES = {
    "chris": ["christopher", "christian", "christine", "christina"],
    "tori": ["victoria"], "vicky": ["victoria"], "vicki": ["victoria"],
    "mike": ["michael"], "matt": ["matthew"], "dan": ["daniel"], "dave": ["david"],
    "jim": ["james"], "jimmy": ["james"], "bob": ["robert"], "rob": ["robert"],
    "bill": ["william"], "will": ["william"], "liz": ["elizabeth"], "beth": ["elizabeth"],
    "kate": ["katherine", "kathryn", "catherine"], "katie": ["katherine", "kathryn", "catherine"],
    "tom": ["thomas"], "tony": ["anthony"], "joe": ["joseph"], "nick": ["nicholas"],
    "steve": ["steven", "stephen"], "jen": ["jennifer"], "jenn": ["jennifer"], "sam": ["samantha", "samuel"],
    "alex": ["alexander", "alexandra"], "ben": ["benjamin"], "jon": ["jonathan"], "andy": ["andrew"],
    "pat": ["patrick", "patricia"], "rick": ["richard"], "rich": ["richard"], "meg": ["megan", "margaret"],
}


def name_matches(query_tokens, guest):
    """Every query token must start one of the guest's name words (nicknames allowed)."""
    words = fold(guest["first_name"]) + fold(guest["last_name"])
    for q in query_tokens:
        options = [q] + NICKNAMES.get(q, [])
        if not any(w.startswith(o) for w in words for o in options):
            return False
    return True


# ---------------------------------------------------------------- throttling


def allow(key, limit, window_seconds):
    """Fixed-window rate limit stored in the database. True if the action may proceed."""
    now = time.time()
    row = db.query("SELECT count, window_start FROM throttle WHERE key = ?", (key,), one=True)
    if not row or now - row["window_start"] > window_seconds:
        db.execute(
            "INSERT INTO throttle (key, count, window_start) VALUES (?, 1, ?) "
            "ON CONFLICT (key) DO UPDATE SET count = 1, window_start = excluded.window_start",
            (key, now), sync=False,
        )
        return True
    if row["count"] >= limit:
        return False
    db.execute("UPDATE throttle SET count = count + 1 WHERE key = ?", (key,), sync=False)
    return True


# ---------------------------------------------------------------- text verification

TW_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TW_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
TW_VERIFY = os.environ.get("TWILIO_VERIFY_SERVICE_SID", "")
SMS_LIVE = bool(TW_SID and TW_TOKEN and TW_VERIFY)
DEV_SHOW_CODES = os.environ.get("DEV_SHOW_CODES") == "1"


def _twilio(path, fields):
    req = urllib.request.Request(
        f"https://verify.twilio.com/v2/Services/{TW_VERIFY}/{path}",
        data=urllib.parse.urlencode(fields).encode(),
        headers={"Authorization": "Basic " + base64.b64encode(f"{TW_SID}:{TW_TOKEN}".encode()).decode()},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:300]
        log.warning("Twilio %s failed: %s %s", path, e.code, body)
        return {"status": "error", "http": e.code}
    except Exception as e:  # network trouble
        log.warning("Twilio %s failed: %s", path, e)
        return {"status": "error"}


def _hash(code, guest_id):
    return hashlib.sha256(f"{guest_id}:{code}".encode()).hexdigest()


def send_code(guest, phone):
    """Text a 6-digit code to phone. Returns (ok, dev_code_or_None)."""
    if SMS_LIVE:
        res = _twilio("Verifications", {"To": phone, "Channel": "sms"})
        return res.get("status") == "pending", None
    code = f"{secrets.randbelow(1_000_000):06d}"
    db.execute(
        "INSERT INTO codes (guest_id, code_hash, expires_at, attempts) VALUES (?, ?, ?, 0) "
        "ON CONFLICT (guest_id) DO UPDATE SET code_hash = excluded.code_hash, "
        "expires_at = excluded.expires_at, attempts = 0",
        (guest["id"], _hash(code, f"{guest['id']}:{phone}"), time.time() + 600), sync=False,
    )
    log.warning("TEST MODE (no Twilio configured): code for guest %s is %s", guest["id"], code)
    return True, (code if DEV_SHOW_CODES else None)


def check_code(guest, code, phone):
    code = re.sub(r"\D", "", code or "")
    if len(code) < 4:
        return False
    if SMS_LIVE:
        res = _twilio("VerificationCheck", {"To": phone, "Code": code})
        return res.get("status") == "approved"
    row = db.query("SELECT * FROM codes WHERE guest_id = ?", (guest["id"],), one=True)
    if not row or row["expires_at"] < time.time() or row["attempts"] >= 5:
        return False
    db.execute("UPDATE codes SET attempts = attempts + 1 WHERE guest_id = ?", (guest["id"],), sync=False)
    if hmac.compare_digest(row["code_hash"], _hash(code, f"{guest['id']}:{phone}")):
        db.execute("DELETE FROM codes WHERE guest_id = ?", (guest["id"],), sync=False)
        return True
    return False


# ---------------------------------------------------------------- email

RESEND_KEY = os.environ.get("RESEND_API_KEY", "")
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or 587)
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
MAIL_FROM = os.environ.get("MAIL_FROM", "") or SMTP_USER
EMAIL_LIVE = bool(MAIL_FROM and (RESEND_KEY or SMTP_HOST))
EMAIL_VIA = "Resend" if RESEND_KEY else ("SMTP" if SMTP_HOST else "")
REPLY_TO = os.environ.get("MAIL_REPLY_TO", "")


def _send_resend(to, subject, text, html):
    body = {"from": MAIL_FROM, "to": [to], "subject": subject, "text": text}
    if html:
        body["html"] = html
    if REPLY_TO:
        body["reply_to"] = REPLY_TO
    req = urllib.request.Request(
        "https://api.resend.com/emails", data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {RESEND_KEY}", "Content-Type": "application/json",
                 "User-Agent": "wedding-rsvp/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            log.info("Email sent to %s via Resend: %s (%s)", to, subject, json.loads(r.read()).get("id", ""))
            return True, ""
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        log.warning("Resend email to %s failed: %s %s", to, e.code, detail)
        return False, f"{e.code} {detail}"
    except Exception as e:
        log.warning("Resend email to %s failed: %s", to, e)
        return False, str(e)


def _send_now(to, subject, text, html):
    if RESEND_KEY:
        return _send_resend(to, subject, text, html)
    msg = EmailMessage()
    msg["From"] = MAIL_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    try:
        if SMTP_PORT == 465:
            s = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20)
        else:
            s = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20)
            s.starttls()
        if SMTP_USER:
            s.login(SMTP_USER, SMTP_PASSWORD)
        s.send_message(msg)
        s.quit()
        log.info("Email sent to %s: %s", to, subject)
        return True, ""
    except Exception as e:
        log.warning("Email to %s failed: %s", to, e)
        return False, str(e)


def send_email_now(to, subject, text, html=""):
    """Send right away and report (ok, detail). For the dashboard's test button."""
    if not EMAIL_LIVE:
        return False, "Email isn't connected (test mode)."
    return _send_now(to, subject, text, html)


def send_email(to, subject, text, html=""):
    """Send in the background so the guest never waits on the mail server."""
    to = (to or "").strip()
    if not to:
        return
    if not EMAIL_LIVE:
        log.warning("TEST MODE (no SMTP configured): would email %s: %s\n%s", to, subject, text)
        return
    threading.Thread(target=_send_now, args=(to, subject, text, html), daemon=True).start()


# ---------------------------------------------------------------- invitation list parsing

def _norm_header(h):
    return re.sub(r"[^a-z0-9]+", " ", (h or "").lower()).strip()


def _split_full(name):
    name = " ".join((name or "").split())
    if not name:
        return "", ""
    if "," in name:  # "Smith, John"
        last, first = [p.strip() for p in name.split(",", 1)]
        return first, last
    parts = name.rsplit(" ", 1)
    return (parts[0], parts[1]) if len(parts) == 2 else (parts[0], "")


def split_couple(names):
    """'John & Jane Smith' -> [('John','Smith'),('Jane','Smith')];
    'John Smith and Jane Doe' -> [('John','Smith'),('Jane','Doe')]."""
    parts = [p.strip() for p in re.split(r"\s*(?:,\s*(?:and\b|&)?|&|\band\b|\+|/)\s*", names or "", flags=re.I) if p.strip()]
    if not parts:
        return []
    people = [_split_full(p) for p in parts]
    # A name without a surname borrows the next surname in the list:
    # "Karen & Thomas Wood and Rose Fennell" -> Karen Wood, Thomas Wood, Rose Fennell
    out, carry = [], ""
    for first, last in reversed(people):
        if last:
            carry = last
        out.append((first, last or carry))
    return list(reversed(out))


def _delimiter(text):
    """Tab when pasted from a spreadsheet or exported as .txt/.tsv; otherwise comma."""
    head = text[:4000]
    return "\t" if head.count("\t") > head.count(",") else ","


def read_rows(filename, data):
    """Return list of dicts with normalized headers from a .csv or .xlsx upload."""
    if filename.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = [[("" if c is None else str(c)).strip() for c in r] for r in ws.iter_rows(values_only=True)]
    else:
        text = data.decode("utf-8-sig", errors="replace") if isinstance(data, bytes) else data
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=_delimiter(text))]
    rows = [r for r in rows if any(r)]
    if not rows:
        return []
    headers = [_norm_header(h) for h in rows[0]]
    return [dict(zip(headers, r + [""] * (len(headers) - len(r)))) for r in rows[1:]]


def _get(row, *names):
    for n in names:
        v = row.get(n, "")
        if v:
            return v.strip()
    return ""


def _names(row):
    v = _get(row, "names", "guest names", "name s", "recipient", "recipients", "addressee")
    if not v:
        v = next((val for k, val in row.items() if k.startswith("recipient") and val), "")
    return v.strip()


def _address(row):
    z = _get(row, "zip code", "zip", "zipcode", "postal code")
    if z.isdigit() and len(z) < 5:
        z = z.zfill(5)  # spreadsheets drop leading zeros from NJ/New England zips
    return {"address": _get(row, "address", "street", "address 1", "street address"),
            "city": _get(row, "city"), "state": _get(row, "state"), "zip": z}


def parse_invitations(rows):
    """Turn spreadsheet rows into invitations, each with 1+ individual guests.

    Supported layouts (headers are case-insensitive):
      A) One row per invitation: Invitation, Guest 1 First Name, Guest 1 Last Name, Guest 1 Phone,
         Guest 1 Email, Guest 2 First Name, ... (up to Guest 6). "Guest 1 Name" also works.
      B) One row per invitation with combined names: Names ("John & Jane Smith"), Phone, Phone 2, Email, Email 2
      C) One row per person: Invitation, First Name, Last Name, Phone, Email
         (rows sharing an Invitation label are grouped together)
    """
    invitations, by_label = [], {}

    def add(label, people, line, explicit, addr):
        inv = by_label.get(label) if explicit else None
        if inv is None:
            inv = {"label": label, "guests": [], "line": line, **addr}
            invitations.append(inv)
            if explicit:
                by_label[label] = inv
        inv["guests"].extend(people)

    for i, row in enumerate(rows, start=2):
        label = _get(row, "invitation", "invitation name", "household", "party", "invite")
        explicit = bool(label)
        people = []
        if any(k.startswith("guest 1") for k in row):
            for n in range(1, 7):
                p = f"guest {n} "
                first, last = _get(row, p + "first name", p + "first"), _get(row, p + "last name", p + "last")
                if not first and _get(row, p + "name", p + "full name"):
                    first, last = _split_full(_get(row, p + "name", p + "full name"))
                if first:
                    people.append({"first_name": first, "last_name": last,
                                   "phone_raw": _get(row, p + "phone", p + "cell", p + "mobile"),
                                   "email": _get(row, p + "email")})
        elif _names(row) and not _get(row, "first name", "first"):
            pairs = split_couple(_names(row))
            phones = [_get(row, "phone", "phone 1", "cell"), _get(row, "phone 2", "cell 2")]
            emails = [_get(row, "email", "email 1"), _get(row, "email 2")]
            for n, (first, last) in enumerate(pairs):
                people.append({"first_name": first, "last_name": last,
                               "phone_raw": phones[n] if n < 2 else "", "email": emails[n] if n < 2 else ""})
        else:
            first, last = _get(row, "first name", "first"), _get(row, "last name", "last")
            if not first and _get(row, "name", "full name", "guest", "guest name"):
                first, last = _split_full(_get(row, "name", "full name", "guest", "guest name"))
            if first:
                people.append({"first_name": first, "last_name": last,
                               "phone_raw": _get(row, "phone", "cell", "mobile", "phone number"),
                               "email": _get(row, "email", "email address")})
        if not people:
            continue
        for p in people:
            p["phone"] = normalize_phone(p["phone_raw"])
            p["warnings"] = []
            if not p["phone_raw"]:
                p["warnings"].append("No phone number yet. Add one later (re-upload with phones) so they can verify by text, or RSVP for them.")
            elif not p["phone"]:
                p["warnings"].append(f"Phone \"{p['phone_raw']}\" doesn't look valid.")
        if not label:
            lasts = sorted({p["last_name"] for p in people if p["last_name"]})
            label = _names(row) or (" & ".join(p["first_name"] for p in people) + (" " + " / ".join(lasts) if lasts else ""))
        add(label, people, i, explicit, _address(row))
    return invitations
