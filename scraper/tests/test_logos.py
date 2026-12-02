"""Run from the scraper folder:  python -m unittest discover tests"""
import io
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import logos  # noqa: E402
from scrape import FetchError  # noqa: E402

HOME = """<html><head>
<link rel="icon" href="/favicon.ico" sizes="32x32">
<link rel="icon" type="image/svg+xml" href="/icon.svg">
<link rel="apple-touch-icon" href="/apple-touch-icon-180.png">
<link rel="icon" type="image/png" sizes="192x192" href="https://cdn.brand.com/icon-192.png">
<link rel="mask-icon" href="/safari.svg">
</head></html>"""


def png(size):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGBA", (size, size), (255, 0, 0, 255)).save(buf, "PNG")
    return buf.getvalue()


class FakeFetcher:
    def __init__(self, pages, files):
        self.pages, self.files, self.calls = pages, files, 0

    def get(self, url):
        self.calls += 1
        if url in self.pages:
            return self.pages[url]
        raise FetchError("404")

    def get_bytes(self, url, max_bytes=0):
        self.calls += 1
        if url in self.files:
            return self.files[url], "image/png"
        raise FetchError("404")


class LogoTests(unittest.TestCase):
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)

    def test_candidates_order(self):
        urls = logos.icon_candidates(HOME, "https://www.brand.com/")
        self.assertEqual(urls, ["https://cdn.brand.com/icon-192.png", "https://www.brand.com/apple-touch-icon-180.png"])

    def finder(self, fetcher, tmp):
        return logos.LogoFinder(fetcher, Path(tmp) / "logo-cache.json", self.now)

    def test_picks_largest_real_image_and_caches(self):
        fetcher = FakeFetcher({"https://www.brand.com/": HOME},
                              {"https://cdn.brand.com/icon-192.png": png(192)})
        with tempfile.TemporaryDirectory() as tmp:
            f = self.finder(fetcher, tmp)
            self.assertEqual(f.logo_for("https://shop.brand.com/rewards"), "https://cdn.brand.com/icon-192.png")
            f.save()
            again = self.finder(fetcher, tmp)
            before = fetcher.calls
            self.assertEqual(again.logo_for("https://www.brand.com/x"), "https://cdn.brand.com/icon-192.png")
            self.assertEqual(fetcher.calls, before)   # served from the cache

    def test_rejects_small_and_falls_back_to_standard_path(self):
        fetcher = FakeFetcher({"https://www.brand.com/": HOME},
                              {"https://cdn.brand.com/icon-192.png": png(64),        # lies about its size
                               "https://www.brand.com/apple-touch-icon.png": png(180)})
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.finder(fetcher, tmp).logo_for("https://brand.com/"),
                             "https://www.brand.com/apple-touch-icon.png")

    def test_no_icon_keeps_existing_logo(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = self.finder(FakeFetcher({}, {}), tmp)
            offers = [{"signUpURL": "https://nothing.com/", "logoURL": "https://old/logo.png"},
                      {"signUpURL": "https://houlihans.fbmta.com/x", "logoURL": None}]
            self.assertEqual(logos.upgrade_logos(offers, f), 0)
            self.assertEqual(offers[0]["logoURL"], "https://old/logo.png")
            self.assertNotIn("fbmta.com", f.cache)    # mailing-list hosts aren't looked up

    def test_app_store_fallback_matches_brand_only(self):
        results = [
            {"trackName": "Cloud Storage Pro", "artistName": "Some Other Co", "artworkUrl512": "https://wrong"},
            {"trackName": "Dropbox: Files & Photo Storage", "artistName": "Dropbox, Inc.", "artworkUrl512": "https://right"},
        ]
        self.assertEqual(logos.pick_app_icon(results, "dropbox.com", "Dropbox"), "https://right")
        self.assertIsNone(logos.pick_app_icon(results[:1], "dropbox.com", "Dropbox"))
        # brand name matched against the developer when the site name differs
        bww = [{"trackName": "BWW", "artistName": "Buffalo Wild Wings", "artworkUrl512": "https://bww"}]
        self.assertEqual(logos.pick_app_icon(bww, "buffalowildwings.com", "Buffalo Wild Wings"), "https://bww")

    def test_uses_app_store_when_site_has_no_icon(self):
        import json as _json
        import appinfo
        search = appinfo.SEARCH_URL + "Dropbox"
        fetcher = FakeFetcher({search: _json.dumps({"results": [
            {"trackName": "Dropbox", "artistName": "Dropbox, Inc.", "artworkUrl512": "https://is1.mzstatic.com/dropbox512.png"}]})}, {})
        old_gap, appinfo.SEARCH_GAP = appinfo.SEARCH_GAP, 0
        try:
            with tempfile.TemporaryDirectory() as tmp:
                f = self.finder(fetcher, tmp)
                self.assertEqual(f.logo_for("https://www.dropbox.com/plans", "Dropbox"),
                                 "https://is1.mzstatic.com/dropbox512.png")
        finally:
            appinfo.SEARCH_GAP = old_gap

    def test_old_misses_are_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = self.finder(FakeFetcher({}, {}), tmp)
            self.assertFalse(f._fresh({"url": None, "checked": "2026-12-01T00:00:00Z"}))          # version 1 miss
            self.assertTrue(f._fresh({"url": None, "checked": "2026-12-01T00:00:00Z", "v": 2}))   # recent miss
            self.assertFalse(f._fresh({"url": None, "checked": "2026-11-01T00:00:00Z", "v": 2}))  # older than a week
            self.assertTrue(f._fresh({"url": "https://x", "checked": "2026-11-20T00:00:00Z"}))


if __name__ == "__main__":
    unittest.main()
