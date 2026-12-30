from __future__ import annotations

import json
import os
import stat
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from qqmusic_organizer import browser_auth, cli, session_cache, storage


_REAL_OS_NAME = os.name


class _PosixOsProxy:
    """Shadow os.name='posix' inside a single module without mutating stdlib os.name."""

    name = "posix"

    def __getattr__(self, item: str):
        if item == "fchmod" and not hasattr(os, "fchmod"):
            return lambda fd, mode: None
        return getattr(os, item)


_POSIX_OS = _PosixOsProxy()


# ---------------------------------------------------------------------------
# Cross-platform storage directories
# ---------------------------------------------------------------------------

def test_default_data_dir_override(monkeypatch, tmp_path: Path) -> None:
    custom = tmp_path / "custom-data"
    monkeypatch.setenv("QQMUSIC_ORGANIZER_DATA_DIR", str(custom))
    assert storage.default_data_dir() == custom


def test_default_data_dir_macos_and_linux(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("QQMUSIC_ORGANIZER_DATA_DIR", raising=False)
    monkeypatch.setattr(storage.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(storage, "os", _POSIX_OS)

    monkeypatch.setattr(storage.sys, "platform", "darwin")
    assert storage.default_data_dir() == tmp_path / "Library" / "Application Support" / "QQMusicOrganizer"

    monkeypatch.setattr(storage.sys, "platform", "linux")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert storage.default_data_dir() == tmp_path / ".local" / "share" / "qqmusic-organizer"

    xdg = tmp_path / "xdg-data"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg))
    assert storage.default_data_dir() == xdg / "qqmusic-organizer"


# ---------------------------------------------------------------------------
# Cross-platform session_cache (macOS Keychain, Linux Secret Service, AES-GCM)
# ---------------------------------------------------------------------------

def test_macos_keychain_round_trip_uses_stdin_not_argv(monkeypatch, tmp_path: Path) -> None:
    store: dict[tuple[str, str], str] = {}

    def fake_run(args, *, input=None, text=True, capture_output=True, check=False):
        if args[1] == "-i":
            assert input is not None
            # Verify raw cookie never appears in process argv
            assert "secret-value" not in " ".join(args)
            tokens = input.strip().split()
            service = tokens[tokens.index("-s") + 1]
            account = tokens[tokens.index("-a") + 1]
            encoded = tokens[tokens.index("-w") + 1]
            store[(service, account)] = encoded
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[1] == "find-generic-password":
            service = args[args.index("-s") + 1]
            account = args[args.index("-a") + 1]
            if (service, account) not in store:
                return SimpleNamespace(returncode=44, stdout="", stderr="not found")
            return SimpleNamespace(returncode=0, stdout=store[(service, account)] + "\n", stderr="")
        if args[1] == "delete-generic-password":
            service = args[args.index("-s") + 1]
            account = args[args.index("-a") + 1]
            store.pop((service, account), None)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {args}")

    monkeypatch.setattr(session_cache, "os", _POSIX_OS)
    monkeypatch.setattr(session_cache.sys, "platform", "darwin")
    monkeypatch.delenv("QQMUSIC_SESSION_BACKEND", raising=False)
    monkeypatch.setattr(session_cache, "_macos_security_bin", lambda: "/usr/bin/security")
    monkeypatch.setattr(session_cache.subprocess, "run", fake_run)

    cache_path = tmp_path / "session.cache"
    raw = "uin=o12345678; qm_keyst=secret-value"
    session_cache.save_cookie(cache_path, raw)

    on_disk = cache_path.read_text(encoding="utf-8")
    assert "secret-value" not in on_disk
    assert json.loads(on_disk)["backend"] == "macos-keychain"
    assert session_cache.detect_session_backend(cache_path) == "macos-keychain"
    if _REAL_OS_NAME != "nt":
        assert stat.S_IMODE(cache_path.stat().st_mode) == 0o600
    assert session_cache.load_cookie(cache_path) == raw

    session_cache.delete_cookie(cache_path)
    assert not cache_path.exists()
    assert store == {}
    assert session_cache.load_cookie(cache_path) is None


def test_linux_secret_service_round_trip_uses_stdin_not_argv(monkeypatch, tmp_path: Path) -> None:
    store: dict[tuple[str, str], str] = {}

    def fake_run(args, *, input=None, text=True, capture_output=True, check=False):
        if args[1] == "store":
            assert input is not None
            assert "secret-value" not in " ".join(args)
            service = args[args.index("service") + 1]
            account = args[args.index("account") + 1]
            store[(service, account)] = input
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[1] == "lookup":
            service = args[args.index("service") + 1]
            account = args[args.index("account") + 1]
            if (service, account) not in store:
                return SimpleNamespace(returncode=1, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout=store[(service, account)] + "\n", stderr="")
        if args[1] == "clear":
            service = args[args.index("service") + 1]
            account = args[args.index("account") + 1]
            store.pop((service, account), None)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {args}")

    monkeypatch.setattr(session_cache, "os", _POSIX_OS)
    monkeypatch.setattr(session_cache.sys, "platform", "linux")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")
    monkeypatch.delenv("QQMUSIC_SESSION_BACKEND", raising=False)
    monkeypatch.setattr(session_cache, "_linux_secret_tool_bin", lambda: "/usr/bin/secret-tool")
    monkeypatch.setattr(session_cache.subprocess, "run", fake_run)

    cache_path = tmp_path / "session.cache"
    raw = "uin=o12345678; qm_keyst=secret-value"
    session_cache.save_cookie(cache_path, raw)

    assert "secret-value" not in cache_path.read_text(encoding="utf-8")
    assert session_cache.detect_session_backend(cache_path) == "linux-secret-service"
    assert session_cache.load_cookie(cache_path) == raw

    session_cache.delete_cookie(cache_path)
    assert not cache_path.exists()
    assert store == {}


def test_posix_encrypted_file_fallback_round_trip_and_tamper_detection(monkeypatch, tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    monkeypatch.setattr(session_cache, "os", _POSIX_OS)
    monkeypatch.setattr(session_cache.sys, "platform", "linux")
    monkeypatch.setenv("QQMUSIC_SESSION_BACKEND", "file")
    monkeypatch.delenv("QQMUSIC_SESSION_KEY", raising=False)

    cache_path = tmp_path / "session.cache"
    raw = "uin=o12345678; qm_keyst=secret-value"
    session_cache.save_cookie(cache_path, raw)

    on_disk = cache_path.read_bytes()
    assert raw.encode("utf-8") not in on_disk
    assert session_cache.detect_session_backend(cache_path) == "posix-encrypted-file"
    if _REAL_OS_NAME != "nt":
        assert stat.S_IMODE(cache_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(session_cache._keyfile_path(cache_path).stat().st_mode) == 0o600
    assert session_cache.load_cookie(cache_path) == raw

    # Tamper detection via AES-GCM auth tag
    payload = json.loads(cache_path.read_text(encoding="utf-8"))
    ct = payload["ciphertext"]
    payload["ciphertext"] = ("A" if ct[0] != "A" else "B") + ct[1:]
    cache_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="could not be decrypted"):
        session_cache.load_cookie(cache_path)

    session_cache.delete_cookie(cache_path)
    assert not cache_path.exists()
    assert not session_cache._keyfile_path(cache_path).exists()


def test_posix_encrypted_file_with_env_key_creates_no_keyfile(monkeypatch, tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    monkeypatch.setattr(session_cache, "os", _POSIX_OS)
    monkeypatch.setattr(session_cache.sys, "platform", "linux")
    monkeypatch.setenv("QQMUSIC_SESSION_BACKEND", "file")
    monkeypatch.setenv("QQMUSIC_SESSION_KEY", "unit-test-passphrase-value")

    cache_path = tmp_path / "session.cache"
    raw = "uin=o12345678; qm_keyst=env-secret"
    session_cache.save_cookie(cache_path, raw)
    assert not session_cache._keyfile_path(cache_path).exists()
    assert session_cache.load_cookie(cache_path) == raw


# ---------------------------------------------------------------------------
# Cross-platform browser discovery and launcher fallback
# ---------------------------------------------------------------------------

def test_find_installed_browser_override_and_linux(monkeypatch, tmp_path: Path) -> None:
    fake_browser = tmp_path / "custom-chromium"
    fake_browser.touch()
    monkeypatch.setenv("QQMUSIC_BROWSER_PATH", str(fake_browser))
    assert browser_auth.find_installed_browser() == str(fake_browser.resolve())

    monkeypatch.delenv("QQMUSIC_BROWSER_PATH", raising=False)
    monkeypatch.setattr(browser_auth, "os", _POSIX_OS)
    monkeypatch.setattr(browser_auth.sys, "platform", "linux")
    linux_chromium = tmp_path / "chromium"
    linux_chromium.touch()
    monkeypatch.setattr(
        browser_auth.shutil,
        "which",
        lambda name: str(linux_chromium) if name == "chromium" else None,
    )
    assert browser_auth.find_installed_browser() == str(linux_chromium.resolve())


def test_browser_launcher_falls_back_to_discovered_executable_and_reports_headless_hint(monkeypatch, tmp_path: Path) -> None:
    calls: list[dict] = []
    fake_bin = tmp_path / "chromium"
    fake_bin.touch()

    class FakeChromium:
        def __init__(self, succeed_on_exec: bool) -> None:
            self.succeed_on_exec = succeed_on_exec

        def launch(self, **kwargs):
            calls.append(kwargs)
            if self.succeed_on_exec and kwargs.get("executable_path") == str(fake_bin.resolve()):
                return "OK_BROWSER"
            raise browser_auth.PlaywrightError("launch failed")

    monkeypatch.delenv("QQMUSIC_BROWSER_PATH", raising=False)
    monkeypatch.setattr(browser_auth, "find_installed_browser", lambda: str(fake_bin.resolve()))
    pw = SimpleNamespace(chromium=FakeChromium(succeed_on_exec=True))
    assert browser_auth._launch_installed_browser(pw) == "OK_BROWSER"
    assert [c.get("channel") for c in calls[:2]] == ["chrome", "msedge"]
    assert calls[2]["executable_path"] == str(fake_bin.resolve())

    # Headless Linux hint when all launchers fail without DISPLAY/WAYLAND_DISPLAY
    monkeypatch.setattr(browser_auth.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    pw_fail = SimpleNamespace(chromium=FakeChromium(succeed_on_exec=False))
    with pytest.raises(RuntimeError, match="--manual-cookie"):
        browser_auth._launch_installed_browser(pw_fail)


# ---------------------------------------------------------------------------
# Cross-platform CLI launcher, process guard, doctor, manual-cookie, muse/grok
# ---------------------------------------------------------------------------

def test_command_finds_posix_launcher_next_to_python(monkeypatch, tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = bin_dir / "python3"
    launcher = bin_dir / "qqmusic-mcp"
    python.touch()
    launcher.touch()
    monkeypatch.setattr(cli, "os", _POSIX_OS)
    monkeypatch.setattr(cli.sys, "argv", ["qqmusic-mcp"])
    monkeypatch.setattr(cli.sys, "executable", str(python))

    assert cli._command() == str(launcher.resolve())


def test_is_managed_process_posix_verifies_serve_and_command(monkeypatch, tmp_path: Path) -> None:
    launcher = tmp_path / "qqmusic-mcp"
    launcher.touch()
    monkeypatch.setattr(cli, "os", _POSIX_OS)
    monkeypatch.setattr(cli.sys, "platform", "darwin")

    monkeypatch.setattr(cli, "_process_cmdline", lambda pid: ["/usr/bin/python3", str(launcher), "serve", "--port", "8765"])
    assert cli._is_managed_process(4321, str(launcher)) is True

    monkeypatch.setattr(cli, "_process_cmdline", lambda pid: ["/bin/sleep", "999"])
    assert cli._is_managed_process(4321, str(launcher)) is False


def test_doctor_succeeds_on_macos_and_linux(monkeypatch, capsys, tmp_path: Path) -> None:
    launcher = tmp_path / "qqmusic-mcp"
    launcher.touch()
    monkeypatch.setattr(cli, "os", _POSIX_OS)
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(cli, "_command", lambda: str(launcher))
    monkeypatch.setattr(cli, "_installed_browser", lambda: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    monkeypatch.setattr(cli, "_session_cache_path", lambda: tmp_path / "session.cache")
    monkeypatch.setattr(cli, "load_cookie", lambda _: "uin=o123; qm_keyst=valid")
    monkeypatch.setattr(cli, "_validate_session", lambda _: 5)
    monkeypatch.setattr(cli, "detect_session_backend", lambda _: "macos-keychain")

    assert cli.doctor(Namespace(client="claude")) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["platform"] == "macos"
    assert report["platform_supported"] is True
    assert report["session_backend"] == "macos-keychain"
    assert report["session"] == "valid"


def test_login_manual_cookie_validates_and_saves(monkeypatch, capsys, tmp_path: Path) -> None:
    saved: list[str] = []
    monkeypatch.setattr(cli, "_session_cache_path", lambda: tmp_path / "session.cache")
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: "uin=o123456; qm_keyst=manual-key")
    monkeypatch.setattr(cli, "_validate_session", lambda _: 4)
    monkeypatch.setattr(cli, "save_cookie", lambda _, raw: saved.append(raw))
    monkeypatch.setattr(cli, "detect_session_backend", lambda _: "posix-encrypted-file")

    assert cli.login(Namespace(login_timeout=600, force=False, manual_cookie=True)) == 0
    assert saved == ["uin=o123456; qm_keyst=manual-key"]
    assert "posix-encrypted-file" in capsys.readouterr().out


def test_config_and_parser_support_muse_and_grok(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "_command", lambda: "qqmusic-mcp")
    for client in ("muse", "grok"):
        assert cli.config(Namespace(client=client)) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["mcpServers"]["qqmusic-mcp"] == {
            "type": "stdio",
            "command": "qqmusic-mcp",
            "args": ["stdio"],
        }
    parser = cli.make_parser()
    assert parser.parse_args(["setup", "--client", "muse", "--manual-cookie"]).manual_cookie is True
    assert parser.parse_args(["login", "--manual-cookie"]).manual_cookie is True
    assert parser.parse_args(["doctor", "--client", "grok"]).client == "grok"
