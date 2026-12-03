"""Parsers for the two source pages.

Everything in here is a pure function: HTML text in, plain dicts out. No network, no files.
That keeps them easy to test, and when a site changes its layout this is the only file
that needs fixing.

The dicts use the same keys as the app's feed (see FreeTrials-starter/Models/Offer.swift).
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from urllib.parse import parse_qs, quote, urljoin, urlparse

from bs4 import BeautifulSoup

FS_BASE = "https://freestuff.com"
FS_SOURCE = "FreeStuff"
TFG_SOURCE = "The Freebie Guy"
TFG_PAGE = "https://thefreebieguy.com/birthday-freebies/"

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def clean(text: str | None) -> str:
    """Collapse all whitespace (including non-breaking spaces) to single spaces."""
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
UNIT_NAMES = {
    "day": "day", "week": "week", "wk": "week", "month": "month",
    "mo": "month", "year": "year", "yr": "year",
}
_NUM = r"(\d+|" + "|".join(NUMBER_WORDS) + r")"
_UNIT = r"(day|week|month|year)s?"


def _to_int(token: str) -> int:
    token = token.lower()
    return NUMBER_WORDS[token] if token in NUMBER_WORDS else int(token)


def find_duration(text: str) -> dict | None:
    """'Free 30-day trial', '4-week', '1 month' -> {"value": 30, "unit": "day"}."""
    m = re.search(rf"\b{_NUM}[\s-]*{_UNIT}\b", text, re.I)
    if not m:
        return None
    return {"value": _to_int(m.group(1)), "unit": m.group(2).lower()}


def find_duration_after_for(text: str) -> dict | None:
    """'$0 for 1 month, then ...' -> {"value": 1, "unit": "month"}."""
    m = re.search(rf"\bfor {_NUM}[\s-]*{_UNIT}\b", text, re.I)
    if not m:
        return None
    return {"value": _to_int(m.group(1)), "unit": m.group(2).lower()}


def find_validity(text: str) -> dict | None:
    """For perks: 'valid for 30 days', 'redeem within one week' -> duration."""
    m = re.search(rf"\b(?:valid (?:for|within)|redeem within|good for|within)\s+{_NUM}[\s-]*{_UNIT}\b", text, re.I)
    if not m:
        return None
    return {"value": _to_int(m.group(1)), "unit": m.group(2).lower()}


_PRICE_PATTERNS = [
    re.compile(r"then\s+\$(\d+(?:,\d{3})*(?:\.\d{1,2})?)\s*(?:/|per\s+|a\s+)\s*(day|week|wk|month|mo|year|yr)\b", re.I),
    re.compile(r"after the trial\s*\$(\d+(?:,\d{3})*(?:\.\d{1,2})?)\s*/\s*(day|week|wk|month|mo|year|yr)\b", re.I),
]


def find_price(text: str) -> tuple[float, str] | None:
    """'Then $12.99/mo' -> (12.99, "month")."""
    for pattern in _PRICE_PATTERNS:
        m = pattern.search(text)
        if m:
            return float(m.group(1).replace(",", "")), UNIT_NAMES[m.group(2).lower()]
    return None


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------

# Order matters: the first category with a matching keyword wins.
CATEGORY_KEYWORDS: list[tuple[str, list[str]]] = [
    ("fitness", ["peloton", "strava", "gym", "fitness", "orangetheory", "crunch", "eos", "pure barre",
                 "headspace", "yoga", "workout", "la fitness", "planet fitness", "calm"]),
    ("gaming", ["nintendo", "xbox", "playstation", "game pass", "gaming", "steam", "twitch"]),
    ("music", ["spotify", "apple music", "amazon music", "deezer", "iheart", "siriusxm", "sirius",
               "pandora", "tidal", "youtube music", "soundcloud"]),
    ("streaming", ["tv", "hulu", "paramount", "britbox", "shudder", "mubi", "gaia", "amc+", "acorn",
                   "espn", "fubo", "philo", "fox one", "youtube", "netflix", "disney", "peacock",
                   "max", "starz", "showtime", "crunchyroll", "streaming", "prime video"]),
    ("learning", ["duolingo", "coursera", "rosetta", "audible", "kindle", "scribd", "economist",
                  "wired", "masterclass", "skillshare", "udemy", "babbel", "newspaper", "magazine", "audiobook"]),
    ("shopping", ["amazon prime", "walmart", "uber one", "instacart", "shipt", "doordash", "dashpass",
                  "costco", "target", "membership", "delivery", "grubhub"]),
    ("food", ["meal", "pizza", "burger", "coffee", "restaurant", "hellofresh", "blue apron"]),
]


def _has_keyword(text: str, keyword: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", text) is not None


def classify(name: str, extra: str = "", default: str = "tech") -> str:
    text = f"{name} {extra}".lower()
    for category, keywords in CATEGORY_KEYWORDS:
        if any(_has_keyword(text, kw) for kw in keywords):
            return category
    return default


# ---------------------------------------------------------------------------
# Logos
# ---------------------------------------------------------------------------

# Hosts that are signup/affiliate plumbing rather than the brand itself: their favicon would be wrong.
NOT_A_BRAND_HOST = {"freestuff.com", "thefreebieguy.com", "fbmta.com", "registrationinfo.net", "brandcycle.shop"}


def base_domain(host: str) -> str:
    host = host.lower().removeprefix("www.")
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) > 2 else host


def favicon_logo(url: str, size: int = 128) -> str | None:
    """A logo for any site: Google's favicon service (no key needed). None if the host isn't a brand site."""
    host = urlparse(url).hostname
    if not host:
        return None
    domain = base_domain(host)
    if domain in NOT_A_BRAND_HOST:
        return None
    return f"https://www.google.com/s2/favicons?domain={quote(domain)}&sz={size}"


def unwrap_next_image(url: str) -> str:
    """Next.js serves images as /_next/image?url=%2Flogo.webp&w=96. Return the original file URL."""
    parsed = urlparse(url)
    if parsed.path.endswith("/_next/image"):
        inner = parse_qs(parsed.query).get("url")
        if inner:
            return urljoin(url, inner[0])
    return url


def best_img_url(img, base: str) -> str | None:
    """The sharpest usable URL for an <img>, handling lazy loading and srcset."""
    candidates = []
    srcset = img.get("srcset") or img.get("data-srcset")
    if srcset:
        parts = [p.strip().split(" ")[0] for p in srcset.split(",") if p.strip()]
        if parts:
            candidates.append(parts[-1])  # the last entry is the largest
    for attr in ("data-src", "src"):
        if img.get(attr):
            candidates.append(img[attr])
    for candidate in candidates:
        if candidate.startswith("data:"):
            continue
        return unwrap_next_image(urljoin(base, candidate))
    return None


def _is_logo_img(img) -> bool:
    return (img.get("alt") or "").strip().lower().endswith(" logo")


def _brand_from_alt(img) -> str:
    alt = (img.get("alt") or "").strip()
    return alt[: -len(" logo")].strip() if alt.lower().endswith(" logo") else ""


# ---------------------------------------------------------------------------
# freestuff.com
# ---------------------------------------------------------------------------

_DEAL_PATH = re.compile(r"^/deals/\d{4}/\d{2}/[^/]+/?$")
_LABELS = [("free trial", "freeTrial"), ("freebie", "freePerk")]


def _norm_deal_url(href: str, base: str) -> str | None:
    absolute = urljoin(base, href).split("#")[0].split("?")[0]
    parsed = urlparse(absolute)
    if parsed.hostname and parsed.hostname.endswith("freestuff.com") and _DEAL_PATH.match(parsed.path):
        return absolute if absolute.endswith("/") else absolute + "/"
    return None


def parse_freestuff_listing(html: str, base: str = FS_BASE) -> list[dict]:
    """The Free trials list page -> one dict per card, in page order.

    Finds cards by their link to a /deals/YYYY/MM/slug/ page, so it does not depend on CSS class names.
    Returns: [{"url", "brand", "title", "kind", "logo"}]
    """
    soup = BeautifulSoup(html, "lxml")
    by_url: dict[str, list] = {}
    for a in soup.find_all("a", href=True):
        url = _norm_deal_url(a["href"], base)
        if url:
            by_url.setdefault(url, []).append(a)

    def deal_urls_inside(node) -> set[str]:
        return {u for a in node.find_all("a", href=True) if (u := _norm_deal_url(a["href"], base))}

    items = []
    for url, anchors in by_url.items():
        # The card is the biggest ancestor that still contains only this one deal.
        card = anchors[0]
        while card.parent is not None and card.parent.name not in ("body", "html", "[document]"):
            if len(deal_urls_inside(card.parent)) > 1:
                break
            card = card.parent

        img = next((i for a in anchors for i in a.find_all("img") if _is_logo_img(i)), None) \
            or next((i for i in card.find_all("img") if _is_logo_img(i)), None)
        title = next((clean(a.get_text()) for a in anchors
                      if clean(a.get_text()) and not clean(a.get_text()).lower().endswith(" logo")), "")

        card_text = clean(card.get_text(" ")).lower()
        kind = next((k for label, k in _LABELS if label in card_text), None)
        if not title or kind is None:
            continue  # not a trial/freebie card (samples, sweepstakes, ...)

        items.append({
            "url": url,
            "brand": _brand_from_alt(img) if img is not None else "",
            "title": title,
            "kind": kind,
            "logo": best_img_url(img, base) if img is not None else None,
        })
    return items


def parse_freestuff_detail(html: str, url: str) -> dict:
    """One /deals/... page -> whatever extra facts it has. Every key is optional."""
    soup = BeautifulSoup(html, "lxml")
    main = soup.find("main") or soup
    h1 = main.find("h1")
    text = main.get_text("\n")
    text = text.split("Similar freebies")[0]  # don't read other offers' details
    out: dict = {}

    # Logo: the nearest "<Brand> logo" image above the heading.
    if h1 is not None:
        img = next((i for i in h1.find_all_previous("img") if _is_logo_img(i)), None)
    else:
        img = None
    img = img or next((i for i in soup.find_all("img") if _is_logo_img(i)), None)
    if img is not None:
        out["logo"] = best_img_url(img, url)
        out["brand"] = _brand_from_alt(img)

    # The real sign-up link.
    for a in main.find_all("a", href=True):
        if re.search(r"claim on brand site|claim (?:this )?offer|claim (?:this )?deal", a.get_text(), re.I):
            out["signUpURL"] = urljoin(url, a["href"])
            break

    # Summary: the first paragraph under the heading.
    if h1 is not None:
        p = h1.find_next("p")
        if p is not None and len(clean(p.get_text())) > 15:
            out["summary"] = clean(p.get_text())

    price = find_price(text)
    if price:
        out["priceAfterTrial"], out["billingPeriod"] = price

    m = re.search(r"Last checked\s*(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})", text)
    if m:
        for fmt in ("%d %b %Y", "%d %B %Y"):
            try:
                out["lastChecked"] = datetime.strptime(m.group(1), fmt).date().isoformat()
                break
            except ValueError:
                pass

    # "What you get": the short paragraphs under that heading, for the app's About screen.
    heading = next((h for h in main.find_all(["h2", "h3"]) if clean(h.get_text()).lower() == "what you get"), None)
    if heading is not None:
        details = []
        for sib in heading.find_next_siblings():
            if sib.name in ("h1", "h2", "h3"):
                break
            text = clean(sib.get_text(" "))
            if 6 <= len(text) <= 300 and text.lower() not in ("terms apply.", "terms apply"):
                details.append(text)
        if details:
            out["details"] = details[:4]

    out["requiresPaymentCard"] = not re.search(r"no (?:credit )?card|without (?:a )?card", text, re.I)

    # Eligibility: the first sentence that talks about who can get it.
    m = re.search(r"((?:only available|new (?:customers|members|subscribers|users)|first-time|first time)[^.;\n]*)", text, re.I)
    if m:
        sentence = clean(m.group(1))
        out["eligibility"] = (sentence[0].upper() + sentence[1:])[:140]

    return out


def build_freestuff_offer(item: dict, detail: dict | None, *, featured: bool, now_iso: str) -> dict:
    detail = detail or {}
    title = item["title"]
    brand = detail.get("brand") or item["brand"] or re.sub(r"^Free\s+(?:[\d-]+\s*\w+\s+)?", "", title).strip()
    summary = detail.get("summary") or title

    offer: dict = {
        "id": "fs-" + slugify(urlparse(item["url"]).path.rstrip("/").rsplit("/", 1)[-1]),
        "name": brand,
        "summary": summary,
        "category": classify(brand, title),
        "kind": item["kind"],
        "requiresPaymentCard": bool(detail.get("requiresPaymentCard", item["kind"] == "freeTrial")) and item["kind"] == "freeTrial",
        "signUpURL": detail.get("signUpURL") or item["url"],
        "isFeatured": featured,
        "lastVerified": now_iso,
        "source": FS_SOURCE,
        "sourcePageURL": item["url"],     # the FreeStuff page this offer was read from
        "_raw": summary,                  # source wording; wording.py replaces it and removes this
    }
    duration = find_duration(title) or find_duration_after_for(summary)
    if duration and item["kind"] == "freeTrial":
        offer["duration"] = duration
    if item["kind"] == "freeTrial":
        if "priceAfterTrial" in detail:
            offer["priceAfterTrial"] = detail["priceAfterTrial"]
            offer["billingPeriod"] = detail["billingPeriod"]
    if detail.get("eligibility"):
        offer["eligibility"] = detail["eligibility"]
    if detail.get("details"):
        offer["details"] = detail["details"]
    logo = detail.get("logo") or item.get("logo")
    if logo:
        offer["logoURL"] = logo
    return offer


# ---------------------------------------------------------------------------
# thefreebieguy.com/birthday-freebies
# ---------------------------------------------------------------------------

SECTION_CATEGORY = [
    ("restaurant", "food"), ("fast-food", "food"), ("coffee", "food"), ("drink", "food"),
    ("dessert", "food"), ("beauty", "shopping"), ("shopping", "shopping"),
    ("entertainment", "other"), ("kids", "other"), ("more birthday", "other"),
]

# Badges under each store name. Longest first so "Purchase required online" wins over "Purchase required".
_FLAG_TO_ELIGIBILITY = {
    "Purchase required online": "Purchase required online",
    "Previous purchase required": "Needs a previous purchase",
    "Purchase required": "Purchase required",
    "Paid membership required": "Paid membership required",
    "Reward varies by tier": "Reward varies by membership tier",
    "Eligibility requirements": "Eligibility requirements apply",
    "New card fee applies": "New card fee applies",
    "Birthday discount": None,  # informational, the summary already says it's a discount
    "Bonus points": None,
    "Birthday only": None,
}
_FLAG_RE = re.compile("|".join(re.escape(f) for f in sorted(_FLAG_TO_ELIGIBILITY, key=len, reverse=True)), re.I)


def parse_tfg_birthday(html: str, base: str = "https://thefreebieguy.com/birthday-freebies/") -> list[dict]:
    """The birthday page -> one dict per store row.

    Walks headings and tables in page order. The heading above a table decides the category.
    Returns: [{"name", "url", "text", "flags", "section"}]
    """
    soup = BeautifulSoup(html, "lxml")
    root = soup.find("article") or soup.find("main") or soup
    section = ""
    rows = []
    for node in root.find_all(["h2", "h3", "table"]):
        if node.name in ("h2", "h3"):
            section = clean(node.get_text())
            continue
        for tr in node.find_all("tr"):
            cells = tr.find_all("td", recursive=False)
            if len(cells) < 2:
                continue  # header row
            link = cells[0].find("a", href=True)
            if link is None:
                continue
            href = link["href"].strip()
            if href.startswith("#"):
                continue  # the "last-minute" table points at page anchors; those stores are listed again below
            url = urljoin(base, href)
            if urlparse(url).scheme not in ("http", "https"):
                continue
            name = clean(link.get_text())
            leftover = clean(cells[0].get_text(" ")).replace(name, "", 1)
            flags = []
            for m in _FLAG_RE.finditer(leftover):
                canonical = next(f for f in _FLAG_TO_ELIGIBILITY if f.lower() == m.group(0).lower())
                flags.append(canonical)
            text = clean(cells[1].get_text(" "))
            if name and text:
                rows.append({"name": name, "url": url, "text": text, "flags": flags, "section": section})
    return rows


def build_tfg_offers(rows: list[dict], *, now_iso: str) -> list[dict]:
    offers, used_ids = [], set()
    for row in rows:
        category = "other"
        heading = row["section"].lower()
        for keyword, cat in SECTION_CATEGORY:
            if keyword in heading:
                category = cat
                break

        base_id = "bday-" + slugify(row["name"])
        offer_id, n = base_id, 2
        while offer_id in used_ids:
            offer_id, n = f"{base_id}-{n}", n + 1
        used_ids.add(offer_id)

        offer: dict = {
            "id": offer_id,
            "name": row["name"],
            "summary": f"Birthday: {row['text']}",
            "category": category,
            "kind": "freePerk",
            "requiresPaymentCard": False,
            "signUpURL": row["url"],
            "isFeatured": False,
            "lastVerified": now_iso,
            "source": TFG_SOURCE,
            "sourcePageURL": TFG_PAGE,
            "_raw": row["text"],          # source wording; wording.py replaces it and removes this
        }
        validity = find_validity(row["text"])
        if validity:
            offer["duration"] = validity
        eligibility = [_FLAG_TO_ELIGIBILITY[f] for f in row["flags"] if _FLAG_TO_ELIGIBILITY[f]]
        if eligibility:
            offer["eligibility"] = " · ".join(dict.fromkeys(eligibility))
        logo = favicon_logo(row["url"])
        if logo:
            offer["logoURL"] = logo
        offers.append(offer)
    return offers
