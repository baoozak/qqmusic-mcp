from __future__ import annotations

import base64
import io
import json
from argparse import Namespace
from pathlib import Path

import httpx
import pytest

from qqmusic_organizer import cli
from qqmusic_organizer.auth_session import SessionManager
from qqmusic_organizer.http_qr_auth import HttpQRLoginSession, HttpQRLoginState, parse_ptui_cb, parse_wx_poll, ptqrtoken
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
    def __init__(self, *, method, timeout_seconds, qr_path: Path, on_cookie, proxy=None) -> None:
        self.login_id = "qr-test123456"
        self.method = method
        self.timeout_seconds = timeout_seconds
        self.qr_path = qr_path
        self._on_cookie = on_cookie
        self._cancelled = False
        self._state = HttpQRLoginState(
            login_id=self.login_id,
            method=method,
            status="waiting_for_scan",
            qr_image_path=str(qr_path),
            expires_at=9_999_999_999.0,
        )

    async def start(self) -> tuple[HttpQRLoginState, bytes]:
        self.qr_path.parent.mkdir(parents=True, exist_ok=True)
        self.qr_path.write_bytes(FAKE_PNG)
        return self._state, FAKE_PNG

    def status(self) -> HttpQRLoginState:
        return self._state

    async def wait(self, wait_seconds: float = 0.0) -> HttpQRLoginState:
        # Simulate user scanning the QR code on their phone
        result = await self._on_cookie("uin=o987654321; qm_keyst=scanned-secret-token")
        self.qr_path.unlink(missing_ok=True)
        self._state = HttpQRLoginState(
            login_id=self.login_id,
            method=self.method,
            status="authenticated",
            qr_image_path=None,
            expires_at=0.0,
            result=result,
        )
        return self._state

    async def cancel(self) -> None:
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

        # Direct cache save & logout never leak cookie
        monkeypatch.delenv("QQMUSIC_COOKIE_FILE", raising=False)
        saved_cache = tmp_path / "session.cache"
        save_cookie(saved_cache, "uin=o987654321; qm_keyst=direct-secret")
        assert (await organizer.status())["authenticated"] is True
        assert saved_cache.exists()

        logout_res = await organizer.logout()
        assert logout_res["logged_out"] is True
        assert not saved_cache.exists()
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
    qr_args = parser.parse_args(["login", "--qr", "--method", "wechat", "--qr-out", "/tmp/qr.png", "--proxy", "http://127.0.0.1:7890"])
    assert qr_args.qr is True and qr_args.method == "wechat" and qr_args.qr_out == "/tmp/qr.png" and qr_args.proxy == "http://127.0.0.1:7890"
    assert parser.parse_args(["login", "--cookie-stdin"]).cookie_stdin is True
    assert parser.parse_args(["login", "--cookie-env"]).cookie_env is True
    assert parser.parse_args(["setup", "--client", "grok", "--skip-login"]).skip_login is True
    with pytest.raises(SystemExit):
        parser.parse_args(["install-browser"])


# ---------------------------------------------------------------------------
# Proxy parsing, Playwright launch/context forwarding, and custom-CA fallback
# ---------------------------------------------------------------------------

def test_proxy_env_resolution_credentials_socks5h_and_masking(monkeypatch) -> None:
    from qqmusic_organizer import browser_auth

    for key in (
        "QQMUSIC_PROXY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy",
        "ALL_PROXY", "all_proxy", "QQMUSIC_NO_PROXY", "NO_PROXY", "no_proxy",
    ):
        monkeypatch.delenv(key, raising=False)

    assert browser_auth.resolve_proxy_settings() is None

    monkeypatch.setenv("HTTPS_PROXY", "http://alice:p%40ssword@proxy.internal:8080")
    monkeypatch.setenv("NO_PROXY", "localhost, 127.0.0.1 , .corp.local")
    resolved = browser_auth.resolve_proxy_settings()
    assert resolved == {
        "server": "http://proxy.internal:8080",
        "username": "alice",
        "password": "p@ssword",
        "bypass": "localhost,127.0.0.1,.corp.local",
    }
    # Display string must never leak username or password
    assert browser_auth.proxy_display_server(resolved) == "http://proxy.internal:8080"

    # socks5h:// is converted to socks5:// for Chromium compatibility
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.setenv("ALL_PROXY", "socks5h://127.0.0.1:1080")
    assert browser_auth.resolve_proxy_settings()["server"] == "socks5://127.0.0.1:1080"

    # Scheme-less proxy defaults to http:// and IPv6 is bracketed
    assert browser_auth.parse_proxy_url("127.0.0.1:7890") == {"server": "http://127.0.0.1:7890"}
    assert browser_auth.parse_proxy_url("http://[::1]:8080") == {"server": "http://[::1]:8080"}

    # QQMUSIC_PROXY=none disables inherited env proxy
    monkeypatch.setenv("QQMUSIC_PROXY", "none")
    assert browser_auth.resolve_proxy_settings() is None


def test_launch_browser_forwards_proxy_and_disables_quic(monkeypatch) -> None:
    from types import SimpleNamespace
    from qqmusic_organizer import browser_auth

    captured: list[dict] = []

    class FakeChromium:
        def launch(self, **kwargs):
            captured.append(kwargs)
            return "BROWSER_OK"

    for key in ("QQMUSIC_PROXY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
    for key in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("QQMUSIC_BROWSER_PATH", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://user:pw@proxy.local:3128")

    pw = SimpleNamespace(chromium=FakeChromium())
    assert browser_auth._launch_browser(pw, headless=True) == "BROWSER_OK"
    assert captured[0]["proxy"] == {
        "server": "http://proxy.local:3128",
        "username": "user",
        "password": "pw",
    }
    assert "--disable-quic" in captured[0]["args"]


def test_goto_never_silently_disables_tls_unless_explicitly_opted_in(monkeypatch) -> None:
    from qqmusic_organizer import browser_auth

    seen_ignore: list[bool] = []

    class FakePage:
        def __init__(self, ignore: bool) -> None:
            self.ignore = ignore

        def goto(self, url, **kwargs):
            if not self.ignore:
                raise browser_auth.PlaywrightError("Page.goto: net::ERR_CERT_AUTHORITY_INVALID at https://y.qq.com/")

    class FakeContext:
        def __init__(self, ignore: bool) -> None:
            self.ignore = ignore
            self.closed = False

        def new_page(self):
            return FakePage(self.ignore)

        def close(self):
            self.closed = True

    class FakeBrowser:
        def new_context(self, **kwargs):
            ignore = bool(kwargs.get("ignore_https_errors", False))
            seen_ignore.append(ignore)
            return FakeContext(ignore)

    # Even with a proxy and custom CA env vars, TLS verification stays enabled unless explicitly opted in.
    monkeypatch.delenv("QQMUSIC_IGNORE_HTTPS_ERRORS", raising=False)
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/sandbox-proxy-ca.pem")
    proxy = {"server": "http://127.0.0.1:8080"}
    with pytest.raises(RuntimeError, match="QQMUSIC_IGNORE_HTTPS_ERRORS=1"):
        browser_auth._goto_with_proxy_ca_fallback(FakeBrowser(), {"proxy": proxy}, proxy_settings=proxy)
    assert seen_ignore == [False]

    # Explicit opt-in enables ignore_https_errors for trusted HTTPS-inspecting proxies.
    seen_ignore.clear()
    monkeypatch.setenv("QQMUSIC_IGNORE_HTTPS_ERRORS", "1")
    ctx, _ = browser_auth._goto_with_proxy_ca_fallback(FakeBrowser(), {"proxy": proxy}, proxy_settings=proxy)
    assert seen_ignore == [True]
    assert ctx.ignore is True


# ---------------------------------------------------------------------------
# Pure-HTTP QQ ptlogin2 and WeChat QR login full protocol tests (no Chromium)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "callback",
    [
        r"""ptuiCB('0','0','https:\/\/ssl.ptlogin2.graph.qq.com/check_sig?sig=test',0,'ok','O\'Reilly','extra');""",
        """ptuiCB("0","0","https://ssl.ptlogin2.graph.qq.com/check_sig?sig=test","0","ok");""",
        """ptuiCB('0','0','https://ssl.ptlogin2.graph.qq.com/check_sig?sig=test','0','ok','nickname', 1);""",
    ],
)
def test_ptui_callback_accepts_production_field_variations(callback: str) -> None:
    code, _, url, _, _, _ = parse_ptui_cb(callback)
    assert code == "0"
    assert url == "https://ssl.ptlogin2.graph.qq.com/check_sig?sig=test"


def test_qr_parse_errors_do_not_include_secrets() -> None:
    for parser in (parse_ptui_cb, parse_wx_poll):
        with pytest.raises(RuntimeError) as exc:
            parser("malformed response: SECRET_SIGNATURE")
        assert "SECRET_SIGNATURE" not in str(exc.value)


@pytest.mark.anyio
async def test_qq_check_sig_rejects_untrusted_redirect(tmp_path: Path) -> None:
    def no_network(request: httpx.Request) -> httpx.Response:
        raise AssertionError("An untrusted redirect must not make a request")

    async def no_login(cookie: str) -> dict:
        raise AssertionError("An untrusted redirect must not log in")

    session = HttpQRLoginSession(
        method="qq", timeout_seconds=30, qr_path=tmp_path / "qr.png",
        on_cookie=no_login, transport=httpx.MockTransport(no_network),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(no_network)) as client:
        session._client = client
        for target in (
            "https://not-qq.example/check_sig?sig=test",
            "https://ssl.ptlogin2.graph.qq.com@not-qq.example/check_sig",
            "http://ssl.ptlogin2.graph.qq.com/check_sig",
        ):
            with pytest.raises(RuntimeError, match="invalid check_sig redirect"):
                await session._exchange_qq_sigx_for_cookie(target)


@pytest.mark.anyio
async def test_qq_check_sig_rejects_untrusted_location_jump(tmp_path: Path) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.host == "ssl.ptlogin2.graph.qq.com":
            return httpx.Response(302, headers={"Location": "https://evil.example/jump"})
        raise AssertionError(f"Must not follow untrusted redirect to {request.url}")

    async def no_login(cookie: str) -> dict:
        raise AssertionError("An untrusted redirect must not log in")

    session = HttpQRLoginSession(
        method="qq",
        timeout_seconds=30,
        qr_path=tmp_path / "qr.png",
        on_cookie=no_login,
        transport=httpx.MockTransport(handler),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        session._client = client
        with pytest.raises(RuntimeError, match="untrusted redirect location"):
            await session._exchange_qq_sigx_for_cookie("https://ssl.ptlogin2.graph.qq.com/check_sig?sig=ok")
    assert requested == ["https://ssl.ptlogin2.graph.qq.com/check_sig?sig=ok"]


@pytest.mark.anyio
async def test_http_qq_ptlogin_full_protocol_flow(tmp_path: Path) -> None:
    poll_count = 0
    captured_cookies: list[str] = []
    expected_qrsig = "test-qrsig-abcdef"
    expected_token = str(ptqrtoken(expected_qrsig))

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        url = str(request.url)
        if "ssl.ptlogin2.qq.com/ptqrshow" in url:
            return httpx.Response(
                200,
                content=FAKE_PNG,
                headers={"Set-Cookie": f"qrsig={expected_qrsig}; Path=/; Domain=.ptlogin2.qq.com"},
            )
        if "ssl.ptlogin2.qq.com/ptqrlogin" in url:
            assert request.url.params["ptqrtoken"] == expected_token
            poll_count += 1
            if poll_count == 1:
                return httpx.Response(200, text="ptuiCB('66','0','','0','二维码未失效。', '')")
            if poll_count == 2:
                return httpx.Response(200, text="ptuiCB('67','0','','0','二维码认证中。', '')")
            return httpx.Response(
                200,
                text="ptuiCB('0','0','https://ssl.ptlogin2.graph.qq.com/check_sig?sig=ok','0','登录成功！', 'TestUser', 'extra');",
            )
        if "ssl.ptlogin2.graph.qq.com/check_sig" in url:
            return httpx.Response(
                302,
                headers=[
                    ("Location", "https://graph.qq.com/oauth2.0/login_jump"),
                    ("Set-Cookie", "p_skey=test_pskey_123; Path=/; Domain=graph.qq.com"),
                    ("Set-Cookie", "uin=o987654321; Path=/; Domain=.qq.com"),
                ],
            )
        if "graph.qq.com/oauth2.0/authorize" in url:
            body_text = request.content.decode("utf-8")
            assert "client_id=100497308" in body_text
            assert "from_ptlogin=1" in body_text
            assert "g_tk=" in body_text
            return httpx.Response(
                302,
                headers={"Location": "https://y.qq.com/portal/wx_redirect.html?login_type=1&code=QQ_CODE_999&surl=https://y.qq.com/"},
            )
        if "musicu.fcg" in url:
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["req"]["module"] == "QQConnectLogin.LoginServer"
            assert payload["req"]["method"] == "QQLogin"
            assert payload["req"]["param"]["code"] == "QQ_CODE_999"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "req": {
                        "code": 0,
                        "data": {
                            "musicid": 987654321,
                            "musickey": "Q_H_L_FAKE_KEY",
                            "openid": "OPENID_QQ",
                        },
                    },
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    async def on_cookie(raw_cookie: str) -> dict:
        captured_cookies.append(raw_cookie)
        return {"authenticated": True, "account_hint": "***4321", "playlist_count": 5}

    qr_path = tmp_path / "qq-qr.png"
    sess = HttpQRLoginSession(
        method="qq",
        timeout_seconds=60,
        qr_path=qr_path,
        on_cookie=on_cookie,
        transport=httpx.MockTransport(handler),
    )
    state, img = await sess.start()
    assert state.status == "waiting_for_scan"
    assert state.qr_mime_type == "image/png"
    assert img == FAKE_PNG
    assert qr_path.is_file()

    # First poll: 66 waiting
    s1 = await sess.wait(0)
    assert s1.status == "waiting_for_scan"
    # Second poll: 67 scanned
    s2 = await sess.wait(0)
    assert s2.status == "scanned"
    # Third poll: 0 confirmed -> check_sig -> authorize -> musicu.fcg -> authenticated
    s3 = await sess.wait(0)
    assert s3.status == "authenticated"
    assert s3.result["playlist_count"] == 5
    assert not qr_path.exists()
    assert len(captured_cookies) == 1
    assert "qm_keyst=Q_H_L_FAKE_KEY" in captured_cookies[0]
    assert "uin=987654321" in captured_cookies[0]
    assert "login_type=1" in captured_cookies[0]


@pytest.mark.anyio
async def test_http_wechat_qr_full_protocol_flow_and_expired(tmp_path: Path) -> None:
    fake_jpg = b"\xff\xd8\xff\xe0" + b"\x00" * 32
    wx_polls = 0
    captured_cookies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal wx_polls
        url = str(request.url)
        if "open.weixin.qq.com/connect/qrconnect" in url:
            return httpx.Response(200, text='<img class="js_qrcode_img" src="/connect/qrcode/WXUUID12345" />')
        if "open.weixin.qq.com/connect/qrcode/WXUUID12345" in url:
            return httpx.Response(200, content=fake_jpg)
        if "lp.open.weixin.qq.com/connect/l/qrconnect" in url:
            wx_polls += 1
            if wx_polls == 1:
                return httpx.Response(200, text="window.wx_errcode=404;window.wx_code='';")
            return httpx.Response(200, text="window.wx_errcode=405;window.wx_code='WX_CODE_777';")
        if "musicu.fcg" in url:
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["req"]["module"] == "music.login.LoginServer"
            assert payload["req"]["method"] == "Login"
            assert payload["req"]["param"]["code"] == "WX_CODE_777"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "req": {
                        "code": 0,
                        "data": {
                            "musicid": 1122334455,
                            "musickey": "W_X_FAKE_KEY",
                            "openid": "WX_OPENID",
                        },
                    },
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    async def on_cookie(raw_cookie: str) -> dict:
        captured_cookies.append(raw_cookie)
        return {"authenticated": True, "account_hint": "***4455", "playlist_count": 3}

    qr_path = tmp_path / "wx-qr.png"
    sess = HttpQRLoginSession(
        method="wechat",
        timeout_seconds=60,
        qr_path=qr_path,
        on_cookie=on_cookie,
        transport=httpx.MockTransport(handler),
    )
    state, img = await sess.start()
    assert state.qr_mime_type == "image/jpeg"
    assert Path(state.qr_image_path).suffix == ".jpg"
    assert img == fake_jpg

    s1 = await sess.wait(0)
    assert s1.status == "scanned"
    s2 = await sess.wait(0)
    assert s2.status == "authenticated"
    assert not Path(state.qr_image_path).exists()
    assert "wxuin=1122334455" in captured_cookies[0]
    assert "qm_keyst=W_X_FAKE_KEY" in captured_cookies[0]
    assert "login_type=2" in captured_cookies[0]
