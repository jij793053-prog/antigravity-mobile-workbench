"""Native Streamable HTTP MCP + OAuth 2.1/PKCE/DCR bridge for Antigravity Mobile.

Exposes a sandboxed local workspace MCP server (protocol 2025-03-26 / 2025-11-25)
compatible with official Google Gemini Web / Mobile App Custom MCP Connectors
(OAuth 2.1 + PKCE S256 + Dynamic Client Registration) as well as optional
256-bit path-secret Developer Mode connections.

All persistent runtime state (config, registered OAuth clients, hashed tokens,
audit logs, and safe_patch backup snapshots) is stored under ``state_dir``
(outside the exposed user workspace).
"""

from __future__ import annotations

import ast
import asyncio
import base64
import fnmatch
import hashlib
import hmac
import html
import json
import os
import pathlib
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from aiohttp import web

__all__ = ["GeminiMcpBridge", "PERMISSION_TIERS", "SUPPORTED_MCP_VERSIONS"]

PERMISSION_TIERS = ("readonly", "handoff", "patch", "full_agent")
SUPPORTED_MCP_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")

_AUTH_CODE_TTL_SEC = 5 * 60
_ACCESS_TOKEN_TTL_SEC = 30 * 24 * 3600
_REFRESH_TOKEN_TTL_SEC = 90 * 24 * 3600
_MAX_BODY_BYTES = 4 * 1024 * 1024
_MAX_AUDIT_ENTRIES = 2000
_MAX_REGISTERED_CLIENTS = 500
_MAX_SESSIONS = 500
_MAX_AUTH_CODES = 200
_AUTH_FAIL_WINDOW_SEC = 300
_AUTH_FAIL_MAX = 15
_MAX_READ_FILE_BYTES = 2 * 1024 * 1024
_DEFAULT_BATCH_READ_BYTES = 96 * 1024
_MAX_SEARCH_OUTPUT_BYTES = 64 * 1024
_MAX_TASK_NOTE_BYTES = 256 * 1024
_MAX_CREATE_FILE_BYTES = 256 * 1024
_MAX_CREATE_FILE_LINES = 2000
_MAX_FULL_WRITE_BYTES = 2 * 1024 * 1024
_MAX_CMD_OUTPUT_BYTES = 64 * 1024
_MAX_BG_JOBS = 20
_MAX_CONCURRENT_BG_JOBS = 4
_MAX_BG_RUNTIME_SEC = 600
_MAX_EXTRA_ROOTS = 16
_CHECKPOINT_ID_RE = re.compile(r"^cp_[A-Za-z0-9_-]{6,64}$")
_AUTO_CHECKPOINT_COOLDOWN_SEC = 60.0
_MAX_CHECKPOINTS_RETAINED = 40
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_PROTECTED_OS_SUBPATHS = (
    "/windows/",
    "/programdata/microsoft/",
    "/appdata/local/google/chrome/user data/",
    "/appdata/local/microsoft/edge/user data/",
    "/appdata/roaming/mozilla/firefox/profiles/",
)

_CATASTROPHIC_CMD_RE = re.compile(
    r"(?i)(?:"
    r"\bformat(?:\.com)?\s+[a-z]:|"
    r"\bdiskpart\b|"
    r"\bbcdedit\b|"
    r"\bcipher\s+/w|"
    r"\bshutdown(?:\.exe)?\s+/[sr]|"
    r"\brestart-computer\b|"
    r"\bstop-computer\b|"
    r"\breg(?:\.exe)?\s+delete\s+hklm|"
    r"(?:rm|del|rmdir|rd|remove-item)\b[^\r\n]{0,120}(?:[a-z]:[/\\](?:windows|system32|program files)\b|[/\\]etc[/\\])"
    r")"
)

_IGNORED_DIR_NAMES = frozenset({
    ".git",
    "node_modules",
    "__pycache__",
    "target",
    "dist",
    "build",
    ".mcp-trash",
    ".venv",
    "venv",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
    ".tox",
})

_CHECKPOINT_IGNORED_DIRS = _IGNORED_DIR_NAMES | frozenset({
    "Intermediate",
    "Saved",
    "DerivedDataCache",
    ".vs",
    ".idea",
})

_BUILTIN_SENSITIVE_NAMES = frozenset({
    ".env",
    "mobile_config.json",
    ".agy_preserved_replies.json",
    ".agy_last_quota.json",
    "agy_env.json",
    "webui.json",
    "plugin_host.json",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "authorized_keys",
    "known_hosts",
    "credentials.json",
    "tokens.json",
    "secrets.json",
    "secret.key",
})

_BUILTIN_SENSITIVE_SUFFIXES = (
    ".key",
    ".pem",
    ".jks",
    ".p12",
    ".pfx",
    ".kdbx",
    ".keystore",
)

_BUILTIN_SENSITIVE_SEGS = (
    "/.ssh/",
    "/.aws/",
    "/.gnupg/",
    "/.mcp-trash/",
)

_BUILTIN_SENSITIVE_SUBPATHS = (
    "/.git/config",
    "/.git/credentials",
    "/.git/hooks/",
)

_RESERVED_WIN_NAMES = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})

_LOOPBACK_ORIGIN_RE = re.compile(
    r"^http://(?:127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?$",
    re.IGNORECASE,
)

_ALLOWED_STATIC_ORIGINS = frozenset({
    "https://gemini.google.com",
    "https://gemini.google.com:443",
})

_PKCE_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43,128}$")
_PKCE_VERIFIER_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
_SAFE_GIT_REF_RE = re.compile(r"^[A-Za-z0-9_./~^:@{}][A-Za-z0-9_./~^:@{}-]{0,127}$")
_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{12,64}$")
_PATCH_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")

_BUILTIN_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\bsk-(?:proj-|ant-)?[0-9A-Za-z_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bgh[pousr]_[0-9A-Za-z]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
)

_PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _generate_oauth_password() -> str:
    raw = "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(20))
    return f"{raw[0:5]}-{raw[5:10]}-{raw[10:15]}-{raw[15:20]}"


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _atomic_write_bytes(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_name, str(path))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_write_json(path: pathlib.Path, obj: Any) -> None:
    payload = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(path, payload)


def _read_json_safe(path: pathlib.Path, default: Any) -> Any:
    try:
        if not path.is_file():
            return default
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _is_valid_port(port_str: str | None) -> bool:
    if not port_str:
        return True
    try:
        val = int(port_str)
        return 1 <= val <= 65535
    except ValueError:
        return False


def _is_allowed_origin(origin: str) -> bool:
    o = (origin or "").strip()
    if not o:
        return False
    low = o.lower()
    if low in _ALLOWED_STATIC_ORIGINS:
        return True
    m = _LOOPBACK_ORIGIN_RE.match(o)
    if m and _is_valid_port(m.group(1)):
        return True
    return False


def _is_allowed_redirect_uri(uri: str) -> bool:
    raw = (uri or "").strip()
    if not raw or len(raw) > 2048:
        return False
    parsed = urllib.parse.urlsplit(raw)
    if parsed.fragment or parsed.username or parsed.password:
        return False
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is not None and not (1 <= port <= 65535):
        return False

    # Loopback redirect URIs (RFC 8252 / local MCP inspectors & tests)
    if host in ("127.0.0.1", "localhost", "::1"):
        return scheme in ("http", "https")

    # Official Google / Gemini OAuth callback domains (HTTPS only)
    if scheme != "https":
        return False
    allowed_domains = (
        "google.com",
        "googleapis.com",
        "googleusercontent.com",
        "google.dev",
        "goog",
        "google",
        "withgoogle.com",
        "g.co",
        "gstatic.com",
    )
    for domain in allowed_domains:
        if host == domain or host.endswith("." + domain):
            return True
    return False


def _is_within_dir(target: pathlib.Path | str, root: pathlib.Path | str) -> bool:
    try:
        real_root = os.path.normcase(os.path.realpath(str(root)))
        real_target = os.path.normcase(os.path.realpath(str(target)))
        return os.path.commonpath([real_root, real_target]) == real_root
    except (ValueError, OSError):
        return False


def _is_binary_bytes(sample: bytes) -> bool:
    return b"\x00" in sample[:8192]


def _human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KiB"
    return f"{n / (1024 * 1024):.1f} MiB"


def _compute_s256_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _tier_allows(current_tier: str, tool_tier: str) -> bool:
    order = {"readonly": 0, "handoff": 1, "patch": 2, "full_agent": 3}
    return order.get(current_tier, 0) >= order.get(tool_tier, 99)


# ---------------------------------------------------------------------------
# Tool Catalog & JSON Schemas
# ---------------------------------------------------------------------------

_TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        "name": "workspace_snapshot",
        "tier": "readonly",
        "read_only": True,
        "destructive": False,
        "description": (
            "Return a directory tree snapshot of the workspace (skipping build/dependency "
            "noise and sensitive files) along with current git branch and status overview."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative subdirectory inside workspace (default '.').",
                },
                "max_depth": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 8,
                    "description": "Maximum directory traversal depth (default 4).",
                },
                "max_entries": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 1000,
                    "description": "Maximum tree entries to return (default 250).",
                },
                "include_git": {
                    "type": "boolean",
                    "description": "Include git branch and short status overview (default true).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "code_outline",
        "tier": "readonly",
        "read_only": True,
        "destructive": False,
        "description": (
            "Extract symbol outline with line numbers from a workspace source file "
            "(AST for Python; structured patterns for JS/TS/TSX/Rust/Go/Java/Markdown)."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["path"],
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative path to the file inside workspace.",
                },
                "max_symbols": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 1000,
                    "description": "Maximum number of symbols to return (default 300).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "code_search",
        "tier": "readonly",
        "read_only": True,
        "destructive": False,
        "description": (
            "Search workspace files by literal text or regular expression, returning "
            "matching file paths, line numbers, and surrounding context."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search pattern (literal string or regex).",
                },
                "path": {
                    "type": "string",
                    "description": "Relative file or directory to restrict search (default '.').",
                },
                "is_regex": {
                    "type": "boolean",
                    "description": "Treat query as a regular expression (default false).",
                },
                "case_sensitive": {
                    "type": "boolean",
                    "description": "Perform case-sensitive matching (default false).",
                },
                "glob": {
                    "type": "string",
                    "description": "Optional filename glob filter (e.g. '*.py', '*.ts').",
                },
                "context_lines": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 5,
                    "description": "Number of context lines around each match (default 1).",
                },
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "description": "Maximum number of matches to return (default 50).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "batch_read",
        "tier": "readonly",
        "read_only": True,
        "destructive": False,
        "description": (
            "Read 1 to 10 workspace files or line ranges in a single call, returning "
            "sha256:<16hex> CAS digest headers, 1-based line numbers, and chunk continuation hints."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "requests": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 10,
                    "description": "List of file read requests (1..10 items).",
                    "items": {
                        "type": "object",
                        "required": ["path"],
                        "properties": {
                            "path": {"type": "string"},
                            "start_line": {"type": "integer", "minimum": 1},
                            "end_line": {"type": "integer", "minimum": 1},
                            "char_offset": {"type": "integer", "minimum": 0},
                        },
                        "additionalProperties": False,
                    },
                },
                "files": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 10,
                    "description": "Alias for 'requests'.",
                    "items": {
                        "type": "object",
                        "required": ["path"],
                        "properties": {
                            "path": {"type": "string"},
                            "start_line": {"type": "integer", "minimum": 1},
                            "end_line": {"type": "integer", "minimum": 1},
                            "char_offset": {"type": "integer", "minimum": 0},
                        },
                        "additionalProperties": False,
                    },
                },
                "max_total_bytes": {
                    "type": "integer",
                    "minimum": 1024,
                    "maximum": 98304,
                    "description": "Maximum combined response bytes (default 98304).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "git_diff",
        "tier": "readonly",
        "read_only": True,
        "destructive": False,
        "description": (
            "Inspect unstaged, staged, or ref-based git diff and file stat summary "
            "with sensitive files stripped and output length capped."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["unstaged", "staged", "ref"],
                    "description": "Diff mode: 'unstaged', 'staged', or 'ref' (default 'unstaged').",
                },
                "ref": {
                    "type": "string",
                    "description": "Git ref/range when mode='ref' (e.g. 'HEAD', 'HEAD~1', 'main..HEAD').",
                },
                "path": {
                    "type": "string",
                    "description": "Optional relative file/dir path to scope diff.",
                },
                "max_chars": {
                    "type": "integer",
                    "minimum": 1000,
                    "maximum": 96000,
                    "description": "Maximum characters to return (default 48000).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "write_task_note",
        "tier": "handoff",
        "read_only": False,
        "destructive": False,
        "description": (
            "Write or append the planning/handoff note at <workspace_root>/GEMINI_TASK.md "
            "for local Antigravity execution."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["content"],
            "properties": {
                "content": {
                    "type": "string",
                    "description": "Markdown content to write or append to GEMINI_TASK.md.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["overwrite", "append"],
                    "description": "Write mode: 'overwrite' (default) or 'append'.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "safe_patch",
        "tier": "patch",
        "read_only": False,
        "destructive": True,
        "description": (
            "Two-phase atomic multi-file exact replacement or small file creation with "
            "unique hunk verification, optional expected_sha256 CAS lock, automatic backup "
            "snapshots, and CRLF/LF preservation."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["edits"],
            "properties": {
                "summary": {
                    "type": "string",
                    "description": "Optional short description of this patch.",
                },
                "edits": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "required": ["path"],
                        "properties": {
                            "path": {"type": "string"},
                            "mode": {
                                "type": "string",
                                "enum": ["patch", "create"],
                            },
                            "expected_sha256": {"type": "string"},
                            "content": {"type": "string"},
                            "overwrite": {"type": "boolean"},
                            "hunks": {
                                "type": "array",
                                "minItems": 1,
                                "maxItems": 30,
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "old": {"type": "string"},
                                        "new": {"type": "string"},
                                        "old_text": {"type": "string"},
                                        "new_text": {"type": "string"},
                                    },
                                    "additionalProperties": False,
                                },
                            },
                        },
                        "additionalProperties": False,
                    },
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "rollback_last",
        "tier": "patch",
        "read_only": False,
        "destructive": True,
        "description": (
            "Restore the backup snapshot of the most recent safe_patch (or a specific patch_id)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "patch_id": {
                    "type": "string",
                    "description": "Optional patch_id to roll back; defaults to the latest patch.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "system_info",
        "tier": "readonly",
        "read_only": True,
        "destructive": False,
        "description": (
            "Inspect local PC hardware/OS/disk drives, GPU info, installed dev/modding toolchains "
            "(python/node/git/dotnet/java/cargo/blender/cmake), and mounted workspace/game directories."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_gpu": {
                    "type": "boolean",
                    "description": "Query NVIDIA GPU info via nvidia-smi if available (default true).",
                },
                "include_tools": {
                    "type": "boolean",
                    "description": "Probe installed dev/modding toolchain versions (default true).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "write_file",
        "tier": "full_agent",
        "read_only": False,
        "destructive": True,
        "description": (
            "Create, overwrite, or append a text/code/config/script file (up to 2 MiB) inside the "
            "workspace or any mounted extra_roots (e.g. game/mod folders). Automatically backs up "
            "overwritten files for rollback_last. Available only in full_agent tier."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["path", "content"],
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative path inside workspace, or absolute path inside workspace/extra_roots.",
                },
                "content": {
                    "type": "string",
                    "description": "UTF-8 text content to write.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["overwrite", "create_only", "append"],
                    "description": "Write mode (default 'overwrite').",
                },
                "summary": {
                    "type": "string",
                    "description": "Short description saved in backup metadata.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "file_ops",
        "tier": "full_agent",
        "read_only": False,
        "destructive": True,
        "description": (
            "Perform local file/directory operations across workspace and mounted extra_roots: "
            "list_dir, stat, mkdir, copy, move, delete (files are backed up before deletion). "
            "Available only in full_agent tier."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["op", "path"],
            "properties": {
                "op": {
                    "type": "string",
                    "enum": ["list_dir", "stat", "mkdir", "copy", "move", "delete"],
                    "description": "Operation to perform.",
                },
                "path": {
                    "type": "string",
                    "description": "Target file or directory path (relative to workspace or absolute inside extra_roots).",
                },
                "dest": {
                    "type": "string",
                    "description": "Destination path for 'copy' or 'move'.",
                },
                "recursive": {
                    "type": "boolean",
                    "description": "Required for deleting non-empty directories or copying directories (default false).",
                },
                "max_entries": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 500,
                    "description": "Max entries for list_dir (default 200).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "run_command",
        "tier": "full_agent",
        "read_only": False,
        "destructive": True,
        "description": (
            "Execute a local PowerShell or CMD command inside workspace or mounted extra_roots "
            "(for building mods, compiling C#/C++/Java/Python, packing .pak/.zip assets, running tests). "
            "Use background=true for builds taking >45s and poll with command_status. "
            "Available only in full_agent tier."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["command"],
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Command line to execute.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Working directory (relative to workspace or absolute inside workspace/extra_roots).",
                },
                "shell": {
                    "type": "string",
                    "enum": ["powershell", "cmd"],
                    "description": "Shell to run in (default 'powershell').",
                },
                "timeout_sec": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 55,
                    "description": "Foreground timeout in seconds (default 30, max 55 to stay under MCP HTTP timeout).",
                },
                "background": {
                    "type": "boolean",
                    "description": "Run asynchronously and return job_id immediately (for long builds up to 600s).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "command_status",
        "tier": "full_agent",
        "read_only": True,
        "destructive": False,
        "description": (
            "Inspect status/output of a background run_command job_id, list recent jobs, or kill a running job. "
            "Available only in full_agent tier."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "list", "kill"],
                    "description": "Action to perform (default 'status').",
                },
                "job_id": {
                    "type": "string",
                    "description": "Background job ID returned by run_command(background=true).",
                },
                "tail_chars": {
                    "type": "integer",
                    "minimum": 200,
                    "maximum": 60000,
                    "description": "Max trailing output characters to return (default 12000).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "create_checkpoint",
        "tier": "handoff",
        "read_only": False,
        "destructive": False,
        "description": (
            "Create a deduplicated whole-directory Time-Machine backup snapshot of a project or "
            "game/mod folder BEFORE making risky edits or running build commands, so the entire "
            "directory can be rolled back cleanly if anything goes wrong."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Directory to snapshot (relative to workspace or absolute inside workspace/extra_roots; defaults to workspace root).",
                },
                "label": {
                    "type": "string",
                    "description": "Short human-readable checkpoint label (e.g. 'before editing player controller').",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "restore_checkpoint",
        "tier": "patch",
        "read_only": False,
        "destructive": True,
        "description": (
            "Restore a directory to a previously created Time-Machine checkpoint (restores modified/deleted "
            "files and removes newly added stray files; automatically creates a pre_restore safety snapshot first)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "checkpoint_id": {
                    "type": "string",
                    "description": "Checkpoint ID to restore (omit to list available checkpoints).",
                },
                "delete_extra_files": {
                    "type": "boolean",
                    "description": "Remove stray files created after the checkpoint (default true).",
                },
            },
            "additionalProperties": False,
        },
    },
)

_TOOL_BY_NAME: dict[str, dict[str, Any]] = {spec["name"]: spec for spec in _TOOL_SPECS}


# ---------------------------------------------------------------------------
# Code Outline Extractors
# ---------------------------------------------------------------------------

_JS_TS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("class", re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")),
    ("interface", re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)")),
    ("type", re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*=")),
    ("enum", re.compile(r"^\s*(?:export\s+)?(?:const\s+)?enum\s+([A-Za-z_$][\w$]*)")),
    (
        "function",
        re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\("),
    ),
    (
        "const_fn",
        re.compile(
            r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"
        ),
    ),
    (
        "const_fn",
        re.compile(
            r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?function\b"
        ),
    ),
)

_RUST_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("mod", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z_]\w*)")),
    ("struct", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?struct\s+([A-Za-z_]\w*)")),
    ("enum", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?enum\s+([A-Za-z_]\w*)")),
    ("trait", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:unsafe\s+)?trait\s+([A-Za-z_]\w*)")),
    ("impl", re.compile(r"^\s*(?:unsafe\s+)?impl(?:<[^>]*>)?\s+([A-Za-z0-9_:<>,\s]+?)\s*(?:where|\{)")),
    ("fn", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)")),
    ("type", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?type\s+([A-Za-z_]\w*)")),
)

_GO_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("type", re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b")),
    ("method", re.compile(r"^\s*func\s*\([^)]+\)\s*([A-Za-z_]\w*)\s*\(")),
    ("func", re.compile(r"^\s*func\s+([A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*\(")),
)

_JAVA_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "type",
        re.compile(
            r"^\s*(?:(?:public|protected|private|abstract|final|static|sealed)\s+)*(?:class|interface|enum|record)\s+([A-Za-z_]\w*)"
        ),
    ),
    (
        "method",
        re.compile(
            r"^\s*(?:(?:public|protected|private|static|final|synchronized|abstract|native|default)\s+)+(?:<[^>]+>\s+)?[A-Za-z_][\w<>\[\],.\s?]*\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:throws\s+[^{]+)?\{"
        ),
    ),
)

_PY_FALLBACK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("class", re.compile(r"^(\s*)class\s+([A-Za-z_]\w*)")),
    ("def", re.compile(r"^(\s*)(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(")),
)


def _extract_python_outline(source: str, max_symbols: int) -> list[str]:
    symbols: list[str] = []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        for idx, line in enumerate(source.splitlines(), start=1):
            for kind, pat in _PY_FALLBACK_PATTERNS:
                m = pat.match(line)
                if m:
                    indent = "  " if m.group(1) else ""
                    symbols.append(f"L{idx}: {indent}{kind} {m.group(2)}")
                    break
            if len(symbols) >= max_symbols:
                break
        return symbols

    def _visit_body(stmts: list[ast.stmt], prefix: str, depth: int) -> None:
        for node in stmts:
            if len(symbols) >= max_symbols:
                return
            if isinstance(node, ast.ClassDef):
                end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
                indent = "  " * depth
                symbols.append(f"L{node.lineno}-L{end_ln}: {indent}class {prefix}{node.name}")
                _visit_body(node.body, f"{prefix}{node.name}.", depth + 1)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
                indent = "  " * depth
                kind = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                args = [a.arg for a in node.args.args]
                if node.args.vararg:
                    args.append("*" + node.args.vararg.arg)
                if node.args.kwarg:
                    args.append("**" + node.args.kwarg.arg)
                sig = ", ".join(args[:8]) + (", ..." if len(args) > 8 else "")
                symbols.append(f"L{node.lineno}-L{end_ln}: {indent}{kind} {prefix}{node.name}({sig})")

    _visit_body(tree.body, "", 0)
    return symbols


def _extract_markdown_outline(source: str, max_symbols: int) -> list[str]:
    symbols: list[str] = []
    in_fence = False
    fence_char = ""
    for idx, line in enumerate(source.splitlines(), start=1):
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            ch = stripped[:3]
            if not in_fence:
                in_fence = True
                fence_char = ch
            elif stripped.startswith(fence_char):
                in_fence = False
            continue
        if in_fence:
            continue
        m = re.match(r"^(#{1,6})\s+(.+?)\s*#*$", stripped)
        if m:
            level = len(m.group(1))
            title = m.group(2).strip()
            symbols.append(f"L{idx}: {'  ' * (level - 1)}{m.group(1)} {title}")
            if len(symbols) >= max_symbols:
                break
    return symbols


def _extract_regex_outline(
    source: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
    max_symbols: int,
) -> list[str]:
    symbols: list[str] = []
    for idx, line in enumerate(source.splitlines(), start=1):
        for kind, pat in patterns:
            m = pat.match(line)
            if m:
                name = m.group(1).strip()
                symbols.append(f"L{idx}: {kind} {name}")
                break
        if len(symbols) >= max_symbols:
            break
    return symbols


# ---------------------------------------------------------------------------
# GeminiMcpBridge
# ---------------------------------------------------------------------------

class GeminiMcpBridge:
    """Standalone Streamable HTTP MCP + OAuth 2.1/PKCE/DCR server bridge."""

    def __init__(
        self,
        state_dir: str,
        get_workspace_root: Callable[[], Any],
        get_allowed_roots: Callable[[], Iterable[Any]],
        is_sensitive_path: Callable[[Any], bool],
        redact_secrets: Callable[[str], str],
        get_public_base_url: Callable[[], dict[str, Any]],
    ) -> None:
        self.state_dir = pathlib.Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._state_dir_real = os.path.normcase(os.path.realpath(str(self.state_dir)))

        self._get_workspace_root = get_workspace_root
        self._get_allowed_roots = get_allowed_roots
        self._is_sensitive_path_cb = is_sensitive_path
        self._redact_secrets_cb = redact_secrets
        self._get_public_base_url = get_public_base_url

        self._lock = threading.RLock()
        self._config_path = self.state_dir / "config.json"
        self._clients_path = self.state_dir / "clients.json"
        self._tokens_path = self.state_dir / "tokens.json"
        self._audit_path = self.state_dir / "audit.jsonl"
        self._oauth_debug_path = self.state_dir / "oauth_debug.jsonl"
        self._backups_dir = self.state_dir / "backups"
        self._checkpoints_dir = self.state_dir / "checkpoints"
        self._cp_blobs_dir = self._checkpoints_dir / "blobs"
        self._cp_manifests_dir = self._checkpoints_dir / "manifests"
        self._last_auto_cp_ts: dict[str, float] = {}

        self._config: dict[str, Any] = {}
        self._clients: dict[str, dict[str, Any]] = {}
        self._tokens: list[dict[str, Any]] = []
        self._auth_codes: dict[str, dict[str, Any]] = {}
        self._sessions: dict[str, dict[str, Any]] = {}
        self._auth_failures: dict[str, list[float]] = {}
        self._bg_jobs: dict[str, dict[str, Any]] = {}

        self._load_state()

    # ------------------------------------------------------------------
    # State Persistence
    # ------------------------------------------------------------------

    def _load_state(self) -> None:
        with self._lock:
            raw_cfg = _read_json_safe(self._config_path, {})
            if not isinstance(raw_cfg, dict):
                raw_cfg = {}
            changed = False

            enabled = raw_cfg.get("enabled")
            if not isinstance(enabled, bool):
                enabled = True
                changed = True

            tier = raw_cfg.get("permission_tier")
            if tier not in PERMISSION_TIERS:
                tier = "handoff"
                changed = True

            app_name = str(raw_cfg.get("app_name") or "").strip()
            if not app_name:
                app_name = "AntigravityLocal"
                changed = True

            allow_path_secret = raw_cfg.get("allow_path_secret")
            if not isinstance(allow_path_secret, bool):
                allow_path_secret = True
                changed = True

            custom_ws = str(raw_cfg.get("custom_workspace_root") or "").strip()

            path_secret = str(raw_cfg.get("path_secret") or "").strip()
            if len(path_secret) < 32:
                path_secret = secrets.token_urlsafe(32)
                changed = True

            oauth_password = str(raw_cfg.get("oauth_password") or "").strip()
            if len(oauth_password) < 12:
                oauth_password = _generate_oauth_password()
                changed = True

            oauth_client_id = str(raw_cfg.get("oauth_client_id") or "").strip()
            if len(oauth_client_id) < 12:
                oauth_client_id = f"agylocal_{secrets.token_hex(8)}"
                changed = True

            oauth_client_secret = str(raw_cfg.get("oauth_client_secret") or "").strip()
            if len(oauth_client_secret) < 24:
                oauth_client_secret = secrets.token_urlsafe(32)
                changed = True

            raw_extra = raw_cfg.get("extra_roots")
            extra_roots: list[str] = []
            if isinstance(raw_extra, list):
                for item in raw_extra:
                    s = str(item or "").strip()
                    if s and s not in extra_roots:
                        extra_roots.append(s)

            auto_cp = raw_cfg.get("auto_checkpoint_before_cmd")
            if not isinstance(auto_cp, bool):
                auto_cp = True
                changed = True

            self._config = {
                "enabled": enabled,
                "permission_tier": tier,
                "app_name": app_name,
                "allow_path_secret": allow_path_secret,
                "custom_workspace_root": custom_ws,
                "extra_roots": extra_roots,
                "auto_checkpoint_before_cmd": auto_cp,
                "path_secret": path_secret,
                "oauth_password": oauth_password,
                "oauth_client_id": oauth_client_id,
                "oauth_client_secret": oauth_client_secret,
            }
            if changed or not self._config_path.is_file():
                _atomic_write_json(self._config_path, self._config)

            raw_clients = _read_json_safe(self._clients_path, {})
            self._clients = raw_clients if isinstance(raw_clients, dict) else {}

            raw_tokens = _read_json_safe(self._tokens_path, [])
            self._tokens = raw_tokens if isinstance(raw_tokens, list) else []
            self._prune_expired_tokens_locked(save=False)

    def _save_config_locked(self) -> None:
        _atomic_write_json(self._config_path, self._config)

    def _save_clients_locked(self) -> None:
        _atomic_write_json(self._clients_path, self._clients)

    def _save_tokens_locked(self) -> None:
        _atomic_write_json(self._tokens_path, self._tokens)

    def _prune_expired_tokens_locked(self, *, save: bool = True) -> None:
        now = time.time()
        kept = [
            rec
            for rec in self._tokens
            if isinstance(rec, dict)
            and float(rec.get("refresh_expires_at", 0)) > now
        ]
        if len(kept) != len(self._tokens):
            self._tokens = kept
            if save:
                self._save_tokens_locked()

    def _prune_expired_auth_codes_locked(self) -> None:
        now = time.time()
        expired = [k for k, v in self._auth_codes.items() if float(v.get("expires_at", 0)) <= now]
        for k in expired:
            self._auth_codes.pop(k, None)

    # ------------------------------------------------------------------
    # Path / Workspace / Security Helpers
    # ------------------------------------------------------------------

    def _default_workspace_root(self) -> pathlib.Path:
        val = self._get_workspace_root() if callable(self._get_workspace_root) else os.getcwd()
        return pathlib.Path(os.path.realpath(str(val)))

    def _allowed_roots(self) -> list[pathlib.Path]:
        roots: list[pathlib.Path] = []
        if callable(self._get_allowed_roots):
            try:
                raw = self._get_allowed_roots()
                if raw:
                    for item in raw:
                        rp = pathlib.Path(os.path.realpath(str(item)))
                        if rp not in roots:
                            roots.append(rp)
            except Exception:
                pass
        default_ws = self._default_workspace_root()
        if default_ws not in roots:
            roots.append(default_ws)
        return roots

    def _active_workspace_root(self) -> pathlib.Path:
        with self._lock:
            custom = str(self._config.get("custom_workspace_root") or "").strip()
        if custom:
            try:
                p = pathlib.Path(os.path.realpath(custom))
                if p.is_dir() and self._is_valid_workspace_candidate(p):
                    return p
            except Exception:
                pass
        return self._default_workspace_root()

    def _is_valid_workspace_candidate(self, candidate: pathlib.Path) -> bool:
        try:
            real_cand = pathlib.Path(os.path.realpath(str(candidate)))
        except OSError:
            return False
        if not real_cand.is_dir():
            return False
        # Reject filesystem root (e.g. C:\ or /)
        if real_cand == real_cand.parent:
            return False
        # Reject state_dir itself
        if _is_within_dir(real_cand, self.state_dir):
            return False
        # Reject sensitive paths
        if self._is_sensitive_path(real_cand):
            return False
        # Must lie within allowed roots
        roots = self._allowed_roots()
        return any(_is_within_dir(real_cand, r) for r in roots)

    def _is_sensitive_path(self, target: pathlib.Path) -> bool:
        try:
            real_str = os.path.realpath(str(target))
            rp = pathlib.Path(real_str)
        except Exception:
            rp = target
            real_str = str(target)

        # Protect our own state directory (config/tokens/backups/audit)
        if _is_within_dir(rp, self.state_dir):
            return True

        name_low = rp.name.rstrip(" .").lower()
        if (
            name_low in _BUILTIN_SENSITIVE_NAMES
            or name_low.startswith(".env")
            or name_low.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"))
            or name_low.endswith(_BUILTIN_SENSITIVE_SUFFIXES)
        ):
            return True

        if self._is_protected_system_path(rp):
            return True

        posix_low = "/" + rp.as_posix().lstrip("/").lower()
        posix_slash = posix_low + "/"
        if any(seg in posix_slash for seg in _BUILTIN_SENSITIVE_SEGS):
            return True
        for sub in _BUILTIN_SENSITIVE_SUBPATHS:
            if sub.endswith("/"):
                if sub in posix_slash:
                    return True
            else:
                if posix_low.endswith(sub) or (sub + "/") in posix_slash:
                    return True

        if callable(self._is_sensitive_path_cb):
            try:
                if bool(self._is_sensitive_path_cb(rp)):
                    return True
            except (TypeError, AttributeError):
                try:
                    if bool(self._is_sensitive_path_cb(real_str)):
                        return True
                except Exception:
                    return True
            except Exception:
                return True
        return False

    def _is_protected_system_path(self, path: pathlib.Path) -> bool:
        try:
            rp = pathlib.Path(os.path.realpath(str(path)))
        except OSError:
            return True
        posix = "/" + rp.as_posix().lstrip("/").lower()
        posix_slash = posix.rstrip("/") + "/"
        # Strip Windows drive prefix like /c:/ -> /
        no_drive = re.sub(r"^/[a-z]:/", "/", posix_slash)
        for sub in _PROTECTED_OS_SUBPATHS:
            if sub in no_drive:
                return True
        # Protect C:\ root directly (allow explicit non-system subdirs only, or non-C drive roots)
        if re.match(r"^/c:/?$", posix):
            return True
        return False

    def _active_extra_roots(self) -> list[pathlib.Path]:
        with self._lock:
            raw_list = list(self._config.get("extra_roots") or [])
        out: list[pathlib.Path] = []
        for item in raw_list:
            try:
                p = pathlib.Path(os.path.realpath(str(item)))
                if p.is_dir() and not _is_within_dir(p, self.state_dir) and not self._is_protected_system_path(p):
                    if p not in out:
                        out.append(p)
            except OSError:
                continue
        return out

    def _resolve_in_workspace(
        self,
        raw_path: str,
        *,
        workspace_root: pathlib.Path | None = None,
        allow_root: bool = False,
        allow_nonexistent: bool = False,
        allow_extra_roots: bool = True,
    ) -> pathlib.Path:
        ws = workspace_root if workspace_root is not None else self._active_workspace_root()
        ws_real = pathlib.Path(os.path.realpath(str(ws)))
        allowed_bases = [ws_real]
        if allow_extra_roots:
            for er in self._active_extra_roots():
                if er not in allowed_bases:
                    allowed_bases.append(er)

        s = str(raw_path or "").strip()
        if "\x00" in s:
            raise PermissionError("Path contains null byte.")
        if not s or s == ".":
            if allow_root:
                return ws_real
            raise PermissionError("File path is required.")

        # Reject Windows alternate data streams or device paths
        if s.startswith("\\\\.\\") or s.startswith("\\\\?\\"):
            raise PermissionError("Device paths are not permitted.")
        norm_slashes = s.replace("\\", "/")
        parts = [p for p in norm_slashes.split("/") if p]
        for idx, part in enumerate(parts):
            if ":" in part and not (idx == 0 and len(part) == 2 and part[0].isalpha() and part[1] == ":"):
                raise PermissionError("Colon/stream syntax in path component is not permitted.")
            base_part = part.split(".", 1)[0].lower()
            if base_part in _RESERVED_WIN_NAMES:
                raise PermissionError(f"Reserved device filename not permitted: {part}")

        cand = pathlib.Path(s)
        joined = cand if cand.is_absolute() else (ws_real / cand)
        resolved = pathlib.Path(os.path.realpath(str(joined)))

        matched_base: pathlib.Path | None = None
        for base in allowed_bases:
            if _is_within_dir(resolved, base):
                matched_base = base
                break

        if matched_base is None:
            raise PermissionError(f"Path escapes workspace root: {raw_path}")

        if not allow_root and os.path.normcase(str(resolved)) == os.path.normcase(str(matched_base)):
            raise PermissionError("Target must be a file or subdirectory inside workspace, not root itself.")

        if not allow_nonexistent and not resolved.exists():
            raise FileNotFoundError(f"Path does not exist: {raw_path}")

        # Verify no ancestor symlink escapes allowed roots for nonexistent files
        if allow_nonexistent and not resolved.exists():
            cur = joined
            while not cur.exists():
                parent = cur.parent
                if parent == cur:
                    break
                cur = parent
            if not any(_is_within_dir(cur, base) for base in allowed_bases):
                raise PermissionError(f"Ancestor path escapes workspace root: {raw_path}")

        if self._is_sensitive_path(resolved):
            raise PermissionError(f"Access denied to sensitive path: {raw_path}")

        return resolved

    def _rel_posix(self, path: pathlib.Path, ws_root: pathlib.Path) -> str:
        try:
            rel = os.path.relpath(os.path.realpath(str(path)), os.path.realpath(str(ws_root)))
            return rel.replace("\\", "/")
        except ValueError:
            return path.as_posix()

    def _redact(self, text: str) -> str:
        out = str(text or "")
        if not out:
            return ""
        if callable(self._redact_secrets_cb):
            try:
                out = str(self._redact_secrets_cb(out))
            except Exception:
                pass
        for pat, repl in _BUILTIN_REDACT_PATTERNS:
            out = pat.sub(repl, out)
        # Never leak our own path_secret or oauth_password in tool output
        with self._lock:
            own_secret = str(self._config.get("path_secret") or "")
            own_pw = str(self._config.get("oauth_password") or "")
        if own_secret and own_secret in out:
            out = out.replace(own_secret, "[REDACTED_MCP_SECRET]")
        if own_pw and own_pw in out:
            out = out.replace(own_pw, "[REDACTED_OAUTH_PASSWORD]")
        return out

    def _public_url_info(self) -> dict[str, Any]:
        default = {"url": "", "kind": "none", "is_fixed": False}
        if not callable(self._get_public_base_url):
            return default
        try:
            info = self._get_public_base_url()
            if not isinstance(info, dict):
                return default
            url = str(info.get("url") or "").strip().rstrip("/")
            kind = str(info.get("kind") or "none").strip() or "none"
            is_fixed = bool(info.get("is_fixed", False))
            return {"url": url, "kind": kind, "is_fixed": is_fixed}
        except Exception:
            return default

    def _effective_base_url(self, request: web.Request | None = None) -> str:
        info = self._public_url_info()
        if info["url"]:
            return info["url"]
        if request is not None:
            proto = (request.headers.get("X-Forwarded-Proto") or request.scheme or "http").split(",")[0].strip()
            host = (request.headers.get("X-Forwarded-Host") or request.host or "127.0.0.1").split(",")[0].strip()
            return f"{proto}://{host}".rstrip("/")
        return ""

    # ------------------------------------------------------------------
    # Frozen Public Routing & Management Interface
    # ------------------------------------------------------------------

    def is_mcp_or_oauth_path(self, path: str) -> bool:
        p = str(path or "").split("?", 1)[0]
        if not p:
            return False
        if p == "/mcp" or p.startswith("/mcp/"):
            return True
        if p.startswith("/.well-known/oauth-") or p.startswith("/.well-known/openid-configuration"):
            return True
        if p == "/oauth" or p.startswith("/oauth/"):
            return True
        if p == "/register" or p == "/register/":
            return True
        return False

    def _log_oauth_debug(self, request: web.Request, event: str, status: int, detail: dict[str, Any] | None = None) -> None:
        try:
            rec: dict[str, Any] = {
                "ts": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                "event": event,
                "method": request.method,
                "path": request.path,
                "status": int(status),
                "origin": (request.headers.get("Origin") or "")[:120],
                "ua": (request.headers.get("User-Agent") or "")[:160],
                "host": (request.headers.get("X-Forwarded-Host") or request.host or "")[:120],
            }
            if detail:
                rec["detail"] = detail
            line = json.dumps(rec, ensure_ascii=False) + "\n"
            with self._lock:
                with self._oauth_debug_path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
        except Exception:
            pass

    def register_routes(self, app: web.Application) -> None:
        # OAuth 2.1 Discovery (RFC 9728 + RFC 8414 + OIDC fallback)
        app.router.add_get("/.well-known/oauth-protected-resource", self._handle_protected_resource)
        app.router.add_options("/.well-known/oauth-protected-resource", self._handle_cors_preflight)
        app.router.add_get("/.well-known/oauth-protected-resource/mcp", self._handle_protected_resource)
        app.router.add_options("/.well-known/oauth-protected-resource/mcp", self._handle_cors_preflight)
        app.router.add_get("/.well-known/oauth-authorization-server", self._handle_authorization_server)
        app.router.add_options("/.well-known/oauth-authorization-server", self._handle_cors_preflight)
        app.router.add_get("/.well-known/oauth-authorization-server/mcp", self._handle_authorization_server)
        app.router.add_options("/.well-known/oauth-authorization-server/mcp", self._handle_cors_preflight)
        app.router.add_get("/.well-known/openid-configuration", self._handle_authorization_server)
        app.router.add_options("/.well-known/openid-configuration", self._handle_cors_preflight)
        app.router.add_get("/.well-known/openid-configuration/mcp", self._handle_authorization_server)
        app.router.add_options("/.well-known/openid-configuration/mcp", self._handle_cors_preflight)

        # OAuth 2.1 DCR + Authorize + Token
        app.router.add_post("/register", self._handle_register)
        app.router.add_options("/register", self._handle_cors_preflight)
        app.router.add_get("/oauth/authorize", self._handle_authorize_get)
        app.router.add_post("/oauth/authorize", self._handle_authorize_post)
        app.router.add_post("/oauth/token", self._handle_token)
        app.router.add_options("/oauth/token", self._handle_cors_preflight)

        # Streamable HTTP MCP (OAuth Bearer)
        app.router.add_post("/mcp", self._handle_mcp_oauth)
        app.router.add_get("/mcp", self._handle_mcp_get_oauth)
        app.router.add_delete("/mcp", self._handle_mcp_delete_oauth)
        app.router.add_options("/mcp", self._handle_cors_preflight)

        # Streamable HTTP MCP (256-bit path secret for Developer Mode)
        app.router.add_post("/mcp/{secret}", self._handle_mcp_secret)
        app.router.add_get("/mcp/{secret}", self._handle_mcp_get_secret)
        app.router.add_delete("/mcp/{secret}", self._handle_mcp_delete_secret)
        app.router.add_options("/mcp/{secret}", self._handle_cors_preflight)

    def get_status(self) -> dict[str, Any]:
        ws = self._active_workspace_root()
        pub = self._public_url_info()
        pub_url = pub["url"]

        with self._lock:
            self._prune_expired_tokens_locked(save=False)
            cfg = dict(self._config)
            now = time.time()
            active_tokens_count = sum(
                1 for rec in self._tokens if float(rec.get("refresh_expires_at", 0)) > now
            )

        tier = cfg["permission_tier"]
        tools_list = [
            {
                "name": spec["name"],
                "tier": spec["tier"],
                "read_only": bool(spec["read_only"]),
                "enabled": bool(cfg["enabled"] and _tier_allows(tier, spec["tier"])),
                "description": spec["description"],
            }
            for spec in _TOOL_SPECS
        ]

        mcp_url = f"{pub_url}/mcp" if pub_url else ""
        if pub_url and cfg["allow_path_secret"]:
            mcp_secret_url = f"{pub_url}/mcp/{cfg['path_secret']}"
        elif cfg["allow_path_secret"]:
            mcp_secret_url = ""
        else:
            mcp_secret_url = ""

        task_note_path = ws / "GEMINI_TASK.md"
        task_note_exists = False
        try:
            task_note_exists = task_note_path.is_file() and _is_within_dir(task_note_path, ws)
        except OSError:
            task_note_exists = False

        backups = self._list_workspace_backups(ws)
        last_patch_id = backups[0]["patch_id"] if backups else ""
        audit_count = self._count_audit_entries()

        return {
            "enabled": bool(cfg["enabled"]),
            "permission_tier": tier,
            "app_name": cfg["app_name"],
            "allow_path_secret": bool(cfg["allow_path_secret"]),
            "workspace_root": ws.as_posix(),
            "custom_workspace_root": cfg["custom_workspace_root"],
            "extra_roots": [p.as_posix() for p in self._active_extra_roots()],
            "auto_checkpoint_before_cmd": bool(cfg.get("auto_checkpoint_before_cmd", True)),
            "checkpoints_count": len(self.list_checkpoints(limit=100)),
            "public_base_url": pub_url,
            "public_url_kind": pub["kind"],
            "public_url_fixed": bool(pub["is_fixed"]),
            "mcp_url": mcp_url,
            "mcp_secret_url": mcp_secret_url,
            "oauth_password": cfg["oauth_password"],
            "oauth_client_id": cfg["oauth_client_id"],
            "oauth_client_secret": cfg["oauth_client_secret"],
            "active_tokens_count": active_tokens_count,
            "tools": tools_list,
            "task_note_exists": task_note_exists,
            "last_patch_id": last_patch_id,
            "patch_backups_count": len(backups),
            "audit_count": audit_count,
        }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise ValueError("Config patch must be a JSON object.")

        with self._lock:
            updated = dict(self._config)

            if "enabled" in patch:
                if not isinstance(patch["enabled"], bool):
                    raise ValueError("'enabled' must be a boolean.")
                updated["enabled"] = patch["enabled"]

            if "permission_tier" in patch:
                tier = str(patch["permission_tier"] or "").strip().lower()
                if tier not in PERMISSION_TIERS:
                    raise ValueError(f"Invalid permission_tier: {tier}. Must be one of {PERMISSION_TIERS}.")
                updated["permission_tier"] = tier

            if "app_name" in patch:
                name = str(patch["app_name"] or "").strip()
                if not name or len(name) > 64 or any(c in name for c in "\r\n\x00<>\"'"):
                    raise ValueError("Invalid app_name (must be 1..64 printable characters).")
                updated["app_name"] = name

            if "allow_path_secret" in patch:
                if not isinstance(patch["allow_path_secret"], bool):
                    raise ValueError("'allow_path_secret' must be a boolean.")
                updated["allow_path_secret"] = patch["allow_path_secret"]

            if "custom_workspace_root" in patch:
                raw_ws = str(patch["custom_workspace_root"] or "").strip()
                if not raw_ws:
                    updated["custom_workspace_root"] = ""
                else:
                    cand = pathlib.Path(os.path.realpath(raw_ws))
                    if not cand.is_dir():
                        raise ValueError(f"custom_workspace_root does not exist or is not a directory: {raw_ws}")
                    if not self._is_valid_workspace_candidate(cand):
                        raise ValueError(
                            f"custom_workspace_root is outside allowed roots or points to a protected path: {raw_ws}"
                        )
                    updated["custom_workspace_root"] = cand.as_posix()

            if "extra_roots" in patch:
                raw_er = patch["extra_roots"]
                if isinstance(raw_er, str):
                    items = [x.strip() for x in re.split(r"[\r\n;]+", raw_er) if x.strip()]
                elif isinstance(raw_er, list):
                    items = [str(x or "").strip() for x in raw_er if str(x or "").strip()]
                else:
                    raise ValueError("'extra_roots' must be a list of directory paths or newline-separated string.")
                if len(items) > _MAX_EXTRA_ROOTS:
                    raise ValueError(f"At most {_MAX_EXTRA_ROOTS} extra_roots are permitted.")
                clean_roots: list[str] = []
                for item in items:
                    cand = pathlib.Path(os.path.realpath(item))
                    if not cand.is_dir():
                        raise ValueError(f"extra_root does not exist or is not a directory: {item}")
                    if _is_within_dir(cand, self.state_dir) or self._is_protected_system_path(cand) or self._is_sensitive_path(cand):
                        raise ValueError(f"extra_root points to a protected or sensitive path: {item}")
                    ps = cand.as_posix()
                    if ps not in clean_roots:
                        clean_roots.append(ps)
                updated["extra_roots"] = clean_roots

            if "auto_checkpoint_before_cmd" in patch:
                if not isinstance(patch["auto_checkpoint_before_cmd"], bool):
                    raise ValueError("'auto_checkpoint_before_cmd' must be a boolean.")
                updated["auto_checkpoint_before_cmd"] = patch["auto_checkpoint_before_cmd"]

            self._config = updated
            self._save_config_locked()

        return self.get_status()

    def rotate_secret(self) -> dict[str, Any]:
        with self._lock:
            self._config["path_secret"] = secrets.token_urlsafe(32)
            self._save_config_locked()
        return self.get_status()

    def reset_oauth_password(self) -> dict[str, Any]:
        with self._lock:
            self._config["oauth_password"] = _generate_oauth_password()
            self._save_config_locked()
        return self.get_status()

    def revoke_all_tokens(self) -> dict[str, Any]:
        with self._lock:
            self._tokens = []
            self._auth_codes.clear()
            self._sessions.clear()
            self._save_tokens_locked()
        return self.get_status()

    def get_audit_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        try:
            lim = max(1, min(int(limit), 500))
        except (TypeError, ValueError):
            lim = 50
        with self._lock:
            if not self._audit_path.is_file():
                return []
            try:
                lines = self._audit_path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                return []

        entries: list[dict[str, Any]] = []
        for raw in reversed(lines):
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    entries.append(obj)
            except json.JSONDecodeError:
                continue
            if len(entries) >= lim:
                break
        return entries

    def read_task_note(self) -> dict[str, Any]:
        ws = self._active_workspace_root()
        target = ws / "GEMINI_TASK.md"
        real_target = pathlib.Path(os.path.realpath(str(target)))
        if not _is_within_dir(real_target, ws):
            return {
                "exists": False,
                "path": target.as_posix(),
                "content": "",
                "mtime": None,
                "size_bytes": 0,
            }
        if not real_target.is_file():
            return {
                "exists": False,
                "path": real_target.as_posix(),
                "content": "",
                "mtime": None,
                "size_bytes": 0,
            }
        try:
            st = real_target.stat()
            content = real_target.read_text(encoding="utf-8", errors="replace")
            return {
                "exists": True,
                "path": real_target.as_posix(),
                "content": content,
                "mtime": st.st_mtime,
                "size_bytes": st.st_size,
            }
        except OSError:
            return {
                "exists": False,
                "path": real_target.as_posix(),
                "content": "",
                "mtime": None,
                "size_bytes": 0,
            }

    def rollback_last_patch(self, patch_id: str = "") -> dict[str, Any]:
        ws = self._active_workspace_root()
        ws_dir = self._workspace_backup_dir(ws)
        backups = self._list_workspace_backups(ws)

        req_id = str(patch_id or "").strip()
        target_manifest: dict[str, Any] | None = None

        if req_id:
            if not _PATCH_ID_RE.match(req_id):
                return {
                    "ok": False,
                    "patch_id": req_id,
                    "restored_files": [],
                    "error": f"Invalid patch_id format: {req_id}",
                }
            mpath = ws_dir / req_id / "manifest.json"
            data = _read_json_safe(mpath, None)
            if isinstance(data, dict):
                target_manifest = data
            else:
                return {
                    "ok": False,
                    "patch_id": req_id,
                    "restored_files": [],
                    "error": f"Patch backup not found: {req_id}",
                }
        else:
            # Prefer most recent backup not yet rolled back; fall back to latest overall
            for item in backups:
                if not item.get("rolled_back"):
                    target_manifest = item
                    break
            if target_manifest is None and backups:
                target_manifest = backups[0]
            if target_manifest is None:
                return {
                    "ok": False,
                    "patch_id": "",
                    "restored_files": [],
                    "error": "No patch backup found for the current workspace.",
                }

        pid = str(target_manifest.get("patch_id") or req_id)
        patch_dir = ws_dir / pid
        files_meta = target_manifest.get("files") or []
        if not isinstance(files_meta, list):
            return {
                "ok": False,
                "patch_id": pid,
                "restored_files": [],
                "error": "Corrupted backup manifest.",
            }

        restored: list[str] = []
        with self._lock:
            try:
                # Validate all destinations first
                plan: list[tuple[pathlib.Path, bool, pathlib.Path | None, str]] = []
                for entry in files_meta:
                    rel_path = str(entry.get("rel_path") or "").strip()
                    existed = bool(entry.get("existed", True))
                    dst = self._resolve_in_workspace(rel_path, workspace_root=ws, allow_nonexistent=True)
                    src_backup: pathlib.Path | None = None
                    if existed:
                        backup_rel = str(entry.get("backup_rel") or "").strip()
                        src_backup = patch_dir / backup_rel
                        if not _is_within_dir(src_backup, patch_dir) or not src_backup.is_file():
                            raise FileNotFoundError(f"Backup snapshot missing for {rel_path}")
                    plan.append((dst, existed, src_backup, rel_path))

                # Apply restoration
                for dst, existed, src_backup, rel_path in plan:
                    if existed and src_backup is not None:
                        data_bytes = src_backup.read_bytes()
                        _atomic_write_bytes(dst, data_bytes)
                        restored.append(rel_path)
                    else:
                        # File was created by safe_patch: remove it on rollback
                        if dst.is_file():
                            dst.unlink()
                            restored.append(f"{rel_path} (removed newly created file)")
                        else:
                            restored.append(f"{rel_path} (already absent)")

                target_manifest["rolled_back"] = True
                target_manifest["rolled_back_at"] = _utc_now_iso()
                _atomic_write_json(patch_dir / "manifest.json", target_manifest)
            except Exception as exc:
                return {
                    "ok": False,
                    "patch_id": pid,
                    "restored_files": restored,
                    "error": str(exc),
                }

        return {
            "ok": True,
            "patch_id": pid,
            "restored_files": restored,
            "error": "",
        }

    # ------------------------------------------------------------------
    # Audit & Backup Internals
    # ------------------------------------------------------------------

    def _count_audit_entries(self) -> int:
        with self._lock:
            if not self._audit_path.is_file():
                return 0
            try:
                with open(self._audit_path, "r", encoding="utf-8", errors="replace") as fh:
                    return sum(1 for line in fh if line.strip())
            except OSError:
                return 0

    def _append_audit(
        self,
        *,
        tool: str,
        args_summary: str,
        ok: bool,
        duration_ms: float,
        resp_bytes: int,
        auth_mode: str,
        files_touched: list[str],
        error: str = "",
    ) -> None:
        entry = {
            "timestamp": _utc_now_iso(),
            "tool": tool,
            "args_summary": self._redact(args_summary)[:240],
            "ok": bool(ok),
            "duration_ms": round(float(duration_ms), 2),
            "bytes": int(resp_bytes),
            "auth_mode": auth_mode,
            "files_touched": [str(f) for f in files_touched[:50]],
            "error": self._redact(error)[:400] if error else "",
        }
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with self._lock:
            try:
                self._audit_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self._audit_path, "a", encoding="utf-8") as fh:
                    fh.write(line)
                # Periodically trim if file grows past _MAX_AUDIT_ENTRIES + 200
                if self._audit_path.stat().st_size > 512 * 1024:
                    lines = self._audit_path.read_text(encoding="utf-8", errors="replace").splitlines()
                    if len(lines) > _MAX_AUDIT_ENTRIES:
                        trimmed = "\n".join(lines[-_MAX_AUDIT_ENTRIES:]) + "\n"
                        _atomic_write_bytes(self._audit_path, trimmed.encode("utf-8"))
            except OSError:
                pass

    def _workspace_backup_dir(self, ws: pathlib.Path) -> pathlib.Path:
        ws_key = _sha256_text(os.path.normcase(os.path.realpath(str(ws))))[:16]
        return self._backups_dir / ws_key

    def _list_workspace_backups(self, ws: pathlib.Path) -> list[dict[str, Any]]:
        ws_dir = self._workspace_backup_dir(ws)
        if not ws_dir.is_dir():
            return []
        manifests: list[dict[str, Any]] = []
        try:
            for child in ws_dir.iterdir():
                if not child.is_dir():
                    continue
                mpath = child / "manifest.json"
                data = _read_json_safe(mpath, None)
                if isinstance(data, dict) and data.get("patch_id"):
                    manifests.append(data)
        except OSError:
            return []
        manifests.sort(key=lambda m: float(m.get("created_ts", 0)), reverse=True)
        return manifests

    # ------------------------------------------------------------------
    # HTTP CORS & Security Headers
    # ------------------------------------------------------------------

    def _base_security_headers(self) -> dict[str, str]:
        return {
            "Vary": "Origin",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        }

    def _check_origin_and_headers(
        self,
        request: web.Request,
        *,
        allow_same_origin: bool = False,
    ) -> tuple[bool, dict[str, str]]:
        headers = self._base_security_headers()
        origin = (request.headers.get("Origin") or "").strip()
        if not origin:
            return True, headers

        if _is_allowed_origin(origin):
            headers["Access-Control-Allow-Origin"] = origin
            headers["Access-Control-Expose-Headers"] = (
                "Mcp-Session-Id, MCP-Protocol-Version, WWW-Authenticate"
            )
            return True, headers

        if allow_same_origin:
            allowed_same: set[str] = set()
            req_origin = f"{request.scheme}://{request.host}".rstrip("/").lower()
            allowed_same.add(req_origin)
            fwd_proto = (
                (request.headers.get("X-Forwarded-Proto") or request.scheme or "http")
                .split(",")[0]
                .strip()
                .lower()
            )
            fwd_host = (
                (request.headers.get("X-Forwarded-Host") or request.host or "")
                .split(",")[0]
                .strip()
                .lower()
            )
            if fwd_proto and fwd_host:
                allowed_same.add(f"{fwd_proto}://{fwd_host}")
            pub_raw = self._public_url_info()["url"]
            if pub_raw:
                p = urllib.parse.urlsplit(pub_raw)
                if p.scheme and p.netloc:
                    allowed_same.add(f"{p.scheme}://{p.netloc}".lower())
            if origin.rstrip("/").lower() in allowed_same:
                return True, headers

        return False, headers

    def _forbidden_origin_response(self) -> web.Response:
        return web.json_response(
            {
                "error": "forbidden_origin",
                "error_description": "Origin is not permitted for MCP/OAuth endpoints.",
            },
            status=403,
            headers=self._base_security_headers(),
        )

    def _disabled_response(self, headers: dict[str, str]) -> web.Response:
        return web.json_response(
            {
                "error": "mcp_disabled",
                "error_description": "Gemini MCP Bridge is currently disabled.",
            },
            status=503,
            headers=headers,
        )

    def _is_enabled(self) -> bool:
        with self._lock:
            return bool(self._config.get("enabled", True))

    async def _handle_cors_preflight(self, request: web.Request) -> web.Response:
        ok, headers = self._check_origin_and_headers(request)
        if not ok:
            return self._forbidden_origin_response()
        origin = (request.headers.get("Origin") or "").strip()
        if origin:
            headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
            headers["Access-Control-Allow-Headers"] = (
                "Authorization, Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version"
            )
            headers["Access-Control-Max-Age"] = "600"
        return web.Response(status=204, headers=headers)

    # ------------------------------------------------------------------
    # OAuth 2.1 Discovery + DCR + Authorize + Token Endpoints
    # ------------------------------------------------------------------

    async def _handle_protected_resource(self, request: web.Request) -> web.Response:
        ok, headers = self._check_origin_and_headers(request)
        if not ok:
            self._log_oauth_debug(request, "protected_resource", 403, {"error": "forbidden_origin"})
            return self._forbidden_origin_response()
        if not self._is_enabled():
            return self._disabled_response(headers)

        base = self._effective_base_url(request)
        payload = {
            "resource": f"{base}/mcp",
            "authorization_servers": [base],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["mcp:tools"],
        }
        self._log_oauth_debug(request, "protected_resource", 200)
        return web.json_response(payload, headers=headers)

    async def _handle_authorization_server(self, request: web.Request) -> web.Response:
        ok, headers = self._check_origin_and_headers(request)
        if not ok:
            self._log_oauth_debug(request, "authorization_server", 403, {"error": "forbidden_origin"})
            return self._forbidden_origin_response()
        if not self._is_enabled():
            return self._disabled_response(headers)

        base = self._effective_base_url(request)
        payload = {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "registration_endpoint": f"{base}/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": [
                "none",
                "client_secret_post",
                "client_secret_basic",
            ],
            "scopes_supported": ["mcp:tools"],
        }
        self._log_oauth_debug(request, "authorization_server", 200)
        return web.json_response(payload, headers=headers)

    async def _handle_register(self, request: web.Request) -> web.Response:
        ok, headers = self._check_origin_and_headers(request)
        if not ok:
            self._log_oauth_debug(request, "register", 403, {"error": "forbidden_origin"})
            return self._forbidden_origin_response()
        if not self._is_enabled():
            return self._disabled_response(headers)

        try:
            body = await request.json()
        except Exception:
            self._log_oauth_debug(request, "register", 400, {"error": "invalid_json"})
            return web.json_response(
                {"error": "invalid_client_metadata", "error_description": "Invalid JSON body."},
                status=400,
                headers=headers,
            )
        if not isinstance(body, dict):
            self._log_oauth_debug(request, "register", 400, {"error": "non_object_body"})
            return web.json_response(
                {"error": "invalid_client_metadata", "error_description": "Body must be a JSON object."},
                status=400,
                headers=headers,
            )

        raw_redirects = body.get("redirect_uris")
        if not isinstance(raw_redirects, list) or not raw_redirects or len(raw_redirects) > 32:
            self._log_oauth_debug(request, "register", 400, {"error": "invalid_redirect_uris_list", "raw_count": len(raw_redirects) if isinstance(raw_redirects, list) else -1})
            return web.json_response(
                {
                    "error": "invalid_redirect_uri",
                    "error_description": "redirect_uris must be a non-empty list of allowed URIs.",
                },
                status=400,
                headers=headers,
            )

        redirect_uris: list[str] = []
        disallowed_uris: list[str] = []
        for u in raw_redirects:
            us = str(u or "").strip()
            if not _is_allowed_redirect_uri(us):
                disallowed_uris.append(us[:180])
                continue
            if us not in redirect_uris:
                redirect_uris.append(us)
        if disallowed_uris:
            self._log_oauth_debug(request, "register", 400, {"error": "disallowed_redirect_uri", "disallowed": disallowed_uris[:6], "allowed_count": len(redirect_uris)})
            return web.json_response(
                {
                    "error": "invalid_redirect_uri",
                    "error_description": f"Disallowed redirect_uri: {disallowed_uris[0]}",
                },
                status=400,
                headers=headers,
            )

        client_name = str(body.get("client_name") or "MCP Client").strip()[:128] or "MCP Client"
        raw_auth_method = body.get("token_endpoint_auth_method")
        auth_method_omitted = raw_auth_method is None or not str(raw_auth_method).strip()
        if auth_method_omitted:
            # Per RFC 7591 Section 2, issue a client_secret when omitted, but allow PKCE public exchange if omitted at /oauth/token
            auth_method = "client_secret_basic"
        else:
            auth_method = str(raw_auth_method).strip()
            if auth_method not in ("none", "client_secret_post", "client_secret_basic"):
                auth_method = "client_secret_basic"

        grant_types = body.get("grant_types")
        if not isinstance(grant_types, list) or not grant_types:
            grant_types = ["authorization_code", "refresh_token"]
        else:
            grant_types = [str(g) for g in grant_types if str(g) in ("authorization_code", "refresh_token")]
            if "authorization_code" not in grant_types:
                grant_types.insert(0, "authorization_code")

        response_types = body.get("response_types")
        if not isinstance(response_types, list) or "code" not in response_types:
            response_types = ["code"]
        else:
            response_types = ["code"]

        now_int = int(time.time())
        client_id = f"mcp_{secrets.token_urlsafe(16)}"
        client_secret = secrets.token_urlsafe(32) if auth_method != "none" else ""

        stored_record = {
            "client_id": client_id,
            "client_id_issued_at": now_int,
            "client_name": client_name,
            "redirect_uris": redirect_uris,
            "grant_types": grant_types,
            "response_types": response_types,
            "token_endpoint_auth_method": auth_method,
            "client_secret_hash": _sha256_text(client_secret) if client_secret else "",
            "client_secret_optional": bool(auth_method_omitted),
        }

        with self._lock:
            if len(self._clients) >= _MAX_REGISTERED_CLIENTS:
                # Evict oldest registered client
                oldest_id = min(
                    self._clients.keys(),
                    key=lambda cid: int(self._clients[cid].get("client_id_issued_at", 0)),
                )
                self._clients.pop(oldest_id, None)
            self._clients[client_id] = stored_record
            self._save_clients_locked()

        resp_body: dict[str, Any] = {
            "client_id": client_id,
            "client_id_issued_at": now_int,
            "client_name": client_name,
            "redirect_uris": redirect_uris,
            "grant_types": grant_types,
            "response_types": response_types,
            "token_endpoint_auth_method": auth_method,
        }
        if client_secret:
            resp_body["client_secret"] = client_secret
            resp_body["client_secret_expires_at"] = 0

        self._log_oauth_debug(request, "register", 201, {"client_id": client_id, "auth_method": auth_method, "redirect_count": len(redirect_uris)})
        return web.json_response(resp_body, status=201, headers=headers)

    def _lookup_client_locked(self, client_id: str) -> dict[str, Any] | None:
        client = self._clients.get(client_id)
        if client is not None:
            return client
        static_cid = str(self._config.get("oauth_client_id") or "")
        static_sec = str(self._config.get("oauth_client_secret") or "")
        if static_cid and hmac.compare_digest(client_id, static_cid):
            return {
                "client_id": static_cid,
                "client_name": "Gemini Custom Connector (Static)",
                "redirect_uris": [],
                "allow_any_allowed_redirect": True,
                "token_endpoint_auth_method": "client_secret_post",
                "client_secret_hash": _sha256_text(static_sec) if static_sec else "",
            }
        return None

    def _validate_authorize_params(self, params: dict[str, str]) -> tuple[dict[str, Any] | None, str]:
        response_type = params.get("response_type", "").strip()
        if response_type != "code":
            return None, "Unsupported or missing response_type (must be 'code')."

        client_id = params.get("client_id", "").strip()
        if not client_id:
            return None, "Missing client_id."

        with self._lock:
            client = self._lookup_client_locked(client_id)

        if client is None:
            return None, "Unknown or unregistered client_id."

        redirect_uri = params.get("redirect_uri", "").strip()
        if not redirect_uri:
            return None, "Missing redirect_uri."
        if not _is_allowed_redirect_uri(redirect_uri):
            return None, "redirect_uri is not on the allowed domain whitelist."
        if not client.get("allow_any_allowed_redirect"):
            if redirect_uri not in (client.get("redirect_uris") or []):
                return None, "redirect_uri does not match registered client redirect_uris."

        is_confidential = bool(client.get("client_secret_hash"))
        code_challenge = params.get("code_challenge", "").strip()
        code_challenge_method = params.get("code_challenge_method", "").strip()
        if code_challenge or code_challenge_method:
            if code_challenge_method != "S256":
                return None, "PKCE code_challenge_method must be 'S256'."
            if not _PKCE_CHALLENGE_RE.match(code_challenge):
                return None, "Invalid or missing PKCE code_challenge."
        elif not is_confidential:
            return None, "PKCE code_challenge_method must be 'S256'."

        state = params.get("state", "")
        scope = (params.get("scope", "") or "mcp:tools").strip()[:128] or "mcp:tools"
        resource = params.get("resource", "").strip()[:512]

        return {
            "client": client,
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256" if code_challenge else "",
            "state": state,
            "scope": scope,
            "resource": resource,
        }, ""

    def _render_authorize_html(
        self,
        auth_ctx: dict[str, Any],
        *,
        error_msg: str = "",
    ) -> str:
        with self._lock:
            app_name = str(self._config.get("app_name") or "AntigravityLocal")
            tier = str(self._config.get("permission_tier") or "handoff")

        client_name = str(auth_ctx["client"].get("client_name") or auth_ctx["client_id"])
        redirect_host = urllib.parse.urlsplit(auth_ctx["redirect_uri"]).netloc
        tier_labels = {
            "readonly": "只读策划 (Read-Only)",
            "handoff": "交接模式 (Read + GEMINI_TASK.md)",
            "patch": "受控小改 (Read + Handoff + safe_patch)",
            "full_agent": "完全 Agent (读写 + 游戏目录 + 本地命令)",
        }
        tier_desc = tier_labels.get(tier, tier)

        def _h(v: str) -> str:
            return html.escape(v, quote=True)

        err_block = (
            f'<div class="err">{_h(error_msg)}</div>' if error_msg else ""
        )

        return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_h(app_name)} · MCP OAuth 授权 / Authorize</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    margin: 0; padding: 24px; min-height: 100vh; box-sizing: border-box;
    display: flex; align-items: center; justify-content: center;
    background: #0f172a; color: #e2e8f0;
  }}
  .card {{
    width: 100%; max-width: 420px; background: #1e293b; border-radius: 16px;
    padding: 28px; box-shadow: 0 18px 48px rgba(0,0,0,0.4); border: 1px solid #334155;
  }}
  h1 {{ margin: 0 0 6px; font-size: 20px; color: #f8fafc; }}
  .sub {{ margin: 0 0 18px; font-size: 13px; color: #94a3b8; }}
  .meta {{
    background: #0f172a; border: 1px solid #334155; border-radius: 10px;
    padding: 12px 14px; font-size: 13px; margin-bottom: 18px; line-height: 1.65;
  }}
  .meta strong {{ color: #cbd5e1; }}
  label {{ display: block; font-size: 13px; font-weight: 600; margin-bottom: 8px; color: #e2e8f0; }}
  input[type=password] {{
    width: 100%; box-sizing: border-box; padding: 11px 12px; border-radius: 10px;
    border: 1px solid #475569; background: #0f172a; color: #f8fafc; font-size: 15px;
  }}
  .err {{
    background: rgba(239,68,68,0.16); border: 1px solid #ef4444; color: #fecaca;
    border-radius: 10px; padding: 10px 12px; font-size: 13px; margin-bottom: 14px;
  }}
  .actions {{ display: flex; gap: 10px; margin-top: 18px; }}
  button {{
    flex: 1; padding: 11px 14px; border-radius: 10px; border: none; cursor: pointer;
    font-size: 14px; font-weight: 600;
  }}
  .btn-ok {{ background: #3b82f6; color: #fff; }}
  .btn-no {{ background: #334155; color: #e2e8f0; }}
</style>
</head>
<body>
  <div class="card">
    <h1>{_h(app_name)} · MCP 授权</h1>
    <p class="sub">Authorize remote MCP access / 授权连接本机工作区</p>
    <div class="meta">
      <div><strong>客户端 / Client:</strong> {_h(client_name)}</div>
      <div><strong>回调域 / Redirect:</strong> {_h(redirect_host)}</div>
      <div><strong>权限档位 / Tier:</strong> {_h(tier_desc)}</div>
    </div>
    {err_block}
    <form method="post" action="/oauth/authorize" autocomplete="off">
      <input type="hidden" name="response_type" value="code">
      <input type="hidden" name="client_id" value="{_h(auth_ctx['client_id'])}">
      <input type="hidden" name="redirect_uri" value="{_h(auth_ctx['redirect_uri'])}">
      <input type="hidden" name="code_challenge" value="{_h(auth_ctx['code_challenge'])}">
      <input type="hidden" name="code_challenge_method" value="{_h(auth_ctx['code_challenge_method'])}">
      <input type="hidden" name="state" value="{_h(auth_ctx['state'])}">
      <input type="hidden" name="scope" value="{_h(auth_ctx['scope'])}">
      <input type="hidden" name="resource" value="{_h(auth_ctx['resource'])}">
      <label for="pw">OAuth 授权口令 / Authorization Password</label>
      <input id="pw" name="password" type="password" required autofocus placeholder="请输入 Antigravity 面板中的授权口令">
      <div class="actions">
        <button class="btn-no" type="submit" name="action" value="deny" formnovalidate>拒绝 / Deny</button>
        <button class="btn-ok" type="submit" name="action" value="approve">授权连接 / Authorize</button>
      </div>
    </form>
  </div>
</body>
</html>"""

    def _html_security_headers(self, redirect_uri: str = "") -> dict[str, str]:
        h = self._base_security_headers()
        h["Referrer-Policy"] = "same-origin"
        h["X-Frame-Options"] = "DENY"
        form_action_parts = ["'self'"]
        if redirect_uri and _is_allowed_redirect_uri(redirect_uri):
            parsed = urllib.parse.urlsplit(redirect_uri)
            if parsed.scheme and parsed.netloc:
                redirect_origin = f"{parsed.scheme}://{parsed.netloc}"
                if not any(ch in redirect_origin for ch in (" ", "\t", "\r", "\n", ";", "'", '"')):
                    form_action_parts.append(redirect_origin)
                # Chromium/Edge enforces form-action across ALL 302 redirect hops
                # (e.g. oauth-redirect.googleusercontent.com -> gemini.google.com / accounts.google.com).
                if parsed.scheme.lower() == "https":
                    form_action_parts.extend([
                        "https://*.google.com",
                        "https://*.googleusercontent.com",
                        "https://*.googleapis.com",
                        "https://*.google.dev",
                    ])
        form_action = " ".join(form_action_parts)
        h["Content-Security-Policy"] = (
            f"default-src 'none'; style-src 'unsafe-inline'; form-action {form_action}; frame-ancestors 'none'"
        )
        return h

    async def _handle_authorize_get(self, request: web.Request) -> web.Response:
        if not self._is_enabled():
            return self._disabled_response(self._base_security_headers())

        params = {k: v for k, v in request.rel_url.query.items()}
        auth_ctx, err = self._validate_authorize_params(params)
        if auth_ctx is None:
            self._log_oauth_debug(request, "authorize_post", 400, {"error": err})
            return web.json_response(
                {"error": "invalid_request", "error_description": err},
                status=400,
                headers=self._base_security_headers(),
            )
        return web.Response(
            text=self._render_authorize_html(auth_ctx),
            content_type="text/html",
            charset="utf-8",
            headers=self._html_security_headers(auth_ctx["redirect_uri"]),
        )

    def _check_auth_rate_limit(self, remote_ip: str) -> bool:
        now = time.time()
        with self._lock:
            hist = [t for t in self._auth_failures.get(remote_ip, []) if now - t < _AUTH_FAIL_WINDOW_SEC]
            self._auth_failures[remote_ip] = hist
            return len(hist) < _AUTH_FAIL_MAX

    def _record_auth_failure(self, remote_ip: str) -> None:
        now = time.time()
        with self._lock:
            hist = [t for t in self._auth_failures.get(remote_ip, []) if now - t < _AUTH_FAIL_WINDOW_SEC]
            hist.append(now)
            self._auth_failures[remote_ip] = hist

    def _build_redirect_url(self, redirect_uri: str, extra_params: dict[str, str]) -> str:
        parsed = urllib.parse.urlsplit(redirect_uri)
        existing = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        for k, v in extra_params.items():
            if v is not None:
                existing.append((k, v))
        new_query = urllib.parse.urlencode(existing)
        return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, ""))

    async def _handle_authorize_post(self, request: web.Request) -> web.Response:
        ok, _ = self._check_origin_and_headers(request, allow_same_origin=True)
        if not ok:
            return self._forbidden_origin_response()
        if not self._is_enabled():
            return self._disabled_response(self._base_security_headers())

        ctype = (request.content_type or "").lower()
        params: dict[str, str] = {}
        if ctype == "application/json":
            try:
                body = await request.json()
                if isinstance(body, dict):
                    params = {str(k): str(v) for k, v in body.items() if v is not None}
            except Exception:
                return web.json_response(
                    {"error": "invalid_request", "error_description": "Invalid JSON body."},
                    status=400,
                    headers=self._base_security_headers(),
                )
        else:
            form = await request.post()
            params = {str(k): str(v) for k, v in form.items()}

        # Fall back to query string parameters if omitted in form body
        for k, v in request.rel_url.query.items():
            params.setdefault(k, v)

        auth_ctx, err = self._validate_authorize_params(params)
        if auth_ctx is None:
            self._log_oauth_debug(request, "authorize_post", 400, {"error": err})
            return web.json_response(
                {"error": "invalid_request", "error_description": err},
                status=400,
                headers=self._base_security_headers(),
            )

        action = params.get("action", "approve").strip().lower()
        if action == "deny":
            q = {"error": "access_denied", "error_description": "User denied authorization."}
            if auth_ctx["state"]:
                q["state"] = auth_ctx["state"]
            loc = self._build_redirect_url(auth_ctx["redirect_uri"], q)
            return web.Response(status=302, headers={**self._base_security_headers(), "Location": loc})

        remote_ip = request.remote or "unknown"
        if not self._check_auth_rate_limit(remote_ip):
            return web.Response(
                text=self._render_authorize_html(
                    auth_ctx,
                    error_msg="尝试次数过多，请 5 分钟后重试 / Too many failed attempts.",
                ),
                status=429,
                content_type="text/html",
                charset="utf-8",
                headers=self._html_security_headers(auth_ctx["redirect_uri"]),
            )

        provided_pw = params.get("password") or params.get("oauth_password") or ""
        with self._lock:
            expected_pw = str(self._config.get("oauth_password") or "")

        if not expected_pw or not hmac.compare_digest(
            provided_pw.encode("utf-8"),
            expected_pw.encode("utf-8"),
        ):
            self._record_auth_failure(remote_ip)
            return web.Response(
                text=self._render_authorize_html(
                    auth_ctx,
                    error_msg="授权口令错误 / Invalid authorization password.",
                ),
                status=401,
                content_type="text/html",
                charset="utf-8",
                headers=self._html_security_headers(auth_ctx["redirect_uri"]),
            )

        code = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self._prune_expired_auth_codes_locked()
            if len(self._auth_codes) >= _MAX_AUTH_CODES:
                oldest = min(self._auth_codes.keys(), key=lambda k: self._auth_codes[k]["created_at"])
                self._auth_codes.pop(oldest, None)
            self._auth_codes[code] = {
                "client_id": auth_ctx["client_id"],
                "redirect_uri": auth_ctx["redirect_uri"],
                "code_challenge": auth_ctx["code_challenge"],
                "code_challenge_method": "S256",
                "scope": auth_ctx["scope"],
                "resource": auth_ctx["resource"],
                "created_at": now,
                "expires_at": now + _AUTH_CODE_TTL_SEC,
            }

        q_ok: dict[str, str] = {"code": code}
        if auth_ctx["state"]:
            q_ok["state"] = auth_ctx["state"]
        loc = self._build_redirect_url(auth_ctx["redirect_uri"], q_ok)
        self._log_oauth_debug(request, "authorize_post", 302, {"client_id": auth_ctx["client_id"], "has_pkce": bool(auth_ctx["code_challenge"])})
        return web.Response(status=302, headers={**self._base_security_headers(), "Location": loc})

    def _extract_client_credentials(
        self,
        request: web.Request,
        params: dict[str, str],
    ) -> tuple[str, str]:
        auth_header = (request.headers.get("Authorization") or "").strip()
        if auth_header.lower().startswith("basic "):
            b64 = auth_header[6:].strip()
            try:
                decoded = base64.b64decode(b64).decode("utf-8")
                cid, csec = decoded.split(":", 1)
                return urllib.parse.unquote_plus(cid), urllib.parse.unquote_plus(csec)
            except Exception:
                return "", ""
        return params.get("client_id", "").strip(), params.get("client_secret", "").strip()

    def _verify_client_secret(self, client_id: str, client_secret: str) -> bool:
        with self._lock:
            client = self._lookup_client_locked(client_id)
        if not client:
            return False
        stored_hash = str(client.get("client_secret_hash") or "")
        if not stored_hash:
            return True
        if not client_secret:
            return bool(client.get("client_secret_optional"))
        return hmac.compare_digest(_sha256_text(client_secret), stored_hash)

    async def _handle_token(self, request: web.Request) -> web.Response:
        ok, headers = self._check_origin_and_headers(request)
        if not ok:
            return self._forbidden_origin_response()
        if not self._is_enabled():
            return self._disabled_response(headers)
        headers["Pragma"] = "no-cache"

        ctype = (request.content_type or "").lower()
        params: dict[str, str] = {}
        if ctype == "application/json":
            try:
                body = await request.json()
                if isinstance(body, dict):
                    params = {str(k): str(v) for k, v in body.items() if v is not None}
            except Exception:
                return web.json_response(
                    {"error": "invalid_request", "error_description": "Invalid JSON body."},
                    status=400,
                    headers=headers,
                )
        else:
            form = await request.post()
            params = {str(k): str(v) for k, v in form.items()}

        grant_type = params.get("grant_type", "").strip()
        client_id, client_secret = self._extract_client_credentials(request, params)

        if grant_type == "authorization_code":
            code = params.get("code", "").strip()
            redirect_uri = params.get("redirect_uri", "").strip()
            code_verifier = params.get("code_verifier", "").strip()

            if not code or not redirect_uri or not client_id:
                self._log_oauth_debug(request, "token", 400, {"error": "missing_params"})
                return web.json_response(
                    {
                        "error": "invalid_request",
                        "error_description": "code, redirect_uri, and client_id are required.",
                    },
                    status=400,
                    headers=headers,
                )

            if not self._verify_client_secret(client_id, client_secret):
                self._log_oauth_debug(request, "token", 401, {"error": "invalid_client"})
                return web.json_response(
                    {"error": "invalid_client", "error_description": "Client authentication failed."},
                    status=401,
                    headers=headers,
                )

            with self._lock:
                self._prune_expired_auth_codes_locked()
                # Atomic pop enforces single-use auth code
                rec = self._auth_codes.pop(code, None)

            if rec is None:
                self._log_oauth_debug(request, "token", 400, {"error": "invalid_code"})
                return web.json_response(
                    {"error": "invalid_grant", "error_description": "Authorization code is invalid, used, or expired."},
                    status=400,
                    headers=headers,
                )

            if rec["client_id"] != client_id or rec["redirect_uri"] != redirect_uri:
                self._log_oauth_debug(request, "token", 400, {"error": "client_or_redirect_mismatch"})
                return web.json_response(
                    {"error": "invalid_grant", "error_description": "client_id or redirect_uri mismatch."},
                    status=400,
                    headers=headers,
                )

            expected_challenge_stored = str(rec.get("code_challenge") or "")
            if expected_challenge_stored:
                if not code_verifier or not _PKCE_VERIFIER_RE.match(code_verifier):
                    self._log_oauth_debug(request, "token", 400, {"error": "invalid_pkce_verifier"})
                    return web.json_response(
                        {"error": "invalid_grant", "error_description": "Invalid PKCE code_verifier format."},
                        status=400,
                        headers=headers,
                    )
                expected_challenge = _compute_s256_challenge(code_verifier)
                if not hmac.compare_digest(expected_challenge, expected_challenge_stored):
                    self._log_oauth_debug(request, "token", 400, {"error": "pkce_mismatch"})
                    return web.json_response(
                        {"error": "invalid_grant", "error_description": "PKCE S256 verification failed."},
                        status=400,
                        headers=headers,
                    )

            access_token = secrets.token_urlsafe(32)
            refresh_token = secrets.token_urlsafe(32)
            now = time.time()
            token_record = {
                "id": secrets.token_hex(8),
                "client_id": client_id,
                "scope": rec.get("scope") or "mcp:tools",
                "access_hash": _sha256_text(access_token),
                "refresh_hash": _sha256_text(refresh_token),
                "issued_at": now,
                "access_expires_at": now + _ACCESS_TOKEN_TTL_SEC,
                "refresh_expires_at": now + _REFRESH_TOKEN_TTL_SEC,
            }

            with self._lock:
                self._prune_expired_tokens_locked(save=False)
                self._tokens.append(token_record)
                self._save_tokens_locked()

            self._log_oauth_debug(request, "token_issued", 200, {"client_id": client_id})
            return web.json_response(
                {
                    "access_token": access_token,
                    "token_type": "Bearer",
                    "expires_in": _ACCESS_TOKEN_TTL_SEC,
                    "refresh_token": refresh_token,
                    "scope": token_record["scope"],
                },
                status=200,
                headers=headers,
            )

        if grant_type == "refresh_token":
            refresh_tok = params.get("refresh_token", "").strip()
            if not refresh_tok:
                return web.json_response(
                    {"error": "invalid_request", "error_description": "refresh_token is required."},
                    status=400,
                    headers=headers,
                )

            req_hash = _sha256_text(refresh_tok)
            now = time.time()

            with self._lock:
                self._prune_expired_tokens_locked(save=False)
                matched_idx = -1
                for idx, rec in enumerate(self._tokens):
                    stored_rhash = str(rec.get("refresh_hash") or "")
                    if stored_rhash and hmac.compare_digest(req_hash, stored_rhash):
                        matched_idx = idx
                        break

                if matched_idx < 0:
                    return web.json_response(
                        {"error": "invalid_grant", "error_description": "Invalid or expired refresh_token."},
                        status=400,
                        headers=headers,
                    )

                rec = self._tokens[matched_idx]
                rec_cid = str(rec.get("client_id") or "")
                if client_id and client_id != rec_cid:
                    return web.json_response(
                        {"error": "invalid_grant", "error_description": "client_id does not match refresh_token."},
                        status=400,
                        headers=headers,
                    )
                if not self._verify_client_secret(rec_cid, client_secret):
                    return web.json_response(
                        {"error": "invalid_client", "error_description": "Client authentication failed."},
                        status=401,
                        headers=headers,
                    )

                new_access = secrets.token_urlsafe(32)
                new_refresh = secrets.token_urlsafe(32)
                rec["access_hash"] = _sha256_text(new_access)
                rec["refresh_hash"] = _sha256_text(new_refresh)
                rec["issued_at"] = now
                rec["access_expires_at"] = now + _ACCESS_TOKEN_TTL_SEC
                rec["refresh_expires_at"] = now + _REFRESH_TOKEN_TTL_SEC
                scope = str(rec.get("scope") or "mcp:tools")
                self._save_tokens_locked()

            return web.json_response(
                {
                    "access_token": new_access,
                    "token_type": "Bearer",
                    "expires_in": _ACCESS_TOKEN_TTL_SEC,
                    "refresh_token": new_refresh,
                    "scope": scope,
                },
                status=200,
                headers=headers,
            )

        return web.json_response(
            {"error": "unsupported_grant_type", "error_description": f"Unsupported grant_type: {grant_type}"},
            status=400,
            headers=headers,
        )

    # ------------------------------------------------------------------
    # MCP Authentication Helpers
    # ------------------------------------------------------------------

    def _authenticate_oauth(self, request: web.Request) -> bool:
        auth = (request.headers.get("Authorization") or "").strip()
        if not auth.lower().startswith("bearer "):
            return False
        token = auth[7:].strip()
        if not token:
            return False
        req_hash = _sha256_text(token)
        now = time.time()
        with self._lock:
            for rec in self._tokens:
                if float(rec.get("access_expires_at", 0)) <= now:
                    continue
                stored = str(rec.get("access_hash") or "")
                if stored and hmac.compare_digest(req_hash, stored):
                    return True
        return False

    def _oauth_unauthorized_response(self, request: web.Request, headers: dict[str, str]) -> web.Response:
        base = self._effective_base_url(request)
        resp_headers = dict(headers)
        resp_headers["WWW-Authenticate"] = (
            f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource"'
        )
        self._log_oauth_debug(request, "mcp_unauth", 401)
        return web.json_response(
            {"error": "unauthorized", "error_description": "Valid OAuth 2.1 Bearer token required."},
            status=401,
            headers=resp_headers,
        )

    def _authenticate_path_secret(self, request: web.Request) -> tuple[bool, int, str]:
        with self._lock:
            allowed = bool(self._config.get("allow_path_secret", True))
            expected = str(self._config.get("path_secret") or "")
        if not allowed:
            return False, 403, "Path-secret MCP access is disabled."
        provided = str(request.match_info.get("secret") or "")
        if not expected or not provided:
            return False, 401, "Invalid path secret."
        if not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
            return False, 401, "Invalid path secret."
        return True, 200, ""

    # ------------------------------------------------------------------
    # Streamable HTTP MCP Endpoints
    # ------------------------------------------------------------------

    async def _handle_mcp_get_oauth(self, request: web.Request) -> web.Response:
        ok, headers = self._check_origin_and_headers(request)
        if not ok:
            return self._forbidden_origin_response()
        if not self._is_enabled():
            return self._disabled_response(headers)
        if not self._authenticate_oauth(request):
            return self._oauth_unauthorized_response(request, headers)
        headers["Allow"] = "POST, DELETE, OPTIONS"
        return web.json_response(
            {"error": "method_not_allowed", "error_description": "SSE stream not offered; use POST /mcp."},
            status=405,
            headers=headers,
        )

    async def _handle_mcp_get_secret(self, request: web.Request) -> web.Response:
        ok, headers = self._check_origin_and_headers(request)
        if not ok:
            return self._forbidden_origin_response()
        if not self._is_enabled():
            return self._disabled_response(headers)
        authed, status, msg = self._authenticate_path_secret(request)
        if not authed:
            return web.json_response({"error": "unauthorized", "error_description": msg}, status=status, headers=headers)
        headers["Allow"] = "POST, DELETE, OPTIONS"
        return web.json_response(
            {"error": "method_not_allowed", "error_description": "SSE stream not offered; use POST."},
            status=405,
            headers=headers,
        )

    async def _handle_mcp_delete_oauth(self, request: web.Request) -> web.Response:
        ok, headers = self._check_origin_and_headers(request)
        if not ok:
            return self._forbidden_origin_response()
        if not self._is_enabled():
            return self._disabled_response(headers)
        if not self._authenticate_oauth(request):
            return self._oauth_unauthorized_response(request, headers)
        return self._terminate_session(request, headers)

    async def _handle_mcp_delete_secret(self, request: web.Request) -> web.Response:
        ok, headers = self._check_origin_and_headers(request)
        if not ok:
            return self._forbidden_origin_response()
        if not self._is_enabled():
            return self._disabled_response(headers)
        authed, status, msg = self._authenticate_path_secret(request)
        if not authed:
            return web.json_response({"error": "unauthorized", "error_description": msg}, status=status, headers=headers)
        return self._terminate_session(request, headers)

    def _terminate_session(self, request: web.Request, headers: dict[str, str]) -> web.Response:
        sid = (request.headers.get("Mcp-Session-Id") or "").strip()
        if sid:
            with self._lock:
                self._sessions.pop(sid, None)
        return web.Response(status=204, headers=headers)

    async def _handle_mcp_oauth(self, request: web.Request) -> web.Response:
        ok, headers = self._check_origin_and_headers(request)
        if not ok:
            return self._forbidden_origin_response()
        if not self._is_enabled():
            return self._disabled_response(headers)
        if not self._authenticate_oauth(request):
            return self._oauth_unauthorized_response(request, headers)
        return await self._process_mcp_post(request, headers, auth_mode="oauth")

    async def _handle_mcp_secret(self, request: web.Request) -> web.Response:
        ok, headers = self._check_origin_and_headers(request)
        if not ok:
            return self._forbidden_origin_response()
        if not self._is_enabled():
            return self._disabled_response(headers)
        authed, status, msg = self._authenticate_path_secret(request)
        if not authed:
            return web.json_response({"error": "unauthorized", "error_description": msg}, status=status, headers=headers)
        return await self._process_mcp_post(request, headers, auth_mode="path_secret")

    async def _process_mcp_post(
        self,
        request: web.Request,
        headers: dict[str, str],
        *,
        auth_mode: str,
    ) -> web.Response:
        raw_bytes = await request.read()
        if len(raw_bytes) > _MAX_BODY_BYTES:
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Request body exceeds 4 MiB limit."},
                },
                status=413,
                headers=headers,
            )

        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error: invalid JSON."},
                },
                status=400,
                headers=headers,
            )

        incoming_sid = (request.headers.get("Mcp-Session-Id") or "").strip()
        incoming_ver = (request.headers.get("MCP-Protocol-Version") or "").strip()
        resp_headers = dict(headers)
        if incoming_sid:
            resp_headers["Mcp-Session-Id"] = incoming_sid
        if incoming_ver in SUPPORTED_MCP_VERSIONS:
            resp_headers["MCP-Protocol-Version"] = incoming_ver

        if isinstance(payload, list):
            if not payload:
                return web.json_response(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "Invalid Request: empty batch."},
                    },
                    status=400,
                    headers=resp_headers,
                )
            responses: list[dict[str, Any]] = []
            for item in payload:
                res, extra_h = await self._dispatch_jsonrpc(item, auth_mode=auth_mode)
                resp_headers.update(extra_h)
                if res is not None:
                    responses.append(res)
            if not responses:
                return web.Response(status=202, headers=resp_headers)
            return web.json_response(responses, status=200, headers=resp_headers)

        if not isinstance(payload, dict):
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request."},
                },
                status=400,
                headers=resp_headers,
            )

        res, extra_h = await self._dispatch_jsonrpc(payload, auth_mode=auth_mode)
        resp_headers.update(extra_h)
        if res is None:
            return web.Response(status=202, headers=resp_headers)
        return web.json_response(res, status=200, headers=resp_headers)

    async def _dispatch_jsonrpc(
        self,
        msg: Any,
        *,
        auth_mode: str,
    ) -> tuple[dict[str, Any] | None, dict[str, str]]:
        extra_headers: dict[str, str] = {}
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return (
                {
                    "jsonrpc": "2.0",
                    "id": msg.get("id") if isinstance(msg, dict) else None,
                    "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request."},
                },
                extra_headers,
            )

        method = msg.get("method")
        if not isinstance(method, str) or not method:
            return (
                {
                    "jsonrpc": "2.0",
                    "id": msg.get("id"),
                    "error": {"code": -32600, "message": "Missing method."},
                },
                extra_headers,
            )

        has_id = "id" in msg and msg["id"] is not None
        req_id = msg.get("id")
        params = msg.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            if not has_id:
                return None, extra_headers
            return (
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Invalid params: expected object."},
                },
                extra_headers,
            )

        # Notifications (no id, or notifications/*) -> 202 Accepted
        if method == "notifications/initialized" or (method.startswith("notifications/") and not has_id):
            return None, extra_headers
        if not has_id and method != "initialize":
            return None, extra_headers

        if method == "initialize":
            req_ver = str(params.get("protocolVersion") or "").strip()
            negotiated = req_ver if req_ver in SUPPORTED_MCP_VERSIONS else "2025-03-26"
            sid = secrets.token_urlsafe(24)
            with self._lock:
                app_name = str(self._config.get("app_name") or "AntigravityLocal")
                tier = str(self._config.get("permission_tier") or "handoff")
                if len(self._sessions) >= _MAX_SESSIONS:
                    oldest = min(self._sessions.keys(), key=lambda k: self._sessions[k]["created_at"])
                    self._sessions.pop(oldest, None)
                self._sessions[sid] = {
                    "created_at": time.time(),
                    "protocol_version": negotiated,
                    "client_info": params.get("clientInfo") or {},
                }
            extra_headers["Mcp-Session-Id"] = sid
            extra_headers["MCP-Protocol-Version"] = negotiated
            return (
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": negotiated,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"listChanged": False},
                            "prompts": {"listChanged": False},
                        },
                        "serverInfo": {
                            "name": app_name,
                            "version": "1.0.0",
                        },
                        "instructions": (
                            f"Local workspace MCP bridge ({app_name}, tier={tier}). "
                            + (
                                "FULL AGENT MODE active: you can inspect system_info, read/write/move/copy/delete files across "
                                "workspace_root and mounted extra_roots, and execute local PowerShell/CMD builds via run_command "
                                "(use background=true + command_status for builds >45s). "
                                if tier == "full_agent"
                                else "Use batch_read before safe_patch so expected_sha256 CAS locks stay accurate. "
                            )
                            + "Use system_info to see mounted game/mod directories and installed toolchains. "
                            + "Always call create_checkpoint before risky multi-file edits or builds so restore_checkpoint can cleanly roll back."
                        ),
                    },
                },
                extra_headers,
            )

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}, extra_headers

        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}, extra_headers

        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}, extra_headers

        if method == "tools/list":
            with self._lock:
                tier = str(self._config.get("permission_tier") or "handoff")
            tools = []
            for spec in _TOOL_SPECS:
                if not _tier_allows(tier, spec["tier"]):
                    continue
                tools.append({
                    "name": spec["name"],
                    "description": spec["description"],
                    "inputSchema": spec["inputSchema"],
                    "annotations": {
                        "readOnlyHint": bool(spec["read_only"]),
                        "destructiveHint": bool(spec["destructive"]),
                        "idempotentHint": bool(spec["read_only"]),
                        "openWorldHint": False,
                    },
                })
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}, extra_headers

        if method == "tools/call":
            tool_name = str(params.get("name") or "").strip()
            arguments = params.get("arguments")
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                return (
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32602, "message": "Tool arguments must be an object."},
                    },
                    extra_headers,
                )

            spec = _TOOL_BY_NAME.get(tool_name)
            if spec is None:
                return (
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                    },
                    extra_headers,
                )

            with self._lock:
                tier = str(self._config.get("permission_tier") or "handoff")

            args_summary = self._summarize_args(tool_name, arguments)
            t0 = time.monotonic()

            if not _tier_allows(tier, spec["tier"]):
                err_msg = f"Tool '{tool_name}' is disabled in permission_tier '{tier}'."
                self._append_audit(
                    tool=tool_name,
                    args_summary=args_summary,
                    ok=False,
                    duration_ms=(time.monotonic() - t0) * 1000.0,
                    resp_bytes=len(err_msg.encode("utf-8")),
                    auth_mode=auth_mode,
                    files_touched=[],
                    error=err_msg,
                )
                return (
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32003, "message": err_msg},
                    },
                    extra_headers,
                )

            try:
                text_out, files_touched, is_err, err_str = await asyncio.to_thread(
                    self._execute_tool_sync,
                    tool_name,
                    arguments,
                )
            except Exception as exc:
                err_str = f"{type(exc).__name__}: {exc}"
                text_out = f"Error: {err_str}"
                files_touched = []
                is_err = True

            redacted_out = self._redact(text_out)
            duration_ms = (time.monotonic() - t0) * 1000.0
            self._append_audit(
                tool=tool_name,
                args_summary=args_summary,
                ok=not is_err,
                duration_ms=duration_ms,
                resp_bytes=len(redacted_out.encode("utf-8")),
                auth_mode=auth_mode,
                files_touched=files_touched,
                error=err_str if is_err else "",
            )

            return (
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": redacted_out}],
                        "isError": bool(is_err),
                    },
                },
                extra_headers,
            )

        return (
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            },
            extra_headers,
        )

    def _summarize_args(self, tool_name: str, arguments: dict[str, Any]) -> str:
        if tool_name == "write_task_note":
            content = str(arguments.get("content") or "")
            mode = str(arguments.get("mode") or "overwrite")
            return f"mode={mode}, len={len(content)}"
        if tool_name == "safe_patch":
            edits = arguments.get("edits")
            if isinstance(edits, list):
                paths = [str(e.get("path", "")) for e in edits if isinstance(e, dict)]
                return f"edits={len(edits)} ({', '.join(paths[:6])})"
        if tool_name == "batch_read":
            reqs = arguments.get("requests") or arguments.get("files") or []
            if isinstance(reqs, list):
                paths = [str(r.get("path", "")) for r in reqs if isinstance(r, dict)]
                return f"files={len(reqs)} ({', '.join(paths[:6])})"
        try:
            return json.dumps(arguments, ensure_ascii=False)[:240]
        except Exception:
            return str(arguments)[:240]

    # ------------------------------------------------------------------
    # Synchronous Sandboxed Tool Dispatcher (called via asyncio.to_thread)
    # ------------------------------------------------------------------

    def _execute_tool_sync(
        self,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> tuple[str, list[str], bool, str]:
        try:
            if tool_name == "workspace_snapshot":
                return self._tool_workspace_snapshot(arguments)
            if tool_name == "code_outline":
                return self._tool_code_outline(arguments)
            if tool_name == "code_search":
                return self._tool_code_search(arguments)
            if tool_name == "batch_read":
                return self._tool_batch_read(arguments)
            if tool_name == "git_diff":
                return self._tool_git_diff(arguments)
            if tool_name == "write_task_note":
                return self._tool_write_task_note(arguments)
            if tool_name == "safe_patch":
                return self._tool_safe_patch(arguments)
            if tool_name == "rollback_last":
                return self._tool_rollback_last(arguments)
            if tool_name == "system_info":
                return self._tool_system_info(arguments)
            if tool_name == "write_file":
                return self._tool_write_file(arguments)
            if tool_name == "file_ops":
                return self._tool_file_ops(arguments)
            if tool_name == "run_command":
                return self._tool_run_command(arguments)
            if tool_name == "command_status":
                return self._tool_command_status(arguments)
            if tool_name == "create_checkpoint":
                return self._tool_create_checkpoint(arguments)
            if tool_name == "restore_checkpoint":
                return self._tool_restore_checkpoint(arguments)
            return f"Error: Unknown tool '{tool_name}'", [], True, f"Unknown tool '{tool_name}'"
        except (PermissionError, FileNotFoundError, ValueError) as exc:
            return f"Error: {exc}", [], True, str(exc)

    # ---- Tool 1: workspace_snapshot ----------------------------------

    def _tool_workspace_snapshot(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        ws = self._active_workspace_root()
        sub = str(args.get("path") or ".").strip() or "."
        base_dir = self._resolve_in_workspace(sub, workspace_root=ws, allow_root=True)
        if not base_dir.is_dir():
            raise ValueError(f"Not a directory: {sub}")

        max_depth = max(1, min(int(args.get("max_depth", 4)), 8))
        max_entries = max(1, min(int(args.get("max_entries", 250)), 1000))
        include_git = bool(args.get("include_git", True))

        tree_lines: list[str] = []
        count = 0
        truncated = False

        def _walk(cur: pathlib.Path, depth: int, prefix: str) -> None:
            nonlocal count, truncated
            if depth > max_depth or truncated:
                return
            try:
                children = sorted(
                    cur.iterdir(),
                    key=lambda p: (not p.is_dir(), p.name.lower()),
                )
            except OSError:
                return

            for child in children:
                if count >= max_entries:
                    truncated = True
                    return
                name = child.name
                if child.is_dir() and name in _IGNORED_DIR_NAMES:
                    continue
                if not _is_within_dir(child, ws):
                    continue
                if self._is_sensitive_path(child):
                    continue
                count += 1
                if child.is_dir():
                    tree_lines.append(f"{prefix}{name}/")
                    _walk(child, depth + 1, prefix + "  ")
                else:
                    try:
                        sz = _human_size(child.stat().st_size)
                    except OSError:
                        sz = "?"
                    tree_lines.append(f"{prefix}{name} ({sz})")

        rel_base = "." if base_dir == ws else self._rel_posix(base_dir, ws)
        _walk(base_dir, 1, "")

        sections = [
            f"Workspace: {ws.as_posix()}",
            f"Path: {rel_base}",
            f"Entries: {count}" + (" (truncated)" if truncated else ""),
            "",
            "[TREE]",
            "\n".join(tree_lines) if tree_lines else "(empty)",
        ]

        if include_git:
            git_info = self._collect_git_overview(ws)
            if git_info:
                sections.extend(["", "[GIT]", git_info])

        return "\n".join(sections), [rel_base], False, ""

    def _collect_git_overview(self, ws: pathlib.Path) -> str:
        try:
            branch_proc = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=str(ws),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                creationflags=_NO_WINDOW,
            )
            if branch_proc.returncode != 0:
                return ""
            branch = branch_proc.stdout.strip() or "(detached)"
            status_proc = subprocess.run(
                ["git", "status", "--short", "--branch"],
                cwd=str(ws),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                creationflags=_NO_WINDOW,
            )
            filtered_lines: list[str] = []
            for ln in status_proc.stdout.splitlines():
                if ln.startswith("##"):
                    filtered_lines.append(ln)
                    continue
                # Format: "XY path" or "XY old -> new"
                path_part = ln[3:].strip() if len(ln) > 3 else ""
                if " -> " in path_part:
                    candidates = [p.strip().strip('"') for p in path_part.split(" -> ", 1)]
                else:
                    candidates = [path_part.strip('"')]
                if any(
                    c
                    and (
                        self._is_sensitive_path(ws / c)
                        or any(part in _IGNORED_DIR_NAMES for part in c.replace("\\", "/").strip("/").split("/"))
                    )
                    for c in candidates
                ):
                    continue
                filtered_lines.append(ln)
                if len(filtered_lines) >= 100:
                    filtered_lines.append("... (git status truncated)")
                    break
            return f"branch: {branch}\n" + "\n".join(filtered_lines)
        except Exception:
            return ""

    # ---- Tool 2: code_outline ----------------------------------------

    def _tool_code_outline(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        ws = self._active_workspace_root()
        raw_path = str(args.get("path") or "").strip()
        target = self._resolve_in_workspace(raw_path, workspace_root=ws)
        if not target.is_file():
            raise ValueError(f"Not a file: {raw_path}")
        if target.stat().st_size > _MAX_READ_FILE_BYTES:
            raise ValueError(f"File exceeds {_human_size(_MAX_READ_FILE_BYTES)} outline limit.")

        raw_bytes = target.read_bytes()
        if _is_binary_bytes(raw_bytes):
            raise ValueError("Cannot extract code outline from binary file.")

        digest = _sha256_hex(raw_bytes)[:16]
        text = raw_bytes.decode("utf-8", errors="replace")
        line_count = len(text.splitlines())
        max_symbols = max(1, min(int(args.get("max_symbols", 300)), 1000))

        ext = target.suffix.lower()
        if ext in (".py", ".pyi"):
            symbols = _extract_python_outline(text, max_symbols)
        elif ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
            symbols = _extract_regex_outline(text, _JS_TS_PATTERNS, max_symbols)
        elif ext == ".rs":
            symbols = _extract_regex_outline(text, _RUST_PATTERNS, max_symbols)
        elif ext == ".go":
            symbols = _extract_regex_outline(text, _GO_PATTERNS, max_symbols)
        elif ext in (".java", ".kt", ".cs"):
            symbols = _extract_regex_outline(text, _JAVA_PATTERNS, max_symbols)
        elif ext in (".md", ".markdown"):
            symbols = _extract_markdown_outline(text, max_symbols)
        else:
            symbols = _extract_regex_outline(text, _JS_TS_PATTERNS + _RUST_PATTERNS, max_symbols)

        rel = self._rel_posix(target, ws)
        header = f"File: {rel} | sha256:{digest} | lines: {line_count} | symbols: {len(symbols)}"
        body = "\n".join(symbols) if symbols else "(no symbols detected)"
        return f"{header}\n\n{body}", [rel], False, ""

    # ---- Tool 3: code_search -----------------------------------------

    def _tool_code_search(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        ws = self._active_workspace_root()
        query = str(args.get("query") or "")
        if not query:
            raise ValueError("query must be non-empty.")

        sub = str(args.get("path") or ".").strip() or "."
        base = self._resolve_in_workspace(sub, workspace_root=ws, allow_root=True)
        is_regex = bool(args.get("is_regex", False))
        case_sensitive = bool(args.get("case_sensitive", False))
        glob_pat = str(args.get("glob") or "").strip()
        context_lines = max(0, min(int(args.get("context_lines", 1)), 5))
        max_results = max(1, min(int(args.get("max_results", 50)), 200))

        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            pattern = re.compile(query if is_regex else re.escape(query), flags)
        except re.error as exc:
            raise ValueError(f"Invalid regex pattern: {exc}")

        def _iter_files() -> Iterable[pathlib.Path]:
            if base.is_file():
                if not self._is_sensitive_path(base):
                    yield base
                return
            for root_str, dirs, files in os.walk(str(base), followlinks=False):
                dirs[:] = sorted(
                    d for d in dirs
                    if d not in _IGNORED_DIR_NAMES
                    and _is_within_dir(os.path.join(root_str, d), ws)
                    and not self._is_sensitive_path(pathlib.Path(root_str) / d)
                )
                for fname in sorted(files):
                    if glob_pat and not fnmatch.fnmatch(fname, glob_pat):
                        continue
                    fp = pathlib.Path(root_str) / fname
                    if not _is_within_dir(fp, ws):
                        continue
                    if self._is_sensitive_path(fp):
                        continue
                    yield fp

        matches_out: list[str] = []
        files_touched: list[str] = []
        total_matches = 0
        total_bytes = 0
        capped = False

        for fp in _iter_files():
            if total_matches >= max_results or total_bytes >= _MAX_SEARCH_OUTPUT_BYTES:
                capped = True
                break
            try:
                if fp.stat().st_size > _MAX_READ_FILE_BYTES:
                    continue
                raw = fp.read_bytes()
            except OSError:
                continue
            if _is_binary_bytes(raw):
                continue
            text = raw.decode("utf-8", errors="replace")
            lines = text.splitlines()
            rel = self._rel_posix(fp, ws)
            file_had_match = False

            for idx, line in enumerate(lines):
                if pattern.search(line):
                    total_matches += 1
                    file_had_match = True
                    lo = max(0, idx - context_lines)
                    hi = min(len(lines), idx + context_lines + 1)
                    snippet_lines = [f"--- {rel}:{idx + 1} ---"]
                    for cur_i in range(lo, hi):
                        marker = ">" if cur_i == idx else " "
                        snippet_lines.append(f"{marker} {cur_i + 1:4d} | {lines[cur_i]}")
                    block = "\n".join(snippet_lines)
                    total_bytes += len(block.encode("utf-8"))
                    matches_out.append(block)
                    if total_matches >= max_results or total_bytes >= _MAX_SEARCH_OUTPUT_BYTES:
                        capped = True
                        break
            if file_had_match:
                files_touched.append(rel)

        header = f"Search '{query}' (regex={is_regex}) -> {total_matches} match(es)"
        if capped:
            header += " [TRUNCATED]"
        body = "\n\n".join(matches_out) if matches_out else "(no matches)"
        return f"{header}\n\n{body}", files_touched, False, ""

    # ---- Tool 4: batch_read ------------------------------------------

    def _tool_batch_read(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        ws = self._active_workspace_root()
        reqs = args.get("requests")
        if reqs is None:
            reqs = args.get("files")
        if not isinstance(reqs, list) or not (1 <= len(reqs) <= 10):
            raise ValueError("requests must be a list of 1 to 10 items.")

        budget = max(1024, min(int(args.get("max_total_bytes", _DEFAULT_BATCH_READ_BYTES)), _DEFAULT_BATCH_READ_BYTES))
        used_bytes = 0
        blocks: list[str] = []
        files_touched: list[str] = []
        had_error = False
        first_err = ""

        for item in reqs:
            if not isinstance(item, dict) or not item.get("path"):
                raise ValueError("Each batch_read request must specify 'path'.")
            raw_path = str(item["path"]).strip()
            try:
                target = self._resolve_in_workspace(raw_path, workspace_root=ws)
                if not target.is_file():
                    raise ValueError(f"Not a file: {raw_path}")
                st = target.stat()
                if st.st_size > _MAX_READ_FILE_BYTES:
                    raise ValueError(f"File exceeds {_human_size(_MAX_READ_FILE_BYTES)} read limit.")
                raw_bytes = target.read_bytes()
                if _is_binary_bytes(raw_bytes):
                    raise ValueError("Binary file cannot be read as text.")
            except Exception as exc:
                # If only a single file was requested and rejected for security, propagate error cleanly
                if len(reqs) == 1:
                    raise
                had_error = True
                if not first_err:
                    first_err = str(exc)
                blocks.append(f"=== {raw_path} ===\n[ERROR] {exc}")
                continue

            rel = self._rel_posix(target, ws)
            files_touched.append(rel)
            digest = _sha256_hex(raw_bytes)[:16]
            eol = "CRLF" if b"\r\n" in raw_bytes else "LF"
            text = raw_bytes.decode("utf-8", errors="replace")
            all_lines = text.splitlines()
            total_lines = len(all_lines)

            start_line = max(1, int(item.get("start_line") or 1))
            end_line = int(item.get("end_line") or total_lines) if total_lines > 0 else 0
            end_line = min(end_line, total_lines)
            char_offset = max(0, int(item.get("char_offset") or 0))

            if total_lines == 0 or start_line > total_lines:
                selected_formatted = ""
            else:
                slice_lines = all_lines[start_line - 1 : end_line]
                selected_formatted = "\n".join(
                    f"{ln_no:5d} | {ln_txt}"
                    for ln_no, ln_txt in enumerate(slice_lines, start=start_line)
                )

            if char_offset > 0:
                selected_formatted = selected_formatted[char_offset:]

            header = (
                f"=== {rel} | sha256:{digest} | eol:{eol} | "
                f"lines:{start_line}-{end_line}/{total_lines} ==="
            )
            remaining = budget - used_bytes
            if remaining <= 256:
                blocks.append(
                    f"{header}\n[TRUNCATED: budget exhausted; re-read with start_line={start_line}]"
                )
                break

            header_bytes = len((header + "\n").encode("utf-8"))
            avail = max(128, remaining - header_bytes - 128)
            encoded = selected_formatted.encode("utf-8")
            if len(encoded) > avail:
                cut_text = encoded[:avail].decode("utf-8", errors="ignore")
                next_offset = char_offset + len(cut_text)
                block = (
                    f"{header}\n{cut_text}\n"
                    f"[TRUNCATED: continue with char_offset={next_offset} "
                    f"(or raise start_line beyond {start_line})]"
                )
                blocks.append(block)
                used_bytes += len(block.encode("utf-8"))
                break
            else:
                block = f"{header}\n{selected_formatted}"
                blocks.append(block)
                used_bytes += len(block.encode("utf-8"))

        return "\n\n".join(blocks), files_touched, had_error and not files_touched, first_err

    # ---- Tool 5: git_diff --------------------------------------------

    def _tool_git_diff(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        ws = self._active_workspace_root()
        mode = str(args.get("mode") or "unstaged").strip().lower()
        if mode not in ("unstaged", "staged", "ref"):
            raise ValueError("mode must be one of 'unstaged', 'staged', 'ref'.")

        ref = str(args.get("ref") or "").strip()
        if mode == "ref":
            if not ref:
                ref = "HEAD"
            if ref.startswith("-") or not _SAFE_GIT_REF_RE.match(ref):
                raise ValueError(f"Invalid git ref: {ref}")

        rel_scope = ""
        files_touched: list[str] = []
        raw_path = str(args.get("path") or "").strip()
        if raw_path:
            scoped = self._resolve_in_workspace(raw_path, workspace_root=ws, allow_root=True)
            rel_scope = self._rel_posix(scoped, ws)
            files_touched.append(rel_scope)

        max_chars = max(1000, min(int(args.get("max_chars", 48000)), 96000))

        base_cmd = ["git", "diff", "--no-color"]
        if mode == "staged":
            base_cmd.append("--cached")
        elif mode == "ref":
            base_cmd.append(ref)

        stat_cmd = list(base_cmd) + ["--stat"]
        diff_cmd = list(base_cmd)
        if rel_scope and rel_scope != ".":
            stat_cmd.extend(["--", rel_scope])
            diff_cmd.extend(["--", rel_scope])

        stat_proc = subprocess.run(
            stat_cmd,
            cwd=str(ws),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            creationflags=_NO_WINDOW,
        )
        if stat_proc.returncode != 0:
            err = (stat_proc.stderr or stat_proc.stdout or "git diff failed").strip()
            raise ValueError(err)

        diff_proc = subprocess.run(
            diff_cmd,
            cwd=str(ws),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            creationflags=_NO_WINDOW,
        )
        if diff_proc.returncode != 0:
            err = (diff_proc.stderr or diff_proc.stdout or "git diff failed").strip()
            raise ValueError(err)

        # Filter out any sensitive file hunks from both stat & diff output
        filtered_diff = self._filter_sensitive_git_diff(diff_proc.stdout, ws)
        filtered_stat = self._filter_sensitive_git_stat(stat_proc.stdout, ws)

        combined = f"[DIFF STAT ({mode})]\n{filtered_stat or '(no changes)'}\n\n[DIFF]\n{filtered_diff or '(no diff)'}"
        if len(combined) > max_chars:
            combined = combined[:max_chars] + f"\n\n[TRUNCATED at {max_chars} chars]"

        return combined, files_touched, False, ""

    def _filter_sensitive_git_diff(self, diff_text: str, ws: pathlib.Path) -> str:
        if not diff_text.strip():
            return ""
        chunks = re.split(r"(?m)(?=^diff --git )", diff_text)
        kept: list[str] = []
        for chunk in chunks:
            if not chunk.strip():
                continue
            first_line = chunk.splitlines()[0]
            m = re.match(r"^diff --git a/(.+?) b/(.+)$", first_line)
            if m:
                pa, pb = m.group(1).strip('"'), m.group(2).strip('"')
                if self._is_sensitive_path(ws / pa) or self._is_sensitive_path(ws / pb):
                    kept.append(f"diff --git a/{pa} b/{pb}\n[OMITTED: sensitive file]")
                    continue
            kept.append(chunk.rstrip("\n"))
        return "\n".join(kept)

    def _filter_sensitive_git_stat(self, stat_text: str, ws: pathlib.Path) -> str:
        if not stat_text.strip():
            return ""
        out: list[str] = []
        for ln in stat_text.splitlines():
            if "|" in ln:
                fname = ln.split("|", 1)[0].strip()
                if fname and self._is_sensitive_path(ws / fname):
                    continue
            out.append(ln)
        return "\n".join(out)

    # ---- Tool 6: write_task_note -------------------------------------

    def _tool_write_task_note(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        ws = self._active_workspace_root()
        content = args.get("content")
        if not isinstance(content, str):
            raise ValueError("content must be a string.")
        mode = str(args.get("mode") or "overwrite").strip().lower()
        if mode not in ("overwrite", "append"):
            raise ValueError("mode must be 'overwrite' or 'append'.")

        target = self._resolve_in_workspace("GEMINI_TASK.md", workspace_root=ws, allow_nonexistent=True)

        with self._lock:
            if mode == "append" and target.is_file():
                existing = target.read_text(encoding="utf-8", errors="replace")
                sep = "" if (not existing or existing.endswith("\n")) else "\n"
                final_text = existing + sep + content
            else:
                final_text = content

            data = final_text.encode("utf-8")
            if len(data) > _MAX_TASK_NOTE_BYTES:
                raise ValueError(f"GEMINI_TASK.md exceeds {_human_size(_MAX_TASK_NOTE_BYTES)} limit.")

            _atomic_write_bytes(target, data)

        digest = _sha256_hex(data)[:16]
        return (
            f"Updated GEMINI_TASK.md ({mode}): {len(data)} bytes | sha256:{digest}",
            ["GEMINI_TASK.md"],
            False,
            "",
        )

    # ---- Tool 7: safe_patch ------------------------------------------

    def _tool_safe_patch(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        ws = self._active_workspace_root()
        edits = args.get("edits")
        summary = str(args.get("summary") or "").strip()[:240]
        if not isinstance(edits, list) or not (1 <= len(edits) <= 20):
            raise ValueError("edits must be a non-empty list of 1 to 20 file edit objects.")

        # Phase 1: Validate every edit in memory with ZERO disk mutations
        planned: list[dict[str, Any]] = []
        seen_paths: set[str] = set()

        with self._lock:
            for idx, spec in enumerate(edits):
                if not isinstance(spec, dict):
                    raise ValueError(f"Edit #{idx + 1} must be an object.")
                raw_path = str(spec.get("path") or "").strip()
                if not raw_path:
                    raise ValueError(f"Edit #{idx + 1} is missing 'path'.")

                edit_mode = str(spec.get("mode") or "patch").strip().lower()
                if edit_mode not in ("patch", "create"):
                    raise ValueError(f"Edit #{idx + 1} ({raw_path}): invalid mode '{edit_mode}'.")

                target = self._resolve_in_workspace(
                    raw_path,
                    workspace_root=ws,
                    allow_nonexistent=(edit_mode == "create"),
                )
                norm_key = os.path.normcase(str(target))
                if norm_key in seen_paths:
                    raise ValueError(f"Duplicate target path in edits: {raw_path}")
                seen_paths.add(norm_key)

                rel = self._rel_posix(target, ws)
                expected_cas = str(spec.get("expected_sha256") or "").strip()
                if expected_cas:
                    if expected_cas.lower().startswith("sha256:"):
                        expected_cas = expected_cas[7:]
                    if not _HEX_SHA_RE.match(expected_cas):
                        raise ValueError(f"{rel}: invalid expected_sha256 format.")
                    expected_cas = expected_cas.lower()

                if edit_mode == "create":
                    content = spec.get("content")
                    if not isinstance(content, str):
                        raise ValueError(f"{rel}: 'content' string is required for mode='create'.")
                    if len(content.encode("utf-8")) > _MAX_CREATE_FILE_BYTES:
                        raise ValueError(f"{rel}: created content exceeds {_human_size(_MAX_CREATE_FILE_BYTES)} limit.")
                    if len(content.splitlines()) > _MAX_CREATE_FILE_LINES:
                        raise ValueError(f"{rel}: created content exceeds {_MAX_CREATE_FILE_LINES} lines limit.")

                    existed = target.exists()
                    overwrite = bool(spec.get("overwrite", False))
                    if existed and not overwrite:
                        raise ValueError(f"{rel}: file already exists (set overwrite=true or use mode='patch').")
                    if existed and not target.is_file():
                        raise ValueError(f"{rel}: target exists and is not a regular file.")

                    orig_bytes = target.read_bytes() if existed else b""
                    orig_sha = _sha256_hex(orig_bytes) if existed else ""
                    if expected_cas:
                        if not existed or not orig_sha.startswith(expected_cas):
                            raise ValueError(
                                f"{rel}: CAS mismatch (expected sha256:{expected_cas}, "
                                f"actual sha256:{orig_sha[:16] if orig_sha else 'NONE'})."
                            )

                    new_bytes = content.encode("utf-8")
                    planned.append({
                        "target": target,
                        "rel": rel,
                        "mode": "create",
                        "existed": existed,
                        "orig_bytes": orig_bytes,
                        "orig_sha": orig_sha,
                        "new_bytes": new_bytes,
                        "new_sha": _sha256_hex(new_bytes),
                        "hunks_applied": 0,
                    })
                else:
                    if not target.is_file():
                        raise FileNotFoundError(f"{rel}: file not found.")
                    orig_bytes = target.read_bytes()
                    if _is_binary_bytes(orig_bytes):
                        raise ValueError(f"{rel}: binary files cannot be patched.")
                    orig_sha = _sha256_hex(orig_bytes)
                    if expected_cas and not orig_sha.startswith(expected_cas):
                        raise ValueError(
                            f"{rel}: CAS mismatch (expected sha256:{expected_cas}, actual sha256:{orig_sha[:16]})."
                        )

                    hunks = spec.get("hunks")
                    if not isinstance(hunks, list) or not (1 <= len(hunks) <= 30):
                        raise ValueError(f"{rel}: 'hunks' must be a list of 1..30 replacements.")

                    orig_text = orig_bytes.decode("utf-8")
                    uses_crlf = "\r\n" in orig_text
                    buf = orig_text.replace("\r\n", "\n")

                    for h_idx, h in enumerate(hunks):
                        if not isinstance(h, dict):
                            raise ValueError(f"{rel}: hunk #{h_idx + 1} must be an object.")
                        old_s = h["old"] if "old" in h else h.get("old_text")
                        new_s = h["new"] if "new" in h else h.get("new_text")
                        if not isinstance(old_s, str) or not old_s:
                            raise ValueError(f"{rel}: hunk #{h_idx + 1} requires non-empty 'old' string.")
                        if not isinstance(new_s, str):
                            raise ValueError(f"{rel}: hunk #{h_idx + 1} requires string 'new'.")

                        old_norm = old_s.replace("\r\n", "\n")
                        new_norm = new_s.replace("\r\n", "\n")
                        occ = buf.count(old_norm)
                        if occ == 0:
                            raise ValueError(f"{rel}: hunk #{h_idx + 1} target not found.")
                        if occ > 1:
                            raise ValueError(
                                f"{rel}: hunk #{h_idx + 1} is ambiguous ({occ} matches); provide more context."
                            )
                        buf = buf.replace(old_norm, new_norm, 1)

                    final_text = buf.replace("\n", "\r\n") if uses_crlf else buf
                    new_bytes = final_text.encode("utf-8")
                    planned.append({
                        "target": target,
                        "rel": rel,
                        "mode": "patch",
                        "existed": True,
                        "orig_bytes": orig_bytes,
                        "orig_sha": orig_sha,
                        "new_bytes": new_bytes,
                        "new_sha": _sha256_hex(new_bytes),
                        "hunks_applied": len(hunks),
                    })

            # Phase 2: Snapshot backups to state_dir/backups/<ws_hash>/<patch_id>/ then commit atomically
            patch_id = f"patch_{int(time.time() * 1000)}_{secrets.token_hex(4)}"
            ws_bdir = self._workspace_backup_dir(ws)
            patch_dir = ws_bdir / patch_id
            files_bdir = patch_dir / "files"
            files_bdir.mkdir(parents=True, exist_ok=True)

            manifest_files: list[dict[str, Any]] = []
            for idx, item in enumerate(planned):
                backup_rel = ""
                if item["existed"]:
                    backup_rel = f"files/{idx:03d}.bak"
                    _atomic_write_bytes(patch_dir / backup_rel, item["orig_bytes"])
                manifest_files.append({
                    "rel_path": item["rel"],
                    "mode": item["mode"],
                    "existed": item["existed"],
                    "backup_rel": backup_rel,
                    "original_sha256": item["orig_sha"][:16] if item["orig_sha"] else "",
                    "new_sha256": item["new_sha"][:16],
                })

            manifest = {
                "patch_id": patch_id,
                "created_at": _utc_now_iso(),
                "created_ts": time.time(),
                "workspace_root": ws.as_posix(),
                "summary": summary,
                "rolled_back": False,
                "files": manifest_files,
            }
            _atomic_write_json(patch_dir / "manifest.json", manifest)

            committed: list[dict[str, Any]] = []
            try:
                for item in planned:
                    _atomic_write_bytes(item["target"], item["new_bytes"])
                    committed.append(item)
            except Exception as write_exc:
                # Auto-rollback any partially committed files
                for done_item in reversed(committed):
                    try:
                        if done_item["existed"]:
                            _atomic_write_bytes(done_item["target"], done_item["orig_bytes"])
                        elif done_item["target"].is_file():
                            done_item["target"].unlink()
                    except Exception:
                        pass
                shutil.rmtree(patch_dir, ignore_errors=True)
                raise ValueError(f"Commit failed and rolled back cleanly: {write_exc}")

        lines = [f"Applied safe_patch {patch_id} ({len(planned)} file(s)):"]
        touched: list[str] = []
        for item in planned:
            touched.append(item["rel"])
            lines.append(
                f"  - {item['rel']} [{item['mode']}] "
                f"sha256:{item['orig_sha'][:16] or 'NEW'} -> sha256:{item['new_sha'][:16]}"
            )
        return "\n".join(lines), touched, False, ""

    # ---- Tool 8: rollback_last ---------------------------------------

    def _tool_rollback_last(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        patch_id = str(args.get("patch_id") or "").strip()
        res = self.rollback_last_patch(patch_id)
        if not res["ok"]:
            return f"Rollback failed: {res['error']}", [], True, res["error"]
        restored = res["restored_files"]
        msg = (
            f"Rolled back patch {res['patch_id']} ({len(restored)} file(s)):\n"
            + "\n".join(f"  - {f}" for f in restored)
        )
        return msg, restored, False, ""

    # ---- Tool 9: system_info -----------------------------------------

    def _tool_system_info(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        include_gpu = bool(args.get("include_gpu", True))
        include_tools = bool(args.get("include_tools", True))
        ws = self._active_workspace_root()
        extra_roots = self._active_extra_roots()

        with self._lock:
            tier = str(self._config.get("permission_tier") or "handoff")

        lines = [
            f"OS: {platform.system()} {platform.release()} ({platform.version()})",
            f"Arch: {platform.machine()} | CPU cores: {os.cpu_count() or '?'}",
            f"Python (bridge): {sys.version.split()[0]} ({sys.executable})",
            f"MCP tier: {tier}",
            f"Workspace root: {ws.as_posix()}",
            "Extra mounted roots: "
            + (", ".join(p.as_posix() for p in extra_roots) if extra_roots else "(none — add game/mod folders in Mobile Sync Official MCP panel)"),
        ]

        # Disk drives & free space
        drives_info: list[str] = []
        if os.name == "nt":
            for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
                root_p = f"{letter}:/"
                if os.path.exists(root_p):
                    try:
                        du = shutil.disk_usage(root_p)
                        drives_info.append(
                            f"{letter}: {du.free / (1024**3):.1f} GiB free / {du.total / (1024**3):.1f} GiB"
                        )
                    except OSError:
                        pass
        else:
            try:
                du = shutil.disk_usage("/")
                drives_info.append(f"/: {du.free / (1024**3):.1f} GiB free / {du.total / (1024**3):.1f} GiB")
            except OSError:
                pass
        if drives_info:
            lines.append("Drives: " + " | ".join(drives_info))

        if include_gpu:
            nv = shutil.which("nvidia-smi")
            if nv:
                try:
                    proc = subprocess.run(
                        [nv, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
                        capture_output=True,
                        timeout=4,
                        creationflags=_NO_WINDOW,
                    )
                    gpu_out = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
                    if proc.returncode == 0 and gpu_out:
                        lines.append("GPU: " + " ; ".join(ln.strip() for ln in gpu_out.splitlines() if ln.strip()))
                except Exception:
                    pass

        if include_tools:
            probes = [
                ("python", ["python", "--version"]),
                ("node", ["node", "--version"]),
                ("git", ["git", "--version"]),
                ("dotnet", ["dotnet", "--version"]),
                ("java", ["java", "-version"]),
                ("javac", ["javac", "-version"]),
                ("cargo", ["cargo", "--version"]),
                ("cmake", ["cmake", "--version"]),
                ("blender", ["blender", "--version"]),
                ("pwsh", ["pwsh", "--version"]),
                ("powershell", ["powershell", "-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString()"]),
            ]
            found_tools: list[str] = []
            for label, argv in probes:
                exe = shutil.which(argv[0])
                if not exe:
                    continue
                ver = "installed"
                try:
                    proc = subprocess.run(
                        [exe, *argv[1:]],
                        capture_output=True,
                        timeout=3,
                        creationflags=_NO_WINDOW,
                    )
                    raw_out = ((proc.stdout or b"") + b"\n" + (proc.stderr or b"")).decode("utf-8", errors="replace")
                    first = next((ln.strip() for ln in raw_out.splitlines() if ln.strip()), "")
                    if first:
                        ver = first[:80]
                except Exception:
                    pass
                found_tools.append(f"  - {label}: {ver}")
            if found_tools:
                lines.append("Toolchains:\n" + "\n".join(found_tools))

        return "\n".join(lines), [], False, ""

    # ---- Helper: snapshot backup for write_file / file_ops -----------

    def _save_single_file_backup(
        self,
        ws: pathlib.Path,
        target: pathlib.Path,
        *,
        existed: bool,
        orig_bytes: bytes,
        mode: str,
        summary: str,
    ) -> str:
        ws_dir = self._workspace_backup_dir(ws)
        patch_id = f"patch_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(4)}"
        patch_dir = ws_dir / patch_id
        backup_rel = ""
        if existed:
            backup_rel = "files/000.bak"
            _atomic_write_bytes(patch_dir / backup_rel, orig_bytes)
        rel_or_abs = (
            self._rel_posix(target, ws)
            if _is_within_dir(target, ws)
            else target.as_posix()
        )
        manifest = {
            "patch_id": patch_id,
            "created_at": _utc_now_iso(),
            "created_ts": time.time(),
            "workspace_root": ws.as_posix(),
            "summary": summary[:200],
            "rolled_back": False,
            "files": [
                {
                    "rel_path": rel_or_abs,
                    "mode": mode,
                    "existed": existed,
                    "backup_rel": backup_rel,
                    "original_sha256": _sha256_hex(orig_bytes)[:16] if existed else "",
                    "new_sha256": "",
                }
            ],
        }
        _atomic_write_json(patch_dir / "manifest.json", manifest)
        return patch_id

    # ---- Tool 10: write_file (full_agent) ----------------------------

    def _tool_write_file(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        ws = self._active_workspace_root()
        raw_path = str(args.get("path") or "").strip()
        content = args.get("content")
        if not isinstance(content, str):
            raise ValueError("'content' must be a string.")
        mode = str(args.get("mode") or "overwrite").strip().lower()
        if mode not in ("overwrite", "create_only", "append"):
            raise ValueError("mode must be 'overwrite', 'create_only', or 'append'.")
        summary = str(args.get("summary") or f"write_file ({mode})").strip()[:200]

        target = self._resolve_in_workspace(raw_path, workspace_root=ws, allow_nonexistent=True)
        if target.is_dir():
            raise ValueError(f"Target path is a directory: {raw_path}")

        encoded = content.encode("utf-8")
        if len(encoded) > _MAX_FULL_WRITE_BYTES:
            raise ValueError(f"Content exceeds {_human_size(_MAX_FULL_WRITE_BYTES)} limit.")

        with self._lock:
            existed = target.is_file()
            if mode == "create_only" and existed:
                raise ValueError(f"File already exists (create_only): {raw_path}")
            orig_bytes = target.read_bytes() if existed else b""
            new_bytes = (orig_bytes + encoded) if (mode == "append" and existed) else encoded
            if len(new_bytes) > _MAX_FULL_WRITE_BYTES:
                raise ValueError(f"Resulting file exceeds {_human_size(_MAX_FULL_WRITE_BYTES)} limit.")
            patch_id = self._save_single_file_backup(
                ws,
                target,
                existed=existed,
                orig_bytes=orig_bytes,
                mode=f"write_file:{mode}",
                summary=summary,
            )
            _atomic_write_bytes(target, new_bytes)

        disp = self._rel_posix(target, ws) if _is_within_dir(target, ws) else target.as_posix()
        new_sha = _sha256_hex(new_bytes)[:16]
        msg = (
            f"Wrote {disp} ({len(new_bytes)} bytes, mode={mode}, sha256:{new_sha}, backup={patch_id})."
        )
        return msg, [disp], False, ""

    # ---- Tool 11: file_ops (full_agent) ------------------------------

    def _tool_file_ops(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        ws = self._active_workspace_root()
        op = str(args.get("op") or "").strip().lower()
        raw_path = str(args.get("path") or "").strip()
        raw_dest = str(args.get("dest") or "").strip()
        recursive = bool(args.get("recursive", False))
        max_entries = max(1, min(int(args.get("max_entries", 200)), 500))

        if op == "list_dir":
            target = self._resolve_in_workspace(raw_path or ".", workspace_root=ws, allow_root=True)
            if not target.is_dir():
                raise ValueError(f"Not a directory: {raw_path}")
            entries: list[str] = []
            try:
                children = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError as exc:
                raise ValueError(f"Cannot list directory: {exc}")
            for child in children:
                if self._is_sensitive_path(child):
                    continue
                try:
                    st = child.stat()
                    kind = "DIR " if child.is_dir() else "FILE"
                    sz = "-" if child.is_dir() else _human_size(st.st_size)
                    entries.append(f"{kind}  {sz:>10}  {child.name}")
                except OSError:
                    continue
                if len(entries) >= max_entries:
                    entries.append(f"... (truncated at {max_entries} entries)")
                    break
            header = f"Directory: {target.as_posix()} ({len(entries)} entries)"
            return header + "\n" + ("\n".join(entries) if entries else "(empty)"), [], False, ""

        if op == "stat":
            target = self._resolve_in_workspace(raw_path, workspace_root=ws, allow_root=True)
            st = target.stat()
            kind = "directory" if target.is_dir() else "file"
            mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            info = f"Path: {target.as_posix()}\nType: {kind}\nSize: {st.st_size} bytes ({_human_size(st.st_size)})\nModified: {mtime}"
            return info, [], False, ""

        if op == "mkdir":
            target = self._resolve_in_workspace(raw_path, workspace_root=ws, allow_nonexistent=True)
            target.mkdir(parents=True, exist_ok=True)
            disp = self._rel_posix(target, ws) if _is_within_dir(target, ws) else target.as_posix()
            return f"Created directory: {disp}", [disp], False, ""

        if op in ("copy", "move"):
            if not raw_dest:
                raise ValueError(f"'dest' is required for '{op}'.")
            src = self._resolve_in_workspace(raw_path, workspace_root=ws, allow_root=False)
            dst = self._resolve_in_workspace(raw_dest, workspace_root=ws, allow_nonexistent=True)
            if src.is_dir() and op == "copy" and not recursive:
                raise ValueError("Set recursive=true to copy a directory.")
            dst.parent.mkdir(parents=True, exist_ok=True)
            if op == "copy":
                if src.is_dir():
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                else:
                    shutil.copy2(src, dst)
            else:
                shutil.move(str(src), str(dst))
            disp_src = self._rel_posix(src, ws) if _is_within_dir(src, ws) else src.as_posix()
            disp_dst = self._rel_posix(dst, ws) if _is_within_dir(dst, ws) else dst.as_posix()
            return f"{op.title()}d {disp_src} -> {disp_dst}", [disp_src, disp_dst], False, ""

        if op == "delete":
            target = self._resolve_in_workspace(raw_path, workspace_root=ws, allow_root=False)
            disp = self._rel_posix(target, ws) if _is_within_dir(target, ws) else target.as_posix()
            if target.is_file():
                orig_bytes = target.read_bytes() if target.stat().st_size <= _MAX_FULL_WRITE_BYTES else b""
                patch_id = ""
                if orig_bytes:
                    patch_id = self._save_single_file_backup(
                        ws,
                        target,
                        existed=True,
                        orig_bytes=orig_bytes,
                        mode="delete",
                        summary=f"delete {disp}",
                    )
                target.unlink()
                extra = f" (backed up as {patch_id})" if patch_id else " (file >2MiB, no snapshot backup)"
                return f"Deleted file: {disp}{extra}", [disp], False, ""
            if target.is_dir():
                if not recursive:
                    target.rmdir()
                    return f"Deleted empty directory: {disp}", [disp], False, ""
                # Safety cap: refuse recursive delete of huge top-level directory (>2000 files)
                file_cnt = 0
                for _, _, fns in os.walk(target):
                    file_cnt += len(fns)
                    if file_cnt > 2000:
                        raise PermissionError(
                            f"Refusing recursive delete on directory with >2000 files: {disp}"
                        )
                shutil.rmtree(target)
                return f"Deleted directory recursively ({file_cnt} files): {disp}", [disp], False, ""
            raise FileNotFoundError(f"Path not found: {raw_path}")

        raise ValueError(f"Unsupported file_ops op: {op}")

    # ---- Tool 12 & 13: run_command & command_status (full_agent) -----

    def _kill_process_tree(self, pid: int) -> None:
        if pid <= 0:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    timeout=5,
                    creationflags=_NO_WINDOW,
                )
            else:
                os.kill(pid, 9)
        except Exception:
            pass

    def _decode_cmd_bytes(self, raw: bytes) -> str:
        if not raw:
            return ""
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("gbk", errors="replace")

    def _tool_run_command(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        ws = self._active_workspace_root()
        command = str(args.get("command") or "").strip()
        if not command:
            raise ValueError("'command' is required.")
        if len(command) > 8000:
            raise ValueError("Command exceeds 8000 characters.")
        if _CATASTROPHIC_CMD_RE.search(command):
            raise PermissionError("Blocked catastrophic system command for safety.")

        raw_cwd = str(args.get("cwd") or ".").strip() or "."
        cwd_path = self._resolve_in_workspace(raw_cwd, workspace_root=ws, allow_root=True)
        if not cwd_path.is_dir():
            raise ValueError(f"cwd is not a directory: {raw_cwd}")

        shell = str(args.get("shell") or "powershell").strip().lower()
        if shell not in ("powershell", "cmd"):
            raise ValueError("shell must be 'powershell' or 'cmd'.")
        background = bool(args.get("background", False))
        timeout_sec = max(1, min(int(args.get("timeout_sec", 30)), 55))

        if os.name == "nt":
            if shell == "cmd":
                argv = ["cmd.exe", "/d", "/c", command]
            else:
                ps_exe = shutil.which("powershell") or "powershell.exe"
                wrapped = (
                    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                    "$OutputEncoding = [System.Text.Encoding]::UTF8; "
                    + command
                )
                argv = [ps_exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", wrapped]
        else:
            argv = ["/bin/sh", "-c", command]

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        # Auto Time-Machine pre-command checkpoint shield (protects against broken scripts)
        auto_cp_note = ""
        with self._lock:
            auto_cp_enabled = bool(self._config.get("auto_checkpoint_before_cmd", True))
        if auto_cp_enabled and cwd_path != cwd_path.parent:
            norm_cwd_key = os.path.normcase(str(cwd_path))
            now_cp = time.time()
            last_ts = float(self._last_auto_cp_ts.get(norm_cwd_key, 0.0))
            if now_cp - last_ts >= _AUTO_CHECKPOINT_COOLDOWN_SEC:
                # Skip giant top-level hub dir (e.g. workspace hub containing cache/downloads/projects)
                is_mega_root = (
                    (cwd_path / "cache").is_dir()
                    and (cwd_path / "downloads").is_dir()
                    and (cwd_path / "projects").is_dir()
                )
                if not is_mega_root:
                    cp_res = self.create_checkpoint(
                        target_path=str(cwd_path),
                        label=f"cmd: {command[:60]}",
                        trigger="auto_cmd",
                        max_file_mb=30,
                        max_total_mb=250,
                        max_files=3000,
                    )
                    if cp_res.get("ok"):
                        self._last_auto_cp_ts[norm_cwd_key] = now_cp
                        auto_cp_note = f" | auto_checkpoint: {cp_res['checkpoint_id']} ({cp_res['file_count']} files)"
                    elif cp_res.get("skipped_reason"):
                        auto_cp_note = f" | auto_checkpoint_skipped: {cp_res['skipped_reason']}"

        if background:
            with self._lock:
                running_cnt = sum(1 for j in self._bg_jobs.values() if j.get("status") == "running")
                if running_cnt >= _MAX_CONCURRENT_BG_JOBS:
                    raise ValueError(
                        f"Too many concurrent background jobs ({running_cnt}/{_MAX_CONCURRENT_BG_JOBS}). "
                        "Use command_status to inspect or kill existing jobs."
                    )
                if len(self._bg_jobs) >= _MAX_BG_JOBS:
                    oldest_id = min(self._bg_jobs.keys(), key=lambda k: float(self._bg_jobs[k].get("started_at", 0)))
                    if self._bg_jobs[oldest_id].get("status") != "running":
                        self._bg_jobs.pop(oldest_id, None)

            proc = subprocess.Popen(
                argv,
                cwd=str(cwd_path),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=_NO_WINDOW,
            )
            job_id = f"job_{secrets.token_hex(5)}"
            job_rec: dict[str, Any] = {
                "job_id": job_id,
                "pid": proc.pid,
                "proc": proc,
                "command": command[:300],
                "cwd": cwd_path.as_posix(),
                "status": "running",
                "exit_code": None,
                "started_at": time.time(),
                "finished_at": None,
                "output_chunks": [],
                "output_bytes": 0,
                "lock": threading.Lock(),
            }
            with self._lock:
                self._bg_jobs[job_id] = job_rec

            def _reader_worker(rec: dict[str, Any]) -> None:
                p = rec["proc"]
                deadline = rec["started_at"] + _MAX_BG_RUNTIME_SEC
                try:
                    assert p.stdout is not None
                    while True:
                        chunk = p.stdout.read(4096)
                        if not chunk:
                            break
                        with rec["lock"]:
                            rec["output_chunks"].append(chunk)
                            rec["output_bytes"] += len(chunk)
                            while rec["output_bytes"] > 256 * 1024 and len(rec["output_chunks"]) > 1:
                                dropped = rec["output_chunks"].pop(0)
                                rec["output_bytes"] -= len(dropped)
                        if time.time() > deadline:
                            self._kill_process_tree(p.pid)
                            with rec["lock"]:
                                rec["status"] = "timeout"
                            break
                    rc = p.wait(timeout=5)
                except Exception:
                    rc = p.poll()
                with rec["lock"]:
                    if rec["status"] == "running":
                        rec["status"] = "done"
                    rec["exit_code"] = rc
                    rec["finished_at"] = time.time()

            t = threading.Thread(target=_reader_worker, args=(job_rec,), daemon=True)
            t.start()
            msg = (
                f"Started background job {job_id} (PID {proc.pid}) in {cwd_path.as_posix()}{auto_cp_note}.\n"
                f"Poll progress with command_status(job_id='{job_id}')."
            )
            return msg, [], False, ""

        # Foreground execution (<= 55s safe for MCP HTTP)
        t0 = time.monotonic()
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd_path),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW,
        )
        timed_out = False
        try:
            raw_out, _ = proc.communicate(timeout=timeout_sec)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill_process_tree(proc.pid)
            try:
                raw_out, _ = proc.communicate(timeout=3)
            except Exception:
                raw_out = b""
            rc = -1

        elapsed = time.monotonic() - t0
        if len(raw_out) > _MAX_CMD_OUTPUT_BYTES:
            out_txt = self._decode_cmd_bytes(raw_out[-_MAX_CMD_OUTPUT_BYTES:])
            out_txt = f"... [truncated to last {_human_size(_MAX_CMD_OUTPUT_BYTES)}] ...\n" + out_txt
        else:
            out_txt = self._decode_cmd_bytes(raw_out)

        header = (
            f"cwd: {cwd_path.as_posix()} | exit_code: {rc} | elapsed: {elapsed:.2f}s{auto_cp_note}"
            + (" | TIMED OUT (use background=true for long builds)" if timed_out else "")
        )
        body = f"{header}\n---\n{out_txt.strip() or '(no output)'}"
        is_err = timed_out or (rc != 0)
        err_msg = "command timed out" if timed_out else (f"exit code {rc}" if rc != 0 else "")
        return body, [], is_err, err_msg

    def _tool_command_status(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        action = str(args.get("action") or "status").strip().lower()
        job_id = str(args.get("job_id") or "").strip()
        tail_chars = max(200, min(int(args.get("tail_chars", 12000)), 60000))

        if action == "list":
            with self._lock:
                jobs = list(self._bg_jobs.values())
            if not jobs:
                return "No background command jobs.", [], False, ""
            lines = []
            for j in sorted(jobs, key=lambda x: float(x.get("started_at", 0)), reverse=True):
                with j["lock"]:
                    el = (j["finished_at"] or time.time()) - j["started_at"]
                    lines.append(
                        f"- {j['job_id']} [{j['status']}] rc={j['exit_code']} {el:.1f}s cwd={j['cwd']} cmd={j['command'][:80]}"
                    )
            return "\n".join(lines), [], False, ""

        if not job_id:
            raise ValueError("'job_id' is required for status/kill.")
        with self._lock:
            rec = self._bg_jobs.get(job_id)
        if rec is None:
            raise FileNotFoundError(f"Unknown job_id: {job_id}")

        if action == "kill":
            with rec["lock"]:
                if rec["status"] == "running":
                    rec["status"] = "killed"
                    pid = rec["pid"]
                else:
                    pid = 0
            if pid:
                self._kill_process_tree(pid)
            return f"Killed job {job_id}.", [], False, ""

        with rec["lock"]:
            raw = b"".join(rec["output_chunks"])
            st = rec["status"]
            rc = rec["exit_code"]
            el = (rec["finished_at"] or time.time()) - rec["started_at"]
            cwd = rec["cwd"]
            cmd = rec["command"]
        txt = self._decode_cmd_bytes(raw)
        if len(txt) > tail_chars:
            txt = f"... [showing last {tail_chars} chars] ...\n" + txt[-tail_chars:]
        return (
            f"job_id: {job_id} | status: {st} | exit_code: {rc} | elapsed: {el:.1f}s\n"
            f"cwd: {cwd}\ncmd: {cmd}\n---\n{txt.strip() or '(no output yet)'}"
        ), [], False, ""

    # ------------------------------------------------------------------
    # Whole-Directory Time-Machine Checkpoints (CAS Deduplicated)
    # ------------------------------------------------------------------

    def _cp_blob_path(self, sha256_hex: str) -> pathlib.Path:
        return self._cp_blobs_dir / sha256_hex[:2] / sha256_hex

    def _gc_checkpoint_blobs_locked(self) -> int:
        if not self._cp_blobs_dir.is_dir():
            return 0
        referenced: set[str] = set()
        if self._cp_manifests_dir.is_dir():
            for mf in self._cp_manifests_dir.glob("cp_*.json"):
                data = _read_json_safe(mf, None)
                if isinstance(data, dict) and isinstance(data.get("files"), dict):
                    for fmeta in data["files"].values():
                        if isinstance(fmeta, dict) and fmeta.get("sha256"):
                            referenced.add(str(fmeta["sha256"]))
        removed = 0
        for sub in list(self._cp_blobs_dir.iterdir()):
            if not sub.is_dir():
                continue
            for bf in list(sub.iterdir()):
                if bf.is_file() and bf.name not in referenced:
                    try:
                        bf.unlink()
                        removed += 1
                    except OSError:
                        pass
            try:
                if not any(sub.iterdir()):
                    sub.rmdir()
            except OSError:
                pass
        return removed

    def _prune_old_checkpoints_locked(self) -> None:
        if not self._cp_manifests_dir.is_dir():
            return
        items: list[tuple[float, str, pathlib.Path]] = []
        for mf in self._cp_manifests_dir.glob("cp_*.json"):
            data = _read_json_safe(mf, None)
            if isinstance(data, dict):
                items.append((float(data.get("created_ts", 0)), str(data.get("trigger") or "manual"), mf))
        if len(items) <= _MAX_CHECKPOINTS_RETAINED:
            return
        # Prefer pruning oldest auto_cmd checkpoints first, then pre_restore, preserving manual ones
        items.sort(key=lambda x: (0 if x[1] == "auto_cmd" else (1 if x[1] == "pre_restore" else 2), x[0]))
        to_remove = len(items) - _MAX_CHECKPOINTS_RETAINED
        for _, _, mf in items[:to_remove]:
            try:
                mf.unlink(missing_ok=True)
            except OSError:
                pass
        self._gc_checkpoint_blobs_locked()

    def create_checkpoint(
        self,
        target_path: str = "",
        label: str = "",
        *,
        trigger: str = "manual",
        max_file_mb: int = 50,
        max_total_mb: int = 350,
        max_files: int = 5000,
    ) -> dict[str, Any]:
        ws = self._active_workspace_root()
        raw_target = str(target_path or "").strip() or "."
        try:
            target_dir = self._resolve_in_workspace(raw_target, workspace_root=ws, allow_root=True)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if not target_dir.is_dir():
            return {"ok": False, "error": f"Checkpoint target is not a directory: {raw_target}"}
        if target_dir == target_dir.parent:
            return {"ok": False, "error": "Refusing whole-drive checkpoint; specify a project or mod subdirectory."}

        max_file_bytes = max(1, int(max_file_mb)) * 1024 * 1024
        max_total_bytes = max(1, int(max_total_mb)) * 1024 * 1024
        max_files_lim = max(10, int(max_files))

        files_map: dict[str, dict[str, Any]] = {}
        skipped_large: list[str] = []
        total_bytes = 0
        new_blob_bytes = 0

        self._cp_blobs_dir.mkdir(parents=True, exist_ok=True)
        self._cp_manifests_dir.mkdir(parents=True, exist_ok=True)

        for root, dirnames, filenames in os.walk(target_dir):
            dirnames[:] = [
                d for d in sorted(dirnames)
                if d not in _CHECKPOINT_IGNORED_DIRS
                and not self._is_sensitive_path(pathlib.Path(root) / d)
            ]
            for fn in sorted(filenames):
                fp = pathlib.Path(root) / fn
                if self._is_sensitive_path(fp) or fp.is_symlink():
                    continue
                try:
                    st = fp.stat()
                except OSError:
                    continue
                rel = self._rel_posix(fp, target_dir)
                if st.st_size > max_file_bytes:
                    skipped_large.append(rel)
                    continue
                if len(files_map) >= max_files_lim:
                    return {
                        "ok": False,
                        "error": f"Directory exceeds {max_files_lim} files limit; snapshot a specific mod/project subfolder instead.",
                        "skipped_reason": f">{max_files_lim} files",
                    }
                if total_bytes + st.st_size > max_total_bytes:
                    return {
                        "ok": False,
                        "error": f"Directory exceeds {max_total_mb} MiB snapshot budget; snapshot a specific mod/project subfolder instead.",
                        "skipped_reason": f">{max_total_mb} MiB",
                    }
                try:
                    raw = fp.read_bytes()
                except OSError:
                    continue
                digest = _sha256_hex(raw)
                blob_p = self._cp_blob_path(digest)
                if not blob_p.is_file():
                    _atomic_write_bytes(blob_p, raw)
                    new_blob_bytes += len(raw)
                files_map[rel] = {
                    "sha256": digest,
                    "size": len(raw),
                    "mtime": st.st_mtime,
                }
                total_bytes += len(raw)

        cp_id = f"cp_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(4)}"
        clean_label = str(label or "").strip()[:120] or (
            f"Auto before cmd ({target_dir.name})" if trigger == "auto_cmd" else f"Snapshot ({target_dir.name})"
        )
        manifest = {
            "checkpoint_id": cp_id,
            "label": clean_label,
            "trigger": str(trigger or "manual"),
            "target_dir": target_dir.as_posix(),
            "created_at": _utc_now_iso(),
            "created_ts": time.time(),
            "file_count": len(files_map),
            "total_bytes": total_bytes,
            "new_blob_bytes": new_blob_bytes,
            "skipped_large_files": skipped_large[:200],
            "skipped_large_count": len(skipped_large),
            "files": files_map,
        }
        with self._lock:
            _atomic_write_json(self._cp_manifests_dir / f"{cp_id}.json", manifest)
            self._prune_old_checkpoints_locked()

        summary = {k: v for k, v in manifest.items() if k != "files"}
        return {"ok": True, **summary}

    def list_checkpoints(self, limit: int = 30) -> list[dict[str, Any]]:
        try:
            lim = max(1, min(int(limit), 100))
        except (TypeError, ValueError):
            lim = 30
        if not self._cp_manifests_dir.is_dir():
            return []
        rows: list[dict[str, Any]] = []
        for mf in self._cp_manifests_dir.glob("cp_*.json"):
            data = _read_json_safe(mf, None)
            if isinstance(data, dict) and data.get("checkpoint_id"):
                rows.append({k: v for k, v in data.items() if k != "files"})
        rows.sort(key=lambda r: float(r.get("created_ts", 0)), reverse=True)
        return rows[:lim]

    def restore_checkpoint(
        self,
        checkpoint_id: str,
        *,
        create_safety_backup: bool = True,
        delete_extra_files: bool = True,
    ) -> dict[str, Any]:
        cid = str(checkpoint_id or "").strip()
        if not _CHECKPOINT_ID_RE.match(cid):
            return {"ok": False, "error": f"Invalid checkpoint_id: {cid}"}
        mf_path = self._cp_manifests_dir / f"{cid}.json"
        manifest = _read_json_safe(mf_path, None)
        if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
            return {"ok": False, "error": f"Checkpoint not found: {cid}"}

        target_raw = str(manifest.get("target_dir") or "").strip()
        ws = self._active_workspace_root()
        try:
            target_dir = self._resolve_in_workspace(target_raw, workspace_root=ws, allow_root=True, allow_nonexistent=True)
        except Exception as exc:
            return {"ok": False, "error": f"Target directory no longer permitted: {exc}"}

        files_map: dict[str, dict[str, Any]] = manifest["files"]
        skipped_large_set = set(str(x) for x in (manifest.get("skipped_large_files") or []))

        # Pre-verify all blobs exist before modifying target_dir
        for rel, fmeta in files_map.items():
            digest = str((fmeta or {}).get("sha256") or "")
            if not digest or not self._cp_blob_path(digest).is_file():
                return {"ok": False, "error": f"Missing blob for {rel} ({digest[:12]}); restore aborted safely."}

        safety_cp_id = ""
        if create_safety_backup and target_dir.is_dir():
            sres = self.create_checkpoint(
                target_path=str(target_dir),
                label=f"Pre-restore safety before {cid}",
                trigger="pre_restore",
                max_file_mb=50,
                max_total_mb=350,
                max_files=5000,
            )
            if sres.get("ok"):
                safety_cp_id = str(sres.get("checkpoint_id") or "")

        target_dir.mkdir(parents=True, exist_ok=True)
        restored_count = 0
        unchanged_count = 0
        deleted_extra_count = 0

        with self._lock:
            # 1) Restore modified or deleted files
            for rel, fmeta in files_map.items():
                dst = self._resolve_in_workspace(rel, workspace_root=target_dir, allow_nonexistent=True, allow_extra_roots=False)
                digest = str(fmeta["sha256"])
                if dst.is_file():
                    try:
                        if _sha256_hex(dst.read_bytes()) == digest:
                            unchanged_count += 1
                            continue
                    except OSError:
                        pass
                blob_bytes = self._cp_blob_path(digest).read_bytes()
                _atomic_write_bytes(dst, blob_bytes)
                restored_count += 1

            # 2) Optionally remove stray files created after checkpoint (never touching skipped large files or ignored/sensitive dirs)
            if delete_extra_files:
                for root, dirnames, filenames in os.walk(target_dir, topdown=False):
                    # Filter ignored dirs
                    rel_root = self._rel_posix(pathlib.Path(root), target_dir)
                    parts = [p for p in rel_root.split("/") if p and p != "."]
                    if any(p in _CHECKPOINT_IGNORED_DIRS for p in parts):
                        continue
                    for fn in filenames:
                        fp = pathlib.Path(root) / fn
                        if self._is_sensitive_path(fp) or fp.is_symlink():
                            continue
                        rel = self._rel_posix(fp, target_dir)
                        if rel in files_map or rel in skipped_large_set:
                            continue
                        try:
                            if fp.stat().st_size > 50 * 1024 * 1024:
                                continue
                            fp.unlink()
                            deleted_extra_count += 1
                        except OSError:
                            pass
                    # Clean up newly emptied subdirectories (not target_dir itself)
                    cur_p = pathlib.Path(root)
                    if cur_p != target_dir:
                        try:
                            if not any(cur_p.iterdir()):
                                cur_p.rmdir()
                        except OSError:
                            pass

        return {
            "ok": True,
            "checkpoint_id": cid,
            "label": str(manifest.get("label") or ""),
            "target_dir": target_dir.as_posix(),
            "restored_count": restored_count,
            "unchanged_count": unchanged_count,
            "deleted_extra_count": deleted_extra_count,
            "safety_checkpoint_id": safety_cp_id,
        }

    def delete_checkpoint(self, checkpoint_id: str) -> dict[str, Any]:
        cid = str(checkpoint_id or "").strip()
        if not _CHECKPOINT_ID_RE.match(cid):
            return {"ok": False, "error": f"Invalid checkpoint_id: {cid}"}
        mf_path = self._cp_manifests_dir / f"{cid}.json"
        if not mf_path.is_file():
            return {"ok": False, "error": f"Checkpoint not found: {cid}"}
        with self._lock:
            mf_path.unlink(missing_ok=True)
            gc_count = self._gc_checkpoint_blobs_locked()
        return {"ok": True, "checkpoint_id": cid, "gc_blobs_removed": gc_count}

    def _tool_create_checkpoint(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        path = str(args.get("path") or "").strip()
        label = str(args.get("label") or "").strip()
        res = self.create_checkpoint(target_path=path, label=label, trigger="mcp_tool")
        if not res.get("ok"):
            return f"Checkpoint failed: {res.get('error')}", [], True, str(res.get("error") or "")
        msg = (
            f"Created checkpoint {res['checkpoint_id']} for {res['target_dir']}:\n"
            f"  label: {res['label']}\n"
            f"  files: {res['file_count']} ({_human_size(int(res['total_bytes']))}, "
            f"new blobs: {_human_size(int(res['new_blob_bytes']))}, skipped >50MiB: {res['skipped_large_count']})"
        )
        return msg, [res["target_dir"]], False, ""

    def _tool_restore_checkpoint(self, args: dict[str, Any]) -> tuple[str, list[str], bool, str]:
        cid = str(args.get("checkpoint_id") or "").strip()
        if not cid:
            cps = self.list_checkpoints(limit=15)
            if not cps:
                return "No checkpoints found.", [], False, ""
            lines = ["Available checkpoints (newest first):"]
            for c in cps:
                lines.append(
                    f"  - {c['checkpoint_id']} [{c.get('trigger')}] {c.get('created_at')} | "
                    f"{c.get('target_dir')} | {c.get('file_count')} files | {c.get('label')}"
                )
            return "\n".join(lines), [], False, ""
        del_extra = bool(args.get("delete_extra_files", True))
        res = self.restore_checkpoint(cid, create_safety_backup=True, delete_extra_files=del_extra)
        if not res.get("ok"):
            return f"Restore failed: {res.get('error')}", [], True, str(res.get("error") or "")
        msg = (
            f"Restored checkpoint {res['checkpoint_id']} ({res['label']}) to {res['target_dir']}:\n"
            f"  restored: {res['restored_count']} | unchanged: {res['unchanged_count']} | "
            f"removed stray files: {res['deleted_extra_count']}\n"
            f"  pre-restore safety checkpoint: {res['safety_checkpoint_id'] or '(none)'}"
        )
        return msg, [res["target_dir"]], False, ""
