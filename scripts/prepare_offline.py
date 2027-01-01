"""Prepare or check the local model and card vectors before going offline."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pokescan.card_matching import CardMatcher, MODEL_PATH
from pokescan.storage import DEFAULT_DATABASE_PATH, load_card_library_records


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check saved files without downloading or building")
    args = parser.parse_args()
    if args.check:
        from pokescan.card_matching import MODEL_NAME, _sha256, MODEL_SETTINGS
        import hashlib
        import json
        from pokescan.storage import load_card_reference_records
        if not MODEL_PATH.is_file() or not DEFAULT_DATABASE_PATH.is_file():
            raise SystemExit("The model or local database is missing. Run without --check while online.")
        settings_hash = hashlib.sha256(json.dumps(MODEL_SETTINGS, sort_keys=True).encode()).hexdigest()
        records = load_card_reference_records(model_sha256=_sha256(MODEL_PATH),
                                               settings_sha256=settings_hash)
        if not records or any(r["vector_blob"] is None or not (ROOT / r["image_path"]).is_file()
                              for r in records):
            raise SystemExit("Some local pictures or vectors are missing. Run without --check.")
        print(f"Ready: {len(records)} saved pictures with {MODEL_NAME} vectors.")
        return
    matcher = CardMatcher()
    print(f"Ready: {len(matcher.references)} saved pictures. Library {matcher.reference_library_version}.")
    print(f"Exact card printings: {len(load_card_library_records())}.")


if __name__ == "__main__":
    main()
