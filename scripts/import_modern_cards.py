"""Download a local sample of modern card references from TCGdex."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.download_reference_cards import build_index

MANIFEST = ROOT / "data" / "modern_sets.json"
OUTPUT = ROOT / "data" / "modern_library"


def selected_cards(sets: list[dict], set_ids: list[str], count: int | None) -> list[dict]:
    chosen = [s for s in sets if s["id"] in set_ids]
    if len(chosen) != len(set(set_ids)):
        raise ValueError("An unknown set ID was requested.")
    names = {}
    for card_set in chosen:
        for card in card_set["cards"]:
            names.setdefault(card["name"].casefold(), set()).add(card_set["id"])
    result = []
    for card_set in chosen:
        cards = sorted(card_set["cards"], key=lambda c: c["id"])
        # Prefer one printing per shared name before taking duplicate art variants.
        shared = {}
        remaining = []
        for card in cards:
            name = card["name"].casefold()
            if len(names[name]) > 1 and name not in shared:
                shared[name] = card
            else:
                remaining.append(card)
        cards = list(shared.values()) + remaining
        for card in cards[:count]:
            result.append({
                "id": card["id"], "name": card["name"], "set": card_set["name"],
                "number": card["local_id"], "language": "en",
            })
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sets", nargs="+", default=["me06", "30th", "me02.5"],
                        help="TCGdex set IDs from data/modern_sets.json")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--per-set", type=int, default=12, help="Maximum cards per set")
    group.add_argument("--all", action="store_true", help="Download every card in the selected sets")
    args = parser.parse_args()
    if args.per_set < 1:
        parser.error("--per-set must be positive")
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    cards = selected_cards(data["sets"], args.sets, None if args.all else args.per_set)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    # The existing index builder records image URLs and validates each download.
    selection = OUTPUT / "selection.json"
    previous = {}
    old_index = OUTPUT / "index.json"
    if old_index.is_file():
        previous = {card["id"]: card for card in json.loads(old_index.read_text(encoding="utf-8"))["cards"]}
    selection.write_text(json.dumps({"source_url": data["source_url"], "cards": cards},
                                    ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    build_index(selection, OUTPUT, reuse_images=True)
    index = json.loads(old_index.read_text(encoding="utf-8"))
    previous.update({card["id"]: card for card in index["cards"]})
    index["cards"] = list(previous.values())
    old_index.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Saved {len(previous)} reference cards in the local modern library. Restart PokéScan to load their vectors.")


if __name__ == "__main__":
    main()
