#!/usr/bin/env python3
"""Package qqmusic-plugin into a distributable ZIP archive for ChatGPT / OpenAI
Agent Plugins, Meta Muse, or xAI Grok Bot.

Examples:
  # Strict ChatGPT / Agent Plugins 1.0.0 ZIP (local stdio)
  python3 qqmusic-plugin/scripts/package_plugin.py --mode chatgpt --output /tmp/qqmusic-plugin-chatgpt.zip

  # ChatGPT Web / Cloud Muse / Cloud Grok Bot ZIP (remote Streamable HTTP via HTTPS tunnel)
  python3 qqmusic-plugin/scripts/package_plugin.py --mode chatgpt \
    --remote-url https://qqmusic.example.com/mcp \
    --bearer-token-env QQMUSIC_ORGANIZER_TOKEN \
    --output /tmp/qqmusic-plugin-remote.zip

  # Full universal multi-platform ZIP (ChatGPT + Codex + Muse + Grok Bot)
  python3 qqmusic-plugin/scripts/package_plugin.py --mode universal --output /tmp/qqmusic-plugin-universal.zip
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPT_DIR.parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPT_DIR))

from validate_plugin import validate  # noqa: E402

CHATGPT_STRICT_PATHS = [
    "plugin.json",
    "mcp.json",
    "LICENSE",
    "README.md",
    "assets",
    "skills",
]

UNIVERSAL_PATHS = [
    "plugin.json",
    "mcp.json",
    ".mcp.json",
    ".codex-plugin",
    ".grok-plugin",
    ".claude-plugin",
    "AGENTS.md",
    "LICENSE",
    "README.md",
    "assets",
    "skills",
    "commands",
    "agents",
    "configs",
]


def _iter_files(rel_entries: list[str]) -> list[Path]:
    files: list[Path] = []
    for entry in rel_entries:
        target = PLUGIN_ROOT / entry
        if target.is_file():
            files.append(target)
        elif target.is_dir():
            for child in sorted(target.rglob("*")):
                if child.is_file() and "__pycache__" not in child.parts and child.name != ".DS_Store":
                    files.append(child)
    return files


def _build_remote_mcp_payload(remote_url: str, bearer_token: str | None, include_schema: bool) -> str:
    server: dict[str, object] = {
        "type": "streamable-http",
        "url": remote_url,
    }
    if bearer_token:
        server["headers"] = {"Authorization": f"Bearer {bearer_token}"}
    payload: dict[str, object] = {}
    if include_schema:
        payload["$schema"] = "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
    payload["mcpServers"] = {"qqmusic-mcp": server}
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Package qqmusic-plugin as a verified ZIP archive.")
    parser.add_argument("--mode", choices=["chatgpt", "universal"], default="chatgpt", help="Package layout mode")
    parser.add_argument("--output", required=True, help="Destination .zip path")
    parser.add_argument("--remote-url", default=None, help="Optional Streamable HTTP /mcp endpoint URL for cloud bots")
    parser.add_argument("--bearer-token", default=None, help="Optional Bearer token (min 32 chars) for --remote-url")
    parser.add_argument("--bearer-token-env", default=None, help="Environment variable holding the Bearer token")
    parser.add_argument("--allow-http", action="store_true", help="Allow non-HTTPS --remote-url (local testing only)")
    parser.add_argument("--prefix", default="qqmusic-mcp", help="Top-level directory name inside ZIP (use '' for flat root)")
    args = parser.parse_args()

    validation = validate()
    if validation.errors:
        for err in validation.errors:
            print(f"[FAIL] {err}", file=sys.stderr)
        print("Aborting packaging because validation failed.", file=sys.stderr)
        return 1

    token = args.bearer_token
    if args.bearer_token_env:
        token = os.environ.get(args.bearer_token_env)
        if not token:
            print(f"Environment variable {args.bearer_token_env} is not set or empty.", file=sys.stderr)
            return 2

    if args.remote_url:
        if not args.allow_http and not args.remote_url.startswith("https://"):
            print("--remote-url must use https:// (pass --allow-http only for local testing).", file=sys.stderr)
            return 2
        if token is not None and len(token) < 32:
            print("Bearer token must be at least 32 characters (matching qqmusic-mcp serve).", file=sys.stderr)
            return 2

    entries = CHATGPT_STRICT_PATHS if args.mode == "chatgpt" else UNIVERSAL_PATHS
    files = _iter_files(entries)
    out_path = Path(args.output).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prefix = args.prefix.strip("/")

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in files:
            rel = path.relative_to(PLUGIN_ROOT).as_posix()
            arcname = f"{prefix}/{rel}" if prefix else rel
            if args.remote_url and rel == "mcp.json":
                zf.writestr(arcname, _build_remote_mcp_payload(args.remote_url, token, include_schema=True))
            elif args.remote_url and rel == ".mcp.json":
                zf.writestr(arcname, _build_remote_mcp_payload(args.remote_url, token, include_schema=False))
            else:
                zf.write(path, arcname)

    transport_desc = f"streamable-http ({args.remote_url})" if args.remote_url else "stdio"
    print(f"Packaged {len(files)} files into {out_path} [mode={args.mode}, transport={transport_desc}].")
    if token:
        print("WARNING: Archive contains a live Bearer token; keep it private and never commit it to Git.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
