"""Optional online card lookup. Only TCGdex URLs are used for downloads."""

import json
import re
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

API = "https://api.tcgdex.net/v2/en"
CARD_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}")


def _json(url: str):
    with urlopen(Request(url, headers={"User-Agent": "PokeScan-Lab/1.0"}), timeout=12) as response:
        return json.load(response)


def search_cards(name: str) -> list[dict]:
    if len(name.strip()) < 2:
        return []
    cards = _json(f"{API}/cards?{urlencode({'name': name.strip()})}")
    if not isinstance(cards, list):
        raise ValueError("TCGdex returned an unexpected search result.")
    return [{"id": c["id"], "name": c["name"], "number": c.get("localId", "")}
            for c in cards[:40] if c.get("id") and c.get("name")]


def card_details(card_id: str) -> dict:
    if not CARD_ID.fullmatch(card_id) or ".." in card_id:
        raise ValueError("Invalid TCGdex card ID.")
    card = _json(f"{API}/cards/{card_id}")
    if not isinstance(card, dict) or card.get("id") != card_id:
        raise ValueError("TCGdex did not return that card.")
    image = card.get("image", "")
    parsed = urlparse(image)
    if parsed.scheme != "https" or parsed.hostname != "assets.tcgdex.net":
        raise ValueError("This card has no supported reference picture.")
    return {
        "id": card_id, "name": card["name"], "set": card["set"]["name"],
        "number": str(card["localId"]), "language": "en", "image_url": image + "/high.webp",
    }
