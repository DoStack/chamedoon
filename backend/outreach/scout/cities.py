"""The six cities the scout works for, and the spellings the database holds for them."""

from __future__ import annotations

CITIES = ("Toronto", "Montreal", "Vancouver", "Berlin", "Hamburg", "Cologne")
COUNTRY = {"Toronto": "CA", "Montreal": "CA", "Vancouver": "CA", "Berlin": "DE", "Hamburg": "DE", "Cologne": "DE"}
CURRENCY = {"CA": "CAD", "DE": "EUR"}
REGION = {"Toronto": "ON", "Montreal": "QC", "Vancouver": "BC"}
FA = {"Toronto": "تورنتو", "Montreal": "مونترال", "Vancouver": "ونکوور", "Berlin": "برلین", "Hamburg": "هامبورگ", "Cologne": "کلن"}
# What `home_homesource.default_city` and `home_homelisting.city` may hold for each city (Köln also exists as mojibake).
ALIASES = {
    "toronto": "Toronto",
    "montreal": "Montreal",
    "montréal": "Montreal",
    "vancouver": "Vancouver",
    "berlin": "Berlin",
    "hamburg": "Hamburg",
    "cologne": "Cologne",
    "köln": "Cologne",
    "koln": "Cologne",
    "kã¶ln": "Cologne",
    "kÃ¶ln".lower(): "Cologne",
}


def canon(city: str) -> str:
    """The scout's name for a city, or "" when it is not one of the six."""
    return ALIASES.get((city or "").strip().lower(), "")


def spellings(city: str) -> list[str]:
    """Every value a city column may hold for this city (case-sensitive matching in SQL)."""
    out = {city, city.lower()}
    out.update(alias for alias, name in ALIASES.items() if name == city)
    out.update(alias.title() for alias, name in ALIASES.items() if name == city)
    if city == "Cologne":
        out.update({"Köln", "KÃ¶ln"})
    return sorted(out)
