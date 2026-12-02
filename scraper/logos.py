"""Finds a sharp, square logo for each brand.

Most brand sites publish an app-style icon for phones' home screens (the "apple-touch-icon",
usually 180x180 px) and often bigger PNG icons too. Those look far better in the app's logo
tiles than a stretched 16-32 px favicon. For every offer this module:

  1. reads the brand's homepage and collects the icons it declares,
  2. also tries the standard /apple-touch-icon.png address,
  3. downloads candidates (largest first) and keeps the first that is really an image
     at least MIN_SIZE px on its shorter side,
  4. if the site gave nothing usable, asks Apple's public App Store search API for the
     brand's iPhone app and uses its 512 px icon, but only when the app's name or developer
     matches the brand's website name.

Results are cached per domain in docs/logo-cache.json and re-checked every CACHE_DAYS days,
so the daily run only visits a brand's site about once a month. Brands with no icon found
are retried after RETRY_DAYS.
"""
from __future__ import annotations

import io
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup

import parsers

log = logging.getLogger("scraper")

MIN_SIZE = 120          # px; below this a logo looks soft on an iPhone screen
CACHE_DAYS = 30
RETRY_DAYS = 7          # brands where nothing was found get another try sooner
LOOKUP_VERSION = 2      # bump when the lookup gets smarter, so past misses are retried
APP_STORE_SEARCH = "https://itunes.apple.com/search?entity=software&country=us&limit=8&term="
APP_STORE_GAP = 3.5     # seconds between App Store searches (Apple allows about 20 a minute)
MAX_LOOKUPS_PER_RUN = 250
MAX_ICON_BYTES = 2_000_000


def declared_size(link) -> int:
    """The biggest size in a <link sizes="..."> attribute, 0 if unknown."""
    sizes = (link.get("sizes") or "").lower()
    if sizes == "any":
        return 512          # usually an SVG; scalable
    nums = [int(a) for a, _ in re.findall(r"(\d+)x(\d+)", sizes)]
    return max(nums) if nums else 0


def icon_candidates(html: str, base: str) -> list[str]:
    """Icon URLs a homepage declares, best first (big apple-touch-icons and PNGs, then the rest)."""
    soup = BeautifulSoup(html, "lxml")
    scored = []
    for link in soup.find_all("link", href=True):
        rel = " ".join(link.get("rel") or []).lower()
        if "icon" not in rel or "mask-icon" in rel:
            continue
        href = link["href"].strip()
        if not href or href.startswith("data:"):
            continue
        size = declared_size(link)
        if "apple-touch-icon" in rel and size == 0:
            size = 180      # Apple's default size when none is given
        url = urljoin(base, href)
        if url.lower().split("?")[0].endswith(".svg"):
            continue        # SwiftUI's image loader can't draw SVG
        scored.append((size, url))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    seen, out = set(), []
    for size, url in scored:
        if url not in seen and (size == 0 or size >= MIN_SIZE):
            seen.add(url)
            out.append(url)
    return out


def image_size(data: bytes) -> tuple[int, int] | None:
    try:
        from PIL import Image
    except ImportError:     # Pillow missing: trust the declared size
        return (MIN_SIZE, MIN_SIZE)
    try:
        with Image.open(io.BytesIO(data)) as img:
            return img.size  # for .ico files Pillow opens the largest size inside
    except Exception:
        return None


class LogoFinder:
    def __init__(self, fetcher, cache_path: Path, now: datetime):
        self.fetcher = fetcher
        self.cache_path = cache_path
        self.now = now
        self.lookups = 0
        self._last_app_store = 0.0
        try:
            self.cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            self.cache = {}

    def save(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(self.cache, indent=1, sort_keys=True) + "\n", encoding="utf-8")

    def _fresh(self, entry: dict) -> bool:
        try:
            checked = datetime.strptime(entry["checked"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            return False
        if entry.get("url") is None:
            if entry.get("v", 1) < LOOKUP_VERSION:
                return False    # an older, simpler lookup missed it: try again now
            return self.now - checked < timedelta(days=RETRY_DAYS)
        return self.now - checked < timedelta(days=CACHE_DAYS)

    def logo_for(self, site_url: str, brand: str = "") -> str | None:
        """A sharp icon URL for the brand behind site_url, or None."""
        host = urlparse(site_url).hostname
        if not host:
            return None
        domain = parsers.base_domain(host)
        if domain in parsers.NOT_A_BRAND_HOST:
            return None
        entry = self.cache.get(domain)
        if entry and self._fresh(entry):
            return entry.get("url")
        if self.lookups >= MAX_LOOKUPS_PER_RUN:
            return entry.get("url") if entry else None   # stale or unknown: try again tomorrow
        self.lookups += 1
        url = self._look_up(domain) or self._app_store_icon(domain, brand)
        self.cache[domain] = {"url": url, "checked": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                              "v": LOOKUP_VERSION}
        return url

    def _look_up(self, domain: str) -> str | None:
        home = f"https://www.{domain}/"
        candidates = []
        try:
            candidates = icon_candidates(self.fetcher.get(home), home)
        except Exception as exc:  # noqa: BLE001 - any failure just means no icon from the page
            log.debug("  %s homepage: %s", domain, exc)
        candidates.append(f"https://www.{domain}/apple-touch-icon.png")
        for url in candidates[:4]:
            try:
                data, content_type = self.fetcher.get_bytes(url, max_bytes=MAX_ICON_BYTES)
            except Exception as exc:  # noqa: BLE001
                log.debug("  %s: %s", url, exc)
                continue
            if content_type and not content_type.startswith("image/"):
                continue
            size = image_size(data)
            if size and min(size) >= MIN_SIZE:
                return url
        return None


    def _app_store_icon(self, domain: str, brand: str) -> str | None:
        """The 512 px icon of the brand's iPhone app, if one clearly belongs to the brand."""
        if getattr(self.fetcher, "offline", False):
            return None     # test runs read saved pages; there is no App Store to ask
        term = brand or domain.split(".")[0]
        wait = APP_STORE_GAP - (time.monotonic() - self._last_app_store)
        if wait > 0:
            time.sleep(wait)
        self._last_app_store = time.monotonic()
        try:
            results = json.loads(self.fetcher.get(APP_STORE_SEARCH + quote(term))).get("results", [])
        except Exception as exc:  # noqa: BLE001
            log.debug("  App Store search for %s: %s", term, exc)
            return None
        return pick_app_icon(results, domain, brand)


def squash(text: str) -> str:
    """Lowercase letters and digits only: "Chick-fil-A, Inc." -> "chickfilainc"."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def pick_app_icon(results: list[dict], domain: str, brand: str) -> str | None:
    """First App Store result whose name or developer contains the site's name
    (dropbox.com -> "dropbox") or, failing that, whose developer contains the brand name."""
    site = squash(domain.split(".")[0])
    name = squash(brand)
    for app in results:
        icon = app.get("artworkUrl512")
        if not icon:
            continue
        title = squash(app.get("trackName", ""))
        developer = squash(app.get("artistName", "") + app.get("sellerName", ""))
        if len(site) >= 3 and (site in title or site in developer):
            return icon
        if len(name) >= 4 and name in developer:
            return icon
    return None


def upgrade_logos(offers: list[dict], finder: LogoFinder) -> int:
    """Swaps in a sharp brand icon wherever one exists. Returns how many offers changed."""
    changed = 0
    for offer in offers:
        sharp = finder.logo_for(offer["signUpURL"], offer.get("name", ""))
        if sharp and offer.get("logoURL") != sharp:
            offer["logoURL"] = sharp
            changed += 1
    return changed
