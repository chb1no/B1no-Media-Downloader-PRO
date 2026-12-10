# b1no Media

**b1no Media** is a fast, standalone Windows desktop media downloader and studio tool built with Python (`PySide6`), `yt-dlp`, `FFmpeg`, and `Deno`. It pairs seamlessly with the **b1no Media Companion** browser extension to capture direct video streams, HLS (`.m3u8`), and MPEG-DASH (`.mpd`) playlists effortlessly.

## Key Features

* **Universal Video & Audio Downloading:** Download videos across available resolutions (`4K`, `2K`, `1080p`, `720p`, `480p`, `360p`) or extract high-bitrate audio (`MP3` / `AAC` / `Opus`).
* **Playlist Downloader & Smart Codec Fallback:** Extract playlists with clear filtering and duplicate/unavailable item summaries, prefer ready `H.264` (`avc1`) streams without forced re-encoding, fall back cleanly to `VP9`/`AV1` when needed, and display codec badges and per-item stream specs (`fps`, `bitrate`).
* **Dynamic Quality & Codec Selector:** Automatically analyzes links and displays available resolutions, codecs, and stream details.
* **Media Studio (Converter & Trimmer):**
  * **Lossless Trimming (`-c copy`):** Cut video clips by start and end timestamps without re-encoding.
  * **Resolution Scaling:** Resize videos to `1080p`, `720p`, `480p`, `360p`, or custom dimensions.
  * **Remux & Audio Extraction:** Fast container remuxing (`MKV` / `WEBM` / `TS` -> `MP4`) and audio extraction.
  * **Custom Output & Disk Monitor:** Choose any target folder/drive with real-time free disk space checks.
* **Smart Hardware Acceleration:** Detects available GPU encoders (`NVENC`, `AMF`, `QuickSync`) with automatic fallback to `libx264` CPU encoding when needed.
* **b1no Media Companion Extension:** Captures `.m3u8` / `.mpd` / media streams directly from Chrome or Edge and sends them to the desktop app with one click.
* **Built-in Updater:** Checks for new releases and updates `yt-dlp` directly from inside the app.

## Installation

1. Go to the **Releases** page.
2. Download `b1no_Media_v1.4.2_Setup.exe`.
3. Run the installer and launch **b1no Media** from your Desktop or Start Menu.

## Recent Release Notes (v1.4.2)

* Fixed window tearing and list overlap when switching sidebar pages during active downloads.
* Suppressed redundant updates on hidden pages and unchanged task rows (`isVisible()` guard, state caching, debounced recent-files refresh).
* Fixed `RangeSlider.PreviewPopup` memory leak and data-backed playlist selection/focus stability.
* Added `SpinnerSplashScreen`, non-intrusive Update Banner, live playlist selection counter, and `certifi`/Windows CA Store updater SSL support (see `CHANGELOG.md`).

## Browser Extension Setup

1. Open Chrome or Microsoft Edge and navigate to `chrome://extensions` (or `edge://extensions`).
2. Enable **Developer mode** in the top-right corner.
3. Click **Load unpacked** and select the `browser_extension` folder inside your installation directory (or repository).
4. Keep **b1no Media** running in the background while browsing to capture streams automatically.

## Tech Stack

* **UI Framework:** Python 3, PySide6 (Fluent Dark Theme)
* **Core Engines:** `yt-dlp`, `yt-dlp-ejs`, `FFmpeg` / `FFprobe`, `Deno`
* **Packaging:** Nuitka Standalone Compiler & Inno Setup 6