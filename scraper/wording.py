"""Writes every offer's text in the app's own words.

The parsers read facts from the source pages: how long a trial lasts, what it costs afterwards,
whether a card is needed, what the birthday reward is, who can get it. This module throws away the
sources' sentences and writes new ones from those facts, so nothing in the feed is copied:

    summary      one sentence: "Try Strava free for 30 days, then $79.99 a year."
    details      short fact lines for the offer's "This trial" / "This perk" section
    eligibility  a short label, from a fixed list below
    about        App Store details: name, category, rating, plus the developer's own summary and
                 feature lines, which the app labels "Description from the App Store"

It also makes sure the feed never points at the sites the offers were found on: sign-up links and
logos that live on those sites are swapped for the brand's own (or the App Store), or dropped.

Everything here is a pure function of the offer dict, so running it twice gives the same result.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

import parsers

NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                "eight": 8, "nine": 9, "ten": 10, "fourteen": 14, "thirty": 30}
PERIOD_WORDS = {"day": "a day", "week": "a week", "month": "a month", "year": "a year"}

# Fields that only exist while the feed is being built, or that named where an offer came from.
INTERNAL_KEYS = ("_raw", "source", "sourcePageURL")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def duration_text(d: dict | None) -> str | None:
    if not d:
        return None
    unit = d["unit"] if d["value"] == 1 else d["unit"] + "s"
    return f"{d['value']} {unit}"


def price_text(offer: dict) -> str | None:
    price = offer.get("priceAfterTrial")
    if price is None:
        return None
    amount = f"${price:,.0f}" if float(price).is_integer() else f"${price:,.2f}"
    period = PERIOD_WORDS.get(offer.get("billingPeriod") or "")
    return f"{amount} {period}" if period else amount


def _num(token: str) -> int:
    token = token.lower()
    return NUMBER_WORDS[token] if token in NUMBER_WORDS else int(token)


def _host(url: str | None) -> str:
    return parsers.base_domain(urlparse(url or "").hostname or "") if url else ""


# The sites offers are collected from. Mailing-list hosts some brands use for sign-up are fine.
SOURCE_SITES = {"freestuff.com", "thefreebieguy.com"}


def is_source_site(url: str | None) -> bool:
    """True for links to the sites offers were collected from."""
    return _host(url) in SOURCE_SITES


def _join_or(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


def _sentence(text: str) -> str:
    text = text.strip()
    return text[:1].upper() + text[1:] + ("" if text.endswith((".", "!", "?")) else ".")


# ---------------------------------------------------------------------------
# Reading a reward ("Free cookie or brownie", "$5 off", "100 bonus points") out of any wording
# ---------------------------------------------------------------------------

# (pattern, what we call it). Checked in this order; the first two distinct matches are used.
ITEMS: list[tuple[str, str]] = [
    (r"entr[ée]e", "entrée"), (r"appetizer", "appetizer"), (r"dessert", "dessert"),
    (r"sundae|ice cream|frozen custard|froyo|frozen yogurt", "ice cream"), (r"milkshake|shake", "shake"),
    (r"cookie", "cookie"), (r"brownie", "brownie"), (r"doughnut|donut", "donut"), (r"cupcake", "cupcake"),
    (r"cinnamon roll", "cinnamon roll"), (r"pastry|croissant|muffin", "pastry"), (r"bagel", "bagel"),
    (r"pretzel", "pretzel"), (r"pancake|waffle|breakfast", "breakfast"), (r"burrito", "burrito"),
    (r"taco", "taco"), (r"burger", "burger"), (r"sandwich|sub\b|hoagie", "sandwich"), (r"pizza", "pizza"),
    (r"wings?\b", "wings"), (r"nuggets?|tenders?|chicken", "chicken"), (r"fries", "fries"), (r"popcorn", "popcorn"),
    (r"smoothie", "smoothie"), (r"frappuccino|latte|coffee|espresso|tea\b|drink|beverage|soda|lemonade", "drink"),
    (r"slice of cake|\bcake\b", "cake"), (r"\bmeal\b", "meal"), (r"food item|menu item|\bfood\b|\bitem\b", "treat"),
    (r"makeup|lipstick|skincare|beauty|fragrance|lotion", "beauty gift"), (r"\bsample", "sample"),
    (r"\bgift\b", "gift"), (r"ticket|admission|entry|\bpass\b", "admission"), (r"\bgame\b|bowling|arcade", "game"),
    (r"\brental\b", "rental"), (r"\bclass\b|session|lesson", "class"),
]


def reward_phrase(text: str) -> str | None:
    """A short label for what you get, in our words: "Free cookie or brownie", "$5 off", "Bonus points"."""
    t = parsers.clean(text).lower()
    m = re.search(r"\$\s?(\d+(?:\.\d{2})?)\s*(?:off|discount|reward|credit|coupon|voucher|birthday (?:reward|discount|credit|coupon|cash))", t)
    if m:
        return f"${m.group(1).removesuffix('.00')} off"
    m = re.search(r"(\d{1,2})\s?%\s*off", t)
    if m:
        return f"{m.group(1)}% off"
    items: list[str] = []
    if "free" in t or "complimentary" in t or "on the house" in t:
        for pattern, label in ITEMS:
            if not any(label in i for i in items) and re.search(pattern, t):
                items.append(label)
            if len(items) == 2:
                break
    if items:
        return "Free " + _join_or(items)
    m = re.search(r"(\d[\d,]*)\s*(?:bonus |extra )?(?:points|stars|crowns|credits)", t)
    if m:
        return f"{m.group(1)} bonus points"
    if re.search(r"double points|2x points|bonus points|extra points|points", t):
        return "Bonus points"
    if "discount" in t or "off" in t.split():
        return "A birthday discount"
    return None


def reward_conditions(text: str) -> list[str]:
    """The catches, rewritten as short lines: sign-up timing, purchases, age limits."""
    t = parsers.clean(text).lower()
    lines = []
    m = re.search(r"(?:join|sign up|signup|register|enroll|be a member)[^.]*?(?:at least\s+)?(\d+|"
                  + "|".join(NUMBER_WORDS) + r")\s*(day|week|month)s?\s*(?:before|prior|in advance)", t)
    if m:
        n, unit = _num(m.group(1)), m.group(2)
        lines.append(f"Sign up at least {n} {unit if n == 1 else unit + 's'} before your birthday")
    m = re.search(r"(?:kids?|children)\s*(?:ages?\s*)?(\d{1,2})\s*(?:and|&|or)\s*(?:under|younger)", t) \
        or re.search(r"(?:ages?|aged)\s*(\d{1,2})\s*(?:and|&|or)\s*(?:under|younger)", t) \
        or re.search(r"(\d{1,2})\s*(?:and|&|or)\s*(?:under|younger)", t)
    if m:
        lines.append(f"For kids {m.group(1)} and under")
    m = re.search(r"(?:with|on|requires?)\s+(?:a|an|any|your)?\s*(?:accompanying|qualifying|minimum)?\s*"
                  r"(?:\$\s?(\d+(?:\.\d{2})?)\+?\s*(?:or more\s*)?)?purchase", t)
    if m:
        lines.append(f"With a ${m.group(1).removesuffix('.00')}+ purchase" if m.group(1) else "With a purchase")
    if "birthday month" in t or "month of your birthday" in t:
        lines.append("Good during your birthday month")
    elif re.search(r"birthday week|week of your birthday", t):
        lines.append("Good during your birthday week")
    return lines


# ---------------------------------------------------------------------------
# Labels and sentences
# ---------------------------------------------------------------------------


def eligibility_label(text: str | None) -> str | None:
    """Collapses whatever the source said about who qualifies into one of a few fixed labels.

    The Freebie Guy rows already carry our own labels (see parsers._FLAG_TO_ELIGIBILITY); those
    pass through. Anything we can't map is dropped rather than copied."""
    if not text:
        return None
    known = {v for v in parsers._FLAG_TO_ELIGIBILITY.values() if v}
    parts = [p.strip() for p in text.split("·")]
    if all(p in known or p in FIXED_LABELS for p in parts):
        return text
    t = text.lower()
    if re.search(r"student", t):
        return "Students only"
    if re.search(r"subscri", t) and re.search(r"new|first|haven.t|never|not (?:previously|already)", t):
        return "New subscribers only"
    if re.search(r"new|first[- ]time|haven.t|never|not (?:previously|already)", t):
        return "New customers only"
    if re.search(r"\bu\.?s\.?\b|united states", t):
        return "US only"
    return None


FIXED_LABELS = {"New subscribers only", "New customers only", "Students only", "US only"}


def trial_summary(offer: dict) -> str:
    name = offer["name"]
    duration = duration_text(offer.get("duration"))
    price = price_text(offer)
    text = f"Try {name} free for {duration}" if duration else f"Start a free trial of {name}"
    if price:
        text += f", then {price}"
    text += "."
    if offer.get("requiresPaymentCard") is False:
        text += " No card needed to start."
    return text


def trial_details(offer: dict) -> list[str]:
    lines = []
    duration = duration_text(offer.get("duration"))
    lines.append(f"Free for {duration}" if duration else "Free trial; length isn't listed")
    price = price_text(offer)
    lines.append(f"Then {price} unless you cancel" if price else "Check the price after the trial before you start")
    lines.append("Needs a payment card to start" if offer.get("requiresPaymentCard") else "No payment card needed")
    if offer.get("eligibility"):
        lines.append(offer["eligibility"])
    return lines


def perk_summary(offer: dict, raw: str, *, birthday: bool) -> tuple[str, list[str]]:
    """(summary, details) for a perk, from the raw source wording, without reusing it."""
    reward = reward_phrase(raw)
    conditions = reward_conditions(raw) if birthday else []
    if birthday:
        lead = f"{reward} on your birthday" if reward and not reward.startswith("A birthday") else (reward or "A birthday reward")
        summary = _sentence(lead)
        if conditions:
            summary += " " + _sentence(conditions[0])
        details = [lead.removesuffix(" on your birthday") if reward else "A reward for members on their birthday",
                   "Join the free rewards program to get it", *conditions]
    else:
        t = raw.lower()
        if reward:
            lead = reward
        elif re.search(r"\bads?\b|ad-supported", t):
            lead = f"Use {offer['name']}'s free plan with ads"
        else:
            lead = f"{offer['name']} has a free option"
        summary = _sentence(lead)
        if offer.get("requiresPaymentCard") is False:
            summary += " No card needed."
        details = [lead, "No payment card needed" if offer.get("requiresPaymentCard") is False else "Check the terms before you sign up"]
    eligibility = offer.get("eligibility")
    if eligibility and not (eligibility.startswith("Purchase required") and any(d.startswith("With a") for d in details)):
        details.append(eligibility)
    return summary, list(dict.fromkeys(details))


def compact_count(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}".rstrip("0").rstrip(".") + "K"
    return str(n)


def about_block(about: dict | None, brand: str) -> dict | None:
    """Keeps App Store details, including the developer's summary and features (the app credits the
    App Store for them). Without a summary, writes one from the facts. Website blocks are dropped."""
    if not about or about.get("source") != "App Store":
        return None
    out = {k: about[k] for k in ("appName", "genre", "rating", "ratingCount", "appStoreURL", "summary", "features")
           if about.get(k)}
    if not out.get("appName"):
        return None
    if out.get("summary"):
        out["source"] = "App Store"
        return out
    genre = about.get("genre")
    sentence = f"{brand} has an iPhone app, {out['appName']}"
    if genre:
        sentence += f", listed under {genre} on the App Store"
    sentence += "."
    if out.get("rating") and out.get("ratingCount"):
        sentence += f" People rate it {out['rating']:.1f} out of 5 across {compact_count(out['ratingCount'])} ratings."
    out["summary"] = sentence
    out["source"] = "App Store"
    return out


# ---------------------------------------------------------------------------
# The pass over one offer
# ---------------------------------------------------------------------------


def reword(offer: dict, *, keep_source_links: bool = False) -> dict | None:
    """Returns the offer in our own words, or None if it can only be reached through a source site.

    keep_source_links is only for comparing against last run; such offers are never published."""
    offer = dict(offer)
    raw = offer.get("_raw") or re.sub(r"^Birthday:\s*", "", offer.get("summary", ""))
    birthday = offer["id"].startswith("bday-")

    about = about_block(offer.get("about"), offer["name"])
    icon = (offer.get("about") or {}).get("iconURL")
    if about:
        offer["about"] = about
    else:
        offer.pop("about", None)

    # Never send people (or the app) to the sites the offer was found on.
    if is_source_site(offer.get("signUpURL")):
        if about and about.get("appStoreURL"):
            offer["signUpURL"] = about["appStoreURL"]
        elif not keep_source_links:
            return None
    if is_source_site(offer.get("logoURL")):
        replacement = icon or parsers.favicon_logo(offer["signUpURL"])
        if replacement and _host(replacement) not in parsers.NOT_A_BRAND_HOST:
            offer["logoURL"] = replacement
        else:
            offer.pop("logoURL", None)

    offer["eligibility"] = eligibility_label(offer.get("eligibility"))
    if not offer["eligibility"]:
        offer.pop("eligibility")

    if offer["kind"] == "freeTrial":
        offer["summary"] = trial_summary(offer)
        offer["details"] = trial_details(offer)
    else:
        offer["summary"], offer["details"] = perk_summary(offer, raw, birthday=birthday)

    for key in INTERNAL_KEYS:
        offer.pop(key, None)
    return offer


def upgrade_previous(offers: list[dict]) -> list[dict]:
    """Last run's offers. Ones saved before this module existed (they still name their source)
    are reworded from their old text; newer ones are already in our words and are left alone."""
    out = []
    for offer in offers:
        reworded = reword(offer, keep_source_links=True) if "source" in offer or "sourcePageURL" in offer else offer
        if reworded is not None:
            out.append(reworded)
    return out


def reword_all(offers: list[dict]) -> tuple[list[dict], int]:
    """Rewords every offer. Returns (offers, how many were dropped for having no brand link)."""
    out, dropped = [], 0
    for offer in offers:
        reworded = reword(offer)
        if reworded is None:
            dropped += 1
        else:
            out.append(reworded)
    return out, dropped
