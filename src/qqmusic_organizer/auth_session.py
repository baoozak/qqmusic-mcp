from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any

from .browser_auth import (
    find_installed_browser,
    is_headless_environment,
    proxy_display_server,
    resolve_proxy_settings,
)
from .http_qr_auth import HttpQRLoginSession, QRLoginMethod
from .qqmusic import AuthenticationError, QQMusicClient, parse_cookie
from .session_cache import default_session_path, delete_cookie, detect_session_backend, load_cookie, save_cookie
from .storage import Storage, default_data_dir


def read_env_cookie() -> tuple[str, str] | None:
    """Check non-interactive cloud VM cookie sources (env var or secret file)."""
    raw_env = os.environ.get("QQMUSIC_COOKIE", "").strip()
    if raw_env:
        return raw_env, "env:QQMUSIC_COOKIE"
    cookie_file = os.environ.get("QQMUSIC_COOKIE_FILE", "").strip()
    if cookie_file:
        path = Path(cookie_file).expanduser()
        if path.is_file():
            raw_file = path.read_text(encoding="utf-8").strip()
            if raw_file:
                return raw_file, "file:QQMUSIC_COOKIE_FILE"
    return None


class SessionManager:
    """Lazy, hot-reloading session manager so MCP servers start cleanly on
    headless cloud VMs (Grok Bot, ChatGPT Dots, Meta Muse) even before login,
    and pick up sessions from QR login, MCP cookie tool, env vars, or CLI login.
    """

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        cache_path: Path | None = None,
        client_factory: Any = QQMusicClient,
        qr_session_factory: Any = HttpQRLoginSession,
    ) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.cache_path = cache_path or default_session_path(self.data_dir)
        self._client_factory = client_factory
        self._qr_session_factory = qr_session_factory
        self._client: QQMusicClient | None = None
        self._pending_memory_cookie: str | None = None
        self._loaded_cache_mtime: float | None = None
        self._cookie_source: str | None = None
        self._active_qr: HttpQRLoginSession | None = None

    @property
    def active_client(self) -> QQMusicClient | None:
        return self._client

    def _current_cache_mtime(self) -> float | None:
        try:
            return self.cache_path.stat().st_mtime
        except OSError:
            return None

    def _replace_client(self, new_client: QQMusicClient | None, *, source: str | None, cache_mtime: float | None) -> None:
        old = self._client
        self._client = new_client
        self._cookie_source = source
        self._loaded_cache_mtime = cache_mtime
        if old is not None and old is not new_client:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(old.close())
            except RuntimeError:
                try:
                    asyncio.run(old.close())
                except Exception:
                    pass

    def try_get_client(self) -> QQMusicClient | None:
        # Hot-reload if another process (e.g., 'qqmusic-mcp login --qr') updated the session cache.
        cache_mtime = self._current_cache_mtime()
        if self._client is not None:
            if cache_mtime is not None and self._loaded_cache_mtime is not None and cache_mtime != self._loaded_cache_mtime:
                pass  # fall through to reload
            else:
                return self._client

        if self._pending_memory_cookie is not None:
            raw_cookie = self._pending_memory_cookie
            self._pending_memory_cookie = None
            parse_cookie(raw_cookie)
            client = self._client_factory(raw_cookie)
            self._replace_client(client, source="memory", cache_mtime=cache_mtime)
            return client

        env_pair = read_env_cookie()
        if env_pair is not None:
            raw_cookie, source = env_pair
            parse_cookie(raw_cookie)
            client = self._client_factory(raw_cookie)
            self._replace_client(client, source=source, cache_mtime=cache_mtime)
            return client

        try:
            cached = load_cookie(self.cache_path)
        except (OSError, UnicodeDecodeError, RuntimeError, ValueError):
            cached = None

        if cached is not None:
            try:
                parse_cookie(cached)
            except ValueError:
                return None
            client = self._client_factory(cached)
            self._replace_client(client, source="cache", cache_mtime=cache_mtime)
            return client

        return None

    def require_client(self) -> QQMusicClient:
        client = self.try_get_client()
        if client is None:
            raise AuthenticationError(
                "QQ Music is not logged in yet. Call qqmusic_login_qr_start(method='qq' or 'wechat') "
                "to get a QR code to scan, call qqmusic_login_with_cookie, or set QQMUSIC_COOKIE."
            )
        return client

    def _validate_and_activate_sync(self, raw_cookie: str, *, persist: bool = True) -> dict[str, Any]:
        parse_cookie(raw_cookie)

        async def _verify() -> tuple[int, str | None]:
            client = self._client_factory(raw_cookie)
            try:
                count = len(await client.list_created_playlists())
                uin = getattr(client, "uin", None)
                return count, uin
            finally:
                await client.close()

        playlist_count, uin = asyncio.run(_verify())

        if persist:
            save_cookie(self.cache_path, raw_cookie)
            # Clear cached client so the main MCP event loop builds a fresh AsyncClient from cache.
            self._pending_memory_cookie = None
            self._replace_client(None, source=None, cache_mtime=None)
        else:
            self._pending_memory_cookie = raw_cookie
            self._replace_client(None, source=None, cache_mtime=None)

        return {
            "authenticated": True,
            "account_hint": f"***{uin[-4:]}" if uin else None,
            "playlist_count": playlist_count,
            "persisted": persist,
            "session_backend": detect_session_backend(self.cache_path) if persist else "memory",
        }

    async def login_with_cookie(self, raw_cookie: str, *, persist: bool = True) -> dict[str, Any]:
        parse_cookie(raw_cookie)
        client = self._client_factory(raw_cookie)
        try:
            playlist_count = len(await client.list_created_playlists())
        except Exception:
            await client.close()
            raise

        if persist:
            save_cookie(self.cache_path, raw_cookie)
            cache_mtime = self._current_cache_mtime()
            source = "cache"
        else:
            cache_mtime = None
            source = "memory"

        if self._active_qr is not None:
            await self._active_qr.cancel()
            self._active_qr = None

        self._replace_client(client, source=source, cache_mtime=cache_mtime)
        return {
            "authenticated": True,
            "account_hint": f"***{client.uin[-4:]}" if client.uin else None,
            "playlist_count": playlist_count,
            "persisted": persist,
            "session_backend": detect_session_backend(self.cache_path) if persist else "memory",
        }

    async def start_qr_login(
        self,
        *,
        method: QRLoginMethod = "qq",
        timeout_seconds: int = 180,
        proxy: str | None = None,
    ) -> tuple[dict[str, Any], bytes]:
        if self._active_qr is not None:
            await self._active_qr.cancel()
            self._active_qr = None

        qr_dir = self.data_dir / "qr"
        qr_dir.mkdir(parents=True, exist_ok=True)
        qr_path = qr_dir / f"login-{int(time.time())}.png"

        async def _activate_from_qr(raw_cookie: str) -> dict[str, Any]:
            # Activate without cancelling the currently completing QR session inside itself.
            parse_cookie(raw_cookie)
            client = self._client_factory(raw_cookie)
            try:
                playlist_count = len(await client.list_created_playlists())
            except Exception:
                await client.close()
                raise
            save_cookie(self.cache_path, raw_cookie)
            cache_mtime = self._current_cache_mtime()
            self._replace_client(client, source="cache", cache_mtime=cache_mtime)
            return {
                "authenticated": True,
                "account_hint": f"***{client.uin[-4:]}" if client.uin else None,
                "playlist_count": playlist_count,
                "persisted": True,
                "session_backend": detect_session_backend(self.cache_path),
            }

        session_kwargs: dict[str, Any] = {
            "method": method,
            "timeout_seconds": timeout_seconds,
            "qr_path": qr_path,
            "on_cookie": _activate_from_qr,
        }
        if proxy is not None:
            session_kwargs["proxy"] = proxy
        session = self._qr_session_factory(**session_kwargs)
        self._active_qr = session
        state, image_bytes = await session.start()
        remaining = max(0, int(state.expires_at - time.monotonic()))
        payload = {
            "login_id": state.login_id,
            "method": state.method,
            "engine": "http",
            "status": state.status,
            "message": state.message,
            "qr_image_path": state.qr_image_path,
            "qr_mime_type": state.qr_mime_type,
            "proxy": proxy_display_server(resolve_proxy_settings(proxy)),
            "expires_in_seconds": remaining,
            "instructions": (
                f"Show the attached {state.method.upper()} QR code image (or file at {state.qr_image_path}) "
                "to the user and ask them to scan and confirm on their phone. Then call "
                f"qqmusic_login_qr_status(login_id='{state.login_id}', wait_seconds=25) to complete login."
            ),
        }
        return payload, image_bytes

    async def check_qr_login(self, login_id: str | None = None, wait_seconds: int = 20) -> dict[str, Any]:
        if not 0 <= wait_seconds <= 60:
            raise ValueError("wait_seconds must be between 0 and 60")
        session = self._active_qr
        if session is None:
            if self.try_get_client() is not None:
                return {"authenticated": True, "status": "authenticated", "detail": "already logged in"}
            return {"authenticated": False, "status": "none", "detail": "no active QR login session; call qqmusic_login_qr_start"}
        if login_id and session.login_id != login_id:
            raise ValueError(f"unknown or superseded login_id: {login_id}")

        state = await session.wait(float(wait_seconds))
        remaining = max(0, int(state.expires_at - time.monotonic()))
        if state.status == "authenticated":
            self._active_qr = None
            return {
                "login_id": state.login_id,
                "method": state.method,
                "status": "authenticated",
                "message": state.message,
                **(state.result or {"authenticated": True}),
            }
        if state.status in ("expired", "rejected", "failed", "cancelled"):
            self._active_qr = None
        return {
            "login_id": state.login_id,
            "method": state.method,
            "status": state.status,
            "message": state.message,
            "authenticated": False,
            "qr_image_path": state.qr_image_path if state.status in ("waiting_for_scan", "scanned") else None,
            "expires_in_seconds": remaining if state.status in ("waiting_for_scan", "scanned") else 0,
            "error": state.error,
        }

    async def logout(self) -> dict[str, Any]:
        if self._active_qr is not None:
            await self._active_qr.cancel()
            self._active_qr = None
        delete_cookie(self.cache_path)
        if os.name != "nt":
            delete_cookie(self.data_dir / "session.dpapi")
        self._pending_memory_cookie = None
        self._replace_client(None, source=None, cache_mtime=None)
        return {"authenticated": False, "logged_out": True}

    def unauthenticated_status(self, storage: Storage, *, reason: str | None = None) -> dict[str, Any]:
        capability = storage.write_capability()
        qr_state = self._active_qr.status() if self._active_qr is not None else None
        try:
            proxy_info = proxy_display_server(resolve_proxy_settings())
        except ValueError:
            proxy_info = "invalid"
        return {
            "authenticated": False,
            "login_required": True,
            "detail": reason or "QQ Music session is not configured yet.",
            "account_hint": None,
            "liked_found": False,
            "liked_song_count": None,
            "created_playlist_count": 0,
            "write_enabled": bool(capability.get("write_enabled")),
            "write_capability_detail": capability.get("detail"),
            "headless": is_headless_environment(),
            "browser_detected": find_installed_browser() is not None,
            "qr_login_engine": "http",
            "proxy": proxy_info,
            "session_backend": detect_session_backend(self.cache_path),
            "qr_login_active": bool(qr_state and qr_state.status in ("waiting_for_scan", "scanned")),
            "qr_login_id": qr_state.login_id if (qr_state and qr_state.status in ("waiting_for_scan", "scanned")) else None,
            "login_methods": [
                "Call qqmusic_login_qr_start(method='qq' or 'wechat') to fetch a scannable QR code over pure HTTP (no Chromium required), then poll qqmusic_login_qr_status.",
                "Or set QQMUSIC_COOKIE / QQMUSIC_COOKIE_FILE in the cloud VM environment.",
                "Or call qqmusic_login_with_cookie(cookie=...) if the user provides a QQ Music Cookie.",
                "Or run 'qqmusic-mcp login --qr' or 'qqmusic-mcp login --cookie-stdin' in the VM shell.",
            ],
        }

    async def close(self) -> None:
        if self._active_qr is not None:
            await self._active_qr.cancel()
            self._active_qr = None
        if self._client is not None:
            client = self._client
            self._client = None
            await client.close()
