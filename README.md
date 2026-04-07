# VGM Archiver

Playlist archiver – best audio quality + HD covers from the video.

> **Disclaimer:** This tool is provided for personal, educational, and archival purposes only.
> You are solely responsible for ensuring that your use complies with applicable laws
> and the terms of service of any platform you use it with. The author does not
> encourage or condone downloading copyrighted content without permission.

## Features

| Feature | Implementation |
|---|---|
| **Maximum audio quality** | Opus as default -- YouTube delivers Opus, only remuxed (0 re-encoding = 0 loss!) |
| **HD cover** | Automatically extracts a frame from the middle of the video as cover (1080p instead of 480p thumbnail) |
| **Compatible** | Opus works everywhere in 2026: Android, iOS 17+, Windows 10+, macOS, VLC |
| **No pointless conversion** | No Opus→FLAC/MP3 unless explicitly requested. 0 generation loss |
| **Only new videos** | `.downloaded_archive.txt` in the output folder tracks every downloaded video ID |
| **Robustness** | Retry logic, errors on individual videos are skipped instead of aborting |
| **Metadata** | Title, artist etc. are embedded |
| **7z archive** | Automatically packs everything into a 7z archive after download (disable with `--no-zip`) |

## Prerequisites

```bash
pip install yt-dlp mutagen py7zr
```

ffmpeg and deno must be in PATH:

```bash
# ffmpeg
sudo apt install ffmpeg        # Ubuntu/Debian
sudo pacman -S ffmpeg          # Arch
brew install ffmpeg            # macOS

# deno (JavaScript runtime – used by yt-dlp for YouTube)
curl -fsSL https://deno.land/install.sh | sh
```

## Usage

```bash
# Default: Opus (0 loss + thumbnails) in ./downloads/
python3 download.py "https://www.youtube.com/playlist?list=PLxxxxxx"

# For older devices that don't support Opus: MP3
python3 download.py --format mp3 "https://www.youtube.com/playlist?list=PLxxxxxx"

# To a specific folder
python3 download.py --output ~/Music/VGM "https://www.youtube.com/playlist?list=PLxxxxxx"

# For age-restricted videos: use cookies from Firefox
python3 download.py --cookies-from-browser firefox "https://..."

# Use low-res YouTube thumbnail instead of HD frame as cover
python3 download.py --no-video-cover "https://..."

# A 7z archive is created automatically after download.
# Custom archive name:
python3 download.py --zip-name "My_Collection" "https://..."

# Disable automatic archive creation:
python3 download.py --no-zip "https://..."
```

On **subsequent runs**, only new videos are downloaded -- the archive file in the output folder remembers what's already there.

## Docker

```bash
# Build image   
docker build -t vgm-archiver .

# Download playlist to ~/Music/VGM
docker run --rm -v ~/Music/VGM:/output vgm-archiver "https://www.youtube.com/playlist?list=PLxxxxxx"

# With options
docker run --rm -v ~/Music/VGM:/output vgm-archiver --format mp3 "https://www.youtube.com/playlist?list=PLxxxxxx"
```

## Formats

| Format | Conversion | Quality | Compatibility | Description |
|---|---|---|---|---|
| `opus` | **Remux (0 loss)** | Maximum | Android, iOS 17+, Win10+, macOS | Thumbnails + metadata **(default)** |
| `best` | **None** | Maximum | Varies (Opus or AAC) | Keep original, whatever YT delivers |
| `mp3` | 1x re-encoding | Good | Everywhere incl. legacy devices | 320 kbps -- lossy->lossy loss |
| `flac` | 1x re-encoding | Fake lossless | Not everywhere | Source lossy -> larger but not better! |
| `wav` | 1x re-encoding | Fake lossless | No cover art! | Huge, no metadata |

## Legal

This project uses [yt-dlp](https://github.com/yt-dlp/yt-dlp) under the hood.
It is intended for downloading content you have the right to access and archive
(e.g. your own uploads, Creative Commons content, or content where the creator
has given explicit permission). Respect copyright and platform terms of service.
