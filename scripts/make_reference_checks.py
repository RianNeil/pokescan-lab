"""Make repeatable simulated camera pictures from downloaded references.

These are smoke checks, not held-out photographs or evidence of real accuracy.
"""

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pokescan.image_preprocessing import read_image


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, default=ROOT / "data/modern_library/index.json")
    parser.add_argument("--output", type=Path, default=ROOT / "data/evaluation/simulated")
    args = parser.parse_args()
    index = json.loads(args.index.read_text(encoding="utf-8"))
    args.output.mkdir(parents=True, exist_ok=True)
    samples = []
    for i, card in enumerate(index["cards"]):
        picture = read_image(args.index.parent / card["local_image"])
        picture = cv2.resize(picture, (300, 413), interpolation=cv2.INTER_AREA)
        # Fixed geometry and lighting make repeated runs comparable.
        canvas = np.full((600, 520, 3), 45 + i % 4 * 5, dtype=np.uint8)
        source = np.float32([[0, 0], [299, 0], [299, 412], [0, 412]])
        target = np.float32([[105 + i % 5, 85], [408, 99 + i % 7], [396, 515], [93, 501]])
        transform = cv2.getPerspectiveTransform(source, target)
        warped = cv2.warpPerspective(picture, transform, (520, 600))
        mask = cv2.warpPerspective(np.full((413, 300), 255, np.uint8), transform, (520, 600))
        canvas[mask > 0] = warped[mask > 0]
        canvas = cv2.convertScaleAbs(canvas, alpha=.82 + (i % 4) * .04, beta=3)
        filename = f"{card['id']}.jpg"
        if not cv2.imwrite(str(args.output / filename), canvas, [cv2.IMWRITE_JPEG_QUALITY, 88]):
            raise OSError(f"Could not write {filename}")
        samples.append({"photo": filename, "card_id": card["id"]})
    manifest = {"version": "modern-simulated-v1", "kind": "synthetic_reference_derived",
                "note": "Uses the same artwork as the reference library. Not a held-out camera test.",
                "samples": samples}
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                                               encoding="utf-8")
    print(f"Created {len(samples)} simulated checks in {args.output}")


if __name__ == "__main__":
    main()
