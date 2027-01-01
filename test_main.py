"""Offline regression tests for the standalone archiver."""

import builtins
import contextlib
import io
import json
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, patch

from yt_dlp.postprocessor.ffmpeg import FFmpegExtractAudioPP

import main as archiver

PLAYLIST_URL = "https://example.invalid/playlist"
PLAYLIST_ID = "fixture-playlist"


def _entry(video_id: str, title: str | None = None) -> dict:
    return {"id": video_id, "title": title or video_id, "url": f"https://example.invalid/watch/{video_id}"}


def _manifest(videos: dict[str, dict] | None = None) -> dict:
    return {
        "schema_version": 1,
        "playlist_id": PLAYLIST_ID,
        "number_width": 2,
        "videos": videos or {},
    }


def _write_manifest(folder: Path, videos: dict[str, dict] | None = None) -> None:
    archiver._write_manifest(folder / archiver.MANIFEST_FILENAME, _manifest(videos))


def _manifest_on_disk(folder: Path) -> dict:
    return json.loads((folder / archiver.MANIFEST_FILENAME).read_bytes())


def _audio(folder: Path, filename: str) -> Path:
    path = folder / filename
    path.write_bytes(b"fixture audio")
    return path


def _write_existing(folder: Path, videos: dict[str, tuple[int, str]]) -> None:
    _write_manifest(folder, {
        video_id: {"local_number": number, "filename": _audio(folder, filename).name}
        for video_id, (number, filename) in videos.items()
    })
    (folder / archiver.ARCHIVE_FILENAME).write_text(
        "".join(f"youtube {video_id}\n" for video_id in videos), encoding="utf-8",
    )


def _snapshot(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()}


def _fail_with(message: str, action: Callable[[], object]) -> None:
    try:
        action()
    except ValueError as error:
        assert message in str(error), error
    else:
        raise AssertionError(f"Expected ValueError: {message!r}")


def _finish_download(
    options: dict, video_id: str, *, write_archive: bool = True,
) -> int:
    media_path = Path(options["paths"]["home"]) / (options["outtmpl"] % {"title": video_id, "ext": "opus"})
    media_path.write_bytes(b"fixture download")
    if write_archive:
        with Path(options["download_archive"]).open("ab") as archive:
            archive.write(f"youtube {video_id}\n".encode())
    return 0


class _PlaylistRun:
    """Provide one fake yt-dlp session per call and record observable activity."""

    def __init__(
        self, entries: list[dict | None] | None, *, playlist_id: str = PLAYLIST_ID,
        download: Callable[[dict, str], int] = _finish_download, cover_info: dict | None = None,
    ) -> None:
        self.entries = entries
        self.playlist_id = playlist_id
        self.download = download
        self.cover_info = cover_info
        self.attempts: list[str] = []
        self.waits: list[int] = []
        self.analysis_options: list[dict] = []

    def fake_youtube_dl(self, options: dict) -> contextlib.AbstractContextManager:
        if "download_archive" not in options:
            self.analysis_options.append(options)
            return contextlib.nullcontext(SimpleNamespace(extract_info=self.extract))

        def fake_download(urls: list[str]) -> int:
            video_id = urls[0].rsplit("/", 1)[-1]
            self.attempts.append(video_id)
            return self.download(options, video_id)

        return contextlib.nullcontext(SimpleNamespace(download=fake_download))

    def extract(self, url: str, download: bool) -> dict:
        assert not download
        if url != PLAYLIST_URL:
            assert self.cover_info is not None
            return self.cover_info
        if self.entries is None:
            return _entry(self.playlist_id)
        return {"id": self.playlist_id, "title": "Fixture playlist", "entries": self.entries}

    def run(
        self, folder: Path, *, answers: list[str | type[KeyboardInterrupt]] | None = None,
        interactive: bool = False, retries: int = 3, dry_run: bool = False, create_archive: bool = False,
        use_video_cover: bool = False,
    ) -> tuple[int, str]:
        responses = answers or []
        stdout = io.StringIO()
        with (
            patch.object(archiver.yt_dlp, "YoutubeDL", side_effect=self.fake_youtube_dl),
            patch.object(archiver.time, "sleep", side_effect=self.waits.append),
            patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: interactive)),
            patch.object(builtins, "input", side_effect=responses) as prompt,
            contextlib.redirect_stdout(stdout),
        ):
            status = archiver.download_playlist(
                PLAYLIST_URL, folder, "opus", retries=retries, use_video_cover=use_video_cover,
                dry_run=dry_run, create_archive=create_archive,
            )
        assert prompt.call_count == len(responses)
        return status, stdout.getvalue()


def test_cli_arguments_and_defaults(folder: Path) -> None:
    with (
        patch.object(archiver, "check_ffmpeg", return_value=True),
        patch.object(archiver, "_confirm_yt_dlp_update", return_value=True) as update,
        patch.object(archiver, "download_playlist", return_value=0) as run,
        patch.object(sys, "argv", ["main.py", PLAYLIST_URL]),
    ):
        archiver.main()
    update.assert_called_once_with()
    options = run.call_args.kwargs
    assert options == {
        "url": PLAYLIST_URL, "output_dir": Path("downloads").resolve(), "fmt": "opus",
        "retries": archiver.MAX_RETRIES, "cookies_from_browser": None, "use_video_cover": True,
        "zip_name": None, "create_archive": True, "dry_run": False,
    }

    args = [
        "main.py", "-f", "mp3", "-o", str(folder), "--retries", "2",
        "--cookies-from-browser", "firefox", "--no-video-cover", "--no-zip",
        "--zip-name", "fixture", "--dry-run", "--skip-version-check", PLAYLIST_URL,
    ]
    with (
        patch.object(archiver, "check_ffmpeg", return_value=True),
        patch.object(archiver, "_confirm_yt_dlp_update") as update,
        patch.object(archiver, "download_playlist", return_value=0) as run,
        patch.object(sys, "argv", args),
        contextlib.redirect_stdout(io.StringIO()),
    ):
        archiver.main()
    update.assert_not_called()
    assert run.call_args.kwargs == {
        "url": PLAYLIST_URL, "output_dir": folder.resolve(), "fmt": "mp3", "retries": 2,
        "cookies_from_browser": "firefox", "use_video_cover": False, "zip_name": "fixture",
        "create_archive": False, "dry_run": True,
    }


def test_cli_rejects_bad_arguments(_folder: Path) -> None:
    for args in (
        [], ["--format", "invalid", PLAYLIST_URL], ["--retries", "0", PLAYLIST_URL],
        ["--cookies-from-browser", "invalid", PLAYLIST_URL],
    ):
        with (
            patch.object(sys, "argv", ["main.py", *args]),
            patch.object(archiver, "check_ffmpeg", return_value=True),
            patch.object(archiver, "download_playlist") as run,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            try:
                archiver.main()
            except SystemExit as error:
                assert error.code == 2
            else:
                raise AssertionError(f"CLI accepted invalid arguments: {args}")
        run.assert_not_called()
    assert archiver.clean_url(r"https://example.invalid/playlist\?list\=fixture\&si\=tracking") == (
        "https://example.invalid/playlist?list=fixture"
    )


def test_update_confirmation(_folder: Path) -> None:
    for interactive, response, allowed in ((True, "yes", True), (True, "no", False), (False, "", True)):
        with (
            patch.object(archiver, "_available_yt_dlp_update", return_value="2099.01.01"),
            patch.object(sys, "stdin", SimpleNamespace(isatty=lambda tty=interactive: tty)),
            patch.object(builtins, "input", return_value=response) as prompt,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            assert archiver._confirm_yt_dlp_update() is allowed
            assert prompt.called is interactive


def test_format_presets_and_managed_paths(folder: Path) -> None:
    for fmt, quality in (("opus", None), ("best", None), ("mp3", "320"), ("flac", "0"), ("wav", "0")):
        archive = folder / archiver.ARCHIVE_FILENAME
        options = archiver.build_yt_dlp_opts(folder, archive, fmt)
        assert options["format"] == ("bestaudio[acodec=opus]/bestaudio/best" if fmt == "opus" else "bestaudio/best")
        assert options["fragment_retries"] == options["retries"] == 0
        assert options["download_archive"] == str(archive)
        assert options["paths"] == {"home": str(folder), "temp": str(folder / archiver.RUNTIME_TEMP_DIRECTORY)}
        assert "%(playlist_index)s - %(title)s" in options["outtmpl"]
        assert "%(id)s" not in options["outtmpl"]
        assert not Path(options["outtmpl"]).is_absolute()
        expected = ["FFmpegExtractAudio", "FFmpegMetadata"]
        if fmt != "wav":
            expected = ["FFmpegThumbnailsConvertor", *expected, "EmbedThumbnail"]
        assert [processor["key"] for processor in options["postprocessors"]] == expected
        assert options["writethumbnail"] is (fmt != "wav")
        extract, = (pp for pp in options["postprocessors"] if pp["key"] == "FFmpegExtractAudio")
        assert extract["preferredcodec"] == fmt
        assert extract.get("preferredquality") == quality


def test_native_opus_postprocessor_preserves_audio_packets(folder: Path) -> None:
    source = folder / "source.webm"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=seed=42:r=48000",
        "-t", "0.25", "-c:a", "libopus", "-b:a", "48k", str(source),
    ], check=True)

    def packet_hashes(path: Path) -> list[str]:
        data = subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_packets",
            "-show_data_hash", "sha256", "-show_entries", "packet=data_hash", "-of", "json", str(path),
        ], text=True)
        return [packet["data_hash"] for packet in json.loads(data)["packets"]]

    original_packets = packet_hashes(source)
    assert original_packets
    options = archiver.build_yt_dlp_opts(folder, folder / archiver.ARCHIVE_FILENAME, "opus")
    extract, = (pp for pp in options["postprocessors"] if pp["key"] == "FFmpegExtractAudio")
    with archiver.yt_dlp.YoutubeDL({"quiet": True}) as ydl:
        processor = FFmpegExtractAudioPP(ydl, preferredcodec=extract["preferredcodec"])
        _, info = processor.run({"filepath": str(source), "ext": "webm", "acodec": "opus", "vcodec": "none"})
    assert info["ext"] == "opus"
    assert packet_hashes(Path(info["filepath"])) == original_packets


def test_incremental_reorder_keeps_legacy_paths_and_numbers(folder: Path) -> None:
    _write_existing(folder, {"legacy": (2, "02 - Track [legacy].opus"), "old": (5, "05 - Track.opus")})
    before = _manifest_on_disk(folder)
    test = _PlaylistRun([_entry("old"), _entry("old"), _entry("new"), _entry("legacy")])
    status, log = test.run(folder)
    assert status == 0
    assert test.attempts == ["new"]
    assert "duplicate playlist entry" in log
    records = _manifest_on_disk(folder)["videos"]
    for video_id in ("legacy", "old"):
        assert records[video_id] == before["videos"][video_id]
        assert (folder / records[video_id]["filename"]).read_bytes() == b"fixture audio"
    assert records["new"]["local_number"] == 6
    assert records["new"]["filename"] == "06 - new.opus"


def test_empty_playlist_is_distinct_from_single_video(folder: Path) -> None:
    empty = _PlaylistRun([])
    output = folder / "empty"
    status, log = empty.run(output, dry_run=True)
    assert status == 0
    assert "  Total:          0" in log and "  Would download: 0" in log
    assert not list(output.iterdir()) and not empty.attempts

    status, log = empty.run(output)
    assert status == 0 and "  Total:          0" in log
    assert not empty.attempts and _manifest_on_disk(output)["videos"] == {}
    assert not (output / archiver.ARCHIVE_FILENAME).exists()

    single = _PlaylistRun(None, playlist_id="single-video")
    output = folder / "single"
    status, log = single.run(output)
    assert status == 0 and "  Downloaded:     1" in log
    assert single.attempts == ["single-video"]
    assert _manifest_on_disk(output)["videos"]["single-video"]["filename"] == "1 - single-video.opus"


def test_dry_run_plan_and_existing_state(folder: Path) -> None:
    test = _PlaylistRun([_entry("new")])
    status, log = test.run(folder, dry_run=True)
    assert status == 0
    assert "Would download: 1" in log
    assert not list(folder.iterdir())
    assert len(test.analysis_options) == 1
    analysis_options = test.analysis_options[0]
    assert not analysis_options["writethumbnail"]
    assert not analysis_options["write_all_thumbnails"]
    assert analysis_options["postprocessors"] == []

    _write_existing(folder, {"old": (3, "03 - old.opus")})
    (folder / "original.7z").write_bytes(b"snapshot")
    runtime = folder / archiver.RUNTIME_TEMP_DIRECTORY
    cached_file = runtime / "keep-during-dry-run"
    cached_file.write_bytes(b"temporary")
    before = _snapshot(folder)
    test = _PlaylistRun([_entry("new"), _entry("old")])
    status, log = test.run(folder, dry_run=True)
    assert status == 0
    assert "local #04" in log
    assert not test.attempts
    assert _snapshot(folder) == before
    assert cached_file.read_bytes() == b"temporary"


def test_retry_limit_full_error_and_later_video(folder: Path) -> None:
    error_prefix = "A repeated transport error prevented the download. " * 4
    failures: list[str] = []

    def fake_download(options: dict, video_id: str) -> int:
        if video_id != "broken":
            return _finish_download(options, video_id)
        failures.append(video_id)
        options["logger"].debug("[download] Raw yt-dlp status")
        options["logger"].warning("Repeated extractor warning")
        options["progress_hooks"][0]({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 2})
        options["logger"].error(f"ERROR: {error_prefix}\nDetails for attempt {len(failures)}.")
        return 1

    test = _PlaylistRun([_entry("broken", "Broken track"), _entry("ok")], download=fake_download)
    status, log = test.run(folder)
    assert status == 1
    assert test.attempts == ["broken"] * 3 + ["ok"]
    assert test.waits == [5, 10]
    assert log.count("[WAIT]") == 2
    assert log.count("Repeated extractor warning") == 1
    assert "\r" not in log and "Raw yt-dlp status" not in log
    summary = log.split("[INFO] SUMMARY", 1)[1]
    assert "Downloaded:     1" in summary and "Failed:         1" in summary
    assert "Broken track (https://example.invalid/watch/broken)" in summary
    assert f"Error: {error_prefix}Details for attempt 3." in summary
    assert _manifest_on_disk(folder)["videos"]["ok"]["local_number"] == 1
    assert "broken" not in _manifest_on_disk(folder)["videos"]
    status, _ = _PlaylistRun([_entry("broken"), _entry("ok")]).run(folder)
    assert status == 0
    assert _manifest_on_disk(folder)["videos"]["broken"]["local_number"] == 2


def test_retries_stop_for_unavailable_videos(folder: Path) -> None:
    def fake_download(options: dict, video_id: str) -> int:
        if video_id == "gone":
            raise RuntimeError("Video unavailable. This video is no longer available.")
        return _finish_download(options, video_id)

    test = _PlaylistRun([
        None, _entry("deleted", "[Deleted video]"), _entry("private", "[Private video]"),
        _entry("unavailable", "[Unavailable video]"), _entry("gone"), _entry("ok"),
    ], download=fake_download)
    status, log = test.run(folder)
    assert status == 0
    assert test.attempts == ["gone", "ok"]
    assert not test.waits
    assert log.count("[GONE]") == 5
    summary = log.split("UNAVAILABLE VIDEOS:", 1)[1]
    assert "gone (https://example.invalid/watch/gone)" in summary
    assert "Reason: Video unavailable. This video is no longer available." in summary
    assert archiver._read_archived_ids(folder / archiver.ARCHIVE_FILENAME) == {"ok"}


def test_completion_requires_a_file_and_an_archive_entry(folder: Path) -> None:
    def no_file(_options: dict, _video_id: str) -> int:
        return 0

    def no_archive(options: dict, video_id: str) -> int:
        return _finish_download(options, video_id, write_archive=False)

    for index, (fake_download, message) in enumerate((
        (no_file, "without creating an audio file"),
        (no_archive, "without archive entry or output file"),
    )):
        out = folder / str(index)
        status, log = _PlaylistRun([_entry("video")], download=fake_download).run(out, retries=1)
        assert status == 1
        assert message in log
        assert _manifest_on_disk(out)["videos"] == {}
        assert not (out / archiver.ARCHIVE_FILENAME).exists()


def test_download_interrupt_keeps_only_completed_records(folder: Path) -> None:
    def fake_download(options: dict, video_id: str) -> int:
        if video_id == "interrupted":
            raise KeyboardInterrupt
        return _finish_download(options, video_id)

    status, log = _PlaylistRun([_entry("ok"), _entry("interrupted")], download=fake_download).run(folder)
    assert status == 130
    assert "[STOP] Run interrupted" in log and "Not processed:  1" in log
    assert set(_manifest_on_disk(folder)["videos"]) == {"ok"}
    assert archiver._read_archived_ids(folder / archiver.ARCHIVE_FILENAME) == {"ok"}


def test_interrupted_manifest_publication_is_reported_as_conflict(folder: Path) -> None:
    _write_manifest(folder)
    playlist = _PlaylistRun([_entry("video")])
    with patch.object(archiver, "_write_manifest", side_effect=KeyboardInterrupt):
        status, log = playlist.run(folder)
    assert status == 130 and "Saved:" not in log
    assert _manifest_on_disk(folder)["videos"] == {}
    assert archiver._read_archived_ids(folder / archiver.ARCHIVE_FILENAME) == {"video"}
    assert (folder / "01 - video.opus").is_file()
    before = _snapshot(folder)

    next_run = _PlaylistRun([_entry("video")])
    status, log = next_run.run(folder)
    assert status == 1
    assert "No manifest entry or known file" in log and "No manifest mapping" in log
    assert not next_run.attempts and _snapshot(folder) == before


def test_manifest_publication_is_atomic(folder: Path) -> None:
    _write_manifest(folder)
    old = _snapshot(folder)
    runtime = folder / archiver.RUNTIME_TEMP_DIRECTORY
    assert not list(runtime.iterdir())
    with patch.object(archiver.os, "replace", side_effect=OSError("simulated publication failure")):
        try:
            _write_manifest(folder, {"added": {"local_number": 1, "filename": "01 - Track.opus"}})
        except OSError as error:
            assert "publication failure" in str(error)
        else:
            raise AssertionError("Expected failed manifest publication")
    assert _snapshot(folder) == old


def test_manifest_rejects_ambiguous_or_unknown_state(folder: Path) -> None:
    path = folder / archiver.MANIFEST_FILENAME
    path.write_text(json.dumps({**_manifest(), "unexpected": True}), encoding="utf-8")
    _fail_with("manifest root", lambda: archiver._inspect_collection(folder))

    record = {"local_number": 1, "filename": "01 - Track.opus"}
    _write_manifest(folder, {"a": record, "b": record})
    _fail_with("Duplicate local number", lambda: archiver._inspect_collection(folder))

    path.unlink()
    _audio(folder, "01 - Track.opus")
    _fail_with("Existing collection has no manifest", lambda: archiver._inspect_collection(folder))


def test_7z_contains_collection_state_and_does_not_overwrite(folder: Path) -> None:
    _write_existing(folder, {"video": (1, "01 - Track.opus")})
    real_7z = archiver.py7zr.SevenZipFile
    with patch.object(archiver.py7zr, "SevenZipFile", wraps=real_7z) as write_7z:
        archive_path = archiver.create_zip(folder, zip_name="collection")
    assert archive_path is not None
    assert write_7z.call_args.kwargs["filters"] == [{"id": archiver.py7zr.FILTER_COPY}]
    with real_7z(archive_path, "r") as archive:
        assert set(archive.getnames()) == {"01 - Track.opus", archiver.ARCHIVE_FILENAME, archiver.MANIFEST_FILENAME}
    original = archive_path.read_bytes()
    assert archiver.create_zip(folder, zip_name="collection") is None
    assert archive_path.read_bytes() == original
    with patch.object(archiver, "datetime", SimpleNamespace(now=lambda: datetime(2000, 1, 2, 3, 4))):
        first = archiver.create_zip(folder, playlist_title="Collection")
        second = archiver.create_zip(folder, playlist_title="Collection")
    assert first and first.name == "Collection_2000-01-02_0304.7z"
    assert second and second.name == "Collection_2000-01-02_0304_2.7z"


def test_7z_requires_both_state_files_and_skips_an_existing_snapshot(folder: Path) -> None:
    assert archiver.create_zip(folder, zip_name="fixture") is None
    _write_manifest(folder)
    assert archiver.create_zip(folder, zip_name="fixture") is None
    _write_existing(folder, {"video": (1, "01 - Track.opus")})
    snapshot = folder / "existing.7z"
    snapshot.write_bytes(b"existing")
    runtime = folder / archiver.RUNTIME_TEMP_DIRECTORY
    (runtime / "interrupted-cache").write_bytes(b"leftover")
    with patch.object(archiver, "create_zip") as create:
        status, log = _PlaylistRun([_entry("video")]).run(folder, create_archive=True)
    assert status == 0
    assert "Cleared temporary files" in log and "[ZIP] Skipped" in log
    create.assert_not_called()
    assert snapshot.read_bytes() == b"existing"
    assert not runtime.exists()


def test_failed_hd_cover_keeps_existing_audio_and_thumbnail(folder: Path) -> None:
    media = _audio(folder, "01 - Track.opus")
    original = media.read_bytes()
    video = {"duration": 8, "formats": [{
        "url": "https://example.invalid/video", "vcodec": "h264", "acodec": "none", "height": 720,
    }]}

    def extract_frame(_url: str, midpoint: int, output: Path, _headers: dict) -> bool:
        assert midpoint == 4
        output.write_bytes(b"fixture frame")
        return True

    def fail_embed(working_audio: Path, _image: Path) -> bool:
        assert working_audio != media
        working_audio.write_bytes(b"simulated partial edit")
        return False

    with (
        patch.object(archiver.yt_dlp, "YoutubeDL", return_value=contextlib.nullcontext(
            SimpleNamespace(extract_info=lambda _url, download: video),
        )),
        patch.object(archiver, "_extract_video_frame", side_effect=extract_frame),
        patch.object(archiver, "_replace_cover_art", side_effect=fail_embed) as embed,
    ):
        archiver._apply_video_frame_cover("https://example.invalid/video", folder, 1, "fixture")
    embed.assert_called_once()
    assert media.read_bytes() == original
    assert not list((folder / archiver.RUNTIME_TEMP_DIRECTORY).iterdir())


def test_unknown_cover_height_does_not_retry_the_download(folder: Path) -> None:
    stream_url = "https://example.invalid/720p"
    video = {"duration": 8, "formats": [
        {"url": "https://example.invalid/unknown", "vcodec": "h264", "acodec": "none", "height": None},
        {"url": stream_url, "vcodec": "h264", "acodec": "none", "height": 720},
    ]}
    playlist = _PlaylistRun([_entry("video")], cover_info=video)
    with patch.object(archiver, "_extract_video_frame", return_value=False) as extract:
        status, log = playlist.run(folder, use_video_cover=True)

    assert status == 0 and "Saved: 1 - video.opus" in log
    extract.assert_called_once_with(stream_url, 4, ANY, {})
    assert playlist.attempts == ["video"] and not playlist.waits
    assert _manifest_on_disk(folder)["videos"]["video"]["filename"] == "1 - video.opus"
    assert (folder / "1 - video.opus").read_bytes() == b"fixture download"


def test_repair_all_reconciles_every_kind_of_mismatch(folder: Path) -> None:
    _write_existing(folder, {
        "keep": (2, "02 - Keep.opus"), "missing-file": (9, "09 - Removed.opus"),
    })
    manifest = _manifest_on_disk(folder)
    (folder / "09 - Removed.opus").unlink()
    unmatched = _audio(folder, "07 - Missing Archive Row.opus")
    manifest["videos"]["not-archived"] = {"local_number": 7, "filename": unmatched.name}
    archiver._write_manifest(folder / archiver.MANIFEST_FILENAME, manifest)
    orphan = _audio(folder, "04 - No Mapping.opus")
    archive_path = folder / archiver.ARCHIVE_FILENAME
    kept = b"youtube keep\r\ngeneric leave-untouched\n"
    archive_path.write_bytes(kept + b"youtube missing-file\r\nyoutube unknown\nyoutube unknown")
    backup = folder / "snapshot.7z"
    backup.write_bytes(b"old snapshot")

    test = _PlaylistRun([_entry("keep"), _entry("missing-file")])
    status, log = test.run(folder, answers=["a", "y"], interactive=True)
    assert status == 0
    assert test.attempts == ["missing-file"]
    assert archive_path.read_bytes() == kept + b"youtube missing-file\n"
    new_manifest = _manifest_on_disk(folder)
    assert new_manifest["videos"]["keep"] == manifest["videos"]["keep"]
    assert new_manifest["videos"]["missing-file"]["local_number"] == 10
    assert new_manifest["last_removed_local_number"] == 9
    assert not unmatched.exists() and not orphan.exists()
    assert backup.read_bytes() == b"old snapshot"
    assert "[OK] Removed 4 items" in log
    assert "Video 'unknown': download archive entry" in log
    assert "'04 - No Mapping.opus': file '04 - No Mapping.opus'" in log
    assert not archiver._inspect_collection(folder).conflicts
    assert not (folder / archiver.RUNTIME_TEMP_DIRECTORY).exists()


def test_repair_keeps_higher_removed_number_for_dry_run_and_download(folder: Path) -> None:
    _write_existing(folder, {"keep": (2, "02 - Keep.opus"), "remove": (7, "07 - Removed.opus")})
    manifest = _manifest_on_disk(folder)
    manifest["last_removed_local_number"] = 12
    archiver._write_manifest(folder / archiver.MANIFEST_FILENAME, manifest)
    (folder / "07 - Removed.opus").unlink()

    repair = _PlaylistRun([_entry("keep")])
    status, _ = repair.run(folder, answers=["a", "y"], interactive=True)
    assert status == 0 and not repair.attempts
    del manifest["videos"]["remove"]
    assert _manifest_on_disk(folder) == manifest

    before = _snapshot(folder)
    test = _PlaylistRun([_entry("new")])
    status, log = test.run(folder, dry_run=True)
    assert status == 0 and "Would download: new (local #13)" in log
    assert not test.attempts and _snapshot(folder) == before

    status, _ = test.run(folder)
    assert status == 0 and test.attempts == ["new"]
    assert _manifest_on_disk(folder)["videos"]["new"]["local_number"] == 13


def test_ctrl_c_on_fifth_confirmation_does_not_apply_four_yes_answers(folder: Path) -> None:
    _write_manifest(folder)
    for number in range(1, 6):
        _audio(folder, f"{number:02} - Orphan.opus")
    before = _snapshot(folder)
    test = _PlaylistRun([_entry("online")])
    status, log = test.run(folder, answers=["i", "y", "y", "y", "y", KeyboardInterrupt], interactive=True)
    assert status == 130
    assert "Repair cancelled; no collection files were changed" in log
    assert _snapshot(folder) == before
    assert not test.attempts


def test_individual_repair_does_not_touch_declined_or_unmanaged_media(folder: Path) -> None:
    _write_manifest(folder)
    first = _audio(folder, "01 - Orphan.opus")
    second = _audio(folder, "02 - Orphan.opus")
    unmanaged = _audio(folder, "Unmanaged audio.opus")
    test = _PlaylistRun([_entry("online")])
    status, log = test.run(folder, answers=["i", "y", "n"], interactive=True)
    assert status == 1
    assert "[OK] Removed 1 item" in log and "2 collection conflicts remain" in log
    assert not first.exists() and second.is_file() and unmanaged.is_file()
    assert _manifest_on_disk(folder) == _manifest()
    assert not test.attempts


def test_repair_requires_confirmation_and_the_right_playlist(folder: Path) -> None:
    _write_manifest(folder)
    _audio(folder, "01 - Orphan.opus")
    before = _snapshot(folder)
    for interactive, dry_run, playlist_id, answers, expected in (
        (True, True, PLAYLIST_ID, [], "Dry run: no collection files were changed"),
        (False, False, PLAYLIST_ID, [], "Repair requires an interactive terminal"),
        (True, False, "wrong-playlist", [], "belongs to a different playlist"),
        (True, False, PLAYLIST_ID, ["a", ""], "Repair cancelled"),
    ):
        test = _PlaylistRun([_entry("online")], playlist_id=playlist_id)
        status, log = test.run(folder, interactive=interactive, dry_run=dry_run, answers=answers)
        assert status == 1 and expected in log
        assert not test.attempts and _snapshot(folder) == before
        if dry_run or not interactive:
            assert not test.analysis_options


def test_repair_recovers_from_interrupt_and_refuses_to_overwrite_a_new_file(folder: Path) -> None:
    media = _audio(folder, "03 - Unarchived.opus")
    _write_manifest(folder, {"not-archived": {"local_number": 3, "filename": media.name}})
    archive = folder / archiver.ARCHIVE_FILENAME
    archive.write_bytes(b"youtube without-mapping\r\n")
    before = _snapshot(folder)
    replace = archiver._replace_state_file

    def interrupt_after_writing(path: Path, content: bytes) -> None:
        replace(path, content)
        if path == archive:
            raise KeyboardInterrupt

    test = _PlaylistRun([_entry("online")])
    with patch.object(archiver, "_replace_state_file", side_effect=interrupt_after_writing):
        status, log = test.run(folder, answers=["a", "y"], interactive=True)
    assert status == 130 and "The next normal run will roll it back" in log
    assert not media.exists() and not archive.read_bytes()
    interrupted = _snapshot(folder)
    status, log = test.run(folder, dry_run=True)
    assert status == 1 and "interrupted repair needs recovery" in log
    assert _snapshot(folder) == interrupted

    media.write_bytes(b"new local file")
    status, log = test.run(folder)
    assert status == 1 and "Cannot restore repair without overwriting" in log
    assert media.read_bytes() == b"new local file"
    media.unlink()
    status, log = test.run(folder, answers=["q"], interactive=True)
    assert status == 1 and "Rolled back an interrupted collection repair" in log
    assert _snapshot(folder) == before
    assert not (folder / archiver.RUNTIME_TEMP_DIRECTORY).exists()


def test_preflight_honors_the_collection_lock(folder: Path) -> None:
    test = _PlaylistRun([_entry("online")])
    with archiver._lock_collection(folder, dry_run=False):
        status, log = test.run(folder, dry_run=True)
    assert status == 1 and "Another process is using this collection" in log
    assert not test.analysis_options


def main() -> None:
    """Run all tests with isolated temporary directories and report each name."""
    tests = [test for name, test in sorted(globals().items()) if name.startswith("test_")]
    for test in tests:
        with tempfile.TemporaryDirectory(prefix="vgm-archiver-test-") as directory:
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    test(Path(directory))
            except Exception:
                print(f"[FAIL] {test.__name__}", file=sys.stderr, flush=True)
                raise
        print(f"[OK] {test.__name__}")
    print(f"[OK] {len(tests)} project tests passed")


if __name__ == "__main__":
    main()
