from __future__ import annotations

import os
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from playwright.sync_api import Browser, BrowserContext, Error as PlaywrightError, Page, sync_playwright

from .qqmusic import normalized_uin


LOGIN_URL = "https://y.qq.com/"
AUTH_COOKIE_NAMES = {"qm_keyst", "qqmusic_key"}
_PROXY_ENV_KEYS = ("QQMUSIC_PROXY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
_NO_PROXY_ENV_KEYS = ("QQMUSIC_NO_PROXY", "NO_PROXY", "no_proxy")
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


def _is_cert_error(error: Exception) -> bool:
    message = str(error)
    return any(token in message for token in _CERT_ERROR_TOKENS)


def _goto_with_proxy_ca_fallback(
    browser: Browser,
    context_kwargs: dict[str, Any],
    *,
    proxy_settings: dict[str, str] | None,
) -> tuple[BrowserContext, Page]:
    # Never silently disable TLS verification; require explicit user opt-in.
    ignore_https = _ignore_https_errors_setting() is True
    context = browser.new_context(ignore_https_errors=ignore_https, **context_kwargs)
    page = context.new_page()
    try:
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30_000)
        return context, page
    except PlaywrightError as error:
        context.close()
        if not ignore_https and _is_cert_error(error) and proxy_settings is not None:
            raise RuntimeError(
                f"Proxy TLS certificate verification failed ({error.message.splitlines()[0]}). "
                "If your environment uses a trusted HTTPS-inspecting proxy, explicitly set QQMUSIC_IGNORE_HTTPS_ERRORS=1."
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
    raise RuntimeError(
        "Could not launch Chrome, Edge, or Chromium (install one, set QQMUSIC_BROWSER_PATH, or use 'qqmusic-mcp login --qr')."
        + hint
        + " "
        + " | ".join(errors)
    )


def _launch_installed_browser(playwright: Any) -> Browser:
    return _launch_browser(playwright, headless=False)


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
