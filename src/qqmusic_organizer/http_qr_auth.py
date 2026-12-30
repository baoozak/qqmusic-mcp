from __future__ import annotations

import asyncio
import json
import os
import random
import re
import secrets
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .qqmusic import gtk, normalized_uin


QRLoginMethod = Literal["qq", "wechat"]

PTLOGIN_APPID = "716027609"
PTLOGIN_DAID = "383"
QQ_CONNECT_CLIENT_ID = "100497308"
QQ_LOGIN_JUMP_URL = "https://graph.qq.com/oauth2.0/login_jump"
QQ_REDIRECT_URI = "https://y.qq.com/portal/wx_redirect.html?login_type=1&surl=https://y.qq.com/"
QQ_OAUTH_SCOPE = "get_user_info,get_app_friends"

WECHAT_APPID = "wx48db31d50e334801"
WECHAT_REDIRECT_URI = "https://y.qq.com/portal/wx_redirect.html?login_type=2&surl=https://y.qq.com/"
WECHAT_HREF = "https://y.qq.com/mediastyle/music_v17/src/css/popup_wechat.css#wechat_redirect"

MUSICU_URLS = (
    "https://u.y.qq.com/cgi-bin/musicu.fcg",
    "https://szu.y.qq.com/cgi-bin/musicu.fcg",
    "https://shu.y.qq.com/cgi-bin/musicu.fcg",
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_PTUI_CB_RE = re.compile(r"\s*\ufeff?\s*ptuiCB\s*\((.*)\)\s*;?\s*", re.DOTALL)
_PTUI_ARG_RE = re.compile(
    r"""\s*(?:'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)"|([0-9]+))\s*(?:,|$)""",
    re.DOTALL,
)
_JS_ESCAPE_RE = re.compile(r"""\\(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|(['"\\/]))""")
_QQ_CHECK_SIG_HOSTS = {"ssl.ptlogin2.graph.qq.com", "ssl.ptlogin2.qq.com"}
_QQ_JUMP_HOSTS = {"graph.qq.com", "ssl.ptlogin2.graph.qq.com", "ssl.ptlogin2.qq.com"}
_WX_UUID_RE = re.compile(r"/connect/qrcode/([A-Za-z0-9_-]+)")
_WX_POLL_RE = re.compile(r"wx_errcode\s*=\s*(\d+)\s*;\s*window\.wx_code\s*=\s*'([^']*)'")


def _is_allowed_https_url(url: str, allowed_hosts: set[str], *, required_path: str | None = None) -> bool:
    try:
        target = urlsplit(url)
    except ValueError:
        return False
    return (
        target.scheme == "https"
        and target.hostname in allowed_hosts
        and target.port in (None, 443)
        and target.username is None
        and target.password is None
        and (required_path is None or target.path == required_path)
    )


def ptqrtoken(qrsig: str) -> int:
    """Compute Tencent ptlogin hash33 token from the qrsig cookie."""
    value = 0
    for ch in qrsig:
        value += (value << 5) + ord(ch)
    return value & 0x7FFFFFFF


def parse_ptui_cb(body: str) -> tuple[str, str, str, str, str, str]:
    # Parse the protocol fields without executing JavaScript. Ignore additional
    # metadata: production callbacks can add fields after the nickname.
    match = _PTUI_CB_RE.fullmatch(body)
    if not match:
        raise RuntimeError("Unexpected ptqrlogin response format")

    def unescape(m: re.Match[str]) -> str:
        escaped = m.group(1) or m.group(2)
        return chr(int(escaped, 16)) if escaped else m.group(3)

    args = match.group(1)
    fields: list[str] = []
    pos = 0
    for index in range(6):
        arg = _PTUI_ARG_RE.match(args, pos)
        if not arg:
            # Nickname is display-only and isn't needed to complete sign-in.
            if index == 5:
                fields.append("")
                break
            raise RuntimeError("Unexpected ptqrlogin response fields")
        value = next(part for part in arg.groups() if part is not None)
        fields.append(_JS_ESCAPE_RE.sub(unescape, value))
        pos = arg.end()
    code, subcode, redirect_url, redirect, message, nickname = fields
    if not (code.isascii() and code.isdecimal()):
        raise RuntimeError("Unexpected ptqrlogin status format")
    return code, subcode, redirect_url, redirect, message, nickname


def parse_wx_poll(body: str) -> tuple[int, str]:
    match = _WX_POLL_RE.search(body)
    if not match:
        raise RuntimeError("Unexpected WeChat QR poll response format")
    return int(match.group(1)), match.group(2)


def detect_image_format(image_bytes: bytes) -> tuple[str, str]:
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    return "image/png", ".png"


def _write_qr_file(path: Path, image_bytes: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    fd, temporary = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=path.parent)
    try:
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(image_bytes)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _build_http_client(
    *,
    proxy: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    kwargs: dict[str, Any] = {
        "headers": {"User-Agent": USER_AGENT},
        "timeout": httpx.Timeout(20.0, connect=15.0),
        "follow_redirects": False,
        "transport": transport,
    }
    ignore_tls = os.environ.get("QQMUSIC_IGNORE_HTTPS_ERRORS", "").strip().lower()
    if ignore_tls in ("1", "true", "yes"):
        kwargs["verify"] = False

    if transport is None:
        raw_proxy = proxy if proxy is not None else os.environ.get("QQMUSIC_PROXY", "").strip()
        if raw_proxy:
            if raw_proxy.lower() in ("none", "direct"):
                kwargs["trust_env"] = False
            else:
                kwargs["proxy"] = raw_proxy
    return httpx.AsyncClient(**kwargs)


def _safe_qr_error(error: Exception) -> str:
    # HTTPX errors may include request URLs carrying auth codes or signatures.
    if isinstance(error, httpx.HTTPStatusError):
        return f"QQ Music login request failed (HTTP {error.response.status_code})"
    if isinstance(error, httpx.RequestError):
        return f"QQ Music login request failed ({type(error).__name__})"
    return str(error)


def _collect_cookies_dict(jar: httpx.Cookies, *extras: dict[str, str]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for cookie in jar.jar:
        if cookie.name and cookie.value is not None:
            merged[cookie.name] = cookie.value
    for extra in extras:
        for k, v in extra.items():
            if k and v:
                merged[k] = v
    return merged


def _format_cookie_header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{name}={value}" for name, value in sorted(cookies.items()) if value)


@dataclass
class HttpQRLoginState:
    login_id: str
    method: QRLoginMethod
    status: str  # starting | waiting_for_scan | scanned | authenticated | expired | rejected | failed | cancelled
    qr_image_path: str | None = None
    qr_mime_type: str = "image/png"
    expires_at: float = 0.0
    message: str | None = None
    error: str | None = None
    result: dict[str, Any] | None = None


class HttpQRLoginSession:
    """Pure-HTTP (httpx) QQ ptlogin2 and WeChat QR login session.

    Bypasses Chromium/Playwright completely and uses standard httpx requests
    (automatically honoring HTTPS_PROXY/HTTP_PROXY/ALL_PROXY/NO_PROXY/QQMUSIC_PROXY).
    """

    def __init__(
        self,
        *,
        method: QRLoginMethod = "qq",
        timeout_seconds: int = 180,
        qr_path: Path,
        on_cookie: Callable[[str], Awaitable[dict[str, Any]]],
        proxy: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if method not in ("qq", "wechat"):
            raise ValueError("method must be 'qq' or 'wechat'")
        if not 30 <= timeout_seconds <= 600:
            raise ValueError("timeout_seconds must be between 30 and 600")
        self.login_id = "qr-" + secrets.token_hex(6)
        self.method: QRLoginMethod = method
        self.timeout_seconds = timeout_seconds
        self.qr_path = qr_path
        self._on_cookie = on_cookie
        self._proxy = proxy
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

        # Protocol state
        self._qrsig: str | None = None
        self._ptqrtoken: int | None = None
        self._wx_uuid: str | None = None
        self._wx_last_code: int | None = None

        self._state = HttpQRLoginState(
            login_id=self.login_id,
            method=method,
            status="starting",
            qr_image_path=str(qr_path),
            expires_at=time.monotonic() + timeout_seconds,
        )

    def status(self) -> HttpQRLoginState:
        return HttpQRLoginState(**self._state.__dict__)

    def _cleanup_qr_file(self) -> None:
        try:
            self.qr_path.unlink(missing_ok=True)
        except OSError:
            pass

    async def _close_client(self) -> None:
        if self._client is not None:
            client = self._client
            self._client = None
            await client.aclose()

    async def cancel(self) -> None:
        self._cleanup_qr_file()
        await self._close_client()
        if self._state.status not in ("authenticated", "expired", "rejected", "failed"):
            self._state.status = "cancelled"
            self._state.qr_image_path = None

    async def start(self) -> tuple[HttpQRLoginState, bytes]:
        self._client = _build_http_client(proxy=self._proxy, transport=self._transport)
        try:
            if self.method == "wechat":
                image_bytes = await self._start_wechat()
            else:
                image_bytes = await self._start_qq()

            mime_type, ext = detect_image_format(image_bytes)
            if self.qr_path.suffix.lower() != ext and self.qr_path.suffix.lower() in (".png", ".jpg", ".jpeg"):
                self.qr_path = self.qr_path.with_suffix(ext)
            _write_qr_file(self.qr_path, image_bytes)

            self._state.status = "waiting_for_scan"
            self._state.qr_image_path = str(self.qr_path)
            self._state.qr_mime_type = mime_type
            self._state.expires_at = time.monotonic() + self.timeout_seconds
            self._state.message = (
                "请使用手机微信扫一扫登录 QQ 音乐" if self.method == "wechat" else "请使用手机 QQ 扫一扫登录 QQ 音乐"
            )
            return self.status(), image_bytes
        except Exception as error:
            self._cleanup_qr_file()
            await self._close_client()
            self._state.status = "failed"
            self._state.error = _safe_qr_error(error)
            raise

    async def _start_qq(self) -> bytes:
        assert self._client is not None
        resp = await self._client.get(
            "https://ssl.ptlogin2.qq.com/ptqrshow",
            params={
                "appid": PTLOGIN_APPID,
                "e": "2",
                "l": "M",
                "s": "8",
                "d": "72",
                "v": "4",
                "t": f"{random.random():.16f}",
                "daid": PTLOGIN_DAID,
                "pt_3rd_aid": QQ_CONNECT_CLIENT_ID,
            },
            headers={"Referer": "https://xui.ptlogin2.qq.com/"},
        )
        resp.raise_for_status()
        qrsig = resp.cookies.get("qrsig") or self._client.cookies.get("qrsig")
        if not qrsig:
            raise RuntimeError("QQ ptqrshow did not return a qrsig cookie")
        if not resp.content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise RuntimeError("QQ ptqrshow did not return a valid PNG QR code")
        self._qrsig = qrsig
        self._ptqrtoken = ptqrtoken(qrsig)
        return resp.content

    async def _start_wechat(self) -> bytes:
        assert self._client is not None
        page = await self._client.get(
            "https://open.weixin.qq.com/connect/qrconnect",
            params={
                "appid": WECHAT_APPID,
                "redirect_uri": WECHAT_REDIRECT_URI,
                "response_type": "code",
                "scope": "snsapi_login",
                "state": "STATE",
                "href": WECHAT_HREF,
            },
            headers={"Referer": "https://y.qq.com/"},
        )
        page.raise_for_status()
        match = _WX_UUID_RE.search(page.text)
        if not match:
            raise RuntimeError("WeChat qrconnect page did not contain a QR UUID")
        self._wx_uuid = match.group(1)
        img = await self._client.get(
            f"https://open.weixin.qq.com/connect/qrcode/{self._wx_uuid}",
            headers={"Referer": "https://open.weixin.qq.com/"},
        )
        img.raise_for_status()
        if not (img.content.startswith(b"\xff\xd8\xff") or img.content.startswith(b"\x89PNG\r\n\x1a\n")):
            raise RuntimeError("WeChat qrcode endpoint did not return a valid image")
        return img.content

    async def wait(self, wait_seconds: float = 0.0) -> HttpQRLoginState:
        if self._state.status in ("authenticated", "expired", "rejected", "failed", "cancelled"):
            return self.status()
        if self._client is None:
            self._state.status = "failed"
            self._state.error = "QR login session is not active"
            return self.status()

        poll_deadline = min(self._state.expires_at, time.monotonic() + max(0.0, wait_seconds))
        first_attempt = True
        try:
            while first_attempt or time.monotonic() < poll_deadline:
                first_attempt = False
                if time.monotonic() >= self._state.expires_at:
                    self._cleanup_qr_file()
                    await self._close_client()
                    self._state.status = "expired"
                    self._state.qr_image_path = None
                    self._state.error = f"QR code expired after {self.timeout_seconds} seconds"
                    return self.status()

                remaining = max(1.0, poll_deadline - time.monotonic())
                if self.method == "wechat":
                    done = await self._poll_wechat_once(timeout_seconds=min(remaining, 15.0))
                else:
                    done = await self._poll_qq_once()
                if done:
                    return self.status()

                if time.monotonic() >= poll_deadline:
                    break
                if self.method == "qq":
                    await asyncio.sleep(min(1.5, max(0.1, poll_deadline - time.monotonic())))
        except Exception as error:
            self._cleanup_qr_file()
            await self._close_client()
            self._state.status = "failed"
            self._state.qr_image_path = None
            self._state.error = _safe_qr_error(error)
            return self.status()

        return self.status()

    async def _poll_qq_once(self) -> bool:
        assert self._client is not None and self._ptqrtoken is not None
        resp = await self._client.get(
            "https://ssl.ptlogin2.qq.com/ptqrlogin",
            params={
                "u1": QQ_LOGIN_JUMP_URL,
                "ptqrtoken": str(self._ptqrtoken),
                "ptredirect": "0",
                "h": "1",
                "t": "1",
                "g": "1",
                "from_ui": "1",
                "ptlang": "2052",
                "action": f"0-0-{int(time.time() * 1000)}",
                "js_ver": "24090616",
                "js_type": "1",
                "pt_uistyle": "40",
                "aid": PTLOGIN_APPID,
                "daid": PTLOGIN_DAID,
                "pt_3rd_aid": QQ_CONNECT_CLIENT_ID,
            },
            headers={"Referer": "https://xui.ptlogin2.qq.com/"},
        )
        resp.raise_for_status()
        code, _subcode, sigx_url, _redirect, msg, _nick = parse_ptui_cb(resp.text)
        if code == "66":
            self._state.status = "waiting_for_scan"
            self._state.message = msg or "二维码未失效，等待扫码"
            return False
        if code == "67":
            self._state.status = "scanned"
            self._state.message = msg or "已扫码，请在手机 QQ 上确认登录"
            return False
        if code == "65":
            self._cleanup_qr_file()
            await self._close_client()
            self._state.status = "expired"
            self._state.qr_image_path = None
            self._state.error = msg or "二维码已失效"
            return True
        if code == "68":
            self._cleanup_qr_file()
            await self._close_client()
            self._state.status = "rejected"
            self._state.qr_image_path = None
            self._state.error = msg or "手机端已拒绝本次登录"
            return True
        if code == "0":
            if not sigx_url:
                raise RuntimeError("QQ ptqrlogin succeeded without a check_sig redirect URL")
            raw_cookie = await self._exchange_qq_sigx_for_cookie(sigx_url)
            result = await self._on_cookie(raw_cookie)
            self._cleanup_qr_file()
            await self._close_client()
            self._state.status = "authenticated"
            self._state.qr_image_path = None
            self._state.message = "QQ 扫码登录成功"
            self._state.result = result
            return True
        raise RuntimeError(f"Unexpected QQ ptqrlogin status {code}")

    async def _exchange_qq_sigx_for_cookie(self, sigx_url: str) -> str:
        assert self._client is not None
        if not _is_allowed_https_url(sigx_url, _QQ_CHECK_SIG_HOSTS, required_path="/check_sig"):
            raise RuntimeError("QQ ptqrlogin returned an invalid check_sig redirect")
        # Step 1: check_sig sets graph.qq.com p_skey / skey / uin cookies.
        sig_resp = await self._client.get(sigx_url, headers={"Referer": "https://xui.ptlogin2.qq.com/"})
        if sig_resp.status_code not in (200, 301, 302):
            sig_resp.raise_for_status()

        p_skey = (
            sig_resp.cookies.get("p_skey")
            or self._client.cookies.get("p_skey", domain="graph.qq.com")
            or self._client.cookies.get("p_skey")
        )
        jump_location = sig_resp.headers.get("location")
        if not p_skey and jump_location:
            if not _is_allowed_https_url(jump_location, _QQ_JUMP_HOSTS):
                raise RuntimeError("QQ check_sig returned an untrusted redirect location")
            jump = await self._client.get(jump_location)
            p_skey = jump.cookies.get("p_skey") or self._client.cookies.get("p_skey")
        if not p_skey:
            raise RuntimeError("QQ check_sig did not provide p_skey for OAuth authorization")

        # Step 2: POST graph.qq.com/oauth2.0/authorize (exact form fields from Tencent qlogin_v2.js).
        show_referer = "https://graph.qq.com/oauth2.0/show?" + urlencode(
            {
                "which": "Login",
                "display": "pc",
                "response_type": "code",
                "client_id": QQ_CONNECT_CLIENT_ID,
                "redirect_uri": QQ_REDIRECT_URI,
                "scope": QQ_OAUTH_SCOPE,
                "state": "state",
            }
        )
        auth_resp = await self._client.post(
            "https://graph.qq.com/oauth2.0/authorize",
            data={
                "response_type": "code",
                "client_id": QQ_CONNECT_CLIENT_ID,
                "redirect_uri": QQ_REDIRECT_URI,
                "scope": QQ_OAUTH_SCOPE,
                "state": "state",
                "switch": "",
                "from_ptlogin": "1",
                "src": "1",
                "update_auth": "1",
                "openapi": "1010_1030",
                "g_tk": str(gtk(p_skey)),
                "auth_time": str(int(time.time() * 1000)),
                "ui": str(uuid.uuid4()).upper(),
            },
            headers={
                "Referer": show_referer,
                "Origin": "https://graph.qq.com",
            },
        )
        location = auth_resp.headers.get("location", "")
        code_values = parse_qs(urlsplit(location).query).get("code") if location else None
        if not code_values or not code_values[0]:
            raise RuntimeError(
                f"QQ OAuth authorize did not return an authorization code (status={auth_resp.status_code})"
            )
        auth_code = code_values[0]

        # Step 3: Exchange OAuth code via u.y.qq.com/cgi-bin/musicu.fcg (exact payload from wx_redirect.html).
        rpc_payload = {
            "comm": {"g_tk": gtk(p_skey), "platform": "yqq", "ct": 24, "cv": 0},
            "req": {
                "module": "QQConnectLogin.LoginServer",
                "method": "QQLogin",
                "param": {"code": auth_code},
            },
        }
        return await self._exchange_musicu_login(rpc_payload, login_type="1")

    async def _poll_wechat_once(self, *, timeout_seconds: float) -> bool:
        assert self._client is not None and self._wx_uuid is not None
        params: dict[str, str] = {"uuid": self._wx_uuid, "_": str(int(time.time() * 1000))}
        if self._wx_last_code is not None:
            params["last"] = str(self._wx_last_code)
        try:
            resp = await self._client.get(
                "https://lp.open.weixin.qq.com/connect/l/qrconnect",
                params=params,
                headers={"Referer": "https://open.weixin.qq.com/"},
                timeout=timeout_seconds,
            )
        except httpx.ReadTimeout:
            return False
        resp.raise_for_status()
        errcode, wx_code = parse_wx_poll(resp.text)
        if errcode == 408:
            self._state.status = "waiting_for_scan"
            self._state.message = "等待微信扫码"
            return False
        if errcode == 404:
            self._wx_last_code = 404
            self._state.status = "scanned"
            self._state.message = "已扫码，请在手机微信上确认登录"
            return False
        if errcode == 402:
            self._cleanup_qr_file()
            await self._close_client()
            self._state.status = "expired"
            self._state.qr_image_path = None
            self._state.error = "微信二维码已失效"
            return True
        if errcode == 403:
            self._cleanup_qr_file()
            await self._close_client()
            self._state.status = "rejected"
            self._state.qr_image_path = None
            self._state.error = "手机微信已取消本次登录"
            return True
        if errcode == 405 and wx_code:
            rpc_payload = {
                "comm": {
                    "g_tk": 5381,
                    "platform": "yqq",
                    "ct": 24,
                    "cv": 0,
                    "tmeAppID": "qqmusic",
                    "tmeLoginType": "1",
                },
                "req": {
                    "module": "music.login.LoginServer",
                    "method": "Login",
                    "param": {"strAppid": WECHAT_APPID, "code": wx_code},
                },
            }
            raw_cookie = await self._exchange_musicu_login(rpc_payload, login_type="2")
            result = await self._on_cookie(raw_cookie)
            self._cleanup_qr_file()
            await self._close_client()
            self._state.status = "authenticated"
            self._state.qr_image_path = None
            self._state.message = "微信扫码登录成功"
            self._state.result = result
            return True
        raise RuntimeError(f"Unexpected WeChat QR errcode={errcode}")

    async def _exchange_musicu_login(self, rpc_payload: dict[str, Any], *, login_type: str) -> str:
        assert self._client is not None
        last_error: str | None = None
        for endpoint in MUSICU_URLS:
            resp = await self._client.post(
                endpoint,
                content=json.dumps(rpc_payload, separators=(",", ":")).encode("utf-8"),
                headers={
                    "Accept": "*/*",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Origin": "https://y.qq.com",
                    "Referer": "https://y.qq.com/portal/wx_redirect.html",
                },
            )
            if resp.status_code != 200:
                last_error = f"HTTP {resp.status_code} from {endpoint}"
                continue
            body = resp.json()
            req_part = body.get("req") if isinstance(body, dict) else None
            req_code = req_part.get("code") if isinstance(req_part, dict) else None
            if body.get("code") != 0 or req_code != 0:
                last_error = f"musicu login returned code={body.get('code')} req.code={req_code}"
                continue

            data = req_part.get("data") if isinstance(req_part, dict) and isinstance(req_part.get("data"), dict) else {}
            synthesized: dict[str, str] = {"login_type": login_type}
            musicid = data.get("str_musicid") or data.get("musicid") or data.get("uin")
            musickey = data.get("musickey") or data.get("qqmusic_key") or data.get("qm_keyst")
            if musicid is not None and str(musicid).strip():
                uid = str(musicid).strip()
                if login_type == "2":
                    synthesized["wxuin"] = uid
                synthesized["uin"] = uid
            if isinstance(musickey, str) and musickey.strip():
                key = musickey.strip()
                synthesized["qm_keyst"] = key
                synthesized["qqmusic_key"] = key
            for src_key, dst_key in (
                ("euin", "euin"),
                ("openid", "wxopenid" if login_type == "2" else "psrf_qqopenid"),
                ("unionid", "wxunionid"),
                ("access_token", "psrf_qqaccess_token"),
                ("refresh_token", "psrf_qqrefresh_token"),
            ):
                val = data.get(src_key)
                if isinstance(val, str) and val.strip():
                    synthesized[dst_key] = val.strip()

            merged = _collect_cookies_dict(self._client.cookies, dict(resp.cookies.items()), synthesized)
            if not normalized_uin(merged) or not (merged.get("qm_keyst") or merged.get("qqmusic_key")):
                last_error = "QQ Music login succeeded but returned incomplete credentials"
                continue
            return _format_cookie_header(merged)

        raise RuntimeError(last_error or "QQ Music login token exchange failed")
