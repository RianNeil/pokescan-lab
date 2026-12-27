#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
scanner_url="http://127.0.0.1:8000/"
health_url="http://127.0.0.1:8000/health"
log_file="$project_dir/data/browser-startup.log"

mkdir -p "$project_dir/data"
attempt=0
while [ "$attempt" -lt 90 ]; do
  if python3 -c 'import json, urllib.request; response = urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=1); data = json.load(response); raise SystemExit(0 if data.get("status") == "ok" else 1)' >/dev/null 2>&1; then
    break
  fi
  attempt=$((attempt + 1))
  sleep 1
done

if [ "$attempt" -ge 90 ]; then
  message="PokéScan did not start within 90 seconds. Use the PokéScan Scanner desktop icon to try again."
  printf '%s %s\n' "$(date --iso-8601=seconds)" "$message" >> "$log_file"
  if command -v notify-send >/dev/null 2>&1; then
    notify-send --urgency=critical "PokéScan did not start" "Use the PokéScan Scanner desktop icon to try again."
  fi
  exit 1
fi

if command -v chromium >/dev/null 2>&1; then
  browser="$(command -v chromium)"
elif command -v chromium-browser >/dev/null 2>&1; then
  browser="$(command -v chromium-browser)"
else
  message="Chromium was not found. Install the browser, then use the PokéScan Scanner desktop icon."
  printf '%s %s\n' "$(date --iso-8601=seconds)" "$message" >> "$log_file"
  if command -v notify-send >/dev/null 2>&1; then
    notify-send --urgency=critical "PokéScan browser not found" "Please ask for help installing Chromium."
  fi
  exit 1
fi

printf '%s Opening %s\n' "$(date --iso-8601=seconds)" "$scanner_url" >> "$log_file"
exec "$browser" \
  --kiosk \
  --no-first-run \
  --noerrdialogs \
  --disable-infobars \
  --disable-session-crashed-bubble \
  --disable-restore-session-state \
  "$scanner_url"
