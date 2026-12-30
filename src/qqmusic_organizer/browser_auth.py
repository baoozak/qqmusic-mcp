from __future__ import annotations

import base64
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from playwright.sync_api import Browser, BrowserContext, Error as PlaywrightError, Page, sync_playwright

from .qqmusic import normalized_uin


LOGIN_URL = "https://y.qq.com/"
AUTH_COOKIE_NAMES = {"qm_keyst", "qqmusic_key"}
QRLoginMethod = Literal["qq", "wechat"]
_DATA_PNG_RE = re.compile(r'data:image/png;base64,([A-Za-z0-9+/=]+)')
_PROXY_ENV_KEYS = ("QQMUSIC_PROXY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
_NO_PROXY_ENV_KEYS = ("QQMUSIC_NO_PROXY", "NO_PROXY", "no_proxy")
_CUSTOM_CA_ENV_KEYS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS")
_CERT_ERROR_TOKENS = (
    "ERR_CERT_AUTHORITY_INVALID",
    "ERR_CERT_COMMON_NAME_INVALID",
    "ERR_CERT_DATE_INVALID",
    "ERR_CERT_INVALID",
)


def parse_proxy_url(raw_url: str, *, bypass: str | None = None) -> dict[str, str] | None:
    """Convert an HTTP/HTTPS/SOCKS proxy URL (including user:pass or socks5h://)
    into Playwright's ProxySettings dict without ever exposing credentials in server.
    """
    value = raw_url.strip()
    if not value or value.lower() in ("none", "direct"):
        return None
    if "://" not in value:
        value = f"http://{value}"
    parsed = urlsplit(value)
    scheme = parsed.scheme.lower()
    if scheme == "socks5h":
        scheme = "socks5"
    elif scheme == "socks4a":
        scheme = "socks4"
    if scheme not in ("http", "https", "socks5", "socks4"):
        raise ValueError(f"unsupported proxy scheme: {parsed.scheme!r}")
    if not parsed.hostname:
        raise ValueError("proxy URL is missing a hostname")
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError("proxy URL has an invalid port") from error
    server = f"{scheme}://{host}:{port}" if port is not None else f"{scheme}://{host}"
    settings: dict[str, str] = {"server": server}
    if parsed.username is not None:
        settings["username"] = unquote(parsed.username)
    if parsed.password is not None:
        settings["password"] = unquote(parsed.password)
    if bypass:
        cleaned_bypass = ",".join(item.strip() for item in bypass.split(",") if item.strip())
        if cleaned_bypass:
            settings["bypass"] = cleaned_bypass
    return settings


def resolve_proxy_settings(explicit_proxy: str | None = None) -> dict[str, str] | None:
    """Resolve Playwright proxy settings from an explicit value or standard proxy env vars."""
    bypass = next((os.environ.get(key, "").strip() for key in _NO_PROXY_ENV_KEYS if os.environ.get(key, "").strip()), None)
    if explicit_proxy is not None:
        return parse_proxy_url(explicit_proxy, bypass=bypass)
    for key in _PROXY_ENV_KEYS:
        raw = os.environ.get(key, "").strip()
        if raw:
            return parse_proxy_url(raw, bypass=bypass)
    return None


def proxy_display_server(proxy_settings: dict[str, str] | None) -> str | None:
    """Return only scheme://host:port (never username or password) for diagnostics."""
    return proxy_settings["server"] if proxy_settings else None


def _ignore_https_errors_setting() -> bool | None:
    raw = os.environ.get("QQMUSIC_IGNORE_HTTPS_ERRORS", "").strip().lower()
    if raw in ("1", "true", "yes"):
        return True
    if raw in ("0", "false", "no"):
        return False
    return None


def _has_custom_ca_env() -> bool:
    return any(bool(os.environ.get(key, "").strip()) for key in _CUSTOM_CA_ENV_KEYS)


def _is_cert_error(error: Exception) -> bool:
    message = str(error)
    return any(token in message for token in _CERT_ERROR_TOKENS)


def _goto_with_proxy_ca_fallback(
    browser: Browser,
    context_kwargs: dict[str, Any],
    *,
    proxy_settings: dict[str, str] | None,
) -> tuple[BrowserContext, Page]:
    explicit_ignore = _ignore_https_errors_setting()
    initial_ignore = bool(explicit_ignore) if explicit_ignore is not None else False
    context = browser.new_context(ignore_https_errors=initial_ignore, **context_kwargs)
    page = context.new_page()
    try:
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30_000)
        return context, page
    except PlaywrightError as error:
        if (
            not initial_ignore
            and explicit_ignore is None
            and proxy_settings is not None
            and _has_custom_ca_env()
            and _is_cert_error(error)
        ):
            context.close()
            context = browser.new_context(ignore_https_errors=True, **context_kwargs)
            page = context.new_page()
            try:
                page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30_000)
                return context, page
            except Exception:
                context.close()
                raise
        context.close()
        if _is_cert_error(error) and proxy_settings is not None:
            raise RuntimeError(
                f"Proxy TLS certificate verification failed ({error.message.splitlines()[0]}). "
                "If your cloud VM uses an HTTPS inspecting proxy, set QQMUSIC_IGNORE_HTTPS_ERRORS=1."
            ) from error
        raise


def cookies_to_dict(cookies: list[dict[str, Any]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for cookie in cookies:
        name = cookie.get("name")
        value = cookie.get("value")
        if isinstance(name, str) and isinstance(value, str):
            result[name] = value
    return result


def login_cookie_is_ready(cookies: dict[str, str]) -> bool:
    return bool(normalized_uin(cookies) and AUTH_COOKIE_NAMES.intersection(cookies))


def cookie_header(cookies: dict[str, str]) -> str:
    if not login_cookie_is_ready(cookies):
        raise ValueError("QQ Music login cookies are incomplete")
    return "; ".join(f"{name}={value}" for name, value in sorted(cookies.items()))


def is_headless_environment() -> bool:
    forced = os.environ.get("QQMUSIC_HEADLESS", "").strip().lower()
    if forced in ("1", "true", "yes"):
        return True
    if forced in ("0", "false", "no"):
        return False
    if sys.platform.startswith("linux"):
        return not bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return False


def find_installed_browser() -> str | None:
    override = os.environ.get("QQMUSIC_BROWSER_PATH", "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file():
            return str(candidate.resolve())
        found_override = shutil.which(override)
        if found_override:
            return str(Path(found_override).resolve())

    if os.name == "nt":
        for name in ("chrome.exe", "msedge.exe"):
            found = shutil.which(name)
            if found:
                return str(Path(found).resolve())
        roots = [os.environ.get("LOCALAPPDATA"), os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")]
        relative_paths = (
            Path("Google/Chrome/Application/chrome.exe"),
            Path("Microsoft/Edge/Application/msedge.exe"),
        )
        for root in roots:
            if not root:
                continue
            for relative in relative_paths:
                candidate = Path(root) / relative
                if candidate.is_file():
                    return str(candidate.resolve())
        return None

    if sys.platform == "darwin":
        app_roots = (Path("/Applications"), Path.home() / "Applications")
        relative_apps = (
            Path("Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            Path("Chromium.app/Contents/MacOS/Chromium"),
            Path("Brave Browser.app/Contents/MacOS/Brave Browser"),
        )
        for root in app_roots:
            for relative in relative_apps:
                candidate = root / relative
                if candidate.is_file():
                    return str(candidate.resolve())
        for name in ("google-chrome", "chromium", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                return str(Path(found).resolve())
        return None

    # Linux and other POSIX systems
    linux_names = (
        "google-chrome",
        "google-chrome-stable",
        "microsoft-edge",
        "microsoft-edge-stable",
        "chromium",
        "chromium-browser",
        "brave-browser",
        "brave",
    )
    for name in linux_names:
        found = shutil.which(name)
        if found:
            return str(Path(found).resolve())
    linux_paths = (
        Path("/usr/bin/google-chrome"),
        Path("/usr/bin/google-chrome-stable"),
        Path("/usr/bin/microsoft-edge"),
        Path("/usr/bin/microsoft-edge-stable"),
        Path("/usr/bin/chromium"),
        Path("/usr/bin/chromium-browser"),
        Path("/snap/bin/chromium"),
        Path("/var/lib/flatpak/exports/bin/com.google.Chrome"),
        Path("/var/lib/flatpak/exports/bin/com.microsoft.Edge"),
        Path("/var/lib/flatpak/exports/bin/org.chromium.Chromium"),
    )
    for candidate in linux_paths:
        if candidate.is_file():
            return str(candidate.resolve())
    return None


def _chromium_launch_args(*, headless: bool, has_proxy: bool = False) -> list[str]:
    args: list[str] = []
    if has_proxy:
        # Prevent HTTP/3 QUIC UDP traffic from bypassing or failing on TCP-only HTTP egress proxies.
        args.append("--disable-quic")
    if sys.platform.startswith("linux"):
        args.append("--disable-dev-shm-usage")
        in_container = Path("/.dockerenv").exists() or os.geteuid() == 0 if hasattr(os, "geteuid") else False
        if headless or in_container:
            args.append("--no-sandbox")
    return args


def _launch_browser(
    playwright: Any,
    *,
    headless: bool,
    proxy: dict[str, str] | None = None,
) -> Browser:
    errors: list[str] = []
    proxy_settings = proxy if proxy is not None else resolve_proxy_settings()
    launch_args = _chromium_launch_args(headless=headless, has_proxy=proxy_settings is not None)
    extra: dict[str, Any] = {}
    if launch_args:
        extra["args"] = launch_args
    if proxy_settings is not None:
        extra["proxy"] = proxy_settings

    override = os.environ.get("QQMUSIC_BROWSER_PATH", "").strip()
    if override:
        resolved_override = find_installed_browser()
        if resolved_override:
            try:
                return playwright.chromium.launch(executable_path=resolved_override, headless=headless, **extra)
            except PlaywrightError as error:
                errors.append(f"QQMUSIC_BROWSER_PATH: {error.message.splitlines()[0]}")

    for channel in ("chrome", "msedge"):
        try:
            return playwright.chromium.launch(channel=channel, headless=headless, **extra)
        except PlaywrightError as error:
            errors.append(f"{channel}: {error.message.splitlines()[0]}")

    discovered = find_installed_browser()
    if discovered:
        try:
            return playwright.chromium.launch(executable_path=discovered, headless=headless, **extra)
        except PlaywrightError as error:
            errors.append(f"executable({discovered}): {error.message.splitlines()[0]}")

    try:
        return playwright.chromium.launch(headless=headless, **extra)
    except PlaywrightError as error:
        errors.append(f"playwright-chromium: {error.message.splitlines()[0]}")

    hint = ""
    if not headless and is_headless_environment():
        hint = " Headless Linux detected (no DISPLAY/WAYLAND_DISPLAY); use 'qqmusic-mcp login --qr' or 'qqmusic-mcp login --manual-cookie' instead."
    elif headless:
        hint = " Run 'qqmusic-mcp install-browser' (playwright install chromium) or set QQMUSIC_COOKIE / use qqmusic_login_with_cookie."
    raise RuntimeError(
        "Could not launch Chrome, Edge, or Chromium (install one, set QQMUSIC_BROWSER_PATH, or run 'qqmusic-mcp install-browser')."
        + hint
        + " "
        + " | ".join(errors)
    )


def _launch_installed_browser(playwright: Any) -> Browser:
    return _launch_browser(playwright, headless=False)


def _launch_headless_browser(playwright: Any) -> Browser:
    return _launch_browser(playwright, headless=True)


def capture_qqmusic_cookie(
    timeout_seconds: int = 300,
    *,
    browser_launcher: Callable[[Any], Browser] | None = None,
    proxy: str | None = None,
) -> str:
    if not 30 <= timeout_seconds <= 1800:
        raise ValueError("login timeout must be between 30 and 1800 seconds")
    proxy_settings = resolve_proxy_settings(proxy)
    launcher = browser_launcher or (lambda pw: _launch_browser(pw, headless=False, proxy=proxy_settings))
    with sync_playwright() as playwright:
        browser = launcher(playwright)
        context_kwargs: dict[str, Any] = {}
        if proxy_settings is not None:
            context_kwargs["proxy"] = proxy_settings
        context: BrowserContext | None = None
        try:
            context, _ = _goto_with_proxy_ca_fallback(browser, context_kwargs, proxy_settings=proxy_settings)
            print("请在打开的浏览器窗口中登录 QQ 音乐；检测到登录后会自动继续。", file=sys.stderr)
            deadline = time.monotonic() + timeout_seconds
            while time.monotonic() < deadline:
                cookies = cookies_to_dict(context.cookies([LOGIN_URL]))
                if login_cookie_is_ready(cookies):
                    time.sleep(1)
                    return cookie_header(cookies_to_dict(context.cookies([LOGIN_URL])))
                if not browser.is_connected():
                    raise RuntimeError("browser was closed before QQ Music login completed")
                time.sleep(1)
            raise TimeoutError(f"QQ Music login was not detected within {timeout_seconds} seconds")
        finally:
            if context is not None:
                context.close()
            browser.close()


# ---------------------------------------------------------------------------
# Headless QR-code login for cloud VMs (Grok Bot, ChatGPT Dots, Meta Muse, SSH)
# ---------------------------------------------------------------------------

def _write_qr_png(path: Path, png_bytes: bytes) -> None:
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
            handle.write(png_bytes)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _extract_qq_qr_png(page: Page) -> bytes:
    deadline = time.monotonic() + 20.0
    clicked_qr_switch = False
    while time.monotonic() < deadline:
        qq_frame = next(
            (frame for frame in page.frames if "graph.qq.com" in frame.url or "ptlogin2.qq.com" in frame.url),
            None,
        )
        if qq_frame is not None:
            if not clicked_qr_switch:
                try:
                    switch_btn = qq_frame.locator("text=扫码登录")
                    if switch_btn.count() > 0 and switch_btn.first.is_visible():
                        switch_btn.first.click(timeout=3000)
                        clicked_qr_switch = True
                        page.wait_for_timeout(1200)
                except PlaywrightError:
                    pass
            try:
                bg_url = qq_frame.evaluate(
                    """() => {
                        const candidates = document.querySelectorAll('.plain-qrcode, [class*="qrcode"]');
                        for (const el of candidates) {
                            const bg = getComputedStyle(el).backgroundImage || '';
                            if (bg.includes('data:image/png;base64,')) return bg;
                        }
                        for (const img of document.querySelectorAll('img')) {
                            if (img.src && img.src.startsWith('data:image/png;base64,')) return img.src;
                        }
                        return null;
                    }"""
                )
                if isinstance(bg_url, str):
                    match = _DATA_PNG_RE.search(bg_url)
                    if match:
                        raw = base64.b64decode(match.group(1))
                        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
                            return raw
            except PlaywrightError:
                pass
            for selector in (".scan-login-panel__qrcode", ".plain-qrcode", "img#qrlogin_img", "img.qr_img"):
                try:
                    loc = qq_frame.locator(selector).first
                    if loc.count() > 0 and loc.is_visible():
                        shot = loc.screenshot(type="png")
                        if shot.startswith(b"\x89PNG\r\n\x1a\n"):
                            return shot
                except PlaywrightError:
                    pass
        page.wait_for_timeout(500)

    # Fallback: screenshot the login modal itself so the user still gets a scannable QR image
    for fallback_sel in (".login-box", ".mod_popup", ".popup_login"):
        try:
            loc = page.locator(fallback_sel).first
            if loc.count() > 0 and loc.is_visible():
                return loc.screenshot(type="png")
        except PlaywrightError:
            pass
    raise RuntimeError("QQ login QR code did not appear within 20 seconds")


def _extract_wechat_qr_png(page: Page, context: BrowserContext) -> bytes:
    # Switch modal tab to 微信登录
    for tab_sel in ("a.login-box-tit__item:has-text('微信登录')", "a:has-text('微信登录')", "text=微信登录"):
        try:
            loc = page.locator(tab_sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=5000)
                break
        except PlaywrightError:
            continue

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        wx_frame = next(
            (frame for frame in page.frames if "open.weixin.qq.com" in frame.url or frame.name == "_login_frame_wechat_"),
            None,
        )
        if wx_frame is not None:
            try:
                qr_src = wx_frame.evaluate(
                    """() => {
                        for (const img of document.querySelectorAll('img.js_qrcode_img, img.web_qrcode_img, img[src*="/connect/qrcode/"]')) {
                            if (img.src && img.src.includes('/connect/qrcode/')) return img.src;
                        }
                        return null;
                    }"""
                )
                if isinstance(qr_src, str) and qr_src.startswith("https://"):
                    resp = context.request.get(qr_src, timeout=15_000)
                    if resp.ok:
                        body = resp.body()
                        if body.startswith(b"\x89PNG\r\n\x1a\n") or body.startswith(b"\xff\xd8\xff"):
                            return body
            except PlaywrightError:
                pass
            for selector in ("img.js_qrcode_img", "img.web_qrcode_img"):
                try:
                    loc = wx_frame.locator(selector).first
                    if loc.count() > 0 and loc.is_visible():
                        return loc.screenshot(type="png")
                except PlaywrightError:
                    pass
        page.wait_for_timeout(500)

    for fallback_sel in (".login-box", ".mod_popup"):
        try:
            loc = page.locator(fallback_sel).first
            if loc.count() > 0 and loc.is_visible():
                return loc.screenshot(type="png")
        except PlaywrightError:
            pass
    raise RuntimeError("WeChat login QR code did not appear within 20 seconds")


def detect_image_format(image_bytes: bytes) -> tuple[str, str]:
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    return "image/png", ".png"


@dataclass
class QRLoginState:
    login_id: str
    method: QRLoginMethod
    status: str  # starting | waiting_for_scan | authenticated | expired | failed | cancelled
    qr_image_path: str | None = None
    qr_mime_type: str = "image/png"
    expires_at: float = 0.0
    error: str | None = None
    result: dict[str, Any] | None = None


class HeadlessQRLoginSession:
    """Runs headless Playwright QR login in a dedicated worker thread so an async
    MCP server on a cloud VM can return the QR code image immediately and keep
    polling until the user scans with QQ or WeChat on their phone.
    """

    def __init__(
        self,
        *,
        method: QRLoginMethod = "qq",
        timeout_seconds: int = 180,
        qr_path: Path,
        on_cookie: Callable[[str], dict[str, Any]],
        browser_launcher: Callable[[Any], Browser] | None = None,
        proxy: str | None = None,
    ) -> None:
        if method not in ("qq", "wechat"):
            raise ValueError("method must be 'qq' or 'wechat'")
        if not 30 <= timeout_seconds <= 600:
            raise ValueError("timeout_seconds must be between 30 and 600")
        self.login_id = "qr-" + secrets.token_hex(6)
        self.method: QRLoginMethod = method
        self.timeout_seconds = timeout_seconds
        self.qr_path = qr_path
        self._proxy_settings = resolve_proxy_settings(proxy)
        self._on_cookie = on_cookie
        self._browser_launcher = browser_launcher or (
            lambda pw: _launch_browser(pw, headless=True, proxy=self._proxy_settings)
        )

        self._lock = threading.Lock()
        self._qr_ready = threading.Event()
        self._done = threading.Event()
        self._cancel = threading.Event()
        self._qr_png_bytes: bytes | None = None
        self._state = QRLoginState(
            login_id=self.login_id,
            method=method,
            status="starting",
            qr_image_path=str(qr_path),
            expires_at=time.monotonic() + timeout_seconds,
        )
        self._thread = threading.Thread(target=self._run, name=f"qqmusic-{self.login_id}", daemon=True)

    def start(self, ready_timeout: float = 40.0) -> tuple[QRLoginState, bytes]:
        self._thread.start()
        if not self._qr_ready.wait(timeout=ready_timeout):
            self.cancel()
            raise TimeoutError("Timed out while waiting for QQ Music QR code to load")
        with self._lock:
            state = QRLoginState(**self._state.__dict__)
            png = self._qr_png_bytes
        if state.status == "failed":
            raise RuntimeError(state.error or "Headless QR login failed to start")
        if png is None:
            raise RuntimeError("QR code image was not captured")
        return state, png

    def status(self) -> QRLoginState:
        with self._lock:
            return QRLoginState(**self._state.__dict__)

    def wait(self, wait_seconds: float = 0.0) -> QRLoginState:
        if wait_seconds > 0:
            self._done.wait(timeout=wait_seconds)
        return self.status()

    def cancel(self) -> None:
        self._cancel.set()
        self._done.set()
        self._cleanup_qr_file()

    def _cleanup_qr_file(self) -> None:
        try:
            self.qr_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _set_state(self, status: str, *, error: str | None = None, result: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._state.status = status
            if error is not None:
                self._state.error = error
            if result is not None:
                self._state.result = result

    def _run(self) -> None:
        try:
            with sync_playwright() as playwright:
                browser = self._browser_launcher(playwright)
                context_kwargs: dict[str, Any] = {"viewport": {"width": 1280, "height": 900}}
                if self._proxy_settings is not None:
                    context_kwargs["proxy"] = self._proxy_settings
                context: BrowserContext | None = None
                try:
                    context, page = _goto_with_proxy_ca_fallback(
                        browser,
                        context_kwargs,
                        proxy_settings=self._proxy_settings,
                    )
                    login_btn = page.locator("a.top_login__link").first
                    login_btn.wait_for(state="visible", timeout=15_000)
                    login_btn.click(timeout=10_000)
                    page.wait_for_timeout(2000)

                    if self.method == "wechat":
                        image_bytes = _extract_wechat_qr_png(page, context)
                    else:
                        image_bytes = _extract_qq_qr_png(page)

                    mime_type, ext = detect_image_format(image_bytes)
                    if self.qr_path.suffix.lower() != ext and self.qr_path.suffix.lower() in (".png", ".jpg", ".jpeg"):
                        self.qr_path = self.qr_path.with_suffix(ext)
                    _write_qr_png(self.qr_path, image_bytes)
                    deadline = time.monotonic() + self.timeout_seconds
                    with self._lock:
                        self._qr_png_bytes = image_bytes
                        self._state.status = "waiting_for_scan"
                        self._state.qr_image_path = str(self.qr_path)
                        self._state.qr_mime_type = mime_type
                        self._state.expires_at = deadline
                    self._qr_ready.set()

                    while not self._cancel.is_set() and time.monotonic() < deadline:
                        cookies = cookies_to_dict(context.cookies([LOGIN_URL]))
                        if login_cookie_is_ready(cookies):
                            time.sleep(1.0)
                            raw_cookie = cookie_header(cookies_to_dict(context.cookies([LOGIN_URL])))
                            result = self._on_cookie(raw_cookie)
                            self._cleanup_qr_file()
                            self._set_state("authenticated", result=result)
                            return
                        if not browser.is_connected():
                            self._cleanup_qr_file()
                            self._set_state("failed", error="headless browser disconnected before login completed")
                            return
                        self._cancel.wait(timeout=1.0)

                    self._cleanup_qr_file()
                    if self._cancel.is_set():
                        self._set_state("cancelled")
                    else:
                        self._set_state("expired", error=f"QR code expired after {self.timeout_seconds} seconds")
                finally:
                    if context is not None:
                        try:
                            context.close()
                        except Exception:
                            pass
                    try:
                        browser.close()
                    except Exception:
                        pass
        except Exception as error:
            self._cleanup_qr_file()
            self._set_state("failed", error=str(error))
            self._qr_ready.set()
        finally:
            self._done.set()
