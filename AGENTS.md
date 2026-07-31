# VGM Archiver - Agent Instructions
**VGM Archiver**: single-file Python 3.12 CLI that archives playlist audio (Opus by default) with HD cover art. Personal/educational use only.

## Scope
Repository-wide rules for this repo. Apply them before editing code. The whole application is one file: `main.py`. Keep it that way.

## Required AI Workflow
- Verify download behavior with a small playlist or `--dry-run`; dry-run must not change media, archive, or manifest files.
- On a failure, report the exact command, error, and impact. Do not hide failures, disable checks, or add workarounds just to pass.
- Docker verification: `docker build -t vgm-archiver . && docker run --rm -v <dir>:/output vgm-archiver "<url>"`.

## Tests
- Always ask the user before running tests, including `python3 test_main.py`. This is a standalone test runner, not a `unittest` suite.
- Keep all tests in `test_main.py` and use temporary directories for filesystem state.
- Keep tests deterministic and self-contained; never hardcode or download real playlist URLs.
- Mock yt-dlp and other external services when testing download-related behavior.
- Test observable behavior and regressions in core invariants.

## Conventions
- **Language**: all code, comments, identifiers, logs, docstrings, commit messages, and documentation are in **English**.
- **Output**: no emojis; use bracket tags — `[OK]`, `[WARN]`, `[FAIL]`, `[SKIP]`, `[GONE]`, `[STOP]`, `[ZIP]`, `[COVER]`, `[INFO]`, `[WAIT]`.
- **Structure**: keep application code in `main.py`; `test_main.py` is the only test file. Do not add modules or packages.
- **Type hints** on every signature (3.12 syntax: `str | None`, `list[dict]`).
- **Docstrings** on public functions (brief, Google-ish). Prefix private helpers with `_`.
- **Comments**: explain non-obvious intent or intentional deviations, never trivial mechanics.
- **KISS**: Prefer simpler solutions that solve the problem. Avoid over-engineering, premature abstraction, and unnecessary complexity.
- **Linting**: linters must pass, but do not make correct code less readable solely to satisfy a style rule. Prefer readability, and justify every linting exception with a comment.
- **Filenames**: `{padded_index} - {title}.{ext}`, e.g. `001 - Aerith's Theme.opus`. The manifest owns the video-ID-to-file mapping.

## Manifest
- `.playlist_manifest.json` is the local identity mapping. Shape: `{"videos": {"dQw4w9WgXcQ": {"local_number": 42, "filename": "042 - Title.opus"}}}`.
- `playlist_manifest.schema.json` defines the manifest structure. Avoid manifest-format changes unless necessary, and update the schema with any change.
- The manifest owns stable local numbering. The current upstream YouTube playlist index is informational only.
- Assign each new video the next number after the highest manifest number. Never reuse or renumber existing local numbers, even when videos are removed, unavailable, or reordered online.
- `.playlist_manifest.json` is owned exclusively by VGM Archiver. Never manually add, remove, or rewrite its entries.
- `.downloaded_archive.txt` is owned exclusively by yt-dlp. Never manually add, remove, or rewrite its entries.

## Version Control
- Do not commit, amend, push, or create pull requests unless the user explicitly asks.
- Keep `.gitignore` appropriate for this project.

## When Uncertain
- Before making substantial changes to project logic or behavior, ask the user for confirmation.

## Failure Handling
- The implementation must let long-running playlist downloads continue after an individual video fails, logging its title, URL, and error.
- The implementation must produce a final summary of downloaded, skipped, unavailable, and failed videos. List each unavailable or failed video with its title, URL, and error when applicable so users know what requires attention.

## Security
- **Never** commit secrets, browser cookies, or downloaded media.
- The tool is only for content the user has the right to access — keep the legal disclaimer in `README.md` intact.

## Documentation
- Update `README.md` or `AGENTS.md` only when explicitly asked; do not force documentation updates on unrelated changes.
- When editing `README.md`, preserve the legal disclaimer and keep CLI usage accurate.
- `README.md` must contain at minimum: a description, usage instructions, a CLI parameter table, and contribution guidance.

## Core Requirements — Never break
Verified invariants. Preserve every one.

1. **Opus-first output and minimal conversion**: the default output is always Opus. When an Opus source stream is available, remux it (audio copied 1:1, zero quality loss). When no Opus source stream is available, select the best available audio stream and transcode it directly to Opus exactly once, with no intermediate conversions. Explicit `mp3`/`flac`/`wav` output also triggers exactly one direct conversion.
2. **Interrupt safety and archive integrity**: always ensure the integrity of `.downloaded_archive.txt`. Never write to it manually. yt-dlp appends `youtube <video_id>` only after full download + all postprocessing. Ctrl+C must leave a half-done video unmarked so it re-downloads next run.
3. **HD cover art**: default extracts a mid-video frame via ffmpeg and embeds it with mutagen (~1080p vs YouTube's ~480p). Any failure in the chain falls back silently to the YouTube thumbnail — never crash or abort.
4. **Incremental downloads**: every output folder belongs to exactly one playlist. Always analyze the full playlist; the manifest owns the stable `video_id` to local-number mapping and only unknown IDs are downloaded.
5. **Stable local numbering**: never derive a new filename number from the current upstream playlist index. Existing numbers never change; new IDs receive the next monotonically increasing local number. Pad using the manifest's current width.
6. **7z archive (store mode)**: py7zr with `FILTER_COPY` (no compression — audio is already compressed). Include `.downloaded_archive.txt`. Default on; `--no-zip` disables. If nothing new was downloaded and a `.7z` exists, skip archiving.
7. **Unavailable detection**: titles in `UNAVAILABLE_TITLES` (e.g. `[Deleted video]`, `[Private video]`) are tagged `[GONE]` and listed in the summary — no errors, no retries.
8. **Retry logic**: up to `--retries` attempts (default 10), exponential backoff 5s→120s, a fresh `YoutubeDL` per attempt. Failures are logged with URLs and never abort the run.
9. **Shell-safe URLs**: `clean_url()` strips zsh escapes (`\?`, `\&`) and the `&si=` tracking parameter.
10. **Pure-Python archiving**: use py7zr, never an external `7z`/`p7zip` binary.
11. **Manifest integrity**: always ensure the integrity of `.playlist_manifest.json`. Never guess mappings or overwrite media.
12. **Backward compatibility**: project changes must preserve existing downloads, `.downloaded_archive.txt` files, manifests, archive contents, and filename mappings. If a format change is unavoidable, provide an explicit, validated, non-destructive migration path; never silently invalidate, overwrite, or reinterpret existing collection data.
13. **Completion integrity**: add a video to the manifest only after its final media file exists and yt-dlp has written its archive entry. Never pre-mark, reserve, or treat an incomplete download as complete. If interrupted, the next run must either safely resume it or report a conflict; it must never silently skip it as downloaded.
14. **Atomic outputs**: write manifests, cover-art updates, and 7z archives to temporary files inside `.tmp_runtime` in the output folder. Replace or move each final file immediately after its own successful write; never defer it until all playlist downloads finish. An interruption may leave temporary files, but it must never damage or replace an existing final file.
15. **Output locality and cleanup**: keep all project-controlled temporary files, caches, and dependency runtime files inside `.tmp_runtime` in the output folder. Remove `.tmp_runtime` when `main.py` exits normally. If an interruption leaves it behind, clear and recreate it at the next normal invocation. Never delete/tamper final media, archives, manifests, or yt-dlp archive entries. Dry-run must not clean or create media, archive, or manifest files.
