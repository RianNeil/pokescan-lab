#!/usr/bin/env bash
set -euo pipefail

if [ "$(id -u)" -eq 0 ]; then
  printf '%s\n' "Run this as your normal Pi account, not with sudo. The script will ask for sudo when needed." >&2
  exit 1
fi

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
service_user="$(id -un)"
service_home="$HOME"
python_path="$project_dir/.venv/bin/python"

if [ ! -x "$python_path" ]; then
  printf 'PokéScan Python environment not found at %s. Set up the project environment first.\n' "$python_path" >&2
  exit 1
fi

if ! command -v sudo >/dev/null 2>&1 || ! command -v systemctl >/dev/null 2>&1; then
  printf '%s\n' "This setup needs sudo and systemd, which are part of Raspberry Pi OS." >&2
  exit 1
fi

service_temp="$(mktemp)"
trap 'rm -f "$service_temp"' EXIT
cat > "$service_temp" <<EOF
[Unit]
Description=PokéScan Lab local card scanner
After=local-fs.target

[Service]
Type=simple
User=$service_user
SupplementaryGroups=video
WorkingDirectory=$project_dir
Environment=HOME=$service_home
Environment=PYTHONUNBUFFERED=1
ExecStart=$python_path -m pokescan
Restart=on-failure
RestartSec=3
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
EOF

sudo install -o root -g root -m 0644 "$service_temp" /etc/systemd/system/pokescan.service
sudo systemctl daemon-reload
sudo systemctl enable --now pokescan.service

autostart_file="$HOME/.config/labwc/autostart"
start_marker="# BEGIN PokéScan Lab scanner"
end_marker="# END PokéScan Lab scanner"
autostart_temp="$(mktemp)"
trap 'rm -f "$service_temp" "$autostart_temp"' EXIT

mkdir -p "$(dirname "$autostart_file")"
if [ -f "$autostart_file" ]; then
  awk -v start="$start_marker" -v end="$end_marker" '
    $0 == start { inside = 1; next }
    $0 == end { inside = 0; next }
    !inside { print }
  ' "$autostart_file" > "$autostart_temp"
fi
{
  printf '\n%s\n' "$start_marker"
  printf '"%s/scripts/open_scanner_browser.sh" &\n' "$project_dir"
  printf '%s\n' "$end_marker"
} >> "$autostart_temp"
chmod +x "$autostart_temp"
mv "$autostart_temp" "$autostart_file"

desktop_dir="$service_home/Desktop"
mkdir -p "$desktop_dir"
cat > "$desktop_dir/PokéScan-Scanner.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=PokéScan Scanner
Comment=Open the local card scanner
Exec="$project_dir/scripts/open_scanner_browser.sh"
Icon=camera-photo
Terminal=false
Categories=Education;
EOF
chmod +x "$desktop_dir/PokéScan-Scanner.desktop"

printf '%s\n' "PokéScan will start with the Pi. Restart the Pi to check it." \
  "The desktop icon is a backup way to open the scanner." \
  "Save the model and all event card references on the Pi before using it offline."
