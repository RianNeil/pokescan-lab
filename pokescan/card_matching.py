"""Find the saved reference card pictures that look most like a scan.

MobileNetV2 was trained on ImageNet, not Pokémon cards. Its 1,000 output
scores are used as a small, repeatable image fingerprint for this baseline.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from pokescan.image_preprocessing import preprocess_card_image, read_image
from pokescan.reference_cards import DEFAULT_INDEX_PATH, load_reference_cards
from pokescan.storage import (
    DEFAULT_DATABASE_PATH,
    PROJECT_ROOT,
    initialize_database,
    load_card_reference_records,
    register_card_reference,
    save_card_reference_embedding,
    save_reference_with_embedding,
    upsert_card_record,
)


MODEL_NAME = "ONNX Model Zoo MobileNetV2-1.0-int8 (ImageNet)"
MODEL_URL = "https://github.com/onnx/models/raw/main/validated/vision/classification/mobilenet/model/mobilenetv2-12-int8.onnx"
MODEL_PATH = DEFAULT_INDEX_PATH.parent / "models" / "mobilenetv2-1.0-int8.onnx"
INPUT_SIZE = 224
VECTOR_SIZE = 1000
IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(1, 1, 3)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(1, 1, 3)
MODEL_SETTINGS = {
    "input_size": [INPUT_SIZE, INPUT_SIZE],
    "input_color": "RGB",
    "input_layout": "NCHW",
    "pixel_scale": "0..1",
    "normalization_mean": [0.485, 0.456, 0.406],
    "normalization_std": [0.229, 0.224, 0.225],
    "embedding": "L2-normalized 1,000 ImageNet output scores",
    "similarity": "cosine similarity; higher is closer",
    "onnx_runtime_execution_provider": "CPUExecutionProvider",
    "onnx_runtime_intra_op_threads": 2,
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sync_reference_index(
    index_path: Path = DEFAULT_INDEX_PATH,
    database_path: Path = DEFAULT_DATABASE_PATH,
) -> None:
    """Import saved starter-card details and pictures without loading the model."""
    if not index_path.is_file():
        return

    for card in load_reference_cards(index_path):
        card_id = str(card["id"])
        image_path = (index_path.parent / str(card["local_image"])).resolve()
        if not image_path.is_file():
            raise FileNotFoundError(
                f"Local reference image is missing for {card.get('name', card_id)}: {image_path}"
            )

        name = str(card.get("name") or card.get("tcgdex_name") or card_id)
        set_name = str(card.get("set") or card.get("tcgdex_set") or "Unknown set")
        collector_number = str(card.get("number") or card.get("tcgdex_local_id") or "Unknown")
        language = str(card.get("language") or "en")
        try:
            stored_path = image_path.relative_to(PROJECT_ROOT).as_posix()
        except ValueError:
            stored_path = str(image_path)
        source = str(card.get("source") or "TCGdex")
        image_sha256 = _sha256(image_path)

        upsert_card_record(
            card_id=card_id,
            name=name,
            set_name=set_name,
            collector_number=collector_number,
            language=language,
            reference_image_path=stored_path,
            reference_image_source=source,
            database_path=database_path,
        )
        register_card_reference(
            card_id=card_id,
            image_path=stored_path,
            image_sha256=image_sha256,
            image_source=source,
            image_source_url=card.get("download_url") or card.get("reference_image_source"),
            reactivate=False,
            database_path=database_path,
        )


def sync_local_libraries(database_path: Path = DEFAULT_DATABASE_PATH) -> None:
    """Import available downloaded libraries without requiring a network connection."""
    sync_reference_index(DEFAULT_INDEX_PATH, database_path)
    modern_index = PROJECT_ROOT / "data" / "modern_library" / "index.json"
    if modern_index.is_file():
        sync_reference_index(modern_index, database_path)


def _get_model(model_path: Path = MODEL_PATH) -> Path:
    if model_path.is_file():
        return model_path
    model_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = model_path.with_suffix(model_path.suffix + ".download")
    try:
        urllib.request.urlretrieve(MODEL_URL, temporary_path)
        if temporary_path.stat().st_size < 1_000_000:
            raise ValueError("The downloaded MobileNet model file looks incomplete.")
        temporary_path.replace(model_path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise
    return model_path


class CardMatcher:
    """Cache local reference vectors in SQLite and rank processed card photos."""

    def __init__(
        self,
        *,
        index_path: Path = DEFAULT_INDEX_PATH,
        model_path: Path = MODEL_PATH,
        database_path: Path = DEFAULT_DATABASE_PATH,
    ) -> None:
        try:
            import onnxruntime as ort
        except ImportError as error:
            raise RuntimeError("Card matching needs ONNX Runtime. Install the project requirements first.") from error

        self.index_path = index_path
        self.database_path = database_path
        self._library_lock = threading.Lock()
        self._index_lock = threading.Lock()
        self.model_path = _get_model(model_path)
        self.model_sha256 = _sha256(self.model_path)
        self.settings_sha256 = hashlib.sha256(
            json.dumps(MODEL_SETTINGS, sort_keys=True).encode("utf-8")
        ).hexdigest()
        options = ort.SessionOptions()
        options.intra_op_num_threads = MODEL_SETTINGS["onnx_runtime_intra_op_threads"]
        self.session = ort.InferenceSession(
            str(self.model_path),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        self.input_name = self.session.get_inputs()[0].name
        self.output_name = self.session.get_outputs()[0].name
        initialize_database(self.database_path)
        self.references: list[dict[str, Any]] = []
        self.reference_vectors = np.empty((0, VECTOR_SIZE), dtype=np.float32)
        self.reference_library_version = "empty"
        self.refresh_reference_library()

    def _embed(self, image: np.ndarray) -> np.ndarray:
        resized = cv2.resize(image, (INPUT_SIZE, INPUT_SIZE), interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        normalized = (rgb - IMAGENET_MEAN) / IMAGENET_STD
        tensor = np.transpose(normalized, (2, 0, 1))[np.newaxis, ...].astype(np.float32)
        scores = self.session.run([self.output_name], {self.input_name: tensor})[0].reshape(-1)
        length = float(np.linalg.norm(scores))
        if scores.size != VECTOR_SIZE or not np.isfinite(scores).all() or length == 0:
            raise ValueError("The image model returned an unusable image fingerprint.")
        return scores / length

    @staticmethod
    def _stored_path(path: Path) -> str:
        resolved = path.resolve()
        try:
            return resolved.relative_to(PROJECT_ROOT).as_posix()
        except ValueError:
            return str(resolved)

    @staticmethod
    def _resolved_path(path_text: str) -> Path:
        path = Path(path_text)
        return path if path.is_absolute() else PROJECT_ROOT / path

    def _sync_index_references(self) -> None:
        """Import downloaded indexes without removing manual card records."""
        if self.index_path == DEFAULT_INDEX_PATH:
            sync_local_libraries(self.database_path)
        else:
            sync_reference_index(self.index_path, self.database_path)

    def _import_legacy_json_vectors(self, references: list[dict[str, Any]]) -> None:
        """Migrate matching vectors from the earlier ignored JSON cache when possible."""
        legacy_path = self.index_path.parent / "embeddings.json"
        if not legacy_path.is_file():
            return
        try:
            cached = json.loads(legacy_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return

        if (
            not isinstance(cached, dict)
            or cached.get("model_name") != MODEL_NAME
            or cached.get("model_sha256") != self.model_sha256
            or cached.get("settings") != MODEL_SETTINGS
            or not isinstance(cached.get("embeddings"), dict)
            or not isinstance(cached.get("reference_sha256"), dict)
        ):
            return

        for reference in references:
            if reference["vector_blob"] is not None:
                continue
            card_id = str(reference["card_id"])
            if cached["reference_sha256"].get(card_id) != reference["image_sha256"]:
                continue
            vector_values = cached["embeddings"].get(card_id)
            if not isinstance(vector_values, list):
                continue
            vector = np.asarray(vector_values, dtype="<f4")
            if vector.size != VECTOR_SIZE or not np.isfinite(vector).all():
                continue
            save_card_reference_embedding(
                reference_id=str(reference["reference_id"]),
                model_name=MODEL_NAME,
                model_sha256=self.model_sha256,
                settings_sha256=self.settings_sha256,
                vector_size=int(vector.size),
                vector_blob=vector.tobytes(),
                database_path=self.database_path,
            )

    def refresh_reference_library(self) -> None:
        """Load new local references and build any missing vectors on this device."""
        self._sync_index_references()
        reference_records = load_card_reference_records(
            model_sha256=self.model_sha256,
            settings_sha256=self.settings_sha256,
            database_path=self.database_path,
        )
        if not reference_records:
            with self._library_lock:
                self.references = []
                self.reference_vectors = np.empty((0, VECTOR_SIZE), dtype=np.float32)
                self.reference_library_version = "empty"
            return
        self._import_legacy_json_vectors(reference_records)
        reference_records = load_card_reference_records(
            model_sha256=self.model_sha256,
            settings_sha256=self.settings_sha256,
            database_path=self.database_path,
        )

        for reference in reference_records:
            if reference["vector_blob"] is not None:
                continue
            image_path = self._resolved_path(str(reference["image_path"]))
            image = read_image(image_path)
            cleaned = preprocess_card_image(image, detect_card=False).image
            vector = self._embed(cleaned).astype("<f4", copy=False)
            save_card_reference_embedding(
                reference_id=str(reference["reference_id"]),
                model_name=MODEL_NAME,
                model_sha256=self.model_sha256,
                settings_sha256=self.settings_sha256,
                vector_size=int(vector.size),
                vector_blob=vector.tobytes(),
                database_path=self.database_path,
            )

        reference_records = load_card_reference_records(
            model_sha256=self.model_sha256,
            settings_sha256=self.settings_sha256,
            database_path=self.database_path,
        )
        references: list[dict[str, Any]] = []
        vectors: list[np.ndarray] = []
        for reference in reference_records:
            vector = np.frombuffer(reference["vector_blob"], dtype="<f4")
            if (
                vector.size != int(reference["vector_size"])
                or vector.size != VECTOR_SIZE
                or not np.isfinite(vector).all()
            ):
                raise ValueError(f"The saved image vector is invalid for card {reference['card_id']}.")
            references.append(reference)
            vectors.append(vector)

        self.references = references
        self.reference_vectors = np.vstack(vectors).astype(np.float32, copy=False)
        version_source = "\n".join(
            f"{reference['reference_id']}:{reference['image_sha256']}"
            for reference in references
        )
        self.reference_library_version = hashlib.sha256(version_source.encode("utf-8")).hexdigest()[:16]

    def add_reference_picture(
        self,
        *,
        card_id: str,
        image_path: Path,
        image_source: str = "Pi scan approved by Ezra",
        image_source_url: str | None = None,
    ) -> str:
        """Save one approved local picture and its vector for an existing printing."""
        image_path = image_path.resolve()
        if not image_path.is_file():
            raise FileNotFoundError(f"The reference picture was not found: {image_path}")
        with self._index_lock:
            image_sha256 = _sha256(image_path)
            image = read_image(image_path)
            cleaned = preprocess_card_image(image, detect_card=False).image
            vector = self._embed(cleaned).astype("<f4", copy=False)
            reference = {
                "card_id": card_id, "image_path": self._stored_path(image_path),
                "image_source": image_source, "image_source_url": image_source_url,
                "image_sha256": image_sha256,
            }
            reference_id = save_reference_with_embedding(
                **reference, model_name=MODEL_NAME, model_sha256=self.model_sha256,
                settings_sha256=self.settings_sha256, vector_size=int(vector.size),
                vector_blob=vector.tobytes(), database_path=self.database_path,
            )
            # Reload cached vectors only. Avoid reprocessing every picture or syncing downloads.
            self._reload_cached_library()
        return reference_id

    def _reload_cached_library(self) -> None:
        records = load_card_reference_records(
            model_sha256=self.model_sha256, settings_sha256=self.settings_sha256,
            database_path=self.database_path,
        )
        references = []
        vectors = []
        for record in records:
            if record["vector_blob"] is None:
                continue
            vector = np.frombuffer(record["vector_blob"], dtype="<f4")
            if vector.size != VECTOR_SIZE or not np.isfinite(vector).all():
                raise ValueError("A saved picture vector is invalid.")
            references.append(record)
            vectors.append(vector)
        version = hashlib.sha256("\n".join(
            f"{r['reference_id']}:{r['image_sha256']}" for r in references
        ).encode("utf-8")).hexdigest()[:16]
        with self._library_lock:
            self.references = references
            self.reference_vectors = np.vstack(vectors).astype(np.float32, copy=False) if vectors else np.empty((0, VECTOR_SIZE), dtype=np.float32)
            self.reference_library_version = version if vectors else "empty"

    def reload_cached_library(self) -> None:
        """Refresh search results after removing an example."""
        with self._index_lock:
            self._reload_cached_library()

    def match_processed_image(self, image: np.ndarray, *, limit: int = 3,
                              detail_image: np.ndarray | None = None,
                              use_printed_clues: bool = False) -> dict[str, Any]:
        """Rank an already-cleaned OpenCV image. Scores are cosine similarity."""
        if limit < 1:
            raise ValueError("limit must be at least 1")
        if not self.references:
            self.refresh_reference_library()
        started = time.perf_counter()
        if not self.references:
            return {"model": MODEL_NAME, "similarity": MODEL_SETTINGS["similarity"],
                    "reference_library_version": "empty", "matching_ms": 0,
                    "guesses": [], "printed_clues": {"available": False, "reason": "No references"}}
        query_embedding = self._embed(image)
        with self._library_lock:
            references, vectors, version = self.references, self.reference_vectors, self.reference_library_version
        scores = vectors @ query_embedding
        best_by_card: dict[str, dict[str, Any]] = {}
        for reference, score_value in zip(references, scores, strict=True):
            card_id = str(reference["card_id"])
            score = float(score_value)
            if card_id in best_by_card and score <= best_by_card[card_id]["score"]:
                continue
            best_by_card[card_id] = {
                "id": card_id,
                "name": reference["name"],
                "set": reference["set_name"],
                "number": reference["collector_number"],
                "language": reference["language"],
                "score": round(score, 4),
            }
        results = list(best_by_card.values())
        results.sort(key=lambda guess: (-guess["score"], guess["id"]))
        clues = {"available": False, "reason": "Printed clues are disabled"}
        if use_printed_clues:
            from pokescan.printed_clues import (
                clean_ranked_candidates, read_printed_clues, rerank_with_clues,
            )
            clues = read_printed_clues(detail_image)
            results = clean_ranked_candidates(rerank_with_clues(results, clues))
        return {
            "model": MODEL_NAME,
            "similarity": MODEL_SETTINGS["similarity"],
            "reference_library_version": version,
            "matching_ms": round((time.perf_counter() - started) * 1000, 1),
            "guesses": [{**card, "rank": rank} for rank, card in enumerate(results[: min(limit, 3)], 1)],
            "printed_clues": clues,
        }

    def match_photo(self, photo_path: str | Path, *, limit: int = 3) -> dict[str, Any]:
        """Clean a photo with the project pipeline, then rank its closest cards."""
        photo = read_image(photo_path)
        cleaned = preprocess_card_image(photo).image
        return self.match_processed_image(cleaned, limit=limit)


_default_matcher: CardMatcher | None = None
_matcher_lock = threading.Lock()


def get_matcher() -> CardMatcher:
    """Load the model and local card-reference vectors once per app process."""
    global _default_matcher
    with _matcher_lock:
        if _default_matcher is None:
            _default_matcher = CardMatcher()
    return _default_matcher
