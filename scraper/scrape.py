"""Builds offers.json for the Free Trials app from FreeStuff and The Freebie Guy.

    python scrape.py --out ../docs/offers.json            # live run
    python scrape.py --out ../docs/offers.json --dry-run  # print what it found, write nothing
    python scrape.py --fixtures fixtures --out /tmp/offers.json   # offline, from saved pages

Each run:
  1. checks robots.txt, then downloads the two list pages (and FreeStuff's per-offer pages),
  2. turns them into offers in the app's feed format,
  3. compares them with the previous offers.json and records what is new or changed,
  4. writes the new offers.json (offers + a rolling list of recent changes).

If a source fails or suddenly returns far fewer offers (usually a layout change), its offers
from the previous run are kept and no changes are recorded for it, so the app never sees a
wave of bogus "new offer" alerts.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests

import appinfo
import logos
import parsers
import wording

log = logging.getLogger("scraper")

FREESTUFF_URL = "https://freestuff.com/free-trials/?sort=value"
TFG_URL = "https://thefreebieguy.com/birthday-freebies/"

FEATURED_COUNT = 6           # top FreeStuff offers (the page is sorted by value) go in Featured
CHANGE_RETENTION_DAYS = 14   # how long a change stays in the feed for the app to pick up
MAX_CHANGES = 200
MIN_KEEP_RATIO = 0.6         # a source returning < 60% of last run's count is treated as broken


class FetchError(Exception):
    pass


class ScrapeError(Exception):
    pass


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------


class LiveFetcher:
    """Polite HTTP: obeys robots.txt and Crawl-delay, waits between requests, retries briefly."""

    def __init__(self, user_agent: str, delay: float = 1.5):
        self.user_agent = user_agent
        self.delay = delay
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept-Language": "en-US,en;q=0.8"})
        self._robots: dict[str, RobotFileParser] = {}
        self._last_request: dict[str, float] = {}

    def _robots_for(self, url: str) -> RobotFileParser:
        parsed = urlparse(url)
        root = f"{parsed.scheme}://{parsed.netloc}"
        if root in self._robots:
            return self._robots[root]
        rp = RobotFileParser()
        try:
            resp = self.session.get(root + "/robots.txt", timeout=20)
        except requests.RequestException as exc:
            raise FetchError(f"couldn't read {root}/robots.txt: {exc}") from exc
        if resp.status_code == 200:
            rp.parse(resp.text.splitlines())
        elif resp.status_code in (401, 403) or resp.status_code >= 500:
            rp.disallow_all = True   # can't tell what's allowed, so don't crawl
        else:
            rp.allow_all = True      # no robots.txt (404 etc.) means no restrictions
        self._robots[root] = rp
        return rp

    def get(self, url: str) -> str:
        rp = self._robots_for(url)
        if not rp.can_fetch(self.user_agent, url):
            raise FetchError(f"robots.txt disallows {url}")

        host = urlparse(url).netloc
        wait = max(self.delay, float(rp.crawl_delay(self.user_agent) or 0))
        elapsed = time.monotonic() - self._last_request.get(host, 0)
        if elapsed < wait:
            time.sleep(wait - elapsed)

        last_error = None
        for attempt in range(3):
            try:
                self._last_request[host] = time.monotonic()
                resp = self.session.get(url, timeout=30)
                if resp.status_code == 200:
                    return resp.text
                if resp.status_code in (429, 503):
                    time.sleep(10 * (attempt + 1))
                    continue
                raise FetchError(f"HTTP {resp.status_code} for {url}")
            except requests.RequestException as exc:
                last_error = exc
                time.sleep(3 * (attempt + 1))
        raise FetchError(f"giving up on {url}: {last_error}")

    def get_bytes(self, url: str, max_bytes: int = 2_000_000) -> tuple[bytes, str]:
        """Downloads a small file such as an icon. Same robots.txt and politeness rules as get()."""
        rp = self._robots_for(url)
        if not rp.can_fetch(self.user_agent, url):
            raise FetchError(f"robots.txt disallows {url}")
        host = urlparse(url).netloc
        elapsed = time.monotonic() - self._last_request.get(host, 0)
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_request[host] = time.monotonic()
        try:
            with self.session.get(url, timeout=15, stream=True) as resp:
                if resp.status_code != 200:
                    raise FetchError(f"HTTP {resp.status_code} for {url}")
                data = b""
                for chunk in resp.iter_content(65536):
                    data += chunk
                    if len(data) > max_bytes:
                        raise FetchError(f"{url} is too big")
                return data, resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
        except requests.RequestException as exc:
            raise FetchError(f"{url}: {exc}") from exc


class FixtureFetcher:
    """Reads saved HTML instead of the network (for tests and offline runs).

    freestuff list page   -> freestuff_listing.html
    freestuff /deals/.../x/ -> freestuff_deal_x.html
    freebie guy page      -> tfg_birthday.html
    """

    offline = True

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def get(self, url: str) -> str:
        parsed = urlparse(url)
        if "freestuff.com" in parsed.netloc and parsed.path.startswith("/free-trials"):
            name = "freestuff_listing.html"
        elif "freestuff.com" in parsed.netloc and parsed.path.startswith("/deals/"):
            name = "freestuff_deal_" + parsed.path.rstrip("/").rsplit("/", 1)[-1] + ".html"
        elif "thefreebieguy.com" in parsed.netloc:
            name = "tfg_birthday.html"
        else:
            raise FetchError(f"no fixture for {url}")
        path = self.folder / name
        if not path.exists():
            raise FetchError(f"no fixture file {path.name}")
        return path.read_text(encoding="utf-8")

    def get_bytes(self, url: str, max_bytes: int = 2_000_000) -> tuple[bytes, str]:
        raise FetchError(f"no fixture for {url}")


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


def scrape_freestuff(fetcher, now_iso: str, max_details: int | None = None) -> list[dict]:
    items = parsers.parse_freestuff_listing(fetcher.get(FREESTUFF_URL))
    if not items:
        raise ScrapeError("found no offer cards on the FreeStuff list page (layout change?)")
    log.info("FreeStuff: %d offers on the list page", len(items))

    offers = []
    for index, item in enumerate(items):
        detail = None
        if max_details is None or index < max_details:
            try:
                detail = parsers.parse_freestuff_detail(fetcher.get(item["url"]), item["url"])
            except FetchError as exc:
                log.warning("  detail page skipped (%s); using list-page info only", exc)
        offers.append(parsers.build_freestuff_offer(
            item, detail, featured=index < FEATURED_COUNT, now_iso=now_iso))
    return offers


def scrape_tfg(fetcher, now_iso: str, max_details: int | None = None) -> list[dict]:
    rows = parsers.parse_tfg_birthday(fetcher.get(TFG_URL))
    if not rows:
        raise ScrapeError("found no store rows on The Freebie Guy birthday page (layout change?)")
    log.info("The Freebie Guy: %d birthday offers", len(rows))
    return parsers.build_tfg_offers(rows, now_iso=now_iso)


@dataclass
class Source:
    key: str
    name: str      # for the log only; the feed doesn't say where offers came from
    url: str
    scrape: Callable
    prefix: str    # every offer id from this source starts with it ("fs-", "bday-")


SOURCES = [
    Source("freestuff", parsers.FS_SOURCE, FREESTUFF_URL, scrape_freestuff, "fs-"),
    Source("freebieguy", parsers.TFG_SOURCE, TFG_URL, scrape_tfg, "bday-"),
]


# ---------------------------------------------------------------------------
# Change detection
# ---------------------------------------------------------------------------


def fmt_duration(d: dict | None) -> str | None:
    if not d:
        return None
    unit = d["unit"] if d["value"] == 1 else d["unit"] + "s"
    return f"{d['value']} {unit}"


_SUFFIX = {"day": "/day", "week": "/wk", "month": "/mo", "year": "/yr"}


def fmt_price(offer: dict) -> str | None:
    price = offer.get("priceAfterTrial")
    if price is None:
        return None
    return f"${price:,.2f}" + _SUFFIX.get(offer.get("billingPeriod") or "", "")


def headline(offer: dict) -> str:
    """Same one-liner the app shows under an offer's name."""
    if offer["kind"] == "freeTrial":
        free = f"{fmt_duration(offer.get('duration'))} free" if offer.get("duration") else "Free trial"
        price = fmt_price(offer)
        return f"{free}, then {price}" if price else free
    return offer["summary"]


def meaningful_differences(old: dict, new: dict) -> list[str]:
    """Plain-English notes on changes a user would care about. Wording-only edits are ignored."""
    notes = []
    if old.get("kind") != new.get("kind"):
        notes.append("Now a free perk" if new["kind"] == "freePerk" else "Now a free trial")
    if old.get("duration") != new.get("duration"):
        notes.append(f"Now {fmt_duration(new.get('duration')) or 'no set length'}"
                     f" (was {fmt_duration(old.get('duration')) or 'no set length'})")
    if (old.get("priceAfterTrial"), old.get("billingPeriod")) != (new.get("priceAfterTrial"), new.get("billingPeriod")):
        notes.append(f"Then {fmt_price(new) or 'price not listed'} (was {fmt_price(old) or 'not listed'})")
    if old.get("requiresPaymentCard") != new.get("requiresPaymentCard"):
        notes.append("Card now required" if new.get("requiresPaymentCard") else "No card needed now")
    if old.get("eligibility") != new.get("eligibility"):
        notes.append(f"Who can get it: {new.get('eligibility') or 'anyone'}")
    if new.get("kind") == "freePerk" and parsers.clean(old.get("summary", "")).lower() != parsers.clean(new.get("summary", "")).lower():
        notes.append(new["summary"])
    return notes


def detect_changes(previous: dict[str, dict], current: list[dict], stamp: str, at_iso: str) -> list[dict]:
    changes = []
    current_ids = set()
    for offer in current:
        current_ids.add(offer["id"])
        old = previous.get(offer["id"])
        if old is None:
            changes.append({"id": f"new:{offer['id']}:{stamp}", "type": "new", "offerID": offer["id"],
                            "title": offer["name"], "body": headline(offer), "at": at_iso})
            continue
        notes = meaningful_differences(old, offer)
        if notes:
            changes.append({"id": f"updated:{offer['id']}:{stamp}", "type": "updated", "offerID": offer["id"],
                            "title": offer["name"], "body": "; ".join(notes[:2]), "at": at_iso})
    for offer_id, old in previous.items():
        if offer_id not in current_ids:
            changes.append({"id": f"removed:{offer_id}:{stamp}", "type": "removed", "offerID": offer_id,
                            "title": old["name"], "body": "No longer listed", "at": at_iso})
    return changes


def merge_change_history(old_changes: list[dict], new_changes: list[dict], now: datetime) -> list[dict]:
    cutoff = now - timedelta(days=CHANGE_RETENTION_DAYS)
    seen, merged = set(), []
    for change in new_changes + old_changes:
        if change["id"] in seen:
            continue
        try:
            at = datetime.strptime(change["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        if at < cutoff:
            continue
        seen.add(change["id"])
        merged.append(change)
    merged.sort(key=lambda c: c["at"], reverse=True)
    return merged[:MAX_CHANGES]


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------


def run(fetcher, out_path: Path, *, only: str | None = None, max_details: int | None = None,
        dry_run: bool = False, now: datetime | None = None) -> int:
    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    stamp = now.strftime("%Y%m%dT%H%M%SZ")

    previous_feed = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else None
    app_store = appinfo.AppStore(fetcher)
    logo_finder = logos.LogoFinder(fetcher, out_path.parent / "logo-cache.json", now, app_store)
    about_finder = appinfo.AboutFinder(app_store, out_path.parent / "app-cache.json", now)
    previous_offers = previous_feed.get("offers", []) if previous_feed else []

    all_offers, new_changes, statuses, succeeded = [], [], [], 0
    for source in SOURCES:
        # Last run's offers, reworded the same way so old and new compare like for like.
        prev_for_source = wording.upgrade_previous([o for o in previous_offers if o["id"].startswith(source.prefix)])
        if only and source.key != only:
            all_offers.extend(prev_for_source)
            continue
        try:
            offers = source.scrape(fetcher, now_iso, max_details)
            if len(prev_for_source) >= 10 and len(offers) < MIN_KEEP_RATIO * len(prev_for_source):
                raise ScrapeError(f"only {len(offers)} offers vs {len(prev_for_source)} last run")
        except (FetchError, ScrapeError) as exc:
            log.error("%s failed: %s. Keeping its %d offers from last run.", source.name, exc, len(prev_for_source))
            all_offers.extend(o for o in prev_for_source if not wording.is_source_site(o.get("signUpURL")))
            statuses.append({"name": source.name, "url": source.url, "ok": False, "error": str(exc)})
            continue

        succeeded += 1
        sharper = logos.upgrade_logos(offers, logo_finder)
        log.info("  %d offers got a sharper brand icon (%d sites checked so far)", sharper, logo_finder.lookups)
        with_about = appinfo.attach_about(offers, about_finder)
        log.info("  %d offers have App Store details", with_about)
        offers, dropped = wording.reword_all(offers)
        log.info("  reworded %d offers; skipped %d with no link to the brand itself", len(offers), dropped)
        all_offers.extend(offers)
        statuses.append({"name": source.name, "url": source.url, "ok": True, "count": len(offers), "fetchedAt": now_iso})
        if previous_feed is not None:   # the very first run is the baseline: nothing is "new"
            new_changes += detect_changes({o["id"]: o for o in prev_for_source}, offers, stamp, now_iso)

    changes = merge_change_history(previous_feed.get("changes", []) if previous_feed else [], new_changes, now)
    feed = {"updatedAt": now_iso, "offers": all_offers, "changes": changes}
    for status in statuses:
        log.info("Source %s: %s", status["name"], "ok, %d offers" % status["count"] if status["ok"] else status["error"])

    counts = {t: sum(c["type"] == t for c in new_changes) for t in ("new", "updated", "removed")}
    log.info("Total %d offers. This run: %d new, %d updated, %d removed.",
             len(all_offers), counts["new"], counts["updated"], counts["removed"])

    if dry_run:
        for offer in all_offers[:8]:
            log.info("  %-28s %-9s %-10s %s", offer["name"][:28], offer["kind"], offer["category"], headline(offer)[:60])
        return 0 if succeeded else 2
    if succeeded == 0:
        log.error("Every source failed; not writing a new feed.")
        return 2

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(feed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(out_path)
    logo_finder.save()
    about_finder.save()
    log.info("Wrote %s", out_path)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=Path("../docs/offers.json"))
    parser.add_argument("--only", choices=[s.key for s in SOURCES], help="scrape one source, keep the other from last run")
    parser.add_argument("--fixtures", type=Path, help="read saved HTML from this folder instead of the web")
    parser.add_argument("--max-details", type=int, help="fetch at most this many FreeStuff detail pages (for quick tests)")
    parser.add_argument("--delay", type=float, default=1.5, help="seconds between requests to the same site")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(message)s")
    contact = os.environ.get("SCRAPER_CONTACT", "https://github.com/YOUR-USERNAME/YOUR-REPO")
    fetcher = FixtureFetcher(args.fixtures) if args.fixtures else LiveFetcher(
        f"FreeTrialsAppBot/0.1 (+{contact})", delay=args.delay)
    return run(fetcher, args.out, only=args.only, max_details=args.max_details, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
