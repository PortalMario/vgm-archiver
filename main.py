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
  python main.py "https://www.youtube.com/playlist?list=PLxxxxxx"
  python main.py --format opus "https://www.youtube.com/playlist?list=PLxxxxxx"
  python main.py --output ~/Music/Playlist "https://www.youtube.com/playlist?list=PLxxxxxx"
"""

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from pathlib import Path

try:
    import jsonschema
except ImportError:
    print("[FAIL] jsonschema is not installed (required for manifest validation).")
    print("       pip install jsonschema")
    sys.exit(1)

try:
    import yt_dlp
    from yt_dlp.update import Updater
except ImportError:
    print("[FAIL] yt-dlp is not installed. Please install:")
    print("       pip install yt-dlp")
    sys.exit(1)

try:
    import mutagen  # noqa: F401 – required by yt-dlp for thumbnail embedding
except ImportError:
    print("[FAIL] mutagen is not installed (required for thumbnail embedding).")
    print("       pip install mutagen")
    sys.exit(1)

try:
    import py7zr
except ImportError:
    print("[FAIL] py7zr is not installed (required for 7z archives).")
    print("       pip install py7zr")
    sys.exit(1)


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
    "opus": {"codec": "opus", "desc": "Opus - remux when available, otherwise one direct conversion"},
    "best": {"codec": "best", "desc": "Keep original (Opus/AAC depending on source)"},
    "mp3":  {"codec": "mp3",  "desc": "MP3 320 kbps \u2013 max compatibility, but lossy\u2192lossy loss"},
    "flac": {"codec": "flac", "desc": "FLAC \u2013 source is lossy \u2192 larger but not better!"},
    "wav":  {"codec": "wav",  "desc": "WAV \u2013 huge, NO cover art possible!"},
}

DEFAULT_FORMAT = "opus"
ARCHIVE_FILENAME = ".downloaded_archive.txt"
MANIFEST_FILENAME = ".playlist_manifest.json"
MANIFEST_SCHEMA_VERSION = 1
RUNTIME_TEMP_DIRECTORY = ".tmp_runtime"
MAX_RETRIES = 10          # Per video: number of retry attempts
RETRY_WAIT_BASE = 5       # Seconds between retries (doubles each time)
MAX_RETRY_WAIT = 120      # Maximum wait time between retries

# Format-specific warnings shown before download starts
FORMAT_WARNINGS: dict[str, list[str]] = {
    "wav": [
        "[WARN] WAV does not support embedded cover art.",
        "       Files will be huge (~50 MB/song), and the YouTube source is already lossy.",
        "       Recommendation: --format opus (default) for smaller files and cover art.",
    ],
    "flac": [
        "[WARN] YouTube delivers lossy audio. Converting to FLAC only makes files larger.",
        "       Recommendation: --format opus (default).",
    ],
    "mp3": [
        "[INFO] MP3 offers broad device compatibility but requires one lossy conversion.",
    ],
}

MEDIA_EXTENSIONS = {".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".webm"}
# Legacy names may include a video ID; keep them valid without renaming existing media.
FILENAME_PATTERN = re.compile(r"^(?P<number>\d+) - .+(?: \[[^\[\]]+\])?\.[^.]+$")
MANIFEST_SCHEMA_PATH = Path(__file__).with_name("playlist_manifest.schema.json")


class _QuietYtDlpLogger:
    """Keep yt-dlp output out of optional update and cover lookups."""

    def debug(self, _message: str) -> None:
        """Discard yt-dlp's routine and debug messages."""

    def warning(self, message: str) -> None:
        """Discard warnings from an optional lookup."""

    def error(self, message: str) -> None:
        """Discard errors from an optional lookup."""


class _DownloadLogger(_QuietYtDlpLogger):
    """Show yt-dlp warnings once and leave download errors to the retry loop."""

    def __init__(self) -> None:
        self.last_error = ""
        self._warnings: set[str] = set()
        self._progress_width = 0

    def warning(self, message: str) -> None:
        """Print each distinct warning once per run."""
        message = " ".join(message.split())
        if message and message not in self._warnings:
            self._warnings.add(message)
            self.clear_progress()
            print(f"  [WARN] {message}", flush=True)

    def error(self, message: str) -> None:
        """Keep error details for yt-dlp calls that return a failure status."""
        self.last_error = message

    def clear_progress(self) -> None:
        """Clear the status line so the next log message starts on a clean line."""
        if self._progress_width:
            print(f"\r{' ' * self._progress_width}\r", end="", flush=True)
            self._progress_width = 0

    def progress(self, status: dict) -> None:
        """Update a single status line on an interactive terminal."""
        if status["status"] == "finished":
            self.clear_progress()
        if status["status"] != "downloading" or not sys.stdout.isatty():
            return

        downloaded = status.get("downloaded_bytes") or 0
        total = status.get("total_bytes") or status.get("total_bytes_estimate")
        amount = f"{min(100, downloaded / total * 100):5.1f}%" if total else f"{downloaded / 1024**2:.1f} MiB"
        speed = status.get("speed")
        eta = status.get("eta")
        message = f"  [INFO] Transferring: {amount}"
        if speed:
            message += f"  {speed / 1024**2:.1f} MiB/s"
        if eta is not None:
            message += f"  ETA {eta}s"
        message = message[:shutil.get_terminal_size().columns - 1]
        print(f"\r{message:<{self._progress_width}}", end="", flush=True)
        self._progress_width = len(message)


def _available_yt_dlp_update() -> str | None:
    """Return the available yt-dlp version, if one is newer than the installed version."""
    with yt_dlp.YoutubeDL({"logger": _QuietYtDlpLogger(), "socket_timeout": 10}) as ydl:
        update_info = Updater(ydl).query_update()
    if update_info is None:
        return None
    return update_info.version or update_info.tag


def _confirm_yt_dlp_update() -> bool:
    """Ask whether the download may continue when a newer yt-dlp version is available."""
    try:
        available_version = _available_yt_dlp_update()
    except Exception as error:
        detail = str(error).strip() or type(error).__name__
        print(f"[WARN] Could not check for yt-dlp updates: {detail}. Continuing.")
        return True

    if available_version is None:
        return True

    print(f"[WARN] A newer yt-dlp version is available: {available_version}")
    if not sys.stdin.isatty():
        print("[INFO] Continuing without interactive confirmation.")
        return True

    try:
        answer = input("  Continue with the installed yt-dlp version? [y/N]: ").strip().casefold()
    except (EOFError, KeyboardInterrupt):
        print("\n[STOP] Download cancelled; the yt-dlp update was not acknowledged.")
        return False

    if answer in {"y", "yes"}:
        return True

    print("[STOP] Download cancelled; the yt-dlp update was not acknowledged.")
    return False


def _read_archived_ids(archive_path: Path) -> set[str]:
    """Read YouTube video IDs from yt-dlp's archive file."""
    if not archive_path.exists():
        return set()
    try:
        return {
            line.removeprefix("youtube ")
            for line in archive_path.read_text(encoding="utf-8").splitlines()
            if line.startswith("youtube ")
        }
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"Cannot read yt-dlp archive {archive_path.name}: {error}") from error


def _runtime_temp_dir(output_dir: Path) -> Path:
    """Return the target-local directory for transient runtime files."""
    path = output_dir / RUNTIME_TEMP_DIRECTORY
    path.mkdir(exist_ok=True)
    return path


def _remove_runtime_temp_dir(output_dir: Path) -> int:
    """Remove the target-local directory used for transient runtime files."""
    runtime_dir = output_dir / RUNTIME_TEMP_DIRECTORY
    if not runtime_dir.exists():
        return 0
    if runtime_dir.is_dir():
        shutil.rmtree(runtime_dir)
    else:
        runtime_dir.unlink()
    return 1


def _cleanup_interrupted_files(output_dir: Path) -> int:
    """Remove only the runtime directory left by an interrupted earlier run."""
    return _remove_runtime_temp_dir(output_dir)


def _configure_runtime_temp_dir(output_dir: Path, create_runtime_dir: bool = True) -> None:
    """Keep project and dependency temporary files inside the output directory."""
    runtime_dir = output_dir / RUNTIME_TEMP_DIRECTORY
    if create_runtime_dir:
        runtime_dir.mkdir(exist_ok=True)
    temporary_path = runtime_dir if runtime_dir.exists() else output_dir
    temporary_path_str = str(temporary_path)
    for variable in ("TMPDIR", "TMP", "TEMP", "XDG_CACHE_HOME"):
        os.environ[variable] = temporary_path_str
    os.environ["DENO_DIR"] = str(runtime_dir / "deno")


def _media_files(output_dir: Path) -> list[Path]:
    """Return managed audio files from an output directory."""
    return sorted(
        path for path in output_dir.iterdir()
        if path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS
    )


def _parse_media_filename(path: Path) -> int | None:
    """Extract the stable local number from a managed filename."""
    match = FILENAME_PATTERN.match(path.name)
    if not match:
        return None
    return int(match["number"])


def _manifest_validation_error(error: jsonschema.ValidationError) -> str:
    """Format a schema error for a collection-integrity message."""
    location = error.json_path if error.json_path != "$" else "manifest root"
    return f"Invalid manifest at {location}: {error.message}"


@cache
def _manifest_validator() -> jsonschema.Draft202012Validator:
    """Load and cache the manifest validator for the current process."""
    try:
        schema = json.loads(MANIFEST_SCHEMA_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Cannot read manifest schema: {error}") from error
    return jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())


def _validate_manifest_schema(manifest: dict) -> None:
    """Validate manifest data against the versioned on-disk JSON schema."""
    errors = sorted(_manifest_validator().iter_errors(manifest), key=lambda error: error.json_path)
    if errors:
        raise ValueError(_manifest_validation_error(errors[0]))


def _write_manifest(manifest_path: Path, manifest: dict) -> None:
    """Atomically replace the local playlist manifest."""
    _validate_manifest_schema(manifest)
    temporary_path = _runtime_temp_dir(manifest_path.parent) / f"{manifest_path.name}.tmp"
    data = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    with open(temporary_path, "w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary_path, manifest_path)


def _load_manifest(manifest_path: Path, playlist_id: str) -> dict:
    """Load and validate a manifest belonging to the requested playlist."""
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Cannot read manifest {manifest_path.name}: {error}") from error

    _validate_manifest_schema(manifest)
    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise ValueError("Unsupported manifest schema version")
    if manifest.get("playlist_id") != playlist_id:
        raise ValueError(
            "Output directory belongs to a different playlist "
            f"({manifest.get('playlist_id')!r}, requested {playlist_id!r})"
        )
    if not isinstance(manifest.get("videos"), dict):
        raise ValueError("Manifest has no valid videos mapping")
    if not isinstance(manifest.get("number_width"), int) or manifest["number_width"] < 1:
        raise ValueError("Manifest has no valid number width")
    return manifest


def _validate_manifest_files(manifest: dict, output_dir: Path) -> None:
    """Ensure the manifest and managed media files have a one-to-one mapping."""
    numbers: set[int] = set()
    expected_filenames: set[str] = set()

    for video_id, record in manifest["videos"].items():
        if not isinstance(record, dict):
            raise ValueError(f"Invalid manifest record for {video_id}")
        number = record.get("local_number")
        filename = record.get("filename")
        if not isinstance(number, int) or number < 1 or not isinstance(filename, str):
            raise ValueError(f"Invalid manifest record for {video_id}")
        if number in numbers:
            raise ValueError(f"Duplicate local number {number} in manifest")
        if Path(filename).name != filename:
            raise ValueError(f"Unsafe manifest filename for {video_id}")
        parsed = _parse_media_filename(Path(filename))
        if parsed != number:
            raise ValueError(f"Manifest filename does not match local number for {video_id}")
        if not (output_dir / filename).is_file():
            raise ValueError(f"Manifest file is missing for {video_id}: {filename}")
        numbers.add(number)
        expected_filenames.add(filename)

    actual_filenames: set[str] = set()
    for path in _media_files(output_dir):
        parsed = _parse_media_filename(path)
        if parsed is None:
            raise ValueError(f"Unmanaged media filename: {path.name}")
        actual_filenames.add(path.name)

    unexpected = actual_filenames - expected_filenames
    if unexpected:
        raise ValueError(f"Media file missing from manifest: {sorted(unexpected)[0]}")


def _validate_collection_state(manifest: dict, output_dir: Path, archived_ids: set[str]) -> None:
    """Ensure media, manifest records, and yt-dlp archive entries agree."""
    _validate_manifest_files(manifest, output_dir)
    manifest_ids = set(manifest["videos"])
    missing_archive_ids = manifest_ids - archived_ids
    if missing_archive_ids:
        video_id = sorted(missing_archive_ids)[0]
        raise ValueError(f"Manifest video is missing from yt-dlp archive: {video_id}")
    missing_manifest_ids = archived_ids - manifest_ids
    if missing_manifest_ids:
        video_id = sorted(missing_manifest_ids)[0]
        raise ValueError(f"yt-dlp archive video is missing from manifest: {video_id}")


def _next_local_number(manifest: dict) -> int:
    """Return the next monotonically increasing local number."""
    numbers = [record["local_number"] for record in manifest["videos"].values()]
    return max(numbers, default=0) + 1


def check_ffmpeg() -> bool:
    """Check if ffmpeg is available in PATH."""
    return shutil.which("ffmpeg") is not None


def build_yt_dlp_opts(
    output_dir: Path,
    archive_path: Path,
    fmt: str,
) -> dict:
    """Build yt-dlp options dictionary.

    Conversion logic:
      - "best":  yt-dlp keeps the original codec with no conversion.
      - "opus":  Prefer an Opus source and remux it without re-encoding.
                 If unavailable, convert the best source directly to Opus once.
      - "mp3":   Exactly 1x conversion to MP3 320kbps.
      - "flac" and "wav": Exactly 1x direct conversion.
    """

    preset = FORMAT_PRESETS[fmt]
    codec = preset["codec"]

    # Filename template: "001 - Title.ext"
    # playlist_index is set manually since we download videos individually.
    outtmpl = str(output_dir / "%(playlist_index)s - %(title)s.%(ext)s")
    runtime_dir = output_dir / RUNTIME_TEMP_DIRECTORY

    # --- Postprocessors (order matters!) ---
    # 1. thumbnail webp->jpg, 2. extract audio, 3. metadata, 4. embed thumbnail
    extract_audio_pp: dict = {"key": "FFmpegExtractAudio", "preferredcodec": codec}
    if codec == "mp3":
        extract_audio_pp["preferredquality"] = "320"
    elif codec in {"flac", "wav"}:
        extract_audio_pp["preferredquality"] = "0"  # Highest quality for the codec

    postprocessors = [extract_audio_pp, {"key": "FFmpegMetadata"}]
    if codec != "wav":
        postprocessors = [
            {"key": "FFmpegThumbnailsConvertor", "format": "jpg"},
            *postprocessors,
            {"key": "EmbedThumbnail"},
        ]

    source_format = "bestaudio/best"
    if codec == "opus":
        # Prefer a native Opus stream. The fallback is converted directly once.
        source_format = "bestaudio[acodec=opus]/bestaudio/best"

    logger = _DownloadLogger()
    opts = {
        # Prefer audio-only streams; Opus defaults to the best available stream if absent.
        "format": source_format,

        # Format sorting: prioritize by audio quality
        # abr = audio bitrate (higher = better), asr = audio sample rate,
        # acodec = codec preference (Opus > Vorbis > AAC)
        "format_sort": ["abr", "asr", "acodec"],

        # Output
        "outtmpl": outtmpl,
        "paths": {"temp": str(runtime_dir)},
        "restrictfilenames": False,
        "windowsfilenames": True,

        # Archive – skip already downloaded videos
        "download_archive": str(archive_path),
        "cachedir": False,

        # Write a thumbnail only when the output container supports embedded art.
        "writethumbnail": codec != "wav",

        # Postprocessors
        "postprocessors": postprocessors,

        # Retry & robustness
        # download_single_video owns retries so total attempts equal --retries.
        "retries": 0,
        "fragment_retries": 0,
        "ignoreerrors": False,
        "no_overwrites": True,
        "continuedl": True,

        # Use one progress line and route messages through the archiver.
        "progress_hooks": [logger.progress],
        "noprogress": True,
        "logger": logger,
        "color": "no_color",
        # yt-dlp warns when its installed version is more than 90 days old.
        "warn_when_outdated": True,

        # Load full playlist
        "noplaylist": True,
        "extract_flat": False,

        # YouTube JS challenge solver: allow remote components
        # YouTube sends a JS puzzle ("n-parameter challenge") that must be
        # solved, otherwise downloads are throttled to ~50KB/s or formats
        # are missing. yt-dlp needs a solver script from GitHub for this.
        "remote_components": ["ejs:github"],
    }

    return opts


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
        result = subprocess.run(cmd, capture_output=True, check=False, timeout=60)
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
            from mutagen.oggvorbis import OggVorbis
            from mutagen.flac import Picture

            audio = OggOpus(str(audio_path)) if ext == ".opus" else OggVorbis(str(audio_path))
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

    except Exception:
        return False


def _apply_video_frame_cover(video_url: str, output_dir: Path, local_number: int, video_id: str) -> None:
    """Extract an HD frame from the middle of the video and embed it as cover art.

    Flow:
      1. Fetch video info (duration, formats) via yt-dlp
      2. Extract mid-point frame via ffmpeg (single image, minimal download)
      3. Replace cover in audio file via mutagen

    If anything fails, the YouTube thumbnail is kept as fallback.
    """
    # The manifest's stable local number identifies the media file without exposing the video ID.
    audio_file = _find_media_file_by_number(output_dir, local_number)

    if not audio_file:
        return

    # Ensure we have a full URL
    if not video_url.startswith("http"):
        video_url = f"https://www.youtube.com/watch?v={video_id}"

    # Fetch video info (duration + stream URLs)
    try:
        info_opts = {
            "quiet": True,
            "logger": _QuietYtDlpLogger(),
            "remote_components": ["ejs:github"],
        }
        with yt_dlp.YoutubeDL(info_opts) as ydl:
            info = ydl.extract_info(video_url, download=False)
    except Exception:
        return

    if not info:
        return

    duration = info.get("duration", 0)
    if not duration or duration <= 0:
        return

    video_stream_url, http_headers = _find_video_stream_url(info)
    if not video_stream_url:
        return

    midpoint = duration // 2
    frame_path = _runtime_temp_dir(output_dir) / f".tmp_cover_{video_id}.jpg"
    temporary_audio_path: Path | None = None

    try:
        if _extract_video_frame(video_stream_url, midpoint, frame_path, http_headers):
            size_kb = frame_path.stat().st_size // 1024
            fd, temporary_audio_name = tempfile.mkstemp(
                prefix=".tmp_cover_audio_",
                suffix=audio_file.suffix,
                dir=_runtime_temp_dir(output_dir),
            )
            os.close(fd)
            temporary_audio_path = Path(temporary_audio_name)
            shutil.copy2(audio_file, temporary_audio_path)
            if _replace_cover_art(temporary_audio_path, frame_path):
                os.replace(temporary_audio_path, audio_file)
                print(f"  [COVER] HD cover embedded ({size_kb} KB)")
    except Exception:
        return
    finally:
        frame_path.unlink(missing_ok=True)
        if temporary_audio_path:
            temporary_audio_path.unlink(missing_ok=True)


# Titles that YouTube uses for deleted/private videos in playlist listings
UNAVAILABLE_TITLES = (
    "[deleted video]",
    "[private video]",
    "[unavailable video]",
)
UNAVAILABLE_ERROR_MARKERS = (
    "video unavailable",
    "this video is no longer available",
    "this video has been removed",
    "private video",
)


def _is_unavailable_error(error: str) -> bool:
    """Return whether yt-dlp confirmed that a video is unavailable."""
    normalized_error = error.casefold()
    return any(marker in normalized_error for marker in UNAVAILABLE_ERROR_MARKERS)


@dataclass
class DownloadResult:
    """Result of a playlist download."""
    total: int = 0
    downloaded: int = 0
    skipped: int = 0
    planned: int = 0
    unavailable: list[tuple[str, str, str]] = field(default_factory=list)  # (title, url, reason if known)
    failed: list[tuple[str, str, str]] = field(default_factory=list)  # (title, url, error)
    playlist_title: str = "download"


def download_single_video(
    url: str,
    opts: dict,
    index: int,
    index_width: int,
    max_retries: int,
    output_dir: Path | None = None,
    video_id: str = "",
    use_video_cover: bool = True,
) -> tuple[bool, str, Path | None]:
    """Try to download a single video with aggressive retries.

    Returns:
        (success, error_message, output_path)
    """
    last_error = ""

    # The local number is stable and independent from the current playlist index.
    padded_index = str(index).zfill(index_width)

    # Create a copy of opts with adjusted outtmpl for the index
    video_opts = dict(opts)
    video_opts["outtmpl"] = opts["outtmpl"].replace("%(playlist_index)s", padded_index)

    logger = video_opts.get("logger")
    if not isinstance(logger, _DownloadLogger):
        logger = None
    for attempt in range(1, max_retries + 1):
        try:
            # Fresh YoutubeDL instance per attempt (clean state)
            if logger is not None:
                logger.last_error = ""
            try:
                with yt_dlp.YoutubeDL(video_opts) as ydl:
                    return_code = ydl.download([url])
            finally:
                if logger is not None:
                    logger.clear_progress()
            if return_code:
                detail = logger.last_error if logger is not None else ""
                raise RuntimeError(detail or f"yt-dlp exited with status {return_code}")

            output_path = _find_media_file_by_number(output_dir, index) if output_dir and video_id else None
            if output_dir and video_id and output_path is None:
                raise RuntimeError("yt-dlp completed without creating an audio file")

            # If we get here, it worked
            # Extract HD cover from video (replaces low-res YouTube thumbnail)
            if use_video_cover and output_dir and video_id:
                _apply_video_frame_cover(url, output_dir, index, video_id)

            return True, "", output_path

        except Exception as error:
            last_error = _error_text(str(error)) or type(error).__name__
            if _is_unavailable_error(last_error):
                return False, last_error, None
            if attempt < max_retries:
                wait = min(RETRY_WAIT_BASE * (2 ** (attempt - 1)), MAX_RETRY_WAIT)
                print(
                    f"  [WAIT] Attempt {attempt}/{max_retries} failed for {url}: "
                    f"{_short_error(last_error)} (retry in {wait}s)",
                    flush=True,
                )
                time.sleep(wait)

    # All attempts exhausted
    return False, last_error, None


def _error_text(error: str) -> str:
    """Keep all error details on one line without yt-dlp's redundant prefix."""
    return " ".join(error.split()).removeprefix("ERROR:").strip()


def _short_error(error: str) -> str:
    """Limit inline error previews; the summary prints the full detail."""
    return error[:157] + "..." if len(error) > 160 else error


def _sanitize_filename(name: str) -> str:
    """Remove characters that are problematic in filenames."""
    # Replace problematic characters with underscore
    cleaned = re.sub(r'[<>:"/\\|?*]', '_', name)
    # Collapse multiple underscores/spaces
    cleaned = re.sub(r'[_\s]+', '_', cleaned).strip('_')
    return cleaned or 'download'


def _find_media_file_by_number(output_dir: Path, local_number: int) -> Path | None:
    """Return the only managed media file matching a stable local number."""
    matches = [
        path for path in _media_files(output_dir)
        if _parse_media_filename(path) == local_number
    ]
    if len(matches) != 1:
        return None
    return matches[0]


def create_zip(output_dir: Path, zip_name: str | None = None, playlist_title: str = "download") -> Path | None:
    """Create a 7zip archive of all files in the output directory.

    Uses py7zr (pure Python) with COPY filter (store without compression,
    since audio files are already compressed).

    Includes audio files, the yt-dlp archive, and the local manifest. The zip is
    placed in the same output directory.

    Args:
        output_dir: Directory containing the downloaded files.
        zip_name: Custom zip filename (without extension). If None,
                  uses playlist title + timestamp.
        playlist_title: Playlist title for the default filename.

    Returns:
        Path to the created zip, or None on failure.
    """
    required_files = [output_dir / ARCHIVE_FILENAME, output_dir / MANIFEST_FILENAME]
    missing_files = [path.name for path in required_files if not path.is_file()]
    if missing_files:
        print(f"  [FAIL] Archive requires: {', '.join(missing_files)}")
        return None

    files = [*_media_files(output_dir), *required_files]

    if not files:
        print("  [FAIL] No files to archive")
        return None

    # Build filename: "Playlist Title_2026-04-02_1430.7z"
    if zip_name:
        safe_name = _sanitize_filename(zip_name)
    else:
        timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
        safe_name = f"{_sanitize_filename(playlist_title)}_{timestamp}"

    print(f"[ZIP] Creating 7z archive ({len(files)} files)", flush=True)

    temporary_archive_path: Path | None = None
    try:
        fd, temporary_archive_name = tempfile.mkstemp(
            prefix=".tmp_archive_",
            suffix=".7z",
            dir=_runtime_temp_dir(output_dir),
        )
        os.close(fd)
        temporary_archive_path = Path(temporary_archive_name)
        filters = [{"id": py7zr.FILTER_COPY}]
        with py7zr.SevenZipFile(str(temporary_archive_path), mode='w', filters=filters) as archive:
            for f in files:
                archive.write(f, f.name)

        suffix = 1
        while True:
            archive_name = f"{safe_name}.7z" if suffix == 1 else f"{safe_name}_{suffix}.7z"
            zip_path = output_dir / archive_name
            try:
                # Hard-link publication is atomic and never replaces an existing archive.
                os.link(temporary_archive_path, zip_path)
                temporary_archive_path.unlink()
                break
            except FileExistsError:
                if zip_name:
                    print(f"  [FAIL] Archive already exists - refusing to overwrite: {zip_path.name}")
                    return None
                suffix += 1
            except OSError as error:
                print(f"  [FAIL] Could not publish archive without overwriting: {error}")
                return None

        size_mb = zip_path.stat().st_size / (1024 * 1024)
        print(f"[ZIP] Created: {zip_path.name} ({size_mb:.1f} MB)")
        return zip_path
    except Exception as error:
        print(f"  [FAIL] 7z archive error: {error}")
        return None
    finally:
        if temporary_archive_path:
            temporary_archive_path.unlink(missing_ok=True)


def _entry_url(entry: dict, video_id: str) -> str | None:
    """Return a video URL if the entry has enough information."""
    for field_name in ("webpage_url", "url"):
        value = entry.get(field_name)
        if isinstance(value, str) and value.startswith(("https://", "http://")):
            return value
    if video_id:
        return f"https://www.youtube.com/watch?v={video_id}"
    return None


def download_playlist(
    url: str,
    output_dir: Path,
    fmt: str,
    retries: int = MAX_RETRIES,
    cookies_from_browser: str | None = None,
    use_video_cover: bool = True,
    zip_name: str | None = None,
    create_archive: bool = False,
    dry_run: bool = False,
) -> int:
    """Download a playlist with stable local numbering and return a process status."""
    url = clean_url(url)
    archive_path = output_dir / ARCHIVE_FILENAME
    manifest_path = output_dir / MANIFEST_FILENAME
    result = DownloadResult()
    run_error = ""

    try:
        print(f"[INFO] Analyzing playlist: {url}", flush=True)
        print(f"  Output: {output_dir}")
        print(f"  Format: {FORMAT_PRESETS[fmt]['desc']} | Attempts per video: {retries}")
        if dry_run:
            print("  [INFO] Dry run - previewing downloads without changing collection files")

        output_dir.mkdir(parents=True, exist_ok=True)
        if not dry_run and _cleanup_interrupted_files(output_dir):
            print("  [INFO] Cleared temporary files from an earlier run")
        _configure_runtime_temp_dir(output_dir, create_runtime_dir=not dry_run)

        opts = build_yt_dlp_opts(output_dir, archive_path, fmt)
        if cookies_from_browser:
            opts["cookiesfrombrowser"] = (cookies_from_browser,)
            print(f"  [INFO] Using cookies from {cookies_from_browser}")

        archived_ids = _read_archived_ids(archive_path)
        info_opts = dict(opts)
        info_opts.pop("download_archive", None)
        info_opts["noplaylist"] = False
        info_opts["extract_flat"] = "in_playlist"
        info_opts["lazy_playlist"] = False
        # Playlist analysis must never touch existing playlist thumbnail files.
        info_opts["writethumbnail"] = False
        info_opts["write_all_thumbnails"] = False
        info_opts["postprocessors"] = []
        with yt_dlp.YoutubeDL(info_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        if info is None:
            detail = _error_text(opts["logger"].last_error)
            raise ValueError(detail or f"Could not load playlist: {url}")

        playlist_title = str(info.get("title") or "Unknown Playlist")
        entries = list(info.get("entries", [])) or [info]
        result.total = len(entries)
        result.playlist_title = playlist_title
        playlist_id = str(info.get("id") or "")
        if not playlist_id:
            raise ValueError("Playlist has no stable ID; refusing to use this output directory")
        print()
        print(f"[INFO] Playlist: {playlist_title} ({result.total} entries)")

        if not manifest_path.exists():
            if archive_path.exists() or _media_files(output_dir) or any(output_dir.glob("*.7z")):
                raise ValueError(
                    "Existing collection has no manifest; refusing to guess local video-to-number mappings"
                )
            manifest = {
                "schema_version": MANIFEST_SCHEMA_VERSION,
                "playlist_id": playlist_id,
                "number_width": max(1, len(str(result.total))),
                "videos": {},
            }
            if not dry_run:
                _write_manifest(manifest_path, manifest)
        else:
            manifest = _load_manifest(manifest_path, playlist_id)

        _validate_collection_state(manifest, output_dir, archived_ids)
        dry_run_next_number = _next_local_number(manifest)
        seen_ids: set[str] = set()
        for i, entry in enumerate(entries, 1):
            position = f"[{i}/{result.total}]"
            if entry is None:
                result.unavailable.append(("[Deleted video]", url, ""))
                print(f"[GONE] {position} [Deleted video]")
                continue

            video_id = str(entry.get("id") or "")
            video_title = str(entry.get("title") or video_id or "Unknown video")
            video_url = _entry_url(entry, video_id) or url
            if video_title.casefold().strip() in UNAVAILABLE_TITLES:
                result.unavailable.append((video_title, video_url, ""))
                print(f"[GONE] {position} {video_title}")
                continue
            if not video_id:
                error = "Playlist entry has no video ID"
                result.failed.append((video_title, video_url, error))
                print(f"[FAIL] {position} {video_title} ({video_url}): {error}")
                continue
            if video_id in seen_ids:
                result.skipped += 1
                print(f"[SKIP] {position} {video_title} - duplicate playlist entry")
                continue
            seen_ids.add(video_id)
            if video_id in manifest["videos"]:
                result.skipped += 1
                print(f"[SKIP] {position} {video_title} - already in local collection")
                continue
            if video_id in archived_ids:
                raise ValueError(f"yt-dlp archive video is missing from manifest: {video_id}")

            local_number = dry_run_next_number if dry_run else _next_local_number(manifest)
            number_width = max(manifest["number_width"], len(str(local_number)))
            if dry_run:
                print(
                    f"[INFO] {position} Would download: {video_title} "
                    f"(local #{str(local_number).zfill(number_width)})"
                )
                dry_run_next_number += 1
                result.planned += 1
                continue

            print(f"[INFO] {position} Downloading: {video_title}", flush=True)
            success, error, output_path = download_single_video(
                url=video_url,
                opts=opts,
                index=local_number,
                index_width=number_width,
                max_retries=retries,
                output_dir=output_dir,
                video_id=video_id,
                use_video_cover=use_video_cover,
            )
            if not success:
                if _is_unavailable_error(error):
                    result.unavailable.append((video_title, video_url, error))
                    print(f"[GONE] {position} {video_title} - {_short_error(error)}")
                    continue
                result.failed.append((video_title, video_url, error))
                print(
                    f"[FAIL] {position} {video_title} ({video_url}) after {retries} attempts: "
                    f"{_short_error(error)}"
                )
                continue

            try:
                if video_id not in _read_archived_ids(archive_path) or output_path is None:
                    raise ValueError("Download completed without archive entry or output file")
                manifest["number_width"] = number_width
                manifest["videos"][video_id] = {
                    "local_number": local_number,
                    "filename": output_path.name,
                    "original_playlist_index": i,
                    "last_seen_playlist_index": i,
                    "title": video_title,
                    "status": "present",
                    "downloaded_at": datetime.now().astimezone().isoformat(),
                }
                _write_manifest(manifest_path, manifest)
            except (OSError, ValueError) as error:
                result.failed.append((video_title, video_url, _error_text(str(error)) or type(error).__name__))
                raise
            archived_ids.add(video_id)
            result.downloaded += 1
            print(f"[OK] {position} Saved: {output_path.name}")

        if create_archive and not dry_run:
            existing_zips = sorted(path for path in output_dir.glob("*.7z") if not path.name.startswith(".tmp_"))
            if result.downloaded > 0 or (not existing_zips and archive_path.is_file()):
                if create_zip(output_dir, zip_name=zip_name, playlist_title=result.playlist_title) is None:
                    run_error = "7z archive creation failed"
            elif existing_zips:
                print(f"[ZIP] Skipped: {existing_zips[0].name} already exists and there are no new downloads")
            else:
                print("[ZIP] Skipped: no completed downloads")

    except KeyboardInterrupt:
        print("\n[STOP] Run interrupted. Completed downloads are kept.")
        _print_summary(result, dry_run=dry_run)
        return 130
    except Exception as error:
        run_error = _error_text(str(error)) or type(error).__name__

    if run_error:
        print(f"[FAIL] Run incomplete: {run_error}")
    _print_summary(result, dry_run=dry_run)
    return 1 if result.failed or run_error else 0


def _print_summary(result: DownloadResult, *, dry_run: bool) -> None:
    """Print the outcome counts and the details of entries needing attention."""
    print(f"\n[INFO] {'DRY-RUN SUMMARY' if dry_run else 'SUMMARY'}")
    print(f"  Total:          {result.total}")
    print(f"  Downloaded:     {result.downloaded}")
    if dry_run:
        print(f"  Would download: {result.planned}")
    print(f"  Skipped:        {result.skipped}")
    print(f"  Unavailable:    {len(result.unavailable)}")
    print(f"  Failed:         {len(result.failed)}")
    processed = result.downloaded + result.planned + result.skipped + len(result.unavailable) + len(result.failed)
    if processed < result.total:
        print(f"  Not processed:  {result.total - processed}")

    if result.unavailable:
        print("\nUNAVAILABLE VIDEOS:")
        for title, video_url, reason in result.unavailable:
            print(f"  - {title} ({video_url})")
            if reason:
                print(f"    Reason: {reason}")

    if result.failed:
        print("\nFAILED VIDEOS:")
        for title, video_url, error in result.failed:
            print(f"  - {title} ({video_url})")
            print(f"    Error: {error}")


def main() -> None:
    """Parse command-line arguments and run the playlist archiver."""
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
  opus  → Opus – remuxes Opus or converts the best source once [default]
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
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Analyze the playlist and planned downloads without changing files",
    )
    parser.add_argument(
        "--skip-version-check",
        action="store_true",
        default=False,
        help="Skip the yt-dlp update check and start immediately",
    )

    args = parser.parse_args()

    # Checks
    if not check_ffmpeg():
        print("[FAIL] ffmpeg is not installed or not in PATH!")
        print("       Install:")
        print("      Ubuntu/Debian:  sudo apt install ffmpeg")
        print("      Arch:           sudo pacman -S ffmpeg")
        print("      macOS:          brew install ffmpeg")
        sys.exit(1)

    fmt = args.format

    if args.retries < 1:
        parser.error("--retries must be at least 1")

    if not args.skip_version_check and not _confirm_yt_dlp_update():
        return

    # Show format-specific warnings (if any)
    for line in FORMAT_WARNINGS.get(fmt, []):
        print(line)
    if fmt in FORMAT_WARNINGS:
        print()

    do_zip = not args.no_zip and not args.dry_run

    output_dir = args.output.resolve()
    try:
        exit_code = download_playlist(
            url=args.url,
            output_dir=output_dir,
            fmt=fmt,
            retries=args.retries,
            cookies_from_browser=args.cookies_from_browser,
            use_video_cover=not args.no_video_cover,
            zip_name=args.zip_name,
            create_archive=do_zip,
            dry_run=args.dry_run,
        )
        if exit_code:
            raise SystemExit(exit_code)
    finally:
        if not args.dry_run:
            _remove_runtime_temp_dir(output_dir)


if __name__ == "__main__":
    main()
