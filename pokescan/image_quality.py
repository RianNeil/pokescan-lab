"""Simple photo-quality hints for the scanner screen."""

import cv2
import numpy as np


def check_photo_quality(image: np.ndarray, *, card_edge_found: bool) -> dict:
    """Flag possible problems without blocking a scan."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    clipped = float(np.mean(np.all(image >= 250, axis=2)))
    hints = []
    if not card_edge_found:
        hints.append("Move the whole card into the frame and keep its edges visible.")
    if sharpness < 65:
        hints.append("The picture may be blurry. Hold the card still and try again.")
    if clipped > .12:
        hints.append("Bright white areas may hide details. Move the light to reduce glare.")
    return {"sharpness": round(sharpness, 1), "bright_fraction": round(clipped, 3), "hints": hints,
            "note": "These are simple warnings and can be wrong."}
