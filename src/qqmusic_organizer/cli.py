from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import shlex
import socket
import secrets
import shutil
import subprocess
import sys
import time
import signal
from pathlib import Path
from typing import Any

import uvicorn

from .auth_session import SessionManager, read_env_cookie
from .browser_auth import is_headless_environment, proxy_display_server, resolve_proxy_settings
from .http_qr_auth import HttpQRLoginSession
from .organizer import Organizer
from .qqmusic import AuthenticationError, QQMusicClient, QQMusicError, parse_cookie
from .server import build_mcp
from .session_cache import default_session_path, delete_cookie, detect_session_backend, load_cookie, save_cookie
from .storage import Storage, default_data_dir


SERVICE_FILE = default_data_dir() / "service.json"
SERVICE_STDOUT = default_data_dir() / "service.out.log"
SERVICE_STDERR = default_data_dir() / "service.err.log"


class StartupError(RuntimeError):
    pass


class BearerAuth:
    def __init__(self, app: object, token: str):
        self.app = app
        self.expected = f"Bearer {token}".encode("ascii")

    async def __call__(self, scope: dict, receive: object, send: object) -> None:
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            if not secrets.compare_digest(headers.get(b"authorization", b""), self.expected):
                await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"Unauthorized"})
                return
        await self.app(scope, receive, send)


def _capture_login_cookie(timeout: int, *, proxy: str | None = None) -> str:
    from .browser_auth import capture_qqmusic_cookie

    return capture_qqmusic_cookie(timeout, proxy=proxy)


def _validate_session(raw_cookie: str) -> int:
    async def validate() -> int:
        client = QQMusicClient(raw_cookie)
        try:
            return len(await client.list_created_playlists())
        finally:
            await client.close()

    return asyncio.run(validate())


def _session_cache_path() -> Path:
    return default_session_path(default_data_dir())


def _platform_name() -> str:
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def _create_organizer(args: argparse.Namespace) -> tuple[Organizer, SessionManager]:
    storage = Storage()
    storage.start_session()
    session_manager = SessionManager(data_dir=storage.root, cache_path=_session_cache_path())
    if getattr(args, "manual_cookie", False):
        raw_cookie = getpass.getpass("Paste QQ Music Cookie (hidden, memory only): ").strip()
        try:
            parse_cookie(raw_cookie)
            asyncio.run(session_manager.login_with_cookie(raw_cookie, persist=False))
        except (AuthenticationError, QQMusicError, ValueError) as error:
            raise StartupError(f"Invalid Cookie: {error}") from error
    return Organizer(None, storage, session_manager=session_manager), session_manager


def serve(args: argparse.Namespace) -> int:
    token = os.environ.get("QQMUSIC_ORGANIZER_TOKEN", "")
    if len(token) < 32:
        print("Set QQMUSIC_ORGANIZER_TOKEN to a random value of at least 32 characters.", file=sys.stderr)
        print("Generate one with: qqmusic-mcp token", file=sys.stderr)
        return 2
    try:
        organizer, session_manager = _create_organizer(args)
    except StartupError as error:
        print(error, file=sys.stderr)
        return 2
    mcp = build_mcp(organizer)
    app = BearerAuth(mcp.streamable_http_app(), token)
    print(f"QQ Music Organizer MCP: http://127.0.0.1:{args.port}/mcp")
    try:
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    finally:
        asyncio.run(session_manager.close())
    return 0


def stdio(args: argparse.Namespace) -> int:
    try:
        organizer, session_manager = _create_organizer(args)
    except StartupError as error:
        print(error, file=sys.stderr)
        return 2
    try:
        build_mcp(organizer).run(transport="stdio")
    finally:
        asyncio.run(session_manager.close())
    return 0


def _command() -> str:
    argv0 = Path(sys.argv[0])
    if argv0.is_file() and argv0.name.casefold() in ("qqmusic-mcp", "qqmusic-mcp.exe"):
        return str(argv0.resolve())
    python_dir = Path(sys.executable).resolve().parent
    launcher_names = ("qqmusic-mcp.exe", "qqmusic-mcp") if os.name == "nt" else ("qqmusic-mcp", "qqmusic-mcp.exe")
    for name in launcher_names:
        launcher = python_dir / name
        if launcher.is_file():
            return str(launcher)
    return shutil.which("qqmusic-mcp") or "qqmusic-mcp"


def _is_port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _read_service() -> dict[str, Any] | None:
    try:
        data = json.loads(SERVICE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _process_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _process_path(pid: int) -> Path | None:
    if os.name != "nt" or pid <= 0:
        return None
    import ctypes
    from ctypes import wintypes

    process = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not process:
        return None
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not ctypes.windll.kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
            return None
        return Path(buffer.value).resolve()
    finally:
        ctypes.windll.kernel32.CloseHandle(process)


def _process_cmdline(pid: int) -> list[str] | None:
    if pid <= 0 or os.name == "nt":
        return None
    if sys.platform.startswith("linux"):
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return None
        parts = [item.decode("utf-8", errors="ignore") for item in raw.split(b"\x00") if item]
        return parts or None
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "command="],
        capture_output=True,
        check=False,
        text=True,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        return shlex.split(result.stdout.strip())
    except ValueError:
        return result.stdout.strip().split()


def _is_managed_process(pid: int, expected_command: str) -> bool:
    if pid <= 0 or not expected_command:
        return False
    expected = Path(expected_command).resolve()
    if os.name == "nt":
        actual = _process_path(pid)
        return actual is not None and actual == expected
    cmdline = _process_cmdline(pid)
    if not cmdline or "serve" not in cmdline:
        return False
    candidates: list[str] = list(cmdline[:2])
    if sys.platform.startswith("linux"):
        try:
            candidates.append(str(Path(f"/proc/{pid}/exe").resolve()))
        except OSError:
            pass
    for item in candidates:
        try:
            if Path(item).resolve() == expected:
                return True
        except OSError:
            pass
        if Path(item).name in ("qqmusic-mcp", "qqmusic-mcp.exe"):
            return True
    return False


def start(args: argparse.Namespace) -> int:
    state = _read_service()
    if state and _process_exists(int(state.get("pid", 0))) and _is_port_open(int(state.get("port", 8765))):
        print(f"QQ Music Organizer is already running (PID {state['pid']}).")
        return 0
    token = os.environ.get("QQMUSIC_ORGANIZER_TOKEN", "")
    if len(token) < 32:
        print("HTTP mode requires QQMUSIC_ORGANIZER_TOKEN (at least 32 characters).", file=sys.stderr)
        print("Use 'qqmusic-mcp token' to generate one, or use the recommended stdio installation.", file=sys.stderr)
        return 2
    env = os.environ.copy()
    env["QQMUSIC_ORGANIZER_TOKEN"] = token
    default_data_dir().mkdir(parents=True, exist_ok=True)
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "env": env,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        popen_kwargs["start_new_session"] = True
    with SERVICE_STDOUT.open("a", encoding="utf-8") as stdout, SERVICE_STDERR.open("a", encoding="utf-8") as stderr:
        process = subprocess.Popen(
            [_command(), "serve", "--port", str(args.port), "--login-timeout", str(args.login_timeout)],
            stdout=stdout,
            stderr=stderr,
            **popen_kwargs,
        )
    Storage._write_json(SERVICE_FILE, {"pid": process.pid, "port": args.port, "command": _command()})
    deadline = time.monotonic() + args.wait
    while time.monotonic() < deadline:
        if _is_port_open(args.port):
            print(f"QQ Music Organizer started: http://127.0.0.1:{args.port}/mcp (PID {process.pid})")
            return 0
        if process.poll() is not None:
            print(f"Service exited. See {SERVICE_STDERR}", file=sys.stderr)
            return 1
        time.sleep(0.5)
    print("Service is waiting for browser login; complete login in the opened window.")
    return 0


def status(_: argparse.Namespace) -> int:
    state = _read_service()
    if not state:
        print("QQ Music Organizer is not managed by the CLI.")
        return 1
    pid, port = int(state.get("pid", 0)), int(state.get("port", 8765))
    running = _process_exists(pid)
    ready = running and _is_port_open(port)
    print(json.dumps({"running": running, "ready": ready, "pid": pid, "url": f"http://127.0.0.1:{port}/mcp"}, indent=2))
    return 0 if running else 1


def stop(_: argparse.Namespace) -> int:
    state = _read_service()
    if not state:
        print("QQ Music Organizer is not running.")
        return 0
    pid = int(state.get("pid", 0))
    if _process_exists(pid):
        if not _is_managed_process(pid, str(state.get("command", ""))):
            print("Refusing to stop a process that is not QQ Music Organizer.", file=sys.stderr)
            return 2
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 5
        while _process_exists(pid) and time.monotonic() < deadline:
            time.sleep(0.2)
    SERVICE_FILE.unlink(missing_ok=True)
    print("QQ Music Organizer stopped.")
    return 0


def logout(_: argparse.Namespace) -> int:
    delete_cookie(_session_cache_path())
    if os.name != "nt":
        delete_cookie(default_data_dir() / "session.dpapi")
    print("Encrypted QQ Music login cache removed.")
    return 0


def _login_via_headless_qr(
    *,
    cache_path: Path,
    method: str,
    timeout: int,
    qr_out: str | None,
    proxy: str | None = None,
) -> int:
    qr_path = Path(qr_out).expanduser().resolve() if qr_out else (default_data_dir() / "qr" / "login-qr.png")
    captured: dict[str, Any] = {}

    async def _run_http_qr() -> int:
        async def on_cookie(raw_cookie: str) -> dict[str, Any]:
            parse_cookie(raw_cookie)
            client = QQMusicClient(raw_cookie)
            try:
                playlist_count = len(await client.list_created_playlists())
            finally:
                await client.close()
            save_cookie(cache_path, raw_cookie)
            captured["playlist_count"] = playlist_count
            return {"authenticated": True, "playlist_count": playlist_count}

        session = HttpQRLoginSession(
            method="wechat" if method == "wechat" else "qq",
            timeout_seconds=min(max(timeout, 30), 600),
            qr_path=qr_path,
            on_cookie=on_cookie,
            proxy=proxy,
        )
        try:
            state, _ = await session.start()
            print(
                json.dumps(
                    {
                        "status": state.status,
                        "engine": "http",
                        "method": state.method,
                        "qr_image_path": state.qr_image_path,
                        "qr_mime_type": state.qr_mime_type,
                        "message": f"Scan the {state.method.upper()} QR code image at {state.qr_image_path} with your phone.",
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            final = await session.wait(wait_seconds=float(session.timeout_seconds + 5))
        except (AuthenticationError, OSError, QQMusicError, RuntimeError, TimeoutError, ValueError) as error:
            await session.cancel()
            print(f"QQ Music QR login failed: {error}", file=sys.stderr)
            return 2

        if final.status != "authenticated":
            print(f"QQ Music QR login did not complete ({final.status}): {final.error or ''}".strip(), file=sys.stderr)
            return 2
        backend = detect_session_backend(cache_path)
        print(f"QQ Music login saved securely ({backend}). Accessible playlists: {captured.get('playlist_count', 0)}.")
        return 0

    return asyncio.run(_run_http_qr())


def login(args: argparse.Namespace) -> int:
    cache_path = _session_cache_path()
    manual_cookie = bool(getattr(args, "manual_cookie", False))
    cookie_stdin = bool(getattr(args, "cookie_stdin", False))
    cookie_env = bool(getattr(args, "cookie_env", False))
    qr_mode = bool(getattr(args, "qr", False))
    qr_method = str(getattr(args, "method", "qq"))
    qr_out = getattr(args, "qr_out", None)
    proxy = getattr(args, "proxy", None)
    explicit_auth = manual_cookie or cookie_stdin or cookie_env or qr_mode

    if not args.force and not explicit_auth:
        try:
            cached = load_cookie(cache_path)
            if cached is not None:
                parse_cookie(cached)
                _validate_session(cached)
                print("QQ Music login is already valid.")
                return 0
        except AuthenticationError:
            delete_cookie(cache_path)
        except (OSError, UnicodeDecodeError, RuntimeError, ValueError):
            delete_cookie(cache_path)
        except QQMusicError as error:
            print(f"Could not validate the saved QQ Music login: {error}", file=sys.stderr)
            return 2
    else:
        delete_cookie(cache_path)

    if qr_mode or (not explicit_auth and is_headless_environment() and _capture_login_cookie.__module__ == __name__):
        return _login_via_headless_qr(
            cache_path=cache_path,
            method=qr_method,
            timeout=args.login_timeout,
            qr_out=qr_out,
            proxy=proxy,
        )

    try:
        if cookie_env:
            env_pair = read_env_cookie()
            if env_pair is None:
                raise ValueError("QQMUSIC_COOKIE or QQMUSIC_COOKIE_FILE is not set")
            raw_cookie = env_pair[0]
        elif cookie_stdin:
            raw_cookie = sys.stdin.read().strip()
        elif manual_cookie:
            raw_cookie = getpass.getpass("Paste QQ Music Cookie (hidden): ").strip()
        else:
            raw_cookie = _capture_login_cookie(args.login_timeout, proxy=proxy) if proxy is not None else _capture_login_cookie(args.login_timeout)
        parse_cookie(raw_cookie)
        playlist_count = _validate_session(raw_cookie)
        save_cookie(cache_path, raw_cookie)
    except (AuthenticationError, OSError, QQMusicError, RuntimeError, TimeoutError, ValueError) as error:
        print(f"QQ Music login failed: {error}", file=sys.stderr)
        return 2
    backend = detect_session_backend(cache_path)
    print(f"QQ Music login saved securely ({backend}). Accessible playlists: {playlist_count}.")
    return 0


def install_browser(args: argparse.Namespace) -> int:
    cmd = [sys.executable, "-m", "playwright", "install", "chromium"]
    if getattr(args, "with_deps", False) and sys.platform.startswith("linux"):
        cmd.insert(-1, "--with-deps")
    result = subprocess.run(cmd, check=False)
    return int(result.returncode)


def _installed_browser() -> str | None:
    from .browser_auth import find_installed_browser

    return find_installed_browser()


def _resolved_command(command: str) -> Path | None:
    candidate = Path(command)
    if candidate.is_file():
        return candidate.resolve()
    found = shutil.which(command)
    return Path(found).resolve() if found else None


def _codex_registration_status(command: str) -> str:
    codex = shutil.which("codex")
    if not codex:
        return "unavailable"
    result = subprocess.run(
        [codex, "mcp", "get", "qqmusic-mcp", "--json"],
        capture_output=True,
        check=False,
        text=True,
    )
    if result.returncode:
        return "missing"
    try:
        registration = json.loads(result.stdout)
        transport = registration.get("transport")
        registered_command = transport.get("command") if isinstance(transport, dict) else None
        registered_args = transport.get("args") if isinstance(transport, dict) else None
        transport_type = transport.get("type") if isinstance(transport, dict) else None
    except (AttributeError, json.JSONDecodeError):
        return "invalid"
    expected = _resolved_command(command)
    registered = _resolved_command(registered_command) if isinstance(registered_command, str) else None
    if transport_type != "stdio" or registered_args != ["stdio"] or expected != registered:
        return "mismatch"
    return "registered"


def doctor(args: argparse.Namespace) -> int:
    command = _command()
    command_path = _resolved_command(command)
    command_ready = command_path is not None
    browser = _installed_browser()
    cache_path = _session_cache_path()
    session = "missing"
    env_cookie = read_env_cookie()
    try:
        raw_cookie = env_cookie[0] if env_cookie else load_cookie(cache_path)
        if raw_cookie is not None:
            parse_cookie(raw_cookie)
            _validate_session(raw_cookie)
            session = "valid"
    except AuthenticationError:
        session = "expired"
    except (OSError, QQMusicError, RuntimeError, UnicodeDecodeError, ValueError):
        session = "invalid"

    client_status = "manual"
    if args.client == "codex":
        client_status = _codex_registration_status(command)

    platform = _platform_name()
    platform_supported = platform in ("windows", "macos", "linux")
    headless = is_headless_environment()
    try:
        proxy_info = proxy_display_server(resolve_proxy_settings())
    except ValueError:
        proxy_info = "invalid"
    report = {
        "platform": platform,
        "platform_supported": platform_supported,
        "headless": headless,
        "qr_login_engine": "http",
        "proxy": proxy_info,
        "data_dir": str(default_data_dir()),
        "session_backend": detect_session_backend(cache_path),
        "cookie_env_set": env_cookie is not None,
        "command": str(command_path) if command_ready else None,
        "browser": browser,
        "session": session,
        "client": args.client,
        "client_status": client_status,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    required = [platform_supported, command_ready, session == "valid"]
    if args.client == "codex":
        required.append(client_status == "registered")
    return 0 if all(required) else 1


def config(args: argparse.Namespace) -> int:
    command = _command()
    server = {"command": command, "args": ["stdio"]}
    if args.client == "vscode":
        payload = {"servers": {"qqmusic-mcp": {"type": "stdio", **server}}}
    elif args.client in ("muse", "grok"):
        payload = {"mcpServers": {"qqmusic-mcp": {"type": "stdio", **server}}}
    else:
        payload = {"mcpServers": {"qqmusic-mcp": server}}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def install(args: argparse.Namespace) -> int:
    if args.client != "codex":
        config(argparse.Namespace(client=args.client))
        print("Add the configuration above to your MCP client.", file=sys.stderr)
        return 0
    codex = shutil.which("codex")
    if not codex:
        print("Could not register Codex because the 'codex' command is not on PATH.", file=sys.stderr)
        return 2
    for name in ("qqmusic-organizer", "qqmusic-mcp"):
        subprocess.run([codex, "mcp", "remove", name], capture_output=True, check=False)
    result = subprocess.run([codex, "mcp", "add", "qqmusic-mcp", "--", _command(), "stdio"])
    if result.returncode:
        print("Could not register Codex. Is codex available on PATH?", file=sys.stderr)
        return result.returncode
    print("Registered qqmusic-mcp with Codex using standard MCP stdio transport.")
    return 0


def setup(args: argparse.Namespace) -> int:
    if not getattr(args, "skip_login", False):
        login_result = login(
            argparse.Namespace(
                login_timeout=args.login_timeout,
                force=args.force_login,
                manual_cookie=bool(getattr(args, "manual_cookie", False)),
                cookie_stdin=bool(getattr(args, "cookie_stdin", False)),
                cookie_env=bool(getattr(args, "cookie_env", False)),
                qr=bool(getattr(args, "qr", False)),
                method=str(getattr(args, "method", "qq")),
                qr_out=getattr(args, "qr_out", None),
                proxy=getattr(args, "proxy", None),
            )
        )
        if login_result:
            return login_result
    install_result = install(argparse.Namespace(client=args.client))
    if install_result:
        return install_result
    return doctor(argparse.Namespace(client=args.client))


def uninstall(args: argparse.Namespace) -> int:
    stop_result = stop(args)
    if stop_result:
        return stop_result
    for name in ("qqmusic-organizer", "qqmusic-mcp"):
        subprocess.run(["codex", "mcp", "remove", name], capture_output=True, check=False)
    if args.purge:
        logout(args)
        print(f"Exports and run history remain in {default_data_dir()}.")
    print("Removed the Codex MCP registration.")
    return 0


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qqmusic-mcp")
    subparsers = parser.add_subparsers(dest="command", required=True)
    token_parser = subparsers.add_parser("token", help="generate a local MCP bearer token")
    token_parser.set_defaults(func=lambda _: print(secrets.token_urlsafe(32)) or 0)
    serve_parser = subparsers.add_parser("serve", help="start the localhost MCP server")
    serve_parser.add_argument("--port", type=int, default=8765)
    serve_parser.add_argument("--login-timeout", type=int, default=300, help="browser login timeout in seconds")
    serve_parser.add_argument("--manual-cookie", action="store_true", help="use hidden terminal Cookie input instead")
    serve_parser.set_defaults(func=serve)
    stdio_parser = subparsers.add_parser("stdio", help="run as a standard MCP stdio server")
    stdio_parser.add_argument("--login-timeout", type=int, default=300)
    stdio_parser.add_argument("--manual-cookie", action="store_true")
    stdio_parser.set_defaults(func=stdio)
    start_parser = subparsers.add_parser("start", help="start the HTTP server in the background")
    start_parser.add_argument("--port", type=int, default=8765)
    start_parser.add_argument("--login-timeout", type=int, default=300)
    start_parser.add_argument("--wait", type=int, default=10, help="seconds to wait for readiness")
    start_parser.set_defaults(func=start)
    subparsers.add_parser("status", help="show background service status").set_defaults(func=status)
    subparsers.add_parser("stop", help="stop the managed background service").set_defaults(func=stop)
    subparsers.add_parser("logout", help="remove the encrypted QQ Music login cache").set_defaults(func=logout)
    login_parser = subparsers.add_parser("login", help="log in before starting an MCP client")
    login_parser.add_argument("--login-timeout", type=int, default=600)
    login_parser.add_argument("--force", action="store_true", help="replace an existing saved login")
    login_parser.add_argument("--qr", action="store_true", help="headless QR-code login (ideal for cloud VMs and SSH)")
    login_parser.add_argument("--method", choices=["qq", "wechat"], default="qq", help="QR login method for --qr")
    login_parser.add_argument("--qr-out", default=None, help="output PNG path for --qr mode")
    login_parser.add_argument("--proxy", default=None, help="explicit proxy URL (defaults to QQMUSIC_PROXY/HTTPS_PROXY/HTTP_PROXY/ALL_PROXY)")
    login_parser.add_argument("--manual-cookie", action="store_true", help="paste Cookie via hidden terminal prompt")
    login_parser.add_argument("--cookie-stdin", action="store_true", help="read Cookie from stdin pipe (non-interactive)")
    login_parser.add_argument("--cookie-env", action="store_true", help="import Cookie from QQMUSIC_COOKIE or QQMUSIC_COOKIE_FILE")
    login_parser.set_defaults(func=login)
    browser_parser = subparsers.add_parser("install-browser", help="install Playwright Chromium for headless QR login")
    browser_parser.add_argument("--with-deps", action="store_true", help="also install Linux OS browser dependencies")
    browser_parser.set_defaults(func=install_browser)
    install_parser = subparsers.add_parser("install", help="register this MCP with a client")
    install_parser.add_argument("--client", choices=["codex", "claude", "cursor", "vscode", "muse", "grok"], default="codex")
    install_parser.set_defaults(func=install)
    config_parser = subparsers.add_parser("config", help="print MCP client configuration JSON")
    config_parser.add_argument("--client", choices=["claude", "cursor", "vscode", "muse", "grok"], default="claude")
    config_parser.set_defaults(func=config)
    setup_parser = subparsers.add_parser("setup", help="log in, register a client, and verify the installation")
    setup_parser.add_argument("--client", choices=["codex", "claude", "cursor", "vscode", "muse", "grok"], default="codex")
    setup_parser.add_argument("--login-timeout", type=int, default=600)
    setup_parser.add_argument("--force-login", action="store_true")
    setup_parser.add_argument("--skip-login", action="store_true", help="skip login during setup and log in later via chat QR")
    setup_parser.add_argument("--qr", action="store_true", help="use headless QR login during setup")
    setup_parser.add_argument("--method", choices=["qq", "wechat"], default="qq")
    setup_parser.add_argument("--qr-out", default=None)
    setup_parser.add_argument("--proxy", default=None, help="explicit proxy URL for browser login")
    setup_parser.add_argument("--manual-cookie", action="store_true", help="paste Cookie via hidden prompt (for headless Linux)")
    setup_parser.add_argument("--cookie-stdin", action="store_true", help="read Cookie from stdin pipe")
    setup_parser.add_argument("--cookie-env", action="store_true", help="import Cookie from QQMUSIC_COOKIE / QQMUSIC_COOKIE_FILE")
    setup_parser.set_defaults(func=setup)
    doctor_parser = subparsers.add_parser("doctor", help="check the local installation and login")
    doctor_parser.add_argument("--client", choices=["codex", "claude", "cursor", "vscode", "muse", "grok"], default="codex")
    doctor_parser.set_defaults(func=doctor)
    uninstall_parser = subparsers.add_parser("uninstall", help="stop the service and remove Codex registration")
    uninstall_parser.add_argument("--purge", action="store_true", help="also remove the encrypted login cache")
    uninstall_parser.set_defaults(func=uninstall)
    return parser


def main() -> None:
    args = make_parser().parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
