# VGM Archiver – Agent Context

## Project Overview

**VGM Archiver** is a single-file Python CLI tool that archives audio from online playlists with HD cover art. It is intended for personal and educational use — downloading content you have the right to access.

The entire application lives in `download.py` (~920 lines). There is no web frontend, no test suite, and no CI pipeline — just the downloader, a Dockerfile, and a README.

## Architecture

```
vgm-archiver/
├── download.py          # The entire application (single file, ~920 lines)
├── Dockerfile           # python:3.12-slim + ffmpeg + deno
├── requirements.txt     # yt-dlp, mutagen, py7zr
├── README.md
├── LICENSE
└── .gitignore
```

### Key Design Decisions

- **Single-file architecture**: Everything is in `download.py`. No package structure, no modules. Keep it that way unless there's a strong reason to split.
- **Opus as default format**: YouTube delivers audio as Opus. Downloading as Opus means only remuxing (container change), zero re-encoding, zero quality loss. This is intentional and the core quality philosophy.
- **Individual video downloads**: The playlist is analyzed first (`extract_flat`), then each video is downloaded individually in a loop. This allows per-video retries, progress tracking, and correct index padding.
- **Archive file for incremental downloads**: `.downloaded_archive.txt` in the output folder tracks downloaded video IDs. yt-dlp writes to this file only after a video is fully downloaded AND all postprocessing is complete. Interrupted downloads are NOT marked as done.
- **HD cover from video frame**: Instead of using YouTube's low-res thumbnail (~480p), a frame is extracted from the middle of the actual video via ffmpeg. This gives 1080p cover art. Falls back to YouTube thumbnail on failure.
- **7z archive with FILTER_COPY**: Uses py7zr (pure Python) to create 7z archives with no compression (store mode), since audio files are already compressed. No external 7z binary needed.

## Code Structure (download.py)

The file is organized top-to-bottom in this order:

| Section | Lines (approx.) | Purpose |
|---|---|---|
| Module docstring + imports | 1–60 | stdlib, yt-dlp, mutagen, py7zr (optional) |
| Configuration constants | 60–90 | `FORMAT_PRESETS`, `DEFAULT_FORMAT`, `ARCHIVE_FILENAME`, retry settings |
| `FORMAT_WARNINGS` | 85–105 | Per-format warnings shown before download |
| `check_ffmpeg()` | ~106 | Verifies ffmpeg is in PATH |
| `build_yt_dlp_opts()` | ~113–210 | Builds the yt-dlp options dict (format, postprocessors, archive, hooks) |
| `progress_hook()` / `pp_hook()` | ~212–248 | Progress bar and postprocessor status display |
| `clean_url()` | ~250–265 | Removes zsh shell-escaping artifacts from URLs |
| HD Cover pipeline | ~270–500 | `_find_video_stream_url()`, `_extract_video_frame()`, `_replace_cover_art()`, `_apply_video_frame_cover()` |
| `UNAVAILABLE_TITLES` | ~495 | Placeholder titles for deleted/private videos |
| `DownloadResult` dataclass | ~500 | Tracks download statistics |
| `download_single_video()` | ~504–560 | Per-video download with retry loop |
| `_short_error()` / `_sanitize_filename()` | ~563–580 | Utility functions |
| `create_zip()` | ~577–635 | 7z archive creation via py7zr |
| `download_playlist()` | ~637–780 | **Main orchestrator**: URL cleaning → playlist analysis → per-video download loop → summary → zip |
| `_print_summary()` | ~782–840 | End-of-run summary with stats, failures, unavailable videos |
| `main()` | ~842–922 | CLI argument parsing via argparse, validation, entry point |

## Key Functions

### `download_playlist()` — The main orchestrator
1. Cleans URL (removes zsh escaping artifacts)
2. Creates output directory
3. Analyzes playlist via `extract_flat` (fast, no actual downloads)
4. Iterates over entries, skipping already-archived and unavailable videos
5. Calls `download_single_video()` for each
6. Handles `KeyboardInterrupt` gracefully (keeps already-downloaded files)
7. Prints summary
8. Optionally creates 7z archive

### `download_single_video()` — Per-video download with retries
- Pads the playlist index (e.g. "001") based on total video count via `zfill()`
- Creates a fresh `YoutubeDL` instance per attempt (clean state)
- Retry loop with exponential backoff (5s base, 120s max)
- After successful download, applies HD video frame cover
- yt-dlp writes to archive file only after full download + postprocessing

### `build_yt_dlp_opts()` — yt-dlp configuration
- Format: `bestaudio/best` with sort by `abr, asr, acodec`
- Postprocessors chain: thumbnail WebP→JPG → extract audio → metadata → embed thumbnail
- `remote_components: ["ejs:github"]` — required for YouTube's n-parameter JS challenge (without this, downloads throttle to ~50KB/s)
- `download_archive` — path to `.downloaded_archive.txt`

### HD Cover Pipeline (`_apply_video_frame_cover()`)
1. Finds the audio file by `[video_id]` in filename
2. Fetches video info via yt-dlp (duration, stream URLs)
3. `_find_video_stream_url()` picks best video-only stream ≤1080p
4. `_extract_video_frame()` runs ffmpeg with `-ss` before `-i` (fast seeking, minimal download)
5. `_replace_cover_art()` replaces cover via mutagen (supports Opus/OGG, MP3, FLAC)
6. Temp file cleanup in `finally` block
7. Any failure falls back silently to the YouTube thumbnail

### `create_zip()`
- Uses `py7zr.FILTER_COPY` (store, no compression)
- Includes all files except `.7z` and `.tmp_*`
- Default filename: `{playlist_title}_{timestamp}.7z`
- py7zr is optional — graceful skip if not installed

## CLI Arguments

| Argument | Default | Description |
|---|---|---|
| `url` (positional) | required | YouTube playlist or video URL |
| `-f` / `--format` | `opus` | Output format: opus, best, mp3, flac, wav |
| `-o` / `--output` | `./downloads` | Output directory |
| `--retries` | `10` | Max retry attempts per video |
| `--cookies-from-browser` | None | Browser to read cookies from (for age-restricted videos) |
| `--no-video-cover` | False | Use YouTube thumbnail instead of HD video frame |
| `--no-zip` | False | Disable automatic 7z archive creation |
| `--zip-name` | None | Custom archive filename (without extension) |

## Runtime Dependencies

| Dependency | Purpose | Required? |
|---|---|---|
| **yt-dlp** | YouTube download engine | Yes |
| **mutagen** | Audio metadata / thumbnail embedding | Yes |
| **ffmpeg** | Audio extraction, thumbnail conversion, HD frame extraction | Yes (system binary) |
| **deno** | JavaScript runtime for yt-dlp's YouTube n-parameter challenge solver | Yes (system binary) |
| **py7zr** | Pure Python 7z archive creation | Optional (for zip feature) |

## Docker

The Dockerfile uses `python:3.12-slim` and installs ffmpeg + deno. The entrypoint is `python3 /app/download.py --output /output`. Usage:

```bash
docker build -t vgm-downloader .
docker run --rm -v ~/Music/VGM:/output vgm-downloader "https://youtube.com/playlist?list=PLxxx"
```

## Output File Naming

Pattern: `{padded_index} - {title} [{video_id}].{ext}`

Example: `001 - Final Fantasy VII - Aerith's Theme [dQw4w9WgXcQ].opus`

- Index is zero-padded based on total video count (`zfill`)
- Video ID in brackets allows reliable file identification
- `windowsfilenames: True` ensures cross-platform compatibility

## Important Behaviors

1. **Incremental downloads**: `.downloaded_archive.txt` contains one line per video (`youtube {video_id}`). yt-dlp only writes an entry after the video is **completely** downloaded and all postprocessing is done. Interrupting mid-download does NOT mark the video as complete.

2. **Ctrl+C handling**: `KeyboardInterrupt` is caught in `download_playlist()`. Already-downloaded files and the archive file are preserved. The next run resumes where it left off.

3. **7z archive is default**: Created automatically after download unless `--no-zip` is passed. If a rerun downloads nothing new and a `.7z` already exists, the archive step is skipped.

4. **Unavailable video detection**: Videos with titles matching `UNAVAILABLE_TITLES` (e.g. "[Deleted video]", "[Private video]") are logged as `[GONE]` and listed in the summary.

5. **URL cleaning**: Zsh can mangle URLs when pasted unquoted (`?` → `\?`, `&` → `\&`). `clean_url()` strips these backslashes and also removes the `&si=` tracking parameter.

## Code Style Conventions

- **Language**: All code, comments, log messages, and docstrings are in **English**
- **No emojis** in output — uses bracket tags like `[OK]`, `[WARN]`, `[FAIL]`, `[SKIP]`, `[GONE]`, `[STOP]`, `[ZIP]`, `[COVER]`, `[INFO]`, `[WAIT]`
- **KISS principle** — no over-engineering, no unnecessary abstractions
- **Single file** — do not split into modules unless the file grows significantly beyond current size
- **Type hints** on function signatures (Python 3.12 syntax: `str | None`, `list[dict]`)
- **No classes** except `DownloadResult` dataclass — functions are preferred
- **Docstrings** on all public functions (Google-ish style, brief)
- **Private functions** prefixed with `_` (e.g. `_find_video_stream_url`, `_sanitize_filename`)

## Core Requirements (DO NOT break these)

These features were carefully designed and verified. Any future changes must preserve them.

### 1. Zero Quality Loss (Opus Remux)
YouTube delivers audio as Opus (~160kbps). When downloading as Opus (the default), yt-dlp only **remuxes** — the audio data is copied 1:1, only the container changes. This means **0 re-encodings = 0 quality loss**. This is the #1 design goal. Never add unnecessary transcoding steps. Only when the user explicitly picks a different format (mp3, flac, wav) does a single conversion happen.

### 2. Interrupt Safety (Archive Integrity)
The `.downloaded_archive.txt` file must **never** contain a video ID for a half-finished download. yt-dlp writes the `youtube {video_id}` line only **after** the full download + all postprocessing (audio extraction, thumbnail embedding, metadata) is complete. If the user presses Ctrl+C mid-download, that video is **not** marked as done and will be re-downloaded on the next run. This is handled by yt-dlp internally — do not add manual writes to the archive file before download completion.

### 3. HD Cover Art (1080p from Video Frame)
Default behavior: extract a frame from the **middle** of the video via ffmpeg (single frame, minimal bandwidth) and embed it as cover art via mutagen. This gives ~1080p covers instead of YouTube's blurry ~480p thumbnails. The pipeline: `yt-dlp info → find video-only stream ≤1080p → ffmpeg -ss {midpoint} -i {stream} -vframes 1 → mutagen replace cover`. Any failure in this chain falls back silently to the YouTube thumbnail — never crash or abort.

### 4. Incremental Downloads (Resume Support)
On re-runs, only new videos are downloaded. The archive file (`.downloaded_archive.txt`) tracks what's done. The playlist is always analyzed in full (even already-downloaded videos) so that **index numbering stays consistent** across runs. A pre-loaded `archived_ids` set provides fast skip detection in the loop, while yt-dlp's own `download_archive` option handles the authoritative check.

### 5. Index Padding Scales Dynamically
Filenames are padded with `zfill(len(str(total)))`. For 50 videos: `01`–`50`. For 741 videos: `001`–`741`. For 10,000+: `00001`–`10000`. This works correctly for any playlist size — no hardcoded width.

### 6. 7z Archive (Store, No Compression)
After download, a `.7z` archive is created by default (disable with `--no-zip`). Uses py7zr with `FILTER_COPY` — **store mode, no compression** — because Opus/MP3/FLAC files are already compressed. Compressing them again wastes CPU for ~0% size reduction. The `.downloaded_archive.txt` is included in the 7z. On re-runs: if nothing new was downloaded and a `.7z` already exists, the archive step is skipped.

### 7. Unavailable Video Detection
Deleted and private videos appear in playlists with placeholder titles like "[Deleted video]" or "[Private video]". These are detected via `UNAVAILABLE_TITLES`, tagged as `[GONE]` in the output, and listed separately in the summary. They do not cause errors or retries.

### 8. Robust Retry Logic
Each video gets up to 10 attempts (configurable via `--retries`). Exponential backoff: 5s → 10s → 20s → ... capped at 120s. Each attempt uses a **fresh `YoutubeDL` instance** (clean state). Failed videos are logged but don't abort the playlist — the summary lists all failures with URLs for manual retry.

### 9. Shell-Safe URL Handling
Zsh mangles unquoted URLs (`?` → `\?`, `&` → `\&`). `clean_url()` strips these backslashes automatically, and also removes the `&si=` tracking parameter YouTube adds to shared links. Users don't need to worry about quoting.

### 10. Pure Python (No External Binaries for Archiving)
The 7z archive uses py7zr (pure Python), not an external `7z`/`p7zip` binary. This simplifies the Docker image and avoids system dependency issues. ffmpeg and deno are the only required system binaries.
