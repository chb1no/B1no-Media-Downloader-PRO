# B1no Media Downloader PRO

**B1no Media Downloader PRO** is a fast, standalone Windows desktop media downloader and studio tool built with Python (PySide6), `yt-dlp`, and `FFmpeg`. It pairs seamlessly with the **B1no Media Companion** browser extension to capture direct video streams, HLS (`.m3u8`), and MPEG-DASH (`.mpd`) playlists effortlessly.

---

## Key Features / Гол боломжууд

* **Universal Video & Audio Downloading:** Download videos in `2160p (4K)`, `1440p (2K)`, `1080p (Full HD)`, `720p`, `480p`, `360p`, or extract high-bitrate `MP3 (320 kbps / 192 kbps)` audio.
* **Dynamic Quality Selector:** Automatically analyzes links and highlights the exact resolutions available for each video.
* **Standard H.264 (MP4) Mode:** Automatically transcodes `AV1`, `VP9`, and `HEVC` streams into universally compatible `H.264 (AVC1) + AAC` MP4 files without downscaling 1440p/2160p resolutions.
* **Media Studio (Converter & Trimmer):**
  * **Lossless Trimming (`-c copy`):** Cut video clips by start and end timestamps in seconds without re-encoding.
  * **Resolution Scaling:** Resize videos to `1080p`, `720p`, `480p`, `360p`, or custom dimensions.
  * **Remux & Audio Extraction:** Instant container remuxing (`MKV / WEBM / TS -> MP4`) and `320 kbps MP3` extraction.
  * **Custom Output & Disk Monitor:** Choose any target drive/folder with real-time free disk space checks.
* **Smart Hardware Acceleration:** Auto-detects NVIDIA GPU (`h264_nvenc`) encoding with automatic fallback to high-quality CPU (`libx264`) encoding.
* **B1no Media Companion Extension:** Captures protected `.m3u8` / `.mpd` streams directly from Chrome or Edge and sends them to the desktop app with one click.
* **Built-in Auto-Updater:** Checks GitHub Releases automatically so you stay up to date with the latest version.

---

## Installation / Суулгах заавар

1. Go to the **[Releases](https://github.com/chb1no/B1no-Media-Downloader-PRO/releases/latest)** page.
2. Download **`B1no_Media_Downloader_PRO_v1.2.0_Setup.exe`**.
3. Run the installer and launch **B1no Media Downloader PRO** from your Desktop or Start Menu.

---

## Browser Extension Setup / Хөтөчийн өргөтгөл суулгах

1. Open Chrome or Microsoft Edge and navigate to `chrome://extensions` (or `edge://extensions`).
2. Enable **Developer mode** in the top-right corner.
3. Click **Load unpacked** and select the `browser_extension` folder inside your installation directory (or repository).
4. Keep **B1no Media Downloader PRO** running in the background while browsing to capture streams automatically.

---

## Tech Stack
* **UI Framework:** Python 3, PySide6 (Fluent Dark Theme)
* **Core Engines:** `yt-dlp`, `FFmpeg` / `FFprobe`, `Deno`
* **Packaging:** Nuitka Standalone Compiler & Inno Setup 6