"""Small offline checks for the scanner. No Pi camera or internet is needed."""

import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from pokescan.image_quality import check_photo_quality
from pokescan.printed_clues import rerank_with_clues
from pokescan.storage import (
    deactivate_reference, initialize_database, load_scan_record, register_card_reference,
    save_scan_result, save_scan_selection, upsert_card_record,
)
from scripts.import_modern_cards import selected_cards


class ScannerChecks(unittest.TestCase):
    def test_capture_and_saved_photos_without_pi(self):
        from pokescan import main
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            database = root / "data/scanner.sqlite3"
            initialize_database(database)
            upsert_card_record(card_id="a", name="Eevee", set_name="Delta Reign",
                               collector_number="078", database_path=database)

            class Camera:
                def start_and_capture_file(self, path, **kwargs):
                    cv2.imwrite(path, np.full((480, 640, 3), 80, np.uint8))

                def close(self):
                    pass

            class Matcher:
                def match_processed_image(self, *args, **kwargs):
                    return {"model": "test", "reference_library_version": "v1", "matching_ms": 5,
                            "guesses": [{"id": "a", "score": .8}], "printed_clues": {"available": False}}

            original = root / "original.jpg"
            cleaned = root / "cleaned.jpg"
            with patch.dict("sys.modules", {"picamera2": types.SimpleNamespace(Picamera2=Camera)}), \
                 patch.multiple(main, PROJECT_ROOT=root, DEFAULT_DATABASE_PATH=database,
                                ORIGINAL_PHOTO=original, CLEANED_PHOTO=cleaned), \
                 patch.object(main, "get_matcher", return_value=Matcher()):
                result = main.capture_photo()
                scan = main.get_saved_scan(result["scan_id"])
                self.assertEqual(scan["candidates"][0]["card_id"], "a")
                self.assertTrue((root / scan["original_photo_path"]).is_file())
                self.assertTrue((root / scan["cleaned_photo_path"]).is_file())
                self.assertEqual(result["status"], "matched")

    def test_exact_printings_and_correction_survive_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "scanner.sqlite3"
            initialize_database(db)
            for card_id, card_set in (("a-1", "Delta Reign"), ("b-1", "30th Celebration")):
                upsert_card_record(card_id=card_id, name="Eevee", set_name=card_set,
                                   collector_number="1", database_path=db)
                register_card_reference(card_id=card_id, image_path=card_id + ".jpg",
                                        image_sha256=card_id, database_path=db)
            save_scan_result(scan_id="scan", original_photo_path="a.jpg", cleaned_photo_path="b.jpg",
                             card_edge_found=True, matching_method="test", matching_version="v1",
                             reference_library_version="lib", matching_ms=10,
                             candidates=[{"id": "a-1", "score": .8}, {"id": "b-1", "score": .7}],
                             database_path=db)
            save_scan_selection(scan_id="scan", card_id="b-1", selection_kind="corrected", database_path=db)
            record = load_scan_record("scan", db)
            self.assertEqual(record["final_card_id"], "b-1")
            self.assertEqual([c["set_name"] for c in record["candidates"]], ["Delta Reign", "30th Celebration"])

    def test_removed_example_stays_removed_after_sync(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "scanner.sqlite3"
            initialize_database(db)
            upsert_card_record(card_id="a", name="Eevee", set_name="Set", collector_number="1", database_path=db)
            first = register_card_reference(card_id="a", image_path="one", image_sha256="1", database_path=db)
            register_card_reference(card_id="a", image_path="two", image_sha256="2", database_path=db)
            self.assertTrue(deactivate_reference(first, db))
            register_card_reference(card_id="a", image_path="one", image_sha256="1", reactivate=False, database_path=db)
            self.assertFalse(deactivate_reference(first, db))

    def test_clues_fall_back_and_require_set_and_number(self):
        cards = [{"id": "a", "set": "Delta Reign", "number": "078", "score": .70},
                 {"id": "b", "set": "30th Celebration", "number": "078", "score": .68}]
        self.assertEqual(rerank_with_clues(cards, {"available": False}), cards)
        ranked = rerank_with_clues(cards, {"available": True, "number": "78", "total": "128",
                                          "text": ["30th Celebration 078/128"]})
        self.assertEqual(ranked[0]["id"], "b")
        self.assertEqual(ranked[0]["score"], .68)

    def test_quality_and_sample_selection(self):
        self.assertTrue(check_photo_quality(np.zeros((100, 100, 3), np.uint8),
                                            card_edge_found=False)["hints"])
        sets = [{"id": "a", "name": "A", "cards": [
            {"id": "a1", "name": "Eevee", "local_id": "1"},
            {"id": "a2", "name": "Eevee", "local_id": "2"}]},
            {"id": "b", "name": "B", "cards": [{"id": "b1", "name": "Eevee", "local_id": "1"}]}]
        self.assertEqual([c["id"] for c in selected_cards(sets, ["a", "b"], 1)], ["a1", "b1"])


if __name__ == "__main__":
    unittest.main()
