# VGM Archiver

VGM Archiver is a single-file Python CLI for building stable local archives
of YouTube playlist audio. It downloads only new videos, uses Opus by default,
and adds an HD cover frame when possible.

> **Disclaimer:** This tool is provided for personal and educational purposes only.
> You are solely responsible for ensuring that your use complies with applicable laws
> and the terms of service of any platform you use it with. The author does not
> encourage or condone downloading copyrighted content without permission.

## Highlights

- Opus-first output: by default, native Opus streams are remuxed; otherwise the best audio is transcoded directly to Opus once. Use `--format` to explicitly request `best`, MP3, FLAC, or WAV.
- HD cover art: an extracted video frame replaces the embedded thumbnail when possible; failures keep the existing thumbnail.
- Stable local numbering: filenames combine a local number and video title; the manifest keeps each video ID bound to that number regardless of playlist order.
- Incremental operation: every run analyzes the full playlist and downloads only unknown video IDs.
- Collection integrity: checks the manifest, download archive, and local media before each run. Repair requires interactive confirmation.
- Resilience: ordinary download failures are retried per video and later videos continue. Unavailable videos are reported separately. The run stops if a completed download cannot be recorded safely.
- Final summary: shows downloaded, skipped, unavailable, and failed counts, with titles, URLs, and errors where applicable.
- Store-mode archives: py7zr creates uncompressed 7z snapshots without recompressing audio.

## Requirements

- Python 3.15.3 is used by Docker and CI.
- `ffmpeg` in `PATH`
- Deno in `PATH` for yt-dlp's YouTube challenge solver

Install the Python dependencies into your environment:

```bash
python3 -m pip install --upgrade -r requirements.txt
```

Direct dependencies are pinned except `yt-dlp[default]`, which follows the
latest official nightly release. Dependencies required by that release are
resolved when it is installed. On Ubuntu or Debian, install `ffmpeg` with
`sudo apt install ffmpeg`. Install an official Deno release binary and put it
in `PATH`. If pip cannot find a compatible wheel for `pybcj`, a C compiler and
the system C development headers are required.

The Docker image already includes FFmpeg, checksum-verified Deno, and the Python
dependencies. Rebuild without the Docker cache to resolve a new yt-dlp nightly:

```bash
docker build --no-cache --target runtime -t vgm-archiver .
docker run --rm -it -v "$PWD/downloads:/output" vgm-archiver "https://www.youtube.com/playlist?list=PLxxxxxx"
```

## Usage

Use one dedicated output directory per playlist. Do not mix multiple playlists
in one collection directory because its manifest and yt-dlp archive belong to a
single playlist.

```bash
# Archive a playlist as Opus in ./downloads
python3 main.py "https://www.youtube.com/playlist?list=PLxxxxxx"

# Choose an output folder or a compatible MP3 format
python3 main.py --output ~/Music/Myplaylist "https://www.youtube.com/playlist?list=PLxxxxxx"
python3 main.py --format mp3 "https://www.youtube.com/playlist?list=PLxxxxxx"

# Use Firefox cookies for restricted videos
python3 main.py --cookies-from-browser firefox "https://..."

# Preview planned downloads without writing media or collection state
python3 main.py --dry-run --output ~/Music "https://..."

# Skip the optional yt-dlp update availability check
python3 main.py --skip-version-check "https://..."
```

| Option | Default | Description |
|---|---|---|
| `url` | required | YouTube playlist or video URL |
| `-f`, `--format` | `opus` | Output format: `opus`, `best`, `mp3`, `flac`, or `wav` |
| `-o`, `--output` | `./downloads` | Output directory; use one directory per playlist |
| `--retries` | `10` | Attempts per video; minimum `1` |
| `--cookies-from-browser` | none | Read cookies from the selected browser for restricted videos |
| `--no-video-cover` | off | Keep the YouTube thumbnail instead of extracting an HD video frame |
| `--no-zip` | off | Do not create a 7z archive after completion |
| `--zip-name` | playlist title plus timestamp | Custom 7z name without `.7z` |
| `--dry-run` | off | Check the collection and preview downloads without repairing or changing collection files |
| `--skip-version-check` | off | Skip the optional yt-dlp update availability check |

### Formats

| Format | Behavior |
|---|---|
| `opus` | Default; remuxes a native Opus source or directly transcodes the best available source to Opus once |
| `best` | Keeps the source audio codec when possible; yt-dlp may fall back to MP3 for unsupported codecs |
| `mp3` | Directly converts once to 320 kbps MP3 for broad compatibility |
| `flac` | Directly converts once; a lossy YouTube source does not gain quality |
| `wav` | Directly converts once; large files without embedded cover art |

## Collection State

Use one output directory per playlist. Managed media files are named
`{padded_index} - {title}.{ext}`. The collection has two state files:

- `.playlist_manifest.json` maps each video ID to its local number and filename.
- `.downloaded_archive.txt` is yt-dlp's completion archive.

**Do not edit either file.** A video enters the manifest only after its final media
file exists and yt-dlp has written its archive entry. Validation requires a
one-to-one match between media files, manifest records, and archive IDs.

The default 7z archive contains managed media, the
manifest, and the yt-dlp archive. Existing archives are never overwritten. When
there are no new downloads and an archive already exists, archive creation is
skipped.

### Repair After an Interrupted Download

Run the same playlist command with the same output directory. The integrity
check lists conflicts before downloading. If the collection belongs to the
requested playlist, an interactive run offers:

- `a`: review and confirm all listed removals together.
- `i`: answer yes or no for each item. Answers are applied only after the last
  prompt. Press `q` to discard the whole selection.
- `q`: cancel without changing the collection.

The list distinguishes files without a known video ID, missing files, and
manifest or archive entries that have no matching state. A file without a
manifest mapping is identified by its filename; the archiver does not infer a
video ID. Unmanaged files and ambiguous or invalid state must be resolved
separately. A non-interactive run or `--dry-run` reports conflicts without
removing anything. Use `docker run --rm -it` to enable confirmations in Docker.

After applying the selection, the archiver lists the files and entries it
removed. Downloads start only when no conflicts remain. An affected video that
is still available in the playlist can be downloaded again. Previously assigned
numbers are not reused, old v1 manifests still load, and existing `.7z`
snapshots retain their original contents.

If you press Ctrl+C during confirmation, nothing has been changed. If you
interrupt removal itself, the next normal run attempts to restore the previous
state from `.tmp_runtime` before offering repair again. If recovery would
overwrite a new file or replace state changed outside the repair, it stops and
keeps the recovery data. A normal completed run removes `.tmp_runtime`.

## Automation And Contributing

Keep changes focused and preserve download, manifest, and archive integrity.
The Dockerfile provides a dedicated `verify` target for the standalone test suite.
The tests use isolated temporary directories and mock yt-dlp, including playlist
analysis, retries, interrupted writes, and repair. They require neither a real
playlist nor an existing collection. Run them offline in Docker:

```bash
# Build and run the standalone test runner without network access.
docker build --target verify -t vgm-archiver:verify .
docker run --rm --network=none vgm-archiver:verify

# Build and smoke-test the runtime image.
docker build --target runtime -t vgm-archiver .
docker run --rm --network=none vgm-archiver --help
```

`.github/workflows/ci.yml` runs on new and updated pull requests. It runs flake8
and pylint on the GitHub runner, then runs the Docker test suite and runtime smoke
test after linting succeeds.

`.github/workflows/release.yml` runs only for pull requests merged into `main`.
It creates a GitHub Release with generated release notes when the merged pull
request contains Conventional Commit messages. Across all commits in the pull
request, `type!:` produces a major version, `feat:` a minor version, and `fix:`
or `revert:` a patch version. Commits without one of these prefixes create no
release.

**Every commit must use a meaningful Conventional Commit message with one of these
Semantic Versioning prefixes.**
