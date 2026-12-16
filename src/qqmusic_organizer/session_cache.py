from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


CRYPTPROTECT_UI_FORBIDDEN = 0x1
KEYRING_SERVICE = "qqmusic-mcp"
SESSION_LABEL = "QQ Music Organizer session"
PBKDF2_ITERATIONS = 600_000


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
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
            handle.write(payload)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(path, encoded)


def _account_for_path(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:32]


def default_session_path(data_dir: Path) -> Path:
    filename = "session.dpapi" if os.name == "nt" else "session.cache"
    return data_dir / filename


# ---------------------------------------------------------------------------
# Windows DPAPI backend
# ---------------------------------------------------------------------------

def _windows_crypt(data: bytes, *, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI is only available on Windows")
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    buffer = ctypes.create_string_buffer(data)
    source = DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    output = DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    if decrypt:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(source), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output)
        )
    else:
        ok = crypt32.CryptProtectData(
            ctypes.byref(source), SESSION_LABEL, None, None, None,
            CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output),
        )
    del buffer
    if not ok:
        raise OSError(ctypes.get_last_error(), "Windows DPAPI operation failed")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(output.pbData)


# ---------------------------------------------------------------------------
# macOS Keychain backend (/usr/bin/security via stdin -i, never leaks argv)
# ---------------------------------------------------------------------------

def _macos_security_bin() -> str | None:
    if sys.platform != "darwin":
        return None
    if Path("/usr/bin/security").is_file():
        return "/usr/bin/security"
    return shutil.which("security")


def _macos_keychain_save(path: Path, raw_cookie: str) -> bool:
    security = _macos_security_bin()
    if not security:
        return False
    account = _account_for_path(path)
    encoded = base64.urlsafe_b64encode(raw_cookie.encode("utf-8")).decode("ascii")
    # Pass secret over stdin interactive mode so it never appears in process argv.
    cmd = f'add-generic-password -U -s {KEYRING_SERVICE} -a {account} -l "{SESSION_LABEL}" -w {encoded}\n'
    result = subprocess.run([security, "-i"], input=cmd, text=True, capture_output=True, check=False)
    if result.returncode != 0:
        return False
    _atomic_write_json(
        path,
        {
            "backend": "macos-keychain",
            "version": 1,
            "service": KEYRING_SERVICE,
            "account": account,
        },
    )
    return True


def _macos_keychain_load(service: str, account: str) -> str:
    security = _macos_security_bin()
    if not security:
        raise RuntimeError("macOS security CLI is unavailable")
    result = subprocess.run(
        [security, "find-generic-password", "-s", service, "-a", account, "-w"],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError("could not read QQ Music session from macOS Keychain")
    encoded = result.stdout.strip()
    if not encoded:
        raise ValueError("empty QQ Music session in macOS Keychain")
    return base64.urlsafe_b64decode(encoded.encode("ascii")).decode("utf-8")


def _macos_keychain_delete(service: str, account: str) -> None:
    security = _macos_security_bin()
    if not security:
        return
    subprocess.run(
        [security, "delete-generic-password", "-s", service, "-a", account],
        text=True,
        capture_output=True,
        check=False,
    )


# ---------------------------------------------------------------------------
# Linux Freedesktop Secret Service backend (secret-tool via stdin)
# ---------------------------------------------------------------------------

def _linux_secret_tool_bin() -> str | None:
    if not sys.platform.startswith("linux"):
        return None
    return shutil.which("secret-tool")


def _linux_secret_service_save(path: Path, raw_cookie: str) -> bool:
    tool = _linux_secret_tool_bin()
    if not tool:
        return False
    account = _account_for_path(path)
    encoded = base64.urlsafe_b64encode(raw_cookie.encode("utf-8")).decode("ascii")
    result = subprocess.run(
        [tool, "store", f"--label={SESSION_LABEL}", "service", KEYRING_SERVICE, "account", account],
        input=encoded,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return False
    _atomic_write_json(
        path,
        {
            "backend": "linux-secret-service",
            "version": 1,
            "service": KEYRING_SERVICE,
            "account": account,
        },
    )
    return True


def _linux_secret_service_load(service: str, account: str) -> str:
    tool = _linux_secret_tool_bin()
    if not tool:
        raise RuntimeError("Linux secret-tool is unavailable")
    result = subprocess.run(
        [tool, "lookup", "service", service, "account", account],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError("could not read QQ Music session from Linux Secret Service")
    encoded = result.stdout.strip()
    if not encoded:
        raise ValueError("empty QQ Music session in Linux Secret Service")
    return base64.urlsafe_b64decode(encoded.encode("ascii")).decode("utf-8")


def _linux_secret_service_delete(service: str, account: str) -> None:
    tool = _linux_secret_tool_bin()
    if not tool:
        return
    subprocess.run(
        [tool, "clear", "service", service, "account", account],
        text=True,
        capture_output=True,
        check=False,
    )


# ---------------------------------------------------------------------------
# POSIX AES-256-GCM fallback backend (0o600 files for headless Linux / SSH)
# ---------------------------------------------------------------------------

def _machine_binding() -> bytes:
    uid = str(os.getuid()) if hasattr(os, "getuid") else "0"
    for candidate in (Path("/etc/machine-id"), Path("/var/lib/dbus/machine-id")):
        try:
            text = candidate.read_text(encoding="utf-8").strip()
            if text:
                return f"{uid}:{text}".encode("utf-8")
        except OSError:
            continue
    return f"{uid}:{socket.gethostname()}".encode("utf-8")


def _keyfile_path(session_path: Path) -> Path:
    return session_path.with_name(f".{session_path.name}.key")


def _derive_file_key(session_path: Path, salt: bytes, *, create_keyfile: bool, key_source: str) -> bytes:
    if key_source == "env":
        secret = os.environ.get("QQMUSIC_SESSION_KEY", "")
        if not secret:
            raise RuntimeError("QQMUSIC_SESSION_KEY is required to decrypt this session")
        material = secret.encode("utf-8")
    else:
        keyfile = _keyfile_path(session_path)
        if create_keyfile:
            raw_key = secrets.token_bytes(32)
            _atomic_write_bytes(keyfile, base64.urlsafe_b64encode(raw_key))
        else:
            raw_key = base64.urlsafe_b64decode(keyfile.read_bytes().strip())
        material = raw_key + b":" + _machine_binding()
    return hashlib.pbkdf2_hmac("sha256", material, salt, PBKDF2_ITERATIONS, dklen=32)


def _posix_encrypted_file_save(path: Path, raw_cookie: str) -> None:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise RuntimeError(
            "OS keyring is unavailable and 'cryptography' is not installed for encrypted file caching"
        ) from exc

    key_source = "env" if os.environ.get("QQMUSIC_SESSION_KEY") else "keyfile"
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    key = _derive_file_key(path, salt, create_keyfile=(key_source == "keyfile"), key_source=key_source)
    aad = f"{KEYRING_SERVICE}:{path.name}".encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, raw_cookie.encode("utf-8"), aad)
    _atomic_write_json(
        path,
        {
            "backend": "posix-encrypted-file",
            "version": 1,
            "cipher": "aes-256-gcm",
            "key_source": key_source,
            "salt": base64.urlsafe_b64encode(salt).decode("ascii"),
            "nonce": base64.urlsafe_b64encode(nonce).decode("ascii"),
            "ciphertext": base64.urlsafe_b64encode(ciphertext).decode("ascii"),
        },
    )


def _posix_encrypted_file_load(path: Path, payload: dict[str, Any]) -> str:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise RuntimeError("Python 'cryptography' is required to decrypt this session cache") from exc

    key_source = str(payload.get("key_source") or "keyfile")
    salt = base64.urlsafe_b64decode(str(payload["salt"]).encode("ascii"))
    nonce = base64.urlsafe_b64decode(str(payload["nonce"]).encode("ascii"))
    ciphertext = base64.urlsafe_b64decode(str(payload["ciphertext"]).encode("ascii"))
    key = _derive_file_key(path, salt, create_keyfile=False, key_source=key_source)
    aad = f"{KEYRING_SERVICE}:{path.name}".encode("utf-8")
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, aad)
    except Exception as exc:
        raise ValueError("encrypted session cache could not be decrypted") from exc
    return plaintext.decode("utf-8")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def detect_session_backend(path: Path | None = None) -> str:
    if path is not None and path.is_file():
        if os.name == "nt":
            return "windows-dpapi"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("backend"), str):
                return payload["backend"]
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
    if os.name == "nt":
        return "windows-dpapi"
    forced = os.environ.get("QQMUSIC_SESSION_BACKEND", "").strip().lower()
    if forced == "file":
        return "posix-encrypted-file"
    if sys.platform == "darwin" and _macos_security_bin():
        return "macos-keychain"
    if sys.platform.startswith("linux") and _linux_secret_tool_bin() and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return "linux-secret-service"
    return "posix-encrypted-file"


def save_cookie(path: Path, raw_cookie: str) -> None:
    if os.name == "nt":
        encrypted = _windows_crypt(raw_cookie.encode("utf-8"), decrypt=False)
        _atomic_write_bytes(path, encrypted)
        return

    forced = os.environ.get("QQMUSIC_SESSION_BACKEND", "").strip().lower()
    if forced != "file":
        if sys.platform == "darwin" and _macos_keychain_save(path, raw_cookie):
            _keyfile_path(path).unlink(missing_ok=True)
            return
        if sys.platform.startswith("linux") and _linux_secret_service_save(path, raw_cookie):
            _keyfile_path(path).unlink(missing_ok=True)
            return

    _posix_encrypted_file_save(path, raw_cookie)


def load_cookie(path: Path) -> str | None:
    if not path.exists():
        return None
    if os.name == "nt":
        try:
            encrypted = path.read_bytes()
        except FileNotFoundError:
            return None
        return _windows_crypt(encrypted, decrypt=True).decode("utf-8")

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as exc:
        raise ValueError("invalid session cache metadata") from exc

    if not isinstance(payload, dict):
        raise ValueError("invalid session cache metadata")

    backend = payload.get("backend")
    if backend == "macos-keychain":
        return _macos_keychain_load(str(payload["service"]), str(payload["account"]))
    if backend == "linux-secret-service":
        return _linux_secret_service_load(str(payload["service"]), str(payload["account"]))
    if backend == "posix-encrypted-file":
        return _posix_encrypted_file_load(path, payload)
    raise ValueError(f"unsupported session cache backend: {backend!r}")


def delete_cookie(path: Path) -> None:
    if os.name != "nt" and path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict):
            backend = payload.get("backend")
            service = str(payload.get("service") or KEYRING_SERVICE)
            account = str(payload.get("account") or _account_for_path(path))
            if backend == "macos-keychain":
                _macos_keychain_delete(service, account)
            elif backend == "linux-secret-service":
                _linux_secret_service_delete(service, account)
    path.unlink(missing_ok=True)
    _keyfile_path(path).unlink(missing_ok=True)
