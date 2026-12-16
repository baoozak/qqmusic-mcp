#!/usr/bin/env bash
set -euo pipefail

REPOSITORY="baoozak/qqmusic-mcp"
RELEASE_API="https://api.github.com/repos/${REPOSITORY}/releases/latest"
ALLOWED_CLIENTS=("codex" "claude" "cursor" "vscode" "muse" "grok")

LOCAL_MODE=0
CLIENT="${QQMUSIC_MCP_CLIENT:-}"
MANUAL_COOKIE=0
SKIP_LOGIN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --local)
      LOCAL_MODE=1
      shift
      ;;
    --client)
      CLIENT="${2:-}"
      shift 2
      ;;
    --manual-cookie)
      MANUAL_COOKIE=1
      shift
      ;;
    --skip-login)
      SKIP_LOGIN=1
      shift
      ;;
    -h|--help)
      cat <<'EOF'
Usage: install.sh [--local] [--client <codex|claude|cursor|vscode|muse|grok>] [--manual-cookie] [--skip-login]

Installs qqmusic-mcp on macOS or Linux via uv, verifies SHA-256 on GitHub Releases
(or installs from the local checkout with --local), and runs 'qqmusic-mcp setup'.
On headless cloud VMs (Grok Bot, ChatGPT Dots, Meta Muse), pass --skip-login and
log in directly in chat via qqmusic_login_qr_start or QQMUSIC_COOKIE.
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

OS_NAME="$(uname -s)"
if [[ "$OS_NAME" != "Darwin" && "$OS_NAME" != "Linux" ]]; then
  echo "This installer supports macOS and Linux (detected: ${OS_NAME}). On Windows, use install.ps1." >&2
  exit 1
fi

find_uv() {
  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  for candidate in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv"; do
    if [[ -x "$candidate" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

sha256_file() {
  local file="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$file" | awk '{print tolower($1)}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$file" | awk '{print tolower($1)}'
  else
    python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$file"
  fi
}

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/qqmusic-mcp-install.XXXXXX")"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

UV_BIN="$(find_uv || true)"
if [[ -z "$UV_BIN" ]]; then
  echo "Installing uv..."
  curl -LsSf "https://astral.sh/uv/install.sh" -o "${TMP_DIR}/uv-installer.sh"
  sh "${TMP_DIR}/uv-installer.sh"
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  UV_BIN="$(find_uv || true)"
  if [[ -z "$UV_BIN" ]]; then
    echo "uv was installed but could not be located. Open a new shell and run this installer again." >&2
    exit 1
  fi
fi

if [[ "$LOCAL_MODE" -eq 1 ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  if [[ ! -f "${SCRIPT_DIR}/pyproject.toml" ]]; then
    echo "--local requires pyproject.toml in ${SCRIPT_DIR}." >&2
    exit 1
  fi
  echo "Installing qqmusic-mcp from local checkout (${SCRIPT_DIR})..."
  "$UV_BIN" tool install --force "$SCRIPT_DIR"
else
  echo "Reading the latest qqmusic-mcp release..."
  RELEASE_JSON="${TMP_DIR}/release.json"
  curl -fsSL -H "User-Agent: qqmusic-mcp-installer" "$RELEASE_API" -o "$RELEASE_JSON"

  PY_BIN="$(command -v python3 || command -v python || true)"
  if [[ -z "$PY_BIN" ]]; then
    echo "python3 is required to parse the GitHub Release metadata." >&2
    exit 1
  fi

  read -r TAG_NAME WHEEL_NAME WHEEL_URL CHECKSUM_NAME CHECKSUM_URL < <(
    "$PY_BIN" - "$RELEASE_JSON" "$REPOSITORY" <<'PY'
import json, re, sys
release = json.load(open(sys.argv[1], encoding="utf-8"))
repo = sys.argv[2]
prefix = f"https://github.com/{repo}/releases/download/"
assets = release.get("assets", [])
wheels = [a for a in assets if re.match(r"^qqmusic_mcp-[0-9A-Za-z_.+\-]+-py3-none-any\.whl$", a.get("name", ""))]
if len(wheels) != 1:
    sys.exit("The latest release must contain exactly one qqmusic-mcp wheel.")
wheel = wheels[0]
checksum_name = wheel["name"] + ".sha256"
checksums = [a for a in assets if a.get("name") == checksum_name]
if len(checksums) != 1:
    sys.exit(f"The latest release does not contain {checksum_name}.")
if not wheel["browser_download_url"].startswith(prefix) or not checksums[0]["browser_download_url"].startswith(prefix):
    sys.exit("Release asset URL is not hosted by the expected GitHub repository.")
print(release.get("tag_name", ""), wheel["name"], wheel["browser_download_url"], checksum_name, checksums[0]["browser_download_url"])
PY
  )

  WHEEL_PATH="${TMP_DIR}/${WHEEL_NAME}"
  CHECKSUM_PATH="${TMP_DIR}/${CHECKSUM_NAME}"
  curl -fsSL "$WHEEL_URL" -o "$WHEEL_PATH"
  curl -fsSL "$CHECKSUM_URL" -o "$CHECKSUM_PATH"

  EXPECTED_HASH="$(awk '{print tolower($1); exit}' "$CHECKSUM_PATH")"
  if [[ ! "$EXPECTED_HASH" =~ ^[0-9a-f]{64}$ ]]; then
    echo "The release checksum has an invalid format." >&2
    exit 1
  fi
  ACTUAL_HASH="$(sha256_file "$WHEEL_PATH")"
  if [[ "$ACTUAL_HASH" != "$EXPECTED_HASH" ]]; then
    echo "The qqmusic-mcp wheel failed SHA-256 verification." >&2
    exit 1
  fi

  echo "Installing qqmusic-mcp ${TAG_NAME}..."
  "$UV_BIN" tool install --force "$WHEEL_PATH"
fi

TOOL_BIN="$("$UV_BIN" tool dir --bin | tail -n 1)"
if [[ -z "$TOOL_BIN" || ! -x "${TOOL_BIN}/qqmusic-mcp" ]]; then
  echo "qqmusic-mcp was installed but its executable was not found in ${TOOL_BIN}." >&2
  exit 1
fi
export PATH="${TOOL_BIN}:${PATH}"

if [[ -z "$CLIENT" ]]; then
  echo "Supported clients: codex, claude, cursor, vscode, muse, grok"
  read -r -p "Choose an MCP client [codex]: " CLIENT || true
  CLIENT="${CLIENT:-codex}"
fi
CLIENT="$(printf '%s' "$CLIENT" | tr '[:upper:]' '[:lower:]')"

VALID=0
for allowed in "${ALLOWED_CLIENTS[@]}"; do
  if [[ "$CLIENT" == "$allowed" ]]; then
    VALID=1
    break
  fi
done
if [[ "$VALID" -ne 1 ]]; then
  echo "Unsupported MCP client: ${CLIENT}" >&2
  exit 1
fi

if [[ "$SKIP_LOGIN" -eq 0 && "$MANUAL_COOKIE" -eq 0 && "$OS_NAME" == "Linux" && -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" && ! -t 0 ]]; then
  echo "Headless cloud VM detected; skipping interactive login during install."
  echo "Log in later inside chat using qqmusic_login_qr_start, or set QQMUSIC_COOKIE."
  SKIP_LOGIN=1
fi

SETUP_ARGS=("setup" "--client" "$CLIENT" "--login-timeout" "600")
if [[ "$MANUAL_COOKIE" -eq 1 ]]; then
  SETUP_ARGS+=("--manual-cookie")
fi
if [[ "$SKIP_LOGIN" -eq 1 ]]; then
  SETUP_ARGS+=("--skip-login")
fi

echo "Configuring qqmusic-mcp for ${CLIENT}..."
if [[ "$SKIP_LOGIN" -eq 1 ]]; then
  "${TOOL_BIN}/qqmusic-mcp" install --client "$CLIENT"
  echo "qqmusic-mcp is installed. Start your MCP client and call qqmusic_login_qr_start (or set QQMUSIC_COOKIE) to log in."
else
  "${TOOL_BIN}/qqmusic-mcp" "${SETUP_ARGS[@]}"
  echo "qqmusic-mcp is ready."
fi
if [[ ":${PATH}:" != *":${TOOL_BIN}:"* ]]; then
  echo "Add ${TOOL_BIN} to your shell profile PATH (e.g., ~/.zshrc or ~/.bashrc)."
fi
