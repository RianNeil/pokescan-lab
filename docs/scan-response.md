# Scanner response

The local page sends `POST /api/capture`. The optional query parameter
`printed_clues=true` enables the experimental text check. Normal scans leave it
off. A successful response contains

- `scan_id` and `status` with `matched` or `no_match`
- `original_url` and `cleaned_url`, which open the saved pictures for this scan
- `card_edge_found` and `quality.hints`, which explain possible framing problems
- `matches.model`, `matches.reference_library_version` and `matches.matching_ms`
- `matches.guesses`, with `id`, `name`, `set`, `number`, `language`,
  `score` and `rank` for each exact printing
- `matches.printed_clues`, which says whether a number was read. A number
  without a matching set does not change the ranking.

The score is cosine similarity between picture fingerprints. It is not a
probability. Two cards with the same name can have different IDs and sets.
When text is unclear, the normal picture ranking remains available. The
experimental clue can change the rank while the displayed score stays the
original picture score.

Use `POST /api/scans/{scan_id}/selection` with `card_id` and
`add_scan_as_reference` to save a confirmed or corrected choice. The response
includes the selection status. If the user also approves the picture as an
example, the response includes a background job ID and its status. Use
`GET /api/scans/{scan_id}` to read the saved scan and final choice after a
restart. Failed requests return an HTTP error with a `detail` message.
The camera can be unavailable, the scanner can be busy, or local matching
can fail. A saved photo does not imply that a match succeeded.
