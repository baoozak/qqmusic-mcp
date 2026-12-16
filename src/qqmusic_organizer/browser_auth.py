from __future__ import annotations

import os
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from playwright.sync_api import Browser, Error as PlaywrightError, sync_playwright

from .qqmusic import normalized_uin


LOGIN_URL = "https://y.qq.com/"
AUTH_COOKIE_NAMES = {"qm_keyst", "qqmusic_key"}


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


def _launch_installed_browser(playwright: Any) -> Browser:
    errors: list[str] = []
    override = os.environ.get("QQMUSIC_BROWSER_PATH", "").strip()
    if override:
        resolved_override = find_installed_browser()
        if resolved_override:
            try:
                return playwright.chromium.launch(executable_path=resolved_override, headless=False)
            except PlaywrightError as error:
                errors.append(f"QQMUSIC_BROWSER_PATH: {error.message.splitlines()[0]}")

    for channel in ("chrome", "msedge"):
        try:
            return playwright.chromium.launch(channel=channel, headless=False)
        except PlaywrightError as error:
            errors.append(f"{channel}: {error.message.splitlines()[0]}")

    discovered = find_installed_browser()
    if discovered:
        try:
            return playwright.chromium.launch(executable_path=discovered, headless=False)
        except PlaywrightError as error:
            errors.append(f"executable({discovered}): {error.message.splitlines()[0]}")

    try:
        return playwright.chromium.launch(headless=False)
    except PlaywrightError as error:
        errors.append(f"playwright-chromium: {error.message.splitlines()[0]}")

    hint = ""
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        hint = " Headless Linux detected (no DISPLAY/WAYLAND_DISPLAY); use 'qqmusic-mcp login --manual-cookie' instead."
    raise RuntimeError(
        "Could not launch Chrome, Edge, or Chromium (install one, set QQMUSIC_BROWSER_PATH, or run 'playwright install chromium')."
        + hint
        + " "
        + " | ".join(errors)
    )


def capture_qqmusic_cookie(
    timeout_seconds: int = 300,
    *,
    browser_launcher: Callable[[Any], Browser] = _launch_installed_browser,
) -> str:
    if not 30 <= timeout_seconds <= 1800:
        raise ValueError("login timeout must be between 30 and 1800 seconds")
    with sync_playwright() as playwright:
        browser = browser_launcher(playwright)
        context = browser.new_context()
        try:
            page = context.new_page()
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30_000)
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
            context.close()
            browser.close()
