"""Keep the SQLite database file safe in Cloudflare R2.

The app runs on a host whose disk is wiped on restart (e.g. Render's free tier). On startup the
latest copy of the database is downloaded from R2; after every change a consistent snapshot is
uploaded back. Backups (kept 30 days, then removed automatically):
  * an hourly copy for every hour in which something changed,
  * an extra copy taken right before anything is deleted, imported or restored,
  * deleted photos are moved to a trash folder instead of being erased.

Requests are signed with AWS Signature V4 using only the standard library.
"""
import datetime as dt
import hashlib
import hmac
import logging
import os
import sqlite3
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("wedding")

ACCOUNT = os.environ.get("R2_ACCOUNT_ID", "")
KEY_ID = os.environ.get("R2_ACCESS_KEY_ID", "")
SECRET = os.environ.get("R2_SECRET_ACCESS_KEY", "")
BUCKET = os.environ.get("R2_BUCKET", "")
OBJECT = os.environ.get("R2_OBJECT", "wedding/wedding.db")
ENABLED = bool(ACCOUNT and KEY_ID and SECRET and BUCKET)

_lock = threading.Lock()
_last_backup_hour = None
_last_prune_day = None
KEEP_DAYS = 30
PREFIX = OBJECT.rsplit("/", 1)[0] if "/" in OBJECT else ""
BACKUPS = (PREFIX + "/" if PREFIX else "") + "backups/"
TRASH = (PREFIX + "/" if PREFIX else "") + "trash/"


def _sign(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sign_request(method, host, path, headers, payload_hash, amz_date, region, service="s3",
                 key_id=None, secret=None, query=""):
    """Return the Authorization header value (AWS SigV4)."""
    key_id = key_id or KEY_ID
    secret = secret or SECRET
    datestamp = amz_date[:8]
    all_headers = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    all_headers.update({k.lower(): v for k, v in headers.items()})
    signed = ";".join(sorted(all_headers))
    canonical_headers = "".join(f"{k}:{str(all_headers[k]).strip()}\n" for k in sorted(all_headers))
    canonical = "\n".join([method, path, query, canonical_headers, signed, payload_hash])
    scope = f"{datestamp}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = _sign(_sign(_sign(_sign(("AWS4" + secret).encode(), datestamp), region), service), "aws4_request")
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, SignedHeaders={signed}, Signature={signature}"


def _request(method, obj, data=b"", content_type="application/octet-stream", params=None):
    host = f"{ACCOUNT}.r2.cloudflarestorage.com"
    path = "/" + urllib.parse.quote(f"{BUCKET}/{obj}" if obj else BUCKET)
    query = "&".join(f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(str(v), safe='')}"
                     for k, v in sorted((params or {}).items()))
    payload_hash = hashlib.sha256(data).hexdigest()
    amz_date = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    extra = {"content-type": content_type} if method == "PUT" else {}
    auth = sign_request(method, host, path, extra, payload_hash, amz_date, "auto", query=query)
    req = urllib.request.Request(f"https://{host}{path}" + (f"?{query}" if query else ""), data=data if method == "PUT" else None, method=method,
                                 headers={**extra, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date,
                                          "Authorization": auth})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def put_object(obj, data, content_type):
    _request("PUT", obj, data, content_type)


def get_object(obj):
    return _request("GET", obj)


def delete_object(obj):
    try:
        _request("DELETE", obj)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise


def download(dest):
    """Fetch the database from R2 into dest. Returns True if a copy existed."""
    if not ENABLED:
        return False
    try:
        data = _request("GET", OBJECT)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            log.warning("R2: no saved database yet, starting fresh.")
            return False
        raise
    with open(dest, "wb") as fh:
        fh.write(data)
    log.info("R2: restored database (%d bytes).", len(data))
    return True


def _snapshot_bytes(db_path):
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(tmp)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        with open(tmp, "rb") as fh:
            return fh.read()
    finally:
        os.unlink(tmp)


def _stamp():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")


def upload(db_path):
    """Upload the live database to R2, plus an hourly backup copy, and tidy backups older than 30 days."""
    global _last_backup_hour, _last_prune_day
    if not ENABLED:
        return
    with _lock:
        try:
            data = _snapshot_bytes(db_path)
            _request("PUT", OBJECT, data)
            hour = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H")
            if _last_backup_hour != hour:
                _request("PUT", f"{BACKUPS}wedding-{hour}00Z.db", data)
                _last_backup_hour = hour
        except Exception as e:  # never break a guest's RSVP because of a backup hiccup
            log.error("R2: upload failed: %s", e)
    today = dt.date.today()
    if _last_prune_day != today:
        _last_prune_day = today
        threading.Thread(target=prune, daemon=True).start()


def snapshot(db_path, reason):
    """Save an extra backup right before something risky (a delete, import or restore)."""
    if not ENABLED or not db_path:
        return
    try:
        with _lock:
            data = _snapshot_bytes(db_path)
        safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in reason)[:40]
        _request("PUT", f"{BACKUPS}wedding-{_stamp()}-before-{safe}.db", data)
    except Exception as e:
        log.error("R2: snapshot failed: %s", e)


def list_objects(prefix):
    """All objects under prefix: [{key, size, modified}] (follows pagination)."""
    import xml.etree.ElementTree as ET
    out, token = [], None
    while True:
        params = {"list-type": "2", "prefix": prefix}
        if token:
            params["continuation-token"] = token
        root = ET.fromstring(_request("GET", "", params=params))
        ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
        for c in root.findall(f"{ns}Contents"):
            out.append({"key": c.findtext(f"{ns}Key"), "size": int(c.findtext(f"{ns}Size") or 0),
                        "modified": c.findtext(f"{ns}LastModified") or ""})
        if (root.findtext(f"{ns}IsTruncated") or "").lower() == "true":
            token = root.findtext(f"{ns}NextContinuationToken")
        else:
            return out


def backups():
    if not ENABLED:
        return []
    items = [o for o in list_objects(BACKUPS) if o["key"].endswith(".db")]
    return sorted(items, key=lambda o: o["modified"], reverse=True)


def prune(days=KEEP_DAYS):
    """Remove backups and trashed photos older than `days` days."""
    if not ENABLED:
        return
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        for prefix in (BACKUPS, TRASH):
            for o in list_objects(prefix):
                if o["modified"] and o["modified"][:19] < cutoff:
                    delete_object(o["key"])
    except Exception as e:
        log.error("R2: prune failed: %s", e)


def trash_object(obj):
    """Move an object into the trash folder (kept 30 days) instead of erasing it."""
    try:
        data = _request("GET", obj)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return
        raise
    _request("PUT", f"{TRASH}{dt.date.today().isoformat()}/{obj}", data)
    delete_object(obj)


def restore(db_path, key):
    """Replace the live database with a backup (after saving a copy of the current one)."""
    snapshot(db_path, "restore")
    data = _request("GET", key)
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
        src = sqlite3.connect(tmp)
        src.execute("PRAGMA integrity_check")
        dst = sqlite3.connect(db_path)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
    finally:
        os.unlink(tmp)
    upload(db_path)
