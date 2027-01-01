# PokéScan Lab local storage layout

SQLite keeps one database file on the Pi; it does not need a separate database server or an internet connection. The database keeps exact card-printing details and picture vectors for local matching. Card pictures remain as files on the Pi.

The app will create `data/pokescan.sqlite3` when it initializes the database. That file is local runtime data and is ignored by Git. Card photos stay as files; the database stores their paths rather than copying large image files into SQLite.

## Tables

```mermaid
erDiagram
    CARDS ||--o{ CARD_REFERENCE_IMAGES : has_examples
    CARD_REFERENCE_IMAGES ||--o{ CARD_EMBEDDINGS : has_vectors
    CARDS ||--o{ SCAN_CANDIDATES : appears_in
    SCANS ||--o{ SCAN_CANDIDATES : has_ranked_guesses
    CARDS ||--o{ SCANS : chosen_as_final_card

    CARDS {
        string card_id PK
        string name
        string set_name
        string collector_number
        string language
        string reference_image_path
        string reference_image_source
    }
    CARD_REFERENCE_IMAGES {
        string reference_id PK
        string card_id FK
        string image_path
        string image_source
        string image_sha256
        boolean is_active
    }
    CARD_EMBEDDINGS {
        string reference_id PK, FK
        string model_sha256 PK
        string settings_sha256 PK
        int vector_size
        blob vector_blob
    }
    SCANS {
        string scan_id PK
        string captured_at
        string original_photo_path
        string cleaned_photo_path
        string result_status
        string matching_method
        string matching_version
        string reference_library_version
        float matching_ms
        string final_card_id FK
        string selection_kind
        string selected_at
    }
    SCAN_CANDIDATES {
        string scan_id PK, FK
        int rank PK
        string card_id FK
        float similarity
    }
```

## What each record means

- **cards**: one exact printing, identified by a stable card ID plus name, set, collector number, and language. Two cards with the same Pokémon name but different printing details stay separate.
- **card_reference_images**: one or more local example pictures for that printing. The source and a file checksum are saved, and older examples are kept when a new one is added.
- **card_embeddings**: a compact vector (a list of numbers) created from each example picture. The vector is tied to the model file and settings that made it, so stale vectors can be rebuilt instead of silently reused.
- **scans**: one camera attempt, its time, image paths, edge-detection result, match status, matching method/version, reference-library version, and processing time. It also has space for the final chosen card and whether Ezra confirmed or corrected the first guess.
- **scan_candidates**: up to three ranked guesses for a scan, with each card's similarity score.

The final card is optional until the person confirms or corrects a guess. A corrected choice may be any card stored in `cards`, including one outside the top three. Foreign-key checks keep saved choices and guesses tied to known cards.

At match time, the app loads the active vectors into a NumPy matrix and compares them together. SQLite stores the vectors; a separate hosted database or vector-search service is not needed for the local card library. The matcher groups several reference pictures under their exact printing and uses the best picture score for that card.

## Code location and version

The table definitions and connection setup are in `pokescan/storage.py`. Version 2 adds reference-picture and vector tables. Version 3 adds a queue for preparing approved pictures. Existing scans and references are preserved. The database file is not committed. `PRAGMA user_version` records the schema version.

The matcher imports the downloaded starter index into SQLite and creates missing vectors locally. The local page also lists saved exact printings, records each scan and its top guesses, and lets Ezra confirm or correct a result. If Ezra approves the scan as an example, the app saves a separate reference picture and its vector; older examples stay active. Manual card entry is available offline. Online TCGdex search and removing a bad reference picture remain later TOW-58 work.
