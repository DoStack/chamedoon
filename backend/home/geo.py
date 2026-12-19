"""The exact spot of a home, only when its post gives one (decision 2026-10-27: the exact address, no approximation).

Exact means a street with its house number, or a full Canadian postcode (A1A 1A1, the centroid of its few addresses).
A neighbourhood, a street without a number, a German postcode alone or a city never gives a pin.

Each offer is looked at once (`geo_checked_at`), in the housing job, a few per run; `home_geo --backfill` does the rest.
Nothing is looked up when a listing is viewed.

- Street + number: Photon (komoot, OpenStreetMap data), at most one request a second, only an answer of type house whose
  number and street match what the post wrote, inside the box of the metro's areas.
- Canadian postcode: GeoNames CA_full (CC BY 4.0, credited under the map), one download kept for 30 days.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import tempfile
import time
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger("home")

PHOTON_URL = "https://photon.komoot.io/api/"
GEONAMES_CA_URL = "https://download.geonames.org/export/zip/CA_full.csv.zip"
USER_AGENT = "Chamedoon/1.0 (+https://chamedoon.info)"
TIMEOUT = 10
PHOTON_GAP = 1.1  # seconds between requests: the public server asks for fair use
GEONAMES_MAX_AGE = 30 * 86400
BOX_MARGIN = 0.25  # degrees around the metro's area points (~25 km)
JOB_BATCH = 15
HOUSE = "house"
POSTCODE = "postcode"

_L = "A-Za-zÀ-ÿĀ-žß"
CA_POSTCODE = re.compile(r"(?<![A-Za-z0-9])([ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z])[ -]?(\d[ABCEGHJ-NPRSTV-Z]\d)(?![A-Za-z0-9])", re.I)
CA_SUFFIX = (
    r"street|st|avenue|ave|av|road|rd|boulevard|blvd|boul|drive|dr|crescent|cres|court|crt|ct|way|lane|ln|place|pl|"
    r"terrace|terr|parkway|pkwy|circle|cir|trail|trl|gate|square|sq|highway|hwy|grove|gr|heights|hts|mews|row|walk|line"
)
# «6550 Sherbrooke Street West», «300 front st w», «1 Silver Aspen Drive».
CA_ENGLISH = re.compile(
    rf"(?<![\w-])(\d{{1,5}})[a-z]?,?\s+((?:[{_L}'.]+\s+){{0,3}}?[{_L}'.]*[{_L}])\s+({CA_SUFFIX})\.?(?:\s+(west|east|north|south|w|e|n|s|ouest|est|nord|sud|o)\b)?(?![{_L}])",
    re.I,
)
# «6925 rue Notre-Dame», «3505 av. Papineau», «5055 chemin de la Côte-des-Neiges».
CA_FRENCH = re.compile(
    rf"(?<![\w-])(\d{{1,5}})[a-z]?,?\s+(rue|avenue|av|boulevard|boul|blvd|chemin|ch|place|montée|montee|rang|côte|cote)\.?\s+((?:(?:de|du|des|de la|d'|l')\s*)?[{_L}][{_L}'-]*(?:\s+[{_L}][{_L}'-]*){{0,3}})",
    re.I,
)
DE_SUFFIX = r"straße|strasse|str\.?|weg|allee|platz|damm|ring|ufer|gasse|chaussee|steig|pfad|zeile|markt|promenade|stieg|kamp"
# «Adalbertstraße 10», «Karl-Marx-Str. 5», «Am Kupfergraben 6»-like forms are left out on purpose.
DE_STREET = re.compile(rf"(?<![\w-])([{_L}][{_L}.-]*(?:{DE_SUFFIX}))\s*(\d{{1,4}}[a-z]?)(?![\w])", re.I)
DE_SPLIT = re.compile(rf"(?<![\w-])([{_L}][{_L}-]*)\s+({DE_SUFFIX})\s*(\d{{1,4}}[a-z]?)(?![\w])", re.I)
# A number with a street right after «near», «5 min to» or «نزدیک» is somewhere else, not the home.
NOT_HERE = re.compile(r"(near|nearby|close to|next to|walk(?:ing)? (?:distance )?to|min(?:ute)?s? (?:walk )?(?:to|from)|steps? (?:to|from)|from|to|across from|beside|opposite|نزدیک|کنار|نزدیکی|تا|از|روبروی)\s*$", re.I)
STOP_WORDS = {"min", "mins", "minute", "minutes", "walk", "to", "from", "km", "bed", "bedroom", "bedrooms", "bath", "and", "or", "the", "of", "per", "month", "sq", "ft", "floor"}


@dataclass
class Found:
    kind: str  # HOUSE or POSTCODE
    text: str  # what the post wrote, as shown back
    number: str = ""
    street: str = ""
    postcode: str = ""


@dataclass
class Spot:
    lat: float
    lng: float
    precision: str
    text: str


def plain(text: str) -> str:
    value = (text or "").replace("ß", "ss").casefold()
    value = "".join(ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch))
    value = re.sub(r"[^\w\s]", " ", value).replace("_", " ")
    return re.sub(r"\s+", " ", value).strip()


_SHORT = {
    "street": "st", "avenue": "ave", "av": "ave", "road": "rd", "boulevard": "blvd", "boul": "blvd", "drive": "dr", "crescent": "cres",
    "court": "ct", "crt": "ct", "lane": "ln", "place": "pl", "terrace": "terr", "parkway": "pkwy", "circle": "cir", "square": "sq",
    "highway": "hwy", "chemin": "ch", "west": "w", "east": "e", "north": "n", "south": "s", "ouest": "o", "strasse": "str",
}
_GENERIC = set(_SHORT) | set(_SHORT.values()) | {"rue", "de", "du", "des", "la", "le", "d", "l", "est", "nord", "sud", "weg", "allee", "platz", "the"}


def street_key(name: str) -> set[str]:
    """The words that name a street, without its kind or side: «Sherbrooke Street West» -> {sherbrooke}."""
    value = plain(name)
    value = re.sub(r"(str|strasse|weg|allee|platz|damm|ring|ufer|gasse|chaussee)\b", " ", value)
    words = {_SHORT.get(word, word) for word in value.split()}
    return {word for word in words if word not in _GENERIC and len(word) >= 3 and not word.isdigit()}


def _here(text: str, start: int) -> bool:
    return not NOT_HERE.search(text[max(0, start - 24) : start])


def find(text: str, country: str) -> list[Found]:
    """Exact places written in the text, best first: street + number before postcode."""
    text = text or ""
    found: list[Found] = []
    seen: set[tuple[str, str]] = set()

    def add(item: Found) -> None:
        key = (item.number, " ".join(sorted(street_key(item.street)))) if item.kind == HOUSE else ("", item.postcode)
        if key not in seen and (item.kind == POSTCODE or street_key(item.street)):
            seen.add(key)
            found.append(item)

    if country == "CA":
        for match in CA_ENGLISH.finditer(text):
            words = plain(match.group(2)).split()
            if not _here(text, match.start()) or any(word in STOP_WORDS for word in words):
                continue
            street = " ".join(part for part in (match.group(2), match.group(3), match.group(4)) if part)
            add(Found(HOUSE, match.group(0).strip(" ,"), match.group(1), street))
        for match in CA_FRENCH.finditer(text):
            if not _here(text, match.start()):
                continue
            street = f"{match.group(2)} {match.group(3)}"
            add(Found(HOUSE, match.group(0).strip(" ,"), match.group(1), street))
        for match in CA_POSTCODE.finditer(text):
            code = f"{match.group(1)} {match.group(2)}".upper()
            add(Found(POSTCODE, code, postcode=code))
    elif country == "DE":
        for match in DE_STREET.finditer(text):
            if _here(text, match.start()):
                add(Found(HOUSE, match.group(0).strip(), match.group(2), match.group(1)))
        for match in DE_SPLIT.finditer(text):
            if _here(text, match.start()):
                add(Found(HOUSE, match.group(0).strip(), match.group(3), f"{match.group(1)} {match.group(2)}"))
    found.sort(key=lambda item: item.kind != HOUSE)
    return found


# ---------------------------------------------------------------------------
# Lookups.


def _get_json(url: str, params: dict) -> dict:
    request = urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 - fixed https host
        return json.loads(response.read().decode("utf-8"))


_last_photon = 0.0


def photon(query: str, box: tuple[float, float, float, float] | None) -> list[dict]:
    global _last_photon
    wait = _last_photon + PHOTON_GAP - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    params = {"q": query, "limit": 5}
    if box:
        params["bbox"] = ",".join(f"{value:.4f}" for value in (box[1], box[0], box[3], box[2]))
    try:
        return list(_get_json(PHOTON_URL, params).get("features") or [])
    finally:
        _last_photon = time.monotonic()


def _number(value: str) -> str:
    return re.sub(r"\s+", "", (value or "").casefold())


def house_spot(item: Found, city: str, box: tuple[float, float, float, float] | None) -> Spot | None:
    """A house whose number and street are what the post wrote. Anything vaguer is no pin."""
    wanted = street_key(item.street)
    for feature in photon(f"{item.number} {item.street}, {city}".strip(", "), box):
        props = feature.get("properties") or {}
        lng, lat = (feature.get("geometry") or {}).get("coordinates") or (None, None)
        if lat is None or props.get("type") != "house":
            continue
        if re.match(r"\d+", _number(props.get("housenumber"))) is None:
            continue
        if re.match(r"\d+", _number(props.get("housenumber"))).group(0) != re.match(r"\d+", item.number).group(0):
            continue
        if not wanted <= street_key(props.get("street") or props.get("name") or ""):
            continue
        if box and not inside(lat, lng, box):
            continue
        return Spot(float(lat), float(lng), HOUSE, item.text)
    return None


def geonames_file() -> str:
    path = os.path.join(os.environ.get("HOME_GEO_CACHE") or tempfile.gettempdir(), "geonames-CA_full.zip")
    fresh = os.path.exists(path) and time.time() - os.path.getmtime(path) < GEONAMES_MAX_AGE
    if not fresh:
        request = urllib.request.Request(GEONAMES_CA_URL, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 - fixed https host
            data = response.read()
        zipfile.ZipFile(io.BytesIO(data)).testzip()
        part = f"{path}.part"
        with open(part, "wb") as handle:
            handle.write(data)
        os.replace(part, path)
    return path


def postcode_points(codes: set[str]) -> dict[str, tuple[float, float]]:
    """GeoNames points of these full postcodes. One pass over the file for the whole batch."""
    if not codes:
        return {}
    out: dict[str, tuple[float, float]] = {}
    with zipfile.ZipFile(geonames_file()) as archive:
        name = next(entry for entry in archive.namelist() if entry.endswith(".txt"))
        with archive.open(name) as raw:
            for line in io.TextIOWrapper(raw, encoding="utf-8"):
                parts = line.split("\t")
                if len(parts) > 10 and parts[1] in codes:
                    try:
                        out[parts[1]] = (float(parts[9]), float(parts[10]))
                    except ValueError:
                        continue
    return out


# ---------------------------------------------------------------------------
# Listings.


def inside(lat: float, lng: float, box: tuple[float, float, float, float]) -> bool:
    return box[0] <= lat <= box[2] and box[1] <= lng <= box[3]


def metro_box(listing, channels) -> tuple[float, float, float, float] | None:
    """(south, west, north, east) around the metro's area points. None: no areas, so no way to tell a wrong city."""
    from home.models import HomeArea
    from home.publish import route

    channel = route(listing, channels)
    city = channel.city if channel else (listing.home_area.city if listing.home_area_id else "")
    if not city:
        return None
    rows = list(HomeArea.objects.filter(country=listing.country, city__iexact=city, lat__isnull=False, lng__isnull=False).values_list("lat", "lng"))
    if not rows:
        return None
    lats = [float(lat) for lat, _ in rows]
    lngs = [float(lng) for _, lng in rows]
    return (min(lats) - BOX_MARGIN, min(lngs) - BOX_MARGIN, max(lats) + BOX_MARGIN, max(lngs) + BOX_MARGIN)


def listing_text(listing) -> str:
    post = listing.post.text if listing.post_id else ""
    return f"{listing.area or ''}\n{post or ''}"


def locate(listing, channels, codes: dict[str, tuple[float, float]]) -> Spot | None:
    box = metro_box(listing, channels)
    if box is None:
        return None
    city = listing.city or (listing.home_area.city if listing.home_area_id else "")
    for item in find(listing_text(listing), listing.country):
        if item.kind == HOUSE:
            spot = house_spot(item, city, box)
            if spot:
                return spot
        elif item.postcode in codes:
            lat, lng = codes[item.postcode]
            if inside(lat, lng, box):
                return Spot(lat, lng, POSTCODE, item.text)
    return None


def pending():
    from home.models import HomeListing, ListingKind, ListingStatus

    return (
        HomeListing.objects.filter(geo_checked_at__isnull=True, kind=ListingKind.OFFER)
        .filter(Q(status=ListingStatus.ACTIVE) | Q(status=ListingStatus.REPORTED))
        .select_related("post", "home_area")
        .order_by("-last_seen", "-pk")
    )


def save(listing, spot: Spot | None) -> None:
    from home.models import HomeListing

    values = {"geo_checked_at": timezone.now(), "geo_lat": None, "geo_lng": None, "geo_precision": "", "geo_text": ""}
    if spot:
        values.update(geo_lat=Decimal(f"{spot.lat:.6f}"), geo_lng=Decimal(f"{spot.lng:.6f}"), geo_precision=spot.precision, geo_text=spot.text[:120])
    HomeListing.objects.filter(pk=listing.pk).update(**values)
    for key, value in values.items():
        setattr(listing, key, value)


def locate_pending(*, limit: int = JOB_BATCH, stop_at: float | None = None) -> dict:
    """Pins for offers not looked at yet. A lookup that fails leaves the listing for a later run."""
    from home.publish import city_channels

    out = {"ok": True, "checked": 0, "pinned": 0, "failed": 0}
    batch = list(pending()[:limit])
    if not batch:
        return out
    channels = city_channels()
    wanted = {item.postcode for listing in batch for item in find(listing_text(listing), listing.country) if item.kind == POSTCODE}
    try:
        codes = postcode_points(wanted)
    except Exception:  # noqa: BLE001 - no postcodes this run; street lookups still go
        logger.exception("geo_geonames_failed")
        codes = None
    for listing in batch:
        if stop_at is not None and time.monotonic() >= stop_at:
            break
        has_code = any(item.kind == POSTCODE for item in find(listing_text(listing), listing.country))
        try:
            spot = locate(listing, channels, codes or {})
        except Exception:  # noqa: BLE001 - try again next run
            logger.warning("geo_lookup_failed listing=%s", listing.pk, exc_info=True)
            out["failed"] += 1
            continue
        if spot is None and has_code and codes is None:
            out["failed"] += 1
            continue
        save(listing, spot)
        out["checked"] += 1
        out["pinned"] += 1 if spot else 0
    return out


def pin(listing) -> dict | None:
    """What the detail screen shows: only an exact spot, never a guess."""
    if listing.geo_lat is None or listing.geo_lng is None or listing.geo_precision not in {HOUSE, POSTCODE}:
        return None
    return {"lat": float(listing.geo_lat), "lng": float(listing.geo_lng), "precision": listing.geo_precision}
