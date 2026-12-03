"""Run from the scraper folder:  python -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import appinfo  # noqa: E402
import parsers  # noqa: E402
import scrape   # noqa: E402

FIXTURES = HERE.parent / "fixtures"

# Must match the Swift enums in Models/OfferCategory.swift, Offer.swift and TrialDuration.swift.
SWIFT_CATEGORIES = {"tech", "streaming", "shopping", "food", "music", "fitness", "gaming", "learning", "other"}
SWIFT_KINDS = {"freeTrial", "freePerk"}
SWIFT_UNITS = {"day", "week", "month", "year"}
SWIFT_CHANGE_TYPES = {"new", "updated", "removed"}


def read(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class FreeStuffTests(unittest.TestCase):
    def test_listing(self):
        items = parsers.parse_freestuff_listing(read("freestuff_listing.html"))
        self.assertEqual(len(items), 7)
        spotify = items[0]
        self.assertEqual(spotify["brand"], "Spotify")
        self.assertEqual(spotify["kind"], "freeTrial")
        self.assertEqual(spotify["title"], "Free 1-month Spotify Premium trial")
        # Next.js image wrapper unwrapped to the real file, largest srcset entry
        self.assertEqual(spotify["logo"], "https://freestuff.com/offer-logos/spotify-3-month-free-trial.webp")
        self.assertEqual(items[1]["kind"], "freePerk")

    def test_detail(self):
        url = "https://freestuff.com/deals/2026/10/spotify-2-month-free-trial/"
        d = parsers.parse_freestuff_detail(read("freestuff_deal_spotify-2-month-free-trial.html"), url)
        self.assertEqual(d["signUpURL"], "https://www.spotify.com/us/premium/")
        self.assertEqual((d["priceAfterTrial"], d["billingPeriod"]), (12.99, "month"))
        self.assertEqual(d["lastChecked"], "2026-12-02")
        self.assertTrue(d["requiresPaymentCard"])
        self.assertEqual(d["eligibility"], "Only available if you haven't tried Premium before")
        self.assertEqual(d["logo"], "https://freestuff.com/offer-logos/spotify-3-month-free-trial.webp")

    def test_offer_building(self):
        items = parsers.parse_freestuff_listing(read("freestuff_listing.html"))
        by_brand = {i["brand"]: i for i in items}
        strava = parsers.build_freestuff_offer(
            by_brand["Strava"],
            parsers.parse_freestuff_detail(read("freestuff_deal_strava-30-day-free-trial-2.html"), by_brand["Strava"]["url"]),
            featured=True, now_iso="2026-12-02T08:00:00Z")
        self.assertEqual(strava["duration"], {"value": 30, "unit": "day"})
        self.assertEqual((strava["priceAfterTrial"], strava["billingPeriod"]), (79.99, "year"))
        self.assertEqual(strava["category"], "fitness")
        self.assertEqual(strava["signUpURL"], "https://www.strava.com/subscribe")
        self.assertEqual(strava["sourcePageURL"], "https://freestuff.com/deals/2026/10/strava-30-day-free-trial-2/")

        music = parsers.build_freestuff_offer(
            by_brand["Amazon Music"],
            parsers.parse_freestuff_detail(read("freestuff_deal_amazon-music-free-amazon-music-tier-with-ads.html"), by_brand["Amazon Music"]["url"]),
            featured=False, now_iso="2026-12-02T08:00:00Z")
        self.assertEqual(music["kind"], "freePerk")
        self.assertFalse(music["requiresPaymentCard"])
        self.assertEqual(music["category"], "music")

        canva = parsers.build_freestuff_offer(by_brand["Canva"], None, featured=False, now_iso="x")
        self.assertNotIn("duration", canva)          # "Free Canva Pro trial" has no length
        self.assertEqual(canva["signUpURL"], by_brand["Canva"]["url"])  # falls back to the deal page

    def test_categories(self):
        self.assertEqual(parsers.classify("YouTube TV"), "streaming")
        self.assertEqual(parsers.classify("Nintendo Switch Online"), "gaming")
        self.assertEqual(parsers.classify("Duolingo"), "learning")
        self.assertEqual(parsers.classify("Dropbox"), "tech")
        self.assertEqual(parsers.classify("Semrush"), "tech")   # 'max' must not match inside words


class FreebieGuyTests(unittest.TestCase):
    def setUp(self):
        self.rows = parsers.parse_tfg_birthday(read("tfg_birthday.html"))
        self.offers = {o["name"]: o for o in parsers.build_tfg_offers(self.rows, now_iso="2026-12-02T08:00:00Z")}

    def test_rows(self):
        names = [r["name"] for r in self.rows]
        self.assertNotIn("Target", names)  # the #anchor-only last-minute table is skipped
        self.assertEqual(len(names), 10)
        self.assertEqual(self.offers["Burger King"]["eligibility"], "Needs a previous purchase")
        self.assertEqual(self.offers["Sephora"]["eligibility"], "Purchase required online")

    def test_categories_and_validity(self):
        self.assertEqual(self.offers["Applebee’s"]["category"], "food")
        self.assertEqual(self.offers["Applebee’s"]["sourcePageURL"], "https://thefreebieguy.com/birthday-freebies/")
        self.assertEqual(self.offers["Sephora"]["category"], "shopping")
        self.assertEqual(self.offers["AMC Theatres"]["category"], "other")
        self.assertEqual(self.offers["Dutch Bros."]["duration"], {"value": 30, "unit": "day"})
        self.assertEqual(self.offers["Buffalo Wild Wings"]["duration"], {"value": 2, "unit": "week"})
        self.assertEqual(self.offers["Applebee’s"]["id"], "bday-applebees")

    def test_logos(self):
        self.assertEqual(self.offers["Chick-fil-A"]["logoURL"],
                         "https://www.google.com/s2/favicons?domain=chick-fil-a.com&sz=128")
        self.assertNotIn("logoURL", self.offers["Houlihans"])  # fbmta.com is a mailing-list host, not the brand


def fake_about_for(self, site_url, brand):
    """Offline stand-in for the App Store: offers whose only link is a FreeStuff page get an app."""
    if "freestuff.com" in site_url:
        slug = parsers.slugify(brand)
        return {"appName": brand, "genre": "Entertainment", "source": "App Store",
                "appStoreURL": f"https://apps.apple.com/us/app/{slug}/id1"}
    return None


@mock.patch.object(appinfo.AboutFinder, "about_for", fake_about_for)
class RunTests(unittest.TestCase):
    def run_once(self, out, now, fixtures=FIXTURES):
        return scrape.run(scrape.FixtureFetcher(fixtures), out, now=now)

    def test_full_run_and_change_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            out = tmp / "offers.json"
            day1 = datetime(2026, 12, 2, 8, tzinfo=timezone.utc)

            self.assertEqual(self.run_once(out, day1), 0)
            feed = json.loads(out.read_text())
            self.assertEqual(feed["changes"], [])            # first run is the baseline
            self.assertEqual(len(feed["offers"]), 7 + 10)
            self.check_swift_schema(feed)

            # Day 2: Spotify's price goes up, Canva disappears, a new brand shows up.
            fx = tmp / "fx"
            fx.mkdir()
            for f in FIXTURES.iterdir():
                (fx / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
            deal = fx / "freestuff_deal_spotify-2-month-free-trial.html"
            deal.write_text(deal.read_text().replace("$12.99", "$13.99"))
            listing = fx / "freestuff_listing.html"
            html = listing.read_text()
            start = html.index('<li class="card">\n  <a href="/deals/2026/10/canva')
            end = html.index("</li>", start) + len("</li>")
            html = html[:start] + html[end:]
            html = html.replace("</ul>", '<li><a href="/deals/2026/12/hulu-3-day-free-trial/"><img alt="Hulu logo" src="/offer-logos/hulu.webp"></a>'
                                         '<a href="/deals/2026/12/hulu-3-day-free-trial/">Free 3-day Hulu + Live TV trial</a> Free trial</li></ul>')
            listing.write_text(html)

            day2 = day1 + timedelta(days=1)
            self.assertEqual(self.run_once(out, day2, fx), 0)
            feed = json.loads(out.read_text())
            self.check_swift_schema(feed)
            by_type = {}
            for c in feed["changes"]:
                by_type.setdefault(c["type"], []).append(c)
            self.assertEqual([c["title"] for c in by_type["new"]], ["Hulu"])
            self.assertEqual(by_type["new"][0]["body"], "3 days free")
            self.assertEqual([c["title"] for c in by_type["updated"]], ["Spotify"])
            self.assertEqual(by_type["updated"][0]["body"], "Then $13.99/mo (was $12.99/mo)")
            self.assertEqual([c["title"] for c in by_type["removed"]], ["Canva"])

            # Day 3, nothing changes: old changes stay in the feed, no new ones are added.
            self.assertEqual(self.run_once(out, day2 + timedelta(days=1), fx), 0)
            self.assertEqual(len(json.loads(out.read_text())["changes"]), 3)

    def test_broken_source_keeps_previous_offers(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            out = tmp / "offers.json"
            self.run_once(out, datetime(2026, 12, 2, tzinfo=timezone.utc))
            fx = tmp / "fx"
            fx.mkdir()
            for f in FIXTURES.iterdir():
                (fx / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
            (fx / "tfg_birthday.html").write_text("<html><body><p>Redesigned!</p></body></html>")
            self.run_once(out, datetime(2026, 12, 3, tzinfo=timezone.utc), fx)
            feed = json.loads(out.read_text())
            self.assertEqual(sum(o["id"].startswith("bday-") for o in feed["offers"]), 10)
            self.assertEqual(feed["changes"], [])   # no "removed" flood

    def check_swift_schema(self, feed):
        # Nothing in the published feed names or links to the sites offers are collected from.
        text = json.dumps(feed).lower()
        for name in ("freestuff", "freebie guy", "thefreebieguy", "sourcepageurl", '"sources"'):
            self.assertNotIn(name, text)
        ids = set()
        for o in feed["offers"]:
            self.assertNotIn(o["id"], ids)
            ids.add(o["id"])
            self.assertIn(o["category"], SWIFT_CATEGORIES)
            self.assertIn(o["kind"], SWIFT_KINDS)
            self.assertTrue(o["signUpURL"].startswith("http"))
            datetime.strptime(o["lastVerified"], "%Y-%m-%dT%H:%M:%SZ")
            if "duration" in o:
                self.assertIn(o["duration"]["unit"], SWIFT_UNITS)
                self.assertIsInstance(o["duration"]["value"], int)
            if "billingPeriod" in o:
                self.assertIn(o["billingPeriod"], SWIFT_UNITS)
            for key in ("name", "summary"):
                self.assertTrue(o[key])
        for c in feed["changes"]:
            self.assertIn(c["type"], SWIFT_CHANGE_TYPES)
            datetime.strptime(c["at"], "%Y-%m-%dT%H:%M:%SZ")


if __name__ == "__main__":
    unittest.main()
