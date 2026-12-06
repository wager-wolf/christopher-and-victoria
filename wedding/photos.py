"""Photo gallery storage.

Each upload keeps the original file (for downloads) plus two web sizes: a small thumbnail for the
grid and a large version for viewing. Files live in Cloudflare R2 when it is configured, otherwise
in a local folder. A local cache keeps recently viewed files so R2 isn't asked every time.
"""
import io
import os
import secrets

from PIL import Image, ImageOps

from . import r2

LOCAL = os.environ.get("PHOTO_DIR", os.path.join(os.path.dirname(os.path.dirname(__file__)), "photo-store"))
CACHE = os.environ.get("PHOTO_CACHE", "/tmp/wedding-photo-cache")
PREFIX = "wedding/photos"
SIZES = {"thumb": 640, "large": 2000}
TYPES = {"JPEG": ("image/jpeg", "jpg"), "PNG": ("image/png", "png"), "WEBP": ("image/webp", "webp")}
Image.MAX_IMAGE_PIXELS = 120_000_000


def _key(token, kind, ext="jpg"):
    return f"{PREFIX}/{token}/{kind}.{ext}"


def _put(key, data, mime):
    if r2.ENABLED:
        r2.put_object(key, data, mime)
    else:
        path = os.path.join(LOCAL, key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)


def get(key):
    cached = os.path.join(CACHE, key)
    if os.path.exists(cached):
        with open(cached, "rb") as f:
            return f.read()
    if r2.ENABLED:
        data = r2.get_object(key)
    else:
        with open(os.path.join(LOCAL, key), "rb") as f:
            data = f.read()
    try:
        os.makedirs(os.path.dirname(cached), exist_ok=True)
        with open(cached, "wb") as f:
            f.write(data)
    except OSError:
        pass
    return data


def delete(token, ext):
    for key in [_key(token, "thumb"), _key(token, "large"), _key(token, "original", ext)]:
        try:
            if r2.ENABLED:
                r2.trash_object(key)  # kept 30 days in case it was a mistake
            else:
                os.remove(os.path.join(LOCAL, key))
        except (OSError, FileNotFoundError):
            pass
        try:
            os.remove(os.path.join(CACHE, key))
        except OSError:
            pass


def save(raw):
    """Store an uploaded image. Returns its details, or raises ValueError if it isn't a usable photo."""
    try:
        img = Image.open(io.BytesIO(raw))
        fmt = img.format
        img.load()
    except Exception:
        raise ValueError("That file isn't a photo we can read. Use JPG, PNG or WebP.")
    if fmt not in TYPES:
        raise ValueError("Please upload JPG, PNG or WebP photos. (iPhone HEIC photos: share them as JPG.)")
    mime, ext = TYPES[fmt]
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img.convert("RGBA"), mask=img.convert("RGBA").split()[-1])
        img = bg
    elif img.mode == "L":
        img = img.convert("RGB")
    token = secrets.token_urlsafe(12)
    _put(_key(token, "original", ext), raw, mime)
    for kind, size in SIZES.items():
        copy = img.copy()
        copy.thumbnail((size, size), Image.LANCZOS)
        buf = io.BytesIO()
        copy.save(buf, "JPEG", quality=84 if kind == "thumb" else 88, optimize=True, progressive=True)
        _put(_key(token, kind), buf.getvalue(), "image/jpeg")
    return {"token": token, "width": img.width, "height": img.height, "bytes": len(raw), "mime": mime, "ext": ext}


def ext_for(mime):
    return next((e for m, e in TYPES.values() if m == mime), "jpg")


def key_for(photo, kind):
    return _key(photo["token"], kind, ext_for(photo["mime"]) if kind == "original" else "jpg")
