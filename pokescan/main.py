"""Local PokéScan Lab page and camera actions."""

import hashlib
import logging
import mimetypes
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from uuid import uuid4
from pathlib import Path

import cv2
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from pokescan.card_matching import get_matcher, sync_reference_index
from pokescan.image_preprocessing import preprocess_card_image, read_image
from pokescan.storage import (
    DEFAULT_DATABASE_PATH,
    PROJECT_ROOT,
    get_active_card_reference_path,
    claim_reference_job,
    initialize_database,
    load_card_library_records,
    load_reference_job,
    load_scan_for_selection,
    pending_reference_jobs,
    queue_reference_job,
    save_scan_result,
    save_scan_selection,
    upsert_card_record,
    update_reference_job,
)

logger = logging.getLogger(__name__)
reference_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="card-reference")


def process_reference_job(job_id: str) -> None:
    if not claim_reference_job(job_id, DEFAULT_DATABASE_PATH):
        return
    try:
        job = load_reference_job(job_id, DEFAULT_DATABASE_PATH)
        if job is None:
            raise ValueError("Reference job was not found")
        get_matcher().add_reference_picture(
            card_id=str(job["card_id"]), image_path=_safe_project_path(str(job["image_path"])),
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
    for card in load_card_library_records(DEFAULT_DATABASE_PATH):
        if all(str(card[key]).strip().casefold() == fields[field].casefold() for key, field in (
            ("name", "name"), ("set_name", "set_name"),
            ("collector_number", "collector_number"), ("language", "language"),
        )):
            return str(card["card_id"])
    return _manual_card_id(fields["name"], fields["set_name"], fields["collector_number"], fields["language"])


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


@app.get("/api/cards")
def list_local_cards() -> dict[str, object]:
    """Show saved card printings without downloading or starting the image model."""
    initialize_database(DEFAULT_DATABASE_PATH)
    try:
        sync_reference_index(database_path=DEFAULT_DATABASE_PATH)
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
def capture_photo() -> dict[str, object]:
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
        result = preprocess_card_image(original_image)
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
        matches = matcher.match_processed_image(result.image)
        save_scan_result(
            scan_id=scan_id,
            original_photo_path=archived_original.relative_to(PROJECT_ROOT).as_posix(),
            cleaned_photo_path=archived_cleaned.relative_to(PROJECT_ROOT).as_posix(),
            card_edge_found=result.card_edge_found,
            matching_method="cosine similarity",
            matching_version=str(matches.get("model") or "unknown"),
            reference_library_version=str(matches.get("reference_library_version") or "unknown"),
            matching_ms=float(matches.get("matching_ms") or 0),
            candidates=list(matches.get("guesses") or []),
            database_path=DEFAULT_DATABASE_PATH,
        )
    except Exception as error:
        raise HTTPException(
            status_code=503,
            detail=f"Picture saved, but card matching could not start. Check that the local reference pictures are saved and the Pi has internet for its first model download. Details: {error}",
        ) from error

    return {
        "scan_id": scan_id,
        "message": message,
        "card_edge_found": result.card_edge_found,
        "original_url": "/photos/original",
        "cleaned_url": "/photos/cleaned",
        "matches": matches,
    }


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
