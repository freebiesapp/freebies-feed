"""Facts about each brand's iPhone app, from Apple's public search API (no key needed).

For every offer this finds the app that clearly belongs to the brand and keeps its name, category,
star rating, App Store link, icon, and a short summary plus up to six feature lines taken from the
developer's App Store description. The app labels that text as coming from the App Store.

Offers whose only link is a listing page are looked up by brand name instead, so they can link
to the App Store. Results are cached in docs/app-cache.json (30 days, misses 7 days).
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

from bs4 import BeautifulSoup

import parsers

log = logging.getLogger("scraper")

SEARCH_URL = "https://itunes.apple.com/search?entity=software&country=us&limit=8&term="
SEARCH_GAP = 3.5            # seconds between searches; Apple allows about 20 a minute
CACHE_DAYS = 30
RETRY_DAYS = 7
MAX_LOOKUPS_PER_RUN = 250
MAX_FEATURES = 6
CACHE_VERSION = 2           # bump to make every cached app look itself up again


def squash(text: str) -> str:
    """Lowercase letters and digits only: "Chick-fil-A, Inc." -> "chickfilainc"."""
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def pick_app(results: list[dict], domain: str, brand: str) -> dict | None:
    """First result whose name or developer contains the site's name (dropbox.com -> "dropbox"),
    or failing that whose developer contains the brand name. Anything else is a different app."""
    site = squash(domain.split(".")[0])
    name = squash(brand)
    for app in results:
        title = squash(app.get("trackName", ""))
        developer = squash(app.get("artistName", "") + app.get("sellerName", ""))
        if len(site) >= 3 and (site in title or site in developer):
            return app
        if len(name) >= 4 and name in developer:
            return app
    return None


class AppStore:
    """App Store searches with a polite gap between them, each term asked at most once per run."""

    def __init__(self, fetcher):
        self.fetcher = fetcher
        self._last = 0.0
        self._memo: dict[str, list[dict]] = {}

    def search(self, term: str) -> list[dict]:
        if getattr(self.fetcher, "offline", False) or not term:
            return []           # test runs read saved pages; there is no App Store to ask
        if term in self._memo:
            return self._memo[term]
        wait = SEARCH_GAP - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        try:
            results = json.loads(self.fetcher.get(SEARCH_URL + quote(term))).get("results", [])
        except Exception as exc:  # noqa: BLE001 - a failed search just means no data
            log.debug("  App Store search for %s: %s", term, exc)
            results = []
        self._memo[term] = results
        return results

    def find_by_brand(self, brand: str) -> dict | None:
        """For offers whose only link is a listing page: the app whose name starts with the brand."""
        name = squash(brand)
        if len(name) < 4:
            return None
        for app in self.search(brand):
            if squash(app.get("trackName", "")).startswith(name) or name in squash(app.get("artistName", "")):
                return app
        return None

    def find(self, site_url: str, brand: str) -> dict | None:
        host = urlparse(site_url).hostname or ""
        domain = parsers.base_domain(host) if host else ""
        if not domain or domain in parsers.NOT_A_BRAND_HOST:
            return None
        return pick_app(self.search(brand or domain.split(".")[0]), domain, brand)


# ---------------------------------------------------------------------------
# Turning a description into a summary and a feature list
# ---------------------------------------------------------------------------

_BULLET = re.compile(r"^\s*(?:[•\-–—*★☆✓✔✅►▶▸·◆◇■□●○❖➤→]|\d{1,2}[.)])\s*(.+)$")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _tidy(text: str) -> str:
    text = parsers.clean(text).strip(" :;,-–—")
    text = re.sub(r"[.;,]+$", "", text)
    return text[:1].upper() + text[1:]


def extract_features(description: str) -> list[str]:
    """Up to MAX_FEATURES short feature lines from an App Store description's bullet points."""
    features, seen = [], set()
    for line in (description or "").splitlines():
        m = _BULLET.match(line)
        if not m:
            continue
        item = _tidy(m.group(1))
        # Skip legal lines, links and fragments; keep real features of a readable length.
        if not 8 <= len(item) <= 140 or re.search(r"https?://|terms|privacy|subscription|auto-renew|cancel", item, re.I):
            continue
        key = squash(item)
        if key in seen:
            continue
        seen.add(key)
        features.append(item)
        if len(features) == MAX_FEATURES:
            break
    return features


def extract_summary(description: str, limit: int = 240) -> str | None:
    """The first sentence or two of the description, skipping headings and bullet lines."""
    for paragraph in re.split(r"\n\s*\n", description or ""):
        lines = [l for l in paragraph.splitlines() if l.strip() and not _BULLET.match(l)]
        text = parsers.clean(" ".join(lines))
        if len(text) < 40 or text.isupper():
            continue
        summary = ""
        for sentence in _SENTENCE_END.split(text):
            if summary and len(summary) + len(sentence) + 1 > limit:
                break
            summary = f"{summary} {sentence}".strip()
        return summary[:limit].rstrip() if summary else None
    return None


def about_from_app(app: dict) -> dict:
    """Name, category, rating, link and icon, plus a short summary and feature lines from the
    App Store description (shown in the app under "Description from the App Store")."""
    description = app.get("description", "")
    about = {
        "appName": app.get("trackName"),
        "genre": app.get("primaryGenreName"),
        "summary": extract_summary(description),
        "features": extract_features(description),
        "iconURL": app.get("artworkUrl512") or app.get("artworkUrl100"),
    }
    if app.get("averageUserRating"):
        about["rating"] = round(float(app["averageUserRating"]), 1)
        about["ratingCount"] = int(app.get("userRatingCount") or 0)
    if app.get("trackViewUrl"):
        about["appStoreURL"] = app["trackViewUrl"].split("?")[0]
    about["source"] = "App Store"
    return {k: v for k, v in about.items() if v not in (None, "", [])}


# ---------------------------------------------------------------------------
# The brand's own website, for brands without an app
# ---------------------------------------------------------------------------

_BENEFIT_HEADING = re.compile(
    r"benefit|perk|feature|reward|why (join|choose|sign|us)|what you get|what.s included|member|how it works", re.I)
_JUNK = re.compile(r"cookie|privacy|terms|sign in|log ?in|download|copyright|©|all rights|javascript", re.I)


def page_summary(soup) -> str | None:
    for attrs in ({"property": "og:description"}, {"name": "description"}, {"name": "twitter:description"}):
        tag = soup.find("meta", attrs=attrs)
        text = parsers.clean(tag.get("content")) if tag else ""
        if len(text) >= 30 and not _JUNK.search(text[:40]):
            return text[:240].rsplit(" ", 1)[0] + "…" if len(text) > 240 else text
    return None


def page_features(soup) -> list[str]:
    """List items under the first heading that sounds like a list of benefits."""
    for heading in soup.find_all(["h1", "h2", "h3", "h4"]):
        if not _BENEFIT_HEADING.search(parsers.clean(heading.get_text())):
            continue
        items = []
        for sib in heading.find_all_next():
            if sib.name in ("h1", "h2", "h3") and sib is not heading:
                break
            if sib.name != "li":
                continue
            text = _tidy(sib.get_text(" "))
            if 8 <= len(text) <= 120 and len(text.split()) >= 2 and not _JUNK.search(text) \
                    and squash(text) not in {squash(i) for i in items}:
                items.append(text)
            if len(items) == MAX_FEATURES:
                break
        if len(items) >= 2:
            return items
    return []


def about_from_page(html: str, url: str) -> dict | None:
    soup = BeautifulSoup(html, "lxml")
    for junk in soup.find_all(["nav", "footer", "header", "script", "style", "noscript"]):
        junk.decompose()
    summary = page_summary(BeautifulSoup(html, "lxml"))   # meta tags live in <head>, kept intact here
    features = page_features(soup)
    if not summary and not features:
        return None
    host = urlparse(url).hostname or ""
    about = {"summary": summary, "features": features,
             "source": host.removeprefix("www."), "sourceURL": url}
    return {k: v for k, v in about.items() if v not in (None, "", [])}


# ---------------------------------------------------------------------------
# Cache + attaching to offers
# ---------------------------------------------------------------------------


class AboutFinder:
    def __init__(self, app_store: AppStore, cache_path: Path, now: datetime):
        self.app_store = app_store
        self.cache_path = cache_path
        self.now = now
        self.lookups = 0
        try:
            self.cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            self.cache = {}
        self._drop_website_text()

    def _drop_website_text(self) -> None:
        """Older caches held text copied from brand websites. Only App Store details are kept."""
        for entry in self.cache.values():
            about = entry.get("about")
            if about and about.get("source") != "App Store":
                entry["about"] = None

    def save(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(self.cache, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
                                   encoding="utf-8")

    def _fresh(self, entry: dict) -> bool:
        if entry.get("about") and entry.get("v") != CACHE_VERSION:
            return False    # saved before descriptions were kept: look it up again once
        try:
            checked = datetime.strptime(entry["checked"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            return False
        days = CACHE_DAYS if entry.get("about") else RETRY_DAYS
        return self.now - checked < timedelta(days=days)

    def about_for(self, site_url: str, brand: str) -> dict | None:
        host = urlparse(site_url).hostname or ""
        domain = parsers.base_domain(host) if host else ""
        by_brand = not domain or domain in parsers.NOT_A_BRAND_HOST
        if by_brand and len(squash(brand)) < 4:
            return None
        key = "brand:" + squash(brand) if by_brand else domain
        entry = self.cache.get(key)
        if entry and self._fresh(entry):
            return entry.get("about")
        if self.lookups >= MAX_LOOKUPS_PER_RUN or getattr(self.app_store.fetcher, "offline", False):
            return entry.get("about") if entry else None
        self.lookups += 1
        app = self.app_store.find_by_brand(brand) if by_brand else self.app_store.find(site_url, brand)
        about = about_from_app(app) if app else None
        self.cache[key] = {"about": about, "checked": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"), "v": CACHE_VERSION}
        return about


    def _about_from_website(self, site_url: str, domain: str) -> dict | None:
        """The offer's own page first (often the rewards sign-up page), then the homepage."""
        fetcher = self.app_store.fetcher
        for url in dict.fromkeys([site_url, f"https://www.{domain}/"]):
            try:
                about = about_from_page(fetcher.get(url), url)
            except Exception as exc:  # noqa: BLE001 - blocked or down: try the next page
                log.debug("  %s: %s", url, exc)
                continue
            if about:
                return about
        return None


def attach_about(offers: list[dict], finder: AboutFinder) -> int:
    """Adds an "about" block to every offer whose brand has an app. Returns how many got one."""
    count = 0
    for offer in offers:
        about = finder.about_for(offer["signUpURL"], offer.get("name", ""))
        if about:
            offer["about"] = about
            count += 1
        else:
            offer.pop("about", None)
    return count
