"""SQLite storage for the local card library, vectors, and scan history."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATABASE_PATH = PROJECT_ROOT / "data" / "pokescan.sqlite3"
SCHEMA_VERSION = 6

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cards (
    card_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    set_name TEXT NOT NULL,
    collector_number TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    reference_image_path TEXT,
    reference_image_source TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS card_reference_images (
    reference_id TEXT PRIMARY KEY,
    card_id TEXT NOT NULL REFERENCES cards(card_id) ON DELETE CASCADE,
    image_path TEXT NOT NULL,
    image_source TEXT,
    image_source_url TEXT,
    image_sha256 TEXT NOT NULL,
    added_at TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    UNIQUE (card_id, image_sha256)
);

CREATE TABLE IF NOT EXISTS card_embeddings (
    reference_id TEXT NOT NULL REFERENCES card_reference_images(reference_id) ON DELETE CASCADE,
    model_name TEXT NOT NULL,
    model_sha256 TEXT NOT NULL,
    settings_sha256 TEXT NOT NULL,
    vector_size INTEGER NOT NULL CHECK (vector_size > 0),
    vector_blob BLOB NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (reference_id, model_sha256, settings_sha256)
);

CREATE TABLE IF NOT EXISTS scans (
    scan_id TEXT PRIMARY KEY,
    captured_at TEXT NOT NULL,
    original_photo_path TEXT,
    cleaned_photo_path TEXT,
    card_edge_found INTEGER CHECK (card_edge_found IN (0, 1)),
    result_status TEXT NOT NULL CHECK (result_status IN ('matched', 'no_match', 'error')),
    matching_method TEXT,
    matching_version TEXT,
    reference_library_version TEXT,
    matching_ms REAL CHECK (matching_ms IS NULL OR matching_ms >= 0),
    printed_clues_json TEXT,
    error_message TEXT,
    final_card_id TEXT REFERENCES cards(card_id) ON DELETE RESTRICT,
    selection_kind TEXT CHECK (selection_kind IN ('confirmed', 'corrected')),
    selected_at TEXT,
    CHECK (
        (final_card_id IS NULL AND selection_kind IS NULL AND selected_at IS NULL)
        OR
        (final_card_id IS NOT NULL AND selection_kind IS NOT NULL AND selected_at IS NOT NULL)
    )
);

CREATE TABLE IF NOT EXISTS scan_candidates (
    scan_id TEXT NOT NULL REFERENCES scans(scan_id) ON DELETE CASCADE,
    rank INTEGER NOT NULL CHECK (rank BETWEEN 1 AND 3),
    card_id TEXT NOT NULL REFERENCES cards(card_id) ON DELETE RESTRICT,
    similarity REAL NOT NULL CHECK (similarity BETWEEN -1 AND 1),
    PRIMARY KEY (scan_id, rank),
    UNIQUE (scan_id, card_id)
);

CREATE TABLE IF NOT EXISTS reference_jobs (
    job_id TEXT PRIMARY KEY,
    card_id TEXT NOT NULL REFERENCES cards(card_id) ON DELETE RESTRICT,
    image_path TEXT NOT NULL,
    image_source TEXT,
    image_source_url TEXT,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed')),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scan_events (
    event_id TEXT PRIMARY KEY,
    recorded_at TEXT NOT NULL,
    elapsed_ms REAL NOT NULL,
    outcome TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS scans_captured_at_idx ON scans(captured_at);
CREATE INDEX IF NOT EXISTS scan_candidates_card_id_idx ON scan_candidates(card_id);
CREATE INDEX IF NOT EXISTS card_reference_images_active_idx
    ON card_reference_images(is_active, card_id);
"""


def connect_database(database_path: Path = DEFAULT_DATABASE_PATH) -> sqlite3.Connection:
    """Open the local database with foreign-key checks enabled.

    The caller owns the returned connection and must close it when finished.
    """
    connection = sqlite3.connect(database_path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(database_path: Path = DEFAULT_DATABASE_PATH) -> None:
    """Create or safely upgrade the local tables without deleting saved scans."""
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = connect_database(database_path)
    try:
        current_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if current_version > SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema version {current_version} is newer than this app supports "
                f"(version {SCHEMA_VERSION})."
            )

        # New tables are additive, so existing scans and references are preserved.
        connection.executescript(_SCHEMA_SQL)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(reference_jobs)")}
        for column in ("image_source", "image_source_url"):
            if column not in columns:
                connection.execute(f"ALTER TABLE reference_jobs ADD COLUMN {column} TEXT")
        scan_columns = {row[1] for row in connection.execute("PRAGMA table_info(scans)")}
        if "printed_clues_json" not in scan_columns:
            connection.execute("ALTER TABLE scans ADD COLUMN printed_clues_json TEXT")
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.commit()
    finally:
        connection.close()


def upsert_card_record(
    *,
    card_id: str,
    name: str,
    set_name: str,
    collector_number: str,
    language: str = "en",
    reference_image_path: str | None = None,
    reference_image_source: str | None = None,
    database_path: Path = DEFAULT_DATABASE_PATH,
) -> None:
    """Insert or refresh metadata for one exact card printing."""
    now = datetime.now(timezone.utc).isoformat()
    connection = connect_database(database_path)
    try:
        connection.execute(
            """
            INSERT INTO cards (
                card_id, name, set_name, collector_number, language,
                reference_image_path, reference_image_source, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(card_id) DO UPDATE SET
                name = excluded.name,
                set_name = excluded.set_name,
                collector_number = excluded.collector_number,
                language = excluded.language,
                reference_image_path = COALESCE(excluded.reference_image_path, cards.reference_image_path),
                reference_image_source = COALESCE(excluded.reference_image_source, cards.reference_image_source),
                updated_at = excluded.updated_at
            """,
            (
                card_id,
                name,
                set_name,
                collector_number,
                language,
                reference_image_path,
                reference_image_source,
                now,
            ),
        )
        connection.commit()
    finally:
        connection.close()


def register_card_reference(
    *,
    card_id: str,
    image_path: str,
    image_sha256: str,
    image_source: str | None = None,
    image_source_url: str | None = None,
    reactivate: bool = True,
    database_path: Path = DEFAULT_DATABASE_PATH,
) -> str:
    """Save or reactivate one local example picture for an exact card."""
    reference_id = hashlib.sha256(f"{card_id}:{image_sha256}".encode("utf-8")).hexdigest()
    connection = connect_database(database_path)
    try:
        connection.execute(
            """
            INSERT INTO card_reference_images (
                reference_id, card_id, image_path, image_source,
                image_source_url, image_sha256, added_at, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            ON CONFLICT(card_id, image_sha256) DO UPDATE SET
                image_path = excluded.image_path,
                image_source = excluded.image_source,
                image_source_url = excluded.image_source_url,
                is_active = CASE WHEN ? THEN 1 ELSE card_reference_images.is_active END
            """,
            (
                reference_id,
                card_id,
                image_path,
                image_source,
                image_source_url,
                image_sha256,
                datetime.now(timezone.utc).isoformat(),
                int(reactivate),
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return reference_id


def load_card_reference_records(
    *,
    model_sha256: str,
    settings_sha256: str,
    database_path: Path = DEFAULT_DATABASE_PATH,
) -> list[dict[str, Any]]:
    """Load active local reference pictures and their matching cached vectors."""
    connection = connect_database(database_path)
    try:
        rows = connection.execute(
            """
            SELECT
                reference.reference_id,
                reference.card_id,
                card.name,
                card.set_name,
                card.collector_number,
                card.language,
                reference.image_path,
                reference.image_source,
                reference.image_source_url,
                reference.image_sha256,
                embedding.vector_size,
                embedding.vector_blob
            FROM card_reference_images AS reference
            JOIN cards AS card ON card.card_id = reference.card_id
            LEFT JOIN card_embeddings AS embedding
                ON embedding.reference_id = reference.reference_id
                AND embedding.model_sha256 = ?
                AND embedding.settings_sha256 = ?
            WHERE reference.is_active = 1
            ORDER BY reference.card_id, reference.reference_id
            """,
            (model_sha256, settings_sha256),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def load_card_library_records(
    database_path: Path = DEFAULT_DATABASE_PATH,
) -> list[dict[str, Any]]:
    """List exact card printings that have at least one active local picture."""
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        rows = connection.execute(
            """
            SELECT
                card.card_id,
                card.name,
                card.set_name,
                card.collector_number,
                card.language,
                COUNT(reference.reference_id) AS reference_count,
                MIN(reference.reference_id) AS preview_reference_id
            FROM cards AS card
            JOIN card_reference_images AS reference
                ON reference.card_id = card.card_id
                AND reference.is_active = 1
            GROUP BY
                card.card_id,
                card.name,
                card.set_name,
                card.collector_number,
                card.language
            ORDER BY lower(card.name), lower(card.set_name), card.collector_number
            """
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def get_active_card_reference_path(
    reference_id: str,
    database_path: Path = DEFAULT_DATABASE_PATH,
) -> str | None:
    """Find a saved picture path by its active library-reference ID."""
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        row = connection.execute(
            """
            SELECT image_path
            FROM card_reference_images
            WHERE reference_id = ? AND is_active = 1
            """,
            (reference_id,),
        ).fetchone()
        return str(row["image_path"]) if row else None
    finally:
        connection.close()


def deactivate_reference(reference_id: str, database_path: Path) -> bool:
    """Hide one example from matching while preserving the card and scan history."""
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        with connection:
            row = connection.execute(
                "SELECT card_id FROM card_reference_images WHERE reference_id=? AND is_active=1",
                (reference_id,),
            ).fetchone()
            if row is None:
                return False
            connection.execute(
                "UPDATE card_reference_images SET is_active=0 WHERE reference_id=?", (reference_id,)
            )
        return True
    finally:
        connection.close()


def list_card_references(card_id: str, database_path: Path) -> list[dict[str, Any]]:
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        return [dict(row) for row in connection.execute(
            "SELECT reference_id, image_source FROM card_reference_images WHERE card_id=? AND is_active=1",
            (card_id,),
        )]
    finally:
        connection.close()


def find_card_identity(name: str, set_name: str, number: str, language: str,
                       database_path: Path) -> str | None:
    """Find a printing even if all its reference pictures were removed."""
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        expected = tuple(value.strip().casefold() for value in (name, set_name, number, language))
        for row in connection.execute(
            "SELECT card_id, name, set_name, collector_number, language FROM cards"
        ):
            identity = tuple(str(row[key]).strip().casefold() for key in (
                "name", "set_name", "collector_number", "language"
            ))
            if identity == expected:
                return str(row["card_id"])
        return None
    finally:
        connection.close()


def queue_reference_job(job_id: str, card_id: str, image_path: str, database_path: Path,
                        image_source: str | None = None, image_source_url: str | None = None) -> str:
    """Queue an approved picture once, allowing failed jobs to be retried."""
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        connection.execute(
            """
            INSERT INTO reference_jobs (job_id, card_id, image_path, status, updated_at, image_source, image_source_url)
            VALUES (?, ?, ?, 'queued', ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                status = CASE WHEN reference_jobs.status = 'failed' THEN 'queued' ELSE reference_jobs.status END,
                updated_at = excluded.updated_at
            """,
            (job_id, card_id, image_path, datetime.now(timezone.utc).isoformat(), image_source, image_source_url),
        )
        connection.commit()
        return str(connection.execute("SELECT status FROM reference_jobs WHERE job_id = ?", (job_id,)).fetchone()[0])
    finally:
        connection.close()


def load_reference_job(job_id: str, database_path: Path) -> dict[str, Any] | None:
    connection = connect_database(database_path)
    try:
        row = connection.execute("SELECT * FROM reference_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None
    finally:
        connection.close()


def update_reference_job(job_id: str, status: str, database_path: Path) -> None:
    connection = connect_database(database_path)
    try:
        connection.execute(
            "UPDATE reference_jobs SET status = ?, updated_at = ? WHERE job_id = ?",
            (status, datetime.now(timezone.utc).isoformat(), job_id),
        )
        connection.commit()
    finally:
        connection.close()


def claim_reference_job(job_id: str, database_path: Path) -> bool:
    connection = connect_database(database_path)
    try:
        with connection:
            cursor = connection.execute(
                "UPDATE reference_jobs SET status='running', updated_at=? WHERE job_id=? AND status='queued'",
                (datetime.now(timezone.utc).isoformat(), job_id),
            )
        return cursor.rowcount == 1
    finally:
        connection.close()


def save_reference_with_embedding(
    *, card_id: str, image_path: str, image_sha256: str, image_source: str,
    image_source_url: str | None, model_name: str, model_sha256: str,
    settings_sha256: str, vector_size: int, vector_blob: bytes, database_path: Path,
) -> str:
    """Save a reference and its vector together so an interrupted save stays usable."""
    reference_id = hashlib.sha256(f"{card_id}:{image_sha256}".encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    connection = connect_database(database_path)
    try:
        with connection:
            connection.execute(
                """INSERT INTO card_reference_images
                   (reference_id, card_id, image_path, image_source, image_source_url, image_sha256, added_at, is_active)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                   ON CONFLICT(card_id, image_sha256) DO UPDATE SET
                   image_path=excluded.image_path, image_source=excluded.image_source,
                   image_source_url=excluded.image_source_url, is_active=1""",
                (reference_id, card_id, image_path, image_source, image_source_url, image_sha256, now),
            )
            connection.execute(
                """INSERT INTO card_embeddings
                   (reference_id, model_name, model_sha256, settings_sha256, vector_size, vector_blob, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(reference_id, model_sha256, settings_sha256) DO UPDATE SET
                   model_name=excluded.model_name, vector_size=excluded.vector_size,
                   vector_blob=excluded.vector_blob, created_at=excluded.created_at""",
                (reference_id, model_name, model_sha256, settings_sha256, vector_size,
                 sqlite3.Binary(vector_blob), now),
            )
        return reference_id
    finally:
        connection.close()


def pending_reference_jobs(database_path: Path) -> list[str]:
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        with connection:
            connection.execute("UPDATE reference_jobs SET status='queued' WHERE status='running'")
            return [str(row[0]) for row in connection.execute(
                "SELECT job_id FROM reference_jobs WHERE status='queued'"
            )]
    finally:
        connection.close()


def save_scan_result(
    *,
    scan_id: str,
    original_photo_path: str,
    cleaned_photo_path: str,
    card_edge_found: bool,
    matching_method: str,
    matching_version: str,
    reference_library_version: str,
    matching_ms: float,
    candidates: list[dict[str, Any]],
    printed_clues: dict | None = None,
    database_path: Path = DEFAULT_DATABASE_PATH,
) -> None:
    """Keep this scan and its top guesses so Ezra can confirm or correct it."""
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        connection.execute(
            """
            INSERT INTO scans (
                scan_id, captured_at, original_photo_path, cleaned_photo_path,
                card_edge_found, result_status, matching_method, matching_version,
                reference_library_version, matching_ms, printed_clues_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                scan_id,
                datetime.now(timezone.utc).isoformat(),
                original_photo_path,
                cleaned_photo_path,
                int(card_edge_found),
                "matched" if candidates else "no_match",
                matching_method,
                matching_version,
                reference_library_version,
                matching_ms,
                json.dumps(printed_clues) if printed_clues is not None else None,
            ),
        )
        connection.executemany(
            """
            INSERT INTO scan_candidates (scan_id, rank, card_id, similarity)
            VALUES (?, ?, ?, ?)
            """,
            [
                (scan_id, rank, str(candidate["id"]), float(candidate["score"]))
                for rank, candidate in enumerate(candidates[:3], start=1)
            ],
        )
        connection.commit()
    finally:
        connection.close()


def load_scan_for_selection(
    scan_id: str,
    database_path: Path = DEFAULT_DATABASE_PATH,
) -> dict[str, Any] | None:
    """Load the saved photo path and first guess for a scan."""
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        row = connection.execute(
            """
            SELECT scan.cleaned_photo_path,
                   (SELECT candidate.card_id
                    FROM scan_candidates AS candidate
                    WHERE candidate.scan_id = scan.scan_id AND candidate.rank = 1) AS top_card_id
            FROM scans AS scan
            WHERE scan.scan_id = ?
            """,
            (scan_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        connection.close()


def load_scan_record(scan_id: str, database_path: Path = DEFAULT_DATABASE_PATH) -> dict[str, Any] | None:
    """Read a saved scan and its exact candidates after an app restart."""
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        row = connection.execute(
            """SELECT s.*, c.name AS final_name, c.set_name AS final_set,
                      c.collector_number AS final_number, c.language AS final_language
               FROM scans s LEFT JOIN cards c ON c.card_id=s.final_card_id
               WHERE s.scan_id=?""", (scan_id,)
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["candidates"] = [dict(candidate) for candidate in connection.execute(
            """SELECT sc.rank, sc.similarity, c.card_id, c.name, c.set_name,
                      c.collector_number, c.language
               FROM scan_candidates sc JOIN cards c ON c.card_id=sc.card_id
               WHERE sc.scan_id=? ORDER BY sc.rank""", (scan_id,)
        )]
        return result
    finally:
        connection.close()


def record_scan_event(event_id: str, elapsed_ms: float, outcome: str, database_path: Path) -> None:
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        with connection:
            connection.execute(
                "INSERT OR REPLACE INTO scan_events VALUES (?, ?, ?, ?)",
                (event_id, datetime.now(timezone.utc).isoformat(), elapsed_ms, outcome),
            )
    finally:
        connection.close()


def scan_event_report(database_path: Path = DEFAULT_DATABASE_PATH) -> list[dict]:
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        return [dict(row) for row in connection.execute(
            "SELECT elapsed_ms, outcome FROM scan_events ORDER BY recorded_at"
        )]
    finally:
        connection.close()


def save_scan_selection(
    *,
    scan_id: str,
    card_id: str,
    selection_kind: str,
    database_path: Path = DEFAULT_DATABASE_PATH,
) -> None:
    """Save Ezra's confirmed or corrected exact card printing for one scan."""
    if selection_kind not in {"confirmed", "corrected"}:
        raise ValueError("selection_kind must be confirmed or corrected")
    initialize_database(database_path)
    connection = connect_database(database_path)
    try:
        cursor = connection.execute(
            """
            UPDATE scans
            SET final_card_id = ?, selection_kind = ?, selected_at = ?
            WHERE scan_id = ?
            """,
            (card_id, selection_kind, datetime.now(timezone.utc).isoformat(), scan_id),
        )
        if cursor.rowcount == 0:
            raise KeyError("That scan was not found.")
        connection.commit()
    finally:
        connection.close()


def save_card_reference_embedding(
    *,
    reference_id: str,
    model_name: str,
    model_sha256: str,
    settings_sha256: str,
    vector_size: int,
    vector_blob: bytes,
    database_path: Path = DEFAULT_DATABASE_PATH,
) -> None:
    """Save one reference picture's vector for a specific model and settings."""
    connection = connect_database(database_path)
    try:
        connection.execute(
            """
            INSERT INTO card_embeddings (
                reference_id, model_name, model_sha256, settings_sha256,
                vector_size, vector_blob, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(reference_id, model_sha256, settings_sha256) DO UPDATE SET
                model_name = excluded.model_name,
                vector_size = excluded.vector_size,
                vector_blob = excluded.vector_blob,
                created_at = excluded.created_at
            """,
            (
                reference_id,
                model_name,
                model_sha256,
                settings_sha256,
                vector_size,
                sqlite3.Binary(vector_blob),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        connection.commit()
    finally:
        connection.close()
