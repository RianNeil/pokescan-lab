# PokéScan Lab

For the science-fair setup, modern card imports, offline checks, backups and
real-camera evaluation, follow [the science-fair checklist](docs/science-fair-checklist.md).
Downloaded artwork and scan photos stay local. The optional printed-number
experiment is off by default and needs Tesseract to read text.

Ezra's school STEM project: build a camera tool that takes a Pokémon card picture, suggests a match, and lets a person confirm or correct it.

## Where things live

- **Code:** [GitHub repository](https://github.com/RianNeil/pokescan-lab)
- **Tasks and checkboxes:** [PokéScan Lab in Linear](https://linear.app/towerb/project/pokescan-lab-14efa1055b40)
- **Plan, decisions, and experiment notes:** [PokéScan Lab Project Notebook in Notion](https://app.notion.com/p/403d236521828142a7fefeb69aad516c)
- **Codex instructions:** [AGENTS.md](AGENTS.md)
- **Project background and current decisions:** [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md)

## Current stage

The Raspberry Pi is set up with the official 64-bit Raspberry Pi OS, Python, SSH, an Arducam OV5647 camera, and the project repository. It can capture cards and run a local scanner page. The visual matcher compares saved card references and shows up to three guesses. The local page can browse the library, save a confirmed or corrected choice, and add a manually identified card from the current scan.

The science-fair goal is to identify the exact printing, including set and collector number. The current visual matcher is still a baseline and has sometimes ranked the wrong printing first. Adding a card saves an approved picture and its vector locally; it does not retrain the model. Online TCGdex search and removing a bad saved example remain future parts of [TOW-58](https://linear.app/towerb/issue/TOW-58/let-ezra-add-cards-and-teach-the-local-library). Other mission-critical work is tracked in [TOW-22](https://linear.app/towerb/issue/TOW-22/implement-baseline-card-matching), [TOW-55](https://linear.app/towerb/issue/TOW-55/use-set-and-collector-number-to-distinguish-card-printings), and [TOW-57](https://linear.app/towerb/issue/TOW-57/store-exact-card-printings-and-picture-vectors-offline). Automatic Pi startup is tracked in [TOW-56](https://linear.app/towerb/issue/TOW-56/make-the-pi-scanner-start-by-itself-for-the-science-fair), followed by the full offline rehearsal in [TOW-32](https://linear.app/towerb/issue/TOW-32/pre-event-rehearsal-cold-boot-and-scan-with-wi-fi-off).

## Download the selected card references

After the latest code is on the Pi, run this once while the Pi has internet:

```bash
cd ~/pokescan-lab
python3 scripts/download_reference_cards.py
```

The script uses the ten selected TCGdex card IDs in `data/starter_cards.json`, downloads their card details and high-quality WebP reference images, and saves them under `data/reference_library/`. The local index can be read with `pokescan.reference_cards.load_reference_cards()` or searched by TCGdex ID with `find_reference_card()`. After this download, the saved reference library can be read without internet.

Downloaded card artwork and its generated local index are ignored by Git. They are for the project’s local experiments; the image source is recorded in the index, and the artwork should not be redistributed without permission.

## Clean up card pictures (TOW-25)

OpenCV is the picture-cleanup tool. It is not a custom AI model. On the Pi, set up the project environment once. `--system-site-packages` lets the environment use camera packages installed by Raspberry Pi OS:

```bash
cd ~/pokescan-lab
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

To make a cleaned-up copy of the Pi camera photo without changing the original:

```bash
python scripts/preprocess_card_images.py test-images/test-card.jpg
```

To make cleaned-up copies of all saved TCGdex reference pictures:

```bash
python scripts/preprocess_card_images.py data/reference_library/images --reference-images
```

The cleaned pictures and side-by-side previews are saved in `data/preprocessed/`, which stays local and is not pushed to GitHub. For a camera photo, the script tries to find the card edges and straighten the card. If it cannot find the edges, it keeps the photo, prints a warning, and creates a preview so we can inspect it.

## Use the PokéScan scanner on the Pi (TOW-27)

Run the scanner on the Raspberry Pi, because the camera is connected to the Pi:

```bash
cd ~/pokescan-lab
source .venv/bin/activate
python -m pokescan
```

Leave that Terminal window open. In the Pi's web browser, open <http://127.0.0.1:8000>. Put one card in front of the camera and click **Take picture**. The page shows the camera photo, the cleaned-up copy, and up to three card guesses with similarity scores. Confirm the best guess, correct it by choosing a saved printing, or open **Local card library**. After taking a picture, **Add scanned card** lets Ezra enter the exact printing details and save the current picture as a local example. Click **Take picture** again to scan another card. To stop the app, go back to Terminal and press Control-C.

After saving, the Pi prepares the picture for matching in the background. The library shows the preparation status and offers a retry if it fails. A new card appears in the library when its picture is ready. Pending preparation resumes when the app restarts.

The design preview at `design/tow-54-scanner-mockup.html` is only a drawing. The working screen is the matching PokéScan page served by the Python app at `http://127.0.0.1:8000/`. On a Mac, the screen can open, but the real camera button works only when the app is running on the Pi.

The current original stays in `test-images/test-card.jpg`; the current cleaned copy stays in `data/preprocessed/test-card-cleaned.jpg`. Scan history and added card pictures are kept under `data/scans/` and `data/card_references/`. These local image folders and the SQLite database are ignored by Git, so the photos stay on the Pi.

## Make the scanner start with the Pi (TOW-56)

After the one-time setup, the Pi starts the local Python app and opens the scanner page full-screen when the Raspberry Pi OS desktop starts. The camera stays on the Pi, and the event does not need a Mac, Termius, or Wi-Fi.

While the Pi has internet, download the currently selected ten card pictures and run matching once so the model and card vectors are saved locally. Then install the startup setup:

```bash
cd ~/pokescan-lab
python3 scripts/download_reference_cards.py
source .venv/bin/activate
python -c "from pokescan.card_matching import get_matcher; get_matcher(); print('Offline card matching is ready')"
./scripts/install_pi_autostart.sh
```

The installer asks for the Pi account's sudo password once. It enables the Python app service, adds Chromium to the Raspberry Pi OS desktop startup, and puts a **PokéScan Scanner** backup icon on the desktop. Then restart the Pi to check the automatic startup. See [the one-time setup and recovery guide](docs/pi-autostart.md) for the Wi-Fi-off rehearsal and troubleshooting steps.

Raspberry Pi OS with Desktop normally signs into the desktop automatically. If this was changed, enable **Desktop Auto Login** in Raspberry Pi Control Centre under **Preferences → Control Centre → System** so the browser can open after power-on. Anyone with physical access can use that local Pi account; use this only for the dedicated scanner device.

## First card-matching experiment (TOW-22)

Card matching uses **MobileNetV2 1.0 int8**, a small pretrained image model from the [ONNX Model Zoo](https://github.com/onnx/models/blob/main/validated/vision/classification/mobilenet/README.md). The model is Apache 2.0 licensed. [ONNX Runtime's CPU package](https://onnxruntime.ai/docs/get-started/with-python.html) has a CPython 3.13 Linux ARM64 wheel, which fits this Pi's 64-bit OS and Python. We are not training a new model. MobileNet was taught to recognize everyday ImageNet categories, not individual Pokémon cards. For this first experiment, its 1,000 output scores become a compact image vector. We compare vectors with cosine similarity: a larger score means the model thinks two pictures are more alike. The score is a ranking clue, not a probability or a promise that the guess is right.

Adding a card reference means saving the exact card printing's details and one or more example pictures, then making vectors with the same pretrained model. A correction must not silently overwrite the model or older examples. The goal is for two printings of the same Pokémon to stay separate by set and collector number. TOW-55 tests printed set/number text as an extra clue; TOW-57 and TOW-58 cover the local library and Ezra's add/correct screen.

The app makes cleaned copies of the ten references using `preprocess_card_image(..., detect_card=False)`. A scan uses the same existing cleanup with card-edge detection. Both are resized to 224 × 224 RGB, scaled to 0–1, and normalized with ImageNet's standard channel means and deviations. The model runs on `CPUExecutionProvider` with two inference threads. Its model file is kept under the ignored `data/reference_library/` folder; card details, picture checksums, and vectors are saved in the ignored `data/pokescan.sqlite3` database. The model downloads the first time matching starts, so the Pi needs internet for that first run; later matches use the local files.

After updating the Pi and installing `requirements.txt`, download the ten reference pictures if needed, then start the app as described above. The first capture may take longer while the model downloads and vectors are made for new local reference pictures. Later captures compare the new photo with all active local reference vectors and show up to three exact-card guesses with their set, collector number, cosine score, and photo-matching time. Each saved vector records the model and settings checksums so it can be rebuilt if the model or settings change.

To compare several sample photos with known cards, save the photos locally on the Pi, then run (repeat `--expected-id` in the same order as the photo paths):

```bash
python scripts/benchmark_matching.py test-images/sample-1.jpg test-images/sample-2.jpg \
  --expected-id base3-50 --expected-id 30th-144 \
  --output data/preprocessed/tow-22-pi-results.json
```

The report separates first-run setup time from each photo's matching time and lists the top three guesses. Example recordings:

| Pi sample photo | Correct card ID | Top guess | Top-three result | Matching time |
| --- | --- | --- | --- | --- |
| Pending Pi run | — | — | — | Not measured yet |

On the Mac, a sanity check compared three saved reference images against the ten-card list; each exact reference ranked itself first. It took 15.3–16.0 ms per image on that Mac. These controlled reference-image checks do not test camera photos, and the Mac time is not the Pi measurement.

Record a few real Pi camera photos here after running the benchmark. The Mac implementation can be checked locally, but its speed does not count as the Pi result. Keep the photo files and report local; the reference artwork is also excluded from Git.

## Run the starter on a Mac

Use Python 3.11 or newer. These steps make a private project environment, install the pinned Python packages, and start the local app. The Mac can show the page, but camera capture needs to run on the Pi.

```sh
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pokescan
```

When it starts, open <http://127.0.0.1:8000/health> in a browser. You should see a short JSON message saying the starter is running. Press Control-C in the terminal to stop it. To use the project another time, open a terminal in this folder, run `source .venv/bin/activate`, then run `python -m pokescan`.

On a Mac, the local app is only a setup check; it cannot use the Pi camera. The Pi camera was tested separately by running `scripts/capture_test.py` on the Pi.

## Project in one sentence

The Pi will take the picture and do the card matching. A simple browser screen on the Pi will let the presenter scan a card and confirm or fix the result. The presentation flow should not require typing terminal commands.
