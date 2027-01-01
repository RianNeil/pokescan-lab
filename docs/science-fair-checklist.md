# Science-fair preparation

## Prepare once with internet

Run these commands on the Pi in Termius. The scanner can keep its existing
local cards and scans. The modern sample adds cards to the library.

```bash
cd ~/pokescan-lab
source .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/import_modern_cards.py
python scripts/prepare_offline.py
python scripts/prepare_offline.py --check
sudo systemctl restart pokescan
```

The default sample contains 12 English printings each from Delta Reign,
30th Celebration and Ascended Heroes. The importer prioritizes names shared
between sets. It downloads reference artwork from TCGdex. It keeps the
source URL and saves files locally in `data/modern_library`. The model and
picture vectors are prepared on the Pi. The first run may take a while.
Use `python scripts/import_modern_cards.py --help` for larger samples.
For example, `--sets me06 30th --per-set 25` requests up to 25 per set.
Repeated imports keep earlier cards. The artwork belongs to its rights
holders and should stay local unless permission to share it is obtained.

## Check the real scanner

1. Restart the Pi with Wi-Fi off. Wait for the scanner page.
2. Scan two physical cards with the same name from different sets. Read the
   name, set and number on each guess. Confirm or correct and save the choice.
3. Check that the saved choice survives a restart. Scan another card and
   repeat a full power-off and power-on cycle.
4. Keep the white paper lining that worked well. If the picture is blurry or
   has glare, adjust the light and take another picture.
5. In the local card library, use **Add scanned card** to enter a card offline.
   With internet, search TCGdex and check the set and number before saving.
   Use **Manage pictures** to remove a bad example from matching. If the last
   picture is removed, add a new example before scanning that printing again.

The optional printed-number experiment is off by default. It needs the
`tesseract` command on the Pi and a detected card crop. If it cannot read
one clear number, it keeps the visual guesses. A set and number must both
match the local data before a guess receives a small ranking boost. Many
cards show a set symbol instead of a written set name, so this experiment
may often fall back to visual matching. It is not a proven improvement.
For a one-time install while online, an adult can run
`sudo apt install tesseract-ocr`. Leave the experiment unchecked for the
fair unless real tests show it helps.

## Fair accuracy checks

The downloaded pictures are reference artwork, not camera photos. Simulated
pictures made from that artwork are useful for checking that the software
runs. They cannot measure real-world accuracy.

```bash
python scripts/make_reference_checks.py
python scripts/evaluate_scanner.py data/evaluation/simulated/manifest.json --output data/evaluation/simulated-report.json
```

For a fair check, take fresh physical-card photos that were never used as
reference pictures or to adjust the scanner. Keep them in a separate folder.
Write a JSON manifest in that folder using the exact card IDs shown in the
local library. For example

```json
{
  "version": "ezra-camera-check-v1",
  "kind": "held_out_camera",
  "samples": [
    {"photo": "eevee-delta.jpg", "card_id": "me06-078"},
    {"photo": "eevee-30th.jpg", "card_id": "30th-..."}
  ]
}
```

Replace the example ID with the actual ID printed in the library or listed
in the local index. Record lighting, distance and any glare separately.
Do not use these photos as training examples. Run

```bash
python scripts/evaluate_scanner.py path/to/manifest.json --output data/evaluation/camera-report.json
python scripts/evaluate_scanner.py path/to/manifest.json --compare-printed --output data/evaluation/clue-comparison.json
python scripts/report_scan_times.py
```

Top-1 means the first guess is right. Top-3 means the right printing is in
the first three. Median is the middle time. P95 is the time at or below
which roughly 95% of scans finish. The report counts failures too. Run the
timing report on the Pi for device timings.

## Development check results

On the Mac, 36 simulated pictures made from the same TCGdex artwork as the
reference library all ranked first. This checks the software path and does
not measure real camera accuracy. A three-picture printed-clue smoke check
also ranked all three first, with noticeably more processing time. These
small checks do not establish that printed clues help. Use fresh Pi photos
and the same exact-printing labels to compare before enabling the experiment.

## Backup and recovery

```bash
python scripts/backup_scanner.py
```

This saves a verified archive under `~/pokescan-backups`. Copy it to a
separate safe drive before the fair. To check a test restore without
overwriting the live scanner, use a new destination folder

```bash
python scripts/backup_scanner.py --restore-test ~/pokescan-backups/BACKUP.tar.gz --to ~/pokescan-restore-test
```

Replace BACKUP with the actual filename. If the page fails to open, wait
briefly, then try the PokéScan Scanner desktop icon. An adult can inspect
the service with `sudo journalctl -u pokescan.service -n 40`.
