"""What Telegram chat folders every agent account should have: one per city (its ad groups and our city channel) and one per country for
country groups. The worker builds them on each account from the chats it already is in; it never joins anything for a folder.
Titles start with "CHM " and stay within Telegram's 12 characters."""

from __future__ import annotations

from adminyar.models import TargetGroup

PREFIX = "CHM "
MAX_TITLE = 12
COUNTRY = {"CA": "Canada", "DE": "Germany"}
SHORT = {"Vancouver": "Vancouv", "Mississauga": "Missis", "Saskatoon": "Saskat"}


def title_for(country: str, city: str) -> str:
    name = city.strip() if city else COUNTRY.get(country.upper(), country.upper())
    name = SHORT.get(name, name)
    return (PREFIX + name)[:MAX_TITLE].rstrip()


def _peer(username: str, tg_id) -> dict:
    return {"username": username or "", "tg_id": tg_id}


def plan() -> list[dict]:
    """[{title, peers: [{username, tg_id}]}], sorted by title. Every ad group with a channel; the channel itself joins its folder."""
    folders: dict[str, dict] = {}
    for group in TargetGroup.objects.filter(ad_allowed=True, channel__isnull=False).select_related("channel").order_by("pk"):
        ch = group.channel
        title = title_for(ch.country, ch.city)
        folder = folders.setdefault(title, {"title": title, "peers": [], "_seen": set()})
        for key, peer in ((("c", ch.pk), _peer(ch.username, ch.chat_id)), (("g", group.pk), _peer(group.username, group.chat_id))):
            if key not in folder["_seen"] and (peer["username"] or peer["tg_id"]):
                folder["_seen"].add(key)
                folder["peers"].append(peer)
    # Telegram caps folders per account (10, more with Premium): biggest cities first, country folders last.
    countries = {PREFIX + name for name in COUNTRY.values()}
    ordered = sorted(folders.values(), key=lambda f: (f["title"] in countries, -len(f["peers"]), f["title"]))
    return [{"title": f["title"], "peers": f["peers"]} for f in ordered]
