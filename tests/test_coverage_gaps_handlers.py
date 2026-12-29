"""Tests for the handler/webapp branches that the module-level suites do not reach."""

import asyncio
import hashlib
import hmac
import logging
import tempfile
import time
import urllib.parse
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from pytgcalls.exceptions import NotInCallError
from pytgcalls.types import StreamEnded
from pytgcalls.types.stream.device import Device

from botlite import voice
from botlite import webapp as webapp_pkg
from botlite.handlers import commands, url
from botlite.voice import Playback, VoiceChatManager
from botlite.webapp import auth, server

# ── commands ──────────────────────────────────────────────────────────────────


class StatusMessage:
    """Status message."""

    def __init__(self):
        """Init."""
        self.edits = []

    async def edit(self, text, **kwargs):
        """Edit."""
        self.edits.append((text, kwargs))


class CommandEvent:
    """Command event."""

    def __init__(
        self,
        *,
        chat_id=-100,
        sender_id=100,
        is_private=True,
        is_group=False,
        text="",
        match=None,
        reply_error=None,
    ):
        """Init."""
        self.chat_id = chat_id
        self.sender_id = sender_id
        self.is_private = is_private
        self.is_group = is_group
        self.raw_text = text
        self.pattern_match = match
        self.replies = []
        self.status = StatusMessage()
        self._reply_error = reply_error

    async def reply(self, text, **kwargs):
        """Reply."""
        if self._reply_error is not None:
            raise self._reply_error
        self.replies.append((text, kwargs))
        return self.status


def test_dashboard_button_falls_back_to_a_url_button(monkeypatch):
    """Dashboard button falls back to a url button."""
    import telethon.tl.types as tl_types

    monkeypatch.setattr(commands, "WEBAPP_PUBLIC_URL", "https://example.test/app")
    monkeypatch.delattr(tl_types, "KeyboardInlineButton")
    monkeypatch.setattr(commands.Button, "url", staticmethod(lambda text, url: (text, url)))

    assert commands._dashboard_button() == [[("📊 Open Dashboard", "https://example.test/app")]]


@pytest.mark.parametrize("handler", ["cmd_start", "cmd_help", "cmd_status"])
def test_public_commands_ignore_disallowed_chats(monkeypatch, handler):
    """Public commands ignore disallowed chats."""
    monkeypatch.setattr(commands, "group_allowed", lambda _event: False)
    event = CommandEvent()
    asyncio.run(getattr(commands, handler)(event))
    assert event.replies == []


@pytest.mark.parametrize("handler", ["cmd_ban", "cmd_unban"])
def test_ban_commands_ignore_non_sudo_users(monkeypatch, handler):
    """Ban commands ignore non sudo users."""
    monkeypatch.setattr(commands, "SUDO_USERS", [1])
    event = CommandEvent(sender_id=999)
    asyncio.run(getattr(commands, handler)(event))
    assert event.replies == []


def _enable_voice(monkeypatch):
    """Enable voice."""
    monkeypatch.setattr(commands, "VOICE_ENABLED", True)
    monkeypatch.setattr(commands, "group_allowed", lambda _event: True)
    monkeypatch.setattr(commands.db, "is_banned", lambda _uid: False)
    monkeypatch.setattr(commands, "check_cooldown", lambda _cooldowns, _uid: 0.0)
    commands.active_downloads.discard(100)


def _play_event(**kwargs):
    """Play event."""
    return CommandEvent(
        is_private=False, is_group=True, text="/play https://example.test/a", **kwargs
    )


def test_voice_play_respects_the_cooldown(monkeypatch):
    """Voice play respects the cooldown."""
    _enable_voice(monkeypatch)
    monkeypatch.setattr(commands, "check_cooldown", lambda _cooldowns, _uid: 7.0)
    event = _play_event()

    asyncio.run(commands.cmd_voice_play(event))

    assert "Please wait" in event.replies[0][0]


def test_voice_play_reports_a_download_failure_and_cleans_up(monkeypatch):
    """Voice play reports a download failure and cleans up."""
    _enable_voice(monkeypatch)
    cleaned = []

    class TrackedDirectory:
        """Tracked directory."""

        name = tempfile.gettempdir()

        def cleanup(self):
            """Cleanup."""
            cleaned.append(True)

    async def failing_download(*_args, **_kwargs):
        """Failing download."""
        raise ValueError("<too long>")

    monkeypatch.setattr(commands.tempfile, "TemporaryDirectory", lambda **_kw: TrackedDirectory())
    monkeypatch.setattr(commands, "download_audio", failing_download)
    event = _play_event()

    asyncio.run(commands.cmd_voice_play(event))

    assert cleaned == [True]
    text, kwargs = event.status.edits[0]
    assert "Could not start voice playback" in text
    assert "&lt;too long&gt;" in text
    assert kwargs["parse_mode"] == "html"
    assert 100 not in commands.active_downloads


def test_voice_play_logs_when_the_status_message_cannot_be_sent(monkeypatch, caplog):
    """Voice play logs when the status message cannot be sent."""
    _enable_voice(monkeypatch)
    event = _play_event(reply_error=RuntimeError("telegram down"))
    # The first reply (the one that creates the status message) must fail.
    event.replies.append(("seed", {}))

    with caplog.at_level(logging.ERROR, logger="botlite.commands"):
        asyncio.run(commands.cmd_voice_play(event))

    assert any("Unable to prepare voice playback status" in r.getMessage() for r in caplog.records)


def test_voice_controls_are_ignored_when_voice_is_disabled(monkeypatch):
    """Voice controls are ignored when voice is disabled."""
    monkeypatch.setattr(commands, "VOICE_ENABLED", False)
    event = _play_event()
    asyncio.run(commands.cmd_voice_control(event))
    assert event.replies == []


# ── URL handler ───────────────────────────────────────────────────────────────


class UrlMessage:
    """Url message."""

    def __init__(self, text):
        """Init."""
        self.text = text
        self.caption = None
        self.id = 1


class UrlStatus:
    """Url status."""

    def __init__(self, delete_error=None):
        """Init."""
        self.edits = []
        self.deleted = False
        self._delete_error = delete_error

    async def edit(self, text, **kwargs):
        """Edit."""
        self.edits.append(text)

    async def delete(self):
        """Delete."""
        if self._delete_error is not None:
            raise self._delete_error
        self.deleted = True


class UrlEvent:
    """Url event."""

    def __init__(self, text="https://example.test/v", status=None):
        """Init."""
        self.chat_id = 1
        self.sender_id = 4242
        self.is_private = True
        self.is_group = False
        self.message = UrlMessage(text)
        self.replies = []
        self.status = status or UrlStatus()

    async def reply(self, text, **kwargs):
        """Reply."""
        self.replies.append(text)
        return self.status


def test_send_media_attaches_audio_attributes(monkeypatch, tmp_path):
    """Send media attaches audio attributes."""
    fp = tmp_path / "song.mp3"
    fp.write_bytes(b"x" * 200)
    send_file = AsyncMock()
    monkeypatch.setattr(url.client, "send_file", send_file)

    asyncio.run(url._send_media(UrlEvent(), str(fp), {"duration": 3, "title": "Song"}, "audio"))

    attributes = send_file.await_args.kwargs["attributes"]
    assert attributes[0].title == "Song"


def test_upload_results_reports_a_failed_send(monkeypatch, tmp_path):
    """Upload results reports a failed send."""
    fp = tmp_path / "clip.mp4"
    fp.write_bytes(b"x" * 200)
    event = UrlEvent()

    async def broken_send(*_args, **_kwargs):
        """Broken send."""
        raise RuntimeError("upload failed")

    monkeypatch.setattr(url, "_send_media", broken_send)

    sent = asyncio.run(url._upload_results(event, event.status, [(str(fp), {}, "video")]))

    assert sent == 0
    assert "Failed to send file 1" in event.replies[0]
    assert not fp.exists()


def test_upload_results_tolerates_a_file_that_cannot_be_removed(monkeypatch, tmp_path):
    """Upload results tolerates a file that cannot be removed."""
    fp = tmp_path / "clip.mp4"
    fp.write_bytes(b"x" * 200)
    event = UrlEvent()

    def refuse(_path):
        """Refuse."""
        raise OSError("busy")

    monkeypatch.setattr(url, "_send_media", AsyncMock())
    monkeypatch.setattr(url.os, "remove", refuse)

    sent = asyncio.run(url._upload_results(event, event.status, [(str(fp), {}, "video")]))

    assert sent == 1


def test_url_handler_ignores_disallowed_chats(monkeypatch):
    """Url handler ignores disallowed chats."""
    monkeypatch.setattr(url, "group_allowed", lambda _event: False)
    event = UrlEvent()
    asyncio.run(url.url_handler(event))
    assert event.replies == []


def test_url_handler_stops_when_a_guard_rejects(monkeypatch):
    """Url handler stops when a guard rejects."""
    monkeypatch.setattr(url, "group_allowed", lambda _event: True)
    monkeypatch.setattr(url, "_check_guards", AsyncMock(return_value=True))
    event = UrlEvent()
    asyncio.run(url.url_handler(event))
    assert event.replies == []


def _handler_setup(monkeypatch, tmp_path, *, results, uploaded=1, status=None):
    """Set up the URL handler for test scenarios."""
    monkeypatch.setattr(url, "group_allowed", lambda _event: True)
    monkeypatch.setattr(url, "_check_guards", AsyncMock(return_value=False))
    counters = []
    monkeypatch.setattr(url.db, "increment", counters.append)

    async def fake_download(_url):
        """Fake download."""
        return str(tmp_path), results

    monkeypatch.setattr(url, "download", fake_download)
    monkeypatch.setattr(url, "_upload_results", AsyncMock(return_value=uploaded))
    return UrlEvent(status=status), counters


def test_url_handler_reports_missing_media(monkeypatch, tmp_path):
    """Url handler reports missing media."""
    event, counters = _handler_setup(monkeypatch, tmp_path, results=[])
    asyncio.run(url.url_handler(event))
    assert "No media found" in event.status.edits[0]
    assert counters == ["failed_downloads"]


def test_url_handler_ignores_a_status_message_that_cannot_be_deleted(monkeypatch, tmp_path):
    """Url handler ignores a status message that cannot be deleted."""
    status = UrlStatus(delete_error=RuntimeError("gone"))
    event, counters = _handler_setup(
        monkeypatch, tmp_path, results=[("f", {}, "video")], status=status
    )
    asyncio.run(url.url_handler(event))
    assert counters == ["total_downloads"]


def test_url_handler_reports_when_nothing_could_be_sent(monkeypatch, tmp_path):
    """Url handler reports when nothing could be sent."""
    event, counters = _handler_setup(
        monkeypatch, tmp_path, results=[("f", {}, "video")], uploaded=0
    )
    asyncio.run(url.url_handler(event))
    assert "Could not send any files" in event.status.edits[-1]
    assert counters == ["failed_downloads"]


# ── voice-chat manager ────────────────────────────────────────────────────────


class Calls:
    """Calls."""

    def __init__(self, leave_error=None):
        """Init."""
        self.start_count = 0
        self.leave_error = leave_error

    def on_update(self):
        """On update."""
        return lambda callback: callback

    async def start(self):
        """Start."""
        self.start_count += 1

    async def play(self, chat_id, path, *, config):
        """Play."""

    async def leave_call(self, chat_id):
        """Leave call."""
        if self.leave_error is not None:
            raise self.leave_error

    async def pause(self, chat_id):
        """Pause."""
        return True

    async def resume(self, chat_id):
        """Resume."""
        return True


_created_directories = []


@pytest.fixture(autouse=True)
def _release_directories():
    """Release directories."""
    yield
    while _created_directories:
        _created_directories.pop().cleanup()


def _directory():
    """Directory."""
    directory = tempfile.TemporaryDirectory()
    _created_directories.append(directory)
    return directory, Path(directory.name) / "a.ogg"


def test_voice_start_is_idempotent():
    """Voice start is idempotent."""

    async def exercise():
        """Exercise."""
        calls = Calls()
        manager = VoiceChatManager(calls)
        await manager.start()
        await manager.start()
        assert calls.start_count == 1

    asyncio.run(exercise())


def test_voice_play_requires_a_started_manager():
    """Voice play requires a started manager."""

    async def exercise():
        """Exercise."""
        directory, path = _directory()
        pending = VoiceChatManager(Calls()).play(1, str(path), Playback(directory, "T"))
        with pytest.raises(RuntimeError, match="not running"):
            await pending
        directory.cleanup()

    asyncio.run(exercise())


def test_voice_play_rechecks_the_state_after_waiting_for_the_lock():
    """Voice play rechecks the state after waiting for the lock."""

    async def exercise():
        """Exercise."""
        manager = VoiceChatManager(Calls())
        await manager.start()
        directory, path = _directory()
        async with manager._lock_for(1):
            task = asyncio.create_task(manager.play(1, str(path), Playback(directory, "T")))
            await asyncio.sleep(0)
            manager._closed = True
        with pytest.raises(RuntimeError, match="not running"):
            await task
        directory.cleanup()

    asyncio.run(exercise())


def test_voice_pause_and_resume_need_an_active_session():
    """Voice pause and resume need an active session."""

    async def exercise():
        """Exercise."""
        manager = VoiceChatManager(Calls())
        await manager.start()
        assert await manager.pause(1) is False
        assert await manager.resume(1) is False

        directory, path = _directory()
        await manager.play(1, str(path), Playback(directory, "T"))
        assert await manager.pause(1) is True
        assert await manager.resume(1) is True
        await manager.stop(1)

    asyncio.run(exercise())


def test_voice_shutdown_is_idempotent_and_survives_leave_failures():
    """Voice shutdown is idempotent and survives leave failures."""

    async def exercise():
        """Exercise."""
        calls = Calls()
        manager = VoiceChatManager(calls)
        await manager.start()
        manager._lock_for(99)  # a lock without a session is skipped
        directory, path = _directory()
        await manager.play(1, str(path), Playback(directory, "T"))
        calls.leave_error = RuntimeError("network")

        await manager.shutdown()
        await manager.shutdown()

    asyncio.run(exercise())


def test_voice_cleanup_after_disconnect_removes_pending_files():
    """Voice cleanup after disconnect removes pending files."""

    async def exercise():
        """Exercise."""
        manager = VoiceChatManager(Calls())
        await manager.start()
        directory, path = _directory()
        path.write_bytes(b"a")
        await manager.play(1, str(path), Playback(directory, "T"))

        manager.cleanup_after_disconnect()

        assert not path.exists()
        assert manager._sessions == {}

    asyncio.run(exercise())


def test_voice_stop_tolerates_a_call_that_already_ended():
    """Voice stop tolerates a call that already ended."""

    async def exercise():
        """Exercise."""
        manager = VoiceChatManager(Calls(leave_error=NotInCallError()))
        await manager.start()
        directory, path = _directory()
        await manager.play(1, str(path), Playback(directory, "T"))
        assert await manager.stop(1) is True

    asyncio.run(exercise())


def test_voice_updates_only_react_to_ended_streams_of_active_chats():
    """Voice updates only react to ended streams of active chats."""

    async def exercise():
        """Exercise."""
        calls = Calls()
        manager = VoiceChatManager(calls)
        await manager.start()
        ended = StreamEnded(7, StreamEnded.Type.AUDIO, Device.MICROPHONE)

        await manager._on_update(None, object())  # not a StreamEnded
        await manager._on_update(None, ended)  # chat without a session

        directory, path = _directory()
        await manager.play(7, str(path), Playback(directory, "T"))
        calls.leave_error = RuntimeError("network")
        await manager._on_update(None, ended)  # cleanup failure is logged, not raised

    asyncio.run(exercise())


def test_get_voice_manager_returns_the_initialised_manager(monkeypatch):
    """Get voice manager returns the initialised manager."""
    sentinel = object()
    monkeypatch.setattr(voice._state, "manager", sentinel)
    assert voice.get_voice_manager() is sentinel


def test_get_voice_manager_requires_initialisation(monkeypatch):
    """Get voice manager requires initialisation."""
    monkeypatch.setattr(voice._state, "manager", None)
    with pytest.raises(RuntimeError, match="disabled or not initialized"):
        voice.get_voice_manager()


# ── web application ───────────────────────────────────────────────────────────


def test_start_webapp_cleans_up_when_the_server_cannot_start(monkeypatch):
    """Start webapp cleans up when the server cannot start."""
    cleaned = []

    class FailingRunner:
        """Failing runner."""

        def __init__(self, *_args, **_kwargs):
            """Init."""

        async def setup(self):
            """Simulate failure during setup."""
            raise RuntimeError("port busy")

        async def cleanup(self):
            """Cleanup."""
            cleaned.append(True)

    monkeypatch.setattr(webapp_pkg, "_runners", [])
    monkeypatch.setattr(webapp_pkg.web, "AppRunner", FailingRunner)

    pending = webapp_pkg.start_webapp()
    with pytest.raises(RuntimeError, match="port busy"):
        asyncio.run(pending)
    assert cleaned == [True]
    assert webapp_pkg._runners == []


BOT_AUTH = "123456:TEST-BOT_AUTH"


def _signed(params):
    """Signed."""
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret = hmac.new(b"WebAppData", BOT_AUTH.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode({**params, "hash": digest})


@pytest.fixture
def bot_token(monkeypatch):
    """Bot token."""
    monkeypatch.setattr(auth, "BOT_TOKEN", BOT_AUTH)


def test_init_data_with_a_malformed_query_string_is_rejected(bot_token):
    """Init data with a malformed query string is rejected."""
    assert auth.validate_init_data("not-a-query-string") is None


def test_init_data_without_any_field_is_rejected(bot_token, monkeypatch):
    """Init data without any field is rejected."""
    monkeypatch.setattr(auth.urllib.parse, "parse_qsl", lambda *_a, **_k: [])
    assert auth.validate_init_data("x=1") is None


@pytest.mark.parametrize("params", [{"user": "{}"}, {"auth_date": "yesterday", "user": "{}"}])
def test_init_data_with_a_missing_or_invalid_auth_date_is_rejected(bot_token, params):
    """Init data with a missing or invalid auth date is rejected."""
    assert auth.validate_init_data(_signed(params)) is None


def test_init_data_with_a_valid_signature_is_accepted(bot_token):
    """Init data with a valid signature is accepted."""
    user = auth.validate_init_data(
        _signed({"auth_date": str(int(time.time())), "user": '{"id": 5}'})
    )
    assert user == {"id": 5}


def test_unhandled_handler_errors_become_500_with_security_headers(monkeypatch):
    """Unhandled handler errors become 500 with security headers."""

    async def broken(_request):
        """Broken."""
        raise RuntimeError("boom")

    monkeypatch.setattr(server, "api_status", broken)

    async def exercise():
        """Exercise."""
        async with TestClient(TestServer(server.create_app())) as client:
            response = await client.get("/api/status")
            return response.status, dict(response.headers)

    status, headers = asyncio.run(exercise())

    assert status == 500
    assert headers["X-Content-Type-Options"] == "nosniff"
