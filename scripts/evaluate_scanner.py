"""Evaluate exact-printing guesses on a labeled local photo list."""

import argparse
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pokescan.card_matching import CardMatcher, MODEL_NAME, MODEL_SETTINGS
from pokescan.image_preprocessing import preprocess_card_image, read_image


def percentile95(values: list[float]) -> float | None:
    return sorted(values)[math.ceil(.95 * len(values)) - 1] if values else None


def evaluate(matcher: CardMatcher, manifest: Path, printed: bool) -> dict:
    data = json.loads(manifest.read_text(encoding="utf-8"))
    samples = data.get("samples", [])
    if not samples:
        raise ValueError("The manifest needs at least one labeled photo.")
    rows = []
    for sample in samples:
        path = Path(sample["photo"])
        if not path.is_absolute():
            path = manifest.parent / path
        expected = sample["card_id"]
        started = time.perf_counter()
        try:
            prepared = preprocess_card_image(read_image(path), include_detail=printed)
            match = matcher.match_processed_image(
                prepared.image, detail_image=prepared.detail_image, use_printed_clues=printed,
            )
            ids = [guess["id"] for guess in match["guesses"]]
            row = {
                "photo": sample["photo"], "expected_id": expected, "guesses": ids,
                "top_1": bool(ids and ids[0] == expected), "top_3": expected in ids,
                "edge_found": prepared.card_edge_found,
                "printed_clue_available": match.get("printed_clues", {}).get("available", False),
                "library_version": match["reference_library_version"],
            }
        except (OSError, ValueError, RuntimeError) as error:
            row = {"photo": sample["photo"], "expected_id": expected, "error": str(error),
                   "top_1": False, "top_3": False}
        row["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
        rows.append(row)
    times = sorted(row["elapsed_ms"] for row in rows)
    count = len(rows)
    median = (times[(count - 1) // 2] + times[count // 2]) / 2
    return {
        "model": MODEL_NAME, "model_settings": MODEL_SETTINGS,
        "model_sha256": matcher.model_sha256,
        "reference_library_version": matcher.reference_library_version,
        "dataset_version": data.get("version", "unversioned"),
        "dataset_kind": data.get("kind", "unspecified"),
        "scanner": "visual plus printed clues" if printed else "visual only",
        "sample_count": count,
        "top_1_accuracy": sum(row["top_1"] for row in rows) / count,
        "top_3_accuracy": sum(row["top_3"] for row in rows) / count,
        "errors": sum("error" in row for row in rows),
        "median_ms": median, "p95_ms": percentile95(times), "samples": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--compare-printed", action="store_true", help="Also try optional Tesseract clues")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    matcher = CardMatcher()
    reports = [evaluate(matcher, args.manifest, False)]
    if args.compare_printed:
        reports.append(evaluate(matcher, args.manifest, True))
    result = json.dumps(reports, indent=2, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(result + "\n", encoding="utf-8")
    for report in reports:
        print(f"{report['scanner']}: {report['sample_count']} photos, "
              f"top-1 {report['top_1_accuracy']:.1%}, top-3 {report['top_3_accuracy']:.1%}, "
              f"median {report['median_ms']:.1f} ms, p95 {report['p95_ms']:.1f} ms, "
              f"errors {report['errors']}")
    if not args.output:
        print(result)


if __name__ == "__main__":
    main()
