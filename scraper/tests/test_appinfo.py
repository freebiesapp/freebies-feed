"""Run from the scraper folder:  python -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import appinfo  # noqa: E402
import parsers  # noqa: E402
from scrape import FetchError  # noqa: E402

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

# A made-up description shaped like a typical App Store listing.
DESCRIPTION = """Stream songs and podcasts anywhere. Make playlists for every mood, and find new music picked for you.

FEATURES
• Listen offline on the go
• Ad-free listening with Premium
• Ad-free listening with Premium
- Share playlists with friends.
★ See song lyrics while you listen
• Subscription automatically renews unless cancelled
• Hi
• Terms of use: https://example.com/terms

Questions? Visit our support site."""

APP = {"trackName": "Tunes: Music & Podcasts", "artistName": "Tunes AB", "primaryGenreName": "Music",
       "averageUserRating": 4.7734, "userRatingCount": 123456, "description": DESCRIPTION,
       "trackViewUrl": "https://apps.apple.com/us/app/tunes/id123?uo=4", "artworkUrl512": "https://icon"}


class FakeFetcher:
    def __init__(self, pages):
        self.pages, self.calls = pages, 0

    def get(self, url):
        self.calls += 1
        if url in self.pages:
            return self.pages[url]
        raise FetchError("404")


class AppInfoTests(unittest.TestCase):
    def test_features_from_bullets(self):
        self.assertEqual(appinfo.extract_features(DESCRIPTION), [
            "Listen offline on the go",
            "Ad-free listening with Premium",
            "Share playlists with friends",
            "See song lyrics while you listen",
        ])

    def test_summary_is_first_sentences(self):
        self.assertEqual(appinfo.extract_summary(DESCRIPTION),
                         "Stream songs and podcasts anywhere. Make playlists for every mood, and find new music picked for you.")

    def test_about_block(self):
        about = appinfo.about_from_app(APP)
        self.assertEqual(about["rating"], 4.8)
        self.assertEqual(about["ratingCount"], 123456)
        self.assertEqual(about["genre"], "Music")
        self.assertEqual(about["appStoreURL"], "https://apps.apple.com/us/app/tunes/id123")
        self.assertEqual(len(about["features"]), 4)
        self.assertTrue(about["summary"].startswith("Stream songs and podcasts anywhere."))
        self.assertNotIn("artworkUrl512", about)
        self.assertEqual(about["source"], "App Store")

    def test_finder_matches_brand_and_caches(self):
        old_gap, appinfo.SEARCH_GAP = appinfo.SEARCH_GAP, 0
        try:
            fetcher = FakeFetcher({appinfo.SEARCH_URL + "Tunes": json.dumps({"results": [
                {"trackName": "Unrelated Radio", "artistName": "Someone Else", "description": "x"}, APP]})})
            with tempfile.TemporaryDirectory() as tmp:
                now = datetime(2026, 12, 2, tzinfo=timezone.utc)
                finder = appinfo.AboutFinder(appinfo.AppStore(fetcher), Path(tmp) / "app-cache.json", now)
                offers = [{"name": "Tunes", "signUpURL": "https://www.tunes.com/premium"},
                          {"name": "Houlihans", "signUpURL": "https://houlihans.fbmta.com/x"}]
                self.assertEqual(appinfo.attach_about(offers, finder), 1)
                self.assertEqual(offers[0]["about"]["appName"], "Tunes: Music & Podcasts")
                self.assertNotIn("about", offers[1])
                finder.save()
                calls = fetcher.calls
                again = appinfo.AboutFinder(appinfo.AppStore(fetcher), Path(tmp) / "app-cache.json", now)
                self.assertEqual(again.about_for("https://tunes.com", "Tunes")["genre"], "Music")
                self.assertEqual(fetcher.calls, calls)   # from the cache
        finally:
            appinfo.SEARCH_GAP = old_gap

    def test_freestuff_what_you_get(self):
        url = "https://freestuff.com/deals/2026/10/spotify-2-month-free-trial/"
        detail = parsers.parse_freestuff_detail(
            (FIXTURES / "freestuff_deal_spotify-2-month-free-trial.html").read_text(encoding="utf-8"), url)
        self.assertEqual(detail["details"], [
            "Free 1-month Spotify Premium trial.",
            "Only available if you haven't tried Premium before; cancel any time before the month ends to pay nothing.",
        ])

    def test_website_fallback(self):
        page = """<html><head>
        <meta property="og:description" content="Join Bagel Club to earn points on every order and get a free bagel on your birthday.">
        </head><body>
        <nav><ul><li>Sign in to your account</li><li>Menu and ordering</li></ul></nav>
        <h1>Bagel Club</h1>
        <h2>Member benefits</h2>
        <ul><li>Free bagel on your birthday</li><li>Earn 10 points per dollar</li>
            <li>Members-only offers</li><li>Read our privacy policy</li></ul>
        <h2>FAQ</h2><ul><li>How do I join the club today</li></ul>
        <footer><ul><li>Copyright 2026 Bagel Co</li></ul></footer>
        </body></html>"""
        about = appinfo.about_from_page(page, "https://www.bagelco.com/rewards")
        self.assertEqual(about["summary"],
                         "Join Bagel Club to earn points on every order and get a free bagel on your birthday.")
        self.assertEqual(about["features"], ["Free bagel on your birthday", "Earn 10 points per dollar",
                                             "Members-only offers"])
        self.assertEqual(about["source"], "bagelco.com")
        self.assertEqual(about["sourceURL"], "https://www.bagelco.com/rewards")

    def test_no_app_means_no_about(self):
        old_gap, appinfo.SEARCH_GAP = appinfo.SEARCH_GAP, 0
        try:
            fetcher = FakeFetcher({appinfo.SEARCH_URL + "Bagel%20Co": json.dumps({"results": []})})
            with tempfile.TemporaryDirectory() as tmp:
                finder = appinfo.AboutFinder(appinfo.AppStore(fetcher), Path(tmp) / "c.json",
                                             datetime(2026, 12, 2, tzinfo=timezone.utc))
                self.assertIsNone(finder.about_for("https://www.bagelco.com/rewards", "Bagel Co"))
        finally:
            appinfo.SEARCH_GAP = old_gap

    def test_listing_page_links_look_up_the_app_by_brand(self):
        old_gap, appinfo.SEARCH_GAP = appinfo.SEARCH_GAP, 0
        try:
            fetcher = FakeFetcher({appinfo.SEARCH_URL + "Tunes": json.dumps({"results": [APP]})})
            with tempfile.TemporaryDirectory() as tmp:
                finder = appinfo.AboutFinder(appinfo.AppStore(fetcher), Path(tmp) / "c.json",
                                             datetime(2026, 12, 2, tzinfo=timezone.utc))
                about = finder.about_for("https://freestuff.com/deals/2026/11/tunes-trial/", "Tunes")
                self.assertEqual(about["appStoreURL"], "https://apps.apple.com/us/app/tunes/id123")
        finally:
            appinfo.SEARCH_GAP = old_gap

    def test_old_cache_drops_website_text_and_refreshes_apps(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            path.write_text(json.dumps({
                "tunes.com": {"checked": "2026-12-01T00:00:00Z", "about": {
                    "appName": "Tunes", "summary": "Their words", "features": ["Their bullet"], "source": "App Store"}},
                "bagelco.com": {"checked": "2026-12-01T00:00:00Z", "about": {
                    "summary": "Website words", "source": "bagelco.com", "sourceURL": "https://www.bagelco.com/"}}}))
            finder = appinfo.AboutFinder(appinfo.AppStore(FakeFetcher({})), path, datetime(2026, 12, 2, tzinfo=timezone.utc))
            self.assertEqual(finder.cache["tunes.com"]["about"]["summary"], "Their words")
            self.assertFalse(finder._fresh(finder.cache["tunes.com"]))   # saved by an older version: look up again
            self.assertIsNone(finder.cache["bagelco.com"]["about"])

if __name__ == "__main__":
    unittest.main()
