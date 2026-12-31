"""Wedding contracts and documents (admin only).

Files live in Cloudflare R2 when it is configured (same bucket as the photos and database backups),
otherwise in a local folder. They are never served without an admin session.
"""
import os
import re
import secrets

from . import r2
from . import photos as ph

PREFIX = "wedding/docs"
TYPES = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png",
         "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx"}
MAX_BYTES = 40 * 1024 * 1024


def kind_of(data, mime):
    if data[:5] == b"%PDF-":
        return "application/pdf"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:2] == b"PK" and mime in TYPES:
        return mime
    return None


def key_for(token, mime):
    return f"{PREFIX}/{token}.{TYPES.get(mime, 'bin')}"


def save(data, mime):
    if len(data) > MAX_BYTES:
        raise ValueError("That file is over 40 MB.")
    mime = kind_of(data, mime)
    if not mime:
        raise ValueError("Please upload a PDF, JPG, PNG or Word file.")
    token = secrets.token_urlsafe(12)
    ph._put(key_for(token, mime), data, mime)
    return token, mime


def get(token, mime):
    return ph.get(key_for(token, mime))


def delete(token, mime):
    key = key_for(token, mime)
    try:
        if r2.ENABLED:
            r2.trash_object(key)  # kept 30 days in case it was a mistake
        else:
            os.remove(os.path.join(ph.LOCAL, key))
    except (OSError, FileNotFoundError):
        pass
    try:
        os.remove(os.path.join(ph.CACHE, key))
    except OSError:
        pass


def nice_title(filename):
    name = os.path.splitext(os.path.basename(filename or ""))[0]
    name = re.sub(r"^[0-9a-f]{8}-", "", name)
    name = re.sub(r"[_\-]+", " ", name).strip()
    name = re.sub(r"^Floor Plan \d+ ", "", name)
    name = re.sub(r"\bCOI\b", "Certificate of Insurance", name)
    name = re.sub(r"\bVenueCaterer\b", "Venue & Caterer", name)
    return name[:120] or "Document"
