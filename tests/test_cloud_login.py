from __future__ import annotations

import base64
import io
import json
from argparse import Namespace
from pathlib import Path

import pytest

from qqmusic_organizer import cli
from qqmusic_organizer.auth_session import SessionManager
from qqmusic_organizer.browser_auth import QRLoginState
from qqmusic_organizer.organizer import Organizer
from qqmusic_organizer.qqmusic import AuthenticationError, Playlist
from qqmusic_organizer.server import build_mcp
from qqmusic_organizer.session_cache import save_cookie
from qqmusic_organizer.storage import Storage


FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 32


class FakeAuthClient:
    def __init__(self, raw_cookie: str) -> None:
        self.raw_cookie = raw_cookie
        self.uin = "987654321"
        self.closed = False

    async def list_created_playlists(self) -> list[Playlist]:
        if "expired" in self.raw_cookie:
            raise AuthenticationError("session expired")
        return [
            Playlist(201, 999, "我喜欢", 12),
            Playlist(301, 1001, "测试歌单", 3),
        ]

    async def close(self) -> None:
        self.closed = True


class FakeQRSession:
    def __init__(self, *, method, timeout_seconds, qr_path: Path, on_cookie) -> None:
        self.login_id = "qr-test123456"
        self.method = method
        self.timeout_seconds = timeout_seconds
        self.qr_path = qr_path
        self._on_cookie = on_cookie
        self._cancelled = False
        self._state = QRLoginState(
            login_id=self.login_id,
            method=method,
            status="waiting_for_scan",
            qr_image_path=str(qr_path),
            expires_at=9_999_999_999.0,
        )

    def start(self) -> tuple[QRLoginState, bytes]:
        self.qr_path.parent.mkdir(parents=True, exist_ok=True)
        self.qr_path.write_bytes(FAKE_PNG)
        return self._state, FAKE_PNG

    def status(self) -> QRLoginState:
        return self._state

    def wait(self, wait_seconds: float = 0.0) -> QRLoginState:
        # Simulate user scanning the QR code on their phone
        result = self._on_cookie("uin=o987654321; qm_keyst=scanned-secret-token")
        self.qr_path.unlink(missing_ok=True)
        self._state = QRLoginState(
            login_id=self.login_id,
            method=self.method,
            status="authenticated",
            qr_image_path=None,
            expires_at=0.0,
            result=result,
        )
        return self._state

    def cancel(self) -> None:
        self._cancelled = True
        self.qr_path.unlink(missing_ok=True)
        self._state.status = "cancelled"


@pytest.mark.anyio
async def test_mcp_starts_without_login_and_completes_qr_flow_in_chat(monkeypatch, tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    monkeypatch.delenv("QQMUSIC_COOKIE", raising=False)
    monkeypatch.delenv("QQMUSIC_COOKIE_FILE", raising=False)
    monkeypatch.setenv("QQMUSIC_SESSION_BACKEND", "file")

    storage = Storage(tmp_path)
    manager = SessionManager(
        data_dir=tmp_path,
        cache_path=tmp_path / "session.cache",
        client_factory=FakeAuthClient,
        qr_session_factory=FakeQRSession,
    )
    organizer = Organizer(None, storage, session_manager=manager)
    mcp = build_mcp(organizer)

    try:
        # 1. Status works cleanly while unauthenticated (no startup crash)
        unauth = await organizer.status()
        assert unauth["authenticated"] is False
        assert unauth["login_required"] is True
        assert unauth["login_methods"]

        # Authenticated playlist calls fail with an actionable AuthenticationError
        with pytest.raises(AuthenticationError, match="qqmusic_login_qr_start"):
            await organizer.list_playlists()

        # 2. Start QR login via MCP tool and verify both TextContent + ImageContent PNG are returned
        qr_result = await mcp.call_tool("qqmusic_login_qr_start", {"method": "wechat", "timeout_seconds": 120})
        assert len(qr_result) == 2
        text_item, image_item = qr_result
        assert text_item.type == "text"
        meta = json.loads(text_item.text)
        assert meta["login_id"] == "qr-test123456"
        assert meta["method"] == "wechat"
        assert meta["status"] == "waiting_for_scan"
        assert Path(meta["qr_image_path"]).is_file()
        assert image_item.type == "image"
        assert image_item.mimeType == "image/png"
        assert base64.b64decode(image_item.data) == FAKE_PNG

        # 3. Poll QR status -> completes scan, encrypts session, deletes temp QR PNG, hot-activates MCP
        poll = await organizer.check_qr_login(login_id="qr-test123456", wait_seconds=1)
        assert poll["status"] == "authenticated"
        assert poll["authenticated"] is True
        assert poll["account_hint"] == "***4321"
        assert poll["playlist_count"] == 2
        assert "scanned-secret-token" not in json.dumps(poll)
        assert not Path(meta["qr_image_path"]).exists()
        assert (tmp_path / "session.cache").exists()
        assert b"scanned-secret-token" not in (tmp_path / "session.cache").read_bytes()

        # 4. Subsequent status & playlist calls succeed immediately without restarting MCP
        authed = await organizer.status()
        assert authed["authenticated"] is True
        assert authed["liked_song_count"] == 12
        assert authed["created_playlist_count"] == 2
    finally:
        await manager.close()


@pytest.mark.anyio
async def test_env_cookie_and_cookie_file_and_logout(monkeypatch, tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    monkeypatch.setenv("QQMUSIC_SESSION_BACKEND", "file")
    monkeypatch.setenv("QQMUSIC_COOKIE", "uin=o987654321; qm_keyst=env-secret")
    monkeypatch.delenv("QQMUSIC_COOKIE_FILE", raising=False)

    storage = Storage(tmp_path)
    manager = SessionManager(
        data_dir=tmp_path,
        cache_path=tmp_path / "session.cache",
        client_factory=FakeAuthClient,
    )
    organizer = Organizer(None, storage, session_manager=manager)
    try:
        st = await organizer.status()
        assert st["authenticated"] is True
        assert st["account_hint"] == "***4321"

        # Switch to cookie file
        monkeypatch.delenv("QQMUSIC_COOKIE", raising=False)
        cookie_file = tmp_path / "secret.cookie"
        cookie_file.write_text("uin=o987654321; qm_keyst=file-secret\n", encoding="utf-8")
        monkeypatch.setenv("QQMUSIC_COOKIE_FILE", str(cookie_file))
        await organizer.logout()
        st2 = await organizer.status()
        assert st2["authenticated"] is True

        # Direct MCP login_with_cookie & logout never leak cookie
        monkeypatch.delenv("QQMUSIC_COOKIE_FILE", raising=False)
        login_res = await organizer.login_with_cookie("uin=o987654321; qm_keyst=direct-secret", persist=True)
        assert login_res["authenticated"] is True
        assert "direct-secret" not in json.dumps(login_res)
        assert (tmp_path / "session.cache").exists()

        logout_res = await organizer.logout()
        assert logout_res["logged_out"] is True
        assert not (tmp_path / "session.cache").exists()
        assert (await organizer.status())["authenticated"] is False
    finally:
        await manager.close()


@pytest.mark.anyio
async def test_session_manager_hot_reloads_when_cli_updates_cache(monkeypatch, tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    monkeypatch.delenv("QQMUSIC_COOKIE", raising=False)
    monkeypatch.delenv("QQMUSIC_COOKIE_FILE", raising=False)
    monkeypatch.setenv("QQMUSIC_SESSION_BACKEND", "file")

    cache_path = tmp_path / "session.cache"
    storage = Storage(tmp_path)
    manager = SessionManager(data_dir=tmp_path, cache_path=cache_path, client_factory=FakeAuthClient)
    organizer = Organizer(None, storage, session_manager=manager)
    try:
        assert (await organizer.status())["authenticated"] is False
        # Simulate external 'qqmusic-mcp login --qr' saving encrypted session to disk
        save_cookie(cache_path, "uin=o987654321; qm_keyst=external-cli-cookie")
        assert (await organizer.status())["authenticated"] is True
    finally:
        await manager.close()


def test_cli_create_organizer_succeeds_without_cached_login(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("QQMUSIC_ORGANIZER_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("QQMUSIC_COOKIE", raising=False)
    monkeypatch.delenv("QQMUSIC_COOKIE_FILE", raising=False)
    organizer, manager = cli._create_organizer(Namespace(manual_cookie=False, login_timeout=300))
    assert organizer.session_manager is manager
    assert manager.try_get_client() is None


def test_cli_login_cookie_stdin_and_cookie_env_and_parsers(monkeypatch, capsys, tmp_path: Path) -> None:
    saved: list[str] = []
    monkeypatch.setattr(cli, "_session_cache_path", lambda: tmp_path / "session.cache")
    monkeypatch.setattr(cli, "_validate_session", lambda _: 7)
    monkeypatch.setattr(cli, "save_cookie", lambda _, raw: saved.append(raw))
    monkeypatch.setattr(cli, "detect_session_backend", lambda _: "posix-encrypted-file")

    # --cookie-stdin
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("uin=o12345; qm_keyst=stdin-cookie\n"))
    assert cli.login(Namespace(login_timeout=600, force=False, cookie_stdin=True)) == 0
    assert saved[-1] == "uin=o12345; qm_keyst=stdin-cookie"

    # --cookie-env
    monkeypatch.setenv("QQMUSIC_COOKIE", "uin=o12345; qm_keyst=env-cookie")
    assert cli.login(Namespace(login_timeout=600, force=False, cookie_env=True)) == 0
    assert saved[-1] == "uin=o12345; qm_keyst=env-cookie"

    # Parser checks for new cloud flags
    parser = cli.make_parser()
    qr_args = parser.parse_args(["login", "--qr", "--method", "wechat", "--qr-out", "/tmp/qr.png"])
    assert qr_args.qr is True and qr_args.method == "wechat" and qr_args.qr_out == "/tmp/qr.png"
    assert parser.parse_args(["login", "--cookie-stdin"]).cookie_stdin is True
    assert parser.parse_args(["login", "--cookie-env"]).cookie_env is True
    assert parser.parse_args(["setup", "--client", "grok", "--skip-login"]).skip_login is True
    assert parser.parse_args(["install-browser", "--with-deps"]).with_deps is True
