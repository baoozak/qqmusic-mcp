#!/usr/bin/env python3
"""Validate the qqmusic-plugin package against Agent Plugins 1.0.0, ChatGPT/OpenAI,
Meta Muse, and xAI Grok Bot/Build specifications, plus AST parity with server.py.
"""

from __future__ import annotations

import ast
import json
import re
import struct
import sys
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_ROOT.parent

ALLOWED_PLUGIN_KEYS = {
    "$schema",
    "name",
    "version",
    "description",
    "author",
    "homepage",
    "repository",
    "license",
    "keywords",
    "extensions",
}
ALLOWED_MCP_ROOT_KEYS = {"$schema", "mcpServers"}
ALLOWED_TRANSPORTS = {"stdio", "streamable-http", "sse"}
ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".svg"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024


class ValidationResult:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.checks: list[str] = []

    def ok(self, message: str) -> None:
        self.checks.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def err(self, message: str) -> None:
        self.errors.append(message)


def _load_json(path: Path, res: ValidationResult) -> dict[str, Any] | None:
    if not path.is_file():
        res.err(f"Missing required JSON file: {path.relative_to(PLUGIN_ROOT)}")
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        res.err(f"Invalid JSON in {path.relative_to(PLUGIN_ROOT)}: {exc}")
        return None
    if not isinstance(data, dict):
        res.err(f"Top-level JSON must be an object in {path.relative_to(PLUGIN_ROOT)}")
        return None
    return data


def _resolve_inside_plugin(rel_path: str, label: str, res: ValidationResult, require_dot_slash: bool = True) -> Path | None:
    if require_dot_slash and not rel_path.startswith("./"):
        res.err(f"{label} must start with './': {rel_path!r}")
        return None
    resolved = (PLUGIN_ROOT / rel_path).resolve()
    try:
        resolved.relative_to(PLUGIN_ROOT.resolve())
    except ValueError:
        res.err(f"{label} escapes plugin root: {rel_path!r}")
        return None
    if not resolved.exists():
        res.err(f"{label} target does not exist: {rel_path!r}")
        return None
    return resolved


def _check_image_asset(rel_path: str, label: str, res: ValidationResult) -> None:
    resolved = _resolve_inside_plugin(rel_path, label, res, require_dot_slash=True)
    if resolved is None or not resolved.is_file():
        return
    ext = resolved.suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        res.err(f"{label} has unsupported image extension {ext!r}: {rel_path}")
        return
    size = resolved.stat().st_size
    if size == 0 or size > MAX_IMAGE_BYTES:
        res.err(f"{label} size {size} bytes is outside 1..{MAX_IMAGE_BYTES}: {rel_path}")
        return
    if ext == ".png":
        raw = resolved.read_bytes()
        if raw[:8] != b"\x89PNG\r\n\x1a\n" or len(raw) < 24:
            res.err(f"{label} is not a valid PNG file: {rel_path}")
            return
        width, height = struct.unpack(">II", raw[16:24])
        if width != height:
            res.warn(f"{label} PNG is not square ({width}x{height}); marketplaces prefer square logos")
        res.ok(f"{label}: valid {width}x{height} PNG ({size} bytes)")
    else:
        res.ok(f"{label}: valid {ext.lstrip('.').upper()} ({size} bytes)")


def _parse_frontmatter(path: Path, res: ValidationResult) -> tuple[dict[str, str], str]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        res.err(f"{path.relative_to(PLUGIN_ROOT)} is missing YAML frontmatter opening '---'")
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        res.err(f"{path.relative_to(PLUGIN_ROOT)} is missing YAML frontmatter closing '---'")
        return {}, text
    fm_lines = text[4:end].splitlines()
    body = text[end + 5 :]
    fields: dict[str, str] = {}
    current_key: str | None = None
    for line in fm_lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" ") and ":" in line:
            key, val = line.split(":", 1)
            current_key = key.strip()
            fields[current_key] = val.strip().strip('"').strip("'")
        elif current_key is not None and line.startswith("  "):
            # Nested mapping or continuation line
            fields[current_key] = (fields[current_key] + " " + line.strip()).strip()
    return fields, body


def _validate_interface(iface: dict[str, Any], prefix: str, res: ValidationResult) -> None:
    display_name = iface.get("displayName", "")
    if not isinstance(display_name, str) or not (1 <= len(display_name) <= 30):
        res.err(f"{prefix}.displayName must be 1..30 chars (got {len(str(display_name))})")
    short_desc = iface.get("shortDescription", "")
    if not isinstance(short_desc, str) or not (1 <= len(short_desc) <= 125):
        res.err(f"{prefix}.shortDescription must be 1..125 chars")
    prompts = iface.get("defaultPrompt")
    if prompts is not None:
        if isinstance(prompts, list) and not (1 <= len(prompts) <= 3):
            res.err(f"{prefix}.defaultPrompt list must contain 1..3 prompts")
        elif not isinstance(prompts, (str, list)):
            res.err(f"{prefix}.defaultPrompt must be a string or list of strings")
    for icon_field in ("composerIcon", "logo"):
        if icon_field in iface:
            _check_image_asset(str(iface[icon_field]), f"{prefix}.{icon_field}", res)


def _extract_server_tools(server_py: Path) -> set[str]:
    tree = ast.parse(server_py.read_text(encoding="utf-8"), filename=str(server_py))
    tools: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr == "tool":
                    tools.add(node.name)
    return tools


def _extract_pyproject_version(pyproject: Path) -> str | None:
    for line in pyproject.read_text(encoding="utf-8").splitlines():
        match = re.match(r'^version\s*=\s*"([^"]+)"\s*$', line.strip())
        if match:
            return match.group(1)
    return None


def validate() -> ValidationResult:
    res = ValidationResult()

    # 1. Canonical Agent Plugins 1.0.0 plugin.json
    plugin = _load_json(PLUGIN_ROOT / "plugin.json", res)
    if plugin is not None:
        if plugin.get("$schema") != "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json":
            res.err("plugin.json $schema must be 'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json'")
        extra_keys = set(plugin) - ALLOWED_PLUGIN_KEYS
        if extra_keys:
            res.err(f"plugin.json contains non-standard top-level keys (closed schema): {sorted(extra_keys)}")
        name = str(plugin.get("name", ""))
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,63}", name) or "--" in name or ".." in name:
            res.err(f"plugin.json name is invalid: {name!r}")
        else:
            res.ok(f"plugin.json: Agent Plugins 1.0.0 schema & name={name!r} valid")
        openai_ext = plugin.get("extensions", {}).get("com.openai", {})
        if isinstance(openai_ext, dict) and isinstance(openai_ext.get("interface"), dict):
            _validate_interface(openai_ext["interface"], "plugin.json:extensions.com.openai.interface", res)
        else:
            res.err("plugin.json missing extensions['com.openai'].interface block for ChatGPT/OpenAI")

    # 2. Canonical Agent Plugins 1.0.0 mcp.json
    mcp = _load_json(PLUGIN_ROOT / "mcp.json", res)
    if mcp is not None:
        if set(mcp) != ALLOWED_MCP_ROOT_KEYS:
            res.err(f"mcp.json top-level keys must be exactly {sorted(ALLOWED_MCP_ROOT_KEYS)}, got {sorted(mcp)}")
        if mcp.get("$schema") != "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json":
            res.err("mcp.json $schema must be 'https://agent-plugins.org/schemas/1.0.0/mcp.schema.json'")
        servers = mcp.get("mcpServers")
        if not isinstance(servers, dict) or not servers:
            res.err("mcp.json mcpServers must be a non-empty object")
        else:
            for srv_name, srv in servers.items():
                if not isinstance(srv, dict):
                    res.err(f"mcp.json server {srv_name!r} must be an object")
                    continue
                transport = srv.get("type")
                if transport not in ALLOWED_TRANSPORTS:
                    res.err(f"mcp.json server {srv_name!r} has invalid type={transport!r}")
                if transport == "stdio":
                    cmd = srv.get("command", "")
                    if not isinstance(cmd, str) or not cmd or " " in cmd:
                        res.err(f"mcp.json server {srv_name!r} command must be a single executable token")
                    if cmd.startswith("./"):
                        _resolve_inside_plugin(cmd, f"mcp.json:{srv_name}.command", res)
                elif transport in {"streamable-http", "sse"}:
                    url = srv.get("url", "")
                    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
                        res.err(f"mcp.json server {srv_name!r} requires a valid url")
            res.ok(f"mcp.json: valid Agent Plugins 1.0.0 MCP config ({len(servers)} server)")

    # 3. Compatibility manifests (.mcp.json, .codex-plugin, .grok-plugin, .claude-plugin)
    dot_mcp = _load_json(PLUGIN_ROOT / ".mcp.json", res)
    if dot_mcp is not None and mcp is not None:
        if dot_mcp.get("mcpServers") != mcp.get("mcpServers"):
            res.err(".mcp.json mcpServers does not match mcp.json")
        else:
            res.ok(".mcp.json matches mcp.json")

    codex = _load_json(PLUGIN_ROOT / ".codex-plugin/plugin.json", res)
    if codex is not None and plugin is not None:
        if codex.get("name") != plugin.get("name") or codex.get("version") != plugin.get("version"):
            res.err(".codex-plugin/plugin.json name/version must match root plugin.json")
        if "skills" in codex:
            _resolve_inside_plugin(str(codex["skills"]), ".codex-plugin:skills", res, require_dot_slash=True)
        if "mcpServers" in codex and isinstance(codex["mcpServers"], str):
            _resolve_inside_plugin(codex["mcpServers"], ".codex-plugin:mcpServers", res, require_dot_slash=True)
        if isinstance(codex.get("interface"), dict):
            _validate_interface(codex["interface"], ".codex-plugin:interface", res)
        res.ok(".codex-plugin/plugin.json valid")

    grok = _load_json(PLUGIN_ROOT / ".grok-plugin/plugin.json", res)
    if grok is not None and plugin is not None:
        if grok.get("name") != plugin.get("name") or grok.get("version") != plugin.get("version"):
            res.err(".grok-plugin/plugin.json name/version must match root plugin.json")
        for key in ("skills", "commands", "agents"):
            if key in grok:
                _resolve_inside_plugin(str(grok[key]), f".grok-plugin:{key}", res, require_dot_slash=False)
        res.ok(".grok-plugin/plugin.json valid")

    claude = _load_json(PLUGIN_ROOT / ".claude-plugin/plugin.json", res)
    if claude is not None and plugin is not None:
        if claude.get("name") != plugin.get("name") or claude.get("version") != plugin.get("version"):
            res.err(".claude-plugin/plugin.json name/version must match root plugin.json")
        res.ok(".claude-plugin/plugin.json valid (Muse Code / Claude Code compat)")

    # 4. Skills validation (agentskills.io + Agent Plugins 1.0.0)
    skills_dir = PLUGIN_ROOT / "skills"
    if not skills_dir.is_dir():
        res.err("Missing skills/ directory")
    else:
        skill_dirs = sorted(p for p in skills_dir.iterdir() if p.is_dir())
        if not skill_dirs:
            res.err("skills/ contains no skill subdirectories")
        for sdir in skill_dirs:
            skill_md = sdir / "SKILL.md"
            if not skill_md.is_file():
                res.err(f"Missing SKILL.md in {sdir.relative_to(PLUGIN_ROOT)}")
                continue
            fm, _ = _parse_frontmatter(skill_md, res)
            sname = fm.get("name", "")
            sdesc = fm.get("description", "")
            if sname != sdir.name:
                res.err(f"{skill_md.relative_to(PLUGIN_ROOT)} name={sname!r} must match folder {sdir.name!r}")
            if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", sname) or len(sname) > 64:
                res.err(f"{skill_md.relative_to(PLUGIN_ROOT)} invalid skill name={sname!r}")
            if not sdesc or len(sdesc) > 1024:
                res.err(f"{skill_md.relative_to(PLUGIN_ROOT)} description must be 1..1024 chars")
            compat = fm.get("compatibility", "")
            if compat and len(compat) > 500:
                res.err(f"{skill_md.relative_to(PLUGIN_ROOT)} compatibility exceeds 500 chars")
            res.ok(f"skill {sname}: valid frontmatter (desc={len(sdesc)} chars)")

    # 5. Commands & Agents validation (Grok Build / Claude-compatible)
    for cmd_md in sorted((PLUGIN_ROOT / "commands").glob("*.md")):
        fm, _ = _parse_frontmatter(cmd_md, res)
        if not fm.get("description"):
            res.err(f"{cmd_md.relative_to(PLUGIN_ROOT)} missing frontmatter 'description'")
        else:
            res.ok(f"command /{cmd_md.stem}: valid")

    for agent_md in sorted((PLUGIN_ROOT / "agents").glob("*.md")):
        fm, _ = _parse_frontmatter(agent_md, res)
        if not fm.get("name") or not fm.get("description"):
            res.err(f"{agent_md.relative_to(PLUGIN_ROOT)} missing 'name' or 'description'")
        else:
            res.ok(f"agent @{fm['name']}: valid")

    # 6. Config templates JSON check
    for cfg in sorted((PLUGIN_ROOT / "configs").glob("*.json")):
        if _load_json(cfg, res) is not None:
            res.ok(f"config {cfg.name}: valid JSON")

    # 7. AST parity with upstream server.py and pyproject.toml version
    server_py = REPO_ROOT / "src" / "qqmusic_organizer" / "server.py"
    if server_py.is_file():
        real_tools = _extract_server_tools(server_py)
        ref_md = PLUGIN_ROOT / "skills" / "qqmusic-library-organizer" / "references" / "tools-reference.md"
        ref_text = ref_md.read_text(encoding="utf-8") if ref_md.is_file() else ""
        ref_tools = set(re.findall(r"`(qqmusic_[a-z0-9_]+)`", ref_text))
        missing_in_ref = sorted(real_tools - ref_tools)
        extra_in_ref = sorted(ref_tools - real_tools)
        if missing_in_ref:
            res.err(f"tools-reference.md is missing tools from server.py: {missing_in_ref}")
        if extra_in_ref:
            res.err(f"tools-reference.md references non-existent tools: {extra_in_ref}")
        if not missing_in_ref and not extra_in_ref:
            res.ok(f"AST tool parity: all {len(real_tools)} MCP tools documented accurately")

        # Verify every qqmusic_* tool mentioned across markdown files exists in server.py
        md_files = [
            PLUGIN_ROOT / "AGENTS.md",
            *sorted((PLUGIN_ROOT / "skills").rglob("*.md")),
            *sorted((PLUGIN_ROOT / "commands").glob("*.md")),
            *sorted((PLUGIN_ROOT / "agents").glob("*.md")),
        ]
        unknown_mentions: list[str] = []
        for md in md_files:
            if not md.is_file():
                continue
            for token in sorted(set(re.findall(r"(?<![/\\])\bqqmusic_[a-z0-9_]+\b(?![/\\])", md.read_text(encoding="utf-8")))):
                if token not in real_tools:
                    unknown_mentions.append(f"{md.relative_to(PLUGIN_ROOT)}: {token}")
        if unknown_mentions:
            res.err(f"Unknown qqmusic_* tool names referenced: {unknown_mentions}")
        else:
            res.ok("All markdown tool references verified against src/qqmusic_organizer/server.py")

    pyproject = REPO_ROOT / "pyproject.toml"
    if pyproject.is_file() and plugin is not None:
        repo_version = _extract_pyproject_version(pyproject)
        if repo_version and plugin.get("version") != repo_version:
            res.err(f"plugin.json version {plugin.get('version')!r} != pyproject.toml version {repo_version!r}")
        elif repo_version:
            res.ok(f"Version parity: {repo_version} matches pyproject.toml")

    return res


def main() -> int:
    result = validate()
    for line in result.checks:
        print(f"[OK]   {line}")
    for line in result.warnings:
        print(f"[WARN] {line}")
    for line in result.errors:
        print(f"[FAIL] {line}", file=sys.stderr)
    print(f"\nSummary: {len(result.checks)} checks passed, {len(result.warnings)} warnings, {len(result.errors)} errors.")
    return 1 if result.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
