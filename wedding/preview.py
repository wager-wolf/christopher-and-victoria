"""Fetch a product page and pull out a title, image and price for the registry.

Works with any store that publishes Open Graph / schema.org tags, with extra handling
for Amazon pages. If a store blocks the request, the admin simply fills the fields in by hand.
"""
import html
import ipaddress
import json
import re
import socket
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")


def _public_host(url):
    """Only fetch public web addresses (never the server's own network)."""
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    try:
        for info in socket.getaddrinfo(p.hostname, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
    except (socket.gaierror, ValueError):
        return False
    return True


def store_name(url):
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    host = re.sub(r"^(www|smile|m)\.", "", host)
    known = {"amazon.com": "Amazon", "amzn.to": "Amazon", "a.co": "Amazon", "target.com": "Target",
             "walmart.com": "Walmart", "crateandbarrel.com": "Crate & Barrel", "williams-sonoma.com": "Williams Sonoma",
             "potterybarn.com": "Pottery Barn", "wayfair.com": "Wayfair", "bedbathandbeyond.com": "Bed Bath & Beyond",
             "etsy.com": "Etsy", "kohls.com": "Kohl's", "macys.com": "Macy's", "homedepot.com": "The Home Depot",
             "lowes.com": "Lowe's", "costco.com": "Costco", "anthropologie.com": "Anthropologie", "zola.com": "Zola"}
    for k, v in known.items():
        if host == k or host.endswith("." + k):
            return v
    return host.split(".")[-2].capitalize() if host.count(".") >= 1 else host


def _meta(page, *names):
    for n in names:
        for pat in (rf'<meta[^>]+(?:property|name|itemprop)=["\']{re.escape(n)}["\'][^>]*content=["\']([^"\']+)["\']',
                    rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name|itemprop)=["\']{re.escape(n)}["\']'):
            m = re.search(pat, page, re.I)
            if m and m.group(1).strip():
                return html.unescape(m.group(1).strip())
    return ""


def _jsonld_product(page):
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for it in items:
            if isinstance(it, dict) and "Product" in str(it.get("@type", "")):
                img = it.get("image")
                if isinstance(img, list):
                    img = img[0] if img else ""
                if isinstance(img, dict):
                    img = img.get("url", "")
                offers = it.get("offers") or {}
                if isinstance(offers, list):
                    offers = offers[0] if offers else {}
                price = offers.get("price") or offers.get("lowPrice") or ""
                return {"title": it.get("name", ""), "image": img or "", "price": str(price)}
    return {}


def _money(v):
    v = (v or "").strip()
    if not v:
        return ""
    m = re.search(r"\d[\d,]*(?:\.\d{1,2})?", v)
    if not m:
        return ""
    num = m.group(0).replace(",", "")
    try:
        return f"${float(num):,.2f}"
    except ValueError:
        return ""


def _amazon_fallback(url):
    """Amazon blocks most server requests; recover a clean link and a readable name from the URL itself."""
    p = urllib.parse.urlparse(url)
    m = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", p.path)
    asin = m.group(1) if m else ""
    slug = ""
    m = re.match(r"^/([^/]+)/(?:dp|gp/product)/", p.path)
    if m and m.group(1) not in ("dp", "gp"):
        slug = urllib.parse.unquote(m.group(1)).replace("-", " ").strip()
    clean = f"https://www.amazon.com/dp/{asin}" if asin else url
    return clean, slug


def fetch(url):
    """Return {title, image, price, store, url, ok, blocked}. Never raises."""
    url = (url or "").strip()
    out = {"url": url, "title": "", "image": "", "price": "", "store": store_name(url), "ok": False, "blocked": False}
    if out["store"] == "Amazon":
        clean, slug = _amazon_fallback(url)
        out.update(url=clean, title=slug)
    if not _public_host(url):
        return out
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
                                                   "Accept": "text/html,application/xhtml+xml"})
        with urllib.request.urlopen(req, timeout=10) as r:
            final = r.geturl()
            if not _public_host(final):
                return out
            page = r.read(2_000_000).decode(r.headers.get_content_charset() or "utf-8", errors="replace")
    except Exception:
        out["blocked"] = out["store"] == "Amazon"
        return out
    if out["store"] == "Amazon" and ('id="productTitle"' not in page or "captcha" in page.lower()):
        out["blocked"] = True  # robot check page, not the product
        return out
    out["url"] = final or url
    out["store"] = store_name(out["url"])
    ld = _jsonld_product(page)
    title = ld.get("title") or _meta(page, "og:title", "twitter:title")
    image = ld.get("image") or _meta(page, "og:image", "og:image:secure_url", "twitter:image")
    price = ld.get("price") or _meta(page, "product:price:amount", "og:price:amount", "price")
    if "amazon." in out["url"] or "Amazon" == out["store"]:  # Amazon keeps the good stuff in the page body
        m = re.search(r'id="productTitle"[^>]*>\s*([^<]+?)\s*<', page)
        title = title or (html.unescape(m.group(1)) if m else "")
        m = re.search(r'data-old-hires="([^"]+)"', page) or re.search(r'"hiRes":"([^"]+)"', page) \
            or re.search(r'id="landingImage"[^>]+src="([^"]+)"', page)
        image = image or (m.group(1) if m else "")
        m = re.search(r'<span class="a-offscreen">\s*([^<]+)<', page)
        price = price or (m.group(1) if m else "")
    if not title:
        m = re.search(r"<title[^>]*>([^<]+)</title>", page, re.I)
        title = html.unescape(m.group(1)).strip() if m else ""
    title = re.sub(r"\s*[:|\-–]\s*(Amazon\.com|Target|Walmart\.com).*$", "", title).strip()
    title = re.sub(r"^Amazon\.com\s*:\s*", "", title).strip()
    if image.startswith("//"):
        image = "https:" + image
    out.update(title=title[:200], image=image if image.startswith("https://") else "", price=_money(price))
    out["ok"] = bool(title or image)
    return out
