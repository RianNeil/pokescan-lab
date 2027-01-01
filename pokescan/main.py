"""Local PokéScan Lab page and camera actions."""

import hashlib
import logging
import mimetypes
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from uuid import uuid4
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request as UrlRequest, urlopen

import cv2
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from pokescan.card_matching import get_matcher, sync_local_libraries
from pokescan.image_preprocessing import preprocess_card_image, read_image
from pokescan.image_quality import check_photo_quality
from pokescan import tcgdex
from pokescan.storage import (
    DEFAULT_DATABASE_PATH,
    PROJECT_ROOT,
    get_active_card_reference_path,
    deactivate_reference,
    list_card_references,
    find_card_identity,
    claim_reference_job,
    initialize_database,
    load_card_library_records,
    load_reference_job,
    load_scan_for_selection,
    load_scan_record,
    record_scan_event,
    pending_reference_jobs,
    queue_reference_job,
    save_scan_result,
    save_scan_selection,
    upsert_card_record,
    update_reference_job,
)

logger = logging.getLogger(__name__)
reference_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="card-reference")
capture_lock = threading.Lock()


def process_reference_job(job_id: str) -> None:
    if not claim_reference_job(job_id, DEFAULT_DATABASE_PATH):
        return
    try:
        job = load_reference_job(job_id, DEFAULT_DATABASE_PATH)
        if job is None:
            raise ValueError("Reference job was not found")
        get_matcher().add_reference_picture(
            card_id=str(job["card_id"]), image_path=_safe_project_path(str(job["image_path"])),
            image_source=str(job.get("image_source") or "Approved Pi scan"),
            image_source_url=job.get("image_source_url"),
        )
        update_reference_job(job_id, "done", DEFAULT_DATABASE_PATH)
    except Exception:
        logger.exception("Could not index card reference job %s", job_id)
        update_reference_job(job_id, "failed", DEFAULT_DATABASE_PATH)


@asynccontextmanager
async def lifespan(app: FastAPI):
    for job_id in pending_reference_jobs(DEFAULT_DATABASE_PATH):
        reference_worker.submit(process_reference_job, job_id)
    yield


app = FastAPI(title="PokéScan Lab", description="Local camera photo capture", lifespan=lifespan)

PROJECT_FOLDER = Path.home() / "pokescan-lab"
ORIGINAL_PHOTO = PROJECT_FOLDER / "test-images" / "test-card.jpg"
CLEANED_PHOTO = PROJECT_FOLDER / "data" / "preprocessed" / "test-card-cleaned.jpg"
PAGE_FILE = Path(__file__).parent / "static" / "index.html"


class ScanSelectionRequest(BaseModel):
    card_id: str = Field(min_length=1, max_length=200)
    add_scan_as_reference: bool = False


class AddCardRequest(BaseModel):
    scan_id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    set_name: str = Field(min_length=1, max_length=200)
    collector_number: str = Field(min_length=1, max_length=40)
    language: str = Field(default="en", min_length=2, max_length=12)


class OnlineCardRequest(BaseModel):
    card_id: str = Field(min_length=1, max_length=80)


def _safe_project_path(path_text: str) -> Path:
    path = Path(path_text)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    resolved = path.resolve()
    if not resolved.is_relative_to(PROJECT_ROOT.resolve()) or not resolved.is_file():
        raise HTTPException(status_code=404, detail="The saved scan picture was not found on this Pi.")
    return resolved


def _manual_card_id(name: str, set_name: str, collector_number: str, language: str) -> str:
    identity = "\x1f".join(
        value.strip().casefold() for value in (name, set_name, collector_number, language)
    )
    return "manual-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


def _existing_card_id(fields: dict[str, str]) -> str:
    """Reuse a matching printing when a scanned card is already in the library."""
    identity = tuple(fields[key] for key in ("name", "set_name", "collector_number", "language"))
    return find_card_identity(*identity, DEFAULT_DATABASE_PATH) or _manual_card_id(*identity)


def schedule_reference(scan_id: str, card_id: str, source_path: Path) -> dict[str, str]:
    """Keep the approved image and queue its vector without blocking the browser."""
    job_id = hashlib.sha256(f"{scan_id}:{card_id}".encode("utf-8")).hexdigest()
    reference_dir = PROJECT_ROOT / "data" / "card_references" / "scans"
    reference_dir.mkdir(parents=True, exist_ok=True)
    reference_path = reference_dir / f"{job_id}.jpg"
    if not reference_path.exists():
        temporary = reference_path.with_suffix(f".{uuid4().hex}.tmp")
        try:
            shutil.copyfile(source_path, temporary)
            temporary.replace(reference_path)
        finally:
            temporary.unlink(missing_ok=True)
    status = queue_reference_job(
        job_id, card_id, reference_path.relative_to(PROJECT_ROOT).as_posix(), DEFAULT_DATABASE_PATH,
    )
    if status == "queued":
        reference_worker.submit(process_reference_job, job_id)
    return {"job_id": job_id, "index_status": status}


@app.get("/api/online-cards")
def search_online_cards(name: str) -> dict:
    if len(name) > 100:
        raise HTTPException(status_code=422, detail="Use a shorter card name.")
    try:
        return {"cards": tcgdex.search_cards(name)}
    except (OSError, ValueError, URLError) as error:
        raise HTTPException(status_code=503, detail="TCGdex is unavailable. You can still add a card manually.") from error


@app.get("/api/online-cards/{card_id}")
def online_card_details(card_id: str) -> dict:
    try:
        return tcgdex.card_details(card_id)
    except (OSError, ValueError, KeyError, URLError) as error:
        raise HTTPException(status_code=503, detail="Could not read this card from TCGdex.") from error


@app.post("/api/online-cards")
def import_online_card(request: OnlineCardRequest) -> dict:
    """Save one selected online printing and prepare its reference locally."""
    try:
        card = tcgdex.card_details(request.card_id)
        url = card["image_url"]
        with urlopen(UrlRequest(url, headers={"User-Agent": "PokeScan-Lab/1.0"}), timeout=20) as response:
            picture = response.read(12_000_001)
            if response.geturl().split("/")[2] != "assets.tcgdex.net":
                raise ValueError("Unexpected picture source")
        if len(picture) > 12_000_000 or picture[:4] != b"RIFF" or picture[8:12] != b"WEBP":
            raise ValueError("Unexpected picture format")
        folder = PROJECT_ROOT / "data" / "card_references" / "tcgdex"
        folder.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(picture).hexdigest()
        path = folder / f"{digest}.webp"
        if not path.exists():
            path.write_bytes(picture)
        initialize_database(DEFAULT_DATABASE_PATH)
        existing_id = _existing_card_id({"name": card["name"], "set_name": card["set"],
                                       "collector_number": card["number"], "language": card["language"]})
        card_id = request.card_id if existing_id.startswith("manual-") else existing_id
        upsert_card_record(card_id=card_id, name=card["name"], set_name=card["set"],
                           collector_number=card["number"], language=card["language"],
                           reference_image_source="TCGdex", database_path=DEFAULT_DATABASE_PATH)
        job_id = hashlib.sha256(f"tcgdex:{card_id}:{digest}".encode()).hexdigest()
        status = queue_reference_job(job_id, card_id, path.relative_to(PROJECT_ROOT).as_posix(),
                                     DEFAULT_DATABASE_PATH, "TCGdex", url)
        if status == "queued":
            reference_worker.submit(process_reference_job, job_id)
        return {"card_name": card["name"], "card_id": card_id, "job_id": job_id, "index_status": status}
    except (OSError, ValueError, KeyError, URLError) as error:
        raise HTTPException(status_code=503, detail="That online card could not be saved. Check Wi-Fi or add it manually.") from error


@app.get("/api/reference-jobs/{job_id}")
def reference_job_status(job_id: str) -> dict[str, str]:
    job = load_reference_job(job_id, DEFAULT_DATABASE_PATH)
    if job is None:
        raise HTTPException(status_code=404, detail="That picture update was not found.")
    return {"job_id": job_id, "index_status": str(job["status"])}


@app.post("/api/reference-jobs/{job_id}/retry")
def retry_reference_job(job_id: str) -> dict[str, str]:
    """Retry a saved picture after preparation failed."""
    job = load_reference_job(job_id, DEFAULT_DATABASE_PATH)
    if job is None:
        raise HTTPException(status_code=404, detail="That picture update was not found.")
    status = queue_reference_job(job_id, str(job["card_id"]), str(job["image_path"]), DEFAULT_DATABASE_PATH)
    if status == "queued":
        reference_worker.submit(process_reference_job, job_id)
    return {"job_id": job_id, "index_status": status}


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    """Show the local page Ezra uses to take a card picture."""
    try:
        return PAGE_FILE.read_text(encoding="utf-8")
    except OSError as error:
        raise HTTPException(status_code=500, detail="The photo page could not be opened.") from error


@app.get("/health")
def health() -> dict[str, str]:
    """Report that the starter API is responding."""
    return {"status": "ok", "message": "PokéScan Lab starter is running."}


@app.get("/health/ready")
def readiness() -> dict:
    """Report local readiness without downloading anything or opening the camera."""
    from pokescan.card_matching import MODEL_PATH, MODEL_SETTINGS, _sha256
    from pokescan.storage import load_card_reference_records
    import json
    model_saved = MODEL_PATH.is_file()
    records = []
    if model_saved and DEFAULT_DATABASE_PATH.is_file():
        settings_hash = hashlib.sha256(json.dumps(MODEL_SETTINGS, sort_keys=True).encode()).hexdigest()
        records = load_card_reference_records(model_sha256=_sha256(MODEL_PATH),
                                              settings_sha256=settings_hash,
                                              database_path=DEFAULT_DATABASE_PATH)
    ready = bool(records) and all(
        r["vector_blob"] is not None and (PROJECT_ROOT / r["image_path"]).is_file() for r in records
    )
    return {"status": "ready" if ready else "setup_needed", "model_saved": model_saved,
            "local_pictures": len(records)}


@app.get("/api/cards")
def list_local_cards() -> dict[str, object]:
    """Show saved card printings without downloading or starting the image model."""
    initialize_database(DEFAULT_DATABASE_PATH)
    try:
        sync_local_libraries(database_path=DEFAULT_DATABASE_PATH)
    except (OSError, ValueError, KeyError) as error:
        raise HTTPException(
            status_code=503,
            detail="The saved card list could not be opened. Check that the local reference pictures are present.",
        ) from error
    return {"cards": load_card_library_records(DEFAULT_DATABASE_PATH)}


@app.get("/api/card-reference-images/{reference_id}")
def show_card_reference_image(reference_id: str) -> FileResponse:
    """Show one saved local reference picture from the card library."""
    image_path_text = get_active_card_reference_path(reference_id, DEFAULT_DATABASE_PATH)
    if image_path_text is None:
        raise HTTPException(status_code=404, detail="That saved card picture was not found.")

    image_path = _safe_project_path(image_path_text)

    return FileResponse(
        image_path,
        media_type=mimetypes.guess_type(image_path.name)[0] or "application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/cards/{card_id}/references")
def card_references(card_id: str) -> dict:
    return {"references": list_card_references(card_id, DEFAULT_DATABASE_PATH)}


@app.delete("/api/card-reference-images/{reference_id}")
def remove_reference(reference_id: str) -> dict:
    try:
        removed = deactivate_reference(reference_id, DEFAULT_DATABASE_PATH)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if not removed:
        raise HTTPException(status_code=404, detail="That saved example was not found.")
    get_matcher().reload_cached_library()
    return {"status": "removed"}


@app.post("/api/scans/{scan_id}/selection")
def select_scan_card(scan_id: str, request: ScanSelectionRequest) -> dict[str, str]:
    """Save the student's confirmation or correction for a scan."""
    scan = load_scan_for_selection(scan_id, DEFAULT_DATABASE_PATH)
    if scan is None:
        raise HTTPException(status_code=404, detail="That scan could not be found. Take another picture first.")
    card = next(
        (item for item in load_card_library_records(DEFAULT_DATABASE_PATH) if item["card_id"] == request.card_id),
        None,
    )
    if card is None:
        raise HTTPException(status_code=404, detail="Choose a card that is already in the local library.")

    selection_kind = "confirmed" if scan.get("top_card_id") == request.card_id else "corrected"
    try:
        save_scan_selection(
            scan_id=scan_id,
            card_id=request.card_id,
            selection_kind=selection_kind,
            database_path=DEFAULT_DATABASE_PATH,
        )
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

    result = {"status": selection_kind, "card_name": str(card["name"])}
    if request.add_scan_as_reference:
        result.update(schedule_reference(scan_id, request.card_id, _safe_project_path(str(scan["cleaned_photo_path"]))))
    return result


@app.get("/api/scans/{scan_id}")
def get_saved_scan(scan_id: str) -> dict:
    scan = load_scan_record(scan_id, DEFAULT_DATABASE_PATH)
    if scan is None:
        raise HTTPException(status_code=404, detail="That saved scan was not found.")
    return scan


@app.post("/api/cards")
def add_card_from_scan(request: AddCardRequest) -> dict[str, str]:
    """Save a manually identified printing and its current scan as a local example."""
    fields = {
        "name": request.name.strip(),
        "set_name": request.set_name.strip(),
        "collector_number": request.collector_number.strip(),
        "language": request.language.strip().lower(),
    }
    if not all(fields.values()):
        raise HTTPException(status_code=422, detail="Fill in the card name, set, number, and language.")
    scan = load_scan_for_selection(request.scan_id, DEFAULT_DATABASE_PATH)
    if scan is None:
        raise HTTPException(status_code=404, detail="Take a picture first, then add that scanned card.")

    source_path = _safe_project_path(str(scan["cleaned_photo_path"]))
    card_id = _existing_card_id(fields)
    try:
        upsert_card_record(
            card_id=card_id,
            name=fields["name"],
            set_name=fields["set_name"],
            collector_number=fields["collector_number"],
            language=fields["language"],
            reference_image_source="Manually identified Pi scan",
            database_path=DEFAULT_DATABASE_PATH,
        )
        save_scan_selection(
            scan_id=request.scan_id,
            card_id=card_id,
            selection_kind="corrected",
            database_path=DEFAULT_DATABASE_PATH,
        )
        job = schedule_reference(request.scan_id, card_id, source_path)
    except Exception as error:
        raise HTTPException(
            status_code=503,
            detail="The card details were entered, but PokéScan could not finish saving the example on this Pi.",
        ) from error
    return {"status": "added", "card_id": card_id, "card_name": fields["name"], **job}


@app.post("/api/capture")
def capture_photo(printed_clues: bool = False) -> dict[str, object]:
    if not capture_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="The camera is busy. Please wait and try again.")
    started = time.perf_counter()
    event_id = uuid4().hex
    outcome = "success"
    try:
        result = _capture_photo(printed_clues)
        if result.get("status") == "no_match":
            outcome = "no_match"
        return result
    except HTTPException as error:
        outcome = "camera_unavailable" if error.status_code == 503 and "camera" in str(error.detail).lower() else "scan_error"
        raise
    finally:
        try:
            record_scan_event(event_id, round((time.perf_counter() - started) * 1000, 1),
                              outcome, DEFAULT_DATABASE_PATH)
        except Exception:
            logger.exception("Could not record scan timing")
        capture_lock.release()


def _capture_photo(printed_clues: bool) -> dict[str, object]:
    """Take a photo, save a cleaned copy, and return their local page links."""
    scan_id = uuid4().hex
    try:
        from picamera2 import Picamera2
    except Exception as error:
        raise HTTPException(
            status_code=503,
            detail="The camera tools are not available. Run this page on the Pi with Picamera2 installed.",
        ) from error

    try:
        ORIGINAL_PHOTO.parent.mkdir(parents=True, exist_ok=True)
        CLEANED_PHOTO.parent.mkdir(parents=True, exist_ok=True)

        camera = Picamera2()
        try:
            camera.start_and_capture_file(str(ORIGINAL_PHOTO), show_preview=False)
        finally:
            camera.close()

        original_image = read_image(ORIGINAL_PHOTO)
        result = preprocess_card_image(original_image, include_detail=printed_clues)
        quality = check_photo_quality(result.image, card_edge_found=result.card_edge_found)
        if not cv2.imwrite(str(CLEANED_PHOTO), result.image):
            raise OSError("The cleaned picture could not be saved.")
        scan_archive = PROJECT_ROOT / "data" / "scans"
        scan_archive.mkdir(parents=True, exist_ok=True)
        archived_original = scan_archive / f"{scan_id}-original.jpg"
        archived_cleaned = scan_archive / f"{scan_id}-cleaned.jpg"
        shutil.copy2(ORIGINAL_PHOTO, archived_original)
        shutil.copy2(CLEANED_PHOTO, archived_cleaned)
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"The picture could not be taken and cleaned. Check the camera and try again. Details: {error}",
        ) from error

    if result.card_edge_found:
        message = "Picture saved. I found the card edges and straightened the cleaned copy."
    else:
        message = "Picture saved. I could not find the card edges, so the cleaned copy uses the full photo."

    try:
        matcher = get_matcher()
        matches = matcher.match_processed_image(
            result.image, detail_image=result.detail_image, use_printed_clues=printed_clues,
        )
        save_scan_result(
            scan_id=scan_id,
            original_photo_path=archived_original.relative_to(PROJECT_ROOT).as_posix(),
            cleaned_photo_path=archived_cleaned.relative_to(PROJECT_ROOT).as_posix(),
            card_edge_found=result.card_edge_found,
            matching_method="cosine similarity with printed clues" if printed_clues else "cosine similarity",
            matching_version=str(matches.get("model") or "unknown"),
            reference_library_version=str(matches.get("reference_library_version") or "unknown"),
            matching_ms=float(matches.get("matching_ms") or 0),
            candidates=list(matches.get("guesses") or []),
            printed_clues=matches.get("printed_clues"),
            database_path=DEFAULT_DATABASE_PATH,
        )
    except Exception as error:
        raise HTTPException(
            status_code=503,
            detail=f"Picture saved, but card matching could not start. Check that the local reference pictures are saved and the Pi has internet for its first model download. Details: {error}",
        ) from error

    return {
        "quality": quality,
        "status": "matched" if matches["guesses"] else "no_match",
        "scan_id": scan_id,
        "message": message,
        "card_edge_found": result.card_edge_found,
        "original_url": f"/api/scans/{scan_id}/photos/original",
        "cleaned_url": f"/api/scans/{scan_id}/photos/cleaned",
        "matches": matches,
    }


@app.get("/api/scans/{scan_id}/photos/{kind}")
def show_saved_scan_photo(scan_id: str, kind: str) -> FileResponse:
    if kind not in {"original", "cleaned"}:
        raise HTTPException(status_code=404, detail="That photo was not found.")
    scan = load_scan_record(scan_id, DEFAULT_DATABASE_PATH)
    if scan is None:
        raise HTTPException(status_code=404, detail="That scan was not found.")
    path = _safe_project_path(str(scan[f"{kind}_photo_path"]))
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/photos/{photo_kind}")
def show_photo(photo_kind: str) -> FileResponse:
    """Return one of the two known local photos, never an arbitrary file."""
    photo_files = {
        "original": ORIGINAL_PHOTO,
        "cleaned": CLEANED_PHOTO,
    }
    photo_path = photo_files.get(photo_kind)
    if photo_path is None:
        raise HTTPException(status_code=404, detail="That photo was not found.")
    if not photo_path.is_file():
        raise HTTPException(status_code=404, detail="Take a picture first to see it here.")

    return FileResponse(
        photo_path,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )
