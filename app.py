"""Christopher & Victoria — wedding RSVP app.

Guests: search their name -> verify by text code -> RSVP -> confirmation email.
Admins (Chris & Tori): dashboard, invitation-list upload, register guests, export, settings.
"""
import csv
import hmac
import io
import json
import logging
import os
import re
import secrets
import tempfile
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo

from flask import (Flask, Response, abort, flash, jsonify, redirect, render_template,
                   request, send_file, send_from_directory, session, url_for)
from markupsafe import escape

from wedding import photos as ph
from wedding import db, preview, r2, services as sv
from wedding import docs as dx

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("wedding")

app = Flask(__name__, static_folder="static", template_folder="templates")
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
if not os.environ.get("SECRET_KEY"):
    log.warning("SECRET_KEY is not set: logins reset whenever the app restarts.")
PROD = bool(os.environ.get("RENDER") or os.environ.get("PRODUCTION"))
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=PROD,
    MAX_CONTENT_LENGTH=45 * 1024 * 1024,
    PERMANENT_SESSION_LIFETIME=timedelta(days=240),
)

# A text-verified guest stays signed in on that browser until after the wedding (RSVP and registry alike).
SIGNIN_UNTIL = datetime(2027, 7, 31, tzinfo=timezone.utc).timestamp()


def _signin_until():
    session.permanent = True
    return max(SIGNIN_UNTIL, time.time() + 3600)
app.teardown_appcontext(db.close)

TZ = ZoneInfo("America/New_York")
REG_LOCK = __import__("threading").Lock()
SITE = {
    "one": "Christopher", "two": "Victoria",
    "date_text": "Friday, June 11, 2027", "date_iso": "2027-06-11T17:30:00",
    "place": "Pomme · Radnor, Pennsylvania",
    "public_url": os.environ.get("PUBLIC_URL", "").rstrip("/"),
}

ADMINS = []
for n in range(1, 4):
    email = os.environ.get(f"ADMIN_{n}_EMAIL", "").strip().lower()
    pw = os.environ.get(f"ADMIN_{n}_PASSWORD", "")
    if email and pw:
        ADMINS.append({"name": os.environ.get(f"ADMIN_{n}_NAME", email.split("@")[0]).strip(),
                       "email": email, "password": pw})

DB_FILE = None
if r2.ENABLED and not db.IS_PG:
    DB_FILE = os.environ.setdefault("SQLITE_PATH", os.path.join(tempfile.gettempdir(), "wedding.db"))
    r2.download(DB_FILE)
db.init()

with open(os.path.join(os.path.dirname(__file__), "static", "menu.json"), encoding="utf-8") as fh:
    MENU = json.load(fh)

DEFAULT_MEALS = [
    {"id": "short-rib", "name": "Glazed short rib", "tags": ["Gluten free", "Dairy free"],
     "desc": "Braising vegetable purée, roasted baby carrots, pomegranate gremolata"},
    {"id": "chicken", "name": "Brick roasted chicken breast", "tags": ["Gluten free"],
     "desc": "Whipped potato mousseline, summer squash, morel jus"},
    {"id": "black-bean-croquette", "name": "Black bean croquette", "silent": True, "tags": ["Vegan", "Gluten free"],
     "desc": "Sweet potato hash, avocado mousse, pepita salsa macha"},
]

EMAIL_RE = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*@([A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,24}")


def _email_ok(e):
    """name@provider.com: an @, a provider name and a real-looking ending (.com, .net, .co.uk ...)."""
    return bool(EMAIL_RE.fullmatch((e or "").strip()))

def _unseed_album():
    """Engagement photos live on the details page, not in the downloadable album: remove any copies added earlier."""
    names = ["01-ring.jpg", "02-coca-cola.jpg", "03-sunlit-hug.jpg", "04-piggyback.jpg", "05-prize-wall.jpg"]
    for p in db.query("SELECT * FROM photos WHERE filename IN (%s)" % ",".join("?" * len(names)), tuple(names)):
        try:
            ph.delete(p["token"], ph.ext_for(p["mime"]))
        except Exception:
            log.exception("removing photo %s", p["id"])
        db.execute("DELETE FROM photos WHERE id = ?", (p["id"],))
        log.info("removed %s from the album", p["filename"])


with app.app_context():
    for _g in db.query("SELECT id, first_name, last_name FROM guests WHERE invitation_id IS NULL"):
        _iid = db.execute("INSERT INTO invitations (label, created_at) VALUES (?, ?) RETURNING id",
                          (f"{_g['first_name']} {_g['last_name']}".strip(), db.now_iso()))
        db.execute("UPDATE guests SET invitation_id = ? WHERE id = ?", (_iid, _g["id"]))
    _unseed_album()
    if not db.get_setting("meals", ""):
        db.set_setting("meals", json.dumps(DEFAULT_MEALS))
    db.close()
if DB_FILE:
    r2.upload(DB_FILE)


# ------------------------------------------------------------------ helpers

DEFAULT_HELP = "Trouble getting a code, or no cell phone? Call or text Chris or Tori and we'll RSVP for you."


ASSET_V = (os.environ.get("RENDER_GIT_COMMIT") or str(int(time.time())))[:8]


@app.url_defaults
def static_version(endpoint, values):
    """Add ?v=<deploy> to every static file URL so browsers fetch fresh styles after each update."""
    if endpoint == "static" and "v" not in values:
        values["v"] = ASSET_V


@app.context_processor
def inject():
    return {"site": SITE, "csrf_token": csrf_token, "admin": session.get("admin") if _admin_ok() else None,
            "help_text": db.get_setting("help_text", DEFAULT_HELP),
            "draft": os.environ.get("DRAFT_BADGE", "0") == "1"}


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


@app.before_request
def check_csrf():
    if request.method == "POST":
        sent = request.form.get("csrf") or request.headers.get("X-CSRF", "")
        if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
            abort(400, "Your session expired. Please go back, refresh the page and try again.")


RISKY = {"admin_list_delete", "admin_guest_delete", "admin_party_remove", "admin_upload", "admin_import", "admin_list_save"}


@app.before_request
def backup_before_risky():
    """Take an extra cloud backup right before anything that deletes or replaces guest data."""
    if DB_FILE and request.method == "POST" and session.get("admin") and (
            request.endpoint in RISKY or request.form.get("action") == "delete"):
        r2.snapshot(DB_FILE, request.endpoint or "change")


@app.after_request
def backup_changes(resp):
    """After any request that changed guest data, save the database to Cloudflare R2."""
    if DB_FILE and g_flag("dirty"):
        r2.upload(DB_FILE)
    return resp


def g_flag(name):
    from flask import g
    return bool(g.get(name))


@app.get("/favicon.ico")
def favicon():
    return send_from_directory(app.static_folder, "favicon-32.png", mimetype="image/png")


@app.get("/healthz")
def healthz():
    return "ok"


@app.after_request
def headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.path.startswith(("/admin", "/rsvp", "/verify")):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers.setdefault("X-Frame-Options", "DENY")
    return resp


def client_ip():
    return (request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote_addr or "?")


def meals():
    try:
        return json.loads(db.get_setting("meals", "[]"))
    except ValueError:
        return []


def guest_meals(current="", vegan=False):
    """Dishes guests can choose. Silent options stay hidden unless already assigned, or the guest is marked vegan."""
    return [m for m in meals() if not m.get("silent") or m["id"] == current or (vegan and "Vegan" in m.get("tags", []))]


def meal_name(mid):
    return next((m["name"] for m in meals() if m["id"] == mid), mid or "")


def deadline():
    return db.get_setting("rsvp_deadline", "2027-05-01")


def deadline_text():
    try:
        return datetime.strptime(deadline(), "%Y-%m-%d").strftime("%B %-d, %Y")
    except ValueError:
        return ""


def rsvp_open():
    try:
        return datetime.now(TZ).date() <= date.fromisoformat(deadline())
    except ValueError:
        return True


def guest_by_id(gid):
    return db.query("SELECT * FROM guests WHERE id = ?", (gid,), one=True)


def full_name(g):
    return f"{g['first_name']} {g['last_name']}".strip()


def household(g):
    if not g.get("invitation_id"):
        return []
    return db.query("SELECT * FROM guests WHERE invitation_id = ? AND id <> ? ORDER BY id",
                    (g["invitation_id"], g["id"]))


def stats():
    rows = db.query("SELECT status, meal FROM guests")
    s = {"invited": len(rows), "yes": 0, "no": 0, "pending": 0, "meals": {}}
    for r in rows:
        s[r["status"]] = s.get(r["status"], 0) + 1
        if r["status"] == "yes":
            k = meal_name(r["meal"]) or "Not chosen yet"
            s["meals"][k] = s["meals"].get(k, 0) + 1
    s["responded"] = s["yes"] + s["no"]
    s["rate"] = round(100 * s["responded"] / s["invited"]) if s["invited"] else 0
    return s


def abs_url(path):
    return (SITE["public_url"] or request.host_url.rstrip("/")) + path


# ------------------------------------------------------------------ email content

HOTEL_URL = "https://www.reseze.net/servlet/SendPage?hotelid=1823&skipfirstpage=true&page=67656"


def inv_by_id(iid):
    return db.query("SELECT * FROM invitations WHERE id = ?", (iid,), one=True)


def inv_people(iid):
    return db.query("SELECT * FROM guests WHERE invitation_id = ? ORDER BY id", (iid,))


def first_names(people):
    names = [p["first_name"] for p in people]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " & " + names[-1]


def _people_lines(people):
    lines = []
    for p in people:
        if p["status"] == "yes":
            dish = meal_name(p["meal"])
            lines.append(f"{full_name(p)}: attending" + (f" · {dish}" if dish else ""))
            vm = _vegan_meal(p)
            if vm:
                lines.append(f"   Vegan entrée: {vm['name']}" + (f" — {vm['desc']}" if vm.get("desc") else "")
                             + (f" ({', '.join(vm.get('tags', []))})" if vm.get("tags") else ""))
        elif p["status"] == "no":
            lines.append(f"{full_name(p)}: not attending")
    return lines


def _html(title, lines, footer=""):
    items = "".join(f"<tr><td style='padding:4px 0;color:#2b4535'>{escape(l)}</td></tr>" for l in lines)
    return f"""<div style="background:#f8f4ea;padding:32px 12px;font-family:Georgia,serif">
<div style="max-width:520px;margin:0 auto;background:#fffdf8;border:1px solid #e3dccb;border-radius:8px;padding:32px">
<p style="text-align:center;color:#b08a46;font-size:15px;margin:0 0 6px">Christopher &amp; Victoria</p>
<h1 style="text-align:center;color:#1f3829;font-weight:400;font-size:26px;margin:0 0 20px">{escape(title)}</h1>
<table style="width:100%;font-size:16px">{items}</table>
<p style="color:#5a6b5f;font-size:14px;margin-top:22px">{footer}</p></div></div>"""


def _vegan_meal(p):
    """The dish record if this person picked a vegan (silent) entrée, else None."""
    m = next((m for m in meals() if m["id"] == p.get("meal")), None)
    return m if m and (m.get("silent") or "Vegan" in m.get("tags", [])) else None


def _guest_html(coming, people, note="", updated=False):
    """Guest confirmation email in the site's emerald & gold theme."""
    E, G, INK, SOFT, CREAM = "#1f3a2e", "#b08a46", "#2c3a2f", "#6c6a5a", "#fffdf7"
    serif = "Georgia,'Times New Roman',serif"
    bodoni = "'Bodoni Moda','Bodoni 72',Didot,'Didot LT STD',Georgia,serif"
    sans = "'Helvetica Neue',Helvetica,Arial,sans-serif"
    title = "We\u2019re Excited" if coming else "You Will Be Missed"
    sub = "to celebrate with you!" if coming else "Thank you for letting us know!"
    head = abs_url(f"/static/photos/email-head-{'excited' if coming else 'no'}.png")
    rows = ""
    for p in people:
        if p["status"] not in ("yes", "no"):
            continue
        right = (escape(meal_name(p["meal"])) or "Attending") if p["status"] == "yes" else "Not attending"
        vm = _vegan_meal(p) if p["status"] == "yes" else None
        line = "border-bottom:1px solid #efe5cf;" if not vm else ""
        rows += (f'<tr><td style="padding:10px 12px 10px 0;{line}font:17px/1.3 {serif};color:{INK};white-space:nowrap">{escape(full_name(p))}</td>'
                 f'<td align="right" style="padding:10px 0;{line}font:italic 16px/1.3 {serif};color:{SOFT}">{right}</td></tr>')
        if vm:
            what = str(escape(vm.get("desc", "")))
            tags = " &middot; ".join(str(escape(t)) for t in vm.get("tags", []))
            rows += (f'<tr><td colspan="2" style="padding:0 0 12px;border-bottom:1px solid #efe5cf">'
                     f'<div style="background:#eef5ec;border:1px solid #cfe1cb;border-radius:8px;padding:10px 12px;font:14px/1.5 {serif};color:#2e4a35">'
                     f'&#127793; <b>Your vegan entr&eacute;e:</b> {str(escape(vm["name"]))}{(" &mdash; " + what) if what else ""}'
                     f'{("<br><span style=\"font:600 10.5px/1.6 " + sans + ";letter-spacing:.14em;text-transform:uppercase;color:#5d8a5a\">" + tags + "</span>") if tags else ""}'
                     f'</div></td></tr>')
    venue = ""
    if coming:
        venue = f"""
<tr><td align="center" style="padding:6px 32px 0">
  <div style="font:400 30px/1 {bodoni};letter-spacing:.5em;margin-right:-.5em;color:{E}">POMME</div>
  <div style="margin-top:10px;font:600 11px/1 {sans};letter-spacing:.34em;margin-right:-.34em;color:{G}">RADNOR</div>
  <div style="margin-top:20px;font:18px/1.4 {serif};color:{INK}">{escape(SITE["date_text"])}</div>
  <div style="margin-top:4px;font:15px/1.5 {serif};color:{SOFT}">Guests arrive 5:00 pm &middot; Ceremony 5:30 pm</div>
  <div style="margin-top:8px;font:15px/1.5 {serif}"><a href="{abs_url('/map')}" style="color:{E};text-decoration:underline;text-decoration-color:#d9b46a;text-underline-offset:3px">175 King of Prussia Rd, Radnor, PA 19087</a></div>
  <div style="margin-top:18px;font:600 10.5px/1 {sans};letter-spacing:.26em;color:{G}">SAVE THE DATE</div>
  <table role="presentation" cellpadding="0" cellspacing="0" align="center" style="margin:10px auto 0"><tr>
    <td style="padding:0 3px"><a href="{escape(GCAL_URL)}" style="display:inline-block;border:1px solid {G};color:{E};text-decoration:none;font:600 11.5px/1 {sans};letter-spacing:.02em;padding:10px 11px;border-radius:999px;white-space:nowrap">&#128197; Google Calendar</a></td>
    <td style="padding:0 3px"><a href="{abs_url('/wedding.ics')}" style="display:inline-block;border:1px solid {G};color:{E};text-decoration:none;font:600 11.5px/1 {sans};letter-spacing:.02em;padding:10px 11px;border-radius:999px;white-space:nowrap">&#128467; Apple / Outlook</a></td>
  </tr></table>
</td></tr>"""
    hotel = ""
    if coming:
        hotel = f"""
<tr><td align="center" style="padding:26px 32px 0">
  <a href="{escape(HOTEL_URL)}" style="display:inline-block;background:{E};color:{CREAM};text-decoration:none;font:600 12px/1 {sans};letter-spacing:.18em;padding:15px 26px;border-radius:999px">BOOK THE RADNOR HOTEL</a>
  <div style="margin-top:10px;font:italic 14px/1.5 {serif};color:{SOFT}">We have a room block there, and a shuttle runs back to The Radnor Hotel after the reception.</div>
</td></tr>"""
    note_row = f'<tr><td style="padding:8px 0 0;font:italic 14px/1.5 {serif};color:{SOFT}" colspan="2">{escape(note)}</td></tr>' if note else ""
    photo = abs_url("/static/photos/email-couple.jpg")
    rsvp = abs_url("/rsvp")
    iid = next((p.get("invitation_id") for p in people if p.get("invitation_id")), None) if people and hasattr(people[0], "get") else None
    change = abs_url(f"/invitation/{iid}") if iid else rsvp  # straight to their invitation; they confirm with a texted code
    return f"""<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light only"><meta name="supported-color-schemes" content="light"></head>
<body style="margin:0;padding:0;background:#f4efe3">
<div style="display:none;max-height:0;overflow:hidden;opacity:0">{escape(title)} {escape(sub)} Your RSVP for June 11, 2027 at Pomme.</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4efe3"><tr><td align="center" style="padding:28px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px;background:{CREAM};border:1px solid #e2d4b7;border-radius:16px;overflow:hidden">
{('<tr><td align="center" style="padding:18px 24px 0"><div style="display:inline-block;background:#fbf1dc;border:1px solid #e6cf9c;border-radius:999px;padding:8px 16px;font:600 11px/1.3 ' + sans + ';letter-spacing:.14em;color:#8a6a1f">UPDATED RSVP &middot; THIS REPLACES YOUR EARLIER REPLY</div></td></tr>') if updated else ''}
<tr><td align="center" style="padding:22px 16px 0;line-height:0"><img src="{head}" width="488" alt="{escape(title)}" style="display:block;width:100%;max-width:488px;height:auto;border:0;margin:0 auto;font:italic 30px Georgia,serif;color:{E}"></td></tr>
<tr><td align="center" style="padding:0 28px 24px;font:italic 22px/1.4 {serif};color:{G};letter-spacing:.02em">{escape(sub)}</td></tr>
<tr><td style="padding:0;line-height:0"><img src="{photo}" width="520" alt="Chris and Tori" style="display:block;width:100%;max-width:520px;height:auto;border:0"></td></tr>
<tr><td align="center" style="padding:6px 32px 0">
  <div style="margin:22px auto 0;font:14px/1 {serif};color:#d9b46a;letter-spacing:.5em">&#10022;</div>
</td></tr>{venue}
<tr><td style="padding:28px 32px 0">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fbf6ea;border:1px solid #ebdcb9;border-radius:12px"><tr><td style="padding:16px 20px 8px">
    <div style="font:600 10.5px/1 {sans};letter-spacing:.28em;color:{G};padding-bottom:4px">YOUR RSVP</div>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0">{rows}{note_row}</table>
  </td></tr></table>
</td></tr>{hotel}
<tr><td align="center" style="padding:26px 32px 30px;font:14px/1.6 {serif};color:{SOFT}">
  <table role="presentation" cellpadding="0" cellspacing="0" align="center"><tr>
    <td align="center" style="padding:0 5px 8px"><a href="{change}" style="display:inline-block;border:1.5px solid {E};color:{E};text-decoration:none;font:600 12px/1 {sans};letter-spacing:.12em;padding:13px 0;width:220px;text-align:center;border-radius:999px;white-space:nowrap">CHANGE YOUR RSVP</a></td></tr>
  </table>
  <div style="margin-top:9px;font:12px/1.5 {sans};color:{SOFT};letter-spacing:.02em">Changes accepted until {escape(deadline_text())}</div>
</td></tr>
<tr><td align="center" style="background:#f6efdf;border-top:1px solid #e9dcbc;padding:16px 24px;font:12px/1.5 {sans};letter-spacing:.06em;color:{SOFT}">
  <a href="{abs_url('/')}" style="color:{G};text-decoration:none">happilyeverbolinger.com</a>
</td></tr>
</table></td></tr></table></body></html>"""


# "add to calendar": Friday June 11 2027, 5:00 pm arrival to 11:00 pm, Pomme (Eastern time)
CAL_TITLE = "Chris & Tori's Wedding"
CAL_WHERE = "Pomme, 175 King of Prussia Rd, Radnor, PA 19087"
CAL_NOTE = "Guests arrive 5:00 pm · Ceremony 5:30 pm · Reception 7:00-11:00 pm. Details: https://happilyeverbolinger.com"
GCAL_URL = ("https://calendar.google.com/calendar/render?action=TEMPLATE&text=" + urllib.parse.quote(CAL_TITLE)
            + "&dates=20270611T170000/20270611T230000&ctz=America/New_York&location=" + urllib.parse.quote(CAL_WHERE) + "&details=" + urllib.parse.quote(CAL_NOTE))


@app.get("/wedding.ics")
def wedding_ics():
    esc_ics = lambda t: t.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;")
    ics = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//happilyeverbolinger.com//Wedding//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
        "BEGIN:VTIMEZONE", "TZID:America/New_York",
        "BEGIN:DAYLIGHT", "TZOFFSETFROM:-0500", "TZOFFSETTO:-0400", "TZNAME:EDT", "DTSTART:19700308T020000", "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU", "END:DAYLIGHT",
        "BEGIN:STANDARD", "TZOFFSETFROM:-0400", "TZOFFSETTO:-0500", "TZNAME:EST", "DTSTART:19701101T020000", "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU", "END:STANDARD",
        "END:VTIMEZONE",
        "BEGIN:VEVENT", "UID:bolinger-perko-wedding-20270611@happilyeverbolinger.com", "DTSTAMP:20261207T000000Z",
        "DTSTART;TZID=America/New_York:20270611T170000", "DTEND;TZID=America/New_York:20270611T230000",
        "SUMMARY:" + esc_ics(CAL_TITLE), "LOCATION:" + esc_ics(CAL_WHERE), "DESCRIPTION:" + esc_ics(CAL_NOTE),
        "URL:https://happilyeverbolinger.com",
        "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:" + esc_ics(CAL_TITLE) + " is tomorrow", "TRIGGER:-P1D", "END:VALARM",
        "END:VEVENT", "END:VCALENDAR", ""])
    return Response(ics, mimetype="text/calendar", headers={"Content-Disposition": "inline; filename=Chris-and-Tori-Wedding.ics"})


def invitation_email(inv, people, updated=False):
    """(subject, text, html) for the guest's RSVP confirmation. updated=True: a change to an RSVP they'd already sent."""
    coming = any(p["status"] == "yes" for p in people)
    title = "We're excited to celebrate with you!" if coming else "You will be missed. Thank you for letting us know!"
    lines = ([SITE["date_text"], "Pomme, 175 King of Prussia Rd, Radnor, PA", "5:00 pm guest arrival · 5:30 pm ceremony", ""]
             if coming else [""]) + ["Your RSVP:"] + _people_lines(people)
    note = inv.get("dietary_note", "") or ""
    if note:
        lines.append(note)
    if coming:
        lines += ["", f"Add it to Google Calendar: {GCAL_URL}", f"Add it to Apple or Outlook Calendar: {abs_url('/wedding.ics')}",
                  "", f"Room block at The Radnor Hotel: {HOTEL_URL}"]
    iid = inv.get("id") or next((p.get("invitation_id") for p in people if hasattr(p, "get") and p.get("invitation_id")), None)
    change = f"Change your RSVP: {abs_url(f'/invitation/{iid}') if iid else abs_url('/rsvp')} (changes accepted until {deadline_text()})."
    lead = "UPDATED RSVP: this replaces your earlier reply.\n\n" if updated else ""
    return (("Your updated RSVP" if updated else "Your RSVP") + " for Christopher & Victoria's wedding",
            lead + title + "\n\n" + "\n".join(lines) + "\n\n" + change, _guest_html(coming, people, note, updated))


def email_invitation(inv, people, updated=False):
    if inv.get("email"):
        sv.send_email(inv["email"], *invitation_email(inv, people, updated))


def notify(inv, kind, headline, body_lines, actor):
    """A permanent entry in the dashboard's notification log."""
    db.execute("INSERT INTO notifications (invitation_id, label, kind, headline, body, actor, at) VALUES (?,?,?,?,?,?,?)",
               (inv.get("id"), inv.get("label", ""), kind, headline, json.dumps(body_lines), actor, db.now_iso()))


def email_admins_inv(inv, people, actor, before=None):
    """before: {guest id: (status, meal)} from before this reply. Any earlier answer makes this an UPDATED RSVP."""
    before = before or {}
    updated = any(st in ("yes", "no") for st, _ in before.values())
    yes = sum(p["status"] == "yes" for p in people)
    no = sum(p["status"] == "no" for p in people)
    head = ("Updated RSVP · " if updated else "New RSVP · ") + ((f"{yes} attending" + (f", {no} not attending" if no else "")) if yes else "Can't make it")
    changes = []
    if updated:
        lbl = lambda st, ml: ("Attending" + (f" ({meal_name(ml)})" if ml and meal_name(ml) else "")) if st == "yes" else "Not attending" if st == "no" else "No reply"
        for p in people:
            if p["id"] in before:
                o = lbl(*before[p["id"]]); n_ = lbl(p["status"], p["meal"])
                if o != n_:
                    changes.append(f"{full_name(p)}: {o} → {n_}")
        if not changes:
            changes.append("No changes to attendance or entrées")
    body = (["Changed: " + c for c in changes] if updated else []) + _people_lines(people)
    if people and people[0].get("dietary"):
        body.append("Dietary needs: " + people[0]["dietary"])
    if inv.get("note"):
        body.append("Note: " + inv["note"])
    try:
        notify(inv, "rsvp" if yes else "decline", head, body, actor)
    except Exception as e:
        log.warning("notification failed: %s", e)
    s = stats()
    subject = f"{'UPDATED' if updated else 'NEW'} RSVP: {inv['label']} ({sum(p['status'] == 'yes' for p in people)} attending)"
    lines = (["This is a CHANGE to an RSVP they had already sent.", "What changed:"] + ["  " + c for c in changes] + ["", "Their RSVP now:"]
             if updated else ["This is a NEW RSVP."]) + _people_lines(people)
    if people and people[0].get("dietary"):
        lines.append("Dietary needs: " + people[0]["dietary"])
    lines += [f"Contact: {sv.pretty_phone(inv.get('phone', ''))} · {inv.get('email', '')}", f"Submitted by: {actor}", "",
              f"Totals: {s['yes']} attending · {s['no']} declined · {s['pending']} waiting ({s['rate']}% responded)"]
    link = abs_url("/admin")
    for a in ADMINS:
        sv.send_email(a["email"], subject, "\n".join(lines) + f"\n\nDashboard: {link}",
                      _html(subject, lines, f'<a href="{link}">Open the dashboard</a>'))


def email_admins(g, actor, before=None):
    """Admin-entered RSVP for a single guest."""
    inv = inv_by_id(g["invitation_id"]) if g.get("invitation_id") else {"label": full_name(g)}
    email_admins_inv(dict(inv), [g], actor, before)


def email_guest(g, updated=False):
    inv = inv_by_id(g["invitation_id"]) if g.get("invitation_id") else None
    if inv and (inv.get("email") or g.get("email")):
        inv = dict(inv)
        inv["email"] = inv.get("email") or g.get("email")
        email_invitation(inv, inv_people(inv["id"]), updated)


# ------------------------------------------------------------------ guest pages

@app.get("/rsvp")
def landing():
    return render_template("landing.html", open=rsvp_open(), deadline=deadline_text())


@app.get("/")
def details():
    resp = send_from_directory(app.static_folder, "details.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/details")
def details_old():
    return redirect("/", 301)


@app.get("/api/search")
def api_search():
    q = sv.fold(request.args.get("q", ""))
    if not q or sum(len(t) for t in q) < 3:
        return jsonify(results=[])
    if not sv.allow(f"search:{client_ip()}", 90, 60):
        return jsonify(results=[], error="Too many searches. Please wait a minute and try again."), 429
    guests = db.query("SELECT g.id, g.first_name, g.last_name, g.status, g.invitation_id, i.label FROM guests g "
                      "LEFT JOIN invitations i ON i.id = g.invitation_id ORDER BY g.last_name, g.first_name")
    seen, out, replied = set(), [], False
    for g in guests:
        if g["invitation_id"] and g["invitation_id"] not in seen and sv.name_matches(q, g):
            seen.add(g["invitation_id"])
            group = [x for x in guests if x["invitation_id"] == g["invitation_id"]]
            if request.args.get("all") != "1" and all(x["status"] != "pending" for x in group):
                replied = True  # parties that have already RSVP'd are hidden from search
                continue
            out.append({"id": g["invitation_id"], "name": g["label"] or full_name(g),
                        "count": len(group), "responded": False})
        if len(out) >= 6:
            break
    return jsonify(results=out, replied=replied and not out)


@app.get("/verify/<int:gid>")
def old_verify(gid):
    g = guest_by_id(gid) or abort(404)
    return redirect(url_for("invitation", iid=g["invitation_id"]))


@app.get("/invitation/<int:iid>")
def invitation(iid):
    inv = inv_by_id(iid) or abort(404)
    if request.args.get("go") == "entree":  # from the email's "Change your entrée" button
        session["after_verify"] = "entree"
    people = inv_people(iid)
    return render_template("verify.html", inv=inv, people=people, names=first_names(people),
                           masked=sv.mask_phone(inv["phone"]), open=rsvp_open(), entree=request.args.get("go") == "entree")


def _phone_conflict(inv, phone):
    """One number per invitation: once an invitation is verified, only its number can sign in, and a number
    that has verified one invitation can't be used for another. Returns an error message, or None."""
    if inv and inv.get("verified_at") and inv.get("phone") and inv["phone"] != phone:
        last4 = re.sub(r"\D", "", inv["phone"])[-4:]
        return (f"This invitation is already registered to the number ending in {last4}. "
                "Please use that number, or call or text Chris at (610) 334-3512 or Tori at (484) 639-7041 for help.")
    other = db.query("SELECT id FROM invitations WHERE phone = ? AND verified_at IS NOT NULL AND verified_at != '' AND id != ?",
                     (phone, inv["id"] if inv else 0), one=True)
    if other:
        return "This number is already registered to another invitation. Each invitation needs its own number. Please call or text Chris at (610) 334-3512 or Tori at (484) 639-7041 for help."
    return None


def _code_key(iid):
    return {"id": -iid}  # verification codes are kept per invitation


@app.post("/invitation/<int:iid>/send")
def invitation_send(iid):
    inv = inv_by_id(iid) or abort(404)
    email = request.form.get("email", "").strip()
    if not _email_ok(email):
        return jsonify(ok=False, error="Please enter a valid email address, like name@gmail.com."), 400
    phone = sv.normalize_phone(request.form.get("phone", ""))  # asked every time; saved once the code is confirmed
    if not phone:
        return jsonify(ok=False, error="Please enter a valid mobile number, like (xxx) xxx-xxxx."), 400
    err = _phone_conflict(inv, phone)
    if err:
        return jsonify(ok=False, error=err), 409
    session["pending"] = {"iid": iid, "phone": phone, "email": email}
    if not (sv.allow(f"sms:inv{iid}", 5, 3600) and sv.allow(f"smsip:{client_ip()}", 15, 3600)):
        return jsonify(ok=False, error="Too many codes sent. Please wait a bit and try again."), 429
    ok, dev_code = sv.send_code(_code_key(iid), phone)
    if not ok:
        return jsonify(ok=False, error="We couldn't send a text to that number. Check it and try again."), 502
    db.log("code_sent", inv["label"], None, "guest")
    return jsonify(ok=True, masked=sv.mask_phone(phone), dev_code=dev_code)


@app.post("/invitation/<int:iid>/check")
def invitation_check(iid):
    inv = inv_by_id(iid) or abort(404)
    if not sv.allow(f"check:inv{iid}", 10, 900):
        return jsonify(ok=False, error="Too many tries. Please request a new code in a few minutes."), 429
    pending = session.get("pending") or {}
    if pending.get("iid") != iid:
        return jsonify(ok=False, error="Please request a code first."), 400
    if not sv.check_code(_code_key(iid), request.form.get("code", ""), pending["phone"]):
        return jsonify(ok=False, error="That code didn't match. Check the text and try again."), 400
    db.execute("UPDATE invitations SET phone = ?, email = ?, verified_at = ? WHERE id = ?",
               (pending["phone"], pending["email"], db.now_iso(), iid))
    db.execute("UPDATE guests SET verified_at = ? WHERE invitation_id = ?", (db.now_iso(), iid))
    if inv["phone"] != pending["phone"]:
        db.log("phone_added", f"{inv['label']} · {sv.pretty_phone(pending['phone'])}"
               + (f" (was {sv.pretty_phone(inv['phone'])})" if inv["phone"] else ""), None, "guest")
    db.log("verified", inv["label"], None, "guest")
    session.pop("pending", None)
    session["inv_id"] = iid
    session["inv_until"] = _signin_until()
    nxt = session.pop("after_verify", "")
    if nxt == "entree":
        return jsonify(ok=True, next=url_for("rsvp") + "#whoComing")
    return jsonify(ok=True, next=nxt if nxt.startswith("/registry") else url_for("rsvp"))


def verified_inv():
    iid = session.get("inv_id")
    if not iid or session.get("inv_until", 0) < time.time():
        return None
    return inv_by_id(iid)


@app.route("/map")
def venue_map():
    """Open Pomme in the visitor's default maps app (Apple Maps on Apple devices, Google Maps elsewhere)."""
    q = "Pomme, 175 King of Prussia Rd, Radnor, PA 19087"
    ua = request.headers.get("User-Agent", "")
    if re.search(r"iPhone|iPad|iPod|Macintosh", ua):
        return redirect("https://maps.apple.com/?q=" + urllib.parse.quote(q))
    return redirect("https://www.google.com/maps/search/?api=1&query=" + urllib.parse.quote(q))


@app.route("/rsvp/reply", methods=["GET", "POST"])
def rsvp():
    inv = verified_inv()
    if not inv:
        return redirect(url_for("landing"))
    people = inv_people(inv["id"])
    if not rsvp_open() and all(p["status"] == "pending" for p in people):
        return render_template("closed.html", names=first_names(people))
    errors, picks, need_confirm = [], {}, False
    shared = {"dietary": next((p["dietary"] for p in people if p["dietary"]), ""),
              "song": next((p["song"] for p in people if p["song"]), ""),
              "note": next((p["note"] for p in people if p["note"]), "")}
    if request.method == "POST":
        f = request.form
        shared = {"dietary": f.get("dietary", "").strip()[:500] if "dietary" in f else shared["dietary"], "song": f.get("song", "").strip()[:200],
                  "note": f.get("note", "").strip()[:1000] if "note" in f else shared["note"]}
        if not rsvp_open():
            errors.append(f"RSVPs closed on {deadline_text()}. Please contact us to make changes.")
        for p in people:
            ans = f.get(f"attend_{p['id']}", "")
            state = "yes" if ans == "1" else "no" if ans == "0" else ""
            coming = state == "yes"
            meal = f.get(f"meal_{p['id']}", "") if coming else ""
            valid = [m["id"] for m in guest_meals(p["meal"], True)]
            if not state:
                errors.append(f"Please choose whether {p['first_name']} is attending.")
            elif coming and valid and meal not in valid:
                errors.append(f"Please choose an entrée for {p['first_name']}.")
            picks[p["id"]] = (state, meal)
        if not errors:
            now = db.now_iso()
            before = {p["id"]: (p["status"], p["meal"]) for p in people}
            for i, p in enumerate(people):
                state, meal = picks[p["id"]]
                coming = state == "yes"
                db.execute("UPDATE guests SET status=?, meal=?, dietary=?, song=?, note=?, email=?, responded_at=?, "
                           "responded_by='guest', updated_at=? WHERE id=?",
                           ("yes" if coming else "no", meal, shared["dietary"] if i == 0 else "",
                            shared["song"] if i == 0 else "", shared["note"] if i == 0 else "",
                            inv["email"], now, now, p["id"]))
            db.execute("UPDATE invitations SET responded_at = ? WHERE id = ?", (now, inv["id"]))
            people = inv_people(inv["id"])
            n = sum(p["status"] == "yes" for p in people)
            db.log("rsvp", f"{'Updated RSVP' if any(st in ('yes', 'no') for st, _ in before.values()) else 'New RSVP'}: {inv['label']} · {n} of {len(people)} attending", None, "guest")
            updated = any(st in ("yes", "no") for st, _ in before.values())
            email_invitation(dict(inv), people, updated)
            email_admins_inv(dict(inv), people, "the guest", before)
            if session.get("reg_rsvp"):
                return redirect(url_for("registry_thanks"))
            return redirect(url_for("rsvp_hotel") if n else url_for("rsvp_done"))
    else:
        picks = {p["id"]: ({"yes": "yes", "no": "no"}.get(p["status"], ""), p["meal"]) for p in people}
    return render_template("rsvp.html", inv=inv, people=people, picks=picks, errors=errors, shared=shared,
                           meals_for=lambda p: guest_meals(p["meal"], True), menu=MENU, deadline=deadline_text(),
                           names=first_names(people), need_confirm=need_confirm, from_registry=bool(session.get("reg_rsvp")))


@app.route("/rsvp/hotel", methods=["GET", "POST"])
def rsvp_hotel():
    inv = verified_inv()
    if not inv:
        return redirect(url_for("landing"))
    if request.method == "POST":
        ans = {"yes": "yes", "other": "other"}.get(request.form.get("hotel"), "no")
        db.execute("UPDATE invitations SET hotel = ? WHERE id = ?", (ans, inv["id"]))
        db.log("hotel", f"{inv['label']} · " + {"yes": "Yes, staying at the hotel", "other": "Looking at other hotels"}.get(ans, "Not staying"), None, "guest")
        try:
            notify(dict(inv), "hotel", {"yes": "Booking The Radnor Hotel", "other": "Looking at other hotels"}.get(ans, "Not staying at the hotel"), [], "the guest")
        except Exception as e:
            log.warning("notification failed: %s", e)
        if ans == "yes":
            session["booked"] = True  # the booking page opened in a new tab; this tab carries on to the thank-you page
        return redirect(url_for("rsvp_done"))
    return render_template("hotel.html", inv=inv, names=first_names(inv_people(inv["id"])), hotel_url=HOTEL_URL)


@app.get("/rsvp/done")
def rsvp_done():
    inv = verified_inv()
    if not inv:
        return redirect(url_for("landing"))
    people = inv_people(inv["id"])
    for p in people:
        p["meal_name"] = meal_name(p["meal"])
    return render_template("done.html", inv=inv, people=people, names=first_names(people),
                           deadline=deadline_text(), hotel_url=HOTEL_URL)


# ------------------------------------------------------------------ admin

ADMIN_STAY = 30 * 24 * 3600  # stay signed in 30 days on a device; renews with each visit


def _admin_ok():
    return bool(session.get("admin")) and session.get("admin_until", 0) >= time.time()


def admin_required(fn):
    @wraps(fn)
    def wrap(*a, **kw):
        if not _admin_ok():
            session.pop("admin", None); session.pop("admin_until", None)
            return redirect(url_for("admin_login", next=request.path))
        session["admin_until"] = time.time() + ADMIN_STAY
        session.permanent = True
        return fn(*a, **kw)
    return wrap


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    error = ""
    if request.method == "GET":
        if _admin_ok():
            return redirect(url_for("admin_dashboard"))
        session.pop("admin", None); session.pop("admin_until", None)
    if request.method == "POST":
        if not sv.allow(f"login:{client_ip()}", 10, 900):
            error = "Too many attempts. Try again in 15 minutes."
        else:
            email = request.form.get("email", "").strip().lower()
            pw = request.form.get("password", "")
            match = next((a for a in ADMINS if a["email"] == email and hmac.compare_digest(a["password"], pw)), None)
            if match:
                session.clear()
                session["admin"] = match["name"]
                session["admin_until"] = time.time() + ADMIN_STAY
                session.permanent = True
                db.log("admin_login", "", None, match["name"])
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith("/admin") else url_for("admin_dashboard"))
            error = "That email and password don't match."
            if not ADMINS:
                error = "No admin accounts are set up yet. Add ADMIN_1_EMAIL and ADMIN_1_PASSWORD in Render."
    return render_template("admin/login.html", error=error)


@app.post("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


def _analytics():
    guests = db.query("SELECT g.*, i.label AS invitation, i.hotel FROM guests g LEFT JOIN invitations i ON i.id = g.invitation_id "
                      "ORDER BY i.label, g.id")
    for g in guests:
        g["meal_name"] = meal_name(g["meal"])
        g["phone_pretty"] = sv.pretty_phone(g["phone"])
    hotel = db.query("SELECT label, hotel FROM invitations WHERE hotel = 'yes' ORDER BY label")
    diet = [g for g in guests if g["status"] == "yes" and g["dietary"]]
    gifts = db.query("SELECT c.created_at, r.title, r.id AS item_id, g.id AS guest_id, "
                     "COALESCE(og.name, inv.label, g.first_name || ' ' || g.last_name) AS who FROM registry_claims c "
                     "JOIN registry_items r ON r.id = c.item_id LEFT JOIN guests g ON g.id = c.guest_id "
                     "LEFT JOIN invitations inv ON inv.id = c.invitation_id LEFT JOIN outside_givers og ON og.id = c.giver_id ORDER BY c.id DESC")
    if not gifts_revealed():
        for c in gifts:
            c["who"] = "Someone · name shown after the wedding"
            c["guest_id"] = None
    gift_total = (db.query("SELECT COUNT(*) AS n FROM registry_items", one=True) or {}).get("n", 0)
    hour = datetime.now(TZ).hour
    return dict(guests=guests, s=stats(), diet=diet, gifts=gifts, gift_total=gift_total, hotel=hotel,
                greeting="Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening",
                days_left=(date(2027, 6, 11) - datetime.now(TZ).date()).days,
                sms_live=sv.SMS_LIVE, email_live=sv.EMAIL_LIVE, deadline=deadline_text(), meals=meals(),
                invitations=len({g["invitation_id"] for g in guests if g["invitation_id"]}))


@app.get("/admin")
@admin_required
def admin_dashboard():
    ctx = _analytics()
    notes = _notes(db.query("SELECT * FROM notifications ORDER BY id DESC LIMIT 2000"))
    total = (db.query("SELECT COUNT(*) AS n FROM notifications", one=True) or {}).get("n", 0)
    acts = db.query(ADMIN_ACTS + " ORDER BY a.id DESC LIMIT 10")
    acts_total = (db.query("SELECT COUNT(*) AS n FROM (" + ADMIN_ACTS + ") x", one=True) or {}).get("n", 0)
    fresh = [n for n in notes if n["fresh"]]
    return render_template("admin/dashboard.html", notes=fresh, older=[n for n in notes if not n["fresh"]], total=total, acts=acts, acts_total=acts_total,
                           fresh=len(fresh), **ctx)


# Things we did on the dashboard (not guests' own actions)
ADMIN_ACTS = ("SELECT a.*, g.first_name, g.last_name FROM activity a LEFT JOIN guests g ON g.id = a.guest_id "
              "WHERE a.kind <> 'admin_login' AND a.actor <> '' AND a.actor NOT IN ('guest', 'the guest')")


@app.get("/admin/history")
@admin_required
def admin_history():
    acts = db.query(ADMIN_ACTS + " ORDER BY a.id DESC")
    return render_template("admin/history.html", acts=acts)


def _notes(rows):
    cutoff = datetime.now(timezone.utc) - timedelta(hours=12)
    # each party's first reply is their initial RSVP; any later reply is a change
    seen = set()
    for n in sorted(rows, key=lambda r: r["id"]):
        if n["kind"] in ("rsvp", "decline"):
            hl = n["headline"] or ""
            key = n["invitation_id"] or ("label", n["label"])
            n["phase"] = "updated" if hl.startswith("Updated RSVP") or (key in seen and not hl.startswith("New RSVP")) else "initial"
            seen.add(key)
            n["headline"] = hl.split(" · ", 1)[1] if hl.startswith(("New RSVP · ", "Updated RSVP · ")) else hl
        else:
            n["phase"] = ""
            if n["kind"] == "hotel" and not (n["headline"] or "").startswith("Booking"):
                n["kind"] = "hotel-no"  # said no to the hotel: kept in the log, left out of the Hotel filter
    for n in rows:
        try:
            n["lines"] = json.loads(n["body"] or "[]")
        except ValueError:
            n["lines"] = []
        try:
            n["fresh"] = datetime.fromisoformat(n["at"]) >= cutoff
        except (TypeError, ValueError):
            n["fresh"] = False
    return rows


@app.get("/admin/notifications")
@admin_required
def admin_notifications():
    notes = _notes(db.query("SELECT * FROM notifications ORDER BY id DESC"))
    return render_template("admin/notifications.html", notes=notes)


@app.get("/admin/guests")
@admin_required
def admin_home():
    guests = db.query("SELECT g.*, i.label AS invitation, i.hotel FROM guests g LEFT JOIN invitations i ON i.id = g.invitation_id "
                      "ORDER BY i.label, g.id")
    hotel = db.query("SELECT label, hotel FROM invitations WHERE hotel = 'yes' ORDER BY label")
    for g in guests:
        g["meal_name"] = meal_name(g["meal"])
        g["phone_pretty"] = sv.pretty_phone(g["phone"])
    acts = db.query("SELECT a.*, g.first_name, g.last_name FROM activity a LEFT JOIN guests g ON g.id = a.guest_id "
                    "WHERE a.kind <> 'admin_login' ORDER BY a.id DESC LIMIT 25")
    diet = [g for g in guests if g["status"] == "yes" and g["dietary"]]
    gifts = db.query("SELECT c.created_at, r.title, r.id AS item_id, g.id AS guest_id, "
                     "COALESCE(og.name, inv.label, g.first_name || ' ' || g.last_name) AS who FROM registry_claims c "
                     "JOIN registry_items r ON r.id = c.item_id LEFT JOIN guests g ON g.id = c.guest_id "
                     "LEFT JOIN invitations inv ON inv.id = c.invitation_id LEFT JOIN outside_givers og ON og.id = c.giver_id ORDER BY c.id DESC")
    if not gifts_revealed():
        for c in gifts:
            c["who"] = "Someone · name shown after the wedding"
            c["guest_id"] = None
    gift_total = (db.query("SELECT COUNT(*) AS n FROM registry_items", one=True) or {}).get("n", 0)
    hour = datetime.now(TZ).hour
    greeting = "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"
    days_left = (date(2027, 6, 11) - datetime.now(TZ).date()).days
    return render_template("admin/home.html", guests=guests, s=stats(), acts=acts, diet=diet, gifts=gifts, gift_total=gift_total,
                           greeting=greeting, days_left=days_left, hotel=hotel,
                           sms_live=sv.SMS_LIVE, email_live=sv.EMAIL_LIVE, deadline=deadline_text(),
                           meals=meals(), invitations=len({g["invitation_id"] for g in guests if g["invitation_id"]}))


def _invitation_choices():
    return db.query("SELECT i.id, i.label, COUNT(g.id) AS n FROM invitations i LEFT JOIN guests g ON g.invitation_id = i.id "
                    "GROUP BY i.id, i.label ORDER BY i.label")


@app.route("/admin/list")
@admin_required
def admin_list():
    invs = db.query("SELECT * FROM invitations ORDER BY label COLLATE NOCASE")
    people = {}
    for g in db.query("SELECT * FROM guests ORDER BY id"):
        people.setdefault(g["invitation_id"], []).append(g)
    groups = [dict(i, people=people.get(i["id"], []), phone_display=sv.pretty_phone(i["phone"]) if i.get("phone") else "")
              for i in invs]
    return render_template("admin/list.html", groups=groups, total=sum(len(v) for v in people.values()))


@app.post("/admin/list/<int:iid>")
@app.post("/admin/list/new")
@admin_required
def admin_list_save(iid=None):
    f = request.form
    who = session["admin"]
    phone_raw, email = f.get("phone", "").strip(), f.get("email", "").strip()
    phone = sv.normalize_phone(phone_raw) if phone_raw else ""
    if phone_raw and not phone:
        flash(f"\u201c{phone_raw}\u201d doesn't look like a phone number, so nothing was saved.")
        return redirect(url_for("admin_list") + (f"#i{iid}" if iid else ""))
    if email and not _email_ok(email):
        flash(f"\u201c{email}\u201d doesn't look like an email, so nothing was saved.")
        return redirect(url_for("admin_list") + (f"#i{iid}" if iid else ""))
    firsts, lasts, ids = f.getlist("first"), f.getlist("last"), f.getlist("gid")
    rows = [(i.strip(), a.strip(), b.strip()) for i, a, b in zip(ids, firsts, lasts)]
    remove = set(f.getlist("remove"))
    vegan_ids = set(f.getlist("vegan"))
    keep = [r for r in rows if r[1] and r[0] not in remove]
    if iid is None:
        if not keep:
            flash("Add at least one first name for the new invitation.")
            return redirect(url_for("admin_list") + "#new")
        label = f.get("label", "").strip() or " & ".join(r[1] for r in keep) + (f" {keep[-1][2]}" if keep[-1][2] else "")
        iid = db.execute("INSERT INTO invitations (label, phone, email, created_at) VALUES (?, ?, ?, ?) RETURNING id",
                         (label, phone, email, db.now_iso()))
        db.log("admin_add", f"Added invitation: {label}", None, who)
    else:
        inv = db.query("SELECT * FROM invitations WHERE id = ?", (iid,), one=True) or abort(404)
        label = f.get("label", "").strip() or inv["label"]
        db.execute("UPDATE invitations SET label = ?, phone = ?, email = ? WHERE id = ?", (label, phone, email, iid))
    current = {g["id"]: g for g in db.query("SELECT * FROM guests WHERE invitation_id = ?", (iid,))}
    for gid in remove:
        if gid.isdigit() and int(gid) in current:
            db.execute("DELETE FROM guests WHERE id = ?", (int(gid),))
            db.log("admin_delete", f"Removed {full_name(current[int(gid)])}", None, who)
    for gid, first, last in keep:
        if gid.isdigit() and int(gid) in current:
            g = current[int(gid)]
            vg = 1 if gid in vegan_ids else 0
            if (g["first_name"], g["last_name"], g.get("vegan") or 0) != (first, last, vg):
                db.execute("UPDATE guests SET first_name = ?, last_name = ?, vegan = ?, updated_at = ? WHERE id = ?",
                           (first, last, vg, db.now_iso(), g["id"]))
                if (g.get("vegan") or 0) != vg:
                    db.log("admin_edit", "Vegan option " + ("offered" if vg else "removed"), g["id"], who)
        elif not gid:
            new_id = db.execute("INSERT INTO guests (invitation_id, first_name, last_name, status, updated_at, created_at) "
                                "VALUES (?, ?, ?, 'pending', ?, ?) RETURNING id", (iid, first, last, db.now_iso(), db.now_iso()))
            db.log("admin_add", "Added guest", new_id, who)
    left = db.query("SELECT COUNT(*) AS n FROM guests WHERE invitation_id = ?", (iid,), one=True)["n"]
    if not left:
        db.execute("DELETE FROM invitations WHERE id = ?", (iid,))
        flash(f"Removed the invitation \u201c{label}\u201d (no one left on it).")
        return redirect(url_for("admin_list"))
    flash(f"Saved \u201c{label}\u201d.")
    return redirect(url_for("admin_list") + f"#i{iid}")


@app.post("/admin/list/<int:iid>/delete")
@admin_required
def admin_list_delete(iid):
    inv = db.query("SELECT * FROM invitations WHERE id = ?", (iid,), one=True) or abort(404)
    db.execute("DELETE FROM guests WHERE invitation_id = ?", (iid,))
    db.execute("DELETE FROM invitations WHERE id = ?", (iid,))
    db.log("admin_delete", f"Removed invitation: {inv['label']}", None, session["admin"])
    flash(f"Removed \u201c{inv['label']}\u201d and everyone on it.")
    return redirect(url_for("admin_home") if request.form.get("next") == "guests" else url_for("admin_list"))


@app.route("/admin/guest/new", methods=["GET", "POST"])
@app.route("/admin/guest/<int:gid>", methods=["GET", "POST"])
@admin_required
def admin_guest(gid=None):
    g = guest_by_id(gid) if gid else None
    if gid and not g:
        abort(404)
    form = dict(g) if g else {"first_name": "", "last_name": "", "phone": "", "email": "", "status": "pending",
                              "meal": "", "dietary": "", "song": "", "note": "", "invitation_id": None, "vegan": 0}
    errors = {}
    if request.method == "POST":
        f = request.form
        form.update({k: f.get(k, "").strip() for k in ("first_name", "last_name", "email", "status", "meal", "dietary", "song", "note")})
        form["vegan"] = 1 if f.get("vegan") == "1" else 0
        raw_phone = f.get("phone", "").strip()
        form["phone"] = sv.normalize_phone(raw_phone)
        if not form["first_name"]:
            errors["first_name"] = "First name is required."
        if raw_phone and not form["phone"]:
            errors["phone"] = "That phone number doesn't look right."
        if form["status"] not in ("pending", "yes", "no"):
            errors["status"] = "Choose a status."
        if form["email"] and not _email_ok(form["email"]):
            errors["email"] = "That email doesn't look right."
        inv_choice = f.get("invitation", "")
        new_label = f.get("new_invitation", "").strip()
        firsts, lasts = f.getlist("extra_first"), f.getlist("extra_last")
        form["extras"] = [(fi.strip(), (lasts[i] if i < len(lasts) else "").strip()) for i, fi in enumerate(firsts)][:30]
        form["second_same"] = "1" if f.get("second_same") == "1" else "0"
        auto_label = False
        if not errors:
            if inv_choice == "new" or (not inv_choice and new_label):
                auto_label = not new_label
                label = new_label or full_name(form)
                inv_id = db.execute("INSERT INTO invitations (label, created_at) VALUES (?, ?) RETURNING id", (label, db.now_iso()))
            elif inv_choice.isdigit():
                inv_id = int(inv_choice)
            else:
                auto_label = True
                inv_id = db.execute("INSERT INTO invitations (label, created_at) VALUES (?, ?) RETURNING id",
                                    (f"{form['first_name']} {form['last_name']}".strip(), db.now_iso()))
            if form["status"] != "yes":
                form["meal"] = ""
            who = session["admin"]
            status_changed = (g["status"] if g else "pending") != form["status"]
            responded_at = (g or {}).get("responded_at")
            responded_by = (g or {}).get("responded_by", "")
            if status_changed:
                responded_at = db.now_iso() if form["status"] != "pending" else None
                responded_by = f"{who} (admin)" if form["status"] != "pending" else ""
            vals = (inv_id, form["first_name"], form["last_name"], form["phone"], form["email"], form["status"],
                    form["meal"], form["dietary"], form["song"], form["note"], responded_at, responded_by, db.now_iso())
            if g:
                db.execute("UPDATE guests SET invitation_id=?, first_name=?, last_name=?, phone=?, email=?, status=?, meal=?, "
                           "dietary=?, song=?, note=?, responded_at=?, responded_by=?, updated_at=? WHERE id=?", vals + (g["id"],))
                db.execute("UPDATE guests SET vegan = ? WHERE id = ?", (form["vegan"], g["id"]))
                gid = g["id"]
                db.log("admin_edit", ("Marked " + {"yes": "attending", "no": "declined", "pending": "waiting"}[form["status"]]) if status_changed else "Details updated", gid, who)
            else:
                gid = db.execute("INSERT INTO guests (invitation_id, first_name, last_name, phone, email, status, meal, dietary, song, "
                                 "note, responded_at, responded_by, updated_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id",
                                 vals + (db.now_iso(),))
                db.execute("UPDATE guests SET vegan = ? WHERE id = ?", (form["vegan"], gid))
                db.log("admin_add", "Added guest" + (f" · {'attending' if form['status'] == 'yes' else 'declined'}" if form["status"] != "pending" else ""), gid, who)
            saved = guest_by_id(gid)
            added = []
            s_status = form["status"] if form["second_same"] == "1" else "pending"
            s_at = db.now_iso() if s_status != "pending" else None
            for sf, sl in form["extras"]:
                plus = not sf
                if plus:
                    sf, sl = "Guest", f"of {form['first_name']}"
                sid = db.execute("INSERT INTO guests (invitation_id, first_name, last_name, status, responded_at, responded_by, updated_at, created_at) "
                                 "VALUES (?,?,?,?,?,?,?,?) RETURNING id",
                                 (inv_id, sf, sl, s_status, s_at, f"{who} (admin)" if s_at else "", db.now_iso(), db.now_iso()))
                db.log("admin_add", f"to the party of {full_name(saved)}" + (" (plus-one)" if plus else ""), sid, who)
                added.append((sf, sl, plus))
            if added and auto_label:
                a_first, a_last = form["first_name"], form["last_name"]
                if len(added) == 1:
                    sf, sl, plus = added[0]
                    if plus:
                        lbl = f"{a_first} {a_last}".strip() + " & Guest"
                    elif sl and sl == a_last:
                        lbl = f"{a_first} & {sf} {sl}"
                    else:
                        lbl = f"{a_first} {a_last}".strip() + f" & {sf} {sl}".rstrip()
                else:
                    lbl = f"{a_first} {a_last}".strip() + f" & {len(added)} guests"
                    if a_last and all(sl == a_last for _, sl, p_ in added if not p_):
                        lbl = f"The {a_last} Family"
                db.execute("UPDATE invitations SET label = ? WHERE id = ?", (lbl, inv_id))
            second_name = ", ".join(f"{a} {b}".strip() for a, b, _ in added)
            if status_changed and form["status"] != "pending":
                prev = {saved["id"]: ((g["status"], g["meal"]) if g else ("pending", ""))}
                if f.get("notify_guest") == "1":
                    email_guest(saved, updated=bool(g and g["status"] in ("yes", "no")))
                email_admins(saved, f"{who} (admin)", prev)
            flash(f"Saved {full_name(saved)}" + (f" and {second_name}" if second_name else "") + ".")
            return redirect(url_for("admin_home") + f"#g{gid}")
    form["phone_display"] = sv.pretty_phone(form["phone"]) if form.get("phone") else ""
    hist = db.query("SELECT * FROM activity WHERE guest_id = ? ORDER BY id DESC LIMIT 20", (gid,)) if gid else []
    addr = db.query("SELECT * FROM invitations WHERE id = ?", (form.get("invitation_id"),), one=True) if form.get("invitation_id") else None
    return render_template("admin/guest.html", g=g, form=form, errors=errors, meals=meals(), addr=addr,
                           invitations=_invitation_choices(), hist=hist, others=household(g) if g else [])


@app.post("/admin/guest/<int:gid>/delete")
@admin_required
def admin_guest_delete(gid):
    g = guest_by_id(gid) or abort(404)
    db.execute("DELETE FROM guests WHERE id = ?", (gid,))
    db.execute("DELETE FROM invitations WHERE id NOT IN (SELECT invitation_id FROM guests WHERE invitation_id IS NOT NULL)")
    db.log("admin_delete", f"Removed {full_name(g)}", None, session["admin"])
    flash(f"Removed {full_name(g)}.")
    return redirect(url_for("admin_home"))


@app.post("/admin/invitation/<int:iid>/remove")
@admin_required
def admin_party_remove(iid):
    """Remove the chosen people from a party (everyone chosen = the whole party goes)."""
    inv = db.query("SELECT * FROM invitations WHERE id = ?", (iid,), one=True) or abort(404)
    members = db.query("SELECT * FROM guests WHERE invitation_id = ?", (iid,))
    want = {int(x) for x in request.form.getlist("gid") if x.isdigit()}
    gone = [m for m in members if m["id"] in want]
    if not gone:
        flash("Pick at least one person to remove.")
        return redirect(request.referrer or url_for("admin_home"))
    for m in gone:
        db.execute("DELETE FROM guests WHERE id = ?", (m["id"],))
    names = ", ".join(full_name(m) for m in gone)
    if len(gone) == len(members):
        db.execute("DELETE FROM invitations WHERE id = ?", (iid,))
        db.log("admin_delete", f"Removed party: {inv['label']} ({names})", None, session["admin"])
        flash(f"Removed \u201c{inv['label']}\u201d and everyone on it.")
        return redirect(url_for("admin_home"))
    db.log("admin_delete", f"Removed {names} from {inv['label']}", None, session["admin"])
    flash(f"Removed {names}. The rest of the party is still on the list.")
    left = [m for m in members if m["id"] not in want]
    back = request.form.get("back", "")
    stay = back.isdigit() and any(m["id"] == int(back) for m in left)
    return redirect(url_for("admin_guest", gid=int(back)) if stay else url_for("admin_guest", gid=left[0]["id"]))


def _name_key(first, last):
    return " ".join(sv.fold(f"{first} {last}"))


# The couple themselves are never imported as guests.
COUPLE = {"christopher bolinger", "chris bolinger", "victoria perko", "tori perko"}


@app.route("/admin/upload", methods=["GET", "POST"])
@admin_required
def admin_upload():
    error = ""
    if request.method == "POST":
        f = request.files.get("file")
        pasted = request.form.get("pasted", "").strip()
        invs = []
        try:
            if pasted:
                invs = sv.parse_invitations(sv.read_rows("pasted.txt", pasted))
            elif not f or not f.filename:
                error = "Choose a file or paste your list first."
            elif not f.filename.lower().endswith((".csv", ".xlsx", ".xlsm", ".txt", ".tsv")):
                error = "Upload a .csv, .xlsx or .txt file."
            else:
                invs = sv.parse_invitations(sv.read_rows(f.filename, f.read()))
        except Exception as e:
            log.warning("upload parse failed: %s", e)
            error = "We couldn't read that list. Try pasting it straight from your spreadsheet."
        if invs:
            existing = {}
            for g in db.query("SELECT id, first_name, last_name, phone, email FROM guests"):
                existing.setdefault(_name_key(g["first_name"], g["last_name"]), []).append(g)
            seen = set()
            for inv in invs:
                place = " ".join(sv.fold(f"{inv.get('address', '')} {inv.get('zip', '')}"))
                for p in inv["guests"]:
                    key = _name_key(p["first_name"], p["last_name"])
                    p["action"] = "add"
                    if key in COUPLE:
                        p["action"] = "couple"
                    elif (key, place) in seen:  # same person listed twice at the same address
                        p["action"] = "repeat"
                    elif key in existing:
                        matches = existing[key]
                        if len(matches) > 1:
                            p["action"] = "ambiguous"
                        else:
                            g = matches[0]
                            news = (p["phone"] and p["phone"] != g["phone"]) or (p["email"] and p["email"].lower() != (g["email"] or "").lower())
                            p["action"] = "update" if news else "skip"
                            p["guest_id"] = g["id"]
                    seen.add((key, place))
            imp = db.execute("INSERT INTO imports (payload, created_by, created_at) VALUES (?, ?, ?) RETURNING id",
                             (json.dumps(invs), session["admin"], db.now_iso()), sync=False)
            return redirect(url_for("admin_import", iid=imp))
        if not error:
            error = "We didn't find any guests. Make sure the first row has column headings like Recipient or First Name."
    return render_template("admin/upload.html", error=error)


@app.route("/admin/import/<int:iid>", methods=["GET", "POST"])
@admin_required
def admin_import(iid):
    row = db.query("SELECT * FROM imports WHERE id = ?", (iid,), one=True) or abort(404)
    invs = json.loads(row["payload"])
    if request.method == "POST":
        added = updated = skipped = 0
        for inv in invs:
            new_people = [p for p in inv["guests"] if p["action"] == "add"]
            for p in inv["guests"]:
                if p["action"] == "update":
                    db.execute("UPDATE guests SET phone = CASE WHEN ? <> '' THEN ? ELSE phone END, "
                               "email = CASE WHEN ? <> '' THEN ? ELSE email END, updated_at = ? WHERE id = ?",
                               (p["phone"], p["phone"], p["email"], p["email"], db.now_iso(), p["guest_id"]))
                    updated += 1
                elif p["action"] != "add":
                    skipped += 1
            if not new_people:
                continue
            inv_id = db.execute("INSERT INTO invitations (label, address, city, state, zip, created_at) VALUES (?,?,?,?,?,?) RETURNING id",
                                (inv["label"], inv.get("address", ""), inv.get("city", ""), inv.get("state", ""),
                                 inv.get("zip", ""), db.now_iso()))
            for p in new_people:
                db.execute("INSERT INTO guests (invitation_id, first_name, last_name, phone, email, created_at, updated_at) "
                           "VALUES (?,?,?,?,?,?,?)", (inv_id, p["first_name"], p["last_name"], p["phone"], p["email"],
                                                      db.now_iso(), db.now_iso()))
                added += 1
        db.execute("DELETE FROM imports WHERE id = ?", (iid,), sync=False)
        summary = f"Imported {added} guests" + (f", updated {updated}" if updated else "") + (f", skipped {skipped} already on the list" if skipped else "")
        db.log("import", summary, None, session["admin"])
        flash(summary + ".")
        return redirect(url_for("admin_home"))
    counts = {k: sum(1 for i in invs for p in i["guests"] if p["action"] == k) for k in ("add", "update", "skip", "repeat", "couple", "ambiguous")}
    warns = sum(1 for i in invs for p in i["guests"] if p["warnings"])
    return render_template("admin/import.html", invs=invs, n=sum(len(i["guests"]) for i in invs), c=counts, warns=warns, iid=iid)


@app.get("/admin/template.csv")
@admin_required
def admin_template():
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Invitation", "Guest 1 First Name", "Guest 1 Last Name", "Guest 1 Phone", "Guest 1 Email",
                "Guest 2 First Name", "Guest 2 Last Name", "Guest 2 Phone", "Guest 2 Email"])
    w.writerow(["The Smiths", "John", "Smith", "610-555-0101", "", "Jane", "Smith", "610-555-0102", ""])
    w.writerow(["Alex Rivera", "Alex", "Rivera", "484-555-0199", "", "", "", "", ""])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=invitation-list-template.csv"})


@app.get("/admin/export.csv")
@admin_required
def admin_export():
    rows = db.query("SELECT g.*, i.label AS invitation, i.address, i.city, i.state, i.zip, i.phone AS inv_phone, "
                    "i.email AS inv_email, i.hotel FROM guests g "
                    "LEFT JOIN invitations i ON i.id = g.invitation_id ORDER BY i.label, g.id")
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Invitation", "First name", "Last name", "Phone", "Email", "Status", "Meal", "Dietary needs",
                "Song request", "Note", "Responded at", "Responded by", "Verified by text at",
                "Address", "City", "State", "Zip", "Invitation phone", "Invitation email", "Staying at hotel"])
    label = {"yes": "Attending", "no": "Declined", "pending": "Waiting"}
    for r in rows:
        w.writerow([sv_safe(x) for x in [r["invitation"] or "", r["first_name"], r["last_name"], sv.pretty_phone(r["phone"]),
                    r["email"], label.get(r["status"], r["status"]), meal_name(r["meal"]), r["dietary"], r["song"],
                    r["note"], r["responded_at"] or "", r["responded_by"], r["verified_at"] or "",
                    r["address"] or "", r["city"] or "", r["state"] or "", r["zip"] or "",
                    sv.pretty_phone(r["inv_phone"] or ""), r["inv_email"] or "", {"yes": "Yes", "no": "No", "other": "Other hotel"}.get(r["hotel"] or "", "")]])
    db.log("export", "Downloaded the guest list", None, session["admin"])
    stamp = datetime.now(TZ).strftime("%Y-%m-%d")
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=wedding-rsvps-{stamp}.csv"})


def sv_safe(v):
    """Stop spreadsheet formula injection from guest-typed text."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@") and not re.fullmatch(r"[+\-]?[\d\s()-]+", v) else v


@app.get("/admin/backups")
@admin_required
def admin_backups():
    items, err = [], ""
    if not r2.ENABLED or not DB_FILE:
        err = "Cloud backups aren't switched on for this copy of the site."
    else:
        try:
            items = r2.backups()
        except Exception as e:
            log.exception("listing backups")
            err = "Couldn't reach the backup storage just now. Try again in a minute."
    for b in items:
        name = b["key"].rsplit("/", 1)[-1]
        b["name"] = name
        b["why"] = ("Before " + name.split("-before-", 1)[1][:-3].replace("_", " ").replace("admin ", "")) if "-before-" in name else "Hourly copy"
    return render_template("admin/backups.html", items=items, err=err, keep=r2.KEEP_DAYS)


def _backup_key(name):
    if not re.fullmatch(r"wedding-[0-9TZ:\-]+(-before-[A-Za-z0-9_\-]+)?\.db", name or ""):
        abort(404)
    return r2.BACKUPS + name


@app.get("/admin/backups/<name>")
@admin_required
def admin_backup_download(name):
    data = r2.get_object(_backup_key(name))
    db.log("export", f"Downloaded backup {name}", None, session["admin"])
    return Response(data, mimetype="application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


@app.post("/admin/backups/<name>/restore")
@admin_required
def admin_backup_restore(name):
    if request.form.get("confirm") != "RESTORE":
        flash("Type RESTORE to confirm.")
        return redirect(url_for("admin_backups"))
    db.close()
    r2.restore(DB_FILE, _backup_key(name))
    db.log("settings", f"Restored backup {name}", None, session["admin"])
    flash(f"Restored the site's data from {name}. A copy of what was there before was saved too.")
    return redirect(url_for("admin_backups"))


@app.route("/admin/settings", methods=["GET", "POST"])
@admin_required
def admin_settings():
    if request.method == "POST":
        items = []
        for line in request.form.get("meals", "").splitlines():
            if not line.strip():
                continue
            parts = [p.strip() for p in line.split("|")]
            silent = len(parts) > 1 and parts[-1].lower() in ("silent", "hidden")
            if silent:
                parts = parts[:-1]
            name, desc = parts[0], (parts[1] if len(parts) > 1 else "")
            tags = [t.strip() for t in (parts[2] if len(parts) > 2 else "").split(",") if t.strip()]
            mid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or f"meal-{len(items) + 1}"
            old = next((m for m in meals() if m["name"] == name), None)  # keep ids stable for existing choices
            item = {"id": old["id"] if old else mid, "name": name, "desc": desc, "tags": tags}
            if silent:
                item["silent"] = True
            items.append(item)
        db.set_setting("meals", json.dumps(items))
        dl = request.form.get("deadline", "").strip()
        try:
            date.fromisoformat(dl)
            db.set_setting("rsvp_deadline", dl)
        except ValueError:
            flash("That deadline date wasn't valid, so it wasn't changed.")
        db.set_setting("help_text", request.form.get("help_text", "").strip()[:300] or DEFAULT_HELP)
        db.log("settings", "Updated settings", None, session["admin"])
        flash("Settings saved.")
        return redirect(url_for("admin_settings"))
    text = "\n".join(" | ".join([m["name"], m.get("desc", ""), ", ".join(m.get("tags", []))] + (["silent"] if m.get("silent") else [])).rstrip(" |") for m in meals())
    return render_template("admin/settings.html", backups_on=bool(r2.ENABLED and DB_FILE), meals_text=text, meal_list=meals(), deadline=deadline(),
                           sms_live=sv.SMS_LIVE, email_live=sv.EMAIL_LIVE, email_via=sv.EMAIL_VIA, admins=ADMINS)


@app.route("/admin/settings/test-email", methods=["POST"])
@admin_required
def admin_test_email():
    to = request.form.get("to", "").strip()
    if not _email_ok(to):
        flash("Enter a valid email address for the test.")
        return redirect(url_for("admin_settings"))
    ms = meals()
    reg = [x["id"] for x in ms if not x.get("silent")]
    veg = next((x["id"] for x in ms if x.get("silent") or "Vegan" in x.get("tags", [])), "")
    mock = [{"first_name": "Chris", "last_name": "Bolinger", "status": "yes", "meal": reg[0] if reg else ""},
            {"first_name": "Tori", "last_name": "Perko", "status": "yes", "meal": veg or (reg[1] if len(reg) > 1 else "")}]
    results = []
    for label, people in (("attending", mock), ("not attending", [dict(p, status="no") for p in mock])):
        subject, text, html = invitation_email({"email": to, "dietary_note": ""}, people)
        results.append(sv.send_email_now(to, f"[TEST {label}] " + subject, text, html))
    ok = all(r[0] for r in results)
    detail = "; ".join(r[1] for r in results if not r[0])
    db.log("settings", f"Test email to {to}: {'sent' if ok else 'failed'}", None, session["admin"])
    flash(f"Mock RSVP confirmations (yes and no) sent to {to}. Check the inbox (and spam)." if ok else f"Test email failed: {detail}")
    return redirect(url_for("admin_settings"))


# ------------------------------------------------------------------ registry

GIFT_REVEAL = date(2027, 6, 13)  # two days after the wedding: who gave what becomes visible to the couple


def gifts_revealed():
    return datetime.now(TZ).date() >= GIFT_REVEAL


def _mail_address(inv):
    if not inv:
        return ""
    line2 = " ".join(x for x in (", ".join(x for x in ((inv.get("city") or "").strip(), (inv.get("state") or "").strip()) if x), (inv.get("zip") or "").strip()) if x)
    return "\n".join(x for x in ((inv.get("address") or "").strip(), line2) if x)


def reg_claimer():
    """Who is claiming gifts in this browser: a verified guest-list party, or a verified gift-giver
    who isn't on the guest list. None until they confirm with a texted code."""
    g = verified_inv()
    if g:
        return {"kind": "inv", "id": g["id"], "label": g["label"], "email": g.get("email", "")}
    gid = session.get("giver_id")
    if gid and session.get("giver_until", 0) > time.time():
        o = db.query("SELECT * FROM outside_givers WHERE id = ?", (gid,), one=True)
        if o:
            return {"kind": "giver", "id": o["id"], "label": o["name"], "email": o["email"]}
    return None


def _is_mine(c, who):
    if not who:
        return False
    return (c.get("giver_id") == who["id"]) if who["kind"] == "giver" else (c.get("invitation_id") == who["id"] and not c.get("giver_id"))


def registry_items(who=None):
    """Items with how many are still available. Fully claimed items are hidden from everyone
    except the person who claimed them."""
    items = db.query("SELECT * FROM registry_items ORDER BY sort, id")
    claims = db.query("SELECT item_id, guest_id, invitation_id, giver_id, qty FROM registry_claims")
    out = []
    for it in items:
        mine = sum(c["qty"] for c in claims if c["item_id"] == it["id"] and _is_mine(c, who))
        taken = sum(c["qty"] for c in claims if c["item_id"] == it["id"])
        it["left"] = max(it["qty"] - taken, 0)
        it["mine"] = mine
        if it["left"] > 0 or mine:
            out.append(it)
    return out


@app.get("/registry")
def registry():
    who = reg_claimer()
    items = registry_items(who)
    claim = request.args.get("claim", type=int)
    pick = _ids(request.args.get("pick", ""))
    return render_template("registry.html", g=who, items=items, mine=[i for i in items if i["mine"]],
                           open_items=[i for i in items if i["left"] > 0], claim=claim, pick=pick)


def _gift_email(name, got, needs_rsvp=False):
    """Thank-you email listing the gifts they claimed, each with a button to buy it."""
    E, G, INK, SOFT, CREAM = "#1f3a2e", "#b08a46", "#2c3a2f", "#6c6a5a", "#fffdf7"
    serif, sans = "Georgia,'Times New Roman',serif", "'Helvetica Neue',Helvetica,Arial,sans-serif"
    rows = ""
    for it in got:
        img = (f'<img src="{escape(it["image"])}" width="72" height="72" alt="" style="display:block;width:72px;height:72px;object-fit:contain;border-radius:8px;background:#fff;border:1px solid #eee5d3">'
               if (it.get("image") or "").startswith("http") else "")
        meta = " at ".join(x for x in (it.get("price") or "", it.get("store") or "") if x)
        buy = (f'<a href="{escape(abs_url("/registry/go/" + str(it["id"])))}" style="display:inline-block;margin-top:8px;background:{E};color:{CREAM};text-decoration:none;font:600 12px/1 {sans};letter-spacing:.08em;padding:10px 18px;border-radius:2px">BUY GIFT{(" AT " + str(escape(it["store"])).upper()) if it.get("store") else ""}</a>'
               if it.get("url") else "")
        rows += (f'<tr><td width="84" valign="top" style="padding:14px 12px 14px 0;border-bottom:1px solid #efe5cf">{img}</td>'
                 f'<td valign="top" style="padding:14px 0;border-bottom:1px solid #efe5cf"><div style="font:17px/1.35 {serif};color:{INK}">{escape(it["title"])}</div>'
                 f'<div style="font:14px/1.5 {sans};color:{SOFT}">{escape(meta)}</div>{buy}</td></tr>')
    first = (name or "").strip()
    return f"""<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light only"></head>
<body style="margin:0;padding:0;background:#f4efe3">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4efe3"><tr><td align="center" style="padding:28px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px;background:{CREAM};border:1px solid #e2d4b7;border-radius:16px;overflow:hidden">
<tr><td align="center" style="padding:30px 28px 6px"><div style="font:600 11px/1 {sans};letter-spacing:.3em;color:{G}">CHRIS &amp; TORI&rsquo;S REGISTRY</div>
<div style="margin-top:14px;font:italic 30px/1.2 {serif};color:{E}">Thank you{(", " + str(escape(first))) if first else ""}!</div>
<div style="margin-top:10px;font:16px/1.55 {serif};color:{INK}">{"This gift is" if len(got) == 1 else "These gifts are"} set aside for you, so nobody else will buy {"it" if len(got) == 1 else "them"}. Use the {"button" if len(got) == 1 else "buttons"} below to buy {"it" if len(got) == 1 else "them"}.</div></td></tr>
<tr><td style="padding:10px 28px 0"><table role="presentation" width="100%" cellpadding="0" cellspacing="0">{rows}</table></td></tr>
{(f'<tr><td align="center" style="padding:20px 28px 0"><div style="background:#f6efdf;border:1px solid #e9dcbc;padding:14px 16px;font:15px/1.5 {serif};color:{INK}">We haven&rsquo;t received your RSVP yet.<br><a href="{abs_url("/rsvp")}" style="display:inline-block;margin-top:10px;background:{G};color:#fff;text-decoration:none;font:600 12px/1 {sans};letter-spacing:.1em;padding:10px 18px">RSVP NOW</a></div></td></tr>') if needs_rsvp else ""}
<tr><td align="center" style="padding:22px 28px 6px;font:italic 14px/1.6 {serif};color:{SOFT}">It will remain a secret. We won&rsquo;t know who bought what until after the wedding is over.</td></tr>
<tr><td align="center" style="padding:14px 28px 30px"><a href="{abs_url('/registry')}" style="display:inline-block;border:1.5px solid {E};color:{E};text-decoration:none;font:600 12px/1 {sans};letter-spacing:.12em;padding:13px 26px;border-radius:2px">VIEW OUR REGISTRY</a>
<div style="margin-top:10px;font:12px/1.5 {sans};color:{SOFT}">Want to change your gift? Open the registry and tap &ldquo;Change gift.&rdquo;<br>You&rsquo;ll stay signed in on the device you used. On a different browser or device, you&rsquo;ll verify your number again.</div></td></tr>
<tr><td align="center" style="background:#f6efdf;border-top:1px solid #e9dcbc;padding:16px 24px;font:12px/1.5 {sans};letter-spacing:.06em"><a href="{abs_url('/')}" style="color:{G};text-decoration:none">happilyeverbolinger.com</a></td></tr>
</table></td></tr></table></body></html>"""


def _claim_gifts(who, ids, send_email=True):
    """Claim each gift for this person. Returns (claimed items, titles someone else just took)."""
    got, gone = [], []
    if who["kind"] == "inv":
        guest_id, inv_id, giver_id = (inv_people(who["id"]) or [{"id": 0}])[0]["id"], who["id"], None
    else:
        guest_id, inv_id, giver_id = 0, None, who["id"]
    with REG_LOCK:
        for iid in ids:
            it = db.query("SELECT * FROM registry_items WHERE id = ?", (iid,), one=True)
            if not it:
                continue
            taken = (db.query("SELECT COALESCE(SUM(qty), 0) AS n FROM registry_claims WHERE item_id = ?", (iid,), one=True) or {}).get("n", 0)
            if taken >= it["qty"]:
                gone.append(it["title"])
                continue
            db.execute("INSERT INTO registry_claims (item_id, guest_id, invitation_id, giver_id, qty, created_at) VALUES (?, ?, ?, ?, 1, ?)",
                       (iid, guest_id, inv_id, giver_id, db.now_iso()))
            got.append(it)
    if not got:
        return got, gone
    for it in got:  # who stays private until after the wedding
        db.log("gift_claimed", f"Someone claimed: {it['title'][:70]}", None, "guest")
    notify({"id": None, "label": "Someone"}, "gift",
           "Got a gift from your registry" if len(got) == 1 else f"Got {len(got)} gifts from your registry",
           [it["title"][:120] for it in got], "the guest")
    if send_email:
        _send_gift_email(who, got)
    return got, gone


def _needs_rsvp(who):
    """True when this is a guest-list party that hasn't answered the RSVP yet."""
    if not who or who["kind"] != "inv":
        return False
    people = inv_people(who["id"])
    return bool(people) and all(p["status"] == "pending" for p in people)


def _send_gift_email(who, got):
    if not (who and who.get("email") and got):
        return
    subj = f"Your gift for Chris & Tori: {got[0]['title'][:50]}" if len(got) == 1 else f"Your {len(got)} gifts for Chris & Tori"
    txt = "\n\n".join(f"{it['title']}\n{it['price']} at {it['store']}\nBuy it here: {abs_url('/registry/go/' + str(it['id']))}" for it in got)
    rsvp_line = (f"\n\nWe haven't received your RSVP yet. You can reply here: {abs_url('/rsvp')}" if _needs_rsvp(who) else "")
    sv.send_email(who["email"], subj,
                  f"Thank you for choosing a gift from our registry!\n\n{txt}{rsvp_line}\n\nIt will remain a secret. Chris and Tori won't know who bought what until after the wedding is over.\n\n"
                  f"You'll stay signed in on this device. On a different browser or device, you'll verify your number again.\n\nView the registry: {abs_url('/registry')}",
                  _gift_email(who["label"], got, _needs_rsvp(who)))


def _ids(raw):
    return list(dict.fromkeys(int(x) for x in re.findall(r"\d+", raw or "")))[:60]


def _claim_and_thank(who, ids):
    got, gone = _claim_gifts(who, ids)
    session["reg_last"] = {"got": [it["id"] for it in got], "gone": gone[:10]}
    return redirect(url_for("registry_thanks"))


@app.post("/registry/<int:iid>/claim")
def registry_claim(iid):
    db.query("SELECT id FROM registry_items WHERE id = ?", (iid,), one=True) or abort(404)
    who = reg_claimer()
    if not who:
        return redirect(url_for("registry_checkout", pick=str(iid)))
    return _claim_and_thank(who, [iid])


@app.post("/registry/claim")
def registry_claim_many():
    ids = _ids(",".join(request.form.getlist("ids")))
    if not ids:
        return redirect(url_for("registry"))
    who = reg_claimer()
    if not who:
        return redirect(url_for("registry_checkout", pick=",".join(map(str, ids))))
    return _claim_and_thank(who, ids)


@app.get("/registry/checkout")
def registry_checkout():
    ids = _ids(request.args.get("pick", ""))
    items = [it for it in registry_items() if it["id"] in ids and it["left"] > 0]
    if not items:
        flash("Those gifts were just claimed by someone else. Please pick again!" if ids else "Pick a gift first.")
        return redirect(url_for("registry"))
    return render_template("reg_checkout.html", items=items, ids=",".join(str(it["id"]) for it in items))


def _mask_email(e):
    if "@" not in (e or ""):
        return ""
    user, dom = e.split("@", 1)
    return user[:1] + "•••@" + dom


_ADDR_CACHE = {}


def _census_lookup(q):
    """Real, matched US street addresses from the U.S. Census Bureau's geocoder (free, no key) -
    the same lookup Roof Report Buddy uses. Only addresses the Census can match come back."""
    import urllib.request
    key = q.lower()
    hit = _ADDR_CACHE.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    u = ("https://geocoding.geo.census.gov/geocoder/locations/onelineaddress?benchmark=Public_AR_Current&format=json&address="
         + urllib.parse.quote(q))
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "happilyeverbolinger.com"}), timeout=7) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001 - a lookup failure just means no suggestions
        logging.warning("address lookup failed: %s", e)
        return []
    nice = lambda t: re.sub(r"\b(Ne|Nw|Se|Sw|N|S|E|W)\b", lambda m: m.group(0).upper(), (t or "").title())
    out, seen = [], set()
    for m in ((data.get("result") or {}).get("addressMatches") or [])[:8]:
        full = m.get("matchedAddress") or ""
        if not full or full in seen:
            continue
        seen.add(full)
        parts = [x.strip() for x in full.split(",")]
        c = m.get("addressComponents") or {}
        street = nice(parts[0])
        city = nice(c.get("city") or (parts[1] if len(parts) > 1 else ""))
        state = (c.get("state") or (parts[2] if len(parts) > 2 else "")).upper()
        zp = c.get("zip") or (parts[3] if len(parts) > 3 else "")
        out.append({"street": street, "city": city, "state": state, "zip": zp, "l1": street, "l2": f"{city}, {state} {zp}".strip()})
    _ADDR_CACHE[key] = (time.time() + 3600, out)
    if len(_ADDR_CACHE) > 2000:
        _ADDR_CACHE.clear()
    return out


_US_STATES = {"alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO", "connecticut": "CT",
    "delaware": "DE", "district of columbia": "DC", "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE",
    "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY", "north carolina": "NC",
    "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI",
    "south carolina": "SC", "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA",
    "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY", "puerto rico": "PR"}


def _photon_lookup(q):
    """As-you-type suggestions from partial input (OpenStreetMap via Photon, free, no key),
    weighted toward the Philadelphia area. Only full street addresses come back."""
    import urllib.request
    u = ("https://photon.komoot.io/api/?limit=8&lang=en&lat=40.04&lon=-75.36&location_bias_scale=0.3&q=" + urllib.parse.quote(q))
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "happilyeverbolinger.com"}), timeout=6) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        logging.warning("address suggest failed: %s", e)
        return []
    out = []
    for f in data.get("features") or []:
        pr = f.get("properties") or {}
        if not (pr.get("housenumber") and pr.get("street")):
            continue
        cc = (pr.get("countrycode") or "").upper()
        city = pr.get("city") or pr.get("town") or pr.get("village") or pr.get("district") or pr.get("county") or ""
        st = pr.get("state") or ""
        st = _US_STATES.get(st.lower(), st) if cc == "US" else st
        zp = (pr.get("postcode") or "").split(";")[0]
        street = f"{pr['housenumber']} {pr['street']}"
        l2 = ", ".join(x for x in (city, f"{st} {zp}".strip()) if x)
        if cc and cc != "US":
            l2 = f"{l2}, {pr.get('country') or cc}".strip(", ")
        out.append({"street": street, "city": city, "state": st, "zip": zp, "l1": street, "l2": l2, "verified": False, "_cc": cc})
    return out


GOOGLE_MAPS_KEY = os.environ.get("GOOGLE_MAPS_KEY", "").strip()


def _google(method, url, body=None, fields=None):
    import urllib.request
    h = {"X-Goog-Api-Key": GOOGLE_MAPS_KEY, "Content-Type": "application/json"}
    if fields:
        h["X-Goog-FieldMask"] = fields
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=6) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _google_suggest(q, session):
    """Google Places autocomplete: street addresses as people type, weighted toward the Main Line."""
    try:
        d = _google("POST", "https://places.googleapis.com/v1/places:autocomplete", {
            "input": q, "sessionToken": session or None,
            "includedPrimaryTypes": ["street_address", "premise", "subpremise"],
            "locationBias": {"circle": {"center": {"latitude": 40.04, "longitude": -75.36}, "radius": 50000.0}},
        })
    except Exception as e:  # noqa: BLE001
        logging.warning("google autocomplete failed: %s", e)
        return None
    out = []
    for sg in d.get("suggestions") or []:
        pp = sg.get("placePrediction") or {}
        sf = pp.get("structuredFormat") or {}
        l1 = (sf.get("mainText") or {}).get("text") or (pp.get("text") or {}).get("text", "")
        l2 = re.sub(r",\s*USA$", "", (sf.get("secondaryText") or {}).get("text", ""))
        if pp.get("placeId") and l1:
            out.append({"id": pp["placeId"], "l1": l1, "l2": l2, "google": True})
    return out


@app.get("/api/address/place")
def api_address_place():
    """The full, Google-verified address for a picked suggestion."""
    pid = request.args.get("id", "")
    if not GOOGLE_MAPS_KEY or not re.fullmatch(r"[A-Za-z0-9_-]{10,300}", pid) or not sv.allow(f"addrp:{client_ip()}", 60, 600):
        return jsonify(ok=False)
    sess = re.sub(r"[^A-Za-z0-9-]", "", request.args.get("session", ""))[:64]
    try:
        d = _google("GET", f"https://places.googleapis.com/v1/places/{pid}" + (f"?sessionToken={sess}" if sess else ""),
                    fields="addressComponents,formattedAddress")
    except Exception as e:  # noqa: BLE001
        logging.warning("google place failed: %s", e)
        return jsonify(ok=False)
    comp = {}
    for c in d.get("addressComponents") or []:
        for t in c.get("types") or []:
            comp.setdefault(t, c)
    g = lambda t, short=False: (comp.get(t) or {}).get("shortText" if short else "longText", "")
    street = " ".join(x for x in (g("street_number"), g("route", True) or g("route")) if x)
    if g("subpremise"):
        street += f" #{g('subpremise')}"
    city = g("locality") or g("postal_town") or g("sublocality") or g("neighborhood") or g("administrative_area_level_3")
    state = g("administrative_area_level_1", True)
    zp = g("postal_code")
    country = g("country", True)
    if not street:
        return jsonify(ok=False)
    l2 = f"{city}, {state} {zp}".strip()
    if country and country != "US":
        l2 = f"{l2}, {g('country')}"
    return jsonify(ok=True, match={"street": street, "city": city, "state": state, "zip": zp, "l1": street, "l2": l2, "country": country})


@app.get("/api/address")
def api_address():
    """Address suggestions while someone types a mailing address. Census matches are verified
    addresses; partial-input suggestions fill the gaps and are checked against the Census on pick."""
    q = re.sub(r"\s+", " ", request.args.get("q", "")).strip()[:200]
    if len(q) < 5 or not re.search(r"\d", q):
        return jsonify([])
    if not sv.allow(f"addr:{client_ip()}", 150, 600):
        return jsonify([])
    if GOOGLE_MAPS_KEY:
        gs = _google_suggest(q, re.sub(r"[^A-Za-z0-9-]", "", request.args.get("session", ""))[:64])
        if gs is not None:
            return jsonify(gs[:6])
    out, seen = [], set()
    for a in _census_lookup(q):
        a = dict(a, verified=True)
        out.append(a); seen.add((a["street"].lower(), a["zip"]))
    if len(out) < 3:
        for a in _photon_lookup(q):
            k = (a["street"].lower(), a["zip"])
            if k in seen:
                continue
            seen.add(k); a.pop("_cc", None); out.append(a)
    return jsonify(out[:8])


@app.get("/api/address/verify")
def api_address_verify():
    """Check one picked address against the Census; returns the standardized address if it matches."""
    q = re.sub(r"\s+", " ", request.args.get("q", "")).strip()[:250]
    if len(q) < 8 or not sv.allow(f"addrv:{client_ip()}", 60, 600):
        return jsonify(ok=False)
    m = _census_lookup(q)
    return jsonify(ok=bool(m), match=m[0] if m else None)


@app.get("/registry/checkout/party/<int:iid>")
def registry_checkout_party(iid):
    """What we already have on file for a guest-list party, masked so the page never shows anyone's details."""
    if not sv.allow(f"party:{client_ip()}", 60, 600):
        return jsonify(ok=False), 429
    inv = inv_by_id(iid) or abort(404)
    has_addr = all((inv.get(k) or "").strip() for k in ("address", "city", "state", "zip"))
    me = verified_inv()
    if me and me["id"] == inv["id"]:
        # already text-verified as this party on this device: show their own details in full
        full = ", ".join(x for x in ((inv.get("address") or "").strip(), (inv.get("city") or "").strip(),
                                    " ".join(y for y in ((inv.get("state") or "").strip(), (inv.get("zip") or "").strip()) if y)) if x)
        return jsonify(ok=True, phone=sv.pretty_phone(inv.get("phone")) if sv.normalize_phone(inv.get("phone") or "") else "",
                       email=(inv.get("email") or "").strip(), address=full if has_addr else "")
    return jsonify(ok=True, phone=sv.mask_phone(inv.get("phone")) if sv.normalize_phone(inv.get("phone") or "") else "",
                   email=_mask_email(inv.get("email")),
                   address=", ".join(x for x in ((inv.get("city") or "").strip(), (inv.get("state") or "").strip()) if x) if has_addr else "")


def _giver_code_key(phone):
    return {"id": -(20_000_000_000 + int(re.sub(r"\D", "", phone)[-10:] or 0))}


@app.post("/registry/checkout/send")
def registry_checkout_send():
    f = request.form
    mode = f.get("mode")
    email = f.get("email", "").strip()[:200]
    phone = sv.normalize_phone(f.get("phone", ""))
    addr = {k: f.get(k, "").strip()[:200] for k in ("address", "city", "state", "zip")}
    if mode == "guest":
        inv = inv_by_id(f.get("inv", type=int) or 0)
        if not inv:
            return jsonify(ok=False, error="Please look up your name and choose it from the list."), 400
        name = inv["label"]
        # anything left blank is what we already have on file
        if not f.get("phone", "").strip():
            phone = sv.normalize_phone(inv.get("phone") or "")
        if not email:
            email = (inv.get("email") or "").strip()
        if not any(addr.values()):
            addr = {k: (inv.get(k) or "").strip() for k in addr}
    elif mode == "other":
        name = re.sub(r"\s+", " ", f.get("name", "")).strip()[:120]
        if len(name) < 2:
            return jsonify(ok=False, error="Please enter your name."), 400
        inv = None
    else:
        return jsonify(ok=False, error="Please choose one of the two options above."), 400
    if not phone:
        return jsonify(ok=False, error="Please enter a valid mobile number, like (xxx) xxx-xxxx."), 400
    if inv:
        err = _phone_conflict(inv, phone)
    else:
        err = ("This number is already registered with an invitation. Please find your name using the first option above, or call or text Chris at (610) 334-3512 or Tori at (484) 639-7041 for help."
               if db.query("SELECT id FROM invitations WHERE phone = ? AND verified_at IS NOT NULL AND verified_at != ''", (phone,), one=True) else None)
    if err:
        return jsonify(ok=False, error=err), 409
    if not _email_ok(email):
        return jsonify(ok=False, error="Please enter a valid email address, like name@gmail.com."), 400
    if not (addr["address"] and addr["city"] and addr["state"] and addr["zip"]):
        return jsonify(ok=False, error="Please enter your full mailing address so we can send a thank-you note."), 400
    key = _code_key(inv["id"]) if inv else _giver_code_key(phone)
    if not (sv.allow(f"sms:reg{key['id']}", 5, 3600) and sv.allow(f"smsip:{client_ip()}", 15, 3600)):
        return jsonify(ok=False, error="Too many codes sent. Please wait a bit and try again."), 429
    ok, dev_code = sv.send_code(key, phone)
    if not ok:
        return jsonify(ok=False, error="We couldn't send a text to that number. Check it and try again."), 502
    verified = 1 if f.get("verified") == "1" else (inv or {}).get("addr_verified", 0) if inv and not any(f.get(k, "").strip() for k in ("address", "city", "state", "zip")) else 0
    session["reg_pending"] = {"mode": mode, "inv": inv["id"] if inv else None, "name": name, "phone": phone,
                              "email": email, "key": key["id"], "ids": _ids(f.get("ids", "")), "verified": verified, **addr}
    db.log("code_sent", f"Registry · {name}", None, "guest")
    return jsonify(ok=True, masked=sv.mask_phone(phone), dev_code=dev_code)


@app.post("/registry/checkout/check")
def registry_checkout_check():
    p = session.get("reg_pending") or {}
    if not p:
        return jsonify(ok=False, error="Please request a code first."), 400
    if not sv.allow(f"check:reg{p['key']}", 10, 900):
        return jsonify(ok=False, error="Too many tries. Please request a new code in a few minutes."), 429
    if not sv.check_code({"id": p["key"]}, request.form.get("code", ""), p["phone"]):
        return jsonify(ok=False, error="That code didn't match. Check the text and try again."), 400
    now = db.now_iso()
    if p["mode"] == "guest":
        iid = p["inv"]
        db.execute("UPDATE invitations SET phone = ?, email = ?, address = ?, city = ?, state = ?, zip = ?, addr_verified = ?, verified_at = ? WHERE id = ?",
                   (p["phone"], p["email"], p["address"], p["city"], p["state"], p["zip"], p.get("verified", 0), now, iid))
        db.log("verified", f"{p['name']} (registry)", None, "guest")
        session["inv_id"], session["inv_until"] = iid, _signin_until()
        who = reg_claimer()
    else:
        old = db.query("SELECT id FROM outside_givers WHERE phone = ? ORDER BY id DESC", (p["phone"],), one=True)
        vals = (p["name"], p["email"], p["address"], p["city"], p["state"], p["zip"], now)
        if old:
            db.execute("UPDATE outside_givers SET name = ?, email = ?, address = ?, city = ?, state = ?, zip = ?, verified_at = ? WHERE id = ?", vals + (old["id"],))
            db.execute("UPDATE outside_givers SET addr_verified = ? WHERE id = ?", (p.get("verified", 0), old["id"]))
            gid = old["id"]
        else:
            db.execute("INSERT INTO outside_givers (name, email, address, city, state, zip, verified_at, phone, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                       vals + (p["phone"], now))
            gid = db.query("SELECT id FROM outside_givers WHERE phone = ? ORDER BY id DESC", (p["phone"],), one=True)["id"]
            db.execute("UPDATE outside_givers SET addr_verified = ? WHERE id = ?", (p.get("verified", 0), gid))
        db.log("verified", "A gift-giver not on the guest list (registry)", None, "guest")
        session["giver_id"], session["giver_until"] = gid, _signin_until()
        who = reg_claimer()
    session.pop("reg_pending", None)
    ask_rsvp = p["mode"] == "guest" and _needs_rsvp(who) and rsvp_open()
    got, gone = _claim_gifts(who, p.get("ids") or [], send_email=not ask_rsvp)
    session["reg_last"] = {"got": [it["id"] for it in got], "gone": gone[:10]}
    if ask_rsvp and got:
        session["reg_rsvp"] = [it["id"] for it in got]   # gift email goes out after the RSVP step (or "RSVP later")
        return jsonify(ok=True, next=url_for("rsvp"))
    if ask_rsvp:
        _send_gift_email(who, got)
    return jsonify(ok=True, next=url_for("registry_thanks"))


@app.get("/registry/thanks")
def registry_thanks():
    who = reg_claimer()
    last = session.get("reg_last") or {}
    if not who or not last:
        return redirect(url_for("registry"))
    items = {it["id"]: it for it in db.query("SELECT * FROM registry_items")}
    got = [items[i] for i in last.get("got", []) if i in items]
    pend = session.pop("reg_rsvp", None)
    if pend:
        _send_gift_email(who, [items[i] for i in pend if i in items])
    return render_template("reg_thanks.html", who=who, got=got, gone=last.get("gone", []), needs_rsvp=_needs_rsvp(who))


@app.get("/registry/go/<int:iid>")
def registry_go(iid):
    """Store link for a gift, used in emails so the link always works and can be fixed later."""
    it = db.query("SELECT url FROM registry_items WHERE id = ?", (iid,), one=True)
    url = (it or {}).get("url") or ""
    if not re.match(r"^https?://", url.strip(), re.I):
        return redirect(url_for("registry"))
    return redirect(url.strip())


@app.post("/registry/resend")
def registry_resend():
    who = reg_claimer()
    if not who:
        return redirect(url_for("registry"))
    mine = [i for i in registry_items(who) if i["mine"]]
    if not who.get("email"):
        flash("We don't have an email on file for you.")
    elif mine:
        _send_gift_email(who, mine)
        flash(f"Sent! Check {who['email']} for your gift links.")
    return redirect(url_for("registry") + "#yours")


@app.post("/registry/<int:iid>/release")
def registry_release(iid):
    who = reg_claimer() or abort(403)
    if who["kind"] == "giver":
        db.execute("DELETE FROM registry_claims WHERE item_id = ? AND giver_id = ?", (iid, who["id"]))
    else:
        db.execute("DELETE FROM registry_claims WHERE item_id = ? AND invitation_id = ? AND giver_id IS NULL", (iid, who["id"]))
    db.log("gift_released", "Someone released a gift", None, "guest")
    if request.form.get("swap"):
        flash("Your old gift is back on the list. Pick a new one below.")
        return redirect(url_for("registry") + "#list")
    flash("Removed. That gift is back on the list for someone else.")
    return redirect(url_for("registry"))


@app.post("/admin/registry/order")
@admin_required
def admin_registry_order():
    """Save the order the couple dragged the gifts into; guests see the registry in this order."""
    ids = [int(x) for x in request.form.get("ids", "").split(",") if x.strip().isdigit()][:500]
    for n, iid in enumerate(ids, 1):
        db.execute("UPDATE registry_items SET sort = ? WHERE id = ?", (n, iid), sync=(n == len(ids)))
    return jsonify(ok=True)


@app.route("/admin/registry", methods=["GET", "POST"])
@admin_required
def admin_registry():
    draft = None
    a = request.args
    if request.method == "GET" and a.get("url") and a.get("title"):
        # sent by the "Add to registry" bookmark button from a store page
        img = a.get("image", "").strip()
        draft = {"url": a.get("url", "").strip()[:2000], "title": a.get("title", "").strip()[:200],
                 "image": img if img.startswith("https://") else "", "price": preview._money(a.get("price", "")),
                 "store": preview.store_name(a.get("url", "")), "ok": True}
        if draft["store"] == "Amazon":
            draft["url"] = preview._amazon_fallback(draft["url"])[0]
    if request.method == "POST":
        f = request.form
        action = f.get("action", "")
        if action == "fetch":
            url = f.get("url", "").strip()
            if not re.match(r"^https?://", url):
                url = "https://" + url if url else ""
            draft = preview.fetch(url) if url else None
            if draft and draft.get("blocked"):
                flash("Amazon doesn't let websites read its product pages. Use the “Add to registry” bookmark button on the Amazon page instead, or fill in the details below.")
            elif draft and not draft["ok"]:
                flash("That store didn't share a preview, so fill in the details below by hand.")
        elif action == "save":
            iid = f.get("id", type=int)
            qty = max(1, min(f.get("qty", 1, type=int) or 1, 99))
            vals = (f.get("url", "").strip(), f.get("title", "").strip()[:200] or "Gift", f.get("image", "").strip(),
                    f.get("price", "").strip()[:20], f.get("store", "").strip()[:40], f.get("note", "").strip()[:300], qty)
            if not vals[2].startswith("https://"):
                vals = vals[:2] + ("",) + vals[3:]
            if iid:
                db.execute("UPDATE registry_items SET url=?, title=?, image=?, price=?, store=?, note=?, qty=? WHERE id=?", vals + (iid,))
                db.log("registry_edit", vals[1][:80], None, session["admin"])
            else:
                db.execute("INSERT INTO registry_items (url, title, image, price, store, note, qty, sort, created_at) "
                           "VALUES (?,?,?,?,?,?,?, (SELECT COALESCE(MAX(sort), 0) + 1 FROM registry_items), ?)",
                           vals + (db.now_iso(),))
                db.log("registry_add", vals[1][:80], None, session["admin"])
            flash(f"Saved “{vals[1] if len(vals[1]) <= 90 else vals[1][:88].rstrip() + '…'}”.")
            return redirect(url_for("admin_registry"))
        elif action == "edit":
            draft = db.query("SELECT * FROM registry_items WHERE id = ?", (f.get("id", type=int),), one=True)
        elif action == "delete":
            iid = f.get("id", type=int)
            db.execute("DELETE FROM registry_claims WHERE item_id = ?", (iid,))
            db.execute("DELETE FROM registry_items WHERE id = ?", (iid,))
            flash("Removed from the registry.")
            return redirect(url_for("admin_registry"))
        elif action == "unclaim":
            db.execute("DELETE FROM registry_claims WHERE id = ?", (f.get("claim_id", type=int),))
            flash("Claim removed. The gift is available again.")
            return redirect(url_for("admin_registry"))
        elif action == "giver_add":
            name = f.get("g_name", "").strip()[:120]
            if not name:
                flash("Add the person's name.")
            else:
                db.execute("INSERT INTO gift_givers (name, address, gift, note, created_by, created_at, addr_verified) VALUES (?,?,?,?,?,?,?)",
                           (name, f.get("g_address", "").strip()[:400], f.get("g_gift", "").strip()[:200], f.get("g_note", "").strip()[:300],
                            session["admin"], db.now_iso(), 1 if f.get("g_verified") == "1" else 0))
                db.log("registry_add", f"Gift from {name}", None, session["admin"])
                flash(f"Added {name} to your thank-you list.")
            return redirect(url_for("admin_registry") + "#thanks")
        elif action == "giver_delete":
            db.execute("DELETE FROM gift_givers WHERE id = ?", (f.get("giver_id", type=int),))
            flash("Removed from your thank-you list.")
            return redirect(url_for("admin_registry") + "#thanks")
    items = db.query("SELECT * FROM registry_items ORDER BY sort, id")
    claims = db.query("SELECT c.*, COALESCE(og.name, i.label, g.first_name || ' ' || g.last_name) AS who, "
                      "COALESCE(og.address, i.address) AS address, COALESCE(og.city, i.city) AS city, "
                      "COALESCE(og.state, i.state) AS state, COALESCE(og.zip, i.zip) AS zip FROM registry_claims c "
                      "LEFT JOIN invitations i ON i.id = c.invitation_id LEFT JOIN guests g ON g.id = c.guest_id "
                      "LEFT JOIN outside_givers og ON og.id = c.giver_id ORDER BY c.id")
    shown = gifts_revealed()
    for c in claims:
        c["mail"] = _mail_address(c) if shown else ""
        if not shown:
            c["who"] = "Someone"  # private until two days after the wedding
    for it in items:
        it["claims"] = [c for c in claims if c["item_id"] == it["id"]]
        it["left"] = max(it["qty"] - sum(c["qty"] for c in it["claims"]), 0)
    titles = {it["id"]: it["title"] for it in items}
    thanks = [{"name": c["who"], "address": c["mail"], "gift": titles.get(c["item_id"], "Registry gift"), "src": "registry"} for c in claims] if shown else []
    givers = db.query("SELECT * FROM gift_givers ORDER BY id DESC")
    return render_template("admin/registry.html", items=items, draft=draft, revealed=shown, reveal_text="June 13, 2027",
                           thanks=thanks, givers=givers, hidden_count=0 if shown else len(claims))





# ------------------------------------------------------------------ photos

@app.get("/photos")
def photos_page():
    items = db.query("SELECT * FROM photos ORDER BY sort, id")
    return render_template("photos.html", photos=items)


def _photo_file(pid, kind, download=False):
    p = db.query("SELECT * FROM photos WHERE id = ?", (pid,), one=True) or abort(404)
    try:
        data = ph.get(ph.key_for(p, kind))
    except Exception:
        log.exception("photo fetch failed")
        abort(404)
    mime = p["mime"] if kind == "original" else "image/jpeg"
    resp = app.response_class(data, mimetype=mime)
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    if download:
        base = re.sub(r"[^A-Za-z0-9._-]+", "-", p["filename"].rsplit(".", 1)[0]).strip("-") or f"photo-{pid}"
        resp.headers["Content-Disposition"] = f'attachment; filename="Chris-and-Tori-{base}.{ph.ext_for(p["mime"])}"'
    return resp


@app.get("/photos/<int:pid>/<kind>")
def photo_file(pid, kind):
    if kind not in ("thumb", "large"):
        abort(404)
    return _photo_file(pid, kind)


@app.get("/photos/<int:pid>/download")
def photo_download(pid):
    if not sv.allow(f"dl:{client_ip()}", 400, 3600):
        abort(429)
    return _photo_file(pid, "original", download=True)


@app.get("/photos/all.zip")
def photos_zip():
    import tempfile, zipfile
    if not sv.allow(f"zip:{client_ip()}", 5, 3600):
        abort(429)
    items = db.query("SELECT * FROM photos ORDER BY sort, id")
    if not items:
        return redirect(url_for("photos_page"))
    tmp = tempfile.TemporaryFile()
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
        for n, p in enumerate(items, 1):
            try:
                z.writestr(f"Chris-and-Tori-{n:03d}.{ph.ext_for(p['mime'])}", ph.get(ph.key_for(p, "original")))
            except Exception:
                log.exception("zip: skipped photo %s", p["id"])
    tmp.seek(0)
    return send_file(tmp, mimetype="application/zip", as_attachment=True, download_name="Chris-and-Tori-photos.zip")


@app.get("/admin/photos")
@admin_required
def admin_photos():
    items = db.query("SELECT * FROM photos ORDER BY sort, id")
    return render_template("admin/photos.html", photos=items, total=sum(p["bytes"] for p in items))


@app.post("/admin/photos/upload")
@admin_required
def admin_photos_upload():
    f = request.files.get("photo")
    if not f:
        return jsonify(ok=False, error="No file received."), 400
    try:
        info = ph.save(f.read())
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    except Exception:
        log.exception("photo upload failed")
        return jsonify(ok=False, error="Upload failed. Please try again."), 500
    top = db.query("SELECT COALESCE(MAX(sort), 0) AS m FROM photos", one=True)["m"]
    pid = db.execute("INSERT INTO photos (token, filename, width, height, bytes, mime, sort, created_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                     (info["token"], (f.filename or "")[:120], info["width"], info["height"], info["bytes"],
                      info["mime"], top + 1, db.now_iso()))
    return jsonify(ok=True, id=pid, thumb=url_for("photo_file", pid=pid, kind="thumb"))


@app.post("/admin/photos/<int:pid>")
@admin_required
def admin_photo_edit(pid):
    p = db.query("SELECT * FROM photos WHERE id = ?", (pid,), one=True) or abort(404)
    act = request.form.get("action")
    if act == "delete":
        ph.delete(p["token"], ph.ext_for(p["mime"]))
        db.execute("DELETE FROM photos WHERE id = ?", (pid,))
        flash("Photo removed.")
    elif act == "caption":
        db.execute("UPDATE photos SET caption = ? WHERE id = ?", (request.form.get("caption", "").strip()[:200], pid))
        flash("Caption saved.")
    elif act in ("up", "down"):
        rows = db.query("SELECT id, sort FROM photos ORDER BY sort, id")
        i = next(n for n, r in enumerate(rows) if r["id"] == pid)
        j = i - 1 if act == "up" else i + 1
        if 0 <= j < len(rows):
            rows[i], rows[j] = rows[j], rows[i]
            for n, r in enumerate(rows):
                db.execute("UPDATE photos SET sort = ? WHERE id = ?", (n + 1, r["id"]))
    return redirect(url_for("admin_photos") + f"#p{pid}")


@app.template_filter("usd")
def _usd(c, cents=False):
    c = int(c or 0)
    return ("-" if c < 0 else "") + ("${:,.2f}".format(abs(c) / 100) if cents or abs(c) % 100 else "${:,.0f}".format(abs(c) / 100))


@app.template_filter("nicedate")
def _nicedate(d):
    import datetime as _dt
    try:
        x = _dt.date.fromisoformat(d)
    except (TypeError, ValueError):
        return d or ""
    return x.strftime("%b %-d, %Y")


def _cents(v):
    try:
        return int(round(float(str(v).replace("$", "").replace(",", "").strip() or 0) * 100))
    except ValueError:
        return 0


def _date(v):
    v = (v or "").strip()
    return v if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) else ""


PAYERS = ["Chris & Tori", "Dave & Mare", "Jeff & Jan", "Ken & Jolene", "Aunt Lisa & Uncle Stuart"]


def _merge_couple_payers():
    """One-time: Chris and Tori are tracked together as 'Chris & Tori'."""
    try:
        rows = db.query("SELECT * FROM payment_splits WHERE payer IN ('Chris', 'Tori') ORDER BY id")
        for r in rows:
            other = db.query("SELECT id FROM payment_splits WHERE payment_id = ? AND payer = 'Chris & Tori'", (r["payment_id"],), one=True)
            if other:
                db.execute("UPDATE payment_splits SET amount = amount + ? WHERE id = ?", (r["amount"], other["id"]))
                db.execute("DELETE FROM payment_splits WHERE id = ?", (r["id"],))
            else:
                db.execute("UPDATE payment_splits SET payer = 'Chris & Tori' WHERE id = ?", (r["id"],))
        if db.query("SELECT id FROM vendor_payments WHERE paid_by IN ('Chris', 'Tori') LIMIT 1"):
            db.execute("UPDATE vendor_payments SET paid_by = 'Chris & Tori' WHERE paid_by IN ('Chris', 'Tori')")
    except Exception:
        log.exception("payer merge failed")


@app.get("/admin/vendors")
@admin_required
def admin_vendors():
    import datetime as _dt
    _merge_couple_payers()
    vendors = db.query("SELECT * FROM vendors ORDER BY sort, id")
    pays = db.query("SELECT * FROM vendor_payments ORDER BY CASE WHEN due = '' THEN 1 ELSE 0 END, due, id")
    docs = db.query("SELECT id, title FROM documents ORDER BY sort, id")
    by = {}
    for p in pays:
        by.setdefault(p["vendor_id"], []).append(p)
    today = _dt.date.today().isoformat()
    total = sum(v["total"] for v in vendors)
    paid = sum(p["amount"] for p in pays if p["paid_on"] and not p["refundable"])
    deposits = sum(p["amount"] for p in pays if p["refundable"] and p["paid_on"])
    names = {v["id"]: v["name"] for v in vendors}
    upcoming = [p for p in pays if not p["paid_on"]]
    for v in vendors:
        vp = by.get(v["id"], [])
        v["paid"] = sum(p["amount"] for p in vp if p["paid_on"] and not p["refundable"])
        v["left"] = max(v["total"] - v["paid"], 0)
        v["unscheduled"] = v["total"] - sum(p["amount"] for p in vp if not p["refundable"])
    splits = {}
    for r in db.query("SELECT * FROM payment_splits ORDER BY id"):
        splits.setdefault(r["payment_id"], []).append(r)
    who = {}
    unassigned = []
    for p in pays:
        ss = splits.get(p["id"]) or ([{"payer": p["paid_by"], "amount": p["amount"]}] if p["paid_by"] else [])
        p["splits"] = ss
        p["assigned"] = sum(x["amount"] for x in ss)
        for x in ss:
            w = who.setdefault(x["payer"], {"paid": 0, "planned": 0, "deposit": 0, "items": []})
            if p["refundable"]:
                w["deposit"] += x["amount"]
            else:
                w["paid" if p["paid_on"] else "planned"] += x["amount"]
            w["items"].append({"p": p, "amount": x["amount"]})
        if p["assigned"] < p["amount"]:
            unassigned.append(p)
    pledges = {r["payer"]: r["amount"] for r in db.query("SELECT * FROM payer_pledges")}
    order = PAYERS + sorted(k for k in set(who) | set(pledges) if k and k not in PAYERS)
    family_left = sum(max(pledges.get(n, 0) - who.get(n, {}).get("paid", 0), 0) for n in order if n != "Chris & Tori")
    owed_now = max(total - paid, 0)
    to_save = max(owed_now - family_left, 0)
    return render_template("admin/vendors.html", pledges=pledges, family_left=family_left, to_save=to_save, payers=PAYERS, who=who, who_order=order, unassigned=unassigned, vendors=vendors, by=by, upcoming=upcoming, names=names,
                           total=total, paid=paid, owed=max(total - paid, 0), deposits=deposits, today=today,
                           docs=docs, overdue=[p for p in upcoming if p["due"] and p["due"] < today],
                           behind=[],
                           soon=(_dt.date.today() + _dt.timedelta(days=14)).isoformat())


@app.post("/admin/vendors")
@admin_required
def admin_vendors_post():
    f = request.form
    act = f.get("action", "")
    quiet = request.headers.get("X-Requested-With") == "fetch"
    flash = (lambda *_: None) if quiet else globals()["flash"]
    vid = f.get("vendor_id", type=int)
    pid = f.get("payment_id", type=int)
    if act in ("add_vendor", "save_vendor"):
        vals = (f.get("name", "").strip()[:120], f.get("service", "").strip()[:200], f.get("contact", "").strip()[:120],
                f.get("phone", "").strip()[:40], f.get("email", "").strip()[:120], _cents(f.get("total")),
                f.get("notes", "").strip()[:2000], f.get("doc_id", type=int))
        if not vals[0]:
            flash("Please give the vendor a name.")
        elif act == "add_vendor":
            top = db.query("SELECT COALESCE(MAX(sort), 0) AS m FROM vendors", one=True)["m"]
            vid = db.execute("INSERT INTO vendors (name, service, contact, phone, email, total, notes, doc_id, sort, created_at) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id", vals + (top + 1, db.now_iso()))
            flash("Vendor added.")
        else:
            db.execute("UPDATE vendors SET name = ?, service = ?, contact = ?, phone = ?, email = ?, total = ?, notes = ?, doc_id = ? "
                       "WHERE id = ?", vals + (vid,))
            flash("Saved.")
    elif act == "delete_vendor" and vid:
        db.execute("DELETE FROM payment_splits WHERE payment_id IN (SELECT id FROM vendor_payments WHERE vendor_id = ?)", (vid,))
        db.execute("DELETE FROM vendor_payments WHERE vendor_id = ?", (vid,))
        db.execute("DELETE FROM vendors WHERE id = ?", (vid,))
        flash("Vendor removed.")
        return redirect(url_for("admin_vendors"))
    elif act in ("add_payment", "save_payment") and vid:
        import datetime as _dt
        due = _date(f.get("due"))
        plan = ""
        vals = (f.get("label", "").strip()[:120] or "Payment", _cents(f.get("amount")), due, plan,
                _date(f.get("paid_on")), 1 if f.get("refundable") else 0, f.get("notes", "").strip()[:500],
                f.get("paid_by", "").strip()[:60] if "paid_by" in f else (
                    db.query("SELECT paid_by FROM vendor_payments WHERE id = ?", (pid,), one=True) or {"paid_by": ""})["paid_by"])
        if act == "add_payment":
            db.execute("INSERT INTO vendor_payments (vendor_id, label, amount, due, plan_by, paid_on, refundable, notes, paid_by) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (vid,) + vals)
            flash("Payment added.")
        else:
            db.execute("UPDATE vendor_payments SET label = ?, amount = ?, due = ?, plan_by = ?, paid_on = ?, refundable = ?, notes = ?, "
                       "paid_by = ? WHERE id = ?", vals + (pid,))
            if "payer" in f:
                db.execute("DELETE FROM payment_splits WHERE payment_id = ?", (pid,))
                db.execute("UPDATE vendor_payments SET paid_by = '' WHERE id = ?", (pid,))
                for n, a in zip(f.getlist("payer"), f.getlist("split")):
                    n, c = n.strip()[:60], _cents(a)
                    if n and c > 0:
                        db.execute("INSERT INTO payment_splits (payment_id, payer, amount) VALUES (?, ?, ?)", (pid, n, c))
            flash("Saved.")
    elif act == "mark_paid" and pid:
        import datetime as _dt
        db.execute("UPDATE vendor_payments SET paid_on = ? WHERE id = ?", (_date(f.get("paid_on")) or _dt.date.today().isoformat(), pid))
    elif act == "pledge":
        n = f.get("payer", "").strip()[:60]
        if n:
            db.execute("DELETE FROM payer_pledges WHERE payer = ?", (n,))
            c = _cents(f.get("amount"))
            if c > 0:
                db.execute("INSERT INTO payer_pledges (payer, amount) VALUES (?, ?)", (n, c))
        return redirect(url_for("admin_vendors") + "#who")
    elif act == "save_splits" and pid:
        db.execute("DELETE FROM payment_splits WHERE payment_id = ?", (pid,))
        db.execute("UPDATE vendor_payments SET paid_by = '' WHERE id = ?", (pid,))
        names = f.getlist("payer")
        amts = f.getlist("split")
        for n, a in zip(names, amts):
            n, c = n.strip()[:60], _cents(a)
            if n and c > 0:
                db.execute("INSERT INTO payment_splits (payment_id, payer, amount) VALUES (?, ?, ?)", (pid, n, c))
        flash("Saved who paid.")
    elif act == "mark_unpaid" and pid:
        db.execute("UPDATE vendor_payments SET paid_on = '' WHERE id = ?", (pid,))
    elif act == "delete_payment" and pid:
        db.execute("DELETE FROM payment_splits WHERE payment_id = ?", (pid,))
        db.execute("DELETE FROM vendor_payments WHERE id = ?", (pid,))
        flash("Payment removed.")
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(ok=True, vendor_id=vid)
    return redirect(url_for("admin_vendors") + (f"#v{vid}" if vid else ""))


PARTY_SIDES = ["Bride's side", "Groom's side", "Ceremony", "Parents & family"]
PARTY_ROLES = ["Maid of Honor", "Matron of Honor", "Bridesmaid", "Best Man", "Groomsman", "Officiant", "Flower Girl",
               "Ring Bearer", "Usher", "Reader", "Mother of the Bride", "Father of the Bride", "Stepfather of the Bride",
               "Mother of the Groom", "Father of the Groom"]


app.jinja_env.filters["phone"] = sv.pretty_phone


@app.get("/admin/party")
@admin_required
def admin_party():
    people = db.query("SELECT * FROM wedding_party ORDER BY sort, id")
    return render_template("admin/party.html", people=people, sides=PARTY_SIDES, roles=PARTY_ROLES)


@app.post("/admin/party")
@admin_required
def admin_party_post():
    f = request.form
    act = f.get("action", "")
    pid = f.get("id", type=int)
    vals = (f.get("name", "").strip()[:120], f.get("role", "").strip()[:80],
            f.get("side") if f.get("side") in PARTY_SIDES else PARTY_SIDES[0],
            sv.normalize_phone(f.get("phone", "")) if f.get("phone", "").strip() else "",
            f.get("email", "").strip().lower()[:160], f.get("notes", "").strip()[:1000])
    if act == "add":
        if vals[0]:
            top = db.query("SELECT COALESCE(MAX(sort), 0) AS m FROM wedding_party", one=True)["m"]
            pid = db.execute("INSERT INTO wedding_party (name, role, side, phone, email, notes, sort) VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
                             vals + (top + 1,))
            flash(f"Added {vals[0]}.")
        else:
            flash("Please enter a name.")
    elif act == "save" and pid:
        db.execute("UPDATE wedding_party SET name = ?, role = ?, side = ?, phone = ?, email = ?, notes = ? WHERE id = ?", vals + (pid,))
        flash("Saved.")
    elif act == "delete" and pid:
        db.execute("DELETE FROM wedding_party WHERE id = ?", (pid,))
        flash("Removed.")
        pid = None
    elif act in ("up", "down") and pid:
        row = db.query("SELECT side FROM wedding_party WHERE id = ?", (pid,), one=True)
        rows = db.query("SELECT id FROM wedding_party WHERE side = ? ORDER BY sort, id", (row["side"],)) if row else []
        ids = [r["id"] for r in rows]
        if pid in ids:
            i = ids.index(pid); j = i - 1 if act == "up" else i + 1
            if 0 <= j < len(ids):
                ids[i], ids[j] = ids[j], ids[i]
                allrows = db.query("SELECT id, side FROM wedding_party ORDER BY sort, id")
                order, k = [], 0
                for r in allrows:
                    if r["side"] == row["side"]:
                        order.append(ids[k]); k += 1
                    else:
                        order.append(r["id"])
                for n, x in enumerate(order):
                    db.execute("UPDATE wedding_party SET sort = ? WHERE id = ?", (n + 1, x))
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(ok=True, id=pid)
    return redirect(url_for("admin_party") + (f"#p{pid}" if pid else ""))


DOC_CATS = ["Contract", "Insurance", "Receipt", "Other"]


@app.get("/admin/documents")
@admin_required
def admin_documents():
    items = db.query("SELECT * FROM documents ORDER BY sort, id")
    return render_template("admin/documents.html", docs=items, cats=DOC_CATS)


@app.post("/admin/documents/upload")
@admin_required
def admin_documents_upload():
    f = request.files.get("file")
    if not f:
        return jsonify(ok=False, error="No file received."), 400
    try:
        data = f.read()
        token, mime = dx.save(data, f.mimetype or "")
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    except Exception:
        log.exception("document upload failed")
        return jsonify(ok=False, error="Upload failed. Please try again."), 500
    top = db.query("SELECT COALESCE(MAX(sort), 0) AS m FROM documents", one=True)["m"]
    title = dx.nice_title(f.filename)
    cat = "Floor plan" if request.form.get("category") == "Floor plan" else "Insurance" if "insurance" in title.lower() else "Contract" if "contract" in title.lower() else "Other"
    did = db.execute("INSERT INTO documents (token, title, category, filename, bytes, mime, sort, created_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                     (token, title, cat, (f.filename or "")[:160], len(data), mime, top + 1, db.now_iso()))
    return jsonify(ok=True, id=did)


@app.get("/admin/floor-plans")
@admin_required
def admin_floorplans():
    items = db.query("SELECT * FROM documents WHERE category = 'Floor plan' ORDER BY sort, id")
    return render_template("admin/floorplans.html", plans=items)


@app.get("/admin/documents/<int:did>/file")
@admin_required
def admin_document_file(did):
    d = db.query("SELECT * FROM documents WHERE id = ?", (did,), one=True) or abort(404)
    ext = dx.TYPES.get(d["mime"], "bin")
    name = re.sub(r"[^A-Za-z0-9 &()\-]+", "", d["title"]).strip() or "document"
    resp = send_file(io.BytesIO(dx.get(d["token"], d["mime"])), mimetype=d["mime"],
                     as_attachment=request.args.get("dl") == "1", download_name=f"{name}.{ext}")
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.post("/admin/documents/<int:did>")
@admin_required
def admin_document_edit(did):
    d = db.query("SELECT * FROM documents WHERE id = ?", (did,), one=True) or abort(404)
    act = request.form.get("action")
    if act == "delete":
        dx.delete(d["token"], d["mime"])
        db.execute("DELETE FROM documents WHERE id = ?", (did,))
        flash("Removed.")
        return redirect(url_for("admin_floorplans" if d["category"] == "Floor plan" else "admin_documents"))
    if act == "save":
        cat = request.form.get("category", "")
        if d["category"] == "Floor plan" and not cat:
            cat = "Floor plan"
        db.execute("UPDATE documents SET title = ?, vendor = ?, category = ?, notes = ? WHERE id = ?",
                   ((request.form.get("title", "").strip() or d["title"])[:120], request.form.get("vendor", "").strip()[:120],
                    cat if cat in DOC_CATS + ["Floor plan"] else d["category"],
                    request.form.get("notes", d["notes"]).strip()[:4000], did))
        flash("Saved.")
    elif act in ("up", "down"):
        rows = db.query("SELECT id FROM documents ORDER BY sort, id")
        i = next(n for n, r in enumerate(rows) if r["id"] == did)
        j = i - 1 if act == "up" else i + 1
        if 0 <= j < len(rows):
            rows[i], rows[j] = rows[j], rows[i]
            for n, r in enumerate(rows):
                db.execute("UPDATE documents SET sort = ? WHERE id = ?", (n + 1, r["id"]))
    back = "admin_floorplans" if d["category"] == "Floor plan" else "admin_documents"
    return redirect(url_for(back) + f"#d{did}")


@app.errorhandler(404)
def not_found(_e):
    return render_template("message.html", title="Page not found", text="That page doesn't exist."), 404


@app.errorhandler(400)
def bad_request(e):
    return render_template("message.html", title="Something went wrong", text=getattr(e, "description", "")), 400


if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))
