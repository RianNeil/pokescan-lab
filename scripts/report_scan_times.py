"""Summarize saved scan timings and failures on this device."""

import argparse
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pokescan.storage import scan_event_report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    events = scan_event_report()
    times = sorted(event["elapsed_ms"] for event in events)
    report = {"scan_count": len(times), "median_ms": statistics.median(times) if times else None,
              "p95_ms": times[math.ceil(.95 * len(times)) - 1] if times else None,
              "outcomes": dict(Counter(event["outcome"] for event in events)),
              "note": "Time covers the local capture request, including camera and matching."}
    rendered = json.dumps(report, indent=2)
    print(rendered)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
