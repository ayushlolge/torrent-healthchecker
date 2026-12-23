# VERSION: 0.2
"""qBittorrent search engine for public Debian installer torrents."""
import re
from html.parser import HTMLParser
from urllib.parse import unquote_plus
from urllib.request import urlopen

from novaprinter import prettyPrinter

INDEX = "https://cdimage.debian.org/debian-cd/current/amd64/bt-cd/"


class Listing(HTMLParser):
    def __init__(self):
        super().__init__()
        self.files = []

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href") or ""
        if tag == "a" and re.fullmatch(r"[A-Za-z0-9._+-]+\.iso\.torrent", href):
            if href not in self.files:
                self.files.append(href)


def fetch(url, limit):
    with urlopen(url, timeout=5) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Source exceeded size limit")
    return data


class healthchecker:
    url = "https://cdimage.debian.org"
    name = "Torrent HealthChecker (Debian)"
    supported_categories = {"all": "all", "software": "software"}

    def search(self, what, cat="all"):
        listing = Listing()
        listing.feed(fetch(INDEX, 256 << 10).decode())
        terms = unquote_plus(what).lower().split()
        files = sorted(f for f in listing.files if all(t in f.lower() for t in terms))[:5]
        for filename in files:
            prettyPrinter(dict(link=INDEX + filename, name=filename[:-8], size=-1, seeds=-1,
                               leech=-1, engine_url=self.url, desc_link=INDEX, pub_date=-1))


