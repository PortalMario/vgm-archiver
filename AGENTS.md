# VGM Archiver - Agent Instructions
**VGM Archiver**: single-file Python CLI that archives playlist audio (Opus by default) with HD cover art. Personal/educational use only.

## Scope
Repository-wide rules for this repo. Apply them before editing code. The whole application is one file: `main.py`. Keep it that way.

## Required AI Workflow
- Verify download behavior with a small playlist or `--dry-run`; dry-run must not change media, archive, or manifest files.
- On a failure, report the exact command, error, and impact. Do not hide failures, disable checks, or add workarounds just to pass.
- Docker verification: `docker build -t vgm-archiver . && docker run --rm -v <dir>:/output vgm-archiver "<url>"`.

## Dependency Updates
- For every project change, check upstream for newer stable releases of all libraries, runtimes, tools, Docker dependencies, and CI dependencies used by the project.
- Update to the latest stable releases, pin exact versions or immutable references, and verify the updates with the relevant tests and checks. Apply the test approval rules below. Report compatibility failures rather than silently skipping an update or dropping a check.
- Do not pin yt-dlp. Keep `requirements.txt` pointed at the latest official yt-dlp nightly.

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
- Assign each new video one more than the greater of the highest local number still in the manifest and `last_removed_local_number`, treating a missing maximum or field as zero. Never reuse or renumber existing local numbers, even when videos are removed, unavailable, or reordered online.
- VGM Archiver records completed downloads in `.playlist_manifest.json`. yt-dlp records them in `.downloaded_archive.txt`. Both files are critical to collection integrity: the manifest preserves stable local numbering and filename mappings, and the download archive records which videos completed download and postprocessing. Do not edit either file manually. The only exception for removing existing collection data is the confirmed flow in [Collection Repair](#collection-repair).

## Version Control
- Do not commit, amend, push, or create pull requests unless the user explicitly asks.
- Keep `.gitignore` appropriate for this project.

## When Uncertain
- Before making substantial changes to project logic or behavior, ask the user for confirmation.

## Failure Handling
- The implementation must let long-running playlist downloads continue after an individual video fails, logging its title, URL, and error.
- The implementation must produce a final summary of downloaded, skipped, unavailable, and failed videos. List each unavailable or failed video with its title, URL, and error when applicable so users know what requires attention.

## Collection Repair
- Check consistency between the manifest, download archive, and local media before starting downloads. The check is read-only. Report conflicts without guessing video-to-file mappings.
- Verify playlist ownership and show exactly what would be removed before asking for confirmation. Let the user approve all eligible removals together, review them one by one, or cancel. Collect the entire selection before changing anything. Do not apply a repair in dry-run or non-interactive mode.
- Remove only the confirmed manifest records, download-archive rows, and media files. The only permitted manifest change besides removing confirmed records is updating the top-level field `last_removed_local_number` as part of the same repair. If the repair removes at least one manifest record, set this field to the greater of its previous value (or `0` if absent) and the highest `local_number` among the records removed by that repair. If no manifest record is removed, leave the field exactly as it was, including absent. Do not add, modify, or remove any other manifest field or change any retained manifest record. Do not change retained archive rows, renumber entries, rename or rewrite retained files, or update existing `.7z` snapshots. Leave the data involved in any conflict that cannot be resolved by the permitted removals in place, and explain why. Other confirmed removals may proceed, but downloads must not start while any conflict remains.
- Keep recovery data until the confirmed removals have been verified. If interrupted before completion, restore the previous state on the next normal run before accepting another repair or starting downloads. Do not discard pending recovery data during temporary-file cleanup.
- Report exactly what was removed. Do not start downloads while any collection conflicts remain.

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
2. **Interrupt safety and archive integrity**: yt-dlp appends `youtube <video_id>` only after the download and its own postprocessing finish. The optional HD cover is processed afterward, before the manifest is written. An interruption before manifest publication must leave the video incomplete in the collection; the next run must resume safely or report a conflict. Only confirmed collection repair may remove existing rows.
3. **HD cover art**: default extracts a mid-video frame via ffmpeg and embeds it with mutagen (~1080p vs YouTube's ~480p). Any failure in the chain falls back silently to the YouTube thumbnail — never crash or abort.
4. **Incremental downloads**: every output folder belongs to exactly one playlist. Always analyze the full playlist; the manifest owns the stable `video_id` to local-number mapping and only unknown IDs are downloaded.
5. **Stable local numbering**: never derive a new filename number from the current upstream playlist index. Existing numbers never change; new IDs receive the next monotonically increasing local number. Pad using the manifest's current width.
6. **7z archive (store mode)**: py7zr with `FILTER_COPY` (no compression — audio is already compressed). Include `.downloaded_archive.txt`. Default on; `--no-zip` disables. If nothing new was downloaded and a `.7z` exists, skip archiving.
7. **Unavailable detection**: titles in `UNAVAILABLE_TITLES` (e.g. `[Deleted video]`, `[Private video]`) are tagged `[GONE]` and listed in the summary — no errors, no retries.
8. **Retry logic**: up to `--retries` attempts (default 10), exponential backoff 5s→120s, a fresh `YoutubeDL` per attempt. Ordinary download failures are logged with URLs and later videos continue. Stop the run if download completion cannot be recorded safely.
9. **Shell-safe URLs**: `clean_url()` strips zsh escapes (`\?`, `\&`) and the `&si=` tracking parameter.
10. **Pure-Python archiving**: use py7zr, never an external `7z`/`p7zip` binary.
11. **Manifest integrity**: always ensure the integrity of `.playlist_manifest.json`. Never guess mappings or overwrite media.
12. **Backward compatibility**: for every project change, check compatibility with existing download folders, media, manifests, yt-dlp archive files, `.7z` snapshots, and filename and numbering mappings. Preserve the behavior existing collections rely on and verify affected paths with representative data from earlier versions. If a format change is unavoidable, provide an explicit, validated, non-destructive migration path; never silently invalidate, overwrite, or reinterpret existing collection data.
13. **Completion integrity**: add a video to the manifest only after its final media file exists and yt-dlp has written its archive entry. Never pre-mark, reserve, or treat an incomplete download as complete. If interrupted, the next run must either safely resume it or report a conflict; it must never silently skip it as downloaded.
14. **Atomic outputs**: write manifests, cover-art updates, and 7z archives to temporary files inside `.tmp_runtime` in the output folder. Replace or move each final file immediately after its own successful write; never defer it until all playlist downloads finish. An interruption may leave temporary files, but it must never damage or replace an existing final file.
15. **Output locality and cleanup**: keep project-controlled temporary files, caches, and dependency runtime files inside `.tmp_runtime` in the output folder. Remove ordinary runtime files on normal exit and clear leftovers from interrupted runs on the next normal invocation. Preserve unfinished repair recovery data until rollback succeeds. Dry-run must not clean or modify media, archives, manifests, or pending recovery data.
