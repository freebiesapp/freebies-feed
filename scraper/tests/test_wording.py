import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import wording  # noqa: E402


def trial(**extra):
    offer = {"id": "fs-tunes", "name": "Tunes", "kind": "freeTrial", "requiresPaymentCard": True,
             "signUpURL": "https://www.tunes.com/premium", "summary": "Their sentence about the trial.",
             "_raw": "Their sentence about the trial.", "source": "FreeStuff",
             "sourcePageURL": "https://freestuff.com/deals/2026/10/tunes/"}
    offer.update(extra)
    return offer


def birthday(text, **extra):
    offer = {"id": "bday-x", "name": "Bagel Co", "kind": "freePerk", "requiresPaymentCard": False,
             "signUpURL": "https://www.bagelco.com/rewards", "summary": "Birthday: " + text, "_raw": text}
    offer.update(extra)
    return offer


class TrialTests(unittest.TestCase):
    def test_summary_from_facts(self):
        out = wording.reword(trial(duration={"value": 30, "unit": "day"}, priceAfterTrial=79.99, billingPeriod="year"))
        self.assertEqual(out["summary"], "Try Tunes free for 30 days, then $79.99 a year.")
        self.assertEqual(out["details"], ["Free for 30 days", "Then $79.99 a year unless you cancel",
                                          "Needs a payment card to start"])

    def test_no_card_and_whole_dollar_price(self):
        out = wording.reword(trial(duration={"value": 1, "unit": "month"}, priceAfterTrial=10.0,
                                   billingPeriod="month", requiresPaymentCard=False))
        self.assertEqual(out["summary"], "Try Tunes free for 1 month, then $10 a month. No card needed to start.")

    def test_source_fields_and_raw_text_are_removed(self):
        out = wording.reword(trial())
        for key in ("_raw", "source", "sourcePageURL"):
            self.assertNotIn(key, out)
        self.assertNotIn("Their sentence", str(out))

    def test_eligibility_becomes_a_fixed_label(self):
        out = wording.reword(trial(eligibility="Only available if you haven't tried Premium before"))
        self.assertEqual(out["eligibility"], "New customers only")
        out = wording.reword(trial(eligibility="New subscribers only, terms apply"))
        self.assertEqual(out["eligibility"], "New subscribers only")
        self.assertNotIn("eligibility", wording.reword(trial(eligibility="Some long condition they wrote")))

    def test_rewording_twice_changes_nothing(self):
        once = wording.reword(trial(duration={"value": 7, "unit": "day"}, eligibility="First-time users only"))
        self.assertEqual(wording.reword(once), once)


class BirthdayTests(unittest.TestCase):
    def check(self, text, summary):
        self.assertEqual(wording.reword(birthday(text))["summary"], summary)

    def test_items(self):
        self.check("Free eligible drink or food item. Join at least 7 days before your birthday.",
                   "Free drink or treat on your birthday. Sign up at least 7 days before your birthday.")
        self.check("Free Beauty Insider birthday gift at the store.", "Free beauty gift on your birthday.")
        self.check("Free large popcorn for movie club members.", "Free popcorn on your birthday.")
        self.check("Get a free cookie or brownie in the app.", "Free cookie or brownie on your birthday.")

    def test_money_and_points(self):
        self.check("Kids 17 and under: $7 birthday discount with an accompanying $4.99 purchase.",
                   "$7 off on your birthday. For kids 17 and under.")
        self.check("Enjoy 20% off one item during your birthday month.",
                   "20% off on your birthday. Good during your birthday month.")
        self.check("Double points all week long.", "Bonus points on your birthday.")

    def test_unknown_reward_gets_a_plain_line(self):
        self.check("Something special from us.", "A birthday reward.")

    def test_details_list_the_catches(self):
        out = wording.reword(birthday("$7 birthday discount with an accompanying $4.99 purchase. Kids 12 and under."))
        self.assertIn("With a $4.99+ purchase", out["details"])
        self.assertIn("For kids 12 and under", out["details"])

    def test_rewording_twice_changes_nothing(self):
        once = wording.reword(birthday("Free cookie when you join 3 days before your birthday."))
        self.assertEqual(wording.reword(once)["summary"], once["summary"])


class LinkTests(unittest.TestCase):
    def test_listing_page_link_becomes_app_store_link(self):
        out = wording.reword(trial(signUpURL="https://freestuff.com/deals/2026/11/tunes/",
                                   logoURL="https://freestuff.com/offer-logos/tunes.webp",
                                   about={"appName": "Tunes", "source": "App Store", "iconURL": "https://is1.mzstatic.com/t.png",
                                          "appStoreURL": "https://apps.apple.com/us/app/tunes/id1"}))
        self.assertEqual(out["signUpURL"], "https://apps.apple.com/us/app/tunes/id1")
        self.assertEqual(out["logoURL"], "https://is1.mzstatic.com/t.png")
        self.assertNotIn("iconURL", out["about"])

    def test_listing_page_link_without_app_is_dropped(self):
        self.assertIsNone(wording.reword(trial(signUpURL="https://freestuff.com/deals/2026/11/tunes/")))

    def test_source_logo_falls_back_to_brand_favicon(self):
        out = wording.reword(trial(logoURL="https://freestuff.com/offer-logos/tunes.webp"))
        self.assertEqual(out["logoURL"], "https://www.google.com/s2/favicons?domain=tunes.com&sz=128")


class AboutTests(unittest.TestCase):
    def test_app_store_description_is_kept(self):
        out = wording.reword(trial(about={"appName": "Tunes: Music", "genre": "Music", "source": "App Store",
                                          "summary": "Their description.", "features": ["Their bullet"],
                                          "iconURL": "https://is1.mzstatic.com/t.png"}))
        self.assertEqual(out["about"], {"appName": "Tunes: Music", "genre": "Music", "summary": "Their description.",
                                        "features": ["Their bullet"], "source": "App Store"})

    def test_summary_written_from_facts_when_description_is_empty(self):
        out = wording.reword(trial(about={"appName": "Tunes: Music", "genre": "Music", "rating": 4.8,
                                          "ratingCount": 2_100_000, "source": "App Store",
                                          "appStoreURL": "https://apps.apple.com/us/app/tunes/id1"}))
        self.assertEqual(out["about"]["summary"], "Tunes has an iPhone app, Tunes: Music, listed under Music on the "
                                                  "App Store. People rate it 4.8 out of 5 across 2.1M ratings.")
        self.assertNotIn("features", out["about"])

    def test_website_about_is_dropped(self):
        out = wording.reword(trial(about={"summary": "Site words", "source": "tunes.com"}))
        self.assertNotIn("about", out)


if __name__ == "__main__":
    unittest.main()
