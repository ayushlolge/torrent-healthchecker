# VERSION: 0.2
"""qBittorrent search engine for public Debian installer torrents."""
import re
import time
from html.parser import HTMLParser
from urllib.parse import unquote_plus, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from novaprinter import prettyPrinter

INDEX = "https://cdimage.debian.org/debian-cd/current/amd64/bt-cd/"
_ALLOWED_HOST = "cdimage.debian.org"
_ALLOWED_PREFIX = "/debian-cd/current/amd64/bt-cd/"
_MAX_LINKS = 1000
_DEADLINE_SECONDS = 8.0


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Listing(HTMLParser):
    def __init__(self):
        super().__init__()
        self.files = []
        self._seen = set()

    def handle_starttag(self, tag, attrs):
        if len(self.files) >= _MAX_LINKS:
            return
        href = dict(attrs).get("href") or ""
        if tag == "a" and re.fullmatch(r"[A-Za-z0-9._+-]+\.iso\.torrent", href):
            if href not in self._seen:
                self._seen.add(href)
                self.files.append(href)


def _validate_index_url(url):
    if not isinstance(url, str) or not url.startswith(INDEX):
        raise ValueError("Refusing to fetch URL outside allowed Debian directory")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch in (" ", "\t") for ch in url) or "#" in url:
        raise ValueError("URL contains disallowed characters")
    parsed = urlsplit(url)
    if (
        parsed.scheme.lower() != "https"
        or parsed.hostname != _ALLOWED_HOST
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment != ""
        or not parsed.path.startswith(_ALLOWED_PREFIX)
    ):
        raise ValueError("Refusing to fetch URL outside allowed Debian directory")


def fetch(url, limit, deadline_seconds=_DEADLINE_SECONDS):
    _validate_index_url(url)
    deadline = time.monotonic() + deadline_seconds
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Source fetch exceeded deadline")
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    data = bytearray()
    with opener.open(url, timeout=min(5.0, remaining)) as response:
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError("Source fetch exceeded deadline")
            chunk = response.read(min(16384, limit + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError("Source exceeded size limit")
    return bytes(data)


class healthchecker:
    url = "https://cdimage.debian.org"
    name = "Torrent HealthChecker (Debian)"
    supported_categories = {"all": "all", "software": "software"}

    def search(self, what, cat="all"):
        listing = Listing()
        listing.feed(fetch(INDEX, 256 << 10).decode("utf-8", errors="replace"))
        terms = unquote_plus(what).lower().split()
        files = sorted(f for f in listing.files if all(t in f.lower() for t in terms))[:5]
        for filename in files:
            prettyPrinter(dict(link=INDEX + filename, name=filename[:-8], size=-1, seeds=-1,
                               leech=-1, engine_url=self.url, desc_link=INDEX, pub_date=-1))


