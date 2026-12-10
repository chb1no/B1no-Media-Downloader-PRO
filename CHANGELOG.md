# Changelog

## v1.4.2 (2026-12-10)
- **Zero-Tear Page Switching During Active Downloads:** Fixed window tearing and overlapping video lists when switching sidebar pages mid-download (`StackedWidget` transition stabilization, safe `FastScrollArea` opaque paint handling, and fixed-height playlist status header).
- **Reduced UI Thread & Paint Load:** Suppressed redundant UI/stylesheet updates on hidden pages (`isVisible()` dirty sync) and unchanged rows (`TaskRowWidget` visual state cache + debounced `DownloadPage` recent-files updates without blocking disk `Path.exists()` checks).
- **Memory & Scroll Stability:** Fixed `RangeSlider.PreviewPopup` memory leak on slider destruction, eliminated synchronous `CardWidget` flushing in `_on_download_selected` via `_selected_indices`, and cleared child focus before playlist/task row removal.
- **UX & Diagnostics (with v1.4.1 polish):** Includes `SpinnerSplashScreen`, non-intrusive soft Update Banner, real-time playlist selection counter (`Сонгогдсон: X / Y`), detailed playlist filtering/Mix diagnostics, `TaskManager.active_tasks` fix, and `certifi`/Windows CA Store SSL support for the built-in updater.

## v1.4.0 (2026-12-09)
- Clipboard Monitor, `RangeSlider` Trim Preview & Converter Trimmer, Ghost-style stream selector, sequential playlist queue with live row status & `_b1no_tmp` disk safety, instant cached sidebar tabs, and main-thread GC stability.
