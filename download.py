#!/usr/bin/env python3
"""
Playlist audio archiver – best quality + HD covers.

Intended for personal use with content you have the right to download.

Features:
  • Only downloads new videos (archive file tracks previously downloaded)
  • Smart codec choice: keep original = no conversion = no quality loss
  • HD cover from video frame (instead of low-res YouTube thumbnail)
  • Progress display & error handling
  • Retry logic for flaky downloads

Quality note:
  YouTube delivers audio as Opus (~160kbps) or AAC – both lossy.
  That means: Opus→FLAC brings ZERO quality gain, only larger files.
  Therefore: "best" = keep original codec (0 conversions = 0 loss).
  Only when you explicitly choose a format, it gets converted ONCE.

Requirements:
  pip install yt-dlp mutagen
  ffmpeg must be in PATH

Usage:
  python download.py "https://www.youtube.com/playlist?list=PLxxxxxx"
  python download.py --format opus "https://www.youtube.com/playlist?list=PLxxxxxx"
  python download.py --output ~/Music/Playlist "https://www.youtube.com/playlist?list=PLxxxxxx"
"""

import argparse
import base64
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from dataclasses import dataclass, field
from pathlib import Path

try:
    import yt_dlp
except ImportError:
    print("ERROR: yt-dlp is not installed. Please install:")
    print("       pip install yt-dlp")
    sys.exit(1)

try:
    import mutagen  # noqa: F401 – required by yt-dlp for thumbnail embedding
except ImportError:
    print("ERROR: mutagen is not installed (required for thumbnail embedding).")
    print("       pip install mutagen")
    sys.exit(1)

try:
    import py7zr
except ImportError:
    py7zr = None  # Optional – only needed for --zip


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Output format presets
# QUALITY FIRST: Default = Opus.
# YouTube delivers audio almost always as Opus – if we choose Opus as target,
# it only gets remuxed (audio data copied 1:1, only container changes).
# = 0 re-encoding = 0 quality loss!
# Opus is supported basically everywhere in 2026: Android, iOS 17+, Windows 10+, macOS.
# Plus: thumbnails & metadata are embedded.
FORMAT_PRESETS = {
    "opus": {"codec": "opus", "desc": "Opus - 0 loss (remux), thumbnails, universally compatible"},
    "best": {"codec": "best", "desc": "Keep original (Opus/AAC depending on source)"},
    "mp3":  {"codec": "mp3",  "desc": "MP3 320 kbps \u2013 max compatibility, but lossy\u2192lossy loss"},
    "flac": {"codec": "flac", "desc": "FLAC \u2013 source is lossy \u2192 larger but not better!"},
    "wav":  {"codec": "wav",  "desc": "WAV \u2013 huge, NO cover art possible!"},
}

DEFAULT_FORMAT = "opus"
ARCHIVE_FILENAME = ".downloaded_archive.txt"
MAX_RETRIES = 10          # Per video: number of retry attempts
RETRY_WAIT_BASE = 5       # Seconds between retries (doubles each time)
MAX_RETRY_WAIT = 120      # Maximum wait time between retries

# Format-specific warnings shown before download starts
FORMAT_WARNINGS: dict[str, list[str]] = {
    "wav": [
        "WARNING: WAV does NOT support embedded thumbnails/metadata!",
        "    Cover art and title will be lost. Files will be huge (~50 MB/song).",
        "    YouTube source is lossy anyway -> no quality gain.",
        "    Recommendation: --format opus (default) - 0 loss + thumbnails",
    ],
    "flac": [
        "WARNING: YouTube delivers audio as Opus/AAC (lossy).",
        "    Converting to FLAC only makes the file larger,",
        "    but provides NO quality gain.",
        "    Recommendation: --format opus (default) - 0 loss",
    ],
    "mp3": [
        "NOTE: MP3: Maximum device compatibility, but Opus->MP3 is lossy->lossy",
        "    (slight quality loss from re-encoding).",
        "    For 0 loss: --format opus (default)",
    ],
}


def check_ffmpeg() -> bool:
    """Check if ffmpeg is available in PATH."""
    return shutil.which("ffmpeg") is not None


def build_yt_dlp_opts(
    output_dir: Path,
    archive_path: Path,
    fmt: str,
    retries: int = MAX_RETRIES,
) -> dict:
    """Build yt-dlp options dictionary.

    Conversion logic:
      - "best":  preferredcodec="best" → yt-dlp keeps the original codec
                 (Opus stays Opus, AAC stays AAC). No conversion = 0 loss.
      - "opus":  If source is already Opus → no re-encoding (yt-dlp detects this).
                 Otherwise: exactly 1x conversion.
      - "mp3":   Exactly 1x conversion to MP3 320kbps.
      - "flac":  Exactly 1x conversion (note: source is lossy, FLAC only makes
                 the file larger without quality gain).
    """

    preset = FORMAT_PRESETS.get(fmt, FORMAT_PRESETS["best"])
    codec = preset["codec"]

    # Filename template: "001 - Title [VideoID].ext"
    # playlist_index is set manually since we download videos individually.
    outtmpl = str(output_dir / "%(playlist_index)s - %(title)s [%(id)s].%(ext)s")

    # --- Postprocessors (order matters!) ---
    # 1. thumbnail webp->jpg, 2. extract audio, 3. metadata, 4. embed thumbnail
    extract_audio_pp: dict = {
        "key": "FFmpegExtractAudio",
        "preferredcodec": codec,  # "best" = keep original!
    }
    if codec == "mp3":
        extract_audio_pp["preferredquality"] = "320"
    elif codec != "best":
        extract_audio_pp["preferredquality"] = "0"  # Highest quality for the codec

    postprocessors = [
        {"key": "FFmpegThumbnailsConvertor", "format": "jpg"},
        extract_audio_pp,
        {"key": "FFmpegMetadata"},
        {"key": "EmbedThumbnail"},
    ]

    opts = {
        # Best available audio – no video
        # "bestaudio*" = audio-only streams (no video+audio mux)
        # Fallback to "bestaudio/best" if no pure audio stream exists
        "format": "bestaudio/best",

        # Format sorting: prioritize by audio quality
        # abr = audio bitrate (higher = better), asr = audio sample rate,
        # acodec = codec preference (Opus > Vorbis > AAC)
        "format_sort": ["abr", "asr", "acodec"],

        # Output
        "outtmpl": outtmpl,
        "restrictfilenames": False,
        "windowsfilenames": True,

        # Archive – skip already downloaded videos
        "download_archive": str(archive_path),

        # Write thumbnail file (required for EmbedThumbnail)
        "writethumbnail": True,

        # Postprocessors
        "postprocessors": postprocessors,

        # Retry & robustness
        "retries": retries,
        "fragment_retries": retries,
        "retry_sleep_functions": {"http": lambda n: 2 ** n},
        "ignoreerrors": True,
        "no_overwrites": True,
        "continuedl": True,

        # Progress
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [pp_hook],

        # Output
        "quiet": False,
        "no_warnings": False,

        # Load full playlist
        "noplaylist": False,
        "extract_flat": False,

        # YouTube JS challenge solver: allow remote components
        # YouTube sends a JS puzzle ("n-parameter challenge") that must be
        # solved, otherwise downloads are throttled to ~50KB/s or formats
        # are missing. yt-dlp needs a solver script from GitHub for this.
        "remote_components": ["ejs:github"],
    }

    return opts


def progress_hook(d: dict) -> None:
    """Display download progress."""
    if d["status"] == "downloading":
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        downloaded = d.get("downloaded_bytes", 0)
        speed = d.get("speed")
        eta = d.get("eta")

        if total > 0:
            pct = downloaded / total * 100
            bar_len = 30
            filled = int(bar_len * downloaded / total)
            bar = "█" * filled + "░" * (bar_len - filled)

            speed_str = f"{speed / 1024 / 1024:.1f} MB/s" if speed else "? MB/s"
            eta_str = f"{eta}s" if eta else "?"

            print(f"\r  [{bar}] {pct:5.1f}%  {speed_str}  ETA {eta_str}  ", end="", flush=True)

    elif d["status"] == "finished":
        print("\r  [OK] Download complete - processing...                    ")


def pp_hook(d: dict) -> None:
    """Hook for postprocessor status.

    Called after EVERY postprocessor. We only show the message after the
    last step (EmbedThumbnail) to avoid printing "Done" 4 times.
    """
    if d["status"] == "finished":
        pp_name = d.get("postprocessor", "")
        # Only print after the last postprocessor (EmbedThumbnail)
        if pp_name == "EmbedThumbnail":
            filepath = d.get("info_dict", {}).get("filepath", "")
            if filepath:
                name = Path(filepath).name
                print(f"  [OK] Done: {name}")


def clean_url(url: str) -> str:
    """Remove shell-escaping artifacts from the URL.

    Zsh escapes e.g. ? → \\?, & → \\&, = → \\= when pasting a URL
    without quotes. These backslashes end up literally in the URL
    and yt-dlp receives a broken URL.
    """
    # Remove backslashes before any character (zsh escapes ?, &, = etc.)
    cleaned = re.sub(r"\\(.)", r"\1", url)
    # Remove tracking parameter (&si=...) (optional, cleaner)
    cleaned = re.sub(r"[&?]si=[^&]*", "", cleaned)
    # If ? was lost, replace first & with ?
    if "?" not in cleaned and "&" in cleaned:
        cleaned = cleaned.replace("&", "?", 1)
    return cleaned.strip()


# ---------------------------------------------------------------------------
# HD Cover: video frame instead of YouTube thumbnail
# ---------------------------------------------------------------------------

def _find_video_stream_url(info: dict) -> tuple[str | None, dict]:
    """Find the best video stream URL from available formats.

    Prefers video-only streams (less data to download).
    Chooses max 1080p – sufficient for cover art, saves bandwidth.

    Returns:
        (stream_url, http_headers) or (None, {}) if no video available.
    """
    formats = info.get("formats", [])
    if not formats:
        return None, {}

    # Prefer video-only streams (less data to download)
    video_only = [
        f for f in formats
        if f.get("vcodec", "none") != "none"
        and f.get("acodec") in ("none", None)
        and f.get("url")
    ]
    candidates = video_only or [
        f for f in formats
        if f.get("vcodec", "none") != "none" and f.get("url")
    ]

    if not candidates:
        return None, {}

    # Pick highest resolution <= 1080p (no cover needs more than that)
    candidates.sort(key=lambda f: f.get("height", 0))
    chosen = next(
        (f for f in reversed(candidates) if 0 < f.get("height", 0) <= 1080),
        candidates[0],  # Smallest as fallback
    )

    return chosen["url"], chosen.get("http_headers", info.get("http_headers", {}))


def _extract_video_frame(
    video_url: str,
    midpoint: int,
    output_jpg: Path,
    http_headers: dict | None = None,
) -> bool:
    """Extract a single frame from a video stream via ffmpeg.

    Uses -ss BEFORE -i (input seeking) for fast seeking without
    downloading the entire stream. One frame = minimal download.
    """
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning"]

    if http_headers:
        header_str = "".join(f"{k}: {v}\r\n" for k, v in http_headers.items())
        cmd.extend(["-headers", header_str])

    cmd.extend([
        "-ss", str(midpoint),
        "-i", video_url,
        "-vframes", "1",
        "-q:v", "2",   # High JPEG quality (2 = very good, 1-31 scale)
        "-y",
        str(output_jpg),
    ])

    try:
        result = subprocess.run(cmd, capture_output=True, timeout=60)
        return (
            result.returncode == 0
            and output_jpg.exists()
            and output_jpg.stat().st_size > 1000  # Min 1 KB (not an empty image)
        )
    except subprocess.TimeoutExpired:
        return False
    except Exception:
        return False


def _replace_cover_art(audio_path: Path, image_path: Path) -> bool:
    """Replace the cover art in an audio file with a new image.

    Supports Opus, MP3, FLAC and OGG.
    Audio data is NOT modified – only the picture tag is replaced.
    """
    try:
        ext = audio_path.suffix.lower()

        with open(image_path, "rb") as f:
            image_data = f.read()

        if ext in (".opus", ".ogg"):
            from mutagen.oggopus import OggOpus
            from mutagen.flac import Picture

            audio = OggOpus(str(audio_path))
            pic = Picture()
            pic.type = 3  # Cover (front)
            pic.mime = "image/jpeg"
            pic.desc = "Cover"
            pic.data = image_data
            # Opus/OGG: base64-encoded FLAC picture block
            encoded = base64.b64encode(pic.write()).decode("ascii")
            audio["metadata_block_picture"] = [encoded]
            audio.save()

        elif ext == ".mp3":
            from mutagen.mp3 import MP3
            from mutagen.id3 import APIC

            audio = MP3(str(audio_path))
            if audio.tags is None:
                audio.add_tags()
            audio.tags.delall("APIC")
            audio.tags.add(APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,
                desc="Cover",
                data=image_data,
            ))
            audio.save()

        elif ext == ".flac":
            from mutagen.flac import FLAC, Picture

            audio = FLAC(str(audio_path))
            pic = Picture()
            pic.type = 3
            pic.mime = "image/jpeg"
            pic.desc = "Cover"
            pic.data = image_data
            audio.clear_pictures()
            audio.add_picture(pic)
            audio.save()

        else:
            return False

        return True

    except Exception as e:
        print(f"  [WARN] Cover replacement failed: {e}")
        return False


def _apply_video_frame_cover(video_url: str, output_dir: Path, video_id: str) -> None:
    """Extract an HD frame from the middle of the video and embed it as cover art.

    Flow:
      1. Fetch video info (duration, formats) via yt-dlp
      2. Extract mid-point frame via ffmpeg (single image, minimal download)
      3. Replace cover in audio file via mutagen

    If anything fails, the YouTube thumbnail is kept as fallback.
    """
    # Find audio file by video ID
    audio_file = None
    for f in output_dir.iterdir():
        if f.is_file() and f"[{video_id}]" in f.name and not f.name.startswith("."):
            audio_file = f
            break

    if not audio_file:
        print("  [WARN] Audio file not found - keeping YouTube thumbnail")
        return

    # Ensure we have a full URL
    if not video_url.startswith("http"):
        video_url = f"https://www.youtube.com/watch?v={video_id}"

    # Fetch video info (duration + stream URLs)
    try:
        print("  [COVER] Fetching video info for HD cover...")
        info_opts = {
            "quiet": True,
            "no_warnings": True,
            "remote_components": ["ejs:github"],
        }
        with yt_dlp.YoutubeDL(info_opts) as ydl:
            info = ydl.extract_info(video_url, download=False)
    except Exception as e:
        err = str(e).split("\n")[0][:120]
        print(f"  [WARN] Video info error: {err} - keeping YouTube thumbnail")
        return

    if not info:
        print("  [WARN] No video info available - keeping YouTube thumbnail")
        return

    duration = info.get("duration", 0)
    if not duration or duration <= 0:
        print("  [WARN] No video duration available - keeping YouTube thumbnail")
        return

    video_stream_url, http_headers = _find_video_stream_url(info)
    if not video_stream_url:
        print("  [WARN] No video stream found - keeping YouTube thumbnail")
        return

    midpoint = duration // 2
    frame_path = output_dir / f".tmp_cover_{video_id}.jpg"

    try:
        print(f"  [COVER] Extracting frame at {midpoint}s (middle of video)...")

        if _extract_video_frame(video_stream_url, midpoint, frame_path, http_headers):
            size_kb = frame_path.stat().st_size // 1024
            if _replace_cover_art(audio_file, frame_path):
                print(f"  [COVER] HD cover embedded ({size_kb} KB)")
            else:
                print("  [WARN] Cover embedding failed - keeping YouTube thumbnail")
        else:
            print("  [WARN] Frame extraction failed - keeping YouTube thumbnail")
    finally:
        frame_path.unlink(missing_ok=True)


# Titles that YouTube uses for deleted/private videos in playlist listings
UNAVAILABLE_TITLES = (
    "[deleted video]",
    "[private video]",
    "[unavailable video]",
)


@dataclass
class DownloadResult:
    """Result of a playlist download."""
    total: int = 0
    downloaded: int = 0
    skipped: int = 0
    unavailable: list[tuple[str, str]] = field(default_factory=list)  # (title, url)
    failed: list[tuple[str, str, str]] = field(default_factory=list)  # (title, url, error)
    playlist_title: str = "download"


def download_single_video(
    url: str,
    opts: dict,
    title: str,
    index: int,
    total: int,
    max_retries: int,
    output_dir: Path | None = None,
    video_id: str = "",
    use_video_cover: bool = True,
) -> tuple[bool, str]:
    """Try to download a single video with aggressive retries.

    Returns:
        (success, error_message)
    """
    last_error = ""

    # Inject zero-padded playlist index into filename
    # e.g. for 741 videos: "001", "002", ..., "741"
    index_width = len(str(total))
    padded_index = str(index).zfill(index_width)

    # Create a copy of opts with adjusted outtmpl for the index
    video_opts = dict(opts)
    video_opts["outtmpl"] = opts["outtmpl"].replace("%(playlist_index)s", padded_index)

    for attempt in range(1, max_retries + 1):
        try:
            if attempt > 1:
                wait = min(RETRY_WAIT_BASE * (2 ** (attempt - 2)), MAX_RETRY_WAIT)
                print(f"  [WAIT] Retry {attempt}/{max_retries} in {wait}s...")
                time.sleep(wait)

            # Fresh YoutubeDL instance per attempt (clean state)
            with yt_dlp.YoutubeDL(video_opts) as ydl:
                ydl.download([url])

            # If we get here, it worked
            # Extract HD cover from video (replaces low-res YouTube thumbnail)
            if use_video_cover and output_dir and video_id:
                _apply_video_frame_cover(url, output_dir, video_id)

            return True, ""

        except Exception as e:
            last_error = str(e)
            if attempt < max_retries:
                print(f"  [WARN] Attempt {attempt}/{max_retries} failed: {_short_error(last_error)}")
                continue

    # All attempts exhausted
    return False, last_error


def _short_error(error: str) -> str:
    """Truncate an error message to a single line."""
    # First line only, max 120 characters
    first_line = error.split("\n")[0].strip()
    if len(first_line) > 120:
        return first_line[:117] + "..."
    return first_line


def _sanitize_filename(name: str) -> str:
    """Remove characters that are problematic in filenames."""
    # Replace problematic characters with underscore
    cleaned = re.sub(r'[<>:"/\\|?*]', '_', name)
    # Collapse multiple underscores/spaces
    cleaned = re.sub(r'[_\s]+', '_', cleaned).strip('_')
    return cleaned or 'download'


def create_zip(output_dir: Path, zip_name: str | None = None, playlist_title: str = "download") -> Path | None:
    """Create a 7zip archive of all files in the output directory.

    Uses py7zr (pure Python) with COPY filter (store without compression,
    since audio files are already compressed).

    Includes audio files and the archive file. The zip is placed
    in the same output directory.

    Args:
        output_dir: Directory containing the downloaded files.
        zip_name: Custom zip filename (without extension). If None,
                  uses playlist title + timestamp.
        playlist_title: Playlist title for the default filename.

    Returns:
        Path to the created zip, or None on failure.
    """
    if py7zr is None:
        print("  [WARN] py7zr not installed - skipping zip creation")
        print("         Install: pip install py7zr")
        return None

    # Collect files to archive (audio + archive file, skip existing zips and temp files)
    files = sorted(
        f for f in output_dir.iterdir()
        if f.is_file() and f.suffix != '.7z' and not f.name.startswith('.tmp_')
    )

    if not files:
        print("  [WARN] No files to archive")
        return None

    # Build filename: "Playlist Title_2026-04-02_1430.7z"
    if zip_name:
        safe_name = _sanitize_filename(zip_name)
    else:
        timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
        safe_name = f"{_sanitize_filename(playlist_title)}_{timestamp}"

    zip_path = output_dir / f"{safe_name}.7z"

    print(f"  [ZIP] Creating archive: {zip_path.name}")
    print(f"  [ZIP] {len(files)} files...")

    try:
        filters = [{"id": py7zr.FILTER_COPY}]
        with py7zr.SevenZipFile(str(zip_path), mode='w', filters=filters) as archive:
            for f in files:
                archive.write(f, f.name)

        size_mb = zip_path.stat().st_size / (1024 * 1024)
        print(f"  [ZIP] Done: {zip_path.name} ({size_mb:.1f} MB)")
        return zip_path
    except Exception as e:
        print(f"  [WARN] 7z archive error: {e}")
        return None


def download_playlist(url: str, output_dir: Path, fmt: str, retries: int = MAX_RETRIES, cookies_from_browser: str | None = None, use_video_cover: bool = True, zip_name: str | None = None, create_archive: bool = False) -> None:
    """Main function: download a playlist.

    Downloads each video individually with aggressive retries.
    Shows a summary of all failed videos at the end.
    """

    # Clean URL (remove shell escaping)
    original_url = url
    url = clean_url(url)
    if url != original_url:
        print(f"  [INFO] URL cleaned: {url}")

    output_dir.mkdir(parents=True, exist_ok=True)
    archive_path = output_dir / ARCHIVE_FILENAME

    print("=" * 60)
    print("YouTube Playlist Downloader")
    print("=" * 60)
    print(f"  Output:      {output_dir}")
    print(f"  Format:      {FORMAT_PRESETS.get(fmt, FORMAT_PRESETS['best'])['desc']}")
    print(f"  Archive:     {archive_path}")
    print(f"  URL:         {url}")
    print(f"  Max retries: {retries} per video")
    print(f"  Cover:       {'HD frame from video' if use_video_cover else 'YouTube thumbnail'}")
    print()

    if archive_path.exists():
        with open(archive_path) as f:
            count = sum(1 for line in f if line.strip())
        print(f"  [INFO] {count} videos already downloaded - will be skipped")
    else:
        print("  [INFO] First run - downloading everything")

    print()

    opts = build_yt_dlp_opts(output_dir, archive_path, fmt, retries=retries)

    if cookies_from_browser:
        opts["cookiesfrombrowser"] = (cookies_from_browser,)
        print(f"  [INFO] Using cookies from {cookies_from_browser}")
        print()

    result = DownloadResult()

    try:
        # --- Step 1: Load playlist info ---
        print("  [INFO] Analyzing playlist...")
        info_opts = dict(opts)
        # No archive during analysis – we want to see ALL entries
        # (including already downloaded ones) so numbering stays correct
        info_opts.pop("download_archive", None)
        info_opts["extract_flat"] = "in_playlist"  # Faster than full extraction, preserves order
        info_opts["lazy_playlist"] = False  # Force yt-dlp to fetch ALL pages (YouTube paginates at 100)

        with yt_dlp.YoutubeDL(info_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        if info is None:
            print("ERROR: Could not load playlist. Check the URL.")
            sys.exit(1)

        playlist_title = info.get("title", "Unknown Playlist")
        entries = list(info.get("entries", []))

        if not entries:
            # Single video
            entries = [info]

        result.total = len(entries)
        result.playlist_title = playlist_title
        print(f"  Playlist: {playlist_title}")
        print(f"  Total videos: {result.total}")
        print()
        print("-" * 60)

        # --- Step 2: Download videos individually ---
        # Load archive once (yt-dlp also updates it, but we only need a snapshot
        # for skip-detection; yt-dlp's own archive check handles race conditions)
        archived_ids: set[str] = set()
        if archive_path.exists():
            archived_ids = set(archive_path.read_text().splitlines())

        for i, entry in enumerate(entries, 1):
            # Deleted videos can show up as None entries
            if entry is None:
                result.unavailable.append(("[Deleted video]", "unknown"))
                print(f"  [GONE] [{i}/{result.total}] [Deleted video]")
                continue

            video_id = entry.get("id") or entry.get("url", "")
            video_title = entry.get("title") or video_id
            video_url = entry.get("url") or entry.get("webpage_url") or f"https://www.youtube.com/watch?v={video_id}"

            # Detect deleted/private videos by their placeholder title
            if video_title.lower().strip() in UNAVAILABLE_TITLES:
                result.unavailable.append((video_title, video_url))
                print(f"  [GONE] [{i}/{result.total}] {video_title}")
                continue

            # Check if already in archive
            if f"youtube {video_id}" in archived_ids:
                result.skipped += 1
                print(f"  [SKIP] [{i}/{result.total}] {video_title} - already downloaded")
                continue

            print(f"\n  [{i}/{result.total}] {video_title}")

            success, error = download_single_video(
                url=video_url,
                opts=opts,
                title=video_title,
                index=i,
                total=result.total,
                max_retries=retries,
                output_dir=output_dir,
                video_id=video_id,
                use_video_cover=use_video_cover,
            )

            if success:
                result.downloaded += 1
            else:
                result.failed.append((video_title, video_url, error))
                print(f"  [FAIL] FAILED after {retries} attempts: {video_title}")

    except KeyboardInterrupt:
        print("\n\n[STOP] Cancelled. Already downloaded files are kept.")
        print("    Next run will resume where it left off.")
        _print_summary(result)
        sys.exit(0)

    _print_summary(result)

    # Create 7z archive (default: always, skip only with --no-zip)
    if create_archive:
        existing_zips = list(output_dir.glob("*.7z"))
        if result.downloaded > 0 or not existing_zips:
            print()
            create_zip(output_dir, zip_name=zip_name, playlist_title=result.playlist_title)
        else:
            print(f"\n  [ZIP] Archive already exists: {existing_zips[0].name} (no new downloads)")


def _print_summary(result: DownloadResult) -> None:
    """Print the summary at the end."""
    print()
    print("=" * 60)
    print("SUMMARY")
    print("=" * 60)
    print(f"  Total:       {result.total}")
    print(f"  Downloaded:  {result.downloaded}")
    print(f"  Skipped:     {result.skipped} (already downloaded)")
    print(f"  Unavailable: {len(result.unavailable)} (deleted/private on YouTube)")
    print(f"  Failed:      {len(result.failed)}")

    if result.unavailable:
        print()
        print("-" * 60)
        print("UNAVAILABLE VIDEOS (deleted/private on YouTube):")
        print("-" * 60)
        for i, (title, video_url) in enumerate(result.unavailable, 1):
            print(f"  {i}. {title}  ({video_url})")

    if result.failed:
        print()
        print("-" * 60)
        print("FAILED VIDEOS:")
        print("-" * 60)
        for i, (title, video_url, error) in enumerate(result.failed, 1):
            print(f"\n  {i}. {title}")
            print(f"     URL:   {video_url}")
            print(f"     Error: {_short_error(error)}")
        print()
        print("-" * 60)
        print("  Tip: Run the script again - already downloaded files will be skipped.")
        print("       Or use --retries 20 for even more aggressive retries.")

    if not result.failed and not result.unavailable:
        print()
        print("All done!")

    print("=" * 60)


def main():
    parser = argparse.ArgumentParser(
        description="Archive playlist audio with best quality + HD covers.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s "https://www.youtube.com/playlist?list=PLxxxxxx"
  %(prog)s --format mp3 "https://www.youtube.com/playlist?list=PLxxxxxx"
  %(prog)s --output ~/Music/MyPlaylist "https://www.youtube.com/playlist?list=PLxxxxxx"
  %(prog)s --format opus --output ./downloads "https://www.youtube.com/playlist?list=PLxxxxxx"

Formats (quality ↓):
  opus  → Opus – 0 loss (remux), thumbnails & metadata, universally compatible [default]
  best  → Keep original (Opus or AAC depending on source)
  mp3   → MP3 320 kbps – max compatibility, but lossy→lossy loss
  flac  → FLAC (source is lossy → only larger, not better!)
  wav   → WAV (huge, NO cover art possible!)
        """,
    )

    parser.add_argument(
        "url",
        help="YouTube playlist or video URL",
    )
    parser.add_argument(
        "-f", "--format",
        choices=list(FORMAT_PRESETS.keys()),
        default=DEFAULT_FORMAT,
        help=f"Output format (default: {DEFAULT_FORMAT})",
    )
    parser.add_argument(
        "-o", "--output",
        type=Path,
        default=Path("./downloads"),
        help="Output directory (default: ./downloads)",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=MAX_RETRIES,
        help=f"Number of retry attempts on errors (default: {MAX_RETRIES})",
    )
    parser.add_argument(
        "--cookies-from-browser",
        choices=["firefox", "chrome", "chromium", "edge", "opera", "brave", "vivaldi", "safari"],
        default=None,
        help="Read cookies from browser (needed for age-restricted videos)",
    )
    parser.add_argument(
        "--no-video-cover",
        action="store_true",
        default=False,
        help="Use YouTube thumbnail as cover instead of HD frame from the video",
    )
    parser.add_argument(
        "--no-zip",
        action="store_true",
        default=False,
        help="Do NOT create a 7z archive after completion (default: zip is created)",
    )
    parser.add_argument(
        "--zip-name",
        type=str,
        default=None,
        help="Custom name for the zip file (without extension). Default: playlist title + timestamp",
    )

    args = parser.parse_args()

    # Checks
    if not check_ffmpeg():
        print("ERROR: ffmpeg is not installed or not in PATH!")
        print("       Install:")
        print("      Ubuntu/Debian:  sudo apt install ffmpeg")
        print("      Arch:           sudo pacman -S ffmpeg")
        print("      macOS:          brew install ffmpeg")
        sys.exit(1)

    fmt = args.format

    # Show format-specific warnings (if any)
    for line in FORMAT_WARNINGS.get(fmt, []):
        print(line)
    if fmt in FORMAT_WARNINGS:
        print()

    # Zip is default. --no-zip disables it. --zip-name implies zip even with --no-zip.
    do_zip = (not args.no_zip) or (args.zip_name is not None)

    download_playlist(
        url=args.url,
        output_dir=args.output.resolve(),
        fmt=fmt,
        retries=args.retries,
        cookies_from_browser=args.cookies_from_browser,
        use_video_cover=not args.no_video_cover,
        zip_name=args.zip_name,
        create_archive=do_zip,
    )


if __name__ == "__main__":
    main()
