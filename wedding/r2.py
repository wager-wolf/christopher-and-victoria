"""Keep the SQLite database file safe in Cloudflare R2.

The app runs on a host whose disk is wiped on restart (e.g. Render's free tier). On startup the
latest copy of the database is downloaded from R2; after every change a consistent snapshot is
uploaded back. A dated backup copy is also kept once per day.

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
_last_backup_day = None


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


def _request(method, obj, data=b"", content_type="application/octet-stream"):
    host = f"{ACCOUNT}.r2.cloudflarestorage.com"
    path = "/" + urllib.parse.quote(f"{BUCKET}/{obj}")
    payload_hash = hashlib.sha256(data).hexdigest()
    amz_date = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    extra = {"content-type": content_type} if method == "PUT" else {}
    auth = sign_request(method, host, path, extra, payload_hash, amz_date, "auto")
    req = urllib.request.Request(f"https://{host}{path}", data=data if method == "PUT" else None, method=method,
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


def upload(db_path):
    """Upload a consistent snapshot of the database to R2 (plus one dated backup per day)."""
    global _last_backup_day
    if not ENABLED:
        return
    with _lock:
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
                data = fh.read()
            _request("PUT", OBJECT, data)
            today = dt.date.today().isoformat()
            if _last_backup_day != today:
                _request("PUT", f"{OBJECT.rsplit('/', 1)[0]}/backups/wedding-{today}.db", data)
                _last_backup_day = today
        except Exception as e:  # never break a guest's RSVP because of a backup hiccup
            log.error("R2: upload failed: %s", e)
        finally:
            os.unlink(tmp)
