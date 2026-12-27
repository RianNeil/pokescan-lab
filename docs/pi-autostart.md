# Make PokéScan open when the Pi starts

This is a one-time setup for the Raspberry Pi. After it is installed, the Pi starts the local scanner app and opens the scanner page full-screen when the desktop starts. The camera, card references, and model stay on the Pi; the event does not need a Mac, Termius, or internet.

## One-time setup

1. On the Pi, connect to Wi-Fi and make sure the project environment and every card reference needed for the event are saved locally. The current starter library has ten cards.
2. Start matching once while the Pi has internet so the MobileNet model and vectors for the saved card pictures are stored on the Pi.
3. In Termius, run the installer from the project folder:

   ```bash
   cd ~/pokescan-lab
   ./scripts/install_pi_autostart.sh
   ```

   It installs a system service for the Python app, adds a Raspberry Pi OS desktop startup command for Chromium, and adds a **PokéScan Scanner** desktop icon as a backup. It asks for the Pi account's sudo password once.

4. Restart the Pi. Wait for the PokéScan page to open full-screen.
5. Turn Wi-Fi off and scan a known card. Repeat after another restart.

## If the page does not open

1. Wait a minute for the Pi to start.
2. On the desktop, double-click **PokéScan Scanner**.
3. If the page still does not open, ask an adult to check the local app service before the event. The service log is available with `sudo journalctl -u pokescan.service -n 40`.

Raspberry Pi OS with Desktop normally signs into the desktop automatically. If this setting was changed, the one-time setup needs **Desktop Auto Login** enabled in Raspberry Pi Control Centre under **Preferences → Control Centre → System**. Automatic sign-in means anyone with physical access to the Pi can use its local account, so keep this setting only on the dedicated scanner device.

## How it starts

- `pokescan.service` starts `python -m pokescan` and restarts it if it exits with an error.
- Raspberry Pi OS uses `~/.config/labwc/autostart` to start the local browser helper after the desktop loads.
- The helper checks `/health` on `127.0.0.1` before opening Chromium in kiosk mode. It does not wait for Wi-Fi.
- `data/pokescan.sqlite3` and `data/browser-startup.log` are local files and are not committed to Git.

This setup is built for the project's official Raspberry Pi OS with Desktop. It does not install a custom OS or add a hosted service.
