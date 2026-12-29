"""Tests for the branches that the module-level suites do not reach (error paths, edge cases)."""

import asyncio
import importlib
import logging
import signal
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from botlite import app, config
from botlite.downloader import download, gallery, ytdlp
from botlite.utils import system

# ── config ────────────────────────────────────────────────────────────────────


def test_config_loads_without_dotenv():
    """Config loads without dotenv."""
    saved = sys.modules.get("dotenv")
    sys.modules["dotenv"] = None  # makes "from dotenv import ..." raise ImportError
    try:
        importlib.reload(config)
    finally:
        if saved is None:
            sys.modules.pop("dotenv", None)
        else:
            sys.modules["dotenv"] = saved
        importlib.reload(config)


# ── downloader package ────────────────────────────────────────────────────────


def test_download_reports_error_when_gallery_dl_raises(monkeypatch):
    """Download reports error when gallery dl raises."""

    async def no_results(_url, _outdir):
        """No results."""
        return []

    async def gallery_boom(_url, _outdir):
        """Gallery boom."""
        raise RuntimeError("gallery-dl broke")

    monkeypatch.setattr("botlite.downloader.ytdlp.download", no_results)
    monkeypatch.setattr("botlite.downloader.gallery.download", gallery_boom)

    pending = download("https://example.test/video")
    with pytest.raises(RuntimeError, match="Both yt-dlp and gallery-dl"):
        asyncio.run(pending)


# ── gallery-dl engine ─────────────────────────────────────────────────────────


class FakeProcess:
    """Fake process."""

    def __init__(self, returncode=0, stderr=b"", kill_error=None, block=False):
        """Init."""
        self.returncode = returncode
        self._stderr = stderr
        self._kill_error = kill_error
        self._block = block
        self.killed = False

    async def communicate(self):
        """Communicate."""
        if self._block and not self.killed:
            await asyncio.sleep(3600)
        return b"", self._stderr

    def kill(self):
        """Kill."""
        self.killed = True
        if self._kill_error:
            raise self._kill_error


def test_gallery_scan_files_classifies_and_skips(tmp_path):
    """Gallery scan files classifies and skips."""
    (tmp_path / "tiny.mp4").write_bytes(b"x" * 10)
    (tmp_path / "folder").mkdir()
    (tmp_path / "a.mp4").write_bytes(b"x" * 200)
    (tmp_path / "b.jpg").write_bytes(b"x" * 200)
    (tmp_path / "c.mp3").write_bytes(b"x" * 200)
    (tmp_path / "d.txt").write_bytes(b"x" * 200)

    results = gallery._scan_files(str(tmp_path))

    assert [(Path(fp).name, mtype) for fp, _, mtype in results] == [
        ("a.mp4", "video"),
        ("b.jpg", "photo"),
        ("c.mp3", "audio"),
    ]


def test_gallery_scan_files_without_usable_files_fails(tmp_path):
    """Gallery scan files without usable files fails."""
    (tmp_path / "d.txt").write_bytes(b"x" * 200)
    with pytest.raises(RuntimeError, match="no usable files"):
        gallery._scan_files(str(tmp_path))


def test_gallery_download_passes_cookie_file(monkeypatch, tmp_path):
    """Gallery download passes cookie file."""
    seen = {}

    async def create_process(*args, **_kwargs):
        """Create process."""
        seen["command"] = args
        return FakeProcess()

    monkeypatch.setattr(gallery.asyncio, "create_subprocess_exec", create_process)
    monkeypatch.setattr(gallery, "resolve_cookie", lambda _url: "cookies.txt")
    monkeypatch.setattr(gallery, "_scan_files", lambda _dir: [("f.jpg", {}, "photo")])

    results = asyncio.run(gallery.download("https://example.test/gallery", str(tmp_path)))

    assert results == [("f.jpg", {}, "photo")]
    assert "--cookies" in seen["command"]
    assert "cookies.txt" in seen["command"]


def test_gallery_download_survives_a_process_that_already_exited(monkeypatch, tmp_path):
    """Gallery download survives a process that already exited."""
    process = FakeProcess(block=True, kill_error=ProcessLookupError())

    async def create_process(*_args, **_kwargs):
        """Create process."""
        return process

    async def timeout_immediately(awaitable, timeout):
        """Timeout immediately."""
        awaitable.close()
        raise TimeoutError

    monkeypatch.setattr(gallery.asyncio, "create_subprocess_exec", create_process)
    monkeypatch.setattr(gallery.asyncio, "wait_for", timeout_immediately)

    pending = gallery.download("https://example.test/gallery", str(tmp_path))
    with pytest.raises(TimeoutError, match="120-second"):
        asyncio.run(pending)
    assert process.killed


def test_gallery_download_rejects_failing_exit_code(monkeypatch, tmp_path):
    """Gallery download rejects failing exit code."""

    async def create_process(*_args, **_kwargs):
        """Create process."""
        return FakeProcess(returncode=2, stderr=b"boom")

    monkeypatch.setattr(gallery.asyncio, "create_subprocess_exec", create_process)

    pending = gallery.download("https://example.test/gallery", str(tmp_path))
    with pytest.raises(RuntimeError, match="gallery-dl exited 2: boom"):
        asyncio.run(pending)


# ── yt-dlp audio engine ───────────────────────────────────────────────────────


class FakeYoutubeDL:
    """Fake youtube d l."""

    info: dict | None = None
    filename = ""

    def __init__(self, _opts):
        """Init."""

    def __enter__(self):
        """Enter."""
        return self

    def __exit__(self, *_exc):
        """Exit."""
        return False

    def extract_info(self, _url, download=True):
        """Extract info."""
        return type(self).info

    def prepare_filename(self, _info):
        """Prepare filename."""
        return type(self).filename


def _download_audio(tmp_path, *, max_file_size=100):
    """Download audio."""
    return asyncio.run(
        ytdlp.download_audio(
            "https://example.test/a", str(tmp_path), max_file_size=max_file_size, max_duration=60
        )
    )


@pytest.fixture
def fake_ydl(monkeypatch, tmp_path):
    """Fake ydl."""
    monkeypatch.setattr(ytdlp.yt_dlp, "YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(ytdlp, "resolve_cookie", lambda _url: None)
    FakeYoutubeDL.info = {"title": "Song", "duration": 5}
    FakeYoutubeDL.filename = str(tmp_path / "missing.m4a")
    return FakeYoutubeDL


def test_audio_options_include_cookie_file(tmp_path):
    """Audio options include cookie file."""
    opts = ytdlp._build_audio_opts(str(tmp_path), "cookies.txt", 10, 10)
    assert opts["cookiefile"] == "cookies.txt"


def test_download_audio_without_info_fails(fake_ydl, tmp_path):
    """Download audio without info fails."""
    fake_ydl.info = None
    with pytest.raises(RuntimeError, match="no audio information"):
        _download_audio(tmp_path)


def test_download_audio_recovers_the_single_downloaded_file(fake_ydl, tmp_path):
    """Download audio recovers the single downloaded file."""
    produced = tmp_path / "real.m4a"
    produced.write_bytes(b"audio")

    path, meta = _download_audio(tmp_path)

    assert path == str(produced)
    assert meta == {"title": "Song", "duration": 5, "size": 5}


def test_download_audio_rejects_ambiguous_output(fake_ydl, tmp_path):
    """Download audio rejects ambiguous output."""
    (tmp_path / "one.m4a").write_bytes(b"a")
    (tmp_path / "two.m4a").write_bytes(b"a")
    with pytest.raises(RuntimeError, match="unambiguous"):
        _download_audio(tmp_path)


def test_download_audio_rejects_oversized_file(fake_ydl, tmp_path):
    """Download audio rejects oversized file."""
    produced = tmp_path / "big.m4a"
    produced.write_bytes(b"x" * 50)
    fake_ydl.filename = str(produced)
    with pytest.raises(ValueError, match="size limit"):
        _download_audio(tmp_path, max_file_size=10)


def test_download_audio_rejects_empty_file(fake_ydl, tmp_path):
    """Download audio rejects empty file."""
    produced = tmp_path / "empty.m4a"
    produced.write_bytes(b"")
    fake_ydl.filename = str(produced)
    with pytest.raises(RuntimeError, match="empty audio file"):
        _download_audio(tmp_path)


# ── system utilities ──────────────────────────────────────────────────────────


def test_cleanup_old_temps_logs_when_the_directory_cannot_be_inspected(monkeypatch, tmp_path):
    """Cleanup old temps logs when the directory cannot be inspected."""
    (tmp_path / "botlite_stale").mkdir()
    monkeypatch.setattr(system.tempfile, "gettempdir", lambda: str(tmp_path))

    def unreadable(_path):
        """Unreadable."""
        raise OSError("denied")

    monkeypatch.setattr(system.os.path, "getmtime", unreadable)

    system.cleanup_old_temps()

    assert (tmp_path / "botlite_stale").exists()


def _install_signal_handlers(monkeypatch):
    """Install signal handlers."""
    handlers = {}
    monkeypatch.setattr(
        system.signal, "signal", lambda sig, handler: handlers.update({sig: handler})
    )
    return handlers


def test_setup_signals_reports_a_failing_disconnect(monkeypatch, caplog):
    """Setup signals reports a failing disconnect."""
    handlers = _install_signal_handlers(monkeypatch)

    async def exercise():
        """Exercise."""

        async def disconnect():
            """Disconnect."""
            raise RuntimeError("disconnect failed")

        system.setup_signals(disconnect)
        handlers[signal.SIGTERM](signal.SIGTERM, None)
        await asyncio.sleep(0.05)

    with caplog.at_level(logging.ERROR, logger="botlite.system"):
        asyncio.run(exercise())
    assert any("shutdown failed" in record.getMessage() for record in caplog.records)


def test_setup_signals_reports_a_cancelled_disconnect(monkeypatch, caplog):
    """Setup signals reports a cancelled disconnect."""
    handlers = _install_signal_handlers(monkeypatch)

    async def exercise():
        """Exercise."""

        async def disconnect():
            """Disconnect."""
            raise asyncio.CancelledError

        system.setup_signals(disconnect)
        handlers[signal.SIGINT](signal.SIGINT, None)
        await asyncio.sleep(0.05)

    with caplog.at_level(logging.WARNING, logger="botlite.system"):
        asyncio.run(exercise())
    assert any("cancelled" in record.getMessage() for record in caplog.records)


def test_setup_signals_tolerates_unregistrable_signals(monkeypatch, caplog):
    """Setup signals tolerates unregistrable signals."""

    def refuse(_sig, _handler):
        """Refuse."""
        raise ValueError("not in main thread")

    monkeypatch.setattr(system.signal, "signal", refuse)

    async def exercise():
        """Exercise."""
        system.setup_signals(AsyncMock())

    with caplog.at_level(logging.WARNING, logger="botlite.system"):
        asyncio.run(exercise())
    assert any("Unable to register handler" in record.getMessage() for record in caplog.records)


# ── bootstrap ─────────────────────────────────────────────────────────────────


def test_setup_logging_configures_handlers_when_none_exist(monkeypatch, tmp_path):
    """Setup logging configures handlers when none exist."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(logging.root, "handlers", [])
    captured = {}
    monkeypatch.setattr(app.logging, "basicConfig", lambda **kwargs: captured.update(kwargs))

    app.setup_logging()

    assert len(captured["handlers"]) == 2
    for handler in captured["handlers"]:
        handler.close()


def test_run_starts_the_event_loop(monkeypatch):
    """Run starts the event loop."""
    called = []

    async def fake_main():
        """Fake main."""
        called.append(True)

    monkeypatch.setattr(app, "_main", fake_main)
    app.run()
    assert called == [True]


def test_disconnect_callback_shuts_voice_down_and_cleans_up(monkeypatch):
    """Disconnect callback shuts voice down and cleans up."""
    captured = {}
    actions = []

    async def exercise():
        """Exercise."""
        monkeypatch.setattr(app.config, "validate", lambda: None)
        monkeypatch.setattr(app, "setup_signals", lambda fn: captured.update(disconnect=fn))
        monkeypatch.setattr(app, "cleanup_old_temps", lambda: None)
        monkeypatch.setattr(app.db, "init", lambda: None)
        monkeypatch.setattr(app, "WEBAPP_PUBLIC_URL", "")
        monkeypatch.setattr(app, "VOICE_ENABLED", True)

        client = MagicMock()
        client.start = AsyncMock()
        client.run_until_disconnected = AsyncMock()
        client.disconnect = AsyncMock(side_effect=lambda: actions.append("client.disconnect"))
        monkeypatch.setattr(app, "client", client)

        manager = MagicMock()
        manager.start = AsyncMock()
        manager.shutdown = AsyncMock(side_effect=lambda: actions.append("voice.shutdown"))
        manager.cleanup_after_disconnect = MagicMock(
            side_effect=lambda: actions.append("voice.cleanup")
        )
        monkeypatch.setattr(app, "initialize_voice", lambda: manager)
        monkeypatch.setattr(app, "get_voice_manager", lambda: manager)

        await app._main()
        actions.clear()
        await captured["disconnect"]()

    asyncio.run(exercise())

    assert actions == ["voice.shutdown", "client.disconnect", "voice.cleanup"]
