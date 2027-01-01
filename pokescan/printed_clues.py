"""Optional, conservative experiment for reading printed card identifiers."""

import csv
import io
import re
import shutil
import subprocess

import cv2
import numpy as np


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def read_printed_clues(image: np.ndarray | None) -> dict:
    """Read a corrected card crop when Tesseract is available. Never guess on errors."""
    if image is None or not shutil.which("tesseract"):
        return {"available": False, "reason": "No corrected crop or Tesseract is unavailable"}
    height, width = image.shape[:2]
    # Include the lower edge where collector numbers appear, and the top for set text.
    regions = [image[round(height * .78):, :], image[:round(height * .16), :]]
    texts = []
    try:
        for region in regions:
            gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
            ok, encoded = cv2.imencode(".png", gray)
            if not ok:
                raise ValueError("Could not prepare text crop")
            process = subprocess.run(
                ["tesseract", "stdin", "stdout", "--psm", "11", "tsv"],
                input=encoded.tobytes(), capture_output=True, timeout=8, check=True,
            )
            rows = csv.DictReader(io.StringIO(process.stdout.decode("utf-8")), delimiter="\t")
            texts.append(" ".join(row["text"] for row in rows
                                  if row.get("text") and float(row.get("conf", "-1")) >= 65))
    except (OSError, ValueError, subprocess.SubprocessError, UnicodeError):
        return {"available": False, "reason": "Text could not be read safely"}
    numbers = sorted(set(re.findall(r"\b(\d{1,3})\s*/\s*(\d{1,3})\b", " ".join(texts))))
    if len(numbers) != 1:
        return {"available": False, "reason": "No single clear collector number", "text": texts}
    numerator, denominator = numbers[0]
    return {"available": True, "number": str(int(numerator)),
            "total": str(int(denominator)), "text": texts}


def rerank_with_clues(candidates: list[dict], clues: dict) -> list[dict]:
    """Use a printed fraction only as a supporting clue; retain visual scores."""
    if not clues.get("available"):
        return candidates
    ranked = []
    for card in candidates:
        number = str(card.get("number", "")).strip()
        match = re.fullmatch(r"0*(\d{1,3})\s*/\s*0*(\d{1,3})", number)
        number_match = bool(
            (match and str(int(match[1])) == clues["number"] and str(int(match[2])) == clues["total"])
            or (number.isdigit() and str(int(number)) == clues["number"])
        )
        set_text = _words(str(card.get("set", "")))
        readable_text = " " + _words(" ".join(clues.get("text", []))) + " "
        set_match = bool(set_text and f" {set_text} " in readable_text)
        # A number alone can occur in many sets. Only boost when the set is also readable.
        boost = .08 if number_match and set_match else 0
        ranked.append({**card, "printed_clue_match": bool(boost), "_rank": card["score"] + boost})
    return sorted(ranked, key=lambda c: (-c["_rank"], -c["score"], c["id"]))


def clean_ranked_candidates(candidates: list[dict]) -> list[dict]:
    return [{key: value for key, value in card.items() if key != "_rank"} for card in candidates]
