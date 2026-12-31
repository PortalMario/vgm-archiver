"""Focused tests for stable local playlist numbering."""

import contextlib
import builtins
import io
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import main as download


def _manifest(records: dict[str, dict] | None = None) -> dict:
    return {
        "schema_version": download.MANIFEST_SCHEMA_VERSION,
        "playlist_id": "playlist-id",
        "number_width": 2,
        "videos": records or {},
    }


def _record(output_dir: Path, number: int) -> dict:
    filename = f"{number:02} - Track.opus"
    (output_dir / filename).write_bytes(b"audio")
    return {"local_number": number, "filename": filename}


def _assert_raises(error_pattern: str, callback: object) -> None:
    try:
        callback()
    except ValueError as error:
        assert error_pattern in str(error), error
        return
    raise AssertionError(f"Expected ValueError containing {error_pattern!r}")


def _run_cli(
    arguments: list[str],
    version_checks: list[bool] | None = None,
) -> tuple[dict[str, object], list[Path]]:
    """Run the CLI with mocked downloads and return its forwarded arguments."""
    calls: list[dict[str, object]] = []
    cleaned_output_dirs: list[Path] = []

    def fake_download_playlist(
        url: str,
        output_dir: Path,
        fmt: str,
        retries: int = download.MAX_RETRIES,
        cookies_from_browser: str | None = None,
        use_video_cover: bool = True,
        zip_name: str | None = None,
        create_archive: bool = False,
        dry_run: bool = False,
    ) -> int:
        calls.append({
            "url": url,
            "output_dir": output_dir,
            "fmt": fmt,
            "retries": retries,
            "cookies_from_browser": cookies_from_browser,
            "use_video_cover": use_video_cover,
            "zip_name": zip_name,
            "create_archive": create_archive,
            "dry_run": dry_run,
        })
        return 0

    def fake_check_ffmpeg() -> bool:
        return True

    def fake_confirm_yt_dlp_update() -> bool:
        if version_checks is not None:
            version_checks.append(True)
        return True

    def fake_remove_runtime_temp_dir(output_dir: Path) -> int:
        cleaned_output_dirs.append(output_dir)
        return 0

    original_argv = sys.argv
    original_check_ffmpeg = download.check_ffmpeg
    original_confirm_yt_dlp_update = download._confirm_yt_dlp_update
    original_download_playlist = download.download_playlist
    original_remove_runtime_temp_dir = download._remove_runtime_temp_dir
    download.check_ffmpeg = fake_check_ffmpeg
    download._confirm_yt_dlp_update = fake_confirm_yt_dlp_update
    download.download_playlist = fake_download_playlist
    download._remove_runtime_temp_dir = fake_remove_runtime_temp_dir
    sys.argv = ["main.py", *arguments]
    try:
        download.main()
    finally:
        sys.argv = original_argv
        download.check_ffmpeg = original_check_ffmpeg
        download._confirm_yt_dlp_update = original_confirm_yt_dlp_update
        download.download_playlist = original_download_playlist
        download._remove_runtime_temp_dir = original_remove_runtime_temp_dir

    assert len(calls) == 1
    return calls[0], cleaned_output_dirs


def _assert_cli_error(arguments: list[str]) -> None:
    """Assert that invalid CLI arguments exit before downloading."""
    def fake_check_ffmpeg() -> bool:
        return True

    def should_not_download(*args: object, **kwargs: object) -> None:
        raise AssertionError("Invalid CLI arguments must not start a download")

    original_argv = sys.argv
    original_check_ffmpeg = download.check_ffmpeg
    original_download_playlist = download.download_playlist
    download.check_ffmpeg = fake_check_ffmpeg
    download.download_playlist = should_not_download
    sys.argv = ["main.py", *arguments]
    try:
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                download.main()
        except SystemExit as error:
            assert error.code == 2
        else:
            raise AssertionError("Expected invalid CLI arguments to exit with code 2")
    finally:
        sys.argv = original_argv
        download.check_ffmpeg = original_check_ffmpeg
        download.download_playlist = original_download_playlist


def test_reordered_playlist_does_not_change_manifest(output_dir: Path) -> None:
    legacy_filename = "02 - Legacy Track [legacy-id].opus"
    existing_filename = "05 - Existing Track.opus"
    (output_dir / legacy_filename).write_bytes(b"legacy")
    (output_dir / existing_filename).write_bytes(b"existing")
    archive_path = output_dir / download.ARCHIVE_FILENAME
    archive_path.write_text("youtube legacy-id\nyoutube existing-id\n", encoding="utf-8")
    download._write_manifest(output_dir / download.MANIFEST_FILENAME, _manifest({
        "legacy-id": {"local_number": 2, "filename": legacy_filename},
        "existing-id": {"local_number": 5, "filename": existing_filename},
    }))
    downloaded_ids: list[str] = []

    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        del options
        yield SimpleNamespace(extract_info=lambda url, download: {
            "id": "playlist-id",
            "title": "Playlist",
            "entries": [
                {"id": "existing-id", "title": "Existing Track", "url": "existing-id"},
                {"id": "legacy-id", "title": "Legacy Track", "url": "legacy-id"},
                {"id": "new-id", "title": "New Track", "url": "new-id"},
            ],
        })

    def fake_download_single_video(
        url: str,
        opts: dict,
        index: int,
        index_width: int,
        max_retries: int,
        output_dir: Path | None = None,
        video_id: str = "",
        use_video_cover: bool = True,
    ) -> tuple[bool, str, Path | None]:
        del url, opts, max_retries, use_video_cover
        assert output_dir is not None
        assert (video_id, index, index_width) == ("new-id", 6, 2)
        output_path = output_dir / "06 - New Track.opus"
        output_path.write_bytes(b"new")
        with archive_path.open("a", encoding="utf-8") as archive:
            archive.write("youtube new-id\n")
        downloaded_ids.append(video_id)
        return True, "", output_path

    original_youtube_dl = download.yt_dlp.YoutubeDL
    original_download_single_video = download.download_single_video
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    download.download_single_video = fake_download_single_video
    try:
        assert download.download_playlist(
            "https://example.invalid/playlist",
            output_dir,
            "opus",
            create_archive=False,
            use_video_cover=False,
        ) == 0
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download.download_single_video = original_download_single_video
        download._remove_runtime_temp_dir(output_dir)

    manifest = download._load_manifest(output_dir / download.MANIFEST_FILENAME, "playlist-id")
    assert downloaded_ids == ["new-id"]
    assert manifest["videos"]["legacy-id"] == {"local_number": 2, "filename": legacy_filename}
    assert manifest["videos"]["existing-id"] == {"local_number": 5, "filename": existing_filename}
    assert manifest["videos"]["new-id"]["local_number"] == 6
    assert manifest["videos"]["new-id"]["filename"] == "06 - New Track.opus"


def test_manifest_file_missing_is_a_conflict(output_dir: Path) -> None:
    manifest = _manifest({"missing": {"local_number": 1, "filename": "01 - Track.opus"}})
    _assert_raises("missing", lambda: download._validate_manifest_files(manifest, output_dir))


def test_local_file_missing_from_manifest_is_a_conflict(output_dir: Path) -> None:
    _record(output_dir, 1)
    _assert_raises("missing from manifest", lambda: download._validate_manifest_files(_manifest(), output_dir))


def test_duplicate_visible_number_is_a_conflict(output_dir: Path) -> None:
    manifest = _manifest({"first": _record(output_dir, 1), "second": _record(output_dir, 1)})
    _assert_raises("Duplicate local number", lambda: download._validate_manifest_files(manifest, output_dir))


def test_atomic_manifest_write_uses_runtime_temporary_file(output_dir: Path) -> None:
    manifest_path = output_dir / download.MANIFEST_FILENAME
    download._write_manifest(manifest_path, _manifest())
    assert manifest_path.is_file()
    runtime_dir = output_dir / download.RUNTIME_TEMP_DIRECTORY
    assert not list(runtime_dir.glob(f"{manifest_path.name}.tmp"))


def test_manifest_write_failure_preserves_existing_manifest(output_dir: Path) -> None:
    manifest_path = output_dir / download.MANIFEST_FILENAME
    manifest_path.write_text("{\"previous\": true}\n", encoding="utf-8")

    def fail_replace(source: Path, destination: Path) -> None:
        del source, destination
        raise OSError("simulated publication failure")

    original_replace = download.os.replace
    download.os.replace = fail_replace
    try:
        try:
            download._write_manifest(manifest_path, _manifest())
        except OSError as error:
            assert "publication failure" in str(error)
        else:
            raise AssertionError("Expected manifest publication to fail")
    finally:
        download.os.replace = original_replace

    assert manifest_path.read_text(encoding="utf-8") == "{\"previous\": true}\n"
    download._remove_runtime_temp_dir(output_dir)


def test_7z_creation_is_atomic_and_never_overwrites(output_dir: Path) -> None:
    (output_dir / "01 - Track.opus").write_bytes(b"audio")
    (output_dir / download.ARCHIVE_FILENAME).write_text("youtube id\n")
    download._write_manifest(output_dir / download.MANIFEST_FILENAME, _manifest({"id": {
        "local_number": 1,
        "filename": "01 - Track.opus",
    }}))
    captured_filters: list[object] = []
    original_7z_file = download.py7zr.SevenZipFile

    def capture_7z_file(*args: object, **kwargs: object) -> object:
        captured_filters.append(kwargs["filters"])
        return original_7z_file(*args, **kwargs)

    download.py7zr.SevenZipFile = capture_7z_file
    try:
        archive_path = download.create_zip(output_dir, zip_name="collection")
    finally:
        download.py7zr.SevenZipFile = original_7z_file

    assert archive_path is not None
    with download.py7zr.SevenZipFile(str(archive_path), mode="r") as archive:
        assert {
            "01 - Track.opus",
            download.ARCHIVE_FILENAME,
            download.MANIFEST_FILENAME,
        } <= set(archive.getnames())
    assert captured_filters == [[{"id": download.py7zr.FILTER_COPY}]]
    original_archive = archive_path.read_bytes()
    assert not list((output_dir / download.RUNTIME_TEMP_DIRECTORY).glob(".tmp_archive_*.7z"))
    assert download.create_zip(output_dir, zip_name="collection") is None
    assert archive_path.read_bytes() == original_archive


def test_7z_requires_manifest_and_yt_dlp_archive(output_dir: Path) -> None:
    (output_dir / "01 - Track.opus").write_bytes(b"audio")
    assert download.create_zip(output_dir, zip_name="collection") is None
    (output_dir / download.ARCHIVE_FILENAME).write_text("youtube id\n", encoding="utf-8")
    assert download.create_zip(output_dir, zip_name="collection") is None
    (output_dir / download.ARCHIVE_FILENAME).unlink()
    download._write_manifest(output_dir / download.MANIFEST_FILENAME, _manifest({"id": {
        "local_number": 1,
        "filename": "01 - Track.opus",
    }}))
    assert download.create_zip(output_dir, zip_name="collection") is None


def test_default_7z_name_uses_a_unique_suffix_on_collision(output_dir: Path) -> None:
    (output_dir / "01 - Track.opus").write_bytes(b"audio")
    (output_dir / download.ARCHIVE_FILENAME).write_text("youtube id\n", encoding="utf-8")
    download._write_manifest(output_dir / download.MANIFEST_FILENAME, _manifest({"id": {
        "local_number": 1,
        "filename": "01 - Track.opus",
    }}))
    original_datetime = download.datetime
    download.datetime = SimpleNamespace(now=lambda: original_datetime(2026, 1, 2, 3, 4))
    try:
        first_archive = download.create_zip(output_dir, playlist_title="collection")
        second_archive = download.create_zip(output_dir, playlist_title="collection")
    finally:
        download.datetime = original_datetime

    assert first_archive is not None
    assert second_archive is not None
    assert first_archive.name == "collection_2026-01-02_0304.7z"
    assert second_archive.name == "collection_2026-01-02_0304_2.7z"


def test_existing_7z_skips_archiving_without_downloads(output_dir: Path) -> None:
    media_path = output_dir / "01 - Track.opus"
    media_path.write_bytes(b"audio")
    archive_path = output_dir / download.ARCHIVE_FILENAME
    archive_path.write_text("youtube video-id\n", encoding="utf-8")
    download._write_manifest(output_dir / download.MANIFEST_FILENAME, _manifest({"video-id": {
        "local_number": 1,
        "filename": media_path.name,
    }}))
    (output_dir / "existing.7z").write_bytes(b"archive")

    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        del options
        yield SimpleNamespace(extract_info=lambda url, download: {
            "id": "playlist-id",
            "title": "Playlist",
            "entries": [{"id": "video-id", "title": "Track", "url": "video-id"}],
        })

    def should_not_create_zip(
        output_dir: Path,
        zip_name: str | None = None,
        playlist_title: str = "download",
    ) -> Path | None:
        del output_dir, zip_name, playlist_title
        raise AssertionError("Existing 7z must skip archive creation without downloads")

    original_youtube_dl = download.yt_dlp.YoutubeDL
    original_create_zip = download.create_zip
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    download.create_zip = should_not_create_zip
    try:
        assert download.download_playlist(
            "https://example.invalid/playlist",
            output_dir,
            "opus",
            create_archive=True,
        ) == 0
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download.create_zip = original_create_zip
        download._remove_runtime_temp_dir(output_dir)


def test_cover_processing_failure_keeps_the_existing_thumbnail(output_dir: Path) -> None:
    audio_path = output_dir / "01 - Track.opus"
    audio_path.write_bytes(b"existing thumbnail")

    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        yield SimpleNamespace(extract_info=lambda url, download: {
            "duration": 1,
            "formats": [{"url": "https://example.invalid/video", "vcodec": "h264", "acodec": "none", "height": 720}],
        })

    def fake_extract(video_url: str, midpoint: int, frame_path: Path, http_headers: dict) -> bool:
        frame_path.write_bytes(b"frame" * 300)
        return True

    def fail_replace_cover(audio_path: Path, image_path: Path) -> bool:
        del image_path
        audio_path.write_bytes(b"failed replacement")
        return False

    original_youtube_dl = download.yt_dlp.YoutubeDL
    original_extract = download._extract_video_frame
    original_replace_cover = download._replace_cover_art
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    download._extract_video_frame = fake_extract
    download._replace_cover_art = fail_replace_cover
    try:
        download._apply_video_frame_cover("https://example.invalid/video", output_dir, 1, "video-id")
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download._extract_video_frame = original_extract
        download._replace_cover_art = original_replace_cover

    assert audio_path.read_bytes() == b"existing thumbnail"
    runtime_dir = output_dir / download.RUNTIME_TEMP_DIRECTORY
    assert not list(runtime_dir.glob(".tmp_cover_audio_*"))
    assert not list(runtime_dir.glob(".tmp_cover_*"))


def test_interrupted_runtime_directory_is_cleaned_before_downloads(output_dir: Path) -> None:
    media_path = output_dir / "01 - Track.opus"
    media_path.write_bytes(b"audio")
    archive_path = output_dir / download.ARCHIVE_FILENAME
    archive_path.write_text("youtube video-id\n", encoding="utf-8")
    manifest_path = output_dir / download.MANIFEST_FILENAME
    download._write_manifest(manifest_path, _manifest({"video-id": {
        "local_number": 1,
        "filename": media_path.name,
    }}))
    download._remove_runtime_temp_dir(output_dir)
    runtime_dir = output_dir / download.RUNTIME_TEMP_DIRECTORY
    runtime_dir.mkdir()
    (runtime_dir / "dependency-cache").write_bytes(b"temporary")

    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        del options
        yield SimpleNamespace(extract_info=lambda url, download: {
            "id": "playlist-id",
            "title": "Playlist",
            "entries": [{"id": "video-id", "title": "Track", "url": "video-id"}],
        })

    original_youtube_dl = download.yt_dlp.YoutubeDL
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    try:
        assert download.download_playlist(
            "https://example.invalid/playlist",
            output_dir,
            "opus",
            create_archive=False,
        ) == 0
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl

    assert not (runtime_dir / "dependency-cache").exists()
    assert media_path.read_bytes() == b"audio"
    assert archive_path.read_text(encoding="utf-8") == "youtube video-id\n"
    assert manifest_path.is_file()
    download._remove_runtime_temp_dir(output_dir)


def test_empty_collection_starts_at_one(output_dir: Path) -> None:
    assert download._next_local_number(_manifest()) == 1


def test_manifest_rejects_a_different_playlist(output_dir: Path) -> None:
    manifest_path = output_dir / download.MANIFEST_FILENAME
    download._write_manifest(manifest_path, _manifest())
    _assert_raises("different playlist", lambda: download._load_manifest(manifest_path, "other-playlist"))


def test_unmanaged_media_name_is_a_conflict(output_dir: Path) -> None:
    (output_dir / "old track.opus").write_bytes(b"audio")
    _assert_raises("Unmanaged media filename", lambda: download._validate_manifest_files(_manifest(), output_dir))


def test_new_media_template_omits_the_video_id(output_dir: Path) -> None:
    options = download.build_yt_dlp_opts(output_dir, output_dir / download.ARCHIVE_FILENAME, "opus")
    assert "%(id)s" not in options["outtmpl"]
    assert options["paths"]["temp"] == str(output_dir / download.RUNTIME_TEMP_DIRECTORY)


def test_format_presets_configure_expected_audio_processing(output_dir: Path) -> None:
    expected_codecs = {
        "opus": ("opus", None),
        "best": ("best", None),
        "mp3": ("mp3", "320"),
        "flac": ("flac", "0"),
        "wav": ("wav", "0"),
    }

    assert set(expected_codecs) == set(download.FORMAT_PRESETS)
    for fmt, (codec, quality) in expected_codecs.items():
        options = download.build_yt_dlp_opts(
            output_dir,
            output_dir / download.ARCHIVE_FILENAME,
            fmt,
        )
        audio_processors = [
            processor for processor in options["postprocessors"]
            if processor["key"] == "FFmpegExtractAudio"
        ]
        assert len(audio_processors) == 1
        audio_processor = audio_processors[0]
        assert audio_processor["preferredcodec"] == codec
        assert options["download_archive"] == str(output_dir / download.ARCHIVE_FILENAME)
        assert options["retries"] == options["fragment_retries"] == 0
        assert options["writethumbnail"] is (fmt != "wav")
        if quality is None:
            assert "preferredquality" not in audio_processor
        else:
            assert audio_processor["preferredquality"] == quality
        postprocessor_keys = {processor["key"] for processor in options["postprocessors"]}
        if fmt == "wav":
            assert "EmbedThumbnail" not in postprocessor_keys
        else:
            assert "EmbedThumbnail" in postprocessor_keys

    opus_options = download.build_yt_dlp_opts(
        output_dir,
        output_dir / download.ARCHIVE_FILENAME,
        "opus",
    )
    assert opus_options["format"] == "bestaudio[acodec=opus]/bestaudio/best"
    assert opus_options["retries"] == 0
    assert opus_options["fragment_retries"] == 0

    wav_options = download.build_yt_dlp_opts(
        output_dir,
        output_dir / download.ARCHIVE_FILENAME,
        "wav",
    )
    assert wav_options["writethumbnail"] is False
    assert {processor["key"] for processor in wav_options["postprocessors"]} == {
        "FFmpegExtractAudio",
        "FFmpegMetadata",
    }


def test_cli_forwards_defaults(output_dir: Path) -> None:
    url = "https://example.invalid/playlist"
    arguments, cleaned_output_dirs = _run_cli([url])

    assert arguments == {
        "url": url,
        "output_dir": Path("./downloads").resolve(),
        "fmt": "opus",
        "retries": download.MAX_RETRIES,
        "cookies_from_browser": None,
        "use_video_cover": True,
        "zip_name": None,
        "create_archive": True,
        "dry_run": False,
    }
    assert cleaned_output_dirs == [Path("./downloads").resolve()]


def test_cli_forwards_format_and_output_alias(output_dir: Path) -> None:
    url = "https://example.invalid/playlist"
    custom_output = output_dir / "collection"

    arguments, _ = _run_cli(["-f", "mp3", "--output", str(custom_output), url])
    assert arguments["fmt"] == "mp3"
    assert arguments["output_dir"] == custom_output.resolve()


def test_cli_forwards_optional_values_and_switches(output_dir: Path) -> None:
    url = "https://example.invalid/playlist"
    custom_output = output_dir / "collection"

    arguments, _ = _run_cli([
        "--retries", "3",
        "--cookies-from-browser", "firefox",
        "--output", str(custom_output),
        url,
    ])
    assert arguments["retries"] == 3
    assert arguments["cookies_from_browser"] == "firefox"
    assert arguments["output_dir"] == custom_output.resolve()

    arguments, _ = _run_cli(["--no-video-cover", "--no-zip", url])
    assert arguments["use_video_cover"] is False
    assert arguments["create_archive"] is False

    arguments, _ = _run_cli(["--no-zip", "--zip-name", "collection", url])
    assert arguments["zip_name"] == "collection"
    assert arguments["create_archive"] is False

    arguments, cleaned_output_dirs = _run_cli(["--dry-run", url])
    assert arguments["dry_run"] is True
    assert arguments["create_archive"] is False
    assert not cleaned_output_dirs


def test_cli_skips_yt_dlp_version_check(output_dir: Path) -> None:
    url = "https://example.invalid/playlist"
    version_checks: list[bool] = []

    _run_cli(["--skip-version-check", url], version_checks)
    assert not version_checks

    _run_cli([url], version_checks)
    assert version_checks == [True]


def test_yt_dlp_update_confirmation_allows_noninteractive_runs(output_dir: Path) -> None:
    def fake_available_yt_dlp_update() -> str:
        return "2030.01.01"

    def answer_yes(prompt: str) -> str:
        return "yes"

    def answer_no(prompt: str) -> str:
        return "no"

    original_available_yt_dlp_update = download._available_yt_dlp_update
    original_input = builtins.input
    original_stdin = sys.stdin
    download._available_yt_dlp_update = fake_available_yt_dlp_update
    try:
        sys.stdin = SimpleNamespace(isatty=lambda: True)
        builtins.input = answer_yes
        with contextlib.redirect_stdout(io.StringIO()):
            assert download._confirm_yt_dlp_update()

        builtins.input = answer_no
        with contextlib.redirect_stdout(io.StringIO()):
            assert not download._confirm_yt_dlp_update()

        sys.stdin = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()):
            assert download._confirm_yt_dlp_update()
    finally:
        download._available_yt_dlp_update = original_available_yt_dlp_update
        builtins.input = original_input
        sys.stdin = original_stdin


def test_cli_rejects_missing_or_invalid_arguments(output_dir: Path) -> None:
    url = "https://example.invalid/playlist"
    _assert_cli_error([])
    _assert_cli_error(["--format", "invalid", url])
    _assert_cli_error(["--cookies-from-browser", "invalid", url])
    _assert_cli_error(["--retries", "0", url])


def test_clean_url_removes_shell_escapes_and_tracking(output_dir: Path) -> None:
    assert download.clean_url(r"https://example.invalid/playlist\?list=playlist-id\&si=tracking") == "https://example.invalid/playlist?list=playlist-id"


def test_dry_run_does_not_create_collection_state(output_dir: Path) -> None:
    # Simulate yt-dlp locally; tests never use a real playlist or network request.
    analysis_options: list[dict] = []

    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        analysis_options.append(options)
        yield SimpleNamespace(extract_info=lambda url, download: {
            "id": "playlist-id",
            "title": "Playlist",
            "entries": [{"id": "new-id", "title": "New Track", "url": "new-id"}],
        })

    def should_not_download(
        url: str,
        opts: dict,
        index: int,
        index_width: int,
        max_retries: int,
        output_dir: Path | None = None,
        video_id: str = "",
        use_video_cover: bool = True,
    ) -> tuple[bool, str, Path | None]:
        del url, opts, index, index_width, max_retries, output_dir, video_id, use_video_cover
        raise AssertionError("Dry run must not start a download")

    original_youtube_dl = download.yt_dlp.YoutubeDL
    original_download_single_video = download.download_single_video
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    download.download_single_video = should_not_download
    try:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            assert download.download_playlist(
                "https://example.invalid/playlist",
                output_dir,
                "opus",
                create_archive=False,
                dry_run=True,
            ) == 0
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download.download_single_video = original_download_single_video

    assert not (output_dir / download.MANIFEST_FILENAME).exists()
    assert not (output_dir / download.ARCHIVE_FILENAME).exists()
    assert download._media_files(output_dir) == []
    assert not (output_dir / download.RUNTIME_TEMP_DIRECTORY).exists()
    assert analysis_options[0]["writethumbnail"] is False
    assert analysis_options[0]["write_all_thumbnails"] is False
    assert analysis_options[0]["postprocessors"] == []
    summary = stdout.getvalue().split("DRY-RUN SUMMARY", 1)[1]
    assert "Would download: 1" in summary
    assert "Downloaded:     0" in summary


def test_manifest_schema_rejects_unknown_root_fields(output_dir: Path) -> None:
    manifest_path = output_dir / download.MANIFEST_FILENAME
    invalid_manifest = _manifest()
    invalid_manifest["unexpected"] = True
    manifest_path.write_text(json.dumps(invalid_manifest), encoding="utf-8")

    _assert_raises("manifest root", lambda: download._load_manifest(manifest_path, "playlist-id"))


def test_manifest_record_requires_an_archive_entry(output_dir: Path) -> None:
    manifest = _manifest({"video-id": _record(output_dir, 1)})

    _assert_raises(
        "missing from yt-dlp archive",
        lambda: download._validate_collection_state(manifest, output_dir, set()),
    )


def test_archive_entry_requires_a_manifest_record(output_dir: Path) -> None:
    _assert_raises(
        "missing from manifest",
        lambda: download._validate_collection_state(_manifest(), output_dir, {"video-id"}),
    )


def test_exhausted_retries_are_summarized_without_reserving_a_local_number(output_dir: Path) -> None:
    playlist = {
        "id": "playlist-id",
        "title": "Playlist",
        "entries": [
            {"id": "failed-id", "title": "Fails", "url": "failed-id"},
            {"id": "complete-id", "title": "Completes", "url": "complete-id"},
        ],
    }
    failed_ids = {"failed-id"}
    attempts: list[str] = []
    waits: list[int] = []
    archive_path = output_dir / download.ARCHIVE_FILENAME
    error_prefix = "A repeated transport error prevented the download. " * 4

    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        if "download_archive" not in options:
            yield SimpleNamespace(extract_info=lambda url, download: playlist)
            return

        def fake_download(urls: list[str]) -> int:
            video_id = urls[0].rsplit("=", 1)[-1]
            attempts.append(video_id)
            logger = options["logger"]
            logger.debug("[download] Raw yt-dlp status")
            options["progress_hooks"][0]({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 2})
            if video_id in failed_ids:
                logger.warning("Repeated extractor warning")
                logger.error(f"ERROR: {error_prefix}\nDetails for attempt {len(attempts)}.")
                return 1

            output_path = Path(options["outtmpl"] % {"title": video_id, "ext": "opus"})
            output_path.write_bytes(b"audio")
            with archive_path.open("a", encoding="utf-8") as archive:
                archive.write(f"youtube {video_id}\n")
            return 0

        yield SimpleNamespace(download=fake_download)

    original_youtube_dl = download.yt_dlp.YoutubeDL
    original_sleep = download.time.sleep
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    download.time.sleep = waits.append
    try:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            assert download.download_playlist(
                "https://example.invalid/playlist",
                output_dir,
                "opus",
                retries=3,
                create_archive=False,
                use_video_cover=False,
            ) == 1
        assert attempts == ["failed-id", "failed-id", "failed-id", "complete-id"]
        assert waits == [5, 10]
        log = stdout.getvalue()
        assert log.count("Repeated extractor warning") == 1
        assert "Raw yt-dlp status" not in log
        assert "\r" not in log
        assert "[OK] [2/2] Saved: 1 - complete-id.opus" in log
        assert log.count("[WAIT]") == 2
        summary = log.split("[INFO] SUMMARY", 1)[1]
        assert "Downloaded:     1" in summary
        assert "Failed:         1" in summary
        assert "FAILED VIDEOS:" in summary
        assert "Fails (https://www.youtube.com/watch?v=failed-id)" in summary
        assert f"Error: {error_prefix}Details for attempt 3." in summary
        first_manifest = download._load_manifest(output_dir / download.MANIFEST_FILENAME, "playlist-id")
        assert first_manifest["videos"]["complete-id"]["local_number"] == 1
        assert "failed-id" not in first_manifest["videos"]

        failed_ids.clear()
        assert download.download_playlist(
            "https://example.invalid/playlist",
            output_dir,
            "opus",
            create_archive=False,
            use_video_cover=False,
        ) == 0
        final_manifest = download._load_manifest(output_dir / download.MANIFEST_FILENAME, "playlist-id")
        assert final_manifest["videos"]["failed-id"]["local_number"] == 2
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download.time.sleep = original_sleep
        download._remove_runtime_temp_dir(output_dir)


def test_download_single_video_requires_media_output(output_dir: Path) -> None:
    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        del options
        yield SimpleNamespace(download=lambda urls: 0)

    original_youtube_dl = download.yt_dlp.YoutubeDL
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    try:
        success, error, output_path = download.download_single_video(
            "https://example.invalid/video",
            download.build_yt_dlp_opts(output_dir, output_dir / download.ARCHIVE_FILENAME, "opus"),
            index=1,
            index_width=2,
            max_retries=1,
            output_dir=output_dir,
            video_id="video-id",
            use_video_cover=False,
        )
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl

    assert not success
    assert "without creating an audio file" in error
    assert output_path is None


def test_download_requires_archive_entry_before_manifest_write(output_dir: Path) -> None:
    playlist = {
        "id": "playlist-id",
        "title": "Playlist",
        "entries": [{"id": "video-id", "title": "Track", "url": "video-id"}],
    }

    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        yield SimpleNamespace(extract_info=lambda url, download: playlist)

    def fake_download_single_video(
        url: str,
        opts: dict,
        index: int,
        index_width: int,
        max_retries: int,
        output_dir: Path | None = None,
        video_id: str = "",
        use_video_cover: bool = True,
    ) -> tuple[bool, str, Path | None]:
        del url, opts, max_retries, video_id, use_video_cover
        assert output_dir is not None
        output_path = output_dir / f"{str(index).zfill(index_width)} - Track.opus"
        output_path.write_bytes(b"audio")
        return True, "", output_path

    original_youtube_dl = download.yt_dlp.YoutubeDL
    original_download_single_video = download.download_single_video
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    download.download_single_video = fake_download_single_video
    try:
        assert download.download_playlist(
            "https://example.invalid/playlist",
            output_dir,
            "opus",
            create_archive=False,
            use_video_cover=False,
        ) == 1
        manifest = download._load_manifest(output_dir / download.MANIFEST_FILENAME, "playlist-id")
        assert manifest["videos"] == {}
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download.download_single_video = original_download_single_video
        download._remove_runtime_temp_dir(output_dir)


def test_interrupt_keeps_completed_entries_and_leaves_later_video_unmarked(output_dir: Path) -> None:
    playlist = {
        "id": "playlist-id",
        "title": "Playlist",
        "entries": [
            {"id": "complete-id", "title": "Complete", "url": "complete-id"},
            {"id": "interrupted-id", "title": "Interrupted", "url": "interrupted-id"},
        ],
    }
    archive_path = output_dir / download.ARCHIVE_FILENAME

    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        del options
        yield SimpleNamespace(extract_info=lambda url, download: playlist)

    def fake_download_single_video(
        url: str,
        opts: dict,
        index: int,
        index_width: int,
        max_retries: int,
        output_dir: Path | None = None,
        video_id: str = "",
        use_video_cover: bool = True,
    ) -> tuple[bool, str, Path | None]:
        del url, opts, max_retries, use_video_cover
        if video_id == "interrupted-id":
            raise KeyboardInterrupt
        assert output_dir is not None
        output_path = output_dir / f"{str(index).zfill(index_width)} - Complete.opus"
        output_path.write_bytes(b"audio")
        archive_path.write_text("youtube complete-id\n", encoding="utf-8")
        return True, "", output_path

    original_youtube_dl = download.yt_dlp.YoutubeDL
    original_download_single_video = download.download_single_video
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    download.download_single_video = fake_download_single_video
    try:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            assert download.download_playlist(
                "https://example.invalid/playlist",
                output_dir,
                "opus",
                create_archive=False,
                use_video_cover=False,
            ) == 130
        assert "[STOP] Run interrupted" in stdout.getvalue()
        assert "Not processed:  1" in stdout.getvalue()
        manifest = download._load_manifest(output_dir / download.MANIFEST_FILENAME, "playlist-id")
        assert set(manifest["videos"]) == {"complete-id"}
        assert download._read_archived_ids(archive_path) == {"complete-id"}
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download.download_single_video = original_download_single_video
        download._remove_runtime_temp_dir(output_dir)


def test_dry_run_preserves_an_existing_collection(output_dir: Path) -> None:
    media_path = output_dir / "01 - Track.opus"
    media_path.write_bytes(b"audio")
    archive_path = output_dir / download.ARCHIVE_FILENAME
    archive_path.write_text("youtube video-id\n", encoding="utf-8")
    manifest_path = output_dir / download.MANIFEST_FILENAME
    download._write_manifest(manifest_path, _manifest({"video-id": {
        "local_number": 1,
        "filename": media_path.name,
    }}))
    download._remove_runtime_temp_dir(output_dir)
    runtime_dir = output_dir / download.RUNTIME_TEMP_DIRECTORY
    runtime_dir.mkdir()
    runtime_sentinel = runtime_dir / "existing-runtime-state"
    runtime_sentinel.write_bytes(b"temporary")
    before = {
        path.name: path.read_bytes()
        for path in (media_path, archive_path, manifest_path)
    }

    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        yield SimpleNamespace(extract_info=lambda url, download: {
            "id": "playlist-id",
            "title": "Playlist",
            "entries": [{"id": "video-id", "title": "Track", "url": "video-id"}],
        })

    def should_not_download(
        url: str,
        opts: dict,
        index: int,
        index_width: int,
        max_retries: int,
        output_dir: Path | None = None,
        video_id: str = "",
        use_video_cover: bool = True,
    ) -> tuple[bool, str, Path | None]:
        del url, opts, index, index_width, max_retries, output_dir, video_id, use_video_cover
        raise AssertionError("Dry run must not start a download")

    original_youtube_dl = download.yt_dlp.YoutubeDL
    original_download_single_video = download.download_single_video
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    download.download_single_video = should_not_download
    try:
        assert download.download_playlist(
            "https://example.invalid/playlist",
            output_dir,
            "opus",
            create_archive=False,
            dry_run=True,
        ) == 0
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download.download_single_video = original_download_single_video

    after = {
        path.name: path.read_bytes()
        for path in (media_path, archive_path, manifest_path)
    }
    assert after == before
    assert runtime_sentinel.read_bytes() == b"temporary"
    download._remove_runtime_temp_dir(output_dir)


def test_retry_attempts_match_the_requested_limit(output_dir: Path) -> None:
    attempts: list[dict] = []
    waits: list[int] = []

    def fail_download(urls: list[str]) -> int:
        del urls
        raise RuntimeError("simulated transient failure")

    @contextlib.contextmanager
    def failing_youtube_dl(options: dict):
        attempts.append(options)
        yield SimpleNamespace(download=fail_download)

    original_youtube_dl = download.yt_dlp.YoutubeDL
    original_sleep = download.time.sleep
    download.yt_dlp.YoutubeDL = failing_youtube_dl
    download.time.sleep = waits.append
    try:
        success, error, output_path = download.download_single_video(
            "https://example.invalid/video",
            download.build_yt_dlp_opts(output_dir, output_dir / download.ARCHIVE_FILENAME, "opus"),
            index=1,
            index_width=2,
            max_retries=3,
        )
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download.time.sleep = original_sleep

    assert not success
    assert "transient failure" in error
    assert output_path is None
    assert len(attempts) == 3
    assert waits == [5, 10]


def test_unavailable_error_is_not_retried(output_dir: Path) -> None:
    attempts: list[dict] = []
    waits: list[int] = []

    def unavailable_download(urls: list[str]) -> int:
        del urls
        raise RuntimeError(
            "Video unavailable. This video is no longer available because the account was terminated."
        )

    @contextlib.contextmanager
    def unavailable_youtube_dl(options: dict):
        attempts.append(options)
        yield SimpleNamespace(download=unavailable_download)

    original_youtube_dl = download.yt_dlp.YoutubeDL
    original_sleep = download.time.sleep
    download.yt_dlp.YoutubeDL = unavailable_youtube_dl
    download.time.sleep = waits.append
    try:
        success, error, output_path = download.download_single_video(
            "https://example.invalid/video",
            download.build_yt_dlp_opts(output_dir, output_dir / download.ARCHIVE_FILENAME, "opus"),
            index=1,
            index_width=2,
            max_retries=3,
        )
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download.time.sleep = original_sleep

    assert not success
    assert "Video unavailable" in error
    assert output_path is None
    assert len(attempts) == 1
    assert not waits


def test_unavailable_playlist_entries_are_reported_without_downloads(output_dir: Path) -> None:
    playlist = {
        "id": "playlist-id",
        "title": "Playlist",
        "entries": [
            None,
            {"id": "deleted-id", "title": "[Deleted video]", "url": "deleted-id"},
            {"id": "private-id", "title": "[Private video]", "url": "private-id"},
            {"id": "hidden-id", "title": "[Unavailable video]", "url": "hidden-id"},
            {"id": "complete-id", "title": "Complete", "url": "complete-id"},
        ],
    }
    archive_path = output_dir / download.ARCHIVE_FILENAME
    downloaded_ids: list[str] = []

    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        del options
        yield SimpleNamespace(extract_info=lambda url, download: playlist)

    def fake_download_single_video(
        url: str,
        opts: dict,
        index: int,
        index_width: int,
        max_retries: int,
        output_dir: Path | None = None,
        video_id: str = "",
        use_video_cover: bool = True,
    ) -> tuple[bool, str, Path | None]:
        del url, opts, max_retries, use_video_cover
        assert output_dir is not None
        assert (video_id, index, index_width) == ("complete-id", 1, 1)
        output_path = output_dir / "1 - Complete.opus"
        output_path.write_bytes(b"audio")
        archive_path.write_text("youtube complete-id\n", encoding="utf-8")
        downloaded_ids.append(video_id)
        return True, "", output_path

    original_youtube_dl = download.yt_dlp.YoutubeDL
    original_download_single_video = download.download_single_video
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    download.download_single_video = fake_download_single_video
    try:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            assert download.download_playlist(
                "https://example.invalid/playlist",
                output_dir,
                "opus",
                create_archive=False,
                use_video_cover=False,
            ) == 0
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download.download_single_video = original_download_single_video
        download._remove_runtime_temp_dir(output_dir)

    manifest = download._load_manifest(output_dir / download.MANIFEST_FILENAME, "playlist-id")
    assert downloaded_ids == ["complete-id"]
    assert set(manifest["videos"]) == {"complete-id"}
    assert download._read_archived_ids(archive_path) == {"complete-id"}
    assert stdout.getvalue().count("[GONE]") == 4
    assert "UNAVAILABLE VIDEOS" in stdout.getvalue()


def test_unavailable_error_is_reported_without_persisting_state(output_dir: Path) -> None:
    playlist = {
        "id": "playlist-id",
        "title": "Playlist",
        "entries": [
            {"id": "unavailable", "title": None, "url": "unavailable"},
            {"id": "complete", "title": "Complete", "url": "complete"},
        ],
    }
    archive_path = output_dir / download.ARCHIVE_FILENAME
    attempts: list[str] = []

    @contextlib.contextmanager
    def fake_youtube_dl(options: dict):
        if "download_archive" not in options:
            yield SimpleNamespace(extract_info=lambda url, download: playlist)
            return

        def fake_download(urls: list[str]) -> int:
            attempts.append(urls[0])
            if urls[0].endswith("unavailable"):
                raise RuntimeError("Video unavailable. This video is no longer available.")
            output_path = output_dir / "1 - Complete.opus"
            output_path.write_bytes(b"audio")
            archive_path.write_text("youtube complete\n", encoding="utf-8")
            return 0

        yield SimpleNamespace(download=fake_download)

    original_youtube_dl = download.yt_dlp.YoutubeDL
    download.yt_dlp.YoutubeDL = fake_youtube_dl
    try:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            assert download.download_playlist(
                "https://example.invalid/playlist",
                output_dir,
                "opus",
                retries=3,
                create_archive=False,
                use_video_cover=False,
            ) == 0
    finally:
        download.yt_dlp.YoutubeDL = original_youtube_dl
        download._remove_runtime_temp_dir(output_dir)

    manifest = download._load_manifest(output_dir / download.MANIFEST_FILENAME, "playlist-id")
    assert attempts == ["https://www.youtube.com/watch?v=unavailable", "https://www.youtube.com/watch?v=complete"]
    assert set(manifest["videos"]) == {"complete"}
    assert download._read_archived_ids(archive_path) == {"complete"}
    assert "[GONE] [1/2] unavailable" in stdout.getvalue()
    summary = stdout.getvalue().split("UNAVAILABLE VIDEOS", 1)[1]
    assert "unavailable (https://www.youtube.com/watch?v=unavailable)" in summary
    assert "Reason: Video unavailable. This video is no longer available." in summary


def main() -> None:
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    tests.sort(key=lambda test: test.__name__)
    for test in tests:
        with tempfile.TemporaryDirectory() as temporary_directory:
            test(Path(temporary_directory))
    print(f"[OK] {len(tests)} focused project tests passed")


if __name__ == "__main__":
    main()
