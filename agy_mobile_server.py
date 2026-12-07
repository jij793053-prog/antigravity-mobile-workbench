#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antigravity Link Server (Universal Companion Server, 0.0.0.0 : 18795)
Native companion backend for the universal Antigravity Mobile Android APK.
- 100% universal & privacy-safe: ZERO hardcoded personal paths, usernames, or IPs.
- Auto-discovers official `agy` / `agy.exe`, workspace root, LAN & Tailscale IPv4s.
- Effortless pairing via zero-dependency pure-Python SVG QR (`agylink://pair?...`)
  and 6-digit numeric PIN (`POST /api/pair/claim`, rate-limited 10/min).
- Unified view of Desktop Antigravity IDE conversations and Mobile/CLI conversations.
- Real-time WebSocket streaming (thinking/tools/text_delta/deliverables/cancel).
- Safe file upload, workspace file browser, preview/download, and optional QQ Bot bridge.
"""

from __future__ import annotations

import asyncio
import atexit
import base64
import collections
import concurrent.futures
import copy
import ctypes
from datetime import datetime, timezone
import gzip
import hashlib
import html as html_lib
import io
import ipaddress
import json
import math
import mimetypes
import os
import pathlib
import queue
import re
import secrets
import shutil
import socket
import sqlite3
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from typing import Any

from aiohttp import WSMsgType, web

APP_NAME = "Antigravity Link Server"
APP_VERSION = "1.9.13"
APK_FILENAME = "Antigravity-Mobile-Universal-v2.11.apk"
_DEFAULT_APK_VERSION_CODE = 42
DEFAULT_GITHUB_REPO = "jij793053-prog/antigravity-mobile-workbench"
_APK_FALLBACK_FILENAMES: tuple[str, ...] = (
    "Antigravity-Mobile-Universal-v2.10.apk",
    "Antigravity-Mobile-Universal-v2.9.apk",
    "Antigravity-Mobile-Universal-v2.8.apk",
    "Antigravity-Mobile-Universal-v2.7.apk",
    "Antigravity-Mobile-Universal-v2.6.apk",
    "Antigravity-Mobile-Universal-v2.5.apk",
    "Antigravity-Mobile-Universal-v2.4.apk",
    "Antigravity-Mobile-Universal-v2.3.apk",
    "Antigravity-Mobile-Universal-v2.2.apk",
    "Antigravity-Mobile-Universal-v2.1.apk",
    "Antigravity-Mobile-Universal-v2.0.apk",
    "Antigravity-Mobile-Universal-v1.9.apk",
    "Antigravity-Mobile-Universal-v1.8.apk",
    "Antigravity-Mobile-Universal-v1.7.apk",
)

PROJECT_DIR = pathlib.Path(__file__).resolve().parent
WWW_DIR = PROJECT_DIR / "www"
DIST_DIR = PROJECT_DIR / "dist"


def _resolve_current_apk() -> tuple[str, pathlib.Path]:
    """Return `(filename, path)` for the latest built APK (hot-discovers `latest_apk_meta.json`, then falls back to `APK_FILENAME` and `_APK_FALLBACK_FILENAMES`)."""
    meta_path = DIST_DIR / "latest_apk_meta.json"
    try:
        if meta_path.is_file():
            meta_obj = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(meta_obj, dict):
                meta_name = str(meta_obj.get("apk_name") or "").strip()
                if meta_name and _SAFE_APK_NAME_RE.match(meta_name):
                    dist_resolved = DIST_DIR.resolve()
                    meta_apk = DIST_DIR / meta_name
                    if meta_apk.resolve().parent == dist_resolved and meta_apk.is_file():
                        return meta_name, meta_apk
    except (OSError, ValueError, TypeError):
        pass
    primary = DIST_DIR / APK_FILENAME
    if primary.is_file():
        return APK_FILENAME, primary
    for fb_name in _APK_FALLBACK_FILENAMES:
        fb_path = DIST_DIR / fb_name
        if fb_path.is_file():
            return fb_name, fb_path
    return APK_FILENAME, primary
_ENV_CONFIG_FILE = str(os.environ.get("AGY_MOBILE_CONFIG_FILE") or "").strip()
CONFIG_FILE = pathlib.Path(_ENV_CONFIG_FILE).expanduser() if _ENV_CONFIG_FILE else (PROJECT_DIR / "mobile_config.json")
_ENV_PRESERVED_FILE = str(os.environ.get("AGY_MOBILE_PRESERVED_FILE") or "").strip()
PRESERVED_REPLIES_FILE = (
    pathlib.Path(_ENV_PRESERVED_FILE).expanduser()
    if _ENV_PRESERVED_FILE
    else CONFIG_FILE.with_name(".agy_preserved_replies.json")
)


def _resolve_workspace_root() -> pathlib.Path:
    env_ws = str(os.environ.get("AGY_MOBILE_WORKSPACE") or "").strip()
    if env_ws:
        p = pathlib.Path(env_ws).expanduser()
        if p.is_dir():
            return p.resolve()
    if PROJECT_DIR.parent.name.lower() == "projects" and PROJECT_DIR.parent.parent.is_dir():
        return PROJECT_DIR.parent.parent.resolve()
    return pathlib.Path.home().resolve()


def _resolve_upload_dir(ws_root: pathlib.Path) -> pathlib.Path:
    scratch_dir = ws_root / "scratch"
    if scratch_dir.is_dir():
        target = scratch_dir / "agy_mobile_uploads"
    else:
        target = PROJECT_DIR / "uploads"
    target.mkdir(parents=True, exist_ok=True)
    return target


HOME_DIR = pathlib.Path.home()
WORKSPACE_ROOT = _resolve_workspace_root()
UPLOAD_DIR = _resolve_upload_dir(WORKSPACE_ROOT)

DESKTOP_BRAIN = HOME_DIR / ".gemini" / "antigravity" / "brain"
DESKTOP_ANN = HOME_DIR / ".gemini" / "antigravity" / "annotations"
DESKTOP_DAEMON_DIR = HOME_DIR / ".gemini" / "antigravity" / "daemon"
CLI_BRAIN = HOME_DIR / ".gemini" / "antigravity-cli" / "brain"
CLI_CONV = HOME_DIR / ".gemini" / "antigravity-cli" / "conversations"
CLI_ANN = HOME_DIR / ".gemini" / "antigravity-cli" / "annotations"
DSH_HOME = HOME_DIR / ".dsh"
_ENV_DS_DATA_DIR = str(os.environ.get("AGY_DEEPSEEK_DATA_DIR") or "").strip()
DEEPSEEK_BRAIN = pathlib.Path(_ENV_DS_DATA_DIR).expanduser() if _ENV_DS_DATA_DIR else (CLI_BRAIN.parent / "deepseek_brain")

PORT = int(os.environ.get("AGY_MOBILE_PORT", "18795"))
HOST = os.environ.get("AGY_MOBILE_HOST", "0.0.0.0")

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_STEP_IDX_RE = re.compile(r'"step_index"\s*:\s*(\d+)')
_CID_RE = re.compile(r"^[A-Za-z0-9_-]{6,80}$")
_QUEUE_ITEM_ID_RE = re.compile(r"^q_[0-9a-f]{6,24}$")
_SAFE_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_WIN_ABS_PATH_RE = re.compile(r"\b[A-Za-z]:[/\\][^\s\"'<>|()]+")
_UNIX_HOME_PATH_RE = re.compile(r"/(?:Users|home)/[^\s\"'<>|()]+")
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
_LOOPBACK_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?$", re.IGNORECASE)
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_SENSITIVE_NAMES = {
    "agy_env.json", "webui.json", "mobile_config.json", ".agy_preserved_replies.json",
    ".agy_last_quota.json", "plugin_host.json",
    ".env", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "authorized_keys", "known_hosts",
    "credentials", "credentials.json", "credentials.yaml", "credentials.yml",
    "secrets.json", "secrets.yaml", "secrets.yml",
    "oauth.json", "oauth_creds.json", "accounts.json", "auth.json",
    "cookies.json", "storage_state.json", ".credentials.json",
    "login data", "cookies", "history", "web data", "local state",
    "passwd", "shadow", "sam",
}
_SENSITIVE_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".kdbx", ".jks", ".keystore", ".ppk")
_SENSITIVE_SEGS = (
    "/.ssh/", "/.aws/", "/.gnupg/",
    "/.docker/config.json/", "/.kube/config/", "/.config/gh/hosts.yml/",
    "/.dsh/", "/.gemini/antigravity/daemon/", "/.gemini/antigravity-mobile/",
    "/.gemini/antigravity-cli/mobile_ask/",
    "/appdata/roaming/", "/appdata/local/",
    "/etc/passwd/", "/etc/shadow/", "/proc/",
)
_SAFE_OPEN_EXTS = frozenset({
    ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
    ".mp4", ".mp3", ".wav", ".docx", ".xlsx", ".pptx", ".txt", ".log",
})

MODEL_GROUPS: list[dict[str, Any]] = [
    {
        "group": "Orchestrator 智能编排（搭配模式）",
        "tag": "自动路由",
        "brand": "orchestrator",
        "provider": "antigravity",
        "models": [
            {
                "id": "gemini-pro-orchestrator-neon",
                "label": "Orchestrator · Neon",
                "desc": "编排 + 旗舰 Neon 深度搭配",
                "brand": "orchestrator",
                "provider": "antigravity",
                "family": "orchestrator",
                "family_label": "Orchestrator 智能编排",
                "tier_label": "Neon",
                "thinking_level": "",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-pro-orchestrator",
                "label": "Orchestrator · Carbon",
                "desc": "编排 + 高智 Carbon 均衡搭配",
                "brand": "orchestrator",
                "provider": "antigravity",
                "family": "orchestrator",
                "family_label": "Orchestrator 智能编排",
                "tier_label": "Carbon",
                "thinking_level": "",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-pro-orchestrator-argon",
                "label": "Orchestrator · Argon",
                "desc": "编排 + 极速 Argon 省额搭配",
                "brand": "orchestrator",
                "provider": "antigravity",
                "family": "orchestrator",
                "family_label": "Orchestrator 智能编排",
                "tier_label": "Argon",
                "thinking_level": "",
                "supports_vision": True,
                "context_window": 512000,
            },
        ],
    },
    {
        "group": "Gemini 4 Neon",
        "tag": "",
        "brand": "gemini",
        "provider": "antigravity",
        "models": [
            {
                "id": "gemini-4-neon-xhigh",
                "label": "Neon XHigh",
                "desc": "最高深度推理",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-neon",
                "family_label": "Gemini 4 Neon",
                "thinking_level": "xhigh",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-4-neon-high",
                "label": "Neon High",
                "desc": "高强工程/架构",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-neon",
                "family_label": "Gemini 4 Neon",
                "thinking_level": "high",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-4-neon-medium",
                "label": "Neon Medium",
                "desc": "均衡推荐",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-neon",
                "family_label": "Gemini 4 Neon",
                "thinking_level": "medium",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-4-neon-low",
                "label": "Neon Low",
                "desc": "极速高智商",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-neon",
                "family_label": "Gemini 4 Neon",
                "thinking_level": "low",
                "supports_vision": True,
                "context_window": 512000,
            },
        ],
    },
    {
        "group": "Gemini 4 Hydrogen",
        "tag": "",
        "brand": "gemini",
        "provider": "antigravity",
        "models": [
            {
                "id": "gemini-4-hydrogen-xhigh",
                "label": "Hydrogen XHigh",
                "desc": "深度推理",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-hydrogen",
                "family_label": "Gemini 4 Hydrogen",
                "thinking_level": "xhigh",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-4-hydrogen-high",
                "label": "Hydrogen High",
                "desc": "主力编程",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-hydrogen",
                "family_label": "Gemini 4 Hydrogen",
                "thinking_level": "high",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-4-hydrogen-medium",
                "label": "Hydrogen Medium",
                "desc": "日常任务",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-hydrogen",
                "family_label": "Gemini 4 Hydrogen",
                "thinking_level": "medium",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-4-hydrogen-low",
                "label": "Hydrogen Low",
                "desc": "轻量快速",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-hydrogen",
                "family_label": "Gemini 4 Hydrogen",
                "thinking_level": "low",
                "supports_vision": True,
                "context_window": 512000,
            },
        ],
    },
    {
        "group": "Gemini 4 Carbon",
        "tag": "",
        "brand": "gemini",
        "provider": "antigravity",
        "models": [
            {
                "id": "gemini-4-carbon-high",
                "label": "Carbon High",
                "desc": "强推理",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-carbon",
                "family_label": "Gemini 4 Carbon",
                "thinking_level": "high",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-4-carbon-medium",
                "label": "Carbon Medium",
                "desc": "均衡",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-carbon",
                "family_label": "Gemini 4 Carbon",
                "thinking_level": "medium",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-4-carbon-low",
                "label": "Carbon Low",
                "desc": "轻快",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-carbon",
                "family_label": "Gemini 4 Carbon",
                "thinking_level": "low",
                "supports_vision": True,
                "context_window": 512000,
            },
        ],
    },
    {
        "group": "Gemini 4 Argon & 3.8 Flash",
        "tag": "",
        "brand": "gemini",
        "provider": "antigravity",
        "models": [
            {
                "id": "gemini-4-argon-high",
                "label": "Argon High",
                "desc": "快速编码",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-argon",
                "family_label": "Gemini 4 Argon",
                "thinking_level": "high",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-4-argon-medium",
                "label": "Argon Medium",
                "desc": "标准",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-argon",
                "family_label": "Gemini 4 Argon",
                "thinking_level": "medium",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-4-argon-low",
                "label": "Argon Low",
                "desc": "极速轻量",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-4-argon",
                "family_label": "Gemini 4 Argon",
                "thinking_level": "low",
                "supports_vision": True,
                "context_window": 512000,
            },
            {
                "id": "gemini-3.8-flash-high",
                "label": "3.8 Flash High",
                "desc": "闪电响应",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-3.8-flash",
                "family_label": "Gemini 3.8 Flash",
                "thinking_level": "high",
                "supports_vision": True,
                "context_window": 256000,
            },
            {
                "id": "gemini-3.8-flash-medium",
                "label": "3.8 Flash Medium",
                "desc": "省额日常",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-3.8-flash",
                "family_label": "Gemini 3.8 Flash",
                "thinking_level": "medium",
                "supports_vision": True,
                "context_window": 256000,
            },
            {
                "id": "gemini-3.8-flash-low",
                "label": "3.8 Flash Low",
                "desc": "超轻极快",
                "brand": "gemini",
                "provider": "antigravity",
                "family": "gemini-3.8-flash",
                "family_label": "Gemini 3.8 Flash",
                "thinking_level": "low",
                "supports_vision": True,
                "context_window": 256000,
            },
        ],
    },
    {
        "group": "Claude 5.5 & 开源",
        "tag": "",
        "brand": "claude",
        "provider": "antigravity",
        "models": [
            {
                "id": "claude-opus-5-5-high",
                "label": "Opus 5.5 High",
                "desc": "复杂架构",
                "brand": "claude",
                "provider": "antigravity",
                "family": "claude-opus-5-5",
                "family_label": "Claude Opus 5.5",
                "thinking_level": "high",
                "supports_vision": True,
                "context_window": 256000,
            },
            {
                "id": "claude-opus-5-5-medium",
                "label": "Opus 5.5 Medium",
                "desc": "精致代码",
                "brand": "claude",
                "provider": "antigravity",
                "family": "claude-opus-5-5",
                "family_label": "Claude Opus 5.5",
                "thinking_level": "medium",
                "supports_vision": True,
                "context_window": 256000,
            },
            {
                "id": "claude-opus-5-5-low",
                "label": "Opus 5.5 Low",
                "desc": "轻快旗舰",
                "brand": "claude",
                "provider": "antigravity",
                "family": "claude-opus-5-5",
                "family_label": "Claude Opus 5.5",
                "thinking_level": "low",
                "supports_vision": True,
                "context_window": 256000,
            },
            {
                "id": "claude-sonnet-5-5-high",
                "label": "Sonnet 5.5 High",
                "desc": "高效开发",
                "brand": "claude",
                "provider": "antigravity",
                "family": "claude-sonnet-5-5",
                "family_label": "Claude Sonnet 5.5",
                "thinking_level": "high",
                "supports_vision": True,
                "context_window": 256000,
            },
            {
                "id": "claude-sonnet-5-5-medium",
                "label": "Sonnet 5.5 Medium",
                "desc": "日常首选",
                "brand": "claude",
                "provider": "antigravity",
                "family": "claude-sonnet-5-5",
                "family_label": "Claude Sonnet 5.5",
                "thinking_level": "medium",
                "supports_vision": True,
                "context_window": 256000,
            },
            {
                "id": "claude-sonnet-5-5-low",
                "label": "Sonnet 5.5 Low",
                "desc": "轻量快速",
                "brand": "claude",
                "provider": "antigravity",
                "family": "claude-sonnet-5-5",
                "family_label": "Claude Sonnet 5.5",
                "thinking_level": "low",
                "supports_vision": True,
                "context_window": 256000,
            },
            {
                "id": "gpt-oss-120b-medium",
                "label": "GPT-OSS 120B",
                "desc": "开源大模型",
                "brand": "openai",
                "provider": "antigravity",
                "family": "",
                "family_label": "",
                "thinking_level": "",
                "supports_vision": False,
                "context_window": 80000,
            },
        ],
    },
    {
        "group": "DeepSeek V4.1 & V4 Pro",
        "tag": "官方直连",
        "brand": "deepseek",
        "provider": "deepseek",
        "models": [
            {
                "id": "deepseek-v4-pro-max",
                "label": "V4 Pro Max",
                "desc": "极限深度推理 · 1M 上下文",
                "brand": "deepseek",
                "provider": "deepseek",
                "family": "deepseek-v4-pro",
                "family_label": "DeepSeek V4 Pro",
                "thinking_level": "max",
                "supports_vision": False,
                "context_window": 1048576,
                "wire_model": "deepseek-v4-pro",
                "reasoning_effort": "max",
            },
            {
                "id": "deepseek-v4-pro-high",
                "label": "V4 Pro High",
                "desc": "旗舰工程推理 · 默认推荐",
                "brand": "deepseek",
                "provider": "deepseek",
                "family": "deepseek-v4-pro",
                "family_label": "DeepSeek V4 Pro",
                "thinking_level": "high",
                "supports_vision": False,
                "context_window": 1048576,
                "wire_model": "deepseek-v4-pro",
                "reasoning_effort": "high",
            },
            {
                "id": "deepseek-v4-pro-low",
                "label": "V4 Pro Low",
                "desc": "轻量快速思考",
                "brand": "deepseek",
                "provider": "deepseek",
                "family": "deepseek-v4-pro",
                "family_label": "DeepSeek V4 Pro",
                "thinking_level": "low",
                "supports_vision": False,
                "context_window": 1048576,
                "wire_model": "deepseek-v4-pro",
                "reasoning_effort": "low",
            },
            {
                "id": "deepseek-v4-pro-off",
                "label": "V4 Pro 关闭思考",
                "desc": "关闭思维链 · 直出回复",
                "brand": "deepseek",
                "provider": "deepseek",
                "family": "deepseek-v4-pro",
                "family_label": "DeepSeek V4 Pro",
                "thinking_level": "off",
                "supports_vision": False,
                "context_window": 1048576,
                "wire_model": "deepseek-v4-pro",
                "reasoning_effort": "off",
            },
            {
                "id": "deepseek-flash-max",
                "label": "V4.1 Flash Max",
                "desc": "深度思考 · 原生识图 · 1M",
                "brand": "deepseek",
                "provider": "deepseek",
                "family": "deepseek-flash",
                "family_label": "DeepSeek V4.1 Flash",
                "thinking_level": "max",
                "supports_vision": True,
                "context_window": 1048576,
                "wire_model": "deepseek-flash",
                "reasoning_effort": "max",
            },
            {
                "id": "deepseek-flash-high",
                "label": "V4.1 Flash High",
                "desc": "均衡主力 · 原生识图",
                "brand": "deepseek",
                "provider": "deepseek",
                "family": "deepseek-flash",
                "family_label": "DeepSeek V4.1 Flash",
                "thinking_level": "high",
                "supports_vision": True,
                "context_window": 1048576,
                "wire_model": "deepseek-flash",
                "reasoning_effort": "high",
            },
            {
                "id": "deepseek-flash-low",
                "label": "V4.1 Flash Low",
                "desc": "低延迟快思 · 原生识图",
                "brand": "deepseek",
                "provider": "deepseek",
                "family": "deepseek-flash",
                "family_label": "DeepSeek V4.1 Flash",
                "thinking_level": "low",
                "supports_vision": True,
                "context_window": 1048576,
                "wire_model": "deepseek-flash",
                "reasoning_effort": "low",
            },
            {
                "id": "deepseek-flash-off",
                "label": "V4.1 Flash 关闭思考",
                "desc": "极速直出 · 原生识图",
                "brand": "deepseek",
                "provider": "deepseek",
                "family": "deepseek-flash",
                "family_label": "DeepSeek V4.1 Flash",
                "thinking_level": "off",
                "supports_vision": True,
                "context_window": 1048576,
                "wire_model": "deepseek-flash",
                "reasoning_effort": "off",
            },
        ],
    },
]

_KNOWN_MODEL_IDS: frozenset[str] = frozenset(
    str(m.get("id") or "")
    for g in MODEL_GROUPS
    for m in (g.get("models") or [])
    if m.get("id")
)

# Official Antigravity Orchestrator model roles (mirrors Mendel `orchestrator-model-roles`
# verified in local `agy` CLI & Desktop Hub: Planners = Neon/Carbon/Argon/Opus 5.5,
# Executors = Hydrogen/Sonnet 5.5; `gemini-3.8-flash-*` is standalone-only and retiring).
_ORCHESTRATOR_DEFAULT_PLANNER = "gemini-4-neon-high"
_ORCHESTRATOR_DEFAULT_EXECUTOR = "gemini-4-hydrogen-high"
_ORCHESTRATOR_PLANNER_FAMILIES: tuple[str, ...] = (
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-4-argon",
    "claude-opus-5-5",
)
_ORCHESTRATOR_EXECUTOR_FAMILIES: tuple[str, ...] = (
    "gemini-4-hydrogen",
    "claude-sonnet-5-5",
)
_ORCHESTRATOR_PRESET_BASE_BY_FAMILY: dict[str, str] = {
    "gemini-4-neon": "gemini-pro-orchestrator-neon",
    "gemini-4-carbon": "gemini-pro-orchestrator",
    "gemini-4-argon": "gemini-pro-orchestrator-argon",
    "claude-opus-5-5": "gemini-pro-orchestrator-neon",
}
_ORCHESTRATOR_PRESET_DEFAULT_PLANNER: dict[str, str] = {
    "gemini-pro-orchestrator-neon": "gemini-4-neon-high",
    "gemini-pro-orchestrator": "gemini-4-carbon-high",
    "gemini-pro-orchestrator-argon": "gemini-4-argon-high",
}
_ORCHESTRATOR_FAMILY_META: dict[str, tuple[str, str]] = {
    "gemini-4-neon": ("Gemini 4 Neon", "gemini"),
    "gemini-4-carbon": ("Gemini 4 Carbon", "gemini"),
    "gemini-4-argon": ("Gemini 4 Argon", "gemini"),
    "claude-opus-5-5": ("Claude Opus 5.5", "claude"),
    "gemini-4-hydrogen": ("Gemini 4 Hydrogen", "gemini"),
    "claude-sonnet-5-5": ("Claude Sonnet 5.5", "claude"),
}
_ORCHESTRATOR_PLANNER_MODEL_IDS: frozenset[str] = frozenset(
    str(m.get("id") or "")
    for g in MODEL_GROUPS
    for m in (g.get("models") or [])
    if str(m.get("family") or "") in _ORCHESTRATOR_PLANNER_FAMILIES and m.get("id")
)
_ORCHESTRATOR_EXECUTOR_MODEL_IDS: frozenset[str] = frozenset(
    str(m.get("id") or "")
    for g in MODEL_GROUPS
    for m in (g.get("models") or [])
    if str(m.get("family") or "") in _ORCHESTRATOR_EXECUTOR_FAMILIES and m.get("id")
)


def _is_orchestrator_model(model_id: str) -> bool:
    return "orchestrator" in str(model_id or "").strip().lower()


def _is_valid_orchestrator_role_model(model_id: str, role: str) -> bool:
    mid = str(model_id or "").strip()
    if not mid:
        return True
    if not _is_valid_model_id(mid):
        return False
    low = mid.lower()
    if role == "planner":
        if mid in _ORCHESTRATOR_PLANNER_MODEL_IDS:
            return True
        return any(low.startswith(f"{fam}-") for fam in _ORCHESTRATOR_PLANNER_FAMILIES)
    if role == "executor":
        if mid in _ORCHESTRATOR_EXECUTOR_MODEL_IDS:
            return True
        return any(low.startswith(f"{fam}-") for fam in _ORCHESTRATOR_EXECUTOR_FAMILIES)
    return False


def _resolve_orchestrator_base_model(
    eff_model: str,
    planner_id: str = "",
    available_ids: set[str] | None = None,
) -> str:
    cur = str(eff_model or "").strip()
    p = str(planner_id or "").strip().lower()
    preferred = ""
    if p:
        for fam, base_id in _ORCHESTRATOR_PRESET_BASE_BY_FAMILY.items():
            if p == fam or p.startswith(f"{fam}-"):
                preferred = base_id
                break
    if not preferred:
        preferred = cur if _is_orchestrator_model(cur) else "gemini-pro-orchestrator-neon"
    avail = available_ids or set()
    if avail:
        if preferred in avail:
            return preferred
        if _is_orchestrator_model(cur) and cur in avail:
            return cur
        for cand in (
            "gemini-pro-orchestrator-neon",
            "gemini-pro-orchestrator",
            "gemini-pro-orchestrator-argon",
        ):
            if cand in avail:
                return cand
        for cand in sorted(avail):
            if _is_orchestrator_model(cand):
                return cand
    return preferred


def _resolve_effective_orchestrator_pairing(
    eff_model: str,
    planner_id: str = "",
    executor_id: str = "",
    available_ids: set[str] | None = None,
) -> tuple[str, str, str, str]:
    """Resolve Orchestrator base model, effective planner/executor IDs, and inline `--settings` JSON.

    Returns `(base_model, resolved_planner, resolved_executor, settings_json)`.
    When `eff_model` is not an Orchestrator model, or neither custom planner nor custom executor
    is active, `settings_json` is empty so standard preset/ACP routing remains untouched.
    """
    cur = str(eff_model or "").strip()
    if not _is_orchestrator_model(cur):
        return cur, "", "", ""
    p = str(planner_id or "").strip()
    e = str(executor_id or "").strip()
    if not p and not e:
        return cur, "", "", ""
    base_model = _resolve_orchestrator_base_model(cur, p, available_ids=available_ids)
    eff_p = p or _ORCHESTRATOR_PRESET_DEFAULT_PLANNER.get(base_model, _ORCHESTRATOR_DEFAULT_PLANNER)
    eff_e = e or _ORCHESTRATOR_DEFAULT_EXECUTOR
    settings_json = json.dumps(
        {"orchestrator": {"planner": eff_p, "executor": eff_e}},
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return base_model, eff_p, eff_e, settings_json


def _build_cli_chat_cmd(
    agy_bin: str,
    full_prompt: str,
    eff_model: str,
    resume_cli_cid: str = "",
    settings_json: str = "",
) -> list[str]:
    """Build exact `agy -p` argv, passing `--settings` when custom Orchestrator pairing is active."""
    cmd = [
        agy_bin,
        "-p", full_prompt,
        "--model", eff_model,
        "--dangerously-skip-permissions",
        "--output-format", "stream-json",
    ]
    if settings_json:
        cmd.extend(["--settings", settings_json])
    if resume_cli_cid:
        cmd.extend(["--conversation", resume_cli_cid])
    return cmd


def _build_orchestrator_role_families(
    family_ids: tuple[str, ...],
    avail_set: set[str],
    hub_models: list[dict[str, Any]] | None = None,
    include_base_orch: bool = False,
) -> list[dict[str, Any]]:
    by_fam: dict[str, list[dict[str, Any]]] = {fid: [] for fid in family_ids}
    seen_ids: set[str] = set()
    for grp in MODEL_GROUPS:
        for m in (grp.get("models") or []):
            fid = str(m.get("family") or "").strip()
            mid = str(m.get("id") or "").strip()
            if fid not in by_fam or not mid or mid in seen_ids:
                continue
            seen_ids.add(mid)
            by_fam[fid].append({
                "id": mid,
                "label": str(m.get("label") or _format_model_display_label(mid)),
                "desc": str(m.get("desc") or ""),
                "thinking_level": str(m.get("thinking_level") or ""),
                "brand": str(m.get("brand") or _ORCHESTRATOR_FAMILY_META.get(fid, ("", "gemini"))[1]),
                "available": (mid in avail_set) if avail_set else True,
            })

    # Dynamically include any newly added Hub model belonging to an official role family
    for hm in (hub_models or []):
        if not isinstance(hm, dict):
            continue
        hid = str(hm.get("id") or "").strip()
        if not hid or hid in seen_ids:
            continue
        low = hid.lower()
        for fid in family_ids:
            if low.startswith(f"{fid}-"):
                seen_ids.add(hid)
                suffix = low[len(fid) + 1 :]
                tl = suffix if suffix in ("low", "medium", "high", "xhigh", "max") else ""
                _, brand = _ORCHESTRATOR_FAMILY_META.get(fid, (fid, "gemini"))
                by_fam[fid].append({
                    "id": hid,
                    "label": str(hm.get("label") or _format_model_display_label(hid)),
                    "desc": "",
                    "thinking_level": tl,
                    "brand": brand,
                    "available": (hid in avail_set) if avail_set else True,
                })
                break

    has_any_avail = bool(avail_set) and any(
        bool(item.get("available"))
        for items in by_fam.values()
        for item in items
    )

    families_out: list[dict[str, Any]] = []
    for fid in family_ids:
        items = by_fam.get(fid) or []
        if has_any_avail:
            items = [dict(it) for it in items if it.get("available")]
        else:
            items = [dict(it) for it in items]
        if not items:
            continue
        fam_label, fam_brand = _ORCHESTRATOR_FAMILY_META.get(fid, (fid, "gemini"))
        entry: dict[str, Any] = {
            "id": fid,
            "label": fam_label,
            "brand": fam_brand,
            "available": any(bool(it.get("available")) for it in items),
            "models": items,
        }
        if include_base_orch:
            entry["base_orchestrator_id"] = _ORCHESTRATOR_PRESET_BASE_BY_FAMILY.get(fid, "gemini-pro-orchestrator-neon")
        families_out.append(entry)
    return families_out


def _build_orchestrator_config_payload(
    cfg: dict[str, Any],
    avail_set: set[str],
    hub_models: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw_p = str(cfg.get("orchestrator_planner") or "").strip()
    raw_e = str(cfg.get("orchestrator_executor") or "").strip()
    sel_p = raw_p if _is_valid_orchestrator_role_model(raw_p, "planner") else ""
    sel_e = raw_e if _is_valid_orchestrator_role_model(raw_e, "executor") else ""
    orch_enabled = (not avail_set) or any(_is_orchestrator_model(mid) for mid in avail_set)
    return {
        "enabled": bool(orch_enabled),
        "default_planner": _ORCHESTRATOR_DEFAULT_PLANNER,
        "default_executor": _ORCHESTRATOR_DEFAULT_EXECUTOR,
        "selected_planner": sel_p,
        "selected_executor": sel_e,
        "preset_planners": dict(_ORCHESTRATOR_PRESET_DEFAULT_PLANNER),
        "planner_families": _build_orchestrator_role_families(
            _ORCHESTRATOR_PLANNER_FAMILIES,
            avail_set,
            hub_models=hub_models,
            include_base_orch=True,
        ),
        "executor_families": _build_orchestrator_role_families(
            _ORCHESTRATOR_EXECUTOR_FAMILIES,
            avail_set,
            hub_models=hub_models,
            include_base_orch=False,
        ),
        "standalone_only_families": ["gemini-3.8-flash"],
    }

_CONFIG_LOCK = threading.Lock()
_ACTIVE_RUNS_LOCK = threading.Lock()
_ACTIVE_RUNS: dict[str, dict[str, Any]] = {}
_CONV_QUEUES_LOCK = threading.Lock()
_CONV_QUEUES: dict[str, list[dict[str, Any]]] = {}
_CONV_QUEUE_MAX = 20
_DRAINING_CIDS: set[str] = set()
_STARTING_CIDS: dict[str, dict[str, Any]] = {}
_RECENT_STARTED_QIDS: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
_RECENT_STARTED_QIDS_MAX = 128
_RECENT_CLIENT_MSG_IDS: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
_RECENT_CLIENT_MSG_IDS_MAX = 128
_PENDING_SPAWNS: int = 0
_MAX_CONCURRENT_RUNS = 4


def _parse_env_timeout_sec(env_key: str, default_val: float, *, min_val: float = 10.0) -> float:
    raw = str(os.environ.get(env_key) or "").strip()
    if not raw:
        return default_val
    try:
        val = float(raw)
        if math.isfinite(val) and val >= min_val:
            return val
    except ValueError:
        pass
    return default_val


# Activity-aware run timeout ceilings (replaces legacy fixed 1800s kill):
# - Standard turns: 2h max (`AGY_RUN_MAX_TIMEOUT_SEC`)
# - /swarm multi-agent runs: 4h max (`AGY_RUN_SWARM_MAX_TIMEOUT_SEC`)
# - True hung-run detection: 45m of zero stdout/stderr/transcript/swarm-board activity (`AGY_RUN_IDLE_TIMEOUT_SEC`)
AGY_RUN_MAX_TIMEOUT_SEC = _parse_env_timeout_sec("AGY_RUN_MAX_TIMEOUT_SEC", 7200.0, min_val=60.0)
AGY_RUN_SWARM_MAX_TIMEOUT_SEC = _parse_env_timeout_sec(
    "AGY_RUN_SWARM_MAX_TIMEOUT_SEC",
    max(14400.0, AGY_RUN_MAX_TIMEOUT_SEC),
    min_val=60.0,
)
AGY_RUN_IDLE_TIMEOUT_SEC = _parse_env_timeout_sec("AGY_RUN_IDLE_TIMEOUT_SEC", 2700.0, min_val=30.0)
AGY_RUN_WATCHDOG_POLL_SEC = _parse_env_timeout_sec("AGY_RUN_WATCHDOG_POLL_SEC", 5.0, min_val=0.05)

_WS_CLIENTS: set[web.WebSocketResponse] = set()
_MAX_WS_CLIENTS = 32
_LOOP: asyncio.AbstractEventLoop | None = None

_VALID_PERMISSION_MODES = ("auto", "ask", "bypass")
_MOBILE_ASK_PROFILE_NAME = "mobile_ask_profile"
_INTERACTION_ID_RE = re.compile(r"^int_[0-9a-f]{6,32}$")
_VALID_PERM_DECISIONS = ("allow_once", "allow_always", "reject_once", "reject_always", "cancel")
_PENDING_INTERACTIONS_LOCK = threading.Lock()
_PENDING_INTERACTIONS: dict[str, dict[str, Any]] = {}

_PAIR_PIN_LOCK = threading.Lock()
_RUNTIME_PAIR_PIN: str = ""
_RUNTIME_PAIR_PIN_CREATED_AT: float = 0.0
_PAIR_PIN_FAIL_COUNT: int = 0
_PAIR_PIN_TTL_SEC = 600.0
_PAIR_PIN_MAX_GLOBAL_FAILS = 15

_CLAIM_RATE_LOCK = threading.Lock()
_CLAIM_ATTEMPTS: collections.OrderedDict[str, collections.deque[float]] = collections.OrderedDict()
_CLAIM_LIMIT_PER_MIN = 10
_CLAIM_MAX_KEYS = 4096

_TUNNEL_LOCK = threading.Lock()
_TUNNEL_STOP_EVT = threading.Event()
_TUNNEL_GEN: int = 0
_TUNNEL_THREAD: threading.Thread | None = None
_TUNNEL_STATE: dict[str, Any] = {
    "enabled": True,
    "mode": "quick",
    "status": "disabled",
    "url": "",
    "error": "",
    "bin": "",
    "started_at": 0.0,
    "metrics_port": 0,
    "external_pid": 0,
    "ready_connections": 0,
    "last_healthy_at": 0.0,
    "unhealthy_streak": 0,
    "auto_heals": 0,
    "last_heal_at": 0.0,
    "proc": None,
}
_CF_QUICK_URL_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
_TAILSCALE_FUNNEL_CACHE_LOCK = threading.Lock()
_TAILSCALE_FUNNEL_CACHE: tuple[float, str] = (0.0, "")

_USAGE_CACHE_LOCK = threading.Lock()
_USAGE_FILE_CACHE: collections.OrderedDict[
    str, tuple[int, int, list[tuple[float, str, int, int, int]], int, dict[str, Any]]
] = collections.OrderedDict()
_USAGE_CACHE_MAX = 16384
_USAGE_GLOBAL_CACHE_LOCK = threading.Lock()
_USAGE_GLOBAL_CACHE: tuple[float, dict[str, Any]] | None = None
_USAGE_GLOBAL_TTL_SEC = 15.0

_CTX_CACHE_LOCK = threading.Lock()
_CTX_FILE_CACHE: dict[str, tuple[int, int, dict[str, Any] | None]] = {}
_CTX_CACHE_MAX = 512

_LIVE_CTX_CACHE_LOCK = threading.Lock()
_LIVE_CTX_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_LIVE_CTX_CACHE_TTL_SEC = 3.0
_LIVE_CTX_NEG_BACKOFF_SEC = 20.0
_LIVE_CTX_UNREACHABLE_UNTIL: float = 0.0
_LIVE_CTX_REFRESHING_CIDS: set[str] = set()
_LIVE_CTX_CACHE_MAX = 256

_SWARM_ACTION_CACHE_LOCK = threading.Lock()
_SWARM_ACTION_CACHE: dict[str, tuple[int, int, str]] = {}
_SWARM_ACTION_CACHE_MAX = 512

_SWARM_STATUS_CACHE_LOCK = threading.Lock()
# (cid, include_board, board_limit, board_since) -> (sig_tuple, rev_str, body_bytes, gz_bytes_or_None)
_SWARM_STATUS_CACHE: collections.OrderedDict[
    tuple[str, bool, int, int], tuple[tuple[Any, ...], str, bytes, bytes | None]
] = collections.OrderedDict()
_SWARM_STATUS_CACHE_MAX = 48

_CONFIG_CACHE: tuple[str, int, int, dict[str, Any]] | None = None

_PBTXT_TITLE_CACHE_LOCK = threading.Lock()
_PBTXT_TITLE_CACHE: dict[str, tuple[int, int, str]] = {}
_PBTXT_TITLE_CACHE_MAX = 8192

_ANN_INDEX_CACHE_LOCK = threading.Lock()
# ann_dir_posix -> (mono_ts, dir_mtime_ns, {cid: (file_posix, mtime_ns, size)})
_ANN_INDEX_CACHE: dict[str, tuple[float, int, dict[str, tuple[str, int, int]]]] = {}
_ANN_INDEX_TTL_SEC = 1.5

_ALLOWED_ROOTS_CACHE_LOCK = threading.Lock()
_ALLOWED_ROOTS_CACHE: tuple[float, tuple[Any, ...], tuple[pathlib.Path, ...]] | None = None
_PREVIEW_ALLOWED_ROOTS_CACHE: tuple[float, tuple[Any, ...], tuple[pathlib.Path, ...]] | None = None
_ALLOWED_ROOTS_TTL_SEC = 15.0

_AGY_BIN_CACHE_LOCK = threading.Lock()
_AGY_BIN_CACHE: tuple[float, str, str] | None = None
_AGY_BIN_CACHE_TTL_SEC = 30.0

_LAN_ADDR_CACHE_LOCK = threading.Lock()
_LAN_ADDR_CACHE: tuple[float, list[dict[str, str]]] = (0.0, [])
_LAN_ADDR_TTL_SEC = 30.0
_LAN_ADDR_REFRESHING: bool = False

_TRANSCRIPT_DETAIL_CACHE_LOCK = threading.Lock()
# (tf_posix, source) -> (sig_tuple, parsed_dict)
_TRANSCRIPT_DETAIL_CACHE: collections.OrderedDict[tuple[str, str], tuple[tuple[Any, ...], dict[str, Any]]] = collections.OrderedDict()
_TRANSCRIPT_DETAIL_CACHE_MAX = 64

_JSON_FILE_CACHE_LOCK = threading.Lock()
_JSON_FILE_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}
_JSON_FILE_CACHE_MAX = 256

_SWARM_BOARD_CACHE_LOCK = threading.Lock()
_SWARM_BOARD_CACHE: collections.OrderedDict[
    str,
    tuple[int, int, int, list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, str]],
] = collections.OrderedDict()
_SWARM_BOARD_CACHE_MAX = 64

_GZIP_CACHE_LOCK = threading.Lock()
_GZIP_CACHE: collections.OrderedDict[tuple[str, bool], bytes] = collections.OrderedDict()
_GZIP_CACHE_MAX = 64

_STATIC_GZIP_CACHE_LOCK = threading.Lock()
# (path_posix, mtime_ns, size) -> (raw_bytes, gz_bytes_or_None)
_STATIC_GZIP_CACHE: collections.OrderedDict[tuple[str, int, int], tuple[bytes, bytes | None]] = collections.OrderedDict()
_STATIC_GZIP_CACHE_MAX = 32
_STATIC_COMPRESSIBLE_EXTS = frozenset({".html", ".htm", ".css", ".js", ".mjs", ".json", ".svg", ".webmanifest"})

_DELIV_CACHE_LOCK = threading.Lock()
# key -> (monotonic_ts, deliverables_list)
_DELIV_CACHE: collections.OrderedDict[tuple[Any, ...], tuple[float, list[dict[str, Any]]]] = collections.OrderedDict()
_DELIV_CACHE_MAX = 256
_DELIV_CACHE_TTL_SEC = 2.0


# ---------------------------------------------------------------------------
# Pure-Python ISO/IEC 18004 QR Code Encoder (Versions 1-10, Byte Mode) + SVG
# ---------------------------------------------------------------------------

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_gf_x = 1
for _gf_i in range(255):
    _GF_EXP[_gf_i] = _gf_x
    _GF_LOG[_gf_x] = _gf_i
    _gf_x <<= 1
    if _gf_x & 0x100:
        _gf_x ^= 0x11D
for _gf_i in range(255, 512):
    _GF_EXP[_gf_i] = _GF_EXP[_gf_i - 255]

_QR_ALIGN_POS: dict[int, list[int]] = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}

# (ecc_per_block, g1_blocks, g1_data_cw, g2_blocks, g2_data_cw)
_QR_RS_SPEC: dict[str, dict[int, tuple[int, int, int, int, int]]] = {
    "M": {
        1: (10, 1, 16, 0, 0),
        2: (16, 1, 28, 0, 0),
        3: (26, 1, 44, 0, 0),
        4: (18, 2, 32, 0, 0),
        5: (24, 2, 43, 0, 0),
        6: (16, 4, 27, 0, 0),
        7: (18, 4, 31, 0, 0),
        8: (22, 2, 38, 2, 39),
        9: (22, 3, 36, 2, 37),
        10: (26, 4, 43, 1, 44),
    },
    "L": {
        1: (7, 1, 19, 0, 0),
        2: (10, 1, 34, 0, 0),
        3: (15, 1, 55, 0, 0),
        4: (20, 1, 80, 0, 0),
        5: (26, 1, 108, 0, 0),
        6: (18, 2, 68, 0, 0),
        7: (20, 2, 78, 0, 0),
        8: (24, 2, 97, 0, 0),
        9: (30, 2, 116, 0, 0),
        10: (18, 2, 68, 2, 69),
    },
}

_QR_EC_FORMAT_BITS = {"L": 0b01, "M": 0b00, "Q": 0b11, "H": 0b10}


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_remainder(data: list[int], degree: int) -> list[int]:
    gen = _rs_generator(degree)
    rem = [0] * degree
    for b in data:
        factor = b ^ rem[0]
        rem = rem[1:] + [0]
        if factor:
            for j in range(degree):
                rem[j] ^= _gf_mul(gen[j + 1], factor)
    return rem


def _qr_format_bits(ec_level: str, mask_id: int) -> int:
    data = (_QR_EC_FORMAT_BITS[ec_level] << 3) | mask_id
    rem = data << 10
    for i in range(4, -1, -1):
        if (rem >> (i + 10)) & 1:
            rem ^= 0x537 << i
    return ((data << 10) | rem) ^ 0x5412


def _qr_version_bits(version: int) -> int:
    rem = version << 12
    for i in range(5, -1, -1):
        if (rem >> (i + 12)) & 1:
            rem ^= 0x1F25 << i
    return (version << 12) | rem


def _qr_mask_cond(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    return (((r + c) % 2 + (r * c) % 3) % 2) == 0


def _qr_penalty(mat: list[list[int]]) -> int:
    n = len(mat)
    score = 0
    # Rule 1: 5+ consecutive same-color modules in rows and columns
    for r in range(n):
        run_c = mat[r][0]
        run_len = 1
        for c in range(1, n):
            if mat[r][c] == run_c:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_c = mat[r][c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
    for c in range(n):
        run_c = mat[0][c]
        run_len = 1
        for r in range(1, n):
            if mat[r][c] == run_c:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_c = mat[r][c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
    # Rule 2: 2x2 same-color blocks
    for r in range(n - 1):
        row0 = mat[r]
        row1 = mat[r + 1]
        for c in range(n - 1):
            v = row0[c]
            if v == row0[c + 1] == row1[c] == row1[c + 1]:
                score += 3
    # Rule 3: finder-like 1:1:3:1:1 patterns with 4-module light guard
    p1 = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0)
    p2 = (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1)
    for r in range(n):
        row = mat[r]
        for c in range(n - 10):
            seg = tuple(row[c : c + 11])
            if seg == p1 or seg == p2:
                score += 40
    for c in range(n):
        col = [mat[r][c] for r in range(n)]
        for r in range(n - 10):
            seg = tuple(col[r : r + 11])
            if seg == p1 or seg == p2:
                score += 40
    # Rule 4: dark module ratio deviation from 50%
    dark = sum(sum(row) for row in mat)
    total = n * n
    k = abs(dark * 20 - total * 10) // total
    score += k * 10
    return score


def _write_format_bits(mat: list[list[int]], ec_level: str, mask_id: int) -> None:
    n = len(mat)
    bits = _qr_format_bits(ec_level, mask_id)
    # Copy 1 around top-left finder: bit 14 -> bit 0
    c1_coords = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    for idx, (r, c) in enumerate(c1_coords):
        mat[r][c] = (bits >> (14 - idx)) & 1
    # Copy 2: bottom-left vertical (bits 14..8) + top-right horizontal (bits 7..0)
    for idx in range(7):
        mat[n - 1 - idx][8] = (bits >> (14 - idx)) & 1
    for idx in range(8):
        mat[8][n - 8 + idx] = (bits >> (7 - idx)) & 1


def encode_qr_matrix(text: str) -> list[list[int]]:
    """Encode UTF-8 string into an ISO/IEC 18004 QR boolean matrix (0=light, 1=dark)."""
    payload = text.encode("utf-8")
    chosen_v = 0
    chosen_ec = "M"
    for ec_level in ("M", "L"):
        for v in range(1, 11):
            _, g1, d1, g2, d2 = _QR_RS_SPEC[ec_level][v]
            total_data_cw = g1 * d1 + g2 * d2
            cc_bits = 8 if v <= 9 else 16
            max_bytes = (total_data_cw * 8 - 4 - cc_bits) // 8
            if len(payload) <= max_bytes:
                chosen_v = v
                chosen_ec = ec_level
                break
        if chosen_v:
            break
    if not chosen_v:
        raise ValueError(f"QR payload too long ({len(payload)} bytes, max 271)")

    ecc_len, g1, d1, g2, d2 = _QR_RS_SPEC[chosen_ec][chosen_v]
    total_data_cw = g1 * d1 + g2 * d2
    cc_bits = 8 if chosen_v <= 9 else 16

    bits: list[int] = []

    def _append_bits(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    _append_bits(0b0100, 4)  # Byte mode indicator
    _append_bits(len(payload), cc_bits)
    for b in payload:
        _append_bits(b, 8)
    term_len = min(4, total_data_cw * 8 - len(bits))
    _append_bits(0, term_len)
    if len(bits) % 8:
        _append_bits(0, 8 - (len(bits) % 8))

    data_cw: list[int] = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for b in bits[i : i + 8]:
            byte_val = (byte_val << 1) | b
        data_cw.append(byte_val)
    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_bytes[pad_idx & 1])
        pad_idx += 1

    # Split into RS blocks & compute ECC
    data_blocks: list[list[int]] = []
    ecc_blocks: list[list[int]] = []
    offset = 0
    for count, dlen in ((g1, d1), (g2, d2)):
        for _ in range(count):
            blk = data_cw[offset : offset + dlen]
            offset += dlen
            data_blocks.append(blk)
            ecc_blocks.append(_rs_remainder(blk, ecc_len))

    # Interleave data & ECC codewords
    interleaved: list[int] = []
    max_d = max(len(b) for b in data_blocks)
    for i in range(max_d):
        for blk in data_blocks:
            if i < len(blk):
                interleaved.append(blk[i])
    for i in range(ecc_len):
        for eblk in ecc_blocks:
            interleaved.append(eblk[i])

    # Assemble base matrix with function patterns
    n = 17 + 4 * chosen_v
    base = [[0] * n for _ in range(n)]
    is_func = [[False] * n for _ in range(n)]

    def _set_func(r: int, c: int, val: int) -> None:
        base[r][c] = 1 if val else 0
        is_func[r][c] = True

    # 3 finder patterns + 1-module white separators
    for fr, fc in ((0, 0), (0, n - 7), (n - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                rr, cc = fr + dr, fc + dc
                if 0 <= rr < n and 0 <= cc < n:
                    if 0 <= dr <= 6 and 0 <= dc <= 6:
                        dark = (dr in (0, 6)) or (dc in (0, 6)) or (2 <= dr <= 4 and 2 <= dc <= 4)
                        _set_func(rr, cc, 1 if dark else 0)
                    else:
                        _set_func(rr, cc, 0)

    # Timing patterns
    for i in range(8, n - 8):
        _set_func(6, i, 1 if i % 2 == 0 else 0)
        _set_func(i, 6, 1 if i % 2 == 0 else 0)

    # Alignment patterns
    coords = _QR_ALIGN_POS[chosen_v]
    for r0 in coords:
        for c0 in coords:
            if (r0 < 9 and c0 < 9) or (r0 < 9 and c0 > n - 10) or (r0 > n - 10 and c0 < 9):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    _set_func(r0 + dr, c0 + dc, 1 if max(abs(dr), abs(dc)) != 1 else 0)

    # Reserve format info modules & fixed dark module
    _set_func(n - 8, 8, 1)
    for i in range(9):
        if i != 6:
            _set_func(8, i, 0)
            _set_func(i, 8, 0)
    for i in range(n - 7, n):
        _set_func(i, 8, 0)
    for i in range(n - 8, n):
        _set_func(8, i, 0)

    # Version information blocks (V7+)
    if chosen_v >= 7:
        vbits = _qr_version_bits(chosen_v)
        for k in range(18):
            bit = (vbits >> k) & 1
            a = k // 3
            b = n - 11 + (k % 3)
            _set_func(a, b, bit)
            _set_func(b, a, bit)

    # Zigzag place data bits
    data_bits: list[int] = []
    for cw in interleaved:
        for shift in range(7, -1, -1):
            data_bits.append((cw >> shift) & 1)
    bit_pos = 0
    upward = True
    col = n - 1
    while col > 0:
        if col == 6:
            col -= 1
        row_iter = range(n - 1, -1, -1) if upward else range(n)
        for row in row_iter:
            for dc in (0, -1):
                cc = col + dc
                if not is_func[row][cc]:
                    base[row][cc] = data_bits[bit_pos] if bit_pos < len(data_bits) else 0
                    bit_pos += 1
        upward = not upward
        col -= 2

    # Evaluate all 8 masks & pick lowest penalty
    best_mat: list[list[int]] = base
    best_score = 10**9
    for mask_id in range(8):
        cand = [row[:] for row in base]
        for r in range(n):
            for c in range(n):
                if not is_func[r][c] and _qr_mask_cond(mask_id, r, c):
                    cand[r][c] ^= 1
        _write_format_bits(cand, chosen_ec, mask_id)
        sc = _qr_penalty(cand)
        if sc < best_score:
            best_score = sc
            best_mat = cand
    return best_mat


def render_qr_svg(text: str, dark_color: str = "#1F1F1F", light_color: str = "#FFFFFF", border: int = 4) -> str:
    """Render scannable QR SVG using `qrcode` if installed, else zero-dependency pure-Python ISO 18004 encoder."""
    matrix: list[list[int]] | None = None
    try:
        import qrcode  # type: ignore

        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=1,
            border=0,
        )
        qr.add_data(text)
        qr.make(fit=True)
        matrix = [[1 if cell else 0 for cell in row] for row in qr.get_matrix()]
    except Exception:
        matrix = encode_qr_matrix(text)

    n = len(matrix)
    dim = n + 2 * border
    parts: list[str] = []
    for r, row in enumerate(matrix):
        y = r + border
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                w = c - start
                parts.append(f"M{start + border} {y}h{w}v1h-{w}z")
            else:
                c += 1
    path_d = "".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="240" height="240" shape-rendering="crispEdges" role="img" '
        f'aria-label="Antigravity Pairing QR Code">'
        f'<rect width="{dim}" height="{dim}" fill="{light_color}"/>'
        f'<path d="{path_d}" fill="{dark_color}"/>'
        f"</svg>"
    )


# ---------------------------------------------------------------------------
# Config, Pairing PIN & Rate Limiter
# ---------------------------------------------------------------------------

def _load_config_unlocked() -> dict[str, Any]:
    global _CONFIG_CACHE
    cfg_path_key = str(CONFIG_FILE)
    st_hit: os.stat_result | None = None
    try:
        st_hit = CONFIG_FILE.stat()
    except OSError:
        st_hit = None
    if (
        st_hit is not None
        and _CONFIG_CACHE is not None
        and _CONFIG_CACHE[0] == cfg_path_key
        and _CONFIG_CACHE[1] == st_hit.st_mtime_ns
        and _CONFIG_CACHE[2] == st_hit.st_size
    ):
        return _CONFIG_CACHE[3]

    cfg: dict[str, Any] = {}
    if st_hit is not None:
        try:
            raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw, dict):
                cfg = raw
        except Exception:
            cfg = {}
    changed = False
    if not str(cfg.get("token") or "").strip():
        cfg["token"] = "agymob_" + secrets.token_hex(24)
        changed = True
    if not cfg.get("default_model"):
        cfg["default_model"] = "gemini-4-neon-medium"
        changed = True
    if not isinstance(cfg.get("desktop_to_cli_alias"), dict):
        cfg["desktop_to_cli_alias"] = {}
        changed = True
    if not isinstance(cfg.get("desktop_bridge_watermark"), dict):
        cfg["desktop_bridge_watermark"] = {}
        changed = True
    if not isinstance(cfg.get("mobile_own_cids"), list):
        cfg["mobile_own_cids"] = []
        changed = True
    if not isinstance(cfg.get("pinned_cids"), list):
        cfg["pinned_cids"] = []
        changed = True
    if not isinstance(cfg.get("archived_cids"), list):
        cfg["archived_cids"] = []
        changed = True
    if not isinstance(cfg.get("conv_reverts"), dict):
        cfg["conv_reverts"] = {}
        changed = True
    if str(cfg.get("permission_mode") or "").strip().lower() not in _VALID_PERMISSION_MODES:
        cfg["permission_mode"] = "auto"
        changed = True
    if not isinstance(cfg.get("orchestrator_planner"), str):
        cfg["orchestrator_planner"] = ""
        changed = True
    if not isinstance(cfg.get("orchestrator_executor"), str):
        cfg["orchestrator_executor"] = ""
        changed = True
    if changed:
        _save_config_unlocked(cfg)
    else:
        if st_hit is not None:
            _CONFIG_CACHE = (cfg_path_key, st_hit.st_mtime_ns, st_hit.st_size, cfg)
        else:
            _CONFIG_CACHE = None
    return cfg


def get_permission_mode() -> str:
    cfg = load_or_create_config()
    mode = str(cfg.get("permission_mode") or "").strip().lower()
    return mode if mode in _VALID_PERMISSION_MODES else "auto"


def get_orchestrator_pairing() -> tuple[str, str]:
    cfg = load_or_create_config()
    p = str(cfg.get("orchestrator_planner") or "").strip()
    e = str(cfg.get("orchestrator_executor") or "").strip()
    if p and not _is_valid_orchestrator_role_model(p, "planner"):
        p = ""
    if e and not _is_valid_orchestrator_role_model(e, "executor"):
        e = ""
    return p, e


def _ensure_mobile_ask_profile() -> str:
    """Create isolated strict CLI profile directory (settings.json only; shares brain/conversations)."""
    prof_dir = CLI_BRAIN.parent / _MOBILE_ASK_PROFILE_NAME
    prof_dir.mkdir(parents=True, exist_ok=True)
    settings_path = prof_dir / "settings.json"
    desired = json.dumps({"toolPermission": "strict", "agentMode": ""}, indent=2) + "\n"
    try:
        cur = settings_path.read_text(encoding="utf-8", errors="replace") if settings_path.is_file() else ""
        if cur != desired:
            settings_path.write_text(desired, encoding="utf-8")
    except Exception:
        pass
    return _MOBILE_ASK_PROFILE_NAME


def _save_config_unlocked(cfg: dict[str, Any]) -> None:
    global _CONFIG_CACHE
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    os.replace(tmp, CONFIG_FILE)
    try:
        st_new = CONFIG_FILE.stat()
        _CONFIG_CACHE = (str(CONFIG_FILE), st_new.st_mtime_ns, st_new.st_size, copy.deepcopy(cfg))
    except OSError:
        _CONFIG_CACHE = None


def load_or_create_config() -> dict[str, Any]:
    with _CONFIG_LOCK:
        return dict(_load_config_unlocked())


def _update_config(mutator) -> dict[str, Any]:
    with _CONFIG_LOCK:
        cfg = copy.deepcopy(_load_config_unlocked())
        mutator(cfg)
        _save_config_unlocked(cfg)
        return dict(cfg)


def init_or_rotate_pair_pin() -> str:
    """Generate a fresh 6-digit numeric pairing PIN with a 10-minute TTL and sync to mobile_config.json."""
    global _RUNTIME_PAIR_PIN, _RUNTIME_PAIR_PIN_CREATED_AT, _PAIR_PIN_FAIL_COUNT
    new_pin = f"{secrets.randbelow(1000000):06d}"
    with _PAIR_PIN_LOCK:
        _RUNTIME_PAIR_PIN = new_pin
        _RUNTIME_PAIR_PIN_CREATED_AT = time.monotonic()
        _PAIR_PIN_FAIL_COUNT = 0
    _update_config(lambda cfg: cfg.__setitem__("pair_pin", new_pin))
    return new_pin


def get_pair_pin() -> str:
    with _PAIR_PIN_LOCK:
        if _RUNTIME_PAIR_PIN and (time.monotonic() - _RUNTIME_PAIR_PIN_CREATED_AT) < _PAIR_PIN_TTL_SEC:
            return _RUNTIME_PAIR_PIN
    return init_or_rotate_pair_pin()


def _record_pair_pin_failure() -> bool:
    """Increment global bad-PIN counter and auto-rotate PIN once limit is reached."""
    global _PAIR_PIN_FAIL_COUNT
    should_rotate = False
    with _PAIR_PIN_LOCK:
        _PAIR_PIN_FAIL_COUNT += 1
        if _PAIR_PIN_FAIL_COUNT >= _PAIR_PIN_MAX_GLOBAL_FAILS:
            _PAIR_PIN_FAIL_COUNT = 0
            should_rotate = True
    if should_rotate:
        init_or_rotate_pair_pin()
    return should_rotate


def _check_claim_rate_limit(client_ip: str) -> tuple[bool, int]:
    now = time.monotonic()
    key = client_ip or "unknown"
    with _CLAIM_RATE_LOCK:
        if key in _CLAIM_ATTEMPTS:
            _CLAIM_ATTEMPTS.move_to_end(key)
            dq = _CLAIM_ATTEMPTS[key]
        else:
            while len(_CLAIM_ATTEMPTS) >= _CLAIM_MAX_KEYS:
                _CLAIM_ATTEMPTS.popitem(last=False)
            dq = collections.deque()
            _CLAIM_ATTEMPTS[key] = dq
        cutoff = now - 60.0
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) >= _CLAIM_LIMIT_PER_MIN:
            retry_after = max(1, int(60.0 - (now - dq[0])))
            return False, retry_after
        dq.append(now)
        return True, 0


def set_desktop_cli_alias(desktop_cid: str, cli_cid: str) -> None:
    if not desktop_cid or not cli_cid or desktop_cid == cli_cid:
        return
    _update_config(lambda cfg: cfg.setdefault("desktop_to_cli_alias", {}).__setitem__(desktop_cid, cli_cid))


def get_desktop_cli_alias(desktop_cid: str) -> str:
    cfg = load_or_create_config()
    return str((cfg.get("desktop_to_cli_alias") or {}).get(desktop_cid) or "").strip()


def get_desktop_parent_for_cli(cli_cid: str) -> str:
    if not cli_cid:
        return ""
    cfg = load_or_create_config()
    aliases = cfg.get("desktop_to_cli_alias") or {}
    for desk_id, mapped_cli in aliases.items():
        if str(mapped_cli or "").strip() == cli_cid:
            return str(desk_id).strip()
    return ""


def get_desktop_bridge_watermark(cli_cid: str) -> str:
    if not cli_cid:
        return ""
    cfg = load_or_create_config()
    return str((cfg.get("desktop_bridge_watermark") or {}).get(cli_cid) or "").strip()


def set_desktop_bridge_watermark(cli_cid: str, iso_time: str) -> None:
    if not cli_cid or not iso_time:
        return
    iso_clean = str(iso_time).strip()
    if not iso_clean:
        return

    def _mut(cfg: dict[str, Any]) -> None:
        wm = cfg.setdefault("desktop_bridge_watermark", {})
        if not isinstance(wm, dict):
            wm = {}
            cfg["desktop_bridge_watermark"] = wm
        wm[cli_cid] = iso_clean
        if len(wm) > 500:
            for k in list(wm.keys())[:-500]:
                wm.pop(k, None)

    _update_config(_mut)


def _msg_text_sha16(text: str) -> str:
    return hashlib.sha1(str(text or "").encode("utf-8", errors="replace")).hexdigest()[:16]


def _msg_sig(msg: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(msg.get("role") or ""),
        str(msg.get("time") or ""),
        _msg_text_sha16(str(msg.get("text") or "")),
    )


def get_conv_revert_cutoff(cid: str) -> dict[str, Any]:
    if not cid:
        return {}
    canon, _ = _resolve_queue_canonical_cid(cid)
    cfg = load_or_create_config()
    revs = cfg.get("conv_reverts")
    if not isinstance(revs, dict):
        return {}
    entry = revs.get(canon or cid) or revs.get(cid)
    return dict(entry) if isinstance(entry, dict) else {}


def _filter_reverted_messages(msgs: list[dict[str, Any]], rev_info: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not msgs or not isinstance(rev_info, dict):
        return msgs
    raw_sigs = rev_info.get("desktop_reverted_sigs") or []
    sig_counts: dict[tuple[str, str, str], int] = {}
    for item in raw_sigs:
        if isinstance(item, (list, tuple)) and len(item) >= 3:
            key = (str(item[0] or ""), str(item[1] or ""), str(item[2] or ""))
            sig_counts[key] = sig_counts.get(key, 0) + 1
    if not sig_counts:
        return msgs
    filtered: list[dict[str, Any]] = []
    for m in msgs:
        if str(m.get("_src") or "desktop") == "desktop":
            sig = _msg_sig(m)
            cnt = sig_counts.get(sig, 0)
            if cnt > 0:
                sig_counts[sig] = cnt - 1
                continue
        filtered.append(m)
    return filtered


# ---------------------------------------------------------------------------
# Preserved Interrupted / Partial Assistant Replies (Non-Destructive Side-Channel)
# ---------------------------------------------------------------------------

_PRESERVED_REPLIES_LOCK = threading.Lock()
_PRESERVED_REPLIES_CACHE: tuple[str, int, int, dict[str, list[dict[str, Any]]]] | None = None
_PRESERVED_REPLIES_MAX_CIDS = 200
_PRESERVED_REPLIES_MAX_PER_CID = 40


def _utc_now_iso_ms() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _norm_cmp_text(raw: Any) -> str:
    return re.sub(r"\s+", " ", str(raw or "").strip())


_THINKING_STEP_MAX_CHARS = 6000
_THINKING_TURN_MAX_CHARS = 16000
_TOOL_ARGS_PREVIEW_MAX_CHARS = 1200
_TOOL_OUTPUT_PREVIEW_MAX_CHARS = 1600
_TOOL_SNAPSHOT_FIELDS: tuple[str, ...] = (
    "call_id",
    "status",
    "category",
    "action",
    "file_path",
    "rel_path",
    "start_line",
    "end_line",
    "total_lines",
    "previewable",
    "files",
    "args_preview",
    "output_preview",
    "exit_code",
    "started_at",
    "completed_at",
    "duration_ms",
    "step_index",
)


def _record_live_thinking_delta(run_rec: dict[str, Any], delta: str) -> int:
    """Append a live thinking delta into `run_rec` and open/extend the active live thinking step."""
    run_rec.setdefault("thinking_chunks", []).append(delta)
    if isinstance(run_rec.get("_seg_thinking"), list):
        run_rec["_seg_thinking"].append(delta)
    now_iso = _utc_now_iso_ms()
    cur_step = run_rec.get("_live_th_step")
    if not isinstance(cur_step, dict):
        steps_list = run_rec.setdefault("thinking_steps", [])
        cur_step = {
            "step_index": len(steps_list),
            "_parts": [],
            "started_at": now_iso,
            "completed_at": "",
            "duration_ms": None,
            "tool_call_ids": [],
        }
        steps_list.append(cur_step)
        run_rec["_live_th_step"] = cur_step
    cur_step["_parts"].append(delta)
    cur_step["completed_at"] = now_iso
    return sum(len(x) for x in run_rec["thinking_chunks"])


def _close_live_thinking_step(run_rec: dict[str, Any], tool_call_id: str = "") -> None:
    cur_step = run_rec.get("_live_th_step")
    if isinstance(cur_step, dict):
        if not cur_step.get("completed_at"):
            cur_step["completed_at"] = _utc_now_iso_ms()
        if tool_call_id and tool_call_id not in cur_step["tool_call_ids"]:
            cur_step["tool_call_ids"].append(tool_call_id)
        run_rec["_live_th_step"] = None
    elif tool_call_id:
        steps_list = run_rec.get("thinking_steps")
        if isinstance(steps_list, list) and steps_list:
            last_st = steps_list[-1]
            if isinstance(last_st, dict) and isinstance(last_st.get("tool_call_ids"), list):
                if tool_call_id not in last_st["tool_call_ids"]:
                    last_st["tool_call_ids"].append(tool_call_id)


def _snapshot_live_thinking(
    run_rec: dict[str, Any],
    end_iso: str = "",
) -> tuple[str, bool, list[dict[str, Any]], int | None]:
    chunks = list(run_rec.get("thinking_chunks") or [])
    th_text, th_trunc = _cap_thinking_from_start("".join(chunks), _THINKING_TURN_MAX_CHARS)
    out_steps: list[dict[str, Any]] = []
    for st in list(run_rec.get("thinking_steps") or []):
        if not isinstance(st, dict):
            continue
        raw_st = "".join(list(st.get("_parts") or [])) if "_parts" in st else str(st.get("text") or "")
        st_txt, st_trunc = _cap_thinking_from_start(raw_st, _THINKING_STEP_MAX_CHARS)
        if not st_txt:
            continue
        if st_trunc:
            th_trunc = True
        s_at = str(st.get("started_at") or "")
        c_at = str(st.get("completed_at") or end_iso or "")
        out_steps.append({
            "step_index": int(st.get("step_index") or len(out_steps)),
            "text": st_txt,
            "truncated": st_trunc,
            "started_at": s_at,
            "completed_at": c_at,
            "duration_ms": _calc_duration_ms(s_at, c_at),
            "tool_call_ids": list(st.get("tool_call_ids") or []),
        })
    dur_vals = [int(x["duration_ms"]) for x in out_steps if isinstance(x.get("duration_ms"), int)]
    th_dur_total = sum(dur_vals) if dur_vals else None
    return th_text, th_trunc, out_steps, th_dur_total


def _cap_thinking_from_start(raw: Any, max_chars: int = _THINKING_TURN_MAX_CHARS) -> tuple[str, bool]:
    txt = str(raw or "").strip()
    if not txt:
        return "", False
    if len(txt) <= max_chars:
        return txt, False
    return txt[:max_chars].rstrip() + "…", True


def _copy_normalized_tool_item(t: dict[str, Any], *, mark_active_done: bool = False) -> dict[str, Any] | None:
    name = str(t.get("name") or "").strip()
    if not name:
        return None
    state = str(t.get("state") or "DONE").upper()
    if mark_active_done and state == "ACTIVE":
        state = "DONE"
    raw_status = str(t.get("status") or "").strip().lower()
    if not raw_status or (mark_active_done and raw_status == "running"):
        if state == "ACTIVE":
            raw_status = "running"
        elif state == "REJECTED":
            raw_status = "rejected"
        else:
            raw_status = "done"
    item: dict[str, Any] = {
        "name": name,
        "target": str(t.get("target") or ""),
        "state": state,
        "status": raw_status,
    }
    for fk in _TOOL_SNAPSHOT_FIELDS:
        if fk == "status":
            continue
        if fk in t and t[fk] is not None:
            val = t[fk]
            if fk == "files" and isinstance(val, list):
                item[fk] = [dict(x) for x in val if isinstance(x, dict)]
            else:
                item[fk] = val
    raw_off = t.get("offload")
    if isinstance(raw_off, dict) and raw_off:
        off_copy = dict(raw_off)
        if isinstance(off_copy.get("subtask_labels"), list):
            off_copy["subtask_labels"] = list(off_copy["subtask_labels"])
        item["offload"] = off_copy
    return item


def _normalize_tool_items_for_snapshot(
    tools: list[Any] | None,
    *,
    mark_active_done: bool = False,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    idx_by_cid: dict[str, int] = {}
    if not isinstance(tools, list):
        return out
    for t in tools:
        if not isinstance(t, dict):
            continue
        item = _copy_normalized_tool_item(t, mark_active_done=mark_active_done)
        if item is None:
            continue
        cid_k = str(item.get("call_id") or "").strip()
        if cid_k and cid_k in idx_by_cid:
            out[idx_by_cid[cid_k]] = item
            continue
        if cid_k:
            idx_by_cid[cid_k] = len(out)
        out.append(item)
    return out


def _flush_run_segment(run_rec: dict[str, Any]) -> None:
    """Seal an intermediate streamed assistant text turn before a new tool call starts."""
    seg_chunks = run_rec.get("_seg_chunks")
    if not isinstance(seg_chunks, list) or not seg_chunks:
        return
    seg_txt = _clean_assistant_text("".join(seg_chunks))
    if not seg_txt:
        seg_chunks.clear()
        return
    seg_tools = _normalize_tool_items_for_snapshot(run_rec.get("_seg_tools"), mark_active_done=True)
    seg_th_list = run_rec.get("_seg_thinking")
    seg_th, _ = _cap_thinking_from_start("".join(seg_th_list) if isinstance(seg_th_list, list) else "")
    segs = run_rec.setdefault("segments", [])
    if isinstance(segs, list):
        segs.append({
            "text": seg_txt,
            "tools": seg_tools,
            "thinking": seg_th,
            "time": _utc_now_iso_ms(),
        })
    seg_chunks.clear()
    if isinstance(run_rec.get("_seg_tools"), list):
        run_rec["_seg_tools"].clear()
    if isinstance(seg_th_list, list):
        seg_th_list.clear()
    run_rec["_need_para_sep"] = True


def _collect_run_segments(
    run_rec: dict[str, Any],
    *,
    end_iso: str,
    fallback_text: str = "",
    fallback_tools: list[dict[str, Any]] | None = None,
    fallback_thinking: str = "",
) -> list[dict[str, Any]]:
    """Return ordered assistant text/tool segments streamed during a run."""
    out: list[dict[str, Any]] = []
    raw_segs = run_rec.get("segments")
    if isinstance(raw_segs, list):
        for seg in raw_segs:
            if not isinstance(seg, dict):
                continue
            stxt = _clean_assistant_text(str(seg.get("text") or ""))
            stools = _normalize_tool_items_for_snapshot(seg.get("tools"), mark_active_done=True)
            sth, _ = _cap_thinking_from_start(seg.get("thinking") or "")
            if stxt or stools or sth:
                out.append({
                    "text": stxt,
                    "tools": stools,
                    "thinking": sth,
                    "time": str(seg.get("time") or end_iso),
                })
    tail_chunks = run_rec.get("_seg_chunks")
    tail_txt = _clean_assistant_text("".join(tail_chunks)) if isinstance(tail_chunks, list) else ""
    tail_tools = _normalize_tool_items_for_snapshot(run_rec.get("_seg_tools"), mark_active_done=True)
    tail_th_list = run_rec.get("_seg_thinking")
    tail_th, _ = _cap_thinking_from_start("".join(tail_th_list) if isinstance(tail_th_list, list) else "")
    if tail_txt or tail_tools or tail_th:
        out.append({
            "text": tail_txt,
            "tools": tail_tools,
            "thinking": tail_th,
            "time": end_iso,
        })
    if not out:
        fb_txt = _clean_assistant_text(fallback_text)
        fb_tools = _normalize_tool_items_for_snapshot(fallback_tools, mark_active_done=True)
        fb_th, _ = _cap_thinking_from_start(fallback_thinking or "")
        if fb_txt or fb_tools or fb_th:
            out.append({
                "text": fb_txt,
                "tools": fb_tools,
                "thinking": fb_th,
                "time": end_iso,
            })
    return out


def _load_preserved_replies_unlocked() -> dict[str, list[dict[str, Any]]]:
    global _PRESERVED_REPLIES_CACHE
    fp = PRESERVED_REPLIES_FILE
    fp_key = str(fp)
    try:
        st = fp.stat()
    except OSError:
        _PRESERVED_REPLIES_CACHE = (fp_key, 0, 0, {})
        return {}
    if (
        _PRESERVED_REPLIES_CACHE is not None
        and _PRESERVED_REPLIES_CACHE[0] == fp_key
        and _PRESERVED_REPLIES_CACHE[1] == st.st_mtime_ns
        and _PRESERVED_REPLIES_CACHE[2] == st.st_size
    ):
        return _PRESERVED_REPLIES_CACHE[3]
    data: dict[str, list[dict[str, Any]]] = {}
    try:
        raw = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(k, str) and k.strip() and isinstance(v, list):
                    data[k.strip()] = [dict(x) for x in v if isinstance(x, dict)]
    except Exception:
        data = {}
    _PRESERVED_REPLIES_CACHE = (fp_key, st.st_mtime_ns, st.st_size, data)
    return data


def _save_preserved_replies_unlocked(data: dict[str, list[dict[str, Any]]]) -> None:
    global _PRESERVED_REPLIES_CACHE
    fp = PRESERVED_REPLIES_FILE
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_name(f"{fp.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    os.replace(tmp, fp)
    try:
        st = fp.stat()
        _PRESERVED_REPLIES_CACHE = (str(fp), st.st_mtime_ns, st.st_size, copy.deepcopy(data))
    except OSError:
        _PRESERVED_REPLIES_CACHE = None


def _record_preserved_interrupted_reply(
    *,
    cid: str,
    cli_cid: str,
    run_id: str,
    user_prompt: str,
    started_iso: str,
    end_iso: str,
    model: str,
    cancel_reason: str,
    segments: list[dict[str, Any]],
) -> None:
    """Persist canceled/interrupted assistant reply segments without touching official transcripts."""
    c_key = str(cid or "").strip()
    if not c_key or c_key.startswith("pending-") or not _is_valid_cid(c_key):
        return
    clean_segs = [
        seg for seg in (segments or [])
        if isinstance(seg, dict) and (str(seg.get("text") or "").strip() or (seg.get("tools") or []))
    ]
    if not clean_segs:
        return
    with _PRESERVED_REPLIES_LOCK:
        store = copy.deepcopy(_load_preserved_replies_unlocked())
        bucket = list(store.get(c_key) or [])
        existing_keys = {
            (str(x.get("run_id") or ""), int(x.get("seg_index") or 0))
            for x in bucket
            if x.get("run_id")
        }
        changed = False
        for seg_idx, seg in enumerate(clean_segs):
            dedup_k = (str(run_id or ""), seg_idx)
            if run_id and dedup_k in existing_keys:
                continue
            seg_time = str(seg.get("time") or end_iso or started_iso or _utc_now_iso_ms())
            bucket.append({
                "run_id": str(run_id or ""),
                "seg_index": seg_idx,
                "cid": c_key,
                "cli_cid": str(cli_cid or ""),
                "user_prompt": str(user_prompt or "").strip()[:500],
                "started_at": str(started_iso or seg_time),
                "time": seg_time,
                "text": _clean_assistant_text(str(seg.get("text") or "")),
                "tools": _normalize_tool_items_for_snapshot(seg.get("tools"), mark_active_done=True),
                "thinking": _cap_thinking_from_start(seg.get("thinking") or "")[0],
                "model": str(model or ""),
                "interrupted": True,
                "cancel_reason": str(cancel_reason or "user"),
            })
            existing_keys.add(dedup_k)
            changed = True
        if not changed:
            return
        if len(bucket) > _PRESERVED_REPLIES_MAX_PER_CID:
            bucket = bucket[-_PRESERVED_REPLIES_MAX_PER_CID:]
        store.pop(c_key, None)
        store[c_key] = bucket
        while len(store) > _PRESERVED_REPLIES_MAX_CIDS:
            oldest_k = next(iter(store.keys()))
            store.pop(oldest_k, None)
        try:
            _save_preserved_replies_unlocked(store)
        except Exception:
            pass


def _prune_preserved_replies_for_cids(cids: set[str], *, cut_after_iso: str = "") -> None:
    """Delete or truncate preserved interrupted replies on conversation delete or turn revert."""
    keys = {str(k or "").strip() for k in (cids or set()) if str(k or "").strip()}
    if not keys:
        return
    cut_ts = _parse_iso_ts(cut_after_iso) if cut_after_iso else 0.0
    with _PRESERVED_REPLIES_LOCK:
        cur = _load_preserved_replies_unlocked()
        if not cur:
            return
        store = copy.deepcopy(cur)
        changed = False
        for k in list(store.keys()):
            entries = store.get(k) or []
            if k in keys:
                if cut_ts > 0.0:
                    kept = []
                    for item in entries:
                        t_start = _parse_iso_ts(item.get("started_at"))
                        t_end = _parse_iso_ts(item.get("time"))
                        ref_ts = t_start or t_end
                        if ref_ts > 0.0 and ref_ts >= cut_ts - 1.0:
                            changed = True
                            continue
                        kept.append(item)
                    if kept:
                        store[k] = kept
                    else:
                        store.pop(k, None)
                        changed = True
                else:
                    store.pop(k, None)
                    changed = True
            else:
                kept = []
                for item in entries:
                    if str(item.get("cli_cid") or "").strip() in keys:
                        t_start = _parse_iso_ts(item.get("started_at"))
                        t_end = _parse_iso_ts(item.get("time"))
                        ref_ts = t_start or t_end
                        if cut_ts <= 0.0 or (ref_ts > 0.0 and ref_ts >= cut_ts - 1.0):
                            changed = True
                            continue
                    kept.append(item)
                if len(kept) != len(entries):
                    if kept:
                        store[k] = kept
                    else:
                        store.pop(k, None)
        if changed:
            try:
                _save_preserved_replies_unlocked(store)
            except Exception:
                pass


def _overlay_preserved_interrupted_replies(
    messages: list[dict[str, Any]],
    cid_keys: list[str],
) -> list[dict[str, Any]]:
    """Merge persisted interrupted/partial replies into parsed transcript messages without duplicates."""
    clean_keys: list[str] = []
    for k in cid_keys:
        ks = str(k or "").strip()
        if ks and ks not in clean_keys:
            clean_keys.append(ks)
    if not clean_keys:
        return messages

    entries: list[dict[str, Any]] = []
    seen_entry_keys: set[tuple[str, int, str]] = set()
    with _PRESERVED_REPLIES_LOCK:
        store = _load_preserved_replies_unlocked()
        for k in clean_keys:
            for item in (store.get(k) or []):
                ek = (str(item.get("run_id") or ""), int(item.get("seg_index") or 0), str(item.get("time") or ""))
                if ek in seen_entry_keys:
                    continue
                seen_entry_keys.add(ek)
                entries.append(dict(item))
    if not entries:
        return messages

    entries.sort(key=lambda x: (_parse_iso_ts(x.get("started_at")) or _parse_iso_ts(x.get("time")), int(x.get("seg_index") or 0)))
    out: list[dict[str, Any]] = [dict(m) for m in messages]

    def _texts_match(a_norm: str, b_norm: str) -> bool:
        if not a_norm or not b_norm:
            return False
        if a_norm == b_norm:
            return True
        if len(a_norm) >= 20 and len(b_norm) >= 20 and (a_norm in b_norm or b_norm in a_norm):
            return True
        if len(a_norm) >= 24 and len(b_norm) >= 24 and a_norm[:64] == b_norm[:64]:
            return True
        return False

    for p in entries:
        p_txt = _clean_assistant_text(str(p.get("text") or ""))
        p_tools = _normalize_tool_items_for_snapshot(p.get("tools"), mark_active_done=True)
        if not p_txt and not p_tools:
            continue
        p_norm = _norm_cmp_text(p_txt)
        p_start_ts = _parse_iso_ts(p.get("started_at"))
        p_end_ts = _parse_iso_ts(p.get("time")) or p_start_ts
        p_prompt_norm = _norm_cmp_text(str(p.get("user_prompt") or ""))

        # Step A: Find the triggering user message turn slice [u_idx, next_u_idx)
        u_idx: int | None = None
        best_score = -1.0
        for idx, m in enumerate(out):
            if m.get("role") != "user":
                continue
            m_ts = _parse_iso_ts(m.get("time"))
            m_norm = _norm_cmp_text(str(m.get("text") or ""))
            prompt_match = bool(
                p_prompt_norm
                and (
                    m_norm == p_prompt_norm
                    or (len(p_prompt_norm) >= 16 and (m_norm.endswith(p_prompt_norm) or p_prompt_norm.endswith(m_norm)))
                )
            )
            if p_start_ts > 0.0 and m_ts > 0.0:
                if m_ts > p_end_ts + 60.0:
                    continue
                delta = abs(m_ts - p_start_ts)
                if prompt_match and delta <= 120.0:
                    score = 1000.0 - delta
                elif delta <= 30.0 and m_ts <= p_end_ts + 5.0:
                    score = 100.0 - delta
                elif prompt_match and m_ts <= p_end_ts + 60.0:
                    score = max(1.0, 50.0 - min(49.0, delta / 120.0))
                else:
                    continue
            elif prompt_match:
                score = 500.0
            else:
                continue
            if score > best_score:
                best_score = score
                u_idx = idx

        next_u_idx = len(out)
        if u_idx is not None:
            for idx in range(u_idx + 1, len(out)):
                if out[idx].get("role") == "user":
                    next_u_idx = idx
                    break
            asst_indices = [i for i in range(u_idx + 1, next_u_idx) if out[i].get("role") == "assistant"]
        else:
            asst_indices = [
                i for i, m in enumerate(out)
                if m.get("role") == "assistant"
                and (
                    p_start_ts <= 0.0
                    or (p_start_ts - 15.0 <= _parse_iso_ts(m.get("time")) <= p_end_ts + 30.0)
                )
            ]

        # Step B: Check if already persisted in transcript.jsonl (e.g. Swarm S291/S307)
        already_present = False
        for i in asst_indices:
            m = out[i]
            m_norm = _norm_cmp_text(str(m.get("text") or ""))
            if p_norm:
                if _texts_match(p_norm, m_norm):
                    already_present = True
                    break
            else:
                if m.get("tools") or m_norm:
                    already_present = True
                    break
        if already_present:
            continue

        # Step C: Augment a trailing tool-only empty assistant message in the same turn slice
        if p_txt:
            aug_idx: int | None = None
            for i in reversed(asst_indices):
                m = out[i]
                if not str(m.get("text") or "").strip() and not m.get("interactions"):
                    aug_idx = i
                    break
            if aug_idx is not None:
                target_m = out[aug_idx]
                target_m["text"] = p_txt
                target_m["interrupted"] = True
                target_m["isFinal"] = False
                if not target_m.get("tools") and p_tools:
                    target_m["tools"] = p_tools
                if not target_m.get("thinking") and p.get("thinking"):
                    target_m["thinking"] = str(p["thinking"])
                if not target_m.get("model") and p.get("model"):
                    target_m["model"] = str(p["model"])
                if p.get("run_id") and not target_m.get("runId"):
                    target_m["runId"] = str(p["run_id"])
                continue

        # Step D: Insert preserved assistant reply right before the interjecting user message
        msg_obj: dict[str, Any] = {
            "role": "assistant",
            "text": p_txt,
            "tools": p_tools,
            "thinking": str(p.get("thinking") or ""),
            "model": str(p.get("model") or ""),
            "time": str(p.get("time") or p.get("started_at") or ""),
            "isFinal": False,
            "interrupted": True,
            "_src": "cli",
        }
        if p.get("run_id"):
            msg_obj["runId"] = str(p["run_id"])
        if u_idx is not None:
            out.insert(next_u_idx, msg_obj)
        else:
            ins_pos = len(out)
            if p_end_ts > 0.0:
                for idx, m in enumerate(out):
                    mts = _parse_iso_ts(m.get("time"))
                    if mts > p_end_ts:
                        ins_pos = idx
                        break
            out.insert(ins_pos, msg_obj)

    return out


def _strip_leading_swarm_cmd(text: str) -> str:
    return re.sub(r"^/swarm(?:\s+|$)", "", str(text or "").strip(), flags=re.IGNORECASE).strip()


def _reconcile_active_run_with_messages(
    out_slice: list[dict[str, Any]],
    active_run_snap: dict[str, Any],
    ar: dict[str, Any],
) -> list[dict[str, Any]]:
    """Prevent duplicate user turns, orphan tool stubs, and duplicated Swarm text during an active run."""
    res_msgs = [dict(m) for m in out_slice]
    ar_prompt_norm = _norm_cmp_text(str(ar.get("display_text") or ar.get("prompt") or ""))
    ar_prompt_plain = _strip_leading_swarm_cmd(ar_prompt_norm)
    ar_started_ts = float(ar.get("started_at") or 0.0)
    ar_has_atts = bool(ar.get("attachments"))

    last_u_idx: int | None = None
    for idx in range(len(res_msgs) - 1, max(-1, len(res_msgs) - 13), -1):
        if res_msgs[idx].get("role") == "user":
            last_u_idx = idx
            break

    user_already_in_msgs = False
    if last_u_idx is not None:
        um = res_msgs[last_u_idx]
        u_ts = _parse_iso_ts(um.get("time"))
        time_ok = (ar_started_ts <= 0.0) or (u_ts <= 0.0) or (u_ts >= ar_started_ts - 35.0)
        if time_ok:
            u_norm = _norm_cmp_text(str(um.get("text") or ""))
            u_plain = _strip_leading_swarm_cmd(u_norm)
            if ar_prompt_norm:
                if (
                    u_norm == ar_prompt_norm
                    or (bool(ar_prompt_plain) and u_plain == ar_prompt_plain)
                    or (len(ar_prompt_norm) >= 16 and u_norm.endswith(ar_prompt_norm))
                    or (len(ar_prompt_plain) >= 16 and u_plain.endswith(ar_prompt_plain))
                    or (len(u_norm) >= 16 and ar_prompt_norm.endswith(u_norm))
                    or (len(u_plain) >= 16 and ar_prompt_plain.endswith(u_plain))
                ):
                    user_already_in_msgs = True
            elif ar_has_atts and bool(um.get("attachments")):
                user_already_in_msgs = True

    if user_already_in_msgs and last_u_idx is not None:
        popped_stub_tools: list[dict[str, Any]] = []
        popped_stub_thinking = ""
        popped_stub_thinking_steps: list[dict[str, Any]] = []
        popped_stub_thinking_trunc = False
        popped_stub_thinking_dur: int | None = None
        if len(res_msgs) > last_u_idx + 1:
            tail_m = res_msgs[-1]
            if (
                tail_m.get("role") == "assistant"
                and not str(tail_m.get("text") or "").strip()
                and not tail_m.get("interactions")
                and tail_m.get("isFinal") is not True
            ):
                popped_stub_tools = _normalize_tool_items_for_snapshot(tail_m.get("tools"))
                popped_stub_thinking = str(tail_m.get("thinking") or "").strip()
                popped_stub_thinking_steps = [
                    dict(st) for st in (tail_m.get("thinking_steps") or []) if isinstance(st, dict)
                ]
                popped_stub_thinking_trunc = bool(tail_m.get("thinking_truncated", False))
                raw_th_dur = tail_m.get("thinking_duration_ms")
                if isinstance(raw_th_dur, int):
                    popped_stub_thinking_dur = raw_th_dur
                res_msgs.pop()

        persisted_asst = [m for m in res_msgs[last_u_idx + 1 :] if m.get("role") == "assistant"]
        persisted_tools_all: list[dict[str, Any]] = []
        for pm in persisted_asst:
            for pt in (pm.get("tools") or []):
                if isinstance(pt, dict) and pt.get("name"):
                    persisted_tools_all.append(pt)
        if persisted_tools_all:
            live_tools = _normalize_tool_items_for_snapshot(active_run_snap.get("tools"))
            consumed: list[bool] = [False] * len(live_tools)
            persisted_cids = {
                str(pt.get("call_id") or "").strip()
                for pt in persisted_tools_all
                if str(pt.get("call_id") or "").strip() and not str(pt.get("call_id") or "").startswith("hist_")
            }
            for pt in persisted_tools_all:
                pt_cid = str(pt.get("call_id") or "").strip()
                pt_name = str(pt.get("name") or "").strip().lower()
                pt_key = str(pt.get("file_path") or pt.get("target") or "").strip().lower()
                matched_idx: int | None = None
                if pt_cid and pt_cid in persisted_cids:
                    for li, lt in enumerate(live_tools):
                        if not consumed[li] and str(lt.get("call_id") or "").strip() == pt_cid:
                            matched_idx = li
                            break
                if matched_idx is None:
                    for li, lt in enumerate(live_tools):
                        if consumed[li]:
                            continue
                        lt_name = str(lt.get("name") or "").strip().lower()
                        lt_key = str(lt.get("file_path") or lt.get("target") or "").strip().lower()
                        if lt_name == pt_name and ((not pt_key) or (not lt_key) or pt_key == lt_key):
                            matched_idx = li
                            break
                if matched_idx is not None:
                    consumed[matched_idx] = True
            active_run_snap["tools"] = [lt for li, lt in enumerate(live_tools) if not consumed[li]]
        if popped_stub_tools and len(popped_stub_tools) > len(active_run_snap.get("tools") or []) and not str(active_run_snap.get("streamText") or "").strip():
            active_run_snap["tools"] = popped_stub_tools

        if popped_stub_thinking or popped_stub_thinking_steps:
            cur_th = str(active_run_snap.get("thinking") or "").strip()
            cur_th_steps = active_run_snap.get("thinkingSteps") if isinstance(active_run_snap.get("thinkingSteps"), list) else []
            if popped_stub_thinking and (not cur_th or len(popped_stub_thinking) > len(cur_th)):
                active_run_snap["thinking"] = popped_stub_thinking
                if popped_stub_thinking_trunc:
                    active_run_snap["thinkingTruncated"] = True
            if popped_stub_thinking_steps and len(popped_stub_thinking_steps) > len(cur_th_steps):
                active_run_snap["thinkingSteps"] = popped_stub_thinking_steps
            if active_run_snap.get("thinkingDurationMs") is None and popped_stub_thinking_dur is not None:
                active_run_snap["thinkingDurationMs"] = popped_stub_thinking_dur

        for pm in persisted_asst:
            pt = _clean_assistant_text(str(pm.get("text") or ""))
            if not pt:
                continue
            st_raw = str(active_run_snap.get("streamText") or "").strip()
            if not st_raw:
                break
            st = _clean_assistant_text(st_raw)
            if st == pt:
                active_run_snap["streamText"] = ""
            elif st.startswith(pt):
                active_run_snap["streamText"] = st[len(pt):].lstrip()
            else:
                pt_n = _norm_cmp_text(pt)
                st_n = _norm_cmp_text(st)
                if pt_n and st_n == pt_n:
                    active_run_snap["streamText"] = ""
                elif len(pt_n) >= 24 and (st_n.startswith(pt_n) or (0 <= st_n.find(pt_n) <= 80)):
                    tail_anchor = pt[-24:].strip()
                    pos = st.find(tail_anchor) if tail_anchor else -1
                    if pos >= 0:
                        active_run_snap["streamText"] = st[pos + len(tail_anchor):].lstrip()

    active_run_snap["userAlreadyInMessages"] = user_already_in_msgs
    return res_msgs


def _truncate_cli_transcript_from(
    cli_cid: str,
    cut_user_msg: dict[str, Any] | None,
    cut_after_iso: str = "",
    truncate_all: bool = False,
) -> tuple[bool, int]:
    """Safely back up and truncate a CLI conversation's transcript JSONL files from a target turn."""
    if not _is_valid_cid(cli_cid):
        return False, 0
    cli_t = CLI_BRAIN / cli_cid / ".system_generated" / "logs" / "transcript.jsonl"
    if not cli_t.is_file():
        return False, 0
    try:
        raw_lines = [ln for ln in cli_t.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except Exception:
        return False, 0
    if not raw_lines:
        return False, 0

    cut_line_idx: int | None = 0 if truncate_all else None
    if cut_line_idx is None:
        parsed: list[dict[str, Any]] = []
        needed_full: set[int] = set()
        for ln in raw_lines:
            try:
                o = json.loads(ln)
            except Exception:
                o = {}
            parsed.append(o if isinstance(o, dict) else {})
            if isinstance(o, dict) and o.get("type") == "USER_INPUT" and "content" in (o.get("truncated_fields") or []):
                si = o.get("step_index")
                if isinstance(si, int):
                    needed_full.add(si)
        full_map = _load_full_steps(cli_t, needed_full) if needed_full else {}
        target_time = str((cut_user_msg or {}).get("time") or "").strip()
        target_sha = _msg_text_sha16(str((cut_user_msg or {}).get("text") or ""))

        def _norm_user_step_text(step: dict[str, Any]) -> str:
            si = step.get("step_index")
            src_step = full_map.get(si, step) if isinstance(si, int) else step
            raw_u = str(src_step.get("content") or "")
            atts = _extract_user_attachments(raw_u, src_step.get("media"))
            return _clean_user_text(raw_u, strip_att_note=bool(atts))

        for i in range(len(parsed) - 1, -1, -1):
            st = parsed[i]
            if st.get("type") == "USER_INPUT" and st.get("source") == "USER_EXPLICIT":
                st_time = str(st.get("created_at") or "").strip()
                if target_time and st_time == target_time and _msg_text_sha16(_norm_user_step_text(st)) == target_sha:
                    cut_line_idx = i
                    break
        if cut_line_idx is None and cut_user_msg is not None:
            for i in range(len(parsed) - 1, -1, -1):
                st = parsed[i]
                if st.get("type") == "USER_INPUT" and st.get("source") == "USER_EXPLICIT":
                    if _msg_text_sha16(_norm_user_step_text(st)) == target_sha:
                        cut_line_idx = i
                        break
        if cut_line_idx is None and cut_after_iso:
            cut_ts = _parse_iso_ts(cut_after_iso)
            if cut_ts > 0.0:
                for i, st in enumerate(parsed):
                    st_ts = _parse_iso_ts(str(st.get("created_at") or "").strip())
                    if st_ts >= cut_ts:
                        cut_line_idx = i
                        break
        if cut_line_idx is None:
            return False, 0

    keep_lines = raw_lines[:cut_line_idx]
    removed_count = len(raw_lines) - len(keep_lines)
    if removed_count <= 0:
        return False, 0

    ts_tag = int(time.time())
    try:
        bak = cli_t.with_name(f"transcript.jsonl.bak.{ts_tag}")
        bak.write_bytes(cli_t.read_bytes())
        tmp = cli_t.with_name(f".transcript.jsonl.tmp.{ts_tag}")
        tmp.write_text(("\n".join(keep_lines) + "\n") if keep_lines else "", encoding="utf-8")
        os.replace(tmp, cli_t)
    except Exception:
        return False, 0

    cli_full = cli_t.with_name("transcript_full.jsonl")
    if cli_full.is_file():
        try:
            full_raw = [ln for ln in cli_full.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            cut_step_indices: set[int] = set()
            for ln in raw_lines[cut_line_idx:]:
                try:
                    o = json.loads(ln)
                    if isinstance(o, dict) and isinstance(o.get("step_index"), int):
                        cut_step_indices.add(int(o["step_index"]))
                except Exception:
                    continue
            if truncate_all:
                keep_full: list[str] = []
            else:
                keep_full = []
                for ln in full_raw:
                    try:
                        o = json.loads(ln)
                        si = o.get("step_index") if isinstance(o, dict) else None
                        if isinstance(si, int) and si in cut_step_indices:
                            continue
                    except Exception:
                        pass
                    keep_full.append(ln)
            cli_full.with_name(f"transcript_full.jsonl.bak.{ts_tag}").write_bytes(cli_full.read_bytes())
            tmp_full = cli_full.with_name(f".transcript_full.jsonl.tmp.{ts_tag}")
            tmp_full.write_text(("\n".join(keep_full) + "\n") if keep_full else "", encoding="utf-8")
            os.replace(tmp_full, cli_full)
        except Exception:
            pass

    return True, removed_count


def _revert_conversation_sync(
    cid: str,
    msg_index: int | None = None,
    msg_time: str = "",
    text_sha16: str = "",
    user_index: int | None = None,
) -> dict[str, Any]:
    if not _is_valid_cid(cid):
        return {"ok": False, "error": "invalid cid", "status": 400}
    if _find_active_run(cid) is not None:
        return {"ok": False, "error": "对话正在运行中，请先停止后再撤回", "status": 409}

    canon, aliased_cli = _resolve_queue_canonical_cid(cid)
    canon = canon or cid
    detail = load_conversation_detail(cid, _keep_internal_src=True)
    msgs = detail.get("messages") or []
    if not msgs:
        return {"ok": False, "error": "会话没有可撤回的消息", "status": 404}

    target_idx: int | None = None
    if isinstance(msg_index, int) and 0 <= msg_index < len(msgs) and msgs[msg_index].get("role") == "user":
        cand = msgs[msg_index]
        cand_sha = _msg_text_sha16(str(cand.get("text") or ""))
        if (not text_sha16 or cand_sha == text_sha16) and (not msg_time or str(cand.get("time") or "") == msg_time):
            target_idx = msg_index

    if target_idx is None and text_sha16:
        user_matches = [
            i for i, m in enumerate(msgs)
            if m.get("role") == "user" and _msg_text_sha16(str(m.get("text") or "")) == text_sha16
        ]
        if msg_time:
            exact = [i for i in user_matches if str(msgs[i].get("time") or "") == msg_time]
            if exact:
                user_matches = exact
        if user_matches:
            if isinstance(msg_index, int):
                target_idx = min(user_matches, key=lambda idx: abs(idx - msg_index))
            else:
                target_idx = user_matches[-1]

    if target_idx is None and isinstance(user_index, int) and user_index >= 0:
        user_positions = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
        if user_index < len(user_positions):
            target_idx = user_positions[user_index]

    if target_idx is None:
        return {"ok": False, "error": "未找到目标用户消息，可能已被撤回或刷新", "status": 404}

    target_msg = msgs[target_idx]
    restored_prompt = str(target_msg.get("text") or "")
    restored_atts: list[dict[str, Any]] = []
    missing_attachments_count = 0
    seen_att_paths: set[str] = set()
    allowed_att_roots = _get_allowed_file_roots()
    for raw_att in (target_msg.get("attachments") or []):
        if not isinstance(raw_att, dict):
            continue
        raw_ap = str(raw_att.get("path") or "").strip()
        if not raw_ap:
            continue
        if _has_unsafe_raw_path(raw_ap, allow_absolute=True):
            missing_attachments_count += 1
            continue
        try:
            ap = pathlib.Path(raw_ap).resolve()
        except Exception:
            missing_attachments_count += 1
            continue
        if not ap.is_file() or not _is_within_allowed_roots(ap, allowed_att_roots) or _is_sensitive_path(ap):
            missing_attachments_count += 1
            continue
        ps = ap.as_posix()
        pkey = ps.lower() if os.name == "nt" else ps
        if pkey in seen_att_paths:
            continue
        seen_att_paths.add(pkey)
        restored_atts.append(
            _build_attachment_meta(
                ap,
                mime_hint=str(raw_att.get("mime") or ""),
                orig_name=str(raw_att.get("name") or ""),
            )
        )
    tail_msgs = msgs[target_idx:]
    reverted_count = len(tail_msgs)
    desk_sigs = [list(_msg_sig(m)) for m in tail_msgs if str(m.get("_src") or "desktop") == "desktop"]
    cli_tail = [m for m in tail_msgs if str(m.get("_src") or "") == "cli"]
    prior_cli = [m for m in msgs[:target_idx] if str(m.get("_src") or "") == "cli"]
    ds_tail = [m for m in tail_msgs if str(m.get("_src") or "") == "deepseek"]
    prior_ds = [m for m in msgs[:target_idx] if str(m.get("_src") or "") == "deepseek"]
    prior_desk = [m for m in msgs[:target_idx] if str(m.get("_src") or "") == "desktop"]

    cli_cid_to_cut = ""
    if str(detail.get("source") or "") == "mobile" and (CLI_BRAIN / cid / ".system_generated" / "logs" / "transcript.jsonl").is_file():
        cli_cid_to_cut = cid
    elif aliased_cli:
        cli_cid_to_cut = aliased_cli

    cli_truncated = False
    drop_alias = False
    if cli_cid_to_cut and (cli_tail or str(target_msg.get("_src") or "") == "cli"):
        cut_all = len(prior_cli) == 0
        cut_user = next((m for m in cli_tail if m.get("role") == "user"), None)
        cli_truncated, _ = _truncate_cli_transcript_from(
            cli_cid_to_cut,
            cut_user_msg=cut_user,
            cut_after_iso=str(target_msg.get("time") or ""),
            truncate_all=cut_all,
        )
        if cut_all and aliased_cli:
            drop_alias = True

    ds_truncated = False
    ds_cid_to_cut = canon if (DEEPSEEK_BRAIN / canon / ".system_generated" / "logs" / "transcript.jsonl").is_file() else (
        cid if (DEEPSEEK_BRAIN / cid / ".system_generated" / "logs" / "transcript.jsonl").is_file() else ""
    )
    if ds_cid_to_cut and (ds_tail or str(target_msg.get("_src") or "") == "deepseek"):
        cut_all_ds = len(prior_ds) == 0
        cut_user_ds = next((m for m in ds_tail if m.get("role") == "user"), None)
        ds_truncated, _ = _truncate_deepseek_transcript_from(
            ds_cid_to_cut,
            cut_user_msg=cut_user_ds,
            cut_after_iso=str(target_msg.get("time") or ""),
            truncate_all=cut_all_ds,
        )

    def _mut(cfg: dict[str, Any]) -> None:
        if desk_sigs:
            revs = cfg.setdefault("conv_reverts", {})
            if not isinstance(revs, dict):
                revs = {}
                cfg["conv_reverts"] = revs
            cur = revs.get(canon)
            if not isinstance(cur, dict):
                cur = {}
            sigs = list(cur.get("desktop_reverted_sigs") or [])
            sigs.extend(desk_sigs)
            if len(sigs) > 1000:
                sigs = sigs[-1000:]
            revs[canon] = {
                "desktop_reverted_sigs": sigs,
                "reverted_at_ts": time.time(),
                "cutoff_turn": target_idx,
            }
            if len(revs) > 500:
                for k in list(revs.keys())[:-500]:
                    revs.pop(k, None)
        if drop_alias:
            aliases = cfg.get("desktop_to_cli_alias")
            if isinstance(aliases, dict):
                aliases.pop(canon, None)
            wm = cfg.get("desktop_bridge_watermark")
            if isinstance(wm, dict):
                wm.pop(cli_cid_to_cut, None)
        elif cli_cid_to_cut and cli_truncated and aliased_cli:
            wm = cfg.get("desktop_bridge_watermark")
            if isinstance(wm, dict):
                last_d_ts = ""
                for dm in reversed(prior_desk):
                    if dm.get("time"):
                        last_d_ts = str(dm["time"])
                        break
                if last_d_ts:
                    wm[cli_cid_to_cut] = last_d_ts
                else:
                    wm.pop(cli_cid_to_cut, None)

    _update_config(_mut)
    _prune_preserved_replies_for_cids(
        {cid, canon, aliased_cli, cli_cid_to_cut},
        cut_after_iso=str(target_msg.get("time") or ""),
    )

    # Clear pending revert-invalidated failure state cleanly and refresh snapshot
    after_detail = load_conversation_detail(canon if drop_alias else cid)
    return {
        "ok": True,
        "conversation_id": cid,
        "canonical_cid": canon,
        "reverted_count": reverted_count,
        "restored_prompt": restored_prompt,
        "restored_attachments": restored_atts,
        "missing_attachments_count": missing_attachments_count,
        "cli_truncated": bool(cli_truncated or ds_truncated),
        "deepseek_truncated": bool(ds_truncated),
        "desktop_masked": len(desk_sigs),
        "conversation": after_detail,
    }


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _sanitize_error_text(raw: str) -> str:
    txt = _ANSI_ESCAPE_RE.sub("", str(raw or ""))
    txt = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}\b", "<api_key>", txt)
    txt = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._-]{8,}", "Bearer <token>", txt)
    txt = re.sub(r"[A-Za-z]:\\(?:[^\s\"'<>]+)", "<path>", txt)
    txt = re.sub(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9-.]+", "<email>", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:400]


def _classify_run_error(err_text: str) -> str:
    low = str(err_text or "").lower()
    if not low:
        return "unknown"
    if any(k in low for k in ("quota", "exhausted", "resource_exhausted", "insufficient", "limit exceeded", "额度", "配额", "积分")):
        return "quota"
    if any(k in low for k in ("rate limit", "too many requests", "429", "rpm", "tpm", "频率限制")):
        return "rate_limit"
    if any(k in low for k in ("unauthorized", "unauthenticated", "401", "403", "permission denied", "token expired", "api key", "登录", "认证", "鉴权")):
        return "auth"
    if any(k in low for k in ("timeout", "timed out", "deadline exceeded", "超时")):
        return "timeout"
    if any(k in low for k in ("econnrefused", "connection refused", "connection reset", "fetch failed", "socket", "dns", "ssl", "tls", "unreachable", "network", "broken pipe", "offline", "网络", "连接")):
        return "network"
    if any(k in low for k in ("model not found", "unsupported model", "invalid model", "model", "模型")):
        return "model"
    if any(k in low for k in ("cancelled", "aborted", "interrupted", "sigterm", "已取消", "停止")):
        return "cancelled"
    return "unknown"


def register_mobile_own_cid(cid: str) -> None:
    if not cid or cid.startswith("pending-"):
        return
    def _mut(cfg: dict[str, Any]) -> None:
        arr = cfg.setdefault("mobile_own_cids", [])
        if not isinstance(arr, list):
            arr = []
            cfg["mobile_own_cids"] = arr
        if cid not in arr:
            arr.append(cid)
            if len(arr) > 1000:
                del arr[:-1000]
    _update_config(_mut)


def get_mobile_own_cids() -> set[str]:
    cfg = load_or_create_config()
    arr = cfg.get("mobile_own_cids") or []
    return {str(x).strip() for x in arr if str(x).strip()}


# ---------------------------------------------------------------------------
# Environment, Network & Capability Detection
# ---------------------------------------------------------------------------

def _is_valid_cid(cid: str) -> bool:
    return bool(cid and _CID_RE.match(cid))


def _is_valid_model_id(model: str) -> bool:
    return bool(model and (model in _KNOWN_MODEL_IDS or _MODEL_ID_RE.match(model)))


def _has_unsafe_raw_path(raw: str, *, allow_absolute: bool = False) -> bool:
    """Reject UNC paths, drive tricks, traversal segments, and control chars BEFORE calling .resolve()."""
    if not raw or "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        return True
    s = raw.strip()
    if not s:
        return True
    # Reject UNC / Windows device paths immediately (prevents outbound SMB on Windows .resolve())
    if s.startswith(("\\\\", "//", "\\/", "/\\")):
        return True
    segs = re.split(r"[/\\]+", s)
    if any(seg == ".." for seg in segs):
        return True
    if not allow_absolute:
        if s.startswith(("/", "\\")) or "\\" in s or ":" in s:
            return True
    else:
        # Reject NTFS ADS or stray colons (only allow drive letter at index 1 on Windows, e.g. C:/...)
        if ":" in s:
            if not (len(s) >= 3 and s[0].isalpha() and s[1] == ":" and s[2] in ("/", "\\") and ":" not in s[2:]):
                return True
        if s.startswith("\\"):
            return True
    return False


def _get_allowed_file_roots() -> tuple[pathlib.Path, ...]:
    global _ALLOWED_ROOTS_CACHE
    raw_key = (WORKSPACE_ROOT, UPLOAD_DIR, DESKTOP_BRAIN, CLI_BRAIN, DEEPSEEK_BRAIN)
    now_m = time.monotonic()
    with _ALLOWED_ROOTS_CACHE_LOCK:
        cached = _ALLOWED_ROOTS_CACHE
        if cached is not None and (now_m - cached[0]) < _ALLOWED_ROOTS_TTL_SEC and cached[1] == raw_key:
            return cached[2]

    roots: list[pathlib.Path] = []
    candidates: list[pathlib.Path] = [WORKSPACE_ROOT, UPLOAD_DIR, DESKTOP_BRAIN, CLI_BRAIN]
    if DEEPSEEK_BRAIN is not None and DEEPSEEK_BRAIN.is_dir():
        candidates.append(DEEPSEEK_BRAIN)
    for r in candidates:
        try:
            rp = r.resolve()
        except Exception:
            rp = r
        if rp not in roots:
            roots.append(rp)
    res = tuple(roots)
    with _ALLOWED_ROOTS_CACHE_LOCK:
        _ALLOWED_ROOTS_CACHE = (now_m, raw_key, res)
    return res


def _get_preview_allowed_roots() -> tuple[pathlib.Path, ...]:
    """Read-only allowlist for file preview/download (includes workspace, brains, and safe skill/plugin/knowledge dirs)."""
    global _PREVIEW_ALLOWED_ROOTS_CACHE
    base_roots = _get_allowed_file_roots()
    raw_key = (base_roots, HOME_DIR)
    now_m = time.monotonic()
    with _ALLOWED_ROOTS_CACHE_LOCK:
        cached = _PREVIEW_ALLOWED_ROOTS_CACHE
        if cached is not None and (now_m - cached[0]) < _ALLOWED_ROOTS_TTL_SEC and cached[1] == raw_key:
            return cached[2]

    roots: list[pathlib.Path] = list(base_roots)
    extra_candidates: tuple[pathlib.Path, ...] = (
        HOME_DIR / ".gemini" / "antigravity" / "builtin" / "skills",
        HOME_DIR / ".gemini" / "antigravity-cli" / "builtin" / "skills",
        HOME_DIR / ".gemini" / "config" / "skills",
        HOME_DIR / ".gemini" / "config" / "plugins",
        HOME_DIR / ".gemini" / "antigravity" / "knowledge",
        HOME_DIR / ".gemini" / "antigravity-cli" / "mcp",
    )
    for r in extra_candidates:
        try:
            rp = r.resolve()
        except Exception:
            rp = r
        if rp not in roots:
            roots.append(rp)
    res = tuple(roots)
    with _ALLOWED_ROOTS_CACHE_LOCK:
        _PREVIEW_ALLOWED_ROOTS_CACHE = (now_m, raw_key, res)
    return res


def _is_within_allowed_roots(rp: pathlib.Path, roots: tuple[pathlib.Path, ...] | None = None) -> bool:
    check_roots = roots if roots is not None else _get_allowed_file_roots()
    for root in check_roots:
        try:
            if rp.is_relative_to(root):
                return True
        except Exception:
            continue
    return False


def _is_sensitive_path(p: pathlib.Path) -> bool:
    try:
        rp = p.resolve()
    except Exception:
        rp = p
    name_low = rp.name.rstrip(" .").lower()
    if (
        name_low in _SENSITIVE_NAMES
        or name_low == ".env"
        or name_low.startswith(".env.")
        or name_low.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"))
        or name_low.endswith(_SENSITIVE_SUFFIXES)
        or (name_low.endswith(".json") and any(tok in name_low for tok in ("credentials", "oauth", "secret")))
    ):
        return True
    posix_low = "/" + rp.as_posix().lstrip("/").lower() + "/"
    if name_low == "settings.json" and "/.gemini/" in posix_low:
        return True
    return any(seg in posix_low for seg in _SENSITIVE_SEGS)


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-+/=]{12,}\b", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\b(agymob_[A-Za-z0-9]{12,})\b"), "[REDACTED]"),
    (re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,})\b"), "[REDACTED]"),
    (re.compile(r"\b(AIza[0-9A-Za-z\-_]{20,})\b"), "[REDACTED]"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,})\b"), "[REDACTED]"),
    (
        re.compile(
            r"(?i)\b(password|passwd|api[_-]?key|secret|access[_-]?token|refresh[_-]?token|auth[_-]?token|client[_-]?secret)\s*([:=])\s*(['\"]?)[^\s'\",;]{6,}\3"
        ),
        r"\1\2[REDACTED]",
    ),
)


def _redact_secrets(text: str) -> str:
    out = str(text or "")
    if not out:
        return ""
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _format_display_rel_path(rp: pathlib.Path) -> str:
    try:
        ws_res = WORKSPACE_ROOT.resolve()
        if rp.is_relative_to(ws_res):
            rel = rp.relative_to(ws_res).as_posix()
            return rel or rp.name
    except Exception:
        pass
    try:
        home_res = HOME_DIR.resolve()
        if rp.is_relative_to(home_res):
            return "~/" + rp.relative_to(home_res).as_posix()
    except Exception:
        pass
    return rp.as_posix()


def _resolve_preview_file_info(
    raw_path: Any,
    preview_roots: tuple[pathlib.Path, ...] | None = None,
) -> tuple[str, str, bool]:
    """Return `(canonical_posix_path, rel_path, previewable)` for a candidate file path."""
    s = _unwrap_json_str(raw_path) if isinstance(raw_path, str) else str(raw_path or "").strip()
    if not s:
        return "", "", False
    if s.startswith("file:///"):
        s = urllib.parse.unquote(s[8:]).split("#")[0].strip()
    elif s.startswith("file://"):
        s = urllib.parse.unquote(s[7:]).split("#")[0].strip()
    if re.match(r"^/[A-Za-z]:/", s):
        s = s[1:]
    if not s:
        return "", "", False
    if _has_unsafe_raw_path(s, allow_absolute=True):
        return "", "", False
    p_cand = pathlib.Path(s)
    if not p_cand.is_absolute():
        if _has_unsafe_raw_path(s, allow_absolute=False):
            return "", "", False
        p_cand = WORKSPACE_ROOT / s
    try:
        rp = p_cand.resolve()
    except Exception:
        return "", "", False
    roots = preview_roots if preview_roots is not None else _get_preview_allowed_roots()
    if _is_sensitive_path(rp):
        return "", _format_display_rel_path(rp), False
    ps = rp.as_posix()
    rel = _format_display_rel_path(rp)
    previewable = _is_within_allowed_roots(rp, roots) and rp.is_file()
    return ps, rel, previewable


def _is_antigravity_ide_path(path_text: str) -> bool:
    """Return True if a binary/process path belongs to Antigravity IDE (or its ~/.gemini/bin hub)."""
    norm = str(path_text or "").replace("\\", "/").strip().lower()
    if not norm:
        return False
    if "antigravity ide" in norm:
        return True
    if "/.gemini/bin/agy" in norm:
        return True
    return False


def _is_valid_agy_bin(p: pathlib.Path, allow_ide: bool = False) -> bool:
    try:
        if not p.is_file():
            return False
        if not allow_ide:
            if _is_antigravity_ide_path(str(p)):
                return False
            try:
                if _is_antigravity_ide_path(str(p.resolve())):
                    return False
            except OSError:
                pass
        if os.name == "nt":
            # Strictly accept .exe on Windows; reject .cmd/.bat/extensionless shims
            return p.suffix.lower() == ".exe"
        return os.access(p, os.X_OK)
    except OSError:
        return False


def _find_agy_bin() -> str:
    global _AGY_BIN_CACHE
    env_bin = str(os.environ.get("AGY_CLI_BIN") or "").strip()
    now_m = time.monotonic()
    with _AGY_BIN_CACHE_LOCK:
        cached = _AGY_BIN_CACHE
        if cached is not None and cached[1] == env_bin and (now_m - cached[0]) < _AGY_BIN_CACHE_TTL_SEC:
            if not cached[2] or os.path.isfile(cached[2]):
                return cached[2]

    resolved = ""
    if env_bin:
        ep = pathlib.Path(env_bin).expanduser()
        if _is_valid_agy_bin(ep, allow_ide=True):
            resolved = str(ep)

    if not resolved:
        candidates: list[pathlib.Path] = []
        if os.name == "nt":
            candidates.extend([
                PROJECT_DIR / "bin" / "agy.exe",
                WORKSPACE_ROOT / "bin" / "agy.exe",
                HOME_DIR / ".agy" / "bin" / "agy.exe",
                HOME_DIR / ".antigravity" / "bin" / "agy.exe",
                HOME_DIR / ".local" / "bin" / "agy.exe",
            ])
            local_app = str(os.environ.get("LOCALAPPDATA") or "").strip()
            if local_app:
                la = pathlib.Path(local_app)
                candidates.extend([
                    la / "agy" / "bin" / "agy.exe",
                    la / "Programs" / "antigravity" / "bin" / "agy.exe",
                ])
        else:
            candidates.extend([
                PROJECT_DIR / "bin" / "agy",
                WORKSPACE_ROOT / "bin" / "agy",
                HOME_DIR / ".local" / "bin" / "agy",
                HOME_DIR / ".agy" / "bin" / "agy",
                HOME_DIR / ".antigravity" / "bin" / "agy",
                pathlib.Path("/opt/homebrew/bin/agy"),
                pathlib.Path("/usr/local/bin/agy"),
            ])

        for cand in candidates:
            if _is_valid_agy_bin(cand):
                resolved = str(cand)
                break

    if not resolved:
        if os.name == "nt":
            for name in ("agy.exe", "agy"):
                found = shutil.which(name)
                if found and _is_valid_agy_bin(pathlib.Path(found)):
                    resolved = str(found)
                    break
        else:
            found = shutil.which("agy")
            if found and _is_valid_agy_bin(pathlib.Path(found)):
                resolved = str(found)

    with _AGY_BIN_CACHE_LOCK:
        _AGY_BIN_CACHE = (now_m, env_bin, resolved)
    return resolved


def _build_cli_env() -> dict[str, str]:
    env = dict(os.environ)
    has_proxy = any(env.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"))
    if not has_proxy:
        for port in (7890, 7897, 10809):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.05):
                    px = f"http://127.0.0.1:{port}"
                    env["HTTP_PROXY"] = px
                    env["HTTPS_PROXY"] = px
                    env["ALL_PROXY"] = px
                    env["http_proxy"] = px
                    env["https_proxy"] = px
                    env["all_proxy"] = px
                    break
            except OSError:
                continue
    env["NO_PROXY"] = "127.0.0.1,localhost,::1"
    return env


# ---------------------------------------------------------------------------
# Antigravity Desktop Hub Discovery (Strict Desktop-vs-IDE Filtering)
# ---------------------------------------------------------------------------

_DESKTOP_HUB_CACHE_LOCK = threading.Lock()
_DESKTOP_HUB_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_DESKTOP_HUB_CACHE_TTL_SEC = 5.0

_HUB_LABEL_EXACT_MAP: dict[str, str] = {
    "orchestrator (neon)": "gemini-pro-orchestrator-neon",
    "orchestrator (carbon)": "gemini-pro-orchestrator",
    "orchestrator (argon)": "gemini-pro-orchestrator-argon",
    "gpt-oss 120b (medium)": "gpt-oss-120b-medium",
}


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _is_pid_alive(pid: int) -> bool:
    """Fast non-blocking check whether a process PID is currently alive."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes.wintypes as wt

            k32 = ctypes.windll.kernel32
            k32.OpenProcess.restype = wt.HANDLE
            k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
            k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
            k32.CloseHandle.argtypes = [wt.HANDLE]
            handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                exit_code = wt.DWORD(0)
                if k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return int(exit_code.value) == 259  # STILL_ACTIVE
                return True
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _win_query_process_exe_and_ppid(pid: int) -> tuple[bool, str, int]:
    """Zero-subprocess Win32 process probe (<0.2ms) returning `(alive, exe_path, parent_pid)`."""
    if pid <= 0 or os.name != "nt":
        return False, "", 0
    try:
        import ctypes.wintypes as wt

        class _ProcessBasicInfo(ctypes.Structure):
            _fields_ = [
                ("ExitStatus", ctypes.c_void_p),
                ("PebBaseAddress", ctypes.c_void_p),
                ("AffinityMask", ctypes.c_void_p),
                ("BasePriority", ctypes.c_void_p),
                ("UniqueProcessId", ctypes.c_void_p),
                ("InheritedFromUniqueProcessId", ctypes.c_void_p),
            ]

        k32 = ctypes.windll.kernel32
        nt = ctypes.windll.ntdll
        k32.OpenProcess.restype = wt.HANDLE
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
        k32.CloseHandle.argtypes = [wt.HANDLE]
        nt.NtQueryInformationProcess.argtypes = [wt.HANDLE, wt.ULONG, ctypes.c_void_p, wt.ULONG, ctypes.POINTER(wt.ULONG)]

        handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False, "", 0
        try:
            exit_code = wt.DWORD(0)
            if k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) and int(exit_code.value) != 259:
                return False, "", 0
            buf = ctypes.create_unicode_buffer(1024)
            sz = wt.DWORD(1024)
            exe = buf.value if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(sz)) else ""
            pbi = _ProcessBasicInfo()
            ret_len = wt.ULONG(0)
            st = nt.NtQueryInformationProcess(handle, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(ret_len))
            ppid = int(pbi.InheritedFromUniqueProcessId or 0) if st == 0 else 0
            return True, exe, ppid
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return _is_pid_alive(pid), "", 0


def _inspect_process_identity(pid: int) -> dict[str, Any]:
    """Return process identity metadata (`alive`, `pid`, `exe`, `ppid`, `parent_exe`, `cmdline`)."""
    pid_i = _safe_int(pid, 0)
    if pid_i <= 0:
        return {"alive": False, "pid": pid_i, "exe": "", "ppid": 0, "parent_exe": "", "cmdline": ""}
    if os.name == "nt":
        alive, exe, ppid = _win_query_process_exe_and_ppid(pid_i)
        if not alive:
            return {"alive": False, "pid": pid_i, "exe": "", "ppid": 0, "parent_exe": "", "cmdline": ""}
        parent_exe = ""
        if ppid > 0:
            p_alive, p_exe, _ = _win_query_process_exe_and_ppid(ppid)
            if p_alive and p_exe:
                parent_exe = p_exe
        return {"alive": True, "pid": pid_i, "exe": exe, "ppid": ppid, "parent_exe": parent_exe, "cmdline": ""}

    alive = _is_pid_alive(pid_i)
    if not alive:
        return {"alive": False, "pid": pid_i, "exe": "", "ppid": 0, "parent_exe": "", "cmdline": ""}
    exe = ""
    cmdline = ""
    ppid = 0
    parent_exe = ""
    proc_dir = pathlib.Path(f"/proc/{pid_i}")
    if proc_dir.is_dir():
        try:
            exe = os.readlink(proc_dir / "exe")
        except OSError:
            pass
        try:
            raw_cmd = (proc_dir / "cmdline").read_bytes()
            cmdline = " ".join(part.decode("utf-8", errors="replace") for part in raw_cmd.split(b"\x00") if part)
        except OSError:
            pass
        try:
            stat_txt = (proc_dir / "stat").read_text(encoding="utf-8", errors="replace")
            rparen = stat_txt.rfind(")")
            if rparen >= 0:
                fields = stat_txt[rparen + 2 :].split()
                if len(fields) >= 2:
                    ppid = _safe_int(fields[1], 0)
        except OSError:
            pass
        if ppid > 0:
            try:
                parent_exe = os.readlink(pathlib.Path(f"/proc/{ppid}/exe"))
            except OSError:
                pass
    else:
        try:
            res = subprocess.run(
                ["ps", "-o", "ppid=,command=", "-p", str(pid_i)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2,
            )
            ln = (res.stdout or "").strip()
            if ln:
                parts = ln.split(None, 1)
                ppid = _safe_int(parts[0], 0)
                cmdline = parts[1] if len(parts) > 1 else ""
                exe = cmdline.split()[0] if cmdline else ""
        except Exception:
            pass
    return {"alive": True, "pid": pid_i, "exe": exe, "ppid": ppid, "parent_exe": parent_exe, "cmdline": cmdline}


def _classify_hub_process_info(info: dict[str, Any]) -> str:
    """Classify a live Hub process into `'desktop'`, `'ide'`, or `'unknown'`.

    Strict IDE exclusion always takes precedence so Antigravity IDE (`Antigravity IDE.exe` /
    `~/.gemini/bin/agy.exe --hub`) can never hijack Antigravity Desktop Hub discovery even
    when its `hub_*.json` has a newer mtime.
    """
    exe = str(info.get("exe") or "").replace("\\", "/").strip().lower()
    parent_exe = str(info.get("parent_exe") or "").replace("\\", "/").strip().lower()
    cmdline = str(info.get("cmdline") or "").replace("\\", "/").strip().lower()
    parent_cmd = str(info.get("parent_cmd") or "").replace("\\", "/").strip().lower()

    exe_name = exe.rsplit("/", 1)[-1] if exe else ""
    parent_name = parent_exe.rsplit("/", 1)[-1] if parent_exe else ""

    # 1. Explicit Antigravity IDE exclusion (always checked first)
    if any("antigravity ide" in s for s in (exe, parent_exe, cmdline, parent_cmd)):
        return "ide"
    if exe_name in ("agy.exe", "agy"):
        if (
            "/.gemini/bin/" in exe
            or "--hub" in cmdline
            or "--hub-port" in cmdline
            or (parent_name and parent_name not in ("antigravity.exe", "antigravity"))
            or not parent_name
        ):
            return "ide"

    # 2. Explicit Antigravity Desktop identification
    if exe_name.startswith("language_server"):
        return "desktop"
    if exe_name in ("antigravity.exe", "antigravity") or parent_name in ("antigravity.exe", "antigravity"):
        return "desktop"
    if "--subclient_type hub" in cmdline or "--override_ide_name antigravity" in cmdline:
        return "desktop"
    if "/programs/antigravity/" in exe or "/antigravity.app/" in exe:
        return "desktop"

    return "unknown"


def _select_desktop_hub_candidates(
    daemon_dir: pathlib.Path | None = None,
    process_inspector: Any = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan `hub_*.json` files, exclude dead PIDs & IDE hubs, and rank Desktop hubs first."""
    d_dir = daemon_dir or DESKTOP_DAEMON_DIR
    inspector = process_inspector or _inspect_process_identity
    if not d_dir.is_dir():
        return [], []

    raw_entries: list[tuple[float, pathlib.Path]] = []
    try:
        for entry in d_dir.glob("hub_*.json"):
            try:
                if entry.is_file():
                    raw_entries.append((entry.stat().st_mtime, entry))
            except OSError:
                continue
    except OSError:
        return [], []

    ranked: list[tuple[int, float, dict[str, Any]]] = []
    excluded_ide: list[dict[str, Any]] = []

    for mtime, hub_path in raw_entries:
        try:
            raw = json.loads(hub_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue
        https_port = _safe_int(raw.get("httpsPort"), 0)
        http_port = _safe_int(raw.get("httpPort"), 0)
        csrf = str(raw.get("csrfToken") or "").strip()
        pid = _safe_int(raw.get("pid"), 0)
        if not csrf or (https_port <= 0 and http_port <= 0):
            continue

        if pid > 0:
            pinfo = inspector(pid) or {}
            if not pinfo.get("alive"):
                continue
            kind = _classify_hub_process_info(pinfo)
            if kind == "ide":
                excluded_ide.append({
                    "hub_file": hub_path.name,
                    "pid": pid,
                    "http_port": http_port,
                    "https_port": https_port,
                    "reason": "ide",
                })
                continue
            priority = 0 if kind == "desktop" else 1
            exe = str(pinfo.get("exe") or "")
            parent_exe = str(pinfo.get("parent_exe") or "")
        else:
            kind = "unknown"
            priority = 2
            exe = ""
            parent_exe = ""

        ranked.append((
            priority,
            -mtime,
            {
                "kind": kind,
                "hub_file": hub_path.name,
                "mtime": mtime,
                "pid": pid,
                "http_port": http_port,
                "https_port": https_port,
                "csrf_token": csrf,
                "ls_version": str(raw.get("lsVersion") or "").strip(),
                "exe": exe,
                "parent_exe": parent_exe,
            },
        ))

    ranked.sort(key=lambda item: (item[0], item[1]))
    excluded_ide.sort(key=lambda x: str(x.get("hub_file") or ""))
    return [item[2] for item in ranked], excluded_ide


def _hub_label_to_cli_model_id(label: str) -> str:
    """Map Desktop Hub display label (e.g. `Gemini 4 Neon (XHigh)`) to canonical CLI/ACP model ID."""
    raw = str(label or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in _HUB_LABEL_EXACT_MAP:
        return _HUB_LABEL_EXACT_MAP[low]

    m_tier = re.match(r"^(.+?)\s*\(([^()]+)\)\s*$", raw)
    base = m_tier.group(1).strip().lower() if m_tier else low
    tier = m_tier.group(2).strip().lower() if m_tier else ""

    if base.startswith("orchestrator"):
        if tier == "neon":
            return "gemini-pro-orchestrator-neon"
        if tier == "argon":
            return "gemini-pro-orchestrator-argon"
        if tier in ("carbon", ""):
            return "gemini-pro-orchestrator"
        return f"gemini-pro-orchestrator-{tier}"

    if base.startswith("claude "):
        slug = re.sub(r"[^a-z0-9]+", "-", base).strip("-")
    else:
        # Keep decimal dots in versions like `3.8` (`gemini-3.8-flash-high`)
        slug = re.sub(r"[^a-z0-9.]+", "-", base).strip("-")
    if tier:
        tier_slug = re.sub(r"[^a-z0-9]+", "-", tier).strip("-")
        if tier_slug:
            return f"{slug}-{tier_slug}"
    return slug


def _extract_hub_models_and_quotas(user_status: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Parse Desktop Hub `clientModelConfigs` into canonical models and Antigravity quota pools."""
    cfg_data = user_status.get("cascadeModelConfigData")
    cfgs = cfg_data.get("clientModelConfigs") if isinstance(cfg_data, dict) else []
    if not isinstance(cfgs, list):
        cfgs = []

    models: list[dict[str, Any]] = []
    pools: dict[str, dict[str, Any]] = {}
    seen_ids: set[str] = set()

    for item in cfgs:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        if not label:
            continue
        cli_id = _hub_label_to_cli_model_id(label)
        moa = item.get("modelOrAlias") if isinstance(item.get("modelOrAlias"), dict) else {}
        model_enum = str(moa.get("model") or moa.get("alias") or "").strip()
        qi = item.get("quotaInfo") if isinstance(item.get("quotaInfo"), dict) else {}
        rem_frac = qi.get("remainingFraction")
        rem_pct: float | None = None
        if isinstance(rem_frac, (int, float)) and not isinstance(rem_frac, bool):
            rem_pct = round(max(0.0, min(100.0, float(rem_frac) * 100.0)), 1)
        reset_time = str(qi.get("resetTime") or "").strip()

        if cli_id and cli_id not in seen_ids:
            seen_ids.add(cli_id)
            models.append({
                "id": cli_id,
                "label": label,
                "model_enum": model_enum,
                "remaining_pct": rem_pct,
                "reset_time": reset_time,
            })

        if rem_pct is not None:
            low_id = (cli_id or label).lower()
            pool_key = ""
            if "argon" in low_id:
                pool_key = "argon"
            elif "claude" in low_id or "opus" in low_id or "sonnet" in low_id or "gpt-oss" in low_id:
                pool_key = "opus"
            elif "neon" in low_id or "hydrogen" in low_id or "carbon" in low_id or "flash" in low_id or "gemini" in low_id:
                pool_key = "gemini"
            if pool_key:
                prev = pools.get(pool_key)
                if prev is None or rem_pct < float(prev.get("remaining_pct", 101.0)):
                    pools[pool_key] = {
                        "remaining_pct": rem_pct,
                        "reset_time": reset_time,
                    }

    return models, pools


def _post_hub_get_user_status(http_port: int, https_port: int, csrf: str, timeout: float = 1.5) -> dict[str, Any] | None:
    """Query `GetUserStatus` preferring loopback HTTP first, with zero raw-TCP HTTPS probing."""
    req_timeout = max(0.2, float(timeout or 1.5))
    urls: list[str] = []
    if http_port > 0:
        urls.append(f"http://127.0.0.1:{http_port}/exa.language_server_pb.LanguageServerService/GetUserStatus")
    if https_port > 0:
        urls.append(f"https://127.0.0.1:{https_port}/exa.language_server_pb.LanguageServerService/GetUserStatus")
    if not urls:
        return None

    ctx = ssl._create_unverified_context()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ctx),
    )
    for url in urls:
        req = urllib.request.Request(
            url,
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "X-Codeium-Csrf-Token": csrf,
            },
            method="POST",
        )
        try:
            with opener.open(req, timeout=req_timeout) as resp:
                if getattr(resp, "status", 200) != 200:
                    continue
                body = json.loads(resp.read(1048576).decode("utf-8", errors="replace"))
            if isinstance(body, dict) and isinstance(body.get("userStatus"), dict):
                return body
        except Exception:
            continue
    return None


def discover_desktop_hub_status(
    timeout: float = 1.5,
    force: bool = False,
    daemon_dir: pathlib.Path | None = None,
    process_inspector: Any = None,
    status_fetcher: Any = None,
) -> dict[str, Any]:
    """Discover the active Antigravity Desktop Hub (`language_server*`), strictly ignoring Antigravity IDE."""
    use_cache = daemon_dir is None and process_inspector is None and status_fetcher is None
    now = time.time()
    if use_cache and not force:
        with _DESKTOP_HUB_CACHE_LOCK:
            cached = _DESKTOP_HUB_CACHE.get("data")
            if isinstance(cached, dict) and (now - float(_DESKTOP_HUB_CACHE.get("ts") or 0.0)) < _DESKTOP_HUB_CACHE_TTL_SEC:
                cached_pid = _safe_int(cached.get("pid"), 0)
                if not cached.get("ok") or cached_pid <= 0 or _is_pid_alive(cached_pid):
                    return copy.deepcopy(cached)

    candidates, excluded_ide = _select_desktop_hub_candidates(
        daemon_dir=daemon_dir,
        process_inspector=process_inspector,
    )
    fetcher = status_fetcher or _post_hub_get_user_status

    for cand in candidates[:4]:
        body = fetcher(cand["http_port"], cand["https_port"], cand["csrf_token"], timeout)
        if not isinstance(body, dict):
            continue
        us = body.get("userStatus")
        if not isinstance(us, dict):
            continue
        user_tier = us.get("userTier") if isinstance(us.get("userTier"), dict) else {}
        plan_status = us.get("planStatus") if isinstance(us.get("planStatus"), dict) else {}
        plan_info = plan_status.get("planInfo") if isinstance(plan_status.get("planInfo"), dict) else {}
        models, quota_pools = _extract_hub_models_and_quotas(us)
        avail_ids = [str(m.get("id") or "") for m in models if m.get("id")]
        tier_name = str(user_tier.get("name") or "").strip()
        plan_name = str(plan_info.get("planName") or tier_name).strip()

        res: dict[str, Any] = {
            "ok": True,
            "source": str(cand.get("kind") or "unknown"),
            "hub_file": str(cand.get("hub_file") or ""),
            "pid": _safe_int(cand.get("pid"), 0),
            "http_port": _safe_int(cand.get("http_port"), 0),
            "https_port": _safe_int(cand.get("https_port"), 0),
            "ls_version": str(cand.get("ls_version") or ""),
            "email": str(us.get("email") or "").strip(),
            "name": str(us.get("name") or "").strip(),
            "tier_name": tier_name,
            "tier_id": str(user_tier.get("id") or "").strip(),
            "plan_name": plan_name,
            "models": models,
            "available_model_ids": avail_ids,
            "neon_available": any("neon" in mid.lower() for mid in avail_ids),
            "quota_pools": quota_pools,
            "excluded_ide_hubs": excluded_ide,
        }
        if use_cache:
            with _DESKTOP_HUB_CACHE_LOCK:
                _DESKTOP_HUB_CACHE["ts"] = time.time()
                _DESKTOP_HUB_CACHE["data"] = copy.deepcopy(res)
        return res

    fail_res: dict[str, Any] = {
        "ok": False,
        "source": "",
        "hub_file": "",
        "pid": 0,
        "http_port": 0,
        "https_port": 0,
        "ls_version": "",
        "email": "",
        "name": "",
        "tier_name": "",
        "tier_id": "",
        "plan_name": "",
        "models": [],
        "available_model_ids": [],
        "neon_available": False,
        "quota_pools": {},
        "excluded_ide_hubs": excluded_ide,
    }
    if use_cache:
        with _DESKTOP_HUB_CACHE_LOCK:
            _DESKTOP_HUB_CACHE["ts"] = time.time()
            _DESKTOP_HUB_CACHE["data"] = copy.deepcopy(fail_res)
    return fail_res


def _build_public_desktop_hub_summary(hub: dict[str, Any] | None, include_email: bool = False) -> dict[str, Any]:
    h = hub if isinstance(hub, dict) else {}
    excluded = [
        {
            "hub_file": str(item.get("hub_file") or ""),
            "pid": _safe_int(item.get("pid"), 0),
            "reason": str(item.get("reason") or "ide"),
        }
        for item in (h.get("excluded_ide_hubs") or [])
        if isinstance(item, dict)
    ]
    out: dict[str, Any] = {
        "online": bool(h.get("ok")),
        "source": str(h.get("source") or ""),
        "hub_file": str(h.get("hub_file") or ""),
        "pid": _safe_int(h.get("pid"), 0),
        "tier_name": str(h.get("tier_name") or ""),
        "plan_name": str(h.get("plan_name") or ""),
        "neon_available": bool(h.get("neon_available")),
        "available_models_count": len(h.get("available_model_ids") or []),
        "excluded_ide_hubs_count": len(excluded),
        "excluded_ide_hubs": excluded,
    }
    if include_email:
        out["account"] = str(h.get("email") or "")
    return out


_LOCAL_BRIDGE_CACHE_LOCK = threading.Lock()
_LOCAL_BRIDGE_INIT_EVT = threading.Event()
_LOCAL_BRIDGE_CACHE: dict[str, Any] = {
    "ts": 0.0,
    "data": None,
    "last_good_ts": 0.0,
    "last_good": None,
    "refreshing": False,
}


_QQ_BRIDGE_BASE_URL = "http://127.0.0.1:8788"
_QQ_BRIDGE_MAX_BYTES = 2 * 1024 * 1024
_QQ_QUOTAS_ALLOWED_KEYS: tuple[str, ...] = (
    "account",
    "ls_account_email",
    "desktop_ls_email",
    "ls_quota_live",
    "ls_quota_note",
    "active_google_account",
    "follow_desktop_account",
    "auto_failover_google",
    "google_accounts",
    "pools",
    "catalog",
)
_QQ_SWITCH_TARGET_MAP: dict[str, str] = {
    "group": "group",
    "dm": "dm",
    "both": "both",
    "private": "dm",
    "default": "dm",
    "active": "dm",
    "all": "both",
}
_QQ_CFG_BOOL_KEYS: frozenset[str] = frozenset({
    "bot_enabled",
    "auto_quick_login",
    "boot_autostart",
    "group_reply_enabled",
    "all_groups_at_only",
    "dm_task_only",
    "enable_user_profiling",
    "meme_collect_enabled",
    "smart_free_chat",
    "plus_one_repeat_enabled",
    "no_at_in_reply",
    "quote_reply_in_group",
    "auto_anti_bot_loop",
    "auto_clean_enabled",
})
_QQ_CFG_ACTION_KEYS: frozenset[str] = frozenset({
    "clear_group_memory",
    "clear_user_profiles",
    "reset_usage_stats",
})
_QQ_CFG_FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "owner_qqs",
    "home_channel",
    "manual_stopped",
    "last_auto_clean_ts",
    "last_auto_clean_info",
})
_QQ_STORAGE_TARGETS: frozenset[str] = frozenset({
    "safe_all",
    "napcat_cache",
    "snowluma_cache",
    "hermes_db_logs",
    "qq_memory",
    "scratch_offload",
})
_QQ_ID_RE = re.compile(r"^[0-9]{5,15}$")
_QQ_GROUP_ID_RE = re.compile(r"^[0-9]{4,20}$")
_QQ_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_QQ_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9._%+:@|/ -]{1,160}$")


def _invalidate_local_bridge_cache() -> None:
    """Clear local bridge status cache timestamp so subsequent status reads fetch fresh upstream state."""
    with _LOCAL_BRIDGE_CACHE_LOCK:
        _LOCAL_BRIDGE_CACHE["ts"] = 0.0
        _LOCAL_BRIDGE_CACHE["data"] = None


def _bridge_request_json(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 6.0,
    max_bytes: int = _QQ_BRIDGE_MAX_BYTES,
) -> tuple[int, dict[str, Any]]:
    """Strict loopback-only JSON request helper against hardcoded 127.0.0.1:8788 via _DIRECT_OPENER."""
    m = str(method or "GET").strip().upper()
    if m not in ("GET", "POST"):
        return 400, {"ok": False, "error": "unsupported bridge method"}
    p = str(path or "").strip()
    if not p.startswith("/") or "://" in p or "\r" in p or "\n" in p:
        return 400, {"ok": False, "error": "invalid bridge path"}
    url = f"{_QQ_BRIDGE_BASE_URL}{p}"
    data_bytes: bytes | None = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=m)
    cap = max(1024, int(max_bytes or _QQ_BRIDGE_MAX_BYTES))
    try:
        with _DIRECT_OPENER.open(req, timeout=max(0.5, float(timeout or 6.0))) as resp:
            raw = resp.read(cap + 1)
            if len(raw) > cap:
                return 502, {"ok": False, "error": "QQ Bot 响应体积超过上限"}
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict):
                return int(getattr(resp, "status", 200)), parsed
            return 502, {"ok": False, "error": "QQ Bot 返回格式异常"}
    except urllib.error.HTTPError as he:
        err_body: dict[str, Any] = {}
        try:
            raw_e = he.read(min(cap, 65536))
            if raw_e:
                dec_e = json.loads(raw_e.decode("utf-8", errors="replace"))
                if isinstance(dec_e, dict):
                    err_body = dec_e
        except Exception:
            err_body = {}
        code = int(getattr(he, "code", 502) or 502)
        if err_body:
            err_body.setdefault("ok", False)
            return code, err_body
        return code, {"ok": False, "error": f"QQ Bot 桥接返回 HTTP {code}"}
    except Exception:
        return 503, {"ok": False, "qqbot_available": False, "error": "本机未启用 QQ Bot 服务"}


def _project_qqbot_quotas(raw_quotas: Any) -> dict[str, Any]:
    if not isinstance(raw_quotas, dict):
        return {}
    return {k: raw_quotas[k] for k in _QQ_QUOTAS_ALLOWED_KEYS if k in raw_quotas}


_QQBOT_SCENE_USAGE_CACHE_LOCK = threading.Lock()
_QQBOT_SCENE_USAGE_CACHE: dict[str, Any] = {
    "path": "",
    "mtime_ns": -1,
    "size": -1,
    "data": None,
}


def _empty_qqbot_scene_usage() -> dict[str, Any]:
    return {
        "available": False,
        "totals": {
            "calls": 0,
            "group_calls": 0,
            "dm_calls": 0,
            "vision_calls": 0,
            "tokens": 0,
            "quota_cost_pct": 0.0,
            "cost_cny": 0.0,
        },
        "by_model": {},
        "by_scene": [],
    }


def _resolve_qqbot_usage_stats_path() -> pathlib.Path:
    env_path = str(os.environ.get("AGY_QQBOT_USAGE_STATS_FILE") or "").strip()
    if env_path:
        return pathlib.Path(env_path).expanduser()
    candidates = (
        PROJECT_DIR.parent / "hermes-agy-bridge" / "usage_stats.json",
        WORKSPACE_ROOT / "projects" / "hermes-agy-bridge" / "usage_stats.json",
    )
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return candidates[0]


def _read_qqbot_scene_usage(stats_path: pathlib.Path | None = None) -> dict[str, Any]:
    """Read QQ-Bot-only usage strictly from `usage_stats.json['scene_models']` (mtime-cached)."""
    target = stats_path if stats_path is not None else _resolve_qqbot_usage_stats_path()
    try:
        if not target.is_file():
            return _empty_qqbot_scene_usage()
        st = target.stat()
    except OSError:
        return _empty_qqbot_scene_usage()

    path_key = str(target)
    mtime_ns = int(getattr(st, "st_mtime_ns", 0))
    size = int(getattr(st, "st_size", 0))
    use_cache = stats_path is None
    if use_cache:
        with _QQBOT_SCENE_USAGE_CACHE_LOCK:
            if (
                _QQBOT_SCENE_USAGE_CACHE["path"] == path_key
                and _QQBOT_SCENE_USAGE_CACHE["mtime_ns"] == mtime_ns
                and _QQBOT_SCENE_USAGE_CACHE["size"] == size
                and isinstance(_QQBOT_SCENE_USAGE_CACHE["data"], dict)
            ):
                return copy.deepcopy(_QQBOT_SCENE_USAGE_CACHE["data"])

    try:
        raw = target.read_text(encoding="utf-8", errors="replace")
        parsed = json.loads(raw)
    except Exception:
        return _empty_qqbot_scene_usage()

    if not isinstance(parsed, dict):
        return _empty_qqbot_scene_usage()
    scene_models = parsed.get("scene_models")
    if not isinstance(scene_models, dict):
        return _empty_qqbot_scene_usage()

    def _safe_int(val: Any) -> int:
        if isinstance(val, bool) or val is None:
            return 0
        try:
            iv = int(val)
            return iv if iv > 0 else 0
        except (TypeError, ValueError):
            return 0

    def _safe_float(val: Any) -> float:
        if isinstance(val, bool) or val is None:
            return 0.0
        try:
            fv = float(val)
            return fv if (math.isfinite(fv) and fv > 0.0) else 0.0
        except (TypeError, ValueError):
            return 0.0

    totals_calls = 0
    totals_group = 0
    totals_dm = 0
    totals_vision = 0
    totals_tokens = 0
    totals_quota = 0.0
    totals_cny = 0.0
    by_model: dict[str, dict[str, Any]] = {}
    by_scene: list[dict[str, Any]] = []

    for raw_scene, models_map in scene_models.items():
        sc = str(raw_scene or "").strip()
        if not sc.startswith("QQ") or not isinstance(models_map, dict):
            continue
        is_group = sc.startswith("QQ群聊")
        is_dm = sc.startswith("QQ私聊")
        is_vision = sc.startswith("QQ视觉")

        sc_calls = 0
        sc_tokens = 0
        sc_quota = 0.0
        sc_cny = 0.0

        for raw_mid, bucket in models_map.items():
            mid = str(raw_mid or "").strip()
            if not mid or not isinstance(bucket, dict):
                continue
            calls = _safe_int(bucket.get("calls"))
            if bucket.get("total_tokens") is not None:
                tokens = _safe_int(bucket.get("total_tokens"))
            elif bucket.get("tokens") is not None:
                tokens = _safe_int(bucket.get("tokens"))
            else:
                tokens = _safe_int(bucket.get("prompt_tokens")) + _safe_int(bucket.get("completion_tokens"))
            quota_pct = _safe_float(bucket.get("quota_cost_pct"))
            if bucket.get("cost_cny") is not None:
                cost_cny = _safe_float(bucket.get("cost_cny"))
            elif bucket.get("est_cost_cny") is not None:
                cost_cny = _safe_float(bucket.get("est_cost_cny"))
            else:
                cost_cny = _safe_float(bucket.get("consumed_cny"))

            if calls <= 0 and tokens <= 0 and quota_pct <= 0.0 and cost_cny <= 0.0:
                continue

            g_calls = calls if is_group else 0
            d_calls = calls if is_dm else 0
            v_calls = calls if is_vision else 0

            sc_calls += calls
            sc_tokens += tokens
            sc_quota += quota_pct
            sc_cny += cost_cny

            totals_calls += calls
            totals_group += g_calls
            totals_dm += d_calls
            totals_vision += v_calls
            totals_tokens += tokens
            totals_quota += quota_pct
            totals_cny += cost_cny

            m_entry = by_model.get(mid)
            if m_entry is None:
                m_entry = {
                    "calls": 0,
                    "group_calls": 0,
                    "dm_calls": 0,
                    "vision_calls": 0,
                    "tokens": 0,
                    "quota_cost_pct": 0.0,
                    "cost_cny": 0.0,
                }
                by_model[mid] = m_entry
            m_entry["calls"] += calls
            m_entry["group_calls"] += g_calls
            m_entry["dm_calls"] += d_calls
            m_entry["vision_calls"] += v_calls
            m_entry["tokens"] += tokens
            m_entry["quota_cost_pct"] += quota_pct
            m_entry["cost_cny"] += cost_cny

        if sc_calls > 0 or sc_tokens > 0 or sc_quota > 0.0 or sc_cny > 0.0:
            by_scene.append({
                "scene": sc,
                "calls": sc_calls,
                "tokens": sc_tokens,
                "quota_cost_pct": round(sc_quota, 3),
                "cost_cny": round(sc_cny, 4),
            })

    for m_entry in by_model.values():
        m_entry["quota_cost_pct"] = round(float(m_entry["quota_cost_pct"]), 3)
        m_entry["cost_cny"] = round(float(m_entry["cost_cny"]), 4)

    by_scene.sort(key=lambda item: (-int(item["calls"]), str(item["scene"])))

    result: dict[str, Any] = {
        "available": True,
        "totals": {
            "calls": totals_calls,
            "group_calls": totals_group,
            "dm_calls": totals_dm,
            "vision_calls": totals_vision,
            "tokens": totals_tokens,
            "quota_cost_pct": round(totals_quota, 3),
            "cost_cny": round(totals_cny, 4),
        },
        "by_model": by_model,
        "by_scene": by_scene,
    }

    if use_cache:
        with _QQBOT_SCENE_USAGE_CACHE_LOCK:
            _QQBOT_SCENE_USAGE_CACHE["path"] = path_key
            _QQBOT_SCENE_USAGE_CACHE["mtime_ns"] = mtime_ns
            _QQBOT_SCENE_USAGE_CACHE["size"] = size
            _QQBOT_SCENE_USAGE_CACHE["data"] = result
        return copy.deepcopy(result)
    return result


def _probe_local_bridge_once(timeout_sec: float, *, refresh_upstream: bool = False) -> dict[str, Any] | None:
    result: dict[str, Any] | None = None
    path = "/api/status?refresh=1" if refresh_upstream else "/api/status"
    try:
        with _DIRECT_OPENER.open(f"{_QQ_BRIDGE_BASE_URL}{path}", timeout=timeout_sec) as r:
            if getattr(r, "status", 200) == 200:
                raw = r.read(_QQ_BRIDGE_MAX_BYTES + 1)
                if len(raw) <= _QQ_BRIDGE_MAX_BYTES:
                    data = json.loads(raw.decode("utf-8", errors="replace"))
                    if isinstance(data, dict) and any(
                        k in data for k in ("bridge_online", "gateway_online", "active_model", "quotas", "ai_usage", "dm_cascade_ids")
                    ):
                        result = data
    except Exception:
        result = None
    now = time.time()
    with _LOCAL_BRIDGE_CACHE_LOCK:
        _LOCAL_BRIDGE_CACHE["ts"] = now
        _LOCAL_BRIDGE_CACHE["data"] = result
        if isinstance(result, dict):
            _LOCAL_BRIDGE_CACHE["last_good"] = result
            _LOCAL_BRIDGE_CACHE["last_good_ts"] = now
    _LOCAL_BRIDGE_INIT_EVT.set()
    return result


def _trigger_local_bridge_bg_refresh(timeout_sec: float = 2.5) -> None:
    with _LOCAL_BRIDGE_CACHE_LOCK:
        if _LOCAL_BRIDGE_CACHE.get("refreshing"):
            return
        _LOCAL_BRIDGE_CACHE["refreshing"] = True

    def _bg() -> None:
        try:
            _probe_local_bridge_once(timeout_sec)
        finally:
            with _LOCAL_BRIDGE_CACHE_LOCK:
                _LOCAL_BRIDGE_CACHE["refreshing"] = False

    threading.Thread(target=_bg, name="local-bridge-refresh", daemon=True).start()


def _fetch_local_bridge_status(
    force: bool = False,
    timeout_sec: float = 2.5,
    allow_stale: bool = True,
    nonblocking: bool = False,
    refresh_upstream: bool = False,
    wait_if_cold: bool = False,
) -> dict[str, Any] | None:
    """Optional loopback query to local bridge status API (127.0.0.1:8788/api/status), cached 15s with SWR."""
    now = time.time()
    if not force:
        wait_existing_bg = False
        with _LOCAL_BRIDGE_CACHE_LOCK:
            cached = _LOCAL_BRIDGE_CACHE.get("data")
            ts_val = float(_LOCAL_BRIDGE_CACHE.get("ts") or 0.0)
            age = now - ts_val
            lg = _LOCAL_BRIDGE_CACHE.get("last_good")
            lg_fresh = isinstance(lg, dict) and (now - float(_LOCAL_BRIDGE_CACHE.get("last_good_ts") or 0.0)) < 600.0
            if isinstance(cached, dict) and age < 15.0:
                return dict(cached)
            # Negative cache (15s for fast/nonblocking callers, 5s for longer quota calls) avoids repeated stalls
            neg_ttl = 15.0 if (nonblocking or timeout_sec <= 1.2) else 5.0
            if ts_val > 0.0 and cached is None and age < neg_ttl:
                return dict(lg) if (allow_stale and lg_fresh) else None
            is_cold = (ts_val <= 0.0) and (not lg_fresh)
            if nonblocking:
                if is_cold and wait_if_cold:
                    if _LOCAL_BRIDGE_CACHE.get("refreshing"):
                        wait_existing_bg = True
                        need_bg = False
                        stale_ret = None
                    else:
                        need_bg = False
                        stale_ret = None
                else:
                    stale_ret = dict(lg) if (allow_stale and lg_fresh) else None
                    need_bg = True
            else:
                stale_ret = None
                need_bg = False
        if wait_existing_bg:
            _LOCAL_BRIDGE_INIT_EVT.wait(timeout=min(2.5, max(0.5, float(timeout_sec or 1.8))))
            with _LOCAL_BRIDGE_CACHE_LOCK:
                c2 = _LOCAL_BRIDGE_CACHE.get("data")
                if isinstance(c2, dict):
                    return dict(c2)
                lg2 = _LOCAL_BRIDGE_CACHE.get("last_good")
                if allow_stale and isinstance(lg2, dict):
                    return dict(lg2)
            return None
        if nonblocking and need_bg:
            _trigger_local_bridge_bg_refresh(max(2.5, float(timeout_sec or 2.5)))
            return stale_ret

    result = _probe_local_bridge_once(max(0.5, float(timeout_sec or 2.5)), refresh_upstream=refresh_upstream)
    if isinstance(result, dict):
        return dict(result)
    if allow_stale:
        with _LOCAL_BRIDGE_CACHE_LOCK:
            lg = _LOCAL_BRIDGE_CACHE.get("last_good")
            if isinstance(lg, dict) and (time.time() - float(_LOCAL_BRIDGE_CACHE.get("last_good_ts") or 0.0)) < 600.0:
                return dict(lg)
    return None


def check_qqbot_available(
    nonblocking: bool = False,
    *,
    wait_if_cold: bool = False,
    timeout_sec: float = 2.5,
) -> bool:
    """Verify actual HTTP JSON status response from local optional QQ Bot API (127.0.0.1:8788)."""
    return _fetch_local_bridge_status(
        timeout_sec=timeout_sec,
        nonblocking=nonblocking,
        wait_if_cold=wait_if_cold,
    ) is not None


_OFFLOAD_DAEMON_BASE_URL = "http://127.0.0.1:18796"
_OFFLOAD_DAEMON_MAX_BYTES = 2 * 1024 * 1024
_OFFLOAD_CACHE_LOCK = threading.Lock()
_OFFLOAD_INIT_EVT = threading.Event()
_OFFLOAD_CACHE: dict[str, Any] = {
    "base_url": "",
    "ts": 0.0,
    "available": None,
    "last_good_ts": 0.0,
    "refreshing": False,
    "refreshing_url": "",
}
_OFFLOAD_TARGET_URL_RE = re.compile(r"^https://gemini\.google\.com/(u/[0-9]+/)?app\Z")
_OFFLOAD_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+():-]{0,63}\Z")
_OFFLOAD_TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}\Z")
_OFFLOAD_VALID_MODES: frozenset[str] = frozenset({"task", "chat"})
_OFFLOAD_CANONICAL_MODELS: tuple[str, ...] = (
    "4 Neon",
    "4 Hydrogen",
    "4 Carbon",
    "Auto",
)
_OFFLOAD_DEFAULT_MODEL = "4 Neon"
_OFFLOAD_MODEL_ALIAS_MAP: dict[str, str] = {
    "4 neon": "4 Neon",
    "4-neon": "4 Neon",
    "4neon": "4 Neon",
    "gemini neon": "4 Neon",
    "gemini-neon": "4 Neon",
    "gemini 4 neon": "4 Neon",
    "gemini-4-neon": "4 Neon",
    "neon": "4 Neon",
    "4 hydrogen": "4 Hydrogen",
    "4-hydrogen": "4 Hydrogen",
    "4hydrogen": "4 Hydrogen",
    "gemini hydrogen": "4 Hydrogen",
    "gemini-hydrogen": "4 Hydrogen",
    "gemini 4 hydrogen": "4 Hydrogen",
    "gemini-4-hydrogen": "4 Hydrogen",
    "hydrogen": "4 Hydrogen",
    "4 carbon": "4 Carbon",
    "4-carbon": "4 Carbon",
    "4carbon": "4 Carbon",
    "gemini carbon": "4 Carbon",
    "gemini-carbon": "4 Carbon",
    "gemini 4 carbon": "4 Carbon",
    "gemini-4-carbon": "4 Carbon",
    "carbon": "4 Carbon",
    "auto": "Auto",
    "自动": "Auto",
}
_OFFLOAD_VALID_THINKING_LEVELS: tuple[str, ...] = ("low", "medium", "high")
_OFFLOAD_VALID_THINKING_LEVEL_SET: frozenset[str] = frozenset(_OFFLOAD_VALID_THINKING_LEVELS)
_OFFLOAD_DEFAULT_THINKING_LEVEL = "medium"
_OFFLOAD_ARCHIVE_REMOTE_FILTERS: frozenset[str] = frozenset({"all", "active", "deleted"})
_OFFLOAD_ARCHIVE_TEXT_MAX_BYTES = 256 * 1024
_OFFLOAD_ARCHIVE_DELETE_MAX_IDS = 100
_OFFLOAD_POLICY_CANONICAL_PRESETS: tuple[str, ...] = (
    "auto_smart",
    "files_only",
    "heavy_coding",
    "custom",
    "manual_only",
)
_OFFLOAD_POLICY_PRESET_ALIASES: dict[str, str] = {
    "hydrogen_to_neon": "auto_smart",
    "heavy_only": "heavy_coding",
}
_OFFLOAD_POLICY_PRESETS: frozenset[str] = frozenset(
    (*_OFFLOAD_POLICY_CANONICAL_PRESETS, *_OFFLOAD_POLICY_PRESET_ALIASES.keys())
)
_OFFLOAD_POLICY_CUSTOM_PROMPT_MAX_CHARS = 800
_OFFLOAD_POLICY_DEFAULT_COOLDOWN_S = 8
_OFFLOAD_TASK_STATUS_FILTERS: frozenset[str] = frozenset({
    "all",
    "running",
    "queued",
    "ok",
    "error",
    "cancelled",
})
_OFFLOAD_CFG_ALLOWED_KEYS: frozenset[str] = frozenset({
    "enabled",
    "default_mode",
    "account_index",
    "target_url",
    "target_model",
    "target_thinking_level",
    "window_limit",
    "remaining_pct",
    "reset_circuit_breaker",
    "max_concurrency",
    "policy",
})
_OFFLOAD_POLICY_ALLOWED_KEYS: frozenset[str] = frozenset({
    "preset",
    "commander_model",
    "executor_mode",
    "executor_model",
    "executor_thinking_level",
    "min_lines",
    "min_tokens",
    "auto_verify_by_commander",
    "direct_to_disk_default",
    "custom_prompt",
    "task_cooldown_s",
    "visible_browser",
})
_OFFLOAD_BROWSER_ALLOWED_KEYS: tuple[str, ...] = (
    "state",
    "visible",
    "logged_in",
    "current_url",
    "last_error",
    "last_checked_at",
    "message",
)
_OFFLOAD_QUOTA_ALLOWED_KEYS: tuple[str, ...] = (
    "remaining_pct",
    "window_hours",
    "window_used",
    "window_limit",
    "circuit_breaker_tripped",
    "circuit_reason",
    "saved_tokens_today",
    "saved_tokens_total",
    "saved_calls_today",
    "saved_calls_total",
    "estimated_quota_saved_pct",
)
_OFFLOAD_POLICY_STATUS_KEYS: tuple[str, ...] = (
    "preset",
    "commander_model",
    "executor_mode",
    "executor_model",
    "executor_thinking_level",
    "min_lines",
    "min_tokens",
    "auto_verify_by_commander",
    "direct_to_disk_default",
    "custom_prompt",
    "task_cooldown_s",
    "visible_browser",
)
_OFFLOAD_TASK_ALLOWED_KEYS: tuple[str, ...] = (
    "id",
    "task_id",
    "parent_job_id",
    "subtask_label",
    "conversation_policy",
    "summary",
    "task_summary",
    "mode",
    "model",
    "thinking_level",
    "source",
    "status",
    "stage",
    "prompt_preview",
    "output_preview",
    "target_file_path",
    "duration_s",
    "saved_tokens",
    "receipt_code",
    "error_code",
    "error_message",
    "created_at",
    "started_at",
    "finished_at",
    "updated_at",
    "progress_pct",
    "conv_url",
    "remote_conv_id",
    "remote_deleted",
    "archive_available",
    "is_legacy",
)
_OFFLOAD_ARCHIVE_ITEM_ALLOWED_KEYS: tuple[str, ...] = (
    "task_id",
    "id",
    "parent_job_id",
    "subtask_label",
    "summary",
    "task_summary",
    "mode",
    "model",
    "thinking_level",
    "source",
    "status",
    "conversation_policy",
    "conv_url",
    "remote_conv_id",
    "remote_deleted",
    "remote_deleted_at",
    "local_deleted",
    "created_at",
    "updated_at",
    "finished_at",
    "duration_s",
    "saved_tokens",
    "receipt_code",
    "prompt_preview",
    "response_preview",
    "output_preview",
    "prompt_chars",
    "response_chars",
)
_OFFLOAD_STATS_ALLOWED_KEYS: tuple[str, ...] = (
    "today",
    "week",
    "all_time",
    "by_mode",
    "by_model",
    "by_source",
    "window",
    "quota",
)
_OFFLOAD_OFFLINE_ERROR_PAYLOAD: dict[str, Any] = {
    "ok": False,
    "offload_available": False,
    "error": "本机未启动算力外包服务",
}


def _normalize_offload_model_name(raw: Any, *, default: str = "") -> str:
    """Normalize offload model names (mapping legacy 'Gemini Neon' -> '4 Neon' and canonical aliases)."""
    if not isinstance(raw, str):
        return default
    s = " ".join(raw.strip().split())
    if not s:
        return default
    mapped = _OFFLOAD_MODEL_ALIAS_MAP.get(s.lower())
    if mapped is not None:
        return mapped
    return s


def _normalize_offload_thinking_level(raw: Any, *, default: str = "") -> str:
    """Return canonical thinking level ('low'|'medium'|'high') or default if unset/unrecognized."""
    if not isinstance(raw, str):
        return default
    s = raw.strip().lower()
    if s in _OFFLOAD_VALID_THINKING_LEVEL_SET:
        return s
    return default


def _normalized_offload_base_url() -> str:
    """Validate and return loopback-only offload daemon base URL."""
    base = str(_OFFLOAD_DAEMON_BASE_URL or "").strip().rstrip("/")
    try:
        parsed = urllib.parse.urlparse(base)
    except Exception:
        return ""
    if parsed.scheme != "http" or (parsed.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
        return ""
    if parsed.path not in ("", "/") or parsed.params or parsed.query or parsed.fragment:
        return ""
    return base


def _invalidate_offload_cache() -> None:
    """Clear local offload daemon availability cache so subsequent checks probe fresh state."""
    with _OFFLOAD_CACHE_LOCK:
        _OFFLOAD_CACHE["ts"] = 0.0
        _OFFLOAD_CACHE["available"] = None
        _OFFLOAD_CACHE["last_good_ts"] = 0.0


def _mark_offload_cache(available: bool, base_url: str) -> None:
    now = time.time()
    with _OFFLOAD_CACHE_LOCK:
        _OFFLOAD_CACHE["base_url"] = base_url
        _OFFLOAD_CACHE["ts"] = now
        _OFFLOAD_CACHE["available"] = bool(available)
        if available:
            _OFFLOAD_CACHE["last_good_ts"] = now
    _OFFLOAD_INIT_EVT.set()


def _offload_request_json(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 8.0,
    max_bytes: int = _OFFLOAD_DAEMON_MAX_BYTES,
) -> tuple[int, dict[str, Any]]:
    """Strict loopback-only JSON request helper against local offload daemon (127.0.0.1:18796) via _DIRECT_OPENER."""
    m = str(method or "GET").strip().upper()
    if m not in ("GET", "POST"):
        return 400, {"ok": False, "error": "unsupported offload method"}
    p = str(path or "").strip()
    if not p.startswith("/") or "://" in p or "\r" in p or "\n" in p or "\\" in p:
        return 400, {"ok": False, "error": "invalid offload path"}
    base = _normalized_offload_base_url()
    if not base:
        return 500, {"ok": False, "error": "invalid offload daemon address"}
    url = f"{base}{p}"
    data_bytes: bytes | None = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data_bytes = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=m)
    cap = max(1024, min(_OFFLOAD_DAEMON_MAX_BYTES, int(max_bytes or _OFFLOAD_DAEMON_MAX_BYTES)))
    try:
        with _DIRECT_OPENER.open(req, timeout=max(0.5, float(timeout or 8.0))) as resp:
            raw = resp.read(cap + 1)
            if len(raw) > cap:
                return 502, {"ok": False, "error": "算力外包服务响应体积超过上限"}
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict):
                st = int(getattr(resp, "status", 200))
                if 200 <= st < 300:
                    _mark_offload_cache(True, base)
                return st, parsed
            return 502, {"ok": False, "error": "算力外包服务返回格式异常"}
    except urllib.error.HTTPError as he:
        err_body: dict[str, Any] = {}
        try:
            raw_e = he.read(min(cap, 65536))
            if raw_e:
                dec_e = json.loads(raw_e.decode("utf-8", errors="replace"))
                if isinstance(dec_e, dict):
                    err_body = dec_e
        except Exception:
            err_body = {}
        code = int(getattr(he, "code", 502) or 502)
        if err_body:
            err_body.setdefault("ok", False)
            return code, err_body
        return code, {"ok": False, "error": f"算力外包服务返回 HTTP {code}"}
    except Exception:
        _mark_offload_cache(False, base)
        return 503, dict(_OFFLOAD_OFFLINE_ERROR_PAYLOAD)


def _probe_offload_health_once(timeout_sec: float = 1.2) -> bool:
    base = _normalized_offload_base_url()
    if not base:
        return False
    ok = False
    try:
        with _DIRECT_OPENER.open(f"{base}/health", timeout=max(0.3, float(timeout_sec or 1.2))) as r:
            if getattr(r, "status", 200) == 200:
                raw = r.read(_OFFLOAD_DAEMON_MAX_BYTES + 1)
                if len(raw) <= _OFFLOAD_DAEMON_MAX_BYTES:
                    data = json.loads(raw.decode("utf-8", errors="replace"))
                    if isinstance(data, dict) and data.get("ok") is True:
                        ok = True
    except Exception:
        ok = False
    _mark_offload_cache(ok, base)
    return ok


def _trigger_offload_bg_refresh(timeout_sec: float = 1.5) -> None:
    base = _normalized_offload_base_url()
    if not base:
        return
    with _OFFLOAD_CACHE_LOCK:
        if _OFFLOAD_CACHE.get("refreshing") and _OFFLOAD_CACHE.get("refreshing_url") == base:
            return
        _OFFLOAD_CACHE["refreshing"] = True
        _OFFLOAD_CACHE["refreshing_url"] = base

    def _bg() -> None:
        try:
            _probe_offload_health_once(timeout_sec)
        finally:
            with _OFFLOAD_CACHE_LOCK:
                if _OFFLOAD_CACHE.get("refreshing_url") == base:
                    _OFFLOAD_CACHE["refreshing"] = False
                    _OFFLOAD_CACHE["refreshing_url"] = ""

    threading.Thread(target=_bg, name="offload-daemon-refresh", daemon=True).start()


def check_offload_available(
    nonblocking: bool = False,
    wait_if_cold: bool = False,
    timeout_sec: float = 1.2,
    *,
    force: bool = False,
) -> bool:
    """Loopback `/health` availability probe for local offload daemon (127.0.0.1:18796), cached 15s with SWR."""
    base = _normalized_offload_base_url()
    if not base:
        return False
    now = time.time()
    if not force:
        wait_existing_bg = False
        need_bg = False
        stale_ret = False
        with _OFFLOAD_CACHE_LOCK:
            same_base = _OFFLOAD_CACHE.get("base_url") == base
            cached = _OFFLOAD_CACHE.get("available") if same_base else None
            ts_val = float(_OFFLOAD_CACHE.get("ts") or 0.0) if same_base else 0.0
            age = now - ts_val
            if cached is True and age < 15.0:
                return True
            neg_ttl = 15.0 if (nonblocking or timeout_sec <= 1.2) else 5.0
            if ts_val > 0.0 and cached is False and age < neg_ttl:
                return False
            is_cold = (not same_base) or (ts_val <= 0.0) or (cached is None)
            if nonblocking:
                if is_cold and wait_if_cold:
                    if _OFFLOAD_CACHE.get("refreshing") and _OFFLOAD_CACHE.get("refreshing_url") == base:
                        wait_existing_bg = True
                    else:
                        need_bg = False
                else:
                    stale_ret = bool(cached) if (same_base and ts_val > 0.0) else False
                    need_bg = True
        if wait_existing_bg:
            _OFFLOAD_INIT_EVT.wait(timeout=min(2.0, max(0.4, float(timeout_sec or 1.2))))
            with _OFFLOAD_CACHE_LOCK:
                if _OFFLOAD_CACHE.get("base_url") == base and _OFFLOAD_CACHE.get("available") is not None:
                    return bool(_OFFLOAD_CACHE.get("available"))
            return False
        if nonblocking and need_bg:
            _trigger_offload_bg_refresh(max(1.2, float(timeout_sec or 1.2)))
            return stale_ret

    return _probe_offload_health_once(max(0.3, float(timeout_sec or 1.2)))


_OFFLOAD_START_LOCK = threading.Lock()
_OFFLOAD_PLUGIN_HOST_PATH = pathlib.Path.home() / ".gemini" / "gemini-offload" / "plugin_host.json"


def _read_offload_plugin_host_config() -> dict[str, Any]:
    """Read optional `~/.gemini/gemini-offload/plugin_host.json` safely."""
    try:
        cfg_path = _OFFLOAD_PLUGIN_HOST_PATH
        if not cfg_path.is_file():
            return {}
        raw = cfg_path.read_text(encoding="utf-8-sig")
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _parse_offload_port(raw: Any, fallback: int = 18796) -> int:
    try:
        n = int(str(raw).strip())
        if 1 <= n <= 65535:
            return n
    except (TypeError, ValueError):
        pass
    return fallback


def _resolve_offload_daemon_info() -> dict[str, Any]:
    """Locate local `agent-app-offload/offload_daemon.py`, target port, and Python interpreter."""
    host_cfg = _read_offload_plugin_host_config()

    port = 18796
    base = _normalized_offload_base_url()
    if base:
        try:
            parsed_base = urllib.parse.urlparse(base)
            if parsed_base.port:
                port = _parse_offload_port(parsed_base.port, 18796)
        except Exception:
            pass
    elif host_cfg.get("port") is not None:
        port = _parse_offload_port(host_cfg.get("port"), 18796)

    env_py = str(os.environ.get("GEMINI_OFFLOAD_PYTHON") or "").strip()
    cfg_py = str(host_cfg.get("pythonBin") or "").strip() if isinstance(host_cfg.get("pythonBin"), str) else ""
    preferred_py = env_py or cfg_py

    candidates: list[tuple[pathlib.Path, str]] = []
    env_dir = str(os.environ.get("GEMINI_OFFLOAD_DIR") or "").strip()
    if env_dir:
        candidates.append((pathlib.Path(env_dir).expanduser(), preferred_py))

    host_dir_raw = host_cfg.get("daemonDir") or host_cfg.get("serverDir")
    if isinstance(host_dir_raw, str) and host_dir_raw.strip():
        candidates.append((pathlib.Path(host_dir_raw.strip()).expanduser(), preferred_py))

    candidates.append((PROJECT_DIR.parent / "agent-app-offload", preferred_py))
    if WORKSPACE_ROOT:
        candidates.append((WORKSPACE_ROOT / "projects" / "agent-app-offload", preferred_py))

    seen_dirs: set[str] = set()
    daemon_dir: pathlib.Path | None = None
    daemon_py: pathlib.Path | None = None
    configured_py = ""
    for cand_dir, cand_py in candidates:
        try:
            resolved_dir = cand_dir.resolve()
        except OSError:
            resolved_dir = cand_dir
        key = str(resolved_dir).lower()
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        try:
            py_file = resolved_dir / "offload_daemon.py"
            if py_file.is_file():
                daemon_dir = resolved_dir
                daemon_py = py_file
                configured_py = cand_py
                break
        except OSError:
            continue

    if daemon_dir is None or daemon_py is None:
        return {
            "installed": False,
            "daemon_dir": "",
            "daemon_py": "",
            "python_bin": "",
            "port": port,
        }

    venv_sub = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    py_candidates: list[str] = []
    for raw_py in (
        env_py,
        configured_py,
        str(daemon_dir / ".venv" / venv_sub[0] / venv_sub[1]),
        str(daemon_dir / "venv" / venv_sub[0] / venv_sub[1]),
        sys.executable,
    ):
        s = str(raw_py or "").strip()
        if s and s not in py_candidates:
            py_candidates.append(s)

    python_bin = ""
    for cand_py in py_candidates:
        try:
            p = pathlib.Path(cand_py).expanduser()
            if p.is_file():
                python_bin = str(p)
                break
        except OSError:
            continue
    if not python_bin:
        python_bin = shutil.which("python") or shutil.which("python3") or ""

    return {
        "installed": True,
        "daemon_dir": str(daemon_dir),
        "daemon_py": str(daemon_py),
        "python_bin": python_bin,
        "port": port,
    }


def _detect_offload_installed() -> bool:
    """Return True if local Offload daemon (`agent-app-offload/offload_daemon.py` or plugin_host.json target) exists."""
    return bool(_resolve_offload_daemon_info().get("installed"))


def _start_offload_daemon_sync(wait_timeout_sec: float = 8.0) -> tuple[int, dict[str, Any]]:
    """Start local Offload daemon (`offload_daemon.py`) if installed and offline, then poll `/health` briefly."""
    if _probe_offload_health_once(timeout_sec=1.2):
        return 200, {
            "ok": True,
            "offload_available": True,
            "offload_installed": True,
            "started": False,
            "detail": "算力外包服务已在运行",
        }

    with _OFFLOAD_START_LOCK:
        if _probe_offload_health_once(timeout_sec=1.0):
            return 200, {
                "ok": True,
                "offload_available": True,
                "offload_installed": True,
                "started": False,
                "detail": "算力外包服务已在运行",
            }

        info = _resolve_offload_daemon_info()
        if not info.get("installed") or not info.get("daemon_py"):
            detail = "未检测到本机算力外包服务（未找到 agent-app-offload/offload_daemon.py）"
            return 404, {
                "ok": False,
                "offload_available": False,
                "offload_installed": False,
                "started": False,
                "detail": detail,
                "error": detail,
            }

        python_bin = str(info.get("python_bin") or "").strip()
        daemon_dir = str(info.get("daemon_dir") or "").strip()
        daemon_py = str(info.get("daemon_py") or "").strip()
        port = _parse_offload_port(info.get("port"), 18796)
        if not python_bin:
            detail = "未找到可用的 Python 解释器，无法启动算力外包服务"
            return 500, {
                "ok": False,
                "offload_available": False,
                "offload_installed": True,
                "started": False,
                "detail": detail,
                "error": detail,
            }

        cmd = [python_bin, daemon_py, "--port", str(port)]
        env = os.environ.copy()
        env["OFFLOAD_DAEMON_PORT"] = str(port)
        env["GEMINI_OFFLOAD_PORT"] = str(port)

        popen_kwargs: dict[str, Any] = {
            "cwd": daemon_dir,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "shell": False,
            "env": env,
            "close_fds": True,
        }
        if os.name == "nt":
            creation_flags = (
                getattr(subprocess, "CREATE_NO_WINDOW", _NO_WINDOW)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            )
            popen_kwargs["creationflags"] = creation_flags
        else:
            popen_kwargs["start_new_session"] = True

        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except Exception as exc:
            detail = f"启动算力外包服务进程失败: {exc}"
            return 500, {
                "ok": False,
                "offload_available": False,
                "offload_installed": True,
                "started": False,
                "detail": detail,
                "error": detail,
            }

        deadline = time.monotonic() + max(2.0, min(15.0, float(wait_timeout_sec or 8.0)))
        while time.monotonic() < deadline:
            time.sleep(0.4)
            if _probe_offload_health_once(timeout_sec=1.0):
                return 200, {
                    "ok": True,
                    "offload_available": True,
                    "offload_installed": True,
                    "started": True,
                    "detail": "算力外包服务已启动并就绪",
                }
            rc = proc.poll()
            if rc is not None:
                if _probe_offload_health_once(timeout_sec=0.8):
                    return 200, {
                        "ok": True,
                        "offload_available": True,
                        "offload_installed": True,
                        "started": False,
                        "detail": "算力外包服务已在运行",
                    }
                detail = f"算力外包服务启动后提前退出（退出码 {rc}）"
                return 500, {
                    "ok": False,
                    "offload_available": False,
                    "offload_installed": True,
                    "started": False,
                    "detail": detail,
                    "error": detail,
                }

        if _probe_offload_health_once(timeout_sec=1.0):
            return 200, {
                "ok": True,
                "offload_available": True,
                "offload_installed": True,
                "started": True,
                "detail": "算力外包服务已启动并就绪",
            }
        detail = "算力外包服务已拉起但等待就绪超时，请稍后重试"
        return 503, {
            "ok": False,
            "offload_available": False,
            "offload_installed": True,
            "started": True,
            "detail": detail,
            "error": detail,
        }


def get_qq_dm_cids() -> set[str]:
    """Return private-chat (DM only, never group-chat) cascade IDs synced from optional local bridge + local config."""
    cfg = load_or_create_config()
    saved_list = [str(x).strip() for x in (cfg.get("qq_dm_conv_ids") or []) if _is_valid_cid(str(x).strip())]
    out_set = set(saved_list)
    st = _fetch_local_bridge_status(nonblocking=True)
    if isinstance(st, dict):
        live_dms = st.get("dm_cascade_ids")
        if isinstance(live_dms, list):
            changed = False
            for raw in live_dms:
                cid = str(raw or "").strip()
                if cid and _is_valid_cid(cid) and cid not in out_set:
                    out_set.add(cid)
                    saved_list.insert(0, cid)
                    changed = True
            if changed:
                def _merge_dm(cfg_fresh: dict[str, Any]) -> None:
                    cur = [str(x).strip() for x in (cfg_fresh.get("qq_dm_conv_ids") or []) if _is_valid_cid(str(x).strip())]
                    cur_set = set(cur)
                    for cid in reversed(saved_list):
                        if cid not in cur_set:
                            cur.insert(0, cid)
                            cur_set.add(cid)
                    cfg_fresh["qq_dm_conv_ids"] = cur[:500]
                _update_config(_merge_dm)
    return out_set


_VIRTUAL_NIC_KEYWORDS = (
    "vethernet", "wsl", "hyper-v", "virtualbox", "vbox", "vmware", "vmnet",
    "docker", "veth", "br-", "loopback", "virbr", "podman", "teredo", "isatap", "npcap",
)


def _classify_ipv4(ip: str, iface: str) -> tuple[int, str] | None:
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return None
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast:
        return None
    # Exclude Clash / fake-IP TUN benchmark range 198.18.0.0/15
    if addr in ipaddress.IPv4Network("198.18.0.0/15"):
        return None

    iface_low = iface.lower()
    if any(k in iface_low for k in _VIRTUAL_NIC_KEYWORDS):
        return None

    is_tailscale = ("tailscale" in iface_low) or (addr in ipaddress.IPv4Network("100.64.0.0/10"))
    is_lan_nic = any(k in iface_low for k in ("wlan", "wi-fi", "wifi", "无线", "以太网", "ethernet", "en0", "en1", "eth0", "eth1", "wlp", "enp", "local area", "primary lan"))
    is_rfc1918 = addr.is_private

    if is_lan_nic and is_rfc1918:
        return (0, "lan")
    if is_lan_nic:
        return (1, "lan")
    if is_tailscale:
        return (2, "tailscale")
    if any(k in iface_low for k in ("vpn", "wireguard", "zerotier", "radmin", "wg", "tun", "tap")):
        return (3, "vpn")
    if is_rfc1918:
        return (4, "lan")
    return (5, "other")


def _ip_tiebreak(ip_str: str) -> tuple[int, str]:
    if ip_str.startswith("192.168."):
        return (0, ip_str)
    if ip_str.startswith("10."):
        return (1, ip_str)
    return (2, ip_str)


def _decode_cmd_bytes(raw: bytes) -> str:
    for enc in ("utf-8", "mbcs" if os.name == "nt" else "utf-8", "gbk", "cp437"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def _compute_lan_addresses() -> list[dict[str, str]]:
    found: dict[str, tuple[int, dict[str, str]]] = {}

    def _add(ip: str, iface: str) -> None:
        cls = _classify_ipv4(ip, iface)
        if cls is None:
            return
        prio, kind = cls
        prev = found.get(ip)
        if prev is None or prio < prev[0]:
            found[ip] = (prio, {"iface": iface or "LAN", "ip": ip, "url": f"http://{ip}:{PORT}", "kind": kind})

    if os.name == "nt":
        try:
            ps = subprocess.run(
                [
                    "powershell", "-NoProfile", "-Command",
                    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                    "Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | "
                    "Where-Object { $_.AddressState -eq 'Preferred' -and $_.IPAddress -notlike '127.*' "
                    "-and $_.IPAddress -notlike '169.254.*' -and $_.IPAddress -notlike '198.18.*' "
                    "-and $_.IPAddress -notlike '198.19.*' } | "
                    "Select-Object InterfaceAlias, IPAddress | ConvertTo-Json -Compress",
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=4, creationflags=_NO_WINDOW,
            )
            raw = (ps.stdout or "").strip()
            if raw:
                items = json.loads(raw)
                if isinstance(items, dict):
                    items = [items]
                for it in items:
                    ip = str(it.get("IPAddress") or "").strip()
                    iface = str(it.get("InterfaceAlias") or "").strip()
                    if ip:
                        _add(ip, iface)
        except Exception:
            pass

        if not found:
            try:
                ipc = subprocess.run(["ipconfig"], capture_output=True, timeout=4, creationflags=_NO_WINDOW)
                txt = _decode_cmd_bytes(ipc.stdout or b"")
                cur_iface = "LAN"
                for ln in txt.splitlines():
                    if ln and not ln[0].isspace() and ":" in ln:
                        cur_iface = ln.rstrip(":\r\n ").strip()
                    else:
                        m = re.search(r"IPv4[^:]*:\s*(\d{1,3}(?:\.\d{1,3}){3})", ln, re.IGNORECASE)
                        if m:
                            _add(m.group(1), cur_iface)
            except Exception:
                pass
    else:
        # macOS / Linux: prefer `ip -4 addr` or `ifconfig` before UDP/hostname fallback
        ip_bin = shutil.which("ip")
        if ip_bin:
            try:
                res = subprocess.run(
                    [ip_bin, "-4", "-o", "addr", "show", "scope", "global"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3,
                )
                for ln in (res.stdout or "").splitlines():
                    m = re.match(r"^\d+:\s+([^\s:]+)\s+inet\s+(\d{1,3}(?:\.\d{1,3}){3})/", ln.strip())
                    if m:
                        _add(m.group(2), m.group(1))
            except Exception:
                pass
        if not found:
            ifc_bin = shutil.which("ifconfig")
            if ifc_bin:
                try:
                    res = subprocess.run(
                        [ifc_bin],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3,
                    )
                    cur_iface = "LAN"
                    for ln in (res.stdout or "").splitlines():
                        hdr = re.match(r"^([A-Za-z0-9_.:-]+):", ln)
                        if hdr:
                            cur_iface = hdr.group(1)
                            continue
                        m = re.search(r"\binet\s+(?:addr:)?(\d{1,3}(?:\.\d{1,3}){3})\b", ln)
                        if m:
                            _add(m.group(1), cur_iface)
                except Exception:
                    pass

    # Cross-platform socket fallback
    if not found:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                ip = s.getsockname()[0]
                if ip:
                    _add(ip, "Primary LAN")
        except OSError:
            pass
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = str(info[4][0])
                _add(ip, "Network")
        except OSError:
            pass

    ordered = sorted(found.values(), key=lambda x: (x[0], _ip_tiebreak(x[1]["ip"])))
    return [entry for _, entry in ordered]


def detect_lan_addresses(force: bool = False) -> list[dict[str, str]]:
    """Return LAN IPv4 endpoints with 30s TTL cache + background SWR (avoids ~730ms PowerShell spawn per request)."""
    global _LAN_ADDR_CACHE, _LAN_ADDR_REFRESHING
    now_m = time.monotonic()
    if not force:
        with _LAN_ADDR_CACHE_LOCK:
            ts_c, cached = _LAN_ADDR_CACHE
            ttl = _LAN_ADDR_TTL_SEC if cached else 5.0
            if ts_c > 0.0 and (now_m - ts_c) < ttl:
                return [dict(x) for x in cached]
            if ts_c > 0.0 and cached:
                stale_copy = [dict(x) for x in cached]
                if not _LAN_ADDR_REFRESHING:
                    _LAN_ADDR_REFRESHING = True

                    def _bg_lan() -> None:
                        global _LAN_ADDR_CACHE, _LAN_ADDR_REFRESHING
                        try:
                            fresh = _compute_lan_addresses()
                            with _LAN_ADDR_CACHE_LOCK:
                                _LAN_ADDR_CACHE = (time.monotonic(), fresh)
                        finally:
                            with _LAN_ADDR_CACHE_LOCK:
                                _LAN_ADDR_REFRESHING = False

                    threading.Thread(target=_bg_lan, name="lan-addr-refresh", daemon=True).start()
                return stale_copy

    fresh = _compute_lan_addresses()
    with _LAN_ADDR_CACHE_LOCK:
        _LAN_ADDR_CACHE = (time.monotonic(), fresh)
    return [dict(x) for x in fresh]


def build_pair_uri(
    base_url: str,
    token: str,
    hostname: str,
    alt_urls: list[str] | None = None,
) -> str:
    params: dict[str, str] = {"u": base_url, "t": token, "n": hostname}
    if alt_urls:
        seen = {str(base_url or "").strip().rstrip("/").lower()}
        clean_alts: list[str] = []
        for raw in alt_urls:
            u = str(raw or "").strip().rstrip("/")
            if not u or not u.startswith(("http://", "https://")):
                continue
            low = u.lower()
            if low in seen:
                continue
            seen.add(low)
            clean_alts.append(u)
            if len(clean_alts) >= 2:
                break
        if clean_alts:
            params["a"] = ",".join(clean_alts)
    q = urllib.parse.urlencode(params)
    return f"agylink://pair?{q}"


# ---------------------------------------------------------------------------
# Cloudflare Tunnel (Zero-VPN Public HTTPS/WSS Access)
# ---------------------------------------------------------------------------

def _find_cloudflared_bin() -> str:
    env_bin = str(os.environ.get("AGY_CLOUDFLARED_BIN") or "").strip()
    if env_bin:
        ep = pathlib.Path(env_bin).expanduser()
        if ep.is_file():
            return str(ep)
    candidates = [
        PROJECT_DIR / "bin" / "cloudflared.exe",
        PROJECT_DIR / "bin" / "cloudflared",
        WORKSPACE_ROOT / "bin" / "cloudflared.exe",
        WORKSPACE_ROOT / "bin" / "cloudflared",
    ]
    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return str(shutil.which("cloudflared") or shutil.which("cloudflared.exe") or "")


def _pick_free_loopback_port() -> int:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])
    except Exception:
        return 0


def _discover_running_cloudflared() -> tuple[int, int]:
    """Find an already-running cloudflared process targeting 127.0.0.1:{PORT} -> (pid, metrics_port)."""
    try:
        entries: list[tuple[int, str]] = []
        if os.name == "nt":
            ps = subprocess.run(
                [
                    "powershell", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'cloudflared*' } | Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress",
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=4, creationflags=_NO_WINDOW,
            )
            raw = (ps.stdout or "").strip()
            if raw:
                parsed = json.loads(raw)
                items = parsed if isinstance(parsed, list) else [parsed]
                for it in items:
                    if isinstance(it, dict) and it.get("ProcessId"):
                        entries.append((int(it["ProcessId"]), str(it.get("CommandLine") or "")))
        else:
            res = subprocess.run(
                ["ps", "-eo", "pid,args"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3,
            )
            for ln in (res.stdout or "").splitlines():
                m = re.match(r"^\s*(\d+)\s+(.*)$", ln)
                if m and "cloudflared" in m.group(2):
                    entries.append((int(m.group(1)), m.group(2)))
        port_tag = f"127.0.0.1:{PORT}"
        port_candidates: list[tuple[int, int]] = []
        other_candidates: list[tuple[int, int]] = []
        for pid, cmdline in entries:
            m_met = re.search(r"--metrics\s+127\.0\.0\.1:(\d+)", cmdline)
            mport = int(m_met.group(1)) if m_met else 0
            if port_tag in cmdline or f"localhost:{PORT}" in cmdline:
                port_candidates.append((pid, mport))
            else:
                other_candidates.append((pid, mport))
        pool = port_candidates or other_candidates
        if not pool:
            return 0, 0
        if len(pool) == 1:
            return pool[0]
        # Prefer a healthy candidate (highest readyConnections), falling back to highest/newest PID.
        best_key: tuple[int, int, int] = (-1, -1, -1)
        best_pair: tuple[int, int] = (0, 0)
        for pid, mport in pool:
            ready_ok, ready_cnt = _probe_cloudflared_ready(mport) if mport > 0 else (False, 0)
            key = (1 if ready_ok else 0, ready_cnt, pid)
            if key > best_key:
                best_key = key
                best_pair = (pid, mport)
        return best_pair
    except Exception:
        return 0, 0


def _kill_pid(pid: int) -> None:
    if pid <= 0:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                capture_output=True, timeout=4, creationflags=_NO_WINDOW,
            )
        else:
            os.kill(pid, 15)
    except Exception:
        pass


def _detect_tailscale_funnel_url() -> str:
    """Detect whether Tailscale Funnel is already configured to expose this local port permanently."""
    global _TAILSCALE_FUNNEL_CACHE
    now = time.time()
    with _TAILSCALE_FUNNEL_CACHE_LOCK:
        ts_c, url_c = _TAILSCALE_FUNNEL_CACHE
        if (now - ts_c) < 30.0:
            return url_c
    found = ""
    ts_bin = shutil.which("tailscale") or shutil.which("tailscale.exe")
    if ts_bin:
        try:
            kw = {"creationflags": _NO_WINDOW} if os.name == "nt" else {}
            res = subprocess.run(
                [ts_bin, "funnel", "status", "--json"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2.5, **kw
            )
            raw = (res.stdout or "").strip()
            if res.returncode == 0 and raw.startswith("{"):
                data = json.loads(raw)
                allow_fn = data.get("AllowFunnel") if isinstance(data.get("AllowFunnel"), dict) else {}
                web_map = data.get("Web") if isinstance(data.get("Web"), dict) else {}
                target_pat = re.compile(rf"(?:127\.0\.0\.1|localhost):{PORT}\b")
                for host_port, cfg in web_map.items():
                    if not allow_fn.get(host_port, False):
                        continue
                    handlers = cfg.get("Handlers") if isinstance(cfg, dict) else None
                    if not isinstance(handlers, dict):
                        continue
                    for h in handlers.values():
                        if isinstance(h, dict) and target_pat.search(str(h.get("Proxy") or "")):
                            hp = str(host_port).strip()
                            if hp.endswith(":443"):
                                hp = hp[:-4]
                            if hp:
                                found = f"https://{hp}"
                                break
                    if found:
                        break
        except Exception:
            found = ""
    with _TAILSCALE_FUNNEL_CACHE_LOCK:
        _TAILSCALE_FUNNEL_CACHE = (now, found)
    return found


def _probe_cloudflared_ready(metrics_port: int) -> tuple[bool, int]:
    """Query cloudflared's documented local --metrics /ready endpoint (never via proxy)."""
    if metrics_port <= 0:
        return False, 0
    url = f"http://127.0.0.1:{metrics_port}/ready"
    try:
        req = urllib.request.Request(url, method="GET")
        with _DIRECT_OPENER.open(req, timeout=2.0) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip().startswith("{") else {}
            cnt = int(data.get("readyConnections") or 0)
            return (resp.status == 200 and cnt >= 1), cnt
    except urllib.error.HTTPError as he:
        try:
            raw = he.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip().startswith("{") else {}
            return False, int(data.get("readyConnections") or 0)
        except Exception:
            return False, 0
    except Exception:
        return False, 0


def _probe_tunnel_public_health(tunnel_url: str, metrics_port: int = 0) -> tuple[bool, str]:
    """End-to-end probe of <tunnel_url>/health to catch Cloudflare 530/1033 zombie routes
    where local /ready still reports readyConnections >= 1.
    Returns (True, "") if healthy or locally inconclusive; (False, reason) on definitive edge/TLS errors."""
    base = str(tunnel_url or "").strip().rstrip("/")
    if not base.startswith(("https://", "http://")):
        return True, ""
    url = f"{base}/health"
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": f"AntigravityLink/{APP_VERSION}"})
    openers = [urllib.request.build_opener(), _DIRECT_OPENER]
    last_http_err = ""
    fatal_conn_errs = 0
    for opener in openers:
        try:
            with opener.open(req, timeout=5.0) as resp:
                raw = resp.read(512).decode("utf-8", errors="replace")
                if resp.status == 200 and '"ok"' in raw:
                    return True, ""
                if resp.status in (530, 502, 503, 504):
                    last_http_err = f"HTTP {resp.status}"
                    continue
                return True, ""
        except urllib.error.HTTPError as he:
            if he.code in (530, 502, 503, 504):
                body = ""
                try:
                    body = he.read(120).decode("utf-8", errors="replace").strip()
                except Exception:
                    pass
                last_http_err = f"HTTP {he.code}" + (f" ({body[:40]})" if body else "")
                continue
            return True, ""
        except Exception as exc:
            err_s = f"{type(exc).__name__}: {exc}".lower()
            if any(k in err_s for k in ("unexpected_eof", "ssleoferror", "connectionreset", "remote end closed")):
                fatal_conn_errs += 1
            continue
    if last_http_err:
        return False, last_http_err
    if metrics_port <= 0 and fatal_conn_errs >= len(openers):
        return False, "TLS/连接中断"
    return True, ""


def get_tunnel_snapshot() -> dict[str, Any]:
    with _TUNNEL_LOCK:
        return {
            "enabled": bool(_TUNNEL_STATE.get("enabled")),
            "mode": str(_TUNNEL_STATE.get("mode") or "quick"),
            "status": str(_TUNNEL_STATE.get("status") or "disabled"),
            "url": str(_TUNNEL_STATE.get("url") or ""),
            "error": str(_TUNNEL_STATE.get("error") or ""),
            "bin": str(_TUNNEL_STATE.get("bin") or ""),
            "started_at": float(_TUNNEL_STATE.get("started_at") or 0.0),
            "ready_connections": int(_TUNNEL_STATE.get("ready_connections") or 0),
            "last_healthy_at": float(_TUNNEL_STATE.get("last_healthy_at") or 0.0),
            "auto_heals": int(_TUNNEL_STATE.get("auto_heals") or 0),
        }


def _stop_cloudflared_tunnel() -> None:
    global _TUNNEL_STOP_EVT
    proc = None
    with _TUNNEL_LOCK:
        _TUNNEL_STOP_EVT.set()
        proc = _TUNNEL_STATE.get("proc")
        _TUNNEL_STATE["proc"] = None
        if _TUNNEL_STATE.get("status") in ("starting", "online"):
            _TUNNEL_STATE["status"] = "disabled"
        _TUNNEL_STATE["url"] = ""
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


atexit.register(_stop_cloudflared_tunnel)


def start_cloudflared_tunnel(wait_sec: float = 0.0, allow_reuse: bool = True) -> dict[str, Any]:
    global _TUNNEL_THREAD, _TUNNEL_STOP_EVT, _TUNNEL_GEN
    reuse_url = str(os.environ.get("AGY_REUSE_TUNNEL_URL") or "").strip().rstrip("/") if allow_reuse else ""
    if reuse_url:
        ext_pid, ext_mport = _discover_running_cloudflared()
        ready_ok, ready_cnt = _probe_cloudflared_ready(ext_mport) if ext_mport > 0 else (False, 0)
        with _TUNNEL_LOCK:
            _TUNNEL_STATE.update({
                "enabled": True,
                "mode": "quick",
                "status": "online",
                "url": reuse_url,
                "error": "",
                "bin": _find_cloudflared_bin(),
                "started_at": time.time() - 30.0,
                "metrics_port": ext_mport,
                "external_pid": ext_pid,
                "ready_connections": ready_cnt,
                "last_healthy_at": time.time() if ready_ok else 0.0,
                "unhealthy_streak": 0,
                "proc": None,
            })
        print(f"[{APP_NAME}] Reusing Public Tunnel: {reuse_url} (pid={ext_pid}, metrics={ext_mport}, ready={ready_cnt})", flush=True)
        return get_tunnel_snapshot()

    os.environ.pop("AGY_REUSE_TUNNEL_URL", None)
    cfg = load_or_create_config()
    env_off = str(os.environ.get("AGY_DISABLE_TUNNEL") or "").strip().lower() in ("1", "true", "yes")
    enabled = (not env_off) and bool(cfg.get("tunnel_enabled", True))
    cf_bin = _find_cloudflared_bin()

    if not enabled:
        _stop_cloudflared_tunnel()
        with _TUNNEL_LOCK:
            _TUNNEL_STATE.update({"enabled": False, "mode": "disabled", "status": "disabled", "url": "", "error": "", "bin": cf_bin, "external_pid": 0})
        return get_tunnel_snapshot()

    if not cf_bin:
        _stop_cloudflared_tunnel()
        with _TUNNEL_LOCK:
            _TUNNEL_STATE.update({"enabled": True, "mode": "quick", "status": "missing", "url": "", "error": "未找到 cloudflared 可执行文件（请将其放入 bin/ 目录或系统 PATH）", "bin": "", "external_pid": 0})
        return get_tunnel_snapshot()

    named_token = str(cfg.get("cloudflare_tunnel_token") or os.environ.get("AGY_CLOUDFLARE_TUNNEL_TOKEN") or "").strip()
    named_url = str(cfg.get("cloudflare_public_url") or os.environ.get("AGY_CLOUDFLARE_PUBLIC_URL") or "").strip().rstrip("/")
    mode = "named" if named_token else "quick"

    _stop_cloudflared_tunnel()

    if mode == "named" and not named_url:
        with _TUNNEL_LOCK:
            _TUNNEL_STATE.update({
                "enabled": True,
                "mode": "named",
                "status": "error",
                "url": "",
                "error": "已配置 cloudflare_tunnel_token，但缺少 cloudflare_public_url（请在 mobile_config.json 补充固定域名）",
                "bin": cf_bin,
                "started_at": time.time(),
                "external_pid": 0,
                "proc": None,
            })
        return get_tunnel_snapshot()

    gen_stop_evt = threading.Event()
    ready_evt = threading.Event()

    with _TUNNEL_LOCK:
        _TUNNEL_GEN += 1
        my_gen = _TUNNEL_GEN
        _TUNNEL_STOP_EVT = gen_stop_evt
        _TUNNEL_STATE.update({
            "enabled": True,
            "mode": mode,
            "status": "starting",
            "url": named_url if mode == "named" else "",
            "error": "",
            "bin": cf_bin,
            "started_at": time.time(),
            "external_pid": 0,
            "proc": None,
        })

    def _runner(my_stop_evt: threading.Event, gen_id: int) -> None:
        while not my_stop_evt.is_set():
            proc_env = dict(os.environ)
            metrics_port = _pick_free_loopback_port()
            metrics_args = ["--metrics", f"127.0.0.1:{metrics_port}"] if metrics_port > 0 else []
            if mode == "named":
                # Pass secret via TUNNEL_TOKEN env var instead of --token CLI argv
                proc_env["TUNNEL_TOKEN"] = named_token
                cmd = [cf_bin, "tunnel", "--no-autoupdate", "--protocol", "http2", "--edge-ip-version", "4", *metrics_args, "run"]
            else:
                proc_env.pop("TUNNEL_TOKEN", None)
                cmd = [cf_bin, "tunnel", "--no-autoupdate", "--protocol", "http2", "--edge-ip-version", "4", *metrics_args, "--url", f"http://127.0.0.1:{PORT}"]
            last_lines: collections.deque[str] = collections.deque(maxlen=8)
            proc = None
            try:
                proc = subprocess.Popen(
                    cmd,
                    env=proc_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=_NO_WINDOW,
                )
                with _TUNNEL_LOCK:
                    if my_stop_evt.is_set() or _TUNNEL_GEN != gen_id:
                        try:
                            proc.terminate()
                        except Exception:
                            pass
                        break
                    _TUNNEL_STATE["proc"] = proc
                    _TUNNEL_STATE["metrics_port"] = metrics_port
                    _TUNNEL_STATE["ready_connections"] = 0
                    _TUNNEL_STATE["unhealthy_streak"] = 0
                    _TUNNEL_STATE["started_at"] = time.time()
                    if mode != "named":
                        _TUNNEL_STATE["status"] = "starting"
                        _TUNNEL_STATE["url"] = ""
                    _TUNNEL_STATE["error"] = ""

                assert proc.stdout is not None
                for raw_ln in proc.stdout:
                    if my_stop_evt.is_set():
                        break
                    ln = raw_ln.strip()
                    if not ln:
                        continue
                    last_lines.append(ln)
                    if mode == "quick":
                        m = _CF_QUICK_URL_RE.search(ln)
                        if m:
                            found_url = m.group(0).rstrip("/")
                            with _TUNNEL_LOCK:
                                if _TUNNEL_GEN == gen_id and not my_stop_evt.is_set():
                                    _TUNNEL_STATE["url"] = found_url
                                    _TUNNEL_STATE["status"] = "online"
                                    _TUNNEL_STATE["error"] = ""
                            print(f"[{APP_NAME}] Public Tunnel : {found_url}", flush=True)
                            ready_evt.set()
                    if "Registered tunnel connection" in ln:
                        with _TUNNEL_LOCK:
                            if _TUNNEL_GEN == gen_id and not my_stop_evt.is_set():
                                if mode == "named" and named_url:
                                    _TUNNEL_STATE["url"] = named_url
                                _TUNNEL_STATE["ready_connections"] = max(1, int(_TUNNEL_STATE.get("ready_connections") or 0))
                                _TUNNEL_STATE["unhealthy_streak"] = 0
                                _TUNNEL_STATE["last_healthy_at"] = time.time()
                                if _TUNNEL_STATE.get("url"):
                                    _TUNNEL_STATE["status"] = "online"
                                    _TUNNEL_STATE["error"] = ""
                        ready_evt.set()
                    elif "Unregistered tunnel connection" in ln:
                        with _TUNNEL_LOCK:
                            if _TUNNEL_GEN == gen_id and not my_stop_evt.is_set():
                                cur_c = int(_TUNNEL_STATE.get("ready_connections") or 0)
                                _TUNNEL_STATE["ready_connections"] = max(0, cur_c - 1)
                proc.wait(timeout=5.0)
            except Exception as exc:
                last_lines.append(str(exc))
            finally:
                if proc is not None and proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=2.0)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                with _TUNNEL_LOCK:
                    if _TUNNEL_STATE.get("proc") is proc:
                        _TUNNEL_STATE["proc"] = None
                    if _TUNNEL_GEN == gen_id and not my_stop_evt.is_set():
                        _TUNNEL_STATE["status"] = "error"
                        _TUNNEL_STATE["url"] = named_url if mode == "named" else ""
                        _TUNNEL_STATE["error"] = " | ".join(list(last_lines)[-2:])[:240] or "cloudflared 进程已退出，正在重连..."
            if my_stop_evt.wait(5.0):
                break

    t = threading.Thread(target=_runner, args=(gen_stop_evt, my_gen), name=f"cloudflared-tunnel-{my_gen}", daemon=True)
    _TUNNEL_THREAD = t
    t.start()
    if wait_sec > 0:
        ready_evt.wait(timeout=wait_sec)
    return get_tunnel_snapshot()


def detect_connect_endpoints() -> list[dict[str, str]]:
    """Return all reachable endpoints, prioritizing permanent HTTPS & active public tunnels."""
    endpoints: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    funnel_url = _detect_tailscale_funnel_url()
    if funnel_url:
        endpoints.append({
            "iface": "Tailscale Funnel 永久公网",
            "ip": "funnel",
            "url": funnel_url,
            "kind": "permanent",
        })
        seen_urls.add(funnel_url.lower())
    tun = get_tunnel_snapshot()
    if tun.get("status") == "online" and tun.get("url"):
        tun_url = str(tun["url"]).strip().rstrip("/")
        if tun_url and tun_url.lower() not in seen_urls:
            is_named = tun.get("mode") == "named"
            endpoints.append({
                "iface": "Cloudflare 固定公网域名" if is_named else "Cloudflare 公网免VPN",
                "ip": "tunnel",
                "url": tun_url,
                "kind": "permanent" if is_named else "tunnel",
            })
            seen_urls.add(tun_url.lower())
    for ep in detect_lan_addresses():
        u = str(ep.get("url") or "").strip().rstrip("/")
        if u and u.lower() not in seen_urls:
            endpoints.append(ep)
            seen_urls.add(u.lower())
    return endpoints


def _is_loopback_ip(remote: str | None) -> bool:
    s = str(remote or "").strip()
    if not s:
        return False
    try:
        addr = ipaddress.ip_address(s)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            return addr.ipv4_mapped.is_loopback
        return addr.is_loopback
    except ValueError:
        return False


def _is_via_public_tunnel(request: web.Request) -> bool:
    """Detect requests arriving via Cloudflare Tunnel or any reverse proxy so local-only routes stay protected."""
    for hdr in (
        "CF-Connecting-IP", "CF-Ray", "CF-Visitor",
        "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "Forwarded",
    ):
        if request.headers.get(hdr):
            return True
    host_hdr = str(request.headers.get("Host") or "").strip().lower()
    try:
        host_only = str(urllib.parse.urlparse(f"http://{host_hdr}").hostname or "").lower()
    except Exception:
        host_only = host_hdr.split(":")[0]
    if host_only.endswith(".trycloudflare.com"):
        return True
    tun_url = str(get_tunnel_snapshot().get("url") or "")
    if tun_url:
        try:
            tun_host = (urllib.parse.urlparse(tun_url).hostname or "").lower()
            if tun_host and host_only == tun_host:
                return True
        except Exception:
            pass
    return False


def _client_ip_for_rate_limit(request: web.Request) -> str:
    """Trust CF-Connecting-IP ONLY when arriving from local cloudflared loopback with CF-Ray; ignore X-Forwarded-For."""
    cf_ip = str(request.headers.get("CF-Connecting-IP") or "").strip()
    if cf_ip and request.headers.get("CF-Ray") and _is_loopback_ip(request.remote):
        return cf_ip
    return str(request.remote or "unknown")


def _mask_token(token: str) -> str:
    if len(token) <= 14:
        return token[:4] + "..." if len(token) > 4 else "***"
    return f"{token[:10]}...{token[-4:]}"


# ---------------------------------------------------------------------------
# Transcripts & Conversations
# ---------------------------------------------------------------------------

def _get_ann_dir_index(ann_dir: pathlib.Path) -> dict[str, tuple[str, int, int]]:
    """Fast cached os.scandir index of `*.pbtxt` files (eliminates ~1,100 per-file stat syscalls per list poll)."""
    key = ann_dir.as_posix()
    now_m = time.monotonic()
    try:
        dir_st = ann_dir.stat()
        dir_mtime_ns = dir_st.st_mtime_ns
    except OSError:
        with _ANN_INDEX_CACHE_LOCK:
            _ANN_INDEX_CACHE.pop(key, None)
        return {}

    with _ANN_INDEX_CACHE_LOCK:
        cached = _ANN_INDEX_CACHE.get(key)
        if (
            cached is not None
            and cached[1] == dir_mtime_ns
            and (now_m - cached[0]) < _ANN_INDEX_TTL_SEC
        ):
            return cached[2]

    idx: dict[str, tuple[str, int, int]] = {}
    try:
        with os.scandir(ann_dir) as it:
            for entry in it:
                name = entry.name
                if not name.endswith(".pbtxt"):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                cid_k = name[:-6]
                if cid_k:
                    idx[cid_k] = (entry.path.replace("\\", "/"), st.st_mtime_ns, st.st_size)
    except OSError:
        idx = {}

    with _ANN_INDEX_CACHE_LOCK:
        _ANN_INDEX_CACHE[key] = (now_m, dir_mtime_ns, idx)
    return idx


def _get_pbtxt_sig_and_title(cid: str, *, direct_stat: bool = False) -> tuple[tuple[str, int, int], str]:
    if not _is_valid_cid(cid):
        return ("", 0, 0), ""
    for ann_dir in (CLI_ANN, DESKTOP_ANN):
        if direct_stat:
            p = ann_dir / f"{cid}.pbtxt"
            try:
                st = p.stat()
            except OSError:
                continue
            ps = p.as_posix()
            mtime_ns = st.st_mtime_ns
            fsize = st.st_size
        else:
            hit = _get_ann_dir_index(ann_dir).get(cid)
            if hit is None:
                continue
            ps, mtime_ns, fsize = hit
            p = pathlib.Path(ps)

        sig = (ps, mtime_ns, fsize)
        with _PBTXT_TITLE_CACHE_LOCK:
            cached = _PBTXT_TITLE_CACHE.get(ps)
            if cached is not None and cached[0] == mtime_ns and cached[1] == fsize:
                if cached[2]:
                    return sig, cached[2]
                continue
        title = ""
        try:
            raw = p.read_text(encoding="utf-8", errors="replace")
            m = re.search(r'title:\s*"((?:[^"\\]|\\.)*)"', raw)
            if m:
                t = m.group(1).replace('\\"', '"').replace("\\\\", "\\").replace("\\n", " ").strip()
                if t:
                    title = t[:64]
        except Exception:
            title = ""
        with _PBTXT_TITLE_CACHE_LOCK:
            if len(_PBTXT_TITLE_CACHE) >= _PBTXT_TITLE_CACHE_MAX:
                for drop_k in list(_PBTXT_TITLE_CACHE.keys())[: _PBTXT_TITLE_CACHE_MAX // 4]:
                    _PBTXT_TITLE_CACHE.pop(drop_k, None)
            _PBTXT_TITLE_CACHE[ps] = (mtime_ns, fsize, title)
        if title:
            return sig, title
    return ("", 0, 0), ""


def _read_pbtxt_title(cid: str) -> str:
    _, title = _get_pbtxt_sig_and_title(cid)
    return title


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".jfif", ".heic", ".heif"}


def _build_attachment_meta(
    p: pathlib.Path,
    mime_hint: str = "",
    orig_name: str = "",
) -> dict[str, Any]:
    ps = p.as_posix()
    raw_name = orig_name.strip() if orig_name else p.name
    pretty_name = re.sub(r"^\d{13}_", "", raw_name) if not orig_name else raw_name
    ext = p.suffix.lower()
    mime_low = str(mime_hint or "").strip().lower()
    is_img = (ext in _IMAGE_EXTS) or (mime_low.startswith("image/") and "svg" not in mime_low)
    mime_str = (
        mime_low
        if mime_low and "svg" not in mime_low
        else (_PREVIEW_IMAGE_MIMES.get(ext) or (mimetypes.guess_type(ps)[0] or "application/octet-stream"))
    )
    try:
        fsize = int(p.stat().st_size)
    except OSError:
        fsize = 0
    q_path = urllib.parse.quote(ps)
    return {
        "name": pretty_name,
        "path": ps,
        "size": fsize,
        "mime": mime_str,
        "is_image": is_img,
        "preview_url": f"/api/files/preview?path={q_path}",
        "download_url": f"/api/files/download?path={q_path}",
    }


_UPLOAD_ATT_BLOCK_RE = re.compile(
    r"【用户从手机上传的(?:无损原始文件/原图|本地文件/图片路径)[^】]*】\r?\n((?:- [^\r\n]+(?:\r?\n|$))+)"
)


def _extract_user_attachments(raw: str, media_list: list[Any] | None = None) -> list[dict[str, Any]]:
    """Extract clickable structured attachments (mobile uploads + Desktop media) for a user message."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    allowed_roots = _get_allowed_file_roots()

    def _add_path(raw_path: str, mime_hint: str = "") -> None:
        s = str(raw_path or "").strip()
        if not s:
            return
        if s.startswith("file:///"):
            s = urllib.parse.unquote(s[8:])
        elif s.startswith("file://"):
            s = urllib.parse.unquote(s[7:])
        if re.match(r"^/[A-Za-z]:/", s):
            s = s[1:]
        if _has_unsafe_raw_path(s, allow_absolute=True):
            return
        try:
            p = pathlib.Path(s).resolve()
        except Exception:
            return
        if not p.is_file() or not _is_within_allowed_roots(p, allowed_roots) or _is_sensitive_path(p):
            return
        ps = p.as_posix()
        if ps in seen:
            return
        seen.add(ps)
        out.append(_build_attachment_meta(p, mime_hint=mime_hint))

    txt = str(raw or "")
    for att_block in _UPLOAD_ATT_BLOCK_RE.finditer(txt):
        for ln in att_block.group(1).splitlines():
            p_str = ln.lstrip("- ").strip()
            if p_str:
                _add_path(p_str)

    if isinstance(media_list, list):
        for item in media_list:
            if isinstance(item, dict):
                cand_uri = item.get("uri") or item.get("path") or item.get("file_path") or ""
                if cand_uri:
                    _add_path(str(cand_uri), str(item.get("mime_type") or item.get("mime") or ""))

    return out


_DELTA_BRIDGE_BLOCK_RE = re.compile(
    r"^(?:/swarm\s+)?【同步电脑桌面端最新增量对话[^】]*】[\s\S]*\n【同步结束，请直接回复用户的最新指令】[ \t]*(?:\n+|$)"
)
_DELTA_BRIDGE_INLINE_RE = re.compile(
    r"^(?:/swarm\s+)?【同步电脑桌面端最新增量对话[^】]*】[\s\S]*【同步结束，请直接回复用户的最新指令】\s*"
)
_ISO_FRAC_RE = re.compile(r"(\.\d{6})\d+")


def _clean_user_text(raw: str, strip_att_note: bool = False) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    m = re.search(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>", txt)
    if m:
        txt = m.group(1).strip()
    else:
        txt = re.sub(r"<ADDITIONAL_METADATA>[\s\S]*?</ADDITIONAL_METADATA>", "", txt).strip()
        txt = re.sub(r"<CONTEXT_SUMMARY>[\s\S]*?</CONTEXT_SUMMARY>", "", txt).strip()

    # Strip incremental Desktop->CLI delta context bridge block cleanly before checking other markers
    if re.match(r"^(?:/swarm\s+)?【同步电脑桌面端最新增量对话", txt):
        stripped = _DELTA_BRIDGE_BLOCK_RE.sub("", txt, count=1).strip()
        if stripped != txt:
            txt = stripped
        elif "【同步结束，请直接回复用户的最新指令】" in txt:
            txt = _DELTA_BRIDGE_INLINE_RE.sub("", txt, count=1).strip()
    elif txt.startswith("【同步结束，请直接回复用户的最新指令】"):
        txt = txt.split("【同步结束，请直接回复用户的最新指令】", 1)[1].strip()

    # Strip desktop-to-CLI initial context bridge prefix so old assistant/user history never merges into user bubble
    if re.match(r"^(?:/swarm\s+)?【衔接电脑桌面端", txt) and "【用户在 Antigravity Mobile 手机端针对以上会话的最新指令】" in txt:
        txt = txt.rsplit("【用户在 Antigravity Mobile 手机端针对以上会话的最新指令】", 1)[1].strip()

    bridge_markers = (
        "【用户在 Antigravity Mobile 手机端针对以上会话的最新指令】",
        "【当前用户指令与要求】",
    )
    for marker in bridge_markers:
        if marker in txt:
            txt = txt.split(marker, 1)[1].strip()
            if "\n- 请基于当前 Swarm 会话" in txt:
                txt = txt.split("\n- 请基于当前 Swarm 会话", 1)[0].strip()

    # Strip internal swarm helper boilerplate & per-turn offload mode directive
    txt = re.sub(r"^【多智能体协作模式】[^\n]*\n*", "", txt).strip()
    txt = re.sub(r"【本轮外包指令：[^】]*】\s*", "", txt).strip()

    # Handle all raw upload instruction blocks (supports CRLF and multiple blocks)
    att_matches = list(_UPLOAD_ATT_BLOCK_RE.finditer(txt))
    if att_matches:
        had_leading_swarm = bool(re.match(r"^/swarm(?:\s|$)", txt))
        raw_paths: list[str] = []
        for att_block in att_matches:
            for ln in att_block.group(1).splitlines():
                p_str = ln.lstrip("- ").strip()
                if p_str:
                    raw_paths.append(p_str)
        names = [pathlib.Path(p).name for p in raw_paths if p]
        pretty = [re.sub(r"^\d{13}_", "", n) for n in names]
        body_after = _UPLOAD_ATT_BLOCK_RE.sub("\n", txt)
        body_after = re.sub(r"(?:\r?\n){3,}", "\n\n", body_after).strip()
        if had_leading_swarm:
            swarm_body = re.sub(r"^/swarm(?:\s+|$)", "", body_after).strip()
            body_after = f"/swarm {swarm_body}" if swarm_body else "/swarm"
        if strip_att_note:
            txt = body_after
        else:
            att_note = f"[附件: {', '.join(pretty)}]" if pretty else ""
            txt = f"{body_after}\n{att_note}".strip() if body_after else att_note

    return txt


def _clean_assistant_text(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    lines = [
        ln for ln in txt.splitlines()
        if not ln.strip().startswith(("[防长对话漂移锚点]", "> [路由：", "[路由："))
    ]
    return "\n".join(lines).strip() or txt


def _locate_transcript(cid: str) -> tuple[pathlib.Path | None, str]:
    if not _is_valid_cid(cid):
        return None, "mobile"
    cli_t = CLI_BRAIN / cid / ".system_generated" / "logs" / "transcript.jsonl"
    if cli_t.is_file():
        return cli_t, "mobile"
    desk_t = DESKTOP_BRAIN / cid / ".system_generated" / "logs" / "transcript.jsonl"
    if desk_t.is_file():
        return desk_t, "desktop"
    ds_t = DEEPSEEK_BRAIN / cid / ".system_generated" / "logs" / "transcript.jsonl"
    if ds_t.is_file():
        return ds_t, "mobile"
    return None, "mobile"


class _TransientTranscriptReadError(OSError):
    """Raised when a non-empty transcript file transiently fails to open/read (e.g. Windows atomic replace)."""


def _parse_jsonl_checked(p: pathlib.Path, *, retries: int = 3) -> tuple[list[dict[str, Any]], bool]:
    """Read and parse JSONL steps with short retry on transient OSError; returns (steps, read_ok)."""
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        steps: list[dict[str, Any]] = []
        try:
            with p.open("r", encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    s = ln.strip()
                    if not s:
                        continue
                    try:
                        o = json.loads(s)
                        if isinstance(o, dict):
                            steps.append(o)
                    except Exception:
                        continue
            return steps, True
        except FileNotFoundError:
            return [], True
        except OSError:
            if attempt + 1 < attempts:
                time.sleep(0.025 * (attempt + 1))
                continue
            return [], False
        except Exception:
            return [], False
    return [], False


def _parse_jsonl(p: pathlib.Path) -> list[dict[str, Any]]:
    steps, _ = _parse_jsonl_checked(p)
    return steps


def _load_full_steps(
    tf: pathlib.Path,
    needed: set[int],
    needed_pairs: set[tuple[int, str]] | None = None,
) -> dict[Any, dict[str, Any]]:
    if not needed and not needed_pairs:
        return {}
    tfull = tf.with_name("transcript_full.jsonl")
    if not tfull.is_file():
        return {}
    out: dict[Any, dict[str, Any]] = {}
    rem_si = set(needed)
    rem_pairs = set(needed_pairs or set())
    try:
        with tfull.open("r", encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                if not rem_si and not rem_pairs:
                    break
                m = _STEP_IDX_RE.search(ln[:120])
                if m and int(m.group(1)) not in rem_si:
                    continue
                try:
                    o = json.loads(ln)
                    si = o.get("step_index")
                    if isinstance(si, int) and si in rem_si:
                        ca = str(o.get("created_at") or "").strip()
                        pair = (si, ca)
                        if pair in rem_pairs:
                            out[pair] = o
                            rem_pairs.discard(pair)
                        out.setdefault(si, o)
                        if not any(p_si == si for p_si, _ in rem_pairs):
                            rem_si.discard(si)
                except Exception:
                    continue
    except Exception:
        pass
    return out


def _is_swarm_worker_quick(steps: list[dict[str, Any]]) -> bool:
    for s in steps:
        if s.get("type") == "USER_INPUT" and s.get("source") == "USER_EXPLICIT":
            return False
    return True


def _is_swarm_worker_file(tf: pathlib.Path) -> bool:
    """Fast check whether a transcript belongs to an internal swarm worker (no USER_EXPLICIT USER_INPUT)."""
    try:
        with tf.open("r", encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                if "USER_EXPLICIT" in ln and "USER_INPUT" in ln:
                    try:
                        o = json.loads(ln)
                        if isinstance(o, dict) and o.get("type") == "USER_INPUT" and o.get("source") == "USER_EXPLICIT":
                            return False
                    except Exception:
                        continue
        return True
    except OSError:
        return False


def _parse_iso_ts(val: Any) -> float:
    """Safely parse ISO-8601 timestamp string (Z or offset) to UTC epoch seconds; returns 0.0 on failure."""
    if isinstance(val, (int, float)):
        return float(val) if val > 0 else 0.0
    s = str(val or "").strip()
    if not s:
        return 0.0
    try:
        if s.endswith("Z") or s.endswith("z"):
            s = s[:-1] + "+00:00"
        s = _ISO_FRAC_RE.sub(r"\1", s)
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def _merge_messages_chronologically(*streams: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stably interleave one or more message lists in ascending chronological order (ts, orig_order)."""
    tagged: list[tuple[float, int, dict[str, Any]]] = []
    seq = 0
    for stream in streams:
        prev_ts = 0.0
        for m in stream:
            ts = _parse_iso_ts(m.get("time"))
            if ts > 0.0:
                prev_ts = ts
            else:
                ts = prev_ts
            tagged.append((ts, seq, m))
            seq += 1
    tagged.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in tagged]


def _get_cli_first_step_time(cli_cid: str) -> str:
    """Read the earliest step `created_at` from a CLI transcript (fallback watermark for pre-existing aliases)."""
    if not cli_cid:
        return ""
    tf = CLI_BRAIN / cli_cid / ".system_generated" / "logs" / "transcript.jsonl"
    if not tf.is_file():
        return ""
    try:
        with tf.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, ln in enumerate(fh):
                if idx >= 10:
                    break
                s = ln.strip()
                if not s:
                    continue
                try:
                    o = json.loads(s)
                    if isinstance(o, dict) and o.get("created_at"):
                        return str(o["created_at"]).strip()
                except Exception:
                    continue
    except Exception:
        pass
    return ""


_RECOMMENDED_TAG_RE = re.compile(
    r"^\s*(?:\(\s*Recommended\s*\)|\[\s*Recommended\s*\]|（\s*推荐\s*）|【\s*推荐\s*】)\s*",
    re.IGNORECASE,
)
_USER_CHOICE_PREFIX_RE = re.compile(
    r"^(?:我选择|已选择|选择|选|Selected|Choice)\s*[:：]\s*",
    re.IGNORECASE,
)


def _strip_recommended_tag(text: str) -> str:
    return _RECOMMENDED_TAG_RE.sub("", str(text or "").strip()).strip()


def _parse_ask_question_args(args: Any) -> list[dict[str, Any]]:
    if not isinstance(args, dict):
        return []
    raw_qs = args.get("questions")
    if isinstance(raw_qs, str):
        try:
            raw_qs = json.loads(raw_qs)
        except Exception:
            return []
    if not isinstance(raw_qs, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_qs:
        if not isinstance(item, dict):
            continue
        q_txt = str(item.get("question") or "").strip()
        raw_opts = item.get("options")
        if isinstance(raw_opts, str):
            try:
                raw_opts = json.loads(raw_opts)
            except Exception:
                raw_opts = []
        opts: list[str] = []
        if isinstance(raw_opts, list):
            for o in raw_opts:
                s_o = str(o if not isinstance(o, dict) else (o.get("label") or o.get("text") or o.get("value") or "")).strip()
                if s_o:
                    opts.append(s_o)
        if not q_txt and not opts:
            continue
        out.append({
            "question": q_txt,
            "is_multi_select": bool(item.get("is_multi_select", False)),
            "options": opts,
        })
    return out


def _strip_generic_meta_headers(raw_content: str) -> tuple[str, str, str]:
    """Strip leading `Created At:` / `Completed At:` headers and return `(body, created_at, completed_at)`."""
    lines = str(raw_content or "").replace("\r\n", "\n").split("\n")
    idx = 0
    created_at = ""
    completed_at = ""
    while idx < len(lines):
        ln = lines[idx].strip()
        if ln.startswith("Created At:"):
            val = ln.split(":", 1)[1].strip()
            if val and not created_at:
                created_at = val
            idx += 1
        elif ln.startswith("Completed At:"):
            val = ln.split(":", 1)[1].strip()
            if val:
                completed_at = val
            idx += 1
        else:
            break
    body = "\n".join(lines[idx:]).strip()
    return body, created_at, completed_at


def _strip_generic_timestamps(raw_content: str) -> tuple[str, str]:
    body, _, completed_at = _strip_generic_meta_headers(raw_content)
    return body, completed_at


def _match_answer_to_options(ans_text: str, options: list[str], is_multi: bool) -> tuple[list[int], str]:
    cleaned = _USER_CHOICE_PREFIX_RE.sub("", str(ans_text or "").strip()).strip()
    if not cleaned:
        return [], ""
    low_clean = cleaned.lower()
    stripped_clean = _strip_recommended_tag(cleaned).lower()
    if not options:
        return [], cleaned

    # Direct full-string match first
    for idx, opt in enumerate(options):
        o_str = str(opt or "").strip()
        o_stripped = _strip_recommended_tag(o_str)
        if low_clean == o_str.lower() or stripped_clean == o_stripped.lower():
            return [idx], ""

    if is_multi:
        selected: list[int] = []
        remaining = cleaned
        # Greedy match longer options first so substrings don't shadow full options
        indexed_opts = sorted(enumerate(options), key=lambda kv: len(str(kv[1] or "")), reverse=True)
        for idx, opt in indexed_opts:
            o_str = str(opt or "").strip()
            o_stripped = _strip_recommended_tag(o_str)
            matched = False
            for cand in (o_str, o_stripped):
                if cand and cand.lower() in remaining.lower():
                    pos = remaining.lower().find(cand.lower())
                    remaining = (remaining[:pos] + " " + remaining[pos + len(cand):]).strip()
                    matched = True
                    break
            if matched:
                selected.append(idx)
        selected.sort()
        leftover = re.sub(r"^[,;、\s\n]+|[,;、\s\n]+$", "", remaining).strip()
        if selected:
            return selected, leftover
        # Fallback token split
        parts = [p.strip() for p in re.split(r"[\n,;；、]+", cleaned) if p.strip()]
        custom_parts: list[str] = []
        for p in parts:
            p_low = _strip_recommended_tag(p).lower()
            hit = next(
                (i for i, o in enumerate(options) if _strip_recommended_tag(str(o or "")).lower() == p_low or str(o or "").strip().lower() == p.lower()),
                None,
            )
            if hit is not None:
                if hit not in selected:
                    selected.append(hit)
            else:
                custom_parts.append(p)
        selected.sort()
        return selected, "; ".join(custom_parts)

    # Numbered single choice fallback (e.g. "1" or "选1" or prefix match)
    m_num = re.match(r"^(?:第\s*)?(\d+)(?:\s*(?:个|项|号))?$", cleaned)
    if m_num:
        n_idx = int(m_num.group(1)) - 1
        if 0 <= n_idx < len(options):
            return [n_idx], ""
    if len(stripped_clean) >= 4:
        for idx, opt in enumerate(options):
            o_stripped = _strip_recommended_tag(str(opt or "")).lower()
            if o_stripped and o_stripped.startswith(stripped_clean):
                return [idx], ""
    return [], cleaned


def _parse_ask_question_answers(body: str, questions: list[dict[str, Any]]) -> tuple[list[str], list[list[int]], list[str]]:
    text = str(body or "").replace("\r\n", "\n").strip()
    n_qs = len(questions)
    answers = [""] * n_qs
    sel_indices: list[list[int]] = [[] for _ in range(n_qs)]
    custom_answers = [""] * n_qs
    if not text or n_qs == 0:
        return answers, sel_indices, custom_answers

    markers = list(re.finditer(r"(?:^|\n)A(\d+)\s*[:：]\s*", text))
    if markers:
        for pos, m in enumerate(markers):
            q_num = int(m.group(1))
            q_idx = q_num - 1
            if not (0 <= q_idx < n_qs):
                continue
            start = m.end()
            end = markers[pos + 1].start() if (pos + 1 < len(markers)) else len(text)
            ans_raw = text[start:end].strip()
            answers[q_idx] = ans_raw
            q_obj = questions[q_idx]
            idxs, cust = _match_answer_to_options(ans_raw, q_obj.get("options") or [], bool(q_obj.get("is_multi_select", False)))
            sel_indices[q_idx] = idxs
            custom_answers[q_idx] = cust
    else:
        q0 = questions[0]
        cleaned = _USER_CHOICE_PREFIX_RE.sub("", text).strip()
        answers[0] = cleaned
        idxs, cust = _match_answer_to_options(cleaned, q0.get("options") or [], bool(q0.get("is_multi_select", False)))
        sel_indices[0] = idxs
        custom_answers[0] = cust
    return answers, sel_indices, custom_answers


def _extract_plan_feedback_meta(tc: dict[str, Any]) -> dict[str, Any] | None:
    targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    am = targs.get("ArtifactMetadata")
    if isinstance(am, str):
        try:
            am = json.loads(am)
        except Exception:
            am = None
    if not isinstance(am, dict):
        return None
    if not (bool(am.get("RequestFeedback")) and bool(am.get("UserFacing"))):
        return None
    fp = str(targs.get("Path") or targs.get("TargetFile") or "").strip().strip('"')
    return {
        "summary": str(am.get("Summary") or "").strip(),
        "path": fp,
    }


_OFFLOAD_CHAT_TOOL_NAMES: frozenset[str] = frozenset({
    "offload_task_to_app",
    "offload_batch_subtasks",
})
_OFFLOAD_TOOL_SUFFIX_RE = re.compile(
    r"(?:^|[_:/.])(offload_task_to_app|offload_batch_subtasks)\Z",
    re.IGNORECASE,
)


def _safe_basename_only(raw_path: Any) -> str:
    s = str(raw_path or "").strip().strip('"').replace("\\", "/")
    if not s or "\r" in s or "\n" in s or "\x00" in s:
        return ""
    name = s.rstrip("/").rsplit("/", 1)[-1].strip()
    if not name or name in (".", "..") or ":" in name:
        return ""
    return name[:160]


def _unwrap_json_str(val: Any) -> str:
    if not isinstance(val, str):
        return ""
    s = val.strip()
    for _ in range(2):
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            try:
                dec = json.loads(s)
                if isinstance(dec, str):
                    s = dec.strip()
                    continue
            except Exception:
                s = s[1:-1].strip()
        break
    return s


def _parse_maybe_json_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return val
    if not isinstance(val, str):
        return {}
    s = val.strip()
    if not s:
        return {}
    cur: Any = s
    for _ in range(2):
        if isinstance(cur, dict):
            return cur
        if not isinstance(cur, str):
            return {}
        try:
            cur = json.loads(cur)
        except Exception:
            return {}
    return cur if isinstance(cur, dict) else {}


def _resolve_offload_tool_call(raw_name: Any, raw_args: Any) -> tuple[str, dict[str, Any]]:
    """Resolve direct, MCP-prefixed, or `call_mcp_tool`-wrapped offload tool invocations."""
    name_str = _unwrap_json_str(raw_name) if isinstance(raw_name, str) else str(raw_name or "").strip()
    args_dict = _parse_maybe_json_dict(raw_args)
    if name_str:
        m = _OFFLOAD_TOOL_SUFFIX_RE.search(name_str)
        if m:
            return m.group(1).lower(), args_dict
        if name_str.lower() == "call_mcp_tool" and args_dict:
            inner_name = _unwrap_json_str(
                args_dict.get("ToolName")
                or args_dict.get("tool_name")
                or args_dict.get("name")
                or ""
            )
            m_inner = _OFFLOAD_TOOL_SUFFIX_RE.search(inner_name) if inner_name else None
            if m_inner:
                inner_args = _parse_maybe_json_dict(
                    args_dict.get("Arguments")
                    if "Arguments" in args_dict
                    else (
                        args_dict.get("arguments")
                        if "arguments" in args_dict
                        else args_dict.get("args")
                    )
                )
                return m_inner.group(1).lower(), inner_args
    return "", {}


def _is_offload_tool_call(tc: Any) -> bool:
    if not isinstance(tc, dict):
        return False
    cname, _ = _resolve_offload_tool_call(tc.get("name"), tc.get("args"))
    return cname in _OFFLOAD_CHAT_TOOL_NAMES


def _extract_offload_target_paths(tc: dict[str, Any]) -> list[str]:
    """Extract target_file_path candidates from offload_task_to_app / offload_batch_subtasks calls."""
    cname, args = _resolve_offload_tool_call(tc.get("name"), tc.get("args"))
    if not cname or not isinstance(args, dict):
        return []
    paths: list[str] = []
    if cname == "offload_task_to_app":
        fp = str(args.get("target_file_path") or "").strip().strip('"')
        if fp:
            paths.append(fp)
    elif cname == "offload_batch_subtasks":
        subtasks = args.get("subtasks")
        if isinstance(subtasks, list):
            for st in subtasks[:20]:
                if isinstance(st, dict):
                    fp = str(st.get("target_file_path") or "").strip().strip('"')
                    if fp:
                        paths.append(fp)
    return paths


def _parse_offload_tool_result_dict(raw_output: Any, _depth: int = 0) -> dict[str, Any]:
    """Parse structured receipt/status metadata from an offload tool output (dict, MCP block, or JSON text)."""
    if raw_output is None or _depth > 3:
        return {}
    if isinstance(raw_output, dict):
        if "status" not in raw_output and "receipt_code" not in raw_output and isinstance(raw_output.get("content"), list):
            inner = _parse_offload_tool_result_dict(raw_output.get("content"), _depth + 1)
            if inner:
                return inner
        return raw_output
    if isinstance(raw_output, list):
        for item in raw_output:
            if isinstance(item, dict):
                if isinstance(item.get("text"), str):
                    inner = _parse_offload_tool_result_dict(item.get("text"), _depth + 1)
                    if inner:
                        return inner
                elif "status" in item or "receipt_code" in item:
                    return item
        return {}
    if not isinstance(raw_output, str):
        return {}
    cleaned, _ = _strip_generic_timestamps(raw_output)
    cleaned = cleaned.strip()
    if not cleaned:
        return {}
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, (dict, list)):
            return _parse_offload_tool_result_dict(parsed, _depth + 1)
    except Exception:
        pass
    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace >= 0 and last_brace > first_brace:
        try:
            parsed_sub = json.loads(cleaned[first_brace : last_brace + 1])
            if isinstance(parsed_sub, dict):
                return _parse_offload_tool_result_dict(parsed_sub, _depth + 1)
        except Exception:
            pass
    # Regex fallback for truncated JSON tool outputs in compact transcripts
    fallback: dict[str, Any] = {}
    for skey in (
        "status",
        "error_code",
        "receipt_code",
        "task_id",
        "parent_job_id",
        "actual_model",
        "target_app_model",
        "thinking_level",
        "target_thinking_level",
        "mode",
        "reason",
        "error_message",
        "written_file",
    ):
        ms = re.search(rf'"{skey}"\s*:\s*"((?:\\.|[^"\\])*)"', cleaned)
        if ms:
            try:
                fallback[skey] = json.loads(f'"{ms.group(1)}"')
            except Exception:
                fallback[skey] = ms.group(1)
    for nkey in (
        "estimated_tokens_saved",
        "saved_tokens",
        "total_saved_tokens",
        "completed_count",
        "failed_count",
        "succeeded",
        "failed",
    ):
        mn = re.search(rf'"{nkey}"\s*:\s*(\d+)', cleaned)
        if mn:
            try:
                fallback[nkey] = int(mn.group(1))
            except Exception:
                pass
    md = re.search(r'"duration_s"\s*:\s*(\d+(?:\.\d+)?)', cleaned)
    if md:
        try:
            fallback["duration_s"] = float(md.group(1))
        except Exception:
            pass
    return fallback


def _normalize_offload_exec_status(
    raw_status: str,
    error_code: str,
    step_status: str,
    *,
    completed_count: int = 0,
    failed_count: int = 0,
    has_later_turn: bool = True,
) -> str:
    rs = str(raw_status or "").strip().upper()
    ec = str(error_code or "").strip().upper()
    ss = str(step_status or "").strip().upper()

    if ss in ("WAITING", "RUNNING", "PENDING", "IN_PROGRESS", "ACTIVE"):
        return "running"
    if ss in ("REJECTED", "CANCELED", "CANCELLED"):
        return "cancelled"

    for tok in (ec, rs):
        if not tok:
            continue
        if tok in ("LOGIN_REQUIRED", "LOGIN_IN_PROGRESS"):
            return "login_required"
        if tok == "CHALLENGE_REQUIRED":
            return "challenge_required"
        if tok == "DOM_LIMIT_HIT":
            return "dom_limit_hit"
        if tok in ("CIRCUIT_OPEN", "OFFLOAD_PAUSED", "DAEMON_OFFLINE", "DAEMON_REQUEST_ERROR"):
            return "fallback"
        if tok in ("CANCELLED", "CANCELED", "REJECTED"):
            return "cancelled"
        if tok in ("PARTIAL", "PARTIAL_SUCCESS"):
            return "partial"
        if tok in ("SUCCESS", "OK", "COMPLETED"):
            if failed_count > 0 and completed_count > 0:
                return "partial"
            return "success"
        if tok in ("ERROR", "FAILED", "INVALID_ARGUMENT", "INVALID_TARGET_PATH", "TIMEOUT", "MODEL_LOCKED"):
            return "error"

    if completed_count > 0 and failed_count > 0:
        return "partial"
    if completed_count > 0 and failed_count == 0:
        return "success"
    if failed_count > 0 and completed_count == 0:
        return "error"
    if ss in ("ERROR", "FAILED"):
        return "error"
    if not has_later_turn and not ss:
        return "running"
    if ss in ("DONE", "COMPLETED"):
        return "success"
    return ""


def _build_offload_tool_meta(
    canonical_name: str,
    args: dict[str, Any],
    *,
    raw_output: Any = None,
    step_status: str = "",
    has_later_turn: bool = True,
    prev_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prev = dict(prev_meta) if isinstance(prev_meta, dict) else {}
    is_batch = canonical_name == "offload_batch_subtasks"
    subtasks_raw = args.get("subtasks") if isinstance(args.get("subtasks"), list) else []

    subtask_labels: list[str] = []
    batch_first_mode = ""
    batch_first_model = ""
    batch_first_thinking_level = ""
    batch_first_target = ""
    if is_batch and subtasks_raw:
        for st in subtasks_raw[:10]:
            if not isinstance(st, dict):
                continue
            lbl = str(
                st.get("subtask_label")
                or st.get("task_summary")
                or st.get("summary")
                or _safe_basename_only(st.get("target_file_path"))
                or ""
            ).strip()
            if lbl:
                subtask_labels.append(lbl[:60])
            if not batch_first_mode and isinstance(st.get("mode"), str) and st.get("mode").strip():
                batch_first_mode = st.get("mode").strip().lower()
            if not batch_first_model:
                bm = str(st.get("model") or st.get("preferred_model") or "").strip()
                if bm:
                    batch_first_model = bm[:64]
            if not batch_first_thinking_level:
                btl = _normalize_offload_thinking_level(st.get("thinking_level"))
                if btl:
                    batch_first_thinking_level = btl
            if not batch_first_target:
                bt = str(st.get("target_file_path") or "").strip().strip('"')
                if bt:
                    batch_first_target = bt
    elif not is_batch:
        sl_single = str(args.get("subtask_label") or "").strip()[:80]
        if sl_single:
            subtask_labels = [sl_single]
    if not subtask_labels and isinstance(prev.get("subtask_labels"), list):
        subtask_labels = [str(x)[:60] for x in prev["subtask_labels"][:10] if str(x or "").strip()]

    subtasks_count = (
        len(subtasks_raw)
        if (is_batch and subtasks_raw)
        else (int(prev.get("subtasks_count") or 0) if is_batch else 1)
    )

    task_summary = str(
        args.get("task_summary")
        or args.get("job_summary")
        or args.get("summary")
        or prev.get("task_summary")
        or ""
    ).strip()[:120]
    if not task_summary:
        if is_batch and subtask_labels:
            task_summary = subtask_labels[0][:120]
        elif not is_batch:
            raw_p = str(args.get("prompt") or "").strip()
            if raw_p:
                task_summary = raw_p.splitlines()[0].strip()[:80]

    raw_mode = str(args.get("mode") or batch_first_mode or prev.get("mode") or "").strip().lower()
    mode = raw_mode if raw_mode in _OFFLOAD_VALID_MODES else "task"

    raw_preferred_model = str(
        args.get("preferred_model")
        or args.get("model")
        or batch_first_model
        or prev.get("preferred_model")
        or "auto"
    ).strip()[:64]
    preferred_model = (
        "auto"
        if raw_preferred_model == "auto"
        else _normalize_offload_model_name(raw_preferred_model, default="auto")[:64]
    )

    thinking_level = (
        _normalize_offload_thinking_level(args.get("thinking_level"))
        or batch_first_thinking_level
        or _normalize_offload_thinking_level(prev.get("thinking_level"))
        or ""
    )

    raw_cp = str(args.get("conversation_policy") or prev.get("conversation_policy") or "fresh").strip().lower()
    conversation_policy = raw_cp if raw_cp in ("fresh", "continue") else "fresh"

    target_file_path = str(
        args.get("target_file_path")
        or batch_first_target
        or prev.get("target_file_path")
        or ""
    ).strip().strip('"')
    parent_job_id = str(args.get("parent_job_id") or prev.get("parent_job_id") or "").strip()[:64]
    subtask_label = str(args.get("subtask_label") or prev.get("subtask_label") or "").strip()[:80]

    actual_model = _normalize_offload_model_name(prev.get("actual_model"), default="")[:64]
    raw_status = str(prev.get("raw_status") or "").strip()[:48]
    error_code = str(prev.get("error_code") or "").strip()[:48]
    receipt_code = str(prev.get("receipt_code") or "").strip()[:64]
    task_id = str(prev.get("task_id") or "").strip()[:64]
    saved_tokens = int(prev.get("saved_tokens") or 0)
    duration_s = float(prev.get("duration_s") or 0.0)
    completed_count = int(prev.get("completed_count") or 0)
    failed_count = int(prev.get("failed_count") or 0)
    reason = str(prev.get("reason") or "").strip()[:160]

    res = _parse_offload_tool_result_dict(raw_output)
    if res:
        if res.get("status"):
            raw_status = str(res.get("status") or "").strip()[:48]
        if res.get("error_code"):
            error_code = str(res.get("error_code") or "").strip()[:48]
        if res.get("receipt_code"):
            receipt_code = str(res.get("receipt_code") or "").strip()[:64]
        if res.get("task_id"):
            task_id = str(res.get("task_id") or "").strip()[:64]
        if res.get("parent_job_id") and not parent_job_id:
            parent_job_id = str(res.get("parent_job_id") or "").strip()[:64]
        rm = str(res.get("mode") or "").strip().lower()
        if rm in _OFFLOAD_VALID_MODES:
            mode = rm
        am = _normalize_offload_model_name(
            res.get("actual_model") or res.get("target_app_model") or res.get("model") or "",
            default="",
        )
        if am:
            actual_model = am[:64]
        rtl = _normalize_offload_thinking_level(
            res.get("thinking_level") or res.get("target_thinking_level")
        )
        if rtl:
            thinking_level = rtl
        wf = str(res.get("written_file") or res.get("target_file_path") or "").strip().strip('"')
        if wf and not target_file_path:
            target_file_path = wf
        if res.get("reason") or res.get("error_message") or res.get("error"):
            reason = str(res.get("reason") or res.get("error_message") or res.get("error") or "").strip()[:160]
        for tk_key in ("total_saved_tokens", "estimated_tokens_saved", "saved_tokens"):
            tv = res.get(tk_key)
            if isinstance(tv, (int, float)) and not isinstance(tv, bool) and tv >= 0:
                saved_tokens = int(tv)
                break
        dv = res.get("duration_s")
        if isinstance(dv, (int, float)) and not isinstance(dv, bool) and math.isfinite(float(dv)) and dv >= 0:
            duration_s = round(float(dv), 2)

        batch_items = (
            res.get("results")
            if isinstance(res.get("results"), list)
            else (res.get("subtasks") if isinstance(res.get("subtasks"), list) else None)
        )
        if is_batch and isinstance(batch_items, list):
            if subtasks_count <= 0:
                subtasks_count = len(batch_items)
            c_ok = 0
            c_fail = 0
            tok_sum = 0
            first_item_err = ""
            for bi in batch_items:
                if not isinstance(bi, dict):
                    continue
                bst = str(bi.get("status") or "").strip().upper()
                bec = str(bi.get("error_code") or "").strip().upper()
                if bi.get("ok") is True or bst in ("SUCCESS", "OK", "COMPLETED"):
                    c_ok += 1
                elif bi.get("ok") is False or bst in ("ERROR", "FAILED", "CIRCUIT_OPEN", "LOGIN_REQUIRED", "LOGIN_IN_PROGRESS", "CHALLENGE_REQUIRED", "DOM_LIMIT_HIT", "CANCELLED", "MODEL_LOCKED"):
                    c_fail += 1
                    if not first_item_err:
                        if bec in ("LOGIN_REQUIRED", "LOGIN_IN_PROGRESS", "CHALLENGE_REQUIRED", "DOM_LIMIT_HIT", "CIRCUIT_OPEN", "MODEL_LOCKED"):
                            first_item_err = bec
                        elif bst in ("LOGIN_REQUIRED", "LOGIN_IN_PROGRESS", "CHALLENGE_REQUIRED", "DOM_LIMIT_HIT", "CIRCUIT_OPEN", "MODEL_LOCKED"):
                            first_item_err = bst
                for bt_key in ("estimated_tokens_saved", "saved_tokens"):
                    btv = bi.get(bt_key)
                    if isinstance(btv, (int, float)) and not isinstance(btv, bool) and btv > 0:
                        tok_sum += int(btv)
                        break
                if not receipt_code and bi.get("receipt_code"):
                    receipt_code = str(bi.get("receipt_code") or "").strip()[:64]
                if not actual_model and (bi.get("actual_model") or bi.get("model")):
                    actual_model = _normalize_offload_model_name(
                        bi.get("actual_model") or bi.get("model") or "",
                        default="",
                    )[:64]
                if not thinking_level:
                    btl_res = _normalize_offload_thinking_level(bi.get("thinking_level"))
                    if btl_res:
                        thinking_level = btl_res
            completed_count = c_ok
            failed_count = c_fail
            if c_ok == 0 and c_fail > 0 and first_item_err and not error_code:
                error_code = first_item_err
            if saved_tokens == 0 and tok_sum > 0:
                saved_tokens = tok_sum
        else:
            for ck in ("completed_count", "succeeded", "ok_count"):
                cv = res.get(ck)
                if isinstance(cv, int) and not isinstance(cv, bool) and cv >= 0:
                    completed_count = cv
                    break
            for fk in ("failed_count", "failed", "error_count"):
                fv = res.get(fk)
                if isinstance(fv, int) and not isinstance(fv, bool) and fv >= 0:
                    failed_count = fv
                    break

    norm_status = _normalize_offload_exec_status(
        raw_status,
        error_code,
        step_status,
        completed_count=completed_count,
        failed_count=failed_count,
        has_later_turn=has_later_turn,
    )
    if not is_batch and norm_status == "success" and completed_count == 0:
        completed_count = 1

    return {
        "tool_name": canonical_name,
        "is_batch": is_batch,
        "task_summary": task_summary,
        "mode": mode,
        "preferred_model": preferred_model,
        "actual_model": actual_model,
        "thinking_level": thinking_level,
        "subtasks_count": subtasks_count,
        "subtask_labels": subtask_labels,
        "parent_job_id": parent_job_id,
        "subtask_label": subtask_label,
        "conversation_policy": conversation_policy,
        "target_file_path": target_file_path,
        "target_filename": _safe_basename_only(target_file_path),
        "status": norm_status,
        "raw_status": raw_status,
        "error_code": error_code,
        "receipt_code": receipt_code,
        "task_id": task_id,
        "saved_tokens": saved_tokens,
        "duration_s": duration_s,
        "completed_count": completed_count,
        "failed_count": failed_count,
        "reason": reason,
    }


def _apply_offload_tool_metadata(
    tool_item: dict[str, Any],
    raw_name: Any,
    raw_args: Any,
    *,
    raw_output: Any = None,
    step_status: str = "",
    has_later_turn: bool = True,
    prev_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cname, cargs = _resolve_offload_tool_call(raw_name, raw_args)
    if not cname and isinstance(prev_meta, dict):
        pm_name = str(prev_meta.get("tool_name") or "").strip().lower()
        if pm_name in _OFFLOAD_CHAT_TOOL_NAMES:
            cname = pm_name
            cargs = {}
    if not cname:
        return tool_item
    meta = _build_offload_tool_meta(
        cname,
        cargs,
        raw_output=raw_output,
        step_status=step_status,
        has_later_turn=has_later_turn,
        prev_meta=prev_meta,
    )
    tool_item["name"] = cname
    tool_item["offload"] = meta
    display_target = (
        meta.get("task_summary")
        or meta.get("target_filename")
        or (f"{meta['subtasks_count']} 项并行子任务" if meta.get("is_batch") and meta.get("subtasks_count") else "")
    )
    if display_target:
        tool_item["target"] = str(display_target)[:120]
    if meta.get("status") == "running" and not tool_item.get("state"):
        tool_item["state"] = "ACTIVE"
    elif meta.get("status") == "cancelled":
        tool_item["state"] = "REJECTED"
    return tool_item


_SHOWING_LINES_RE = re.compile(r"^Showing lines\s+(\d+)-(\d+)(?:\s+of\s+(\d+))?", re.MULTILINE)
_EXIT_CODE_RE = re.compile(r"(?:^|\n)Command exited with code\s+(-?\d+)\b")
_CMD_OUTPUT_HDR_RE = re.compile(r"^(?:Command exited with code\s+-?\d+\.?\s*\n*)?(?:Command output:\s*\n*)?", re.IGNORECASE)

_TOOL_META_MAP: dict[str, tuple[str, str]] = {
    "read_file": ("read", "analyzed"),
    "view_file": ("read", "analyzed"),
    "view_file_outline": ("read", "analyzed"),
    "view_code_item": ("read", "analyzed"),
    "read_resource": ("read", "read"),
    "read": ("read", "read"),
    "edit_file": ("edit", "edited"),
    "replace_file_content": ("edit", "edited"),
    "multi_replace_file_content": ("edit", "edited"),
    "edit": ("edit", "edited"),
    "write_file": ("create", "created"),
    "write_to_file": ("create", "created"),
    "create_file": ("create", "created"),
    "save_file": ("create", "created"),
    "write": ("create", "created"),
    "list_dir": ("search", "listed"),
    "list_resources": ("search", "listed"),
    "find_by_name": ("search", "searched"),
    "grep_search": ("search", "searched"),
    "search_web": ("search", "searched"),
    "search_marketplace": ("search", "searched"),
    "glob": ("search", "searched"),
    "grep": ("search", "searched"),
    "run_command": ("command", "command"),
    "bash": ("command", "command"),
    "execute_command": ("command", "command"),
    "shell": ("command", "command"),
    "command_status": ("command", "command"),
    "read_terminal": ("command", "command"),
    "send_command_input": ("command", "command"),
    "offload_task_to_app": ("other", "output"),
    "offload_batch_subtasks": ("other", "output"),
}
_ACP_KIND_TO_META: dict[str, tuple[str, str]] = {
    "read": ("read", "analyzed"),
    "edit": ("edit", "edited"),
    "delete": ("edit", "edited"),
    "move": ("edit", "edited"),
    "execute": ("command", "command"),
    "search": ("search", "searched"),
    "fetch": ("search", "searched"),
}
_TOOL_PATH_KEYS: tuple[str, ...] = (
    "Path",
    "TargetFile",
    "AbsolutePath",
    "File",
    "target_file_path",
    "path",
    "file_path",
    "DirectoryPath",
    "SearchPath",
    "SearchDirectory",
)
_TOOL_TARGET_KEYS: tuple[str, ...] = (
    "Path",
    "TargetFile",
    "AbsolutePath",
    "File",
    "DirectoryPath",
    "SearchPath",
    "CommandLine",
    "command",
    "toolSummary",
    "query",
    "Url",
    "url",
    "path",
    "file_path",
    "focus",
    "Role",
)


def _parse_pos_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val if val >= 1 else None
    s = _unwrap_json_str(val) if isinstance(val, str) else str(val).strip()
    if s and s.isdigit():
        n = int(s)
        return n if n >= 1 else None
    return None


def _unwrap_tool_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        src = raw_args
    else:
        src = _parse_maybe_json_dict(raw_args)
    if not isinstance(src, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in src.items():
        if isinstance(v, str):
            out[k] = _unwrap_json_str(v)
        else:
            out[k] = v
    return out


def _coerce_raw_output_text(raw_output: Any) -> str:
    if raw_output is None:
        return ""
    if isinstance(raw_output, str):
        return raw_output
    if isinstance(raw_output, list):
        parts: list[str] = []
        for item in raw_output[:16]:
            if isinstance(item, dict):
                if isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), dict) and isinstance(item["content"].get("text"), str):
                    parts.append(item["content"]["text"])
                elif item.get("type") == "diff" and item.get("path"):
                    parts.append(f"Diff: {item['path']}")
            elif isinstance(item, str):
                parts.append(item)
        if parts:
            return "\n".join(parts)
    if isinstance(raw_output, dict):
        if isinstance(raw_output.get("text"), str):
            return raw_output["text"]
        if isinstance(raw_output.get("content"), list):
            inner = _coerce_raw_output_text(raw_output["content"])
            if inner:
                return inner
        if isinstance(raw_output.get("output"), str):
            return raw_output["output"]
        if isinstance(raw_output.get("stdout"), str) or isinstance(raw_output.get("stderr"), str):
            so = str(raw_output.get("stdout") or "")
            se = str(raw_output.get("stderr") or "")
            return "\n".join(x for x in (so, se) if x)
        try:
            return json.dumps(raw_output, ensure_ascii=False)
        except Exception:
            return str(raw_output)
    return str(raw_output)


def _format_args_preview(args: dict[str, Any], max_chars: int = _TOOL_ARGS_PREVIEW_MAX_CHARS) -> str:
    if not args:
        return ""
    lines: list[str] = []
    verbose_keys = {"Content", "content", "Replacement", "Target", "ReplacedText", "prompt", "text", "brief"}
    for k, v in args.items():
        if v is None or v == "":
            continue
        if isinstance(v, (dict, list)):
            try:
                s = json.dumps(v, ensure_ascii=False)
            except Exception:
                s = str(v)
        else:
            s = str(v)
        s = s.strip()
        if not s:
            continue
        lim = 180 if str(k) in verbose_keys else 360
        if len(s) > lim:
            s = s[:lim].rstrip() + f"… ({len(s)} chars)"
        lines.append(f"{k}: {s}")
    joined = _redact_secrets("\n".join(lines))
    if len(joined) > max_chars:
        return joined[:max_chars].rstrip() + "…"
    return joined


def _format_output_preview(name_low: str, body: str, max_chars: int = _TOOL_OUTPUT_PREVIEW_MAX_CHARS) -> str:
    txt = str(body or "").strip()
    if not txt:
        return ""
    if name_low in ("run_command", "bash", "execute_command", "shell"):
        stripped = _CMD_OUTPUT_HDR_RE.sub("", txt, count=1).strip()
        if stripped:
            txt = stripped
    txt = _redact_secrets(txt)
    if len(txt) > max_chars:
        return txt[:max_chars].rstrip() + "…"
    return txt


def _calc_duration_ms(started_at: str, completed_at: str) -> int | None:
    if not started_at or not completed_at:
        return None
    t0 = _parse_iso_ts(started_at)
    t1 = _parse_iso_ts(completed_at)
    if t0 > 0.0 and t1 >= t0:
        return max(0, int(round((t1 - t0) * 1000.0)))
    return None


def _enrich_tool_item(
    name: str,
    raw_args: Any = None,
    *,
    call_id: str = "",
    state: str = "DONE",
    raw_output: Any = None,
    step_status: str = "",
    started_at: str = "",
    completed_at: str = "",
    step_index: int | None = None,
    locations: list[Any] | None = None,
    title_hint: str = "",
    kind_hint: str = "",
    has_later_turn: bool = True,
    prev_item: dict[str, Any] | None = None,
    preview_roots: tuple[pathlib.Path, ...] | None = None,
) -> dict[str, Any]:
    prev = prev_item if isinstance(prev_item, dict) else {}
    tname = str(name or prev.get("name") or "").strip()
    args = _unwrap_tool_args(raw_args)
    roots = preview_roots if preview_roots is not None else _get_preview_allowed_roots()

    cname, cargs_off = _resolve_offload_tool_call(tname, args)
    is_offload = bool(cname)
    eff_name = cname if is_offload else tname
    name_low = eff_name.lower()

    state_u = str(state or prev.get("state") or "DONE").upper()
    if state_u not in ("ACTIVE", "DONE", "REJECTED"):
        state_u = "DONE"
    st_u = str(step_status or "").strip().upper()

    raw_out_str = _coerce_raw_output_text(raw_output)
    body, gen_created_at, gen_completed_at = _strip_generic_meta_headers(raw_out_str) if raw_out_str else ("", "", "")
    body_low = body.strip().lower()

    if st_u in ("REJECTED", "CANCELED", "CANCELLED") or body_low.startswith(
        ("rejected", "user rejected", "denied", "permission denied")
    ):
        state_u = "REJECTED"

    exit_code: int | None = prev.get("exit_code") if isinstance(prev.get("exit_code"), int) else None
    if body:
        m_ec = _EXIT_CODE_RE.search(body)
        if m_ec:
            try:
                exit_code = int(m_ec.group(1))
            except Exception:
                pass

    if state_u == "ACTIVE":
        norm_status = "running"
    elif state_u == "REJECTED":
        norm_status = "rejected"
    elif st_u in ("ERROR", "FAILED") or (exit_code is not None and exit_code != 0):
        norm_status = "error"
    else:
        norm_status = "done"

    if name_low in _TOOL_META_MAP:
        category, action = _TOOL_META_MAP[name_low]
        if name_low in ("write_file", "write_to_file") and str(args.get("Append") or "").lower() in ("true", "1"):
            category, action = ("edit", "edited")
    else:
        k_low = str(kind_hint or "").strip().lower()
        category, action = _ACP_KIND_TO_META.get(k_low, ("other", "other"))

    start_line = _parse_pos_int(args.get("StartLine") if "StartLine" in args else args.get("start_line"))
    end_line = _parse_pos_int(args.get("EndLine") if "EndLine" in args else args.get("end_line"))
    total_lines: int | None = prev.get("total_lines") if isinstance(prev.get("total_lines"), int) else None

    if name_low == "multi_replace_file_content" and (start_line is None or end_line is None):
        raw_chunks = args.get("ReplacementChunks")
        if isinstance(raw_chunks, str):
            try:
                raw_chunks = json.loads(raw_chunks)
            except Exception:
                raw_chunks = None
        if isinstance(raw_chunks, list):
            c_starts: list[int] = []
            c_ends: list[int] = []
            for ch in raw_chunks:
                if isinstance(ch, dict):
                    cs = _parse_pos_int(ch.get("StartLine"))
                    ce = _parse_pos_int(ch.get("EndLine"))
                    if cs is not None:
                        c_starts.append(cs)
                    if ce is not None:
                        c_ends.append(ce)
            if c_starts and start_line is None:
                start_line = min(c_starts)
            if c_ends and end_line is None:
                end_line = max(c_ends)

    if body:
        m_lines = _SHOWING_LINES_RE.search(body)
        if m_lines:
            g_start = _parse_pos_int(m_lines.group(1))
            g_end = _parse_pos_int(m_lines.group(2))
            g_total = _parse_pos_int(m_lines.group(3)) if m_lines.group(3) else None
            if start_line is None and g_start is not None:
                start_line = g_start
            if g_end is not None and (end_line is None or (start_line == g_start and g_end < end_line)):
                end_line = g_end
            if g_total is not None:
                total_lines = g_total

    if start_line is None and isinstance(locations, list):
        for loc in locations:
            if isinstance(loc, dict):
                l_num = _parse_pos_int(loc.get("line"))
                if l_num is not None:
                    start_line = l_num
                    if end_line is None:
                        end_line = l_num
                    break

    if start_line is None and isinstance(prev.get("start_line"), int):
        start_line = prev["start_line"]
    if end_line is None and isinstance(prev.get("end_line"), int):
        end_line = prev["end_line"]

    raw_fp = ""
    if not is_offload:
        for pk in _TOOL_PATH_KEYS:
            val = args.get(pk)
            if isinstance(val, str) and val.strip():
                raw_fp = val.strip()
                break
        if not raw_fp and isinstance(locations, list):
            for loc in locations:
                if isinstance(loc, dict) and loc.get("path"):
                    raw_fp = str(loc["path"]).strip()
                    break

    file_path = ""
    rel_path = ""
    previewable = False
    if raw_fp:
        file_path, rel_path, previewable = _resolve_preview_file_info(raw_fp, roots)
    elif prev.get("file_path") or prev.get("rel_path"):
        file_path = str(prev.get("file_path") or "")
        rel_path = str(prev.get("rel_path") or "")
        previewable = bool(prev.get("previewable", False))

    target = ""
    if eff_name == "ask_question":
        qs = _parse_ask_question_args(args)
        if qs and qs[0].get("question"):
            target = str(qs[0]["question"]).strip().splitlines()[0][:80]
    if not target and rel_path and category in ("read", "edit", "create", "search"):
        target = rel_path[:100]
    if not target and args:
        for tk in _TOOL_TARGET_KEYS:
            val = args.get(tk)
            if val:
                target = _redact_secrets(str(val).strip().splitlines()[0])[:90]
                break
    if not target and title_hint and title_hint.strip() != eff_name:
        target = _redact_secrets(title_hint.strip().splitlines()[0])[:90]
    if not target and prev.get("target"):
        target = str(prev["target"])

    eff_started = gen_created_at or started_at or str(prev.get("started_at") or "")
    eff_completed = gen_completed_at or completed_at or str(prev.get("completed_at") or "")
    duration_ms = _calc_duration_ms(eff_started, eff_completed)
    if duration_ms is None and isinstance(prev.get("duration_ms"), int):
        duration_ms = prev["duration_ms"]

    args_preview = _format_args_preview(args) or str(prev.get("args_preview") or "")
    output_preview = _format_output_preview(name_low, body) if body else str(prev.get("output_preview") or "")

    eff_cid = str(call_id or prev.get("call_id") or "").strip()
    item: dict[str, Any] = {
        "name": eff_name,
        "target": target,
        "state": state_u,
        "status": norm_status,
        "category": category,
        "action": action,
        "file_path": file_path,
        "rel_path": rel_path,
        "start_line": start_line,
        "end_line": end_line,
        "total_lines": total_lines,
        "previewable": previewable,
        "args_preview": args_preview,
        "output_preview": output_preview,
        "exit_code": exit_code,
        "started_at": eff_started,
        "completed_at": eff_completed,
        "duration_ms": duration_ms,
        "step_index": step_index if step_index is not None else prev.get("step_index"),
    }
    if eff_cid:
        item["call_id"] = eff_cid

    if is_offload:
        _apply_offload_tool_metadata(
            item,
            eff_name,
            cargs_off,
            raw_output=raw_output,
            step_status=st_u or state_u,
            has_later_turn=has_later_turn,
            prev_meta=prev.get("offload") if isinstance(prev.get("offload"), dict) else None,
        )
        off_meta = item.get("offload") if isinstance(item.get("offload"), dict) else {}
        if off_meta.get("status") == "error":
            item["status"] = "error"
        elif off_meta.get("status") == "cancelled":
            item["state"] = "REJECTED"
            item["status"] = "rejected"
        elif off_meta.get("status") in ("success", "partial"):
            item["state"] = "DONE"
            item["status"] = "done"

        cand_off_paths: list[str] = []
        for op in _extract_offload_target_paths({"name": eff_name, "args": cargs_off}):
            if op and op not in cand_off_paths:
                cand_off_paths.append(op)
        if off_meta.get("target_file_path"):
            tfp = str(off_meta["target_file_path"])
            if tfp not in cand_off_paths:
                cand_off_paths.append(tfp)
        if raw_out_str:
            off_res = _parse_offload_tool_result_dict(raw_out_str)
            wf_s = str(off_res.get("written_file") or "").strip().strip('"')
            if wf_s and wf_s not in cand_off_paths:
                cand_off_paths.append(wf_s)
            for bri in (off_res.get("results") if isinstance(off_res.get("results"), list) else [])[:20]:
                if isinstance(bri, dict):
                    wfb = str(bri.get("written_file") or bri.get("target_file_path") or "").strip().strip('"')
                    if wfb and wfb not in cand_off_paths:
                        cand_off_paths.append(wfb)
        files_out: list[dict[str, Any]] = []
        seen_fp_keys: set[str] = set()
        for c_op in cand_off_paths:
            fps, rps, pvw = _resolve_preview_file_info(c_op, roots)
            fk = (fps or c_op).lower() if os.name == "nt" else (fps or c_op)
            if not fk or fk in seen_fp_keys:
                continue
            seen_fp_keys.add(fk)
            files_out.append({
                "file_path": fps,
                "rel_path": rps or _safe_basename_only(c_op),
                "action": "output",
                "start_line": None,
                "end_line": None,
                "previewable": pvw,
            })
        if files_out:
            item["files"] = files_out
            first_prev = next((x for x in files_out if x.get("previewable")), files_out[0])
            if not item.get("file_path") and first_prev.get("file_path"):
                item["file_path"] = first_prev["file_path"]
                item["rel_path"] = first_prev["rel_path"]
                item["previewable"] = bool(first_prev.get("previewable"))
    elif isinstance(prev.get("files"), list) and prev["files"]:
        item["files"] = [dict(x) for x in prev["files"] if isinstance(x, dict)]

    return item


def _upsert_tool_item(
    tools_list: list[dict[str, Any]],
    new_item: dict[str, Any],
    *,
    tool_idx_by_id: dict[str, int] | None = None,
    seg_tools_list: list[dict[str, Any]] | None = None,
    fallback_prefix: str = "",
) -> tuple[int, bool]:
    """Insert or update a tool entry in-place by `call_id` or active `(name, file_path/target)` match.

    Returns `(index, changed)`.
    """
    cid_k = str(new_item.get("call_id") or "").strip()
    tname_low = str(new_item.get("name") or "").strip().lower()
    tstate = str(new_item.get("state") or "DONE").upper()
    tkey = str(new_item.get("file_path") or new_item.get("target") or "").strip().lower()

    match_idx: int | None = None
    if cid_k:
        if tool_idx_by_id is not None and cid_k in tool_idx_by_id:
            cand_i = tool_idx_by_id[cid_k]
            if 0 <= cand_i < len(tools_list):
                match_idx = cand_i
        if match_idx is None:
            for idx, existing in enumerate(tools_list):
                if str(existing.get("call_id") or "").strip() == cid_k:
                    match_idx = idx
                    break

    if match_idx is None and tstate != "ACTIVE":
        # Match an existing ACTIVE item with same name + target first (reverse), else earliest ACTIVE with same name
        if tkey:
            for idx in range(len(tools_list) - 1, -1, -1):
                ex = tools_list[idx]
                if ex.get("state") == "ACTIVE" and str(ex.get("name") or "").strip().lower() == tname_low:
                    ex_key = str(ex.get("file_path") or ex.get("target") or "").strip().lower()
                    if ex_key == tkey:
                        match_idx = idx
                        break
        if match_idx is None:
            for idx, ex in enumerate(tools_list):
                if ex.get("state") == "ACTIVE" and str(ex.get("name") or "").strip().lower() == tname_low:
                    match_idx = idx
                    break

    if match_idx is not None:
        prev = tools_list[match_idx]
        merged = dict(new_item)
        if not merged.get("call_id") and prev.get("call_id"):
            merged["call_id"] = prev["call_id"]
        if not merged.get("started_at") and prev.get("started_at"):
            merged["started_at"] = prev["started_at"]
            if merged.get("completed_at") and merged.get("duration_ms") is None:
                merged["duration_ms"] = _calc_duration_ms(str(merged["started_at"]), str(merged["completed_at"]))
        if not merged.get("file_path") and prev.get("file_path"):
            merged["file_path"] = prev["file_path"]
            merged["rel_path"] = prev.get("rel_path") or merged.get("rel_path") or ""
            merged["previewable"] = bool(prev.get("previewable", False))
        if merged.get("start_line") is None and prev.get("start_line") is not None:
            merged["start_line"] = prev["start_line"]
        if merged.get("end_line") is None and prev.get("end_line") is not None:
            merged["end_line"] = prev["end_line"]
        if merged.get("total_lines") is None and prev.get("total_lines") is not None:
            merged["total_lines"] = prev["total_lines"]
        if not merged.get("args_preview") and prev.get("args_preview"):
            merged["args_preview"] = prev["args_preview"]
        if not merged.get("target") and prev.get("target"):
            merged["target"] = prev["target"]
        changed = (prev != merged)
        tools_list[match_idx] = merged
        eff_cid = str(merged.get("call_id") or "").strip()
        if tool_idx_by_id is not None and eff_cid:
            tool_idx_by_id[eff_cid] = match_idx
        if seg_tools_list is not None:
            seg_hit = None
            if eff_cid:
                for si, sx in enumerate(seg_tools_list):
                    if str(sx.get("call_id") or "").strip() == eff_cid:
                        seg_hit = si
                        break
            if seg_hit is None:
                for si in range(len(seg_tools_list) - 1, -1, -1):
                    sx = seg_tools_list[si]
                    if sx.get("state") == "ACTIVE" and str(sx.get("name") or "").strip().lower() == tname_low:
                        seg_hit = si
                        break
            if seg_hit is not None:
                seg_tools_list[seg_hit] = dict(merged)
            elif changed:
                seg_tools_list.append(dict(merged))
        return match_idx, changed

    if tools_list and tools_list[-1] == new_item:
        return len(tools_list) - 1, False

    idx_new = len(tools_list)
    if not cid_k and fallback_prefix:
        cid_k = f"{fallback_prefix}_{idx_new}"
        new_item["call_id"] = cid_k
    tools_list.append(new_item)
    if tool_idx_by_id is not None and cid_k:
        tool_idx_by_id[cid_k] = idx_new
    if seg_tools_list is not None:
        seg_tools_list.append(dict(new_item))
    return idx_new, True


def _summarize_tool(tc: dict[str, Any]) -> dict[str, Any]:
    return _enrich_tool_item(
        str(tc.get("name") or ""),
        tc.get("args"),
        call_id=str(tc.get("call_id") or tc.get("id") or ""),
        has_later_turn=True,
    )


_CONV_META_CACHE_LOCK = threading.Lock()
_CONV_META_CACHE_MAX = 12000
# (source, cid) -> (mtime_ns, size, pbtxt_sig, meta_dict_or_None)
_CONV_META_CACHE: collections.OrderedDict[
    tuple[str, str],
    tuple[int, int, tuple[str, int, int], dict[str, Any] | None],
] = collections.OrderedDict()


def _put_conv_meta_cache(
    cache_key: tuple[str, str],
    entry: tuple[int, int, tuple[str, int, int], dict[str, Any] | None],
) -> None:
    with _CONV_META_CACHE_LOCK:
        _CONV_META_CACHE[cache_key] = entry
        _CONV_META_CACHE.move_to_end(cache_key)
        while len(_CONV_META_CACHE) > _CONV_META_CACHE_MAX:
            _CONV_META_CACHE.popitem(last=False)


def _extract_conv_meta(cid: str, tf: pathlib.Path, source: str, mtime: float, mtime_ns: int, size: int, is_active: bool) -> dict[str, Any] | None:
    cache_key = (source, cid)
    pbtxt_sig, pbtxt_title = _get_pbtxt_sig_and_title(cid)
    with _CONV_META_CACHE_LOCK:
        cached = _CONV_META_CACHE.get(cache_key)
        if cached is not None and cached[0] == mtime_ns and cached[1] == size and cached[2] == pbtxt_sig:
            _CONV_META_CACHE.move_to_end(cache_key)
            if cached[3] is not None:
                return dict(cached[3])
            if not is_active:
                return None

    step_count = 0
    has_explicit_user = False
    first_u = ""
    planner_tail: collections.deque[str] = collections.deque(maxlen=32)
    last_content_planner_ln = ""
    last_model_planner_ln = ""
    non_ephemeral_tail: collections.deque[str] = collections.deque(maxlen=16)
    raw_tail: collections.deque[str] = collections.deque(maxlen=16)

    fast_done = False
    if size > 262144:
        try:
            with tf.open("rb") as bfh:
                head_raw = bfh.read(65536)
                nl_end = head_raw.rfind(b"\n")
                head_slice = head_raw[:nl_end] if nl_end > 0 else head_raw
                for ln in head_slice.decode("utf-8", errors="replace").splitlines():
                    s = ln.strip()
                    if not s or not s.startswith("{"):
                        continue
                    if '"USER_EXPLICIT"' in s and '"USER_INPUT"' in s:
                        try:
                            o_u = json.loads(s)
                            if isinstance(o_u, dict) and o_u.get("type") == "USER_INPUT" and o_u.get("source") == "USER_EXPLICIT":
                                has_explicit_user = True
                                first_u = _clean_user_text(str(o_u.get("content") or ""))
                                break
                        except Exception:
                            pass

                if has_explicit_user:
                    bfh.seek(max(0, size - 196608))
                    tail_raw = bfh.read()
                    nl_start = tail_raw.find(b"\n")
                    if nl_start >= 0:
                        tail_raw = tail_raw[nl_start + 1 :]
                    for ln in tail_raw.decode("utf-8", errors="replace").splitlines():
                        s = ln.strip()
                        if not s or not s.startswith("{"):
                            continue
                        if '"PLANNER_RESPONSE"' in s:
                            planner_tail.append(s)
                            if '"model"' in s:
                                last_model_planner_ln = s
                            if '"content"' in s and '"content":""' not in s and '"content": ""' not in s:
                                last_content_planner_ln = s
                        if '"EPHEMERAL_MESSAGE"' not in s and '"CHECKPOINT"' not in s:
                            non_ephemeral_tail.append(s)
                        raw_tail.append(s)

                    if last_content_planner_ln and non_ephemeral_tail:
                        bfh.seek(0)
                        nl_cnt = 0
                        last_b = b""
                        while True:
                            chunk = bfh.read(262144)
                            if not chunk:
                                break
                            nl_cnt += chunk.count(b"\n")
                            last_b = chunk[-1:]
                        step_count = nl_cnt + (0 if last_b == b"\n" else 1)
                        fast_done = step_count > 0
        except OSError:
            return None

    if not fast_done:
        step_count = 0
        has_explicit_user = False
        first_u = ""
        planner_tail.clear()
        last_content_planner_ln = ""
        last_model_planner_ln = ""
        non_ephemeral_tail.clear()
        raw_tail.clear()
        try:
            with tf.open("r", encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    s = ln.strip()
                    if not s or not s.startswith("{"):
                        continue
                    step_count += 1
                    if not has_explicit_user and '"USER_EXPLICIT"' in s and '"USER_INPUT"' in s:
                        try:
                            o_u = json.loads(s)
                            if isinstance(o_u, dict) and o_u.get("type") == "USER_INPUT" and o_u.get("source") == "USER_EXPLICIT":
                                has_explicit_user = True
                                first_u = _clean_user_text(str(o_u.get("content") or ""))
                        except Exception:
                            pass
                    if '"PLANNER_RESPONSE"' in s:
                        planner_tail.append(s)
                        if '"model"' in s:
                            last_model_planner_ln = s
                        if '"content"' in s and '"content":""' not in s and '"content": ""' not in s:
                            last_content_planner_ln = s
                    if '"EPHEMERAL_MESSAGE"' not in s and '"CHECKPOINT"' not in s:
                        non_ephemeral_tail.append(s)
                    raw_tail.append(s)
        except OSError:
            return None

    if step_count == 0:
        if not is_active:
            _put_conv_meta_cache(cache_key, (mtime_ns, size, pbtxt_sig, None))
        return None

    if not is_active and not has_explicit_user:
        _put_conv_meta_cache(cache_key, (mtime_ns, size, pbtxt_sig, None))
        return None

    model_id = ""
    last_preview = ""
    seen_cand_ids: set[int] = set()
    for cand_s in (*reversed(planner_tail), last_content_planner_ln, last_model_planner_ln):
        if not cand_s:
            continue
        cid_obj = id(cand_s)
        if cid_obj in seen_cand_ids:
            continue
        seen_cand_ids.add(cid_obj)
        try:
            o_p = json.loads(cand_s)
        except Exception:
            continue
        if not isinstance(o_p, dict) or str(o_p.get("type") or "") != "PLANNER_RESPONSE":
            continue
        if not model_id and o_p.get("model"):
            model_id = str(o_p["model"])
        if not last_preview:
            c_txt = _clean_assistant_text(str(o_p.get("content") or ""))
            if c_txt:
                last_preview = re.sub(r"\s+", " ", c_txt)[:90]
        if model_id and last_preview:
            break

    tail_step = None
    any_valid_json = bool(has_explicit_user or model_id or last_preview)
    for cand_s in (*reversed(non_ephemeral_tail), *reversed(raw_tail)):
        try:
            o_t = json.loads(cand_s)
        except Exception:
            continue
        if isinstance(o_t, dict):
            any_valid_json = True
            if str(o_t.get("type") or "") not in ("EPHEMERAL_MESSAGE", "CHECKPOINT"):
                tail_step = o_t
                break

    if not any_valid_json:
        if not is_active:
            _put_conv_meta_cache(cache_key, (mtime_ns, size, pbtxt_sig, None))
        return None

    title = pbtxt_title
    if not title:
        parent_desk = get_desktop_parent_for_cli(cid) if source == "mobile" else ""
        if parent_desk:
            title = _read_pbtxt_title(parent_desk)
        if not title:
            for ln in first_u.splitlines():
                ln_c = ln.strip()
                if ln_c and not ln_c.startswith(("【", "<", "[用户]", "[助手]")):
                    title = ln_c[:42]
                    break
        title = title or first_u[:42] or f"对话 {cid[:8]}"

    tail_looks_running = False
    tail_looks_waiting = False
    if tail_step is not None:
        tt = str(tail_step.get("type") or "")
        st_u = str(tail_step.get("status") or "").upper()
        tcs_tail = tail_step.get("tool_calls") or []
        if tt == "PLANNER_RESPONSE" and st_u == "DONE" and tcs_tail and all(
            isinstance(tc, dict) and str(tc.get("name") or "") == "ask_question" for tc in tcs_tail
        ):
            tail_looks_waiting = True
        elif tt != "PLANNER_RESPONSE" or st_u != "DONE" or bool(tcs_tail):
            tail_looks_running = True

    meta: dict[str, Any] = {
        "id": cid,
        "shortId": cid[:8],
        "title": title,
        "source": source,
        "model": model_id or "gemini-4-neon-medium",
        "preview": last_preview or first_u[:80],
        "updatedAt": mtime,
        "stepCount": step_count,
        "_tailRunning": tail_looks_running,
        "_tailWaiting": tail_looks_waiting,
    }
    _put_conv_meta_cache(cache_key, (mtime_ns, size, pbtxt_sig, dict(meta)))
    return meta


def _load_single_conv_meta(
    cid: str,
    root: pathlib.Path,
    source: str,
    active_ids: set[str],
    now_ts: float,
) -> dict[str, Any] | None:
    if not cid or not _is_valid_cid(cid):
        return None
    tf = root / cid / ".system_generated" / "logs" / "transcript.jsonl"
    try:
        st = tf.stat()
        if st.st_size <= 0:
            return None
        meta = _extract_conv_meta(cid, tf, source, st.st_mtime, st.st_mtime_ns, st.st_size, cid in active_ids)
        if meta is None:
            return None
        tr = bool(meta.pop("_tailRunning", False))
        tw = bool(meta.pop("_tailWaiting", False))
        meta["status"] = "running" if (cid in active_ids or (tr and now_ts - st.st_mtime < 180.0)) else "idle"
        if tw and meta["status"] != "running":
            meta["waitingInteraction"] = True
        return meta
    except OSError:
        return None


def _scan_source_conversations(
    root: pathlib.Path,
    source: str,
    limit: int,
    active_ids: set[str],
    exclude_ids: set[str],
    *,
    scan_cap: int | None = None,
    collect_limit: int | None = None,
    return_truncated: bool = False,
) -> Any:
    if not root.is_dir() or limit <= 0:
        return ([], False) if return_truncated else []
    raw_entries: list[tuple[float, int, int, str, str]] = []
    try:
        with os.scandir(root) as it:
            for entry in it:
                if not entry.is_dir(follow_symlinks=False) or len(entry.name) < 16 or entry.name in exclude_ids:
                    continue
                tf_str = os.path.join(entry.path, ".system_generated", "logs", "transcript.jsonl")
                try:
                    st = os.stat(tf_str)
                    if st.st_size > 0:
                        raw_entries.append((st.st_mtime, st.st_mtime_ns, st.st_size, entry.name, tf_str))
                except OSError:
                    continue
    except Exception:
        return ([], False) if return_truncated else []

    raw_entries.sort(key=lambda x: x[0], reverse=True)
    eff_scan_cap = int(scan_cap) if (scan_cap is not None and scan_cap > 0) else max(1200, limit * 8)
    eff_collect_limit = limit if collect_limit is None else int(collect_limit)
    scan_slice = raw_entries[:eff_scan_cap]
    truncated = len(raw_entries) > eff_scan_cap

    bucket: list[dict[str, Any]] = []
    now_ts = time.time()
    for idx_e, (mtime, mtime_ns, size, cid, tf_str) in enumerate(scan_slice):
        if eff_collect_limit > 0 and len(bucket) >= eff_collect_limit:
            if idx_e < len(raw_entries):
                truncated = True
            break
        is_act = cid in active_ids
        meta = _extract_conv_meta(cid, pathlib.Path(tf_str), source, mtime, mtime_ns, size, is_act)
        if meta is None:
            continue
        tail_running = bool(meta.pop("_tailRunning", False))
        tail_waiting = bool(meta.pop("_tailWaiting", False))
        is_running = is_act or (tail_running and (now_ts - mtime < 180.0))
        meta["status"] = "running" if is_running else "idle"
        if tail_waiting and not is_running:
            meta["waitingInteraction"] = True
        bucket.append(meta)
    if return_truncated:
        return bucket, truncated
    return bucket


def list_all_conversations(
    limit: int = 500,
    source_filter: str = "all",
    include_external_cli: bool = False,
    q: str = "",
    *,
    return_meta: bool = False,
) -> Any:
    limit = max(1, int(limit or 500))
    q_low = str(q or "").strip().lower()
    if source_filter not in ("all", "mobile", "desktop", "external"):
        source_filter = "all"
    if source_filter == "external" and not include_external_cli:
        return {"conversations": [], "total": 0, "has_more": False, "limit": limit} if return_meta else []

    active_ids: set[str] = set()
    with _ACTIVE_RUNS_LOCK:
        for k, v in _ACTIVE_RUNS.items():
            if v.get("running"):
                active_ids.add(k)

    cfg = load_or_create_config()
    aliases = cfg.get("desktop_to_cli_alias") or {}
    aliased_cli_set = {str(v).strip() for v in aliases.values() if str(v).strip()}
    pinned_set = {str(x).strip() for x in (cfg.get("pinned_cids") or []) if str(x).strip()}
    archived_set = {str(x).strip() for x in (cfg.get("archived_cids") or []) if str(x).strip()}
    active_pinned_set = pinned_set - archived_set
    mobile_own = get_mobile_own_cids()
    qq_dm_cids = get_qq_dm_cids()
    all_mobile_cids = mobile_own | qq_dm_cids

    scan_cap = 6000 if (q_low or limit > 300) else max(1200, limit * 8)

    seen: set[str] = set()
    now_ts = time.time()
    desk_trunc = False
    ds_trunc = False
    ext_trunc = False

    # 1. Scan Desktop Antigravity conversations (100% aligned with PC IDE left sidebar)
    desktop_items: list[dict[str, Any]] = []
    if source_filter != "external":
        desktop_items, desk_trunc = _scan_source_conversations(
            DESKTOP_BRAIN,
            "desktop",
            limit,
            active_ids,
            seen,
            scan_cap=scan_cap,
            collect_limit=0,
            return_truncated=True,
        )
        seen.update(it["id"] for it in desktop_items)

        # Ensure Desktop conversations with linked mobile continuations are included even if Desktop mtime is older
        for d_cid_raw, aliased_raw in aliases.items():
            d_cid = str(d_cid_raw or "").strip()
            if not d_cid or d_cid in seen or not str(aliased_raw or "").strip() or not _is_valid_cid(d_cid):
                continue
            d_meta = _load_single_conv_meta(d_cid, DESKTOP_BRAIN, "desktop", active_ids, now_ts)
            if d_meta is not None:
                desktop_items.append(d_meta)
                seen.add(d_cid)

        # Force-include pinned Desktop conversations even if older than scan_cap
        for p_cid in active_pinned_set:
            if not p_cid or p_cid in seen or not _is_valid_cid(p_cid):
                continue
            p_meta = _load_single_conv_meta(p_cid, DESKTOP_BRAIN, "desktop", active_ids, now_ts)
            if p_meta is not None:
                desktop_items.append(p_meta)
                seen.add(p_cid)

        # Reflect any linked mobile continuation activity onto its unified Desktop row (no duplicate rows)
        for d_item in desktop_items:
            aliased_cli = str(aliases.get(d_item["id"]) or "").strip()
            if not aliased_cli:
                d_item["hasMobile"] = False
                continue
            d_item["hasMobile"] = True
            c_item = _load_single_conv_meta(aliased_cli, CLI_BRAIN, "mobile", active_ids, now_ts)
            if c_item:
                d_item["stepCount"] = int(d_item.get("stepCount") or 0) + int(c_item.get("stepCount") or 0)
                if float(c_item.get("updatedAt") or 0) > float(d_item.get("updatedAt") or 0):
                    d_item["updatedAt"] = c_item["updatedAt"]
                    if c_item.get("preview"):
                        d_item["preview"] = c_item["preview"]
                    if c_item.get("model"):
                        d_item["model"] = c_item["model"]
                    if c_item.get("waitingInteraction"):
                        d_item["waitingInteraction"] = True
                    elif d_item.get("waitingInteraction"):
                        d_item.pop("waitingInteraction", None)
                if c_item.get("status") == "running" or aliased_cli in active_ids or d_item["id"] in active_ids:
                    d_item["status"] = "running"

    # 2. Include standalone chats created by Antigravity Mobile / Workbench AND optional QQ Bot private chats (DM only, never group chats)
    own_mobile_items: list[dict[str, Any]] = []
    if source_filter in ("all", "mobile"):
        for m_cid in all_mobile_cids:
            if not m_cid or m_cid in seen or m_cid in aliased_cli_set or not _is_valid_cid(m_cid):
                continue
            meta = _load_single_conv_meta(m_cid, CLI_BRAIN, "mobile", active_ids, now_ts)
            if meta is None:
                continue
            if m_cid in qq_dm_cids and m_cid not in mobile_own:
                meta["subSource"] = "qq_dm"
            own_mobile_items.append(meta)
            seen.add(m_cid)

        # Also include standalone & mixed DeepSeek conversations stored under DEEPSEEK_BRAIN
        if DEEPSEEK_BRAIN.is_dir():
            item_by_id = {it["id"]: it for it in desktop_items}
            for it in own_mobile_items:
                item_by_id[it["id"]] = it
            ds_scanned, ds_trunc = _scan_source_conversations(
                DEEPSEEK_BRAIN,
                "mobile",
                limit,
                active_ids,
                set(),
                scan_cap=scan_cap,
                collect_limit=0,
                return_truncated=True,
            )
            ds_seen_ids = {str(x.get("id") or "") for x in ds_scanned}
            for p_cid in active_pinned_set:
                if p_cid and p_cid not in ds_seen_ids and _is_valid_cid(p_cid):
                    p_ds = _load_single_conv_meta(p_cid, DEEPSEEK_BRAIN, "mobile", active_ids, now_ts)
                    if p_ds is not None:
                        ds_scanned.append(p_ds)
                        ds_seen_ids.add(p_cid)
            for ds_it in ds_scanned:
                ds_cid = str(ds_it.get("id") or "")
                if not ds_cid:
                    continue
                if ds_cid in item_by_id:
                    existing = item_by_id[ds_cid]
                    existing["hasMobile"] = True
                    existing["stepCount"] = int(existing.get("stepCount") or 0) + int(ds_it.get("stepCount") or 0)
                    if float(ds_it.get("updatedAt") or 0) > float(existing.get("updatedAt") or 0):
                        existing["updatedAt"] = ds_it["updatedAt"]
                        if ds_it.get("preview"):
                            existing["preview"] = ds_it["preview"]
                        if ds_it.get("model"):
                            existing["model"] = ds_it["model"]
                    if ds_it.get("status") == "running" or ds_cid in active_ids:
                        existing["status"] = "running"
                elif ds_cid not in seen and ds_cid not in aliased_cli_set:
                    ds_it["provider"] = "deepseek"
                    own_mobile_items.append(ds_it)
                    seen.add(ds_cid)

    # 3. Optional External CLI / QQ Bot group standalone sessions (ONLY when explicitly enabled)
    external_items: list[dict[str, Any]] = []
    if include_external_cli and source_filter in ("all", "external"):
        exclude_ext = seen | all_mobile_cids | aliased_cli_set | {str(k).strip() for k in aliases.keys() if str(k).strip()}
        external_items, ext_trunc = _scan_source_conversations(
            CLI_BRAIN,
            "external",
            limit,
            active_ids,
            exclude_ext,
            scan_cap=scan_cap,
            collect_limit=0,
            return_truncated=True,
        )
        ext_ids = {str(it.get("id") or "") for it in external_items}
        for p_cid in active_pinned_set:
            if not p_cid or p_cid in exclude_ext or p_cid in ext_ids or not _is_valid_cid(p_cid):
                continue
            p_ext = _load_single_conv_meta(p_cid, CLI_BRAIN, "external", active_ids, now_ts)
            if p_ext is not None:
                external_items.append(p_ext)
                ext_ids.add(p_cid)

    if source_filter == "desktop":
        result = list(desktop_items)
        scan_truncated = desk_trunc
    elif source_filter == "mobile":
        result = [d for d in desktop_items if d.get("hasMobile")] + own_mobile_items
        scan_truncated = desk_trunc or ds_trunc
    elif source_filter == "external":
        result = list(external_items)
        scan_truncated = ext_trunc
    else:
        result = desktop_items + own_mobile_items + (external_items if include_external_cli else [])
        scan_truncated = desk_trunc or ds_trunc or (ext_trunc if include_external_cli else False)

    result.sort(key=lambda x: float(x.get("updatedAt") or 0), reverse=True)

    if source_filter in ("all", "mobile"):
        existing_ids = {r["id"] for r in result}
        seen_runs: set[int] = set()
        with _ACTIVE_RUNS_LOCK:
            for cid, run in _ACTIVE_RUNS.items():
                if not run.get("running") or id(run) in seen_runs:
                    continue
                seen_runs.add(id(run))
                run_cid = str(run.get("cid") or "")
                disp_cid = str(run.get("display_cid") or run_cid or cid)
                if disp_cid in existing_ids or run_cid in existing_ids or cid in existing_ids or run_cid in aliased_cli_set:
                    continue
                existing_ids.add(disp_cid)
                result.insert(0, {
                    "id": disp_cid,
                    "shortId": disp_cid[:8],
                    "title": str(run.get("prompt") or "新对话")[:42],
                    "source": "mobile",
                    "status": "running",
                    "model": str(run.get("model") or "gemini-4-neon-medium"),
                    "preview": "正在思考与执行...",
                    "updatedAt": float(run.get("started_at") or time.time()),
                    "stepCount": 1,
                })

    waiting_cids = _get_waiting_interaction_cids()
    for r in result:
        rcid = str(r.get("id") or "")
        ralias = str(aliases.get(rcid) or "")
        if waiting_cids and (rcid in waiting_cids or (ralias and ralias in waiting_cids)):
            r["waitingInteraction"] = True
        is_arch = rcid in archived_set or (bool(ralias) and ralias in archived_set)
        is_pin = (not is_arch) and (rcid in pinned_set or (bool(ralias) and ralias in pinned_set))
        r["pinned"] = bool(is_pin)
        r["archived"] = bool(is_arch)

    result.sort(
        key=lambda x: (
            0 if x.get("pinned") else (2 if x.get("archived") else 1),
            -float(x.get("updatedAt") or 0),
        )
    )

    if q_low:
        result = [
            r for r in result
            if (
                q_low in str(r.get("title") or "").lower()
                or q_low in str(r.get("preview") or "").lower()
                or q_low in str(r.get("id") or "").lower()
            )
        ]

    total = len(result)
    pinned_count = sum(1 for r in result if r.get("pinned"))
    effective_limit = max(limit, pinned_count + min(50, max(1, limit // 2))) if pinned_count > 0 else limit
    sliced = result[:effective_limit]
    has_more = (total > len(sliced)) or scan_truncated
    if return_meta:
        return {
            "conversations": sliced,
            "total": total,
            "has_more": has_more,
            "limit": limit,
        }
    return sliced


_DELIVERABLE_TOOL_NAMES = frozenset({
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "create_file",
    "save_file",
    "offload_task_to_app",
    "offload_batch_subtasks",
})
_FULL_STEP_HYDRATE_TOOLS = frozenset({"ask_question"}) | _DELIVERABLE_TOOL_NAMES
_DELIVERABLE_TOOL_PATH_KEYS = ("Path", "TargetFile", "path", "file_path", "target_file_path")
_FILE_LINK_RE = re.compile(r"file:///([^)\s\"'<>#]+)")


def _extract_file_uri_cands(text: str) -> list[str]:
    out: list[str] = []
    if not text or "file:///" not in text:
        return out
    for mf in _FILE_LINK_RE.finditer(text):
        raw_u = mf.group(1).rstrip(",;:]")
        u_dec = urllib.parse.unquote(raw_u).split("#")[0].strip()
        if re.match(r"^/[A-Za-z]:/", u_dec):
            u_dec = u_dec[1:]
        elif os.name != "nt" and u_dec and not u_dec.startswith("/") and not re.match(r"^[A-Za-z]:/", u_dec):
            u_dec = "/" + u_dec
        if u_dec:
            out.append(u_dec)
    return out


def _is_excluded_deliverable_path(p: pathlib.Path, raw_hint: str = "") -> bool:
    if raw_hint and (".system_generated" in raw_hint or ".user_uploaded" in raw_hint):
        return True
    parts = p.parts
    if ".system_generated" in parts or ".user_uploaded" in parts:
        return True
    name_low = p.name.lower()
    if not name_low:
        return True
    if name_low.endswith(".metadata.json"):
        return True
    if ".resolved" in name_low:
        return True
    if name_low.startswith("transcript") and name_low.endswith(".jsonl"):
        return True
    return False


def _resolve_deliverable_paths(
    cands: list[str],
    allowed_roots: tuple[pathlib.Path, ...],
    limit: int = 12,
) -> list[dict[str, Any]]:
    if not cands:
        return []
    cache_key = (tuple(cands), allowed_roots, int(limit))
    now_mono = time.monotonic()
    with _DELIV_CACHE_LOCK:
        dc_entry = _DELIV_CACHE.get(cache_key)
        if dc_entry is not None and (now_mono - dc_entry[0]) < _DELIV_CACHE_TTL_SEC:
            _DELIV_CACHE.move_to_end(cache_key)
            return [dict(x) for x in dc_entry[1]]

    resolved: list[dict[str, Any]] = []
    seen_p: set[str] = set()
    for cand in reversed(cands):
        try:
            s_cand = str(cand or "").strip()
            if not s_cand or ".system_generated" in s_cand or ".user_uploaded" in s_cand:
                continue
            if _has_unsafe_raw_path(s_cand, allow_absolute=True):
                continue
            p = pathlib.Path(s_cand).resolve()
            if _is_excluded_deliverable_path(p, s_cand):
                continue
            ps = p.as_posix()
            pkey = ps.lower() if os.name == "nt" else ps
            if pkey in seen_p:
                continue
            if not _is_within_allowed_roots(p, allowed_roots) or _is_sensitive_path(p):
                continue
            if not p.is_file():
                continue
            st_d = p.stat()
            seen_p.add(pkey)
            ext = p.suffix.lower()
            resolved.append({
                "name": p.name,
                "path": ps,
                "size": int(st_d.st_size),
                "ext": ext,
                "is_image": ext in _IMAGE_EXTS,
            })
            if limit > 0 and len(resolved) >= limit:
                break
        except Exception:
            continue

    with _DELIV_CACHE_LOCK:
        _DELIV_CACHE[cache_key] = (now_mono, [dict(x) for x in resolved])
        _DELIV_CACHE.move_to_end(cache_key)
        while len(_DELIV_CACHE) > _DELIV_CACHE_MAX:
            _DELIV_CACHE.popitem(last=False)
    return resolved


def _parse_single_transcript_cached(
    cid: str,
    tf: pathlib.Path | None,
    source: str,
    *,
    raise_on_read_error: bool = False,
) -> dict[str, Any]:
    """LRU cache (mtime_ns + size + full_sig + pbtxt_sig) for single-transcript message/deliverable parsing."""
    pbtxt_sig, pbtxt_title = _get_pbtxt_sig_and_title(cid, direct_stat=True)
    if tf is None:
        return {
            "pbtxt_title": pbtxt_title,
            "first_user_title": "",
            "own_messages": [],
            "deliverable_cands": [],
            "last_model": "",
        }
    cache_key = (tf.as_posix(), source)
    try:
        st_tf = tf.stat()
    except FileNotFoundError:
        return {
            "pbtxt_title": pbtxt_title,
            "first_user_title": "",
            "own_messages": [],
            "deliverable_cands": [],
            "last_model": "",
        }
    except OSError as exc:
        with _TRANSCRIPT_DETAIL_CACHE_LOCK:
            stale = _TRANSCRIPT_DETAIL_CACHE.get(cache_key)
        if stale is not None:
            return stale[1]
        if raise_on_read_error:
            raise _TransientTranscriptReadError(str(exc)) from exc
        return {
            "pbtxt_title": pbtxt_title,
            "first_user_title": "",
            "own_messages": [],
            "deliverable_cands": [],
            "last_model": "",
        }

    tfull = tf.with_name("transcript_full.jsonl")
    try:
        st_full = tfull.stat()
        full_sig = (st_full.st_mtime_ns, st_full.st_size)
    except OSError:
        full_sig = (0, 0)

    sig = (st_tf.st_mtime_ns, st_tf.st_size, full_sig[0], full_sig[1], pbtxt_sig)
    stale_entry: dict[str, Any] | None = None
    with _TRANSCRIPT_DETAIL_CACHE_LOCK:
        cached = _TRANSCRIPT_DETAIL_CACHE.get(cache_key)
        if cached is not None:
            if cached[0] == sig:
                _TRANSCRIPT_DETAIL_CACHE.move_to_end(cache_key)
                return cached[1]
            stale_entry = cached[1]

    steps, read_ok = _parse_jsonl_checked(tf)
    if (not read_ok) and st_tf.st_size > 0:
        if stale_entry is not None:
            return stale_entry
        if raise_on_read_error:
            raise _TransientTranscriptReadError(f"transient read failure for {tf.name}")
        return {
            "pbtxt_title": pbtxt_title,
            "first_user_title": "",
            "own_messages": [],
            "deliverable_cands": [],
            "last_model": "",
        }
    if st_tf.st_size > 0 and not steps and stale_entry is not None:
        return stale_entry
    if steps:
        needed: set[int] = set()
        needed_pairs: set[tuple[int, str]] = set()
        for s in steps:
            tfs = s.get("truncated_fields") or []
            si = s.get("step_index")
            st_t = str(s.get("type") or "")
            if isinstance(si, int) and tfs:
                if (
                    (st_t in ("PLANNER_RESPONSE", "USER_INPUT") and any(f in tfs for f in ("content", "thinking", "tool_calls")))
                    or (st_t == "GENERIC" and "content" in tfs)
                ):
                    needed.add(si)
                    needed_pairs.add((si, str(s.get("created_at") or "").strip()))
        if needed:
            full_map = _load_full_steps(tf, needed, needed_pairs)
            if full_map:
                hydrated_steps: list[dict[str, Any]] = []
                for s in steps:
                    si = s.get("step_index")
                    if isinstance(si, int) and (s.get("truncated_fields") or []):
                        pair = (si, str(s.get("created_at") or "").strip())
                        hydrated_steps.append(full_map.get(pair) or full_map.get(si) or s)
                    else:
                        hydrated_steps.append(s)
                steps = hydrated_steps

    preview_roots = _get_preview_allowed_roots()
    own_src = "desktop" if source == "desktop" else ("deepseek" if source == "deepseek" else "cli")
    own_messages: list[dict[str, Any]] = []
    deliverable_cands: list[str] = []
    last_model = ""
    first_user_title = ""
    pending_tools: list[dict[str, Any]] = []
    pending_deliverable_cands: list[str] = []
    pending_thinking_steps: list[dict[str, Any]] = []
    last_step_time = ""
    pending_tool_time = ""
    pending_start_time = ""
    pending_usage: dict[str, Any] = {
        "in": 0, "ca": 0, "out": 0, "steps": 0,
        "usd": 0.0, "cny": 0.0, "q5": 0.0, "qw": 0.0,
        "has_ds": False, "has_agy": False,
    }

    def _reset_pending_usage() -> None:
        pending_usage["in"] = 0
        pending_usage["ca"] = 0
        pending_usage["out"] = 0
        pending_usage["steps"] = 0
        pending_usage["usd"] = 0.0
        pending_usage["cny"] = 0.0
        pending_usage["q5"] = 0.0
        pending_usage["qw"] = 0.0
        pending_usage["has_ds"] = False
        pending_usage["has_agy"] = False

    def _finalize_pending_meta(end_time_hint: str) -> dict[str, Any]:
        joined_th = "\n\n".join(str(st.get("text") or "") for st in pending_thinking_steps if st.get("text"))
        th_text, th_trunc = _cap_thinking_from_start(joined_th, _THINKING_TURN_MAX_CHARS)
        if not th_trunc and any(bool(st.get("truncated")) for st in pending_thinking_steps):
            th_trunc = True
        th_steps_out = [dict(st) for st in pending_thinking_steps]
        th_dur_vals = [int(st["duration_ms"]) for st in th_steps_out if isinstance(st.get("duration_ms"), int)]
        th_dur_total = sum(th_dur_vals) if th_dur_vals else None

        started_at_val = pending_start_time or end_time_hint
        if not started_at_val and pending_tools:
            started_at_val = str(pending_tools[0].get("started_at") or "")
        end_cands = [c for c in [end_time_hint] + [str(t.get("completed_at") or "") for t in pending_tools] if c]
        completed_at_val = end_time_hint
        best_end_ts = _parse_iso_ts(end_time_hint)
        for cand_iso in end_cands:
            cts = _parse_iso_ts(cand_iso)
            if cts >= best_end_ts and cts > 0.0:
                best_end_ts = cts
                completed_at_val = cand_iso
        dur_ms = _calc_duration_ms(started_at_val, completed_at_val)

        u_in = int(pending_usage["in"])
        u_ca = int(pending_usage["ca"])
        u_out = int(pending_usage["out"])
        u_tot = u_in + u_ca + u_out
        usage_out: dict[str, Any] | None = None
        if u_tot > 0:
            p_tot = u_in + u_ca
            is_ds_only = bool(pending_usage["has_ds"] and not pending_usage["has_agy"])
            rates_info = _get_stv_quota_rates()
            usage_out = {
                "total_tokens": u_tot,
                "input_tokens": u_in,
                "cache_read_tokens": u_ca,
                "output_tokens": u_out,
                "cache_hit_pct": round((u_ca * 100.0 / p_tot), 1) if p_tot > 0 else 0.0,
                "steps": max(1, int(pending_usage["steps"])),
                "quota_5h_pct": round(float(pending_usage["q5"]), 3),
                "quota_week_pct": round(float(pending_usage["qw"]), 3),
                "cost_usd": round(float(pending_usage["usd"]), 4),
                "cost_cny": round(float(pending_usage["cny"]), 4 if is_ds_only else 2),
                "is_deepseek": is_ds_only,
                "tier": "DeepSeek" if is_ds_only else str(rates_info.get("tier_short") or "Ultra"),
                "subagent_tokens": 0,
                "subagent_steps": 0,
            }
        return {
            "thinking": th_text,
            "thinking_truncated": th_trunc,
            "thinking_steps": th_steps_out,
            "started_at": started_at_val,
            "completed_at": completed_at_val,
            "duration_ms": dur_ms,
            "thinking_duration_ms": th_dur_total,
            "usage": usage_out,
        }

    n_steps = len(steps)
    for s_idx, s in enumerate(steps):
        step_time = str(s.get("created_at") or "").strip()
        if step_time:
            last_step_time = step_time
        st_t = str(s.get("type") or "")
        if st_t in ("EPHEMERAL_MESSAGE", "CHECKPOINT"):
            continue
        if st_t == "USER_INPUT" and s.get("source") == "USER_EXPLICIT":
            msg_time = step_time or last_step_time
            if pending_tools or pending_deliverable_cands or pending_thinking_steps:
                end_t = pending_tool_time or last_step_time or msg_time
                pmeta = _finalize_pending_meta(end_t)
                flush_msg: dict[str, Any] = {
                    "role": "assistant",
                    "text": "",
                    "tools": list(pending_tools),
                    "thinking": pmeta["thinking"],
                    "thinking_truncated": pmeta["thinking_truncated"],
                    "thinking_steps": pmeta["thinking_steps"],
                    "started_at": pmeta["started_at"],
                    "completed_at": pmeta["completed_at"],
                    "duration_ms": pmeta["duration_ms"],
                    "thinking_duration_ms": pmeta["thinking_duration_ms"],
                    "model": last_model,
                    "time": end_t or msg_time,
                    "isFinal": False,
                    "_src": own_src,
                }
                if pending_deliverable_cands:
                    flush_msg["_deliv_cands"] = list(pending_deliverable_cands)
                if pmeta.get("usage"):
                    flush_msg["usage"] = pmeta["usage"]
                own_messages.append(flush_msg)
                pending_tools.clear()
                pending_deliverable_cands.clear()
                pending_thinking_steps.clear()
                pending_tool_time = ""
                pending_start_time = ""
                _reset_pending_usage()
            raw_u_content = str(s.get("content") or "")
            u_atts = _extract_user_attachments(raw_u_content, s.get("media"))
            u_txt = _clean_user_text(raw_u_content, strip_att_note=bool(u_atts))
            if not first_user_title and u_txt:
                for ln in u_txt.splitlines():
                    if ln.strip() and not ln.strip().startswith(("【", "<")):
                        first_user_title = ln.strip()[:48]
                        break
            u_msg: dict[str, Any] = {
                "role": "user",
                "text": u_txt,
                "time": msg_time,
                "_src": own_src,
            }
            if u_atts:
                u_msg["attachments"] = u_atts
            own_messages.append(u_msg)
        elif st_t == "PLANNER_RESPONSE":
            msg_time = step_time or last_step_time
            if not pending_start_time and msg_time:
                pending_start_time = msg_time
            if s.get("model"):
                last_model = str(s["model"])
            _s_in = max(0, _safe_int(s.get("input_tokens"), 0))
            _s_ca = max(0, _safe_int(s.get("cache_read_tokens"), 0))
            _s_out = max(0, _safe_int(s.get("output_tokens"), 0))
            if (_s_in + _s_ca + _s_out) > 0:
                _s_mod = str(s.get("model") or last_model or "unknown").strip()
                _s_ts = _parse_iso_ts(msg_time)
                _s_usd, _s_q5, _s_qw, _s_cny = _calc_aligned_step_metrics(_s_mod, _s_in, _s_ca, _s_out, ts=_s_ts)
                pending_usage["in"] += _s_in
                pending_usage["ca"] += _s_ca
                pending_usage["out"] += _s_out
                pending_usage["steps"] += 1
                pending_usage["usd"] += _s_usd
                pending_usage["cny"] += _s_cny
                pending_usage["q5"] += _s_q5
                pending_usage["qw"] += _s_qw
                if _is_deepseek_model(_s_mod):
                    pending_usage["has_ds"] = True
                elif _is_antigravity_usage_model(_s_mod):
                    pending_usage["has_agy"] = True
            tcs = s.get("tool_calls") or []

            # Inspect immediate tool results & next user turn so ask_question / permission / plan cards stay structured
            generic_steps: list[dict[str, Any]] = []
            next_user_step: dict[str, Any] | None = None
            next_step_time = ""
            has_later_turn = False
            collecting_generic = True
            for j in range(s_idx + 1, n_steps):
                sj = steps[j]
                sj_t = str(sj.get("type") or "")
                if sj_t in ("EPHEMERAL_MESSAGE", "CHECKPOINT"):
                    continue
                if not next_step_time and sj.get("created_at"):
                    next_step_time = str(sj.get("created_at") or "").strip()
                if collecting_generic and sj_t == "GENERIC":
                    generic_steps.append(sj)
                    continue
                if collecting_generic and sj_t == "SYSTEM_MESSAGE":
                    continue
                collecting_generic = False
                if sj_t in ("PLANNER_RESPONSE", "USER_INPUT", "ERROR_MESSAGE"):
                    has_later_turn = True
                    if sj_t == "USER_INPUT" and sj.get("source") == "USER_EXPLICIT" and next_user_step is None:
                        next_user_step = sj
                    break

            step_idx_val = s.get("step_index") if isinstance(s.get("step_index"), int) else s_idx
            step_call_ids: list[str] = []
            step_first_gen_start = ""
            step_interactions: list[dict[str, Any]] = []
            for tc_pos, tc in enumerate(tcs):
                if not isinstance(tc, dict) or not tc.get("name"):
                    continue
                g_match = generic_steps[tc_pos] if tc_pos < len(generic_steps) else None
                g_st = ""
                g_raw_content = ""
                g_step_time = ""
                if isinstance(g_match, dict):
                    g_st = str(g_match.get("status") or "").upper()
                    g_raw_content = str(g_match.get("content") or "")
                    g_step_time = str(g_match.get("created_at") or "").strip()
                tname = str(tc["name"])
                init_state = "ACTIVE" if (
                    g_st in ("RUNNING", "PENDING", "WAITING")
                    or (g_match is None and not has_later_turn and tname == "ask_question")
                ) else "DONE"
                call_id = str(tc.get("call_id") or tc.get("id") or f"hist_{step_idx_val}_{tc_pos}")
                step_call_ids.append(call_id)
                t_sum = _enrich_tool_item(
                    tname,
                    tc.get("args"),
                    call_id=call_id,
                    state=init_state,
                    raw_output=g_raw_content if isinstance(g_match, dict) else None,
                    step_status=g_st,
                    started_at=msg_time,
                    completed_at=g_step_time,
                    step_index=step_idx_val,
                    has_later_turn=has_later_turn,
                    preview_roots=preview_roots,
                )
                if not step_first_gen_start and t_sum.get("started_at"):
                    step_first_gen_start = str(t_sum["started_at"])
                if isinstance(t_sum.get("offload"), dict) and g_raw_content:
                    off_res = _parse_offload_tool_result_dict(g_raw_content)
                    wf_single = _unwrap_json_str(str(off_res.get("written_file") or "")).strip()
                    if wf_single:
                        deliverable_cands.append(wf_single)
                        pending_deliverable_cands.append(wf_single)
                    b_res = off_res.get("results") if isinstance(off_res.get("results"), list) else []
                    for bri in b_res[:20]:
                        if isinstance(bri, dict):
                            wfb = _unwrap_json_str(str(bri.get("written_file") or bri.get("target_file_path") or "")).strip()
                            if wfb:
                                deliverable_cands.append(wfb)
                                pending_deliverable_cands.append(wfb)
                pending_tools.append(t_sum)
                t_end_ref = str(t_sum.get("completed_at") or msg_time or "")
                if t_end_ref:
                    pending_tool_time = t_end_ref
                targs = _unwrap_tool_args(tc.get("args"))
                off_paths = _extract_offload_target_paths(tc)
                if off_paths:
                    for off_fp in off_paths:
                        off_clean = _unwrap_json_str(off_fp).strip()
                        if off_clean:
                            deliverable_cands.append(off_clean)
                            pending_deliverable_cands.append(off_clean)
                elif tname.lower() in _DELIVERABLE_TOOL_NAMES:
                    fp = ""
                    for pk in _DELIVERABLE_TOOL_PATH_KEYS:
                        val = targs.get(pk)
                        if val:
                            fp = str(val).strip()
                            if fp:
                                break
                    if fp:
                        deliverable_cands.append(fp)
                        pending_deliverable_cands.append(fp)

                if tname == "ask_question":
                    q_list = _parse_ask_question_args(targs)
                    if q_list:
                        g_q = g_match
                        if g_q is None or not (
                            re.search(r"(?:^|\n)A1\s*[:：]", str(g_q.get("content") or ""))
                            or str(g_q.get("status") or "").upper() in ("WAITING", "RUNNING", "PENDING", "CANCELED", "CANCELLED", "REJECTED")
                        ):
                            for gc in generic_steps:
                                gc_body = str(gc.get("content") or "")
                                gc_st = str(gc.get("status") or "").upper()
                                if re.search(r"(?:^|\n)A1\s*[:：]", gc_body) or gc_st in ("WAITING", "RUNNING", "PENDING", "CANCELED", "CANCELLED", "REJECTED"):
                                    g_q = gc
                                    break
                        answers = [""] * len(q_list)
                        sel_indices: list[list[int]] = [[] for _ in range(len(q_list))]
                        custom_answers = [""] * len(q_list)
                        answered_at = ""
                        ix_status = "pending" if not has_later_turn else "answered"

                        if isinstance(g_q, dict):
                            g_st = str(g_q.get("status") or "").upper()
                            g_body, comp_at = _strip_generic_timestamps(str(g_q.get("content") or ""))
                            answered_at = comp_at or str(g_q.get("created_at") or "").strip()
                            g_low = g_body.strip().lower()
                            if g_st in ("WAITING", "RUNNING", "PENDING"):
                                ix_status = "pending"
                            elif g_st in ("CANCELED", "CANCELLED", "REJECTED", "ERROR") or g_low.startswith(
                                ("user skip", "user cancel", "cancelled", "canceled", "dismissed", "skipped")
                            ):
                                ix_status = "cancelled"
                            else:
                                answers, sel_indices, custom_answers = _parse_ask_question_answers(g_body, q_list)
                                ix_status = "answered" if (any(answers) or has_later_turn) else "pending"
                        elif next_user_step is not None:
                            u_ans_raw = str(next_user_step.get("content") or "")
                            u_ans_atts = _extract_user_attachments(u_ans_raw, next_user_step.get("media"))
                            u_ans_clean = _clean_user_text(u_ans_raw, strip_att_note=bool(u_ans_atts))
                            answers, sel_indices, custom_answers = _parse_ask_question_answers(u_ans_clean, q_list)
                            ix_status = "answered"
                            answered_at = str(next_user_step.get("created_at") or "").strip()
                        elif has_later_turn:
                            ix_status = "answered"

                        step_interactions.append({
                            "id": f"hist_q_{s.get('step_index', s_idx)}_{tc_pos}",
                            "kind": "ask_question",
                            "source": own_src,
                            "live": False,
                            "status": ix_status,
                            "questions": q_list,
                            "answers": answers,
                            "selectedIndices": sel_indices,
                            "customAnswers": custom_answers,
                            "answeredAt": answered_at,
                        })
                elif tname in ("write_file", "edit_file", "write_to_file"):
                    pf_meta = _extract_plan_feedback_meta({"name": tname, "args": targs})
                    if pf_meta is not None:
                        pf_status = "pending" if not has_later_turn else "answered"
                        if isinstance(g_match, dict):
                            gst = str(g_match.get("status") or "").upper()
                            if gst in ("WAITING", "RUNNING", "PENDING"):
                                pf_status = "pending"
                            elif gst in ("CANCELED", "CANCELLED", "REJECTED"):
                                pf_status = "cancelled"
                        step_interactions.append({
                            "id": f"hist_p_{s.get('step_index', s_idx)}_{tc_pos}",
                            "kind": "plan_feedback",
                            "source": own_src,
                            "live": False,
                            "status": pf_status,
                            "summary": pf_meta["summary"],
                            "path": pf_meta["path"],
                        })

            th = str(s.get("thinking") or "").strip()
            if th:
                th_capped, th_step_trunc = _cap_thinking_from_start(th, _THINKING_STEP_MAX_CHARS)
                th_end = step_first_gen_start or next_step_time
                pending_thinking_steps.append({
                    "step_index": step_idx_val,
                    "text": th_capped,
                    "truncated": th_step_trunc,
                    "started_at": msg_time,
                    "completed_at": th_end,
                    "duration_ms": _calc_duration_ms(msg_time, th_end),
                    "tool_call_ids": list(step_call_ids),
                })

            a_txt = _clean_assistant_text(str(s.get("content") or ""))
            if a_txt or step_interactions:
                if a_txt:
                    for u_dec in _extract_file_uri_cands(a_txt):
                        deliverable_cands.append(u_dec)
                        pending_deliverable_cands.append(u_dec)
                pmeta = _finalize_pending_meta(msg_time)
                a_msg: dict[str, Any] = {
                    "role": "assistant",
                    "text": a_txt,
                    "tools": list(pending_tools),
                    "thinking": pmeta["thinking"],
                    "thinking_truncated": pmeta["thinking_truncated"],
                    "thinking_steps": pmeta["thinking_steps"],
                    "started_at": pmeta["started_at"],
                    "completed_at": pmeta["completed_at"],
                    "duration_ms": pmeta["duration_ms"],
                    "thinking_duration_ms": pmeta["thinking_duration_ms"],
                    "model": last_model,
                    "time": msg_time,
                    "isFinal": (not bool(tcs)) and (not step_interactions) and (not bool(s.get("interrupted"))),
                    "_src": own_src,
                }
                if pending_deliverable_cands:
                    a_msg["_deliv_cands"] = list(pending_deliverable_cands)
                if pmeta.get("usage"):
                    a_msg["usage"] = pmeta["usage"]
                if s.get("interrupted"):
                    a_msg["interrupted"] = True
                if step_interactions:
                    a_msg["interactions"] = step_interactions
                own_messages.append(a_msg)
                pending_tools.clear()
                pending_deliverable_cands.clear()
                pending_thinking_steps.clear()
                pending_tool_time = ""
                pending_start_time = ""
                _reset_pending_usage()

    if pending_tools or pending_deliverable_cands or pending_thinking_steps or (pending_usage["in"] + pending_usage["ca"] + pending_usage["out"] > 0):
        end_t = pending_tool_time or last_step_time
        pmeta = _finalize_pending_meta(end_t)
        eof_msg: dict[str, Any] = {
            "role": "assistant",
            "text": "",
            "tools": list(pending_tools),
            "thinking": pmeta["thinking"],
            "thinking_truncated": pmeta["thinking_truncated"],
            "thinking_steps": pmeta["thinking_steps"],
            "started_at": pmeta["started_at"],
            "completed_at": pmeta["completed_at"],
            "duration_ms": pmeta["duration_ms"],
            "thinking_duration_ms": pmeta["thinking_duration_ms"],
            "model": last_model,
            "time": end_t,
            "isFinal": False,
            "_src": own_src,
        }
        if pending_deliverable_cands:
            eof_msg["_deliv_cands"] = list(pending_deliverable_cands)
        if pmeta.get("usage"):
            eof_msg["usage"] = pmeta["usage"]
        own_messages.append(eof_msg)

    # Deduplicate candidate paths keeping last-occurrence order so reversed() returns newest first
    dedup_rev: list[str] = []
    seen_dc: set[str] = set()
    for c_fp in reversed(deliverable_cands):
        if c_fp not in seen_dc:
            seen_dc.add(c_fp)
            dedup_rev.append(c_fp)
    dedup_rev.reverse()

    parsed_entry: dict[str, Any] = {
        "pbtxt_title": pbtxt_title,
        "first_user_title": first_user_title,
        "own_messages": own_messages,
        "deliverable_cands": dedup_rev,
        "last_model": last_model,
    }
    # Never poison the cache with an empty parse of a non-empty file (e.g. concurrent write/truncate)
    if read_ok and (steps or st_tf.st_size == 0):
        with _TRANSCRIPT_DETAIL_CACHE_LOCK:
            _TRANSCRIPT_DETAIL_CACHE[cache_key] = (sig, parsed_entry)
            _TRANSCRIPT_DETAIL_CACHE.move_to_end(cache_key)
            while len(_TRANSCRIPT_DETAIL_CACHE) > _TRANSCRIPT_DETAIL_CACHE_MAX:
                _TRANSCRIPT_DETAIL_CACHE.popitem(last=False)
    return parsed_entry


def load_conversation_detail(
    cid: str,
    _include_parent: bool = True,
    _include_cli_alias: bool = True,
    _keep_internal_src: bool = False,
    _apply_revert_filter: bool = True,
    _raise_on_read_error: bool = False,
) -> dict[str, Any]:
    tf, source = _locate_transcript(cid)
    ds_tf = DEEPSEEK_BRAIN / cid / ".system_generated" / "logs" / "transcript.jsonl" if _is_valid_cid(cid) else None
    is_standalone_deepseek = bool(tf is not None and ds_tf is not None and tf == ds_tf)
    parse_src = "deepseek" if is_standalone_deepseek else source
    parsed = _parse_single_transcript_cached(cid, tf, parse_src, raise_on_read_error=_raise_on_read_error)
    title = str(parsed.get("pbtxt_title") or "")
    if not title and is_standalone_deepseek:
        ds_meta = _load_deepseek_meta(cid)
        if ds_meta.get("title"):
            title = str(ds_meta["title"])[:64]

    parent_desk = ""
    parent_msgs: list[dict[str, Any]] = []
    # If this mobile CLI session branched off a Desktop conversation, load pure Desktop-only history
    if _include_parent and source == "mobile" and not is_standalone_deepseek:
        parent_desk = get_desktop_parent_for_cli(cid)
        if parent_desk and parent_desk != cid:
            parent_detail = load_conversation_detail(
                parent_desk,
                _include_parent=False,
                _include_cli_alias=False,
                _keep_internal_src=True,
                _apply_revert_filter=False,
                _raise_on_read_error=_raise_on_read_error,
            )
            p_msgs = parent_detail.get("messages") or []
            if p_msgs:
                parent_msgs = list(p_msgs)
            if not title and parent_detail.get("title"):
                title = str(parent_detail["title"])

    if not title:
        title = str(parsed.get("first_user_title") or "")

    own_messages: list[dict[str, Any]] = parsed.get("own_messages") or []

    # If opening a Desktop conversation that also has mobile CLI continuation turns, merge them chronologically
    child_msgs: list[dict[str, Any]] = []
    aliased_cli = get_desktop_cli_alias(cid) if (_include_cli_alias and (source == "desktop" or tf is None)) else ""
    if aliased_cli and aliased_cli != cid:
        child_detail = load_conversation_detail(
            aliased_cli,
            _include_parent=False,
            _include_cli_alias=False,
            _keep_internal_src=True,
            _apply_revert_filter=False,
            _raise_on_read_error=_raise_on_read_error,
        )
        c_msgs = child_detail.get("messages") or []
        if c_msgs:
            child_msgs = list(c_msgs)

    # If an Antigravity Desktop/CLI conversation also has DeepSeek turns under DEEPSEEK_BRAIN, merge chronologically
    ds_overlay_msgs: list[dict[str, Any]] = []
    if (_include_parent or _include_cli_alias) and not is_standalone_deepseek and ds_tf is not None and ds_tf.is_file():
        ds_parsed = _parse_single_transcript_cached(cid, ds_tf, "deepseek", raise_on_read_error=False)
        ds_overlay_msgs = list(ds_parsed.get("own_messages") or [])
        if not title and ds_parsed.get("first_user_title"):
            title = str(ds_parsed["first_user_title"])

    streams_to_merge: list[list[dict[str, Any]]] = []
    if parent_msgs:
        streams_to_merge.append(parent_msgs)
    if own_messages:
        streams_to_merge.append(own_messages)
    if child_msgs:
        streams_to_merge.append(child_msgs)
    if ds_overlay_msgs:
        streams_to_merge.append(ds_overlay_msgs)
    if len(streams_to_merge) > 1:
        messages = _merge_messages_chronologically(*streams_to_merge)
    elif len(streams_to_merge) == 1:
        messages = list(streams_to_merge[0])
    else:
        messages = []

    if _include_parent or _include_cli_alias:
        messages = _overlay_preserved_interrupted_replies(messages, [cid, aliased_cli, parent_desk])

    if _apply_revert_filter:
        messages = _filter_reverted_messages(messages, get_conv_revert_cutoff(cid))

    if _include_parent or _include_cli_alias:
        messages = _enrich_messages_with_calibrated_turn_usage(messages, [parent_desk, cid, aliased_cli])

    last_model = ""
    for m in reversed(messages):
        if m.get("model"):
            last_model = str(m["model"])
            break

    live_pending_ix = get_pending_interactions_for_cid(cid, aliased_cli)
    active_run_snap = None
    active_run_meta: dict[str, Any] | None = None
    with _ACTIVE_RUNS_LOCK:
        ar = _ACTIVE_RUNS.get(cid) or (aliased_cli and _ACTIVE_RUNS.get(aliased_cli)) or None
        if ar and ar.get("running"):
            ar_atts = [dict(a) for a in (ar.get("attachments") or []) if isinstance(a, dict)]
            ar_imgs = [dict(a) for a in (ar.get("images") or [x for x in ar_atts if x.get("is_image")]) if isinstance(a, dict)]
            active_run_meta = {
                "prompt": str(ar.get("prompt") or ""),
                "display_text": str(ar.get("display_text") or ar.get("prompt") or ""),
                "attachments": ar_atts,
                "started_at": ar.get("started_at"),
            }
            ar_th, ar_th_trunc, ar_th_steps, ar_th_dur = _snapshot_live_thinking(ar, _utc_now_iso_ms())
            ar_started_num = float(ar.get("started_at") or 0.0)
            ar_elapsed_ms = max(0, int(round((time.time() - ar_started_num) * 1000.0))) if ar_started_num > 0.0 else None
            active_run_snap = {
                "running": True,
                "runId": str(ar.get("run_id") or ""),
                "queueId": str(ar.get("queue_id") or ""),
                "mode": str(ar.get("trigger_mode") or "normal"),
                "model": ar.get("model"),
                "orchestratorPlanner": str(ar.get("orchestrator_planner") or ""),
                "orchestratorExecutor": str(ar.get("orchestrator_executor") or ""),
                "prompt": str(ar.get("prompt") or ""),
                "displayText": str(ar.get("display_text") or ar.get("prompt") or ""),
                "attachments": ar_atts,
                "images": ar_imgs,
                "swarmMode": bool(ar.get("swarm_mode", False)),
                "tools": _normalize_tool_items_for_snapshot(ar.get("tools")),
                "streamText": "".join(ar.get("chunks") or []),
                "thinking": ar_th,
                "thinkingTruncated": ar_th_trunc,
                "thinkingSteps": ar_th_steps,
                "thinkingDurationMs": ar_th_dur,
                "startedAt": ar.get("started_at"),
                "elapsedMs": ar_elapsed_ms,
                "timestamp": str(ar.get("started_at_iso") or ""),
                "pendingInteractions": live_pending_ix,
                "userAlreadyInMessages": False,
            }

    out_slice = messages[-2000:] if _apply_revert_filter else messages
    if active_run_snap is not None and active_run_meta is not None:
        out_slice = _reconcile_active_run_with_messages(out_slice, active_run_snap, active_run_meta)

    out_msgs: list[dict[str, Any]] = [dict(m) for m in out_slice]
    deliverables: list[dict[str, Any]] = []
    unmatched_deliverables: list[dict[str, Any]] = []

    if not _keep_internal_src:
        allowed_roots = _get_allowed_file_roots()

        # Partition messages into turns at msg["role"] == "user" boundaries
        turns: list[list[int]] = []
        cur_turn: list[int] = []
        for idx, m in enumerate(out_msgs):
            if m.get("role") == "user":
                if cur_turn:
                    turns.append(cur_turn)
                cur_turn = [idx]
            else:
                cur_turn.append(idx)
        if cur_turn:
            turns.append(cur_turn)

        turn_delivs: list[list[dict[str, Any]]] = [[] for _ in turns]
        turn_last_asst: list[int | None] = [None] * len(turns)
        turn_start_ts: list[float] = [0.0] * len(turns)
        all_turn_path_keys: set[str] = set()

        for ti, t_idxs in enumerate(turns):
            cands_for_turn: list[str] = []
            for idx in t_idxs:
                m = out_msgs[idx]
                if turn_start_ts[ti] <= 0.0:
                    mts = _parse_iso_ts(m.get("time"))
                    if mts > 0.0:
                        turn_start_ts[ti] = mts
                if m.get("role") == "assistant":
                    turn_last_asst[ti] = idx
                    raw_cands = m.get("_deliv_cands")
                    if isinstance(raw_cands, list) and raw_cands:
                        for c_fp in raw_cands:
                            if c_fp:
                                cands_for_turn.append(str(c_fp))
                    else:
                        # Fallback for preserved interrupted replies not parsed via _parse_single_transcript_cached
                        m_txt = str(m.get("text") or "")
                        if "file:///" in m_txt:
                            cands_for_turn.extend(_extract_file_uri_cands(m_txt))
            if cands_for_turn and turn_last_asst[ti] is not None:
                # Deduplicate preserving last-occurrence order before resolving
                dedup_turn_rev: list[str] = []
                seen_tc: set[str] = set()
                for c_fp in reversed(cands_for_turn):
                    if c_fp not in seen_tc:
                        seen_tc.add(c_fp)
                        dedup_turn_rev.append(c_fp)
                dedup_turn_rev.reverse()
                resolved_turn = _resolve_deliverable_paths(dedup_turn_rev, allowed_roots, limit=12)
                turn_delivs[ti] = resolved_turn
                for d_item in resolved_turn:
                    dp = str(d_item.get("path") or "")
                    if dp:
                        all_turn_path_keys.add(dp.lower() if os.name == "nt" else dp)

        # Compute next_turn_start_ts for each turn (last turn open-ended -> None)
        turn_next_ts: list[float | None] = [None] * len(turns)
        for ti in range(len(turns)):
            for tj in range(ti + 1, len(turns)):
                if turn_start_ts[tj] > 0.0:
                    turn_next_ts[ti] = turn_start_ts[tj]
                    break

        # Scan non-hidden top-level brain files not yet attributed to any turn
        brain_dirs_to_scan: list[pathlib.Path] = []
        cid_pool: list[str] = []
        for c_item in (cid, aliased_cli, parent_desk):
            cs = str(c_item or "").strip()
            if cs and _is_valid_cid(cs) and cs not in cid_pool:
                cid_pool.append(cs)
        for cs in cid_pool:
            for broot in (DESKTOP_BRAIN, CLI_BRAIN, DEEPSEEK_BRAIN):
                if broot is None:
                    continue
                bd = broot / cs
                if bd.is_dir() and bd not in brain_dirs_to_scan:
                    brain_dirs_to_scan.append(bd)

        extra_brain_files: list[tuple[float, str, dict[str, Any]]] = []
        seen_brain_keys: set[str] = set()
        for bd in brain_dirs_to_scan:
            try:
                with os.scandir(bd) as it:
                    for entry in it:
                        if entry.name.startswith("."):
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        try:
                            p = pathlib.Path(entry.path).resolve()
                        except Exception:
                            continue
                        if _is_excluded_deliverable_path(p):
                            continue
                        if not _is_within_allowed_roots(p, allowed_roots) or _is_sensitive_path(p):
                            continue
                        ps = p.as_posix()
                        pkey = ps.lower() if os.name == "nt" else ps
                        if pkey in all_turn_path_keys or pkey in seen_brain_keys:
                            continue
                        try:
                            st_f = p.stat()
                        except OSError:
                            continue
                        seen_brain_keys.add(pkey)
                        ext = p.suffix.lower()
                        extra_brain_files.append((
                            float(st_f.st_mtime),
                            pkey,
                            {
                                "name": p.name,
                                "path": ps,
                                "size": int(st_f.st_size),
                                "ext": ext,
                                "is_image": ext in _IMAGE_EXTS,
                            },
                        ))
            except OSError:
                continue

        extra_brain_files.sort(key=lambda x: x[0], reverse=True)
        for f_mtime, pkey, f_item in extra_brain_files:
            matched_ti: int | None = None
            # Pass 1: exact [turn_start_ts, next_turn_start_ts) window (last turn open-ended)
            for ti in range(len(turns) - 1, -1, -1):
                if turn_last_asst[ti] is None or turn_start_ts[ti] <= 0.0:
                    continue
                lo = turn_start_ts[ti]
                hi = turn_next_ts[ti]
                if f_mtime >= lo and (hi is None or f_mtime < hi):
                    matched_ti = ti
                    break
            # Pass 2: ±2.0s tolerance window [turn_start_ts - 2.0, next_turn_start_ts + 2.0]
            if matched_ti is None:
                for ti in range(len(turns) - 1, -1, -1):
                    if turn_last_asst[ti] is None or turn_start_ts[ti] <= 0.0:
                        continue
                    lo = turn_start_ts[ti] - 2.0
                    hi = (turn_next_ts[ti] + 2.0) if turn_next_ts[ti] is not None else None
                    if f_mtime >= lo and (hi is None or f_mtime <= hi):
                        matched_ti = ti
                        break
            if matched_ti is not None and len(turn_delivs[matched_ti]) < 12:
                turn_delivs[matched_ti].append(f_item)
                all_turn_path_keys.add(pkey)
            elif len(unmatched_deliverables) < 16:
                unmatched_deliverables.append(f_item)

        # Attach resolved deliverables onto the final assistant message of each turn
        for ti, d_list in enumerate(turn_delivs):
            last_idx = turn_last_asst[ti]
            if d_list and last_idx is not None:
                out_msgs[last_idx]["deliverables"] = d_list

        # Strip internal fields before returning
        for m in out_msgs:
            m.pop("_deliv_cands", None)
            m.pop("_src", None)

        # Build backward-compatible top-level deliverables (newest-first union across turns + unmatched, cap 32)
        seen_top: set[str] = set()
        for ti in range(len(turns) - 1, -1, -1):
            for d_item in turn_delivs[ti]:
                dp = str(d_item.get("path") or "")
                pkey = dp.lower() if os.name == "nt" else dp
                if pkey and pkey not in seen_top:
                    seen_top.add(pkey)
                    deliverables.append(dict(d_item))
                    if len(deliverables) >= 32:
                        break
            if len(deliverables) >= 32:
                break
        if len(deliverables) < 32:
            for d_item in unmatched_deliverables:
                dp = str(d_item.get("path") or "")
                pkey = dp.lower() if os.name == "nt" else dp
                if pkey and pkey not in seen_top:
                    seen_top.add(pkey)
                    deliverables.append(dict(d_item))
                    if len(deliverables) >= 32:
                        break

    detail_out: dict[str, Any] = {
        "id": cid,
        "title": title or f"对话 {cid[:8]}",
        "source": source,
        "provider": "deepseek" if (is_standalone_deepseek or _is_deepseek_model(last_model)) else "antigravity",
        "model": last_model or load_or_create_config().get("default_model", "gemini-4-neon-medium"),
        "status": "running" if active_run_snap else "idle",
        "messages": out_msgs,
        "deliverables": deliverables,
        "unmatched_deliverables": unmatched_deliverables,
        "per_turn_deliverables": True,
        "activeRun": active_run_snap,
        "pendingInteractions": live_pending_ix,
    }
    if _include_parent or _include_cli_alias:
        detail_out["queue"] = get_conv_queue_snapshot(cid)
        detail_out["context_window"] = compute_conversation_context_window(cid, allow_stale_live=True)
        detail_out["swarm_summary"] = load_conversation_swarm_summary(cid)
    return detail_out


def _format_bridge_msg_line(m: dict[str, Any], max_chars: int = 1600) -> str:
    role = "用户" if m.get("role") == "user" else "助手"
    parts: list[str] = []
    txt = str(m.get("text") or "").strip()
    if txt:
        parts.append(txt)
    for ix in (m.get("interactions") or []):
        if isinstance(ix, dict) and ix.get("kind") == "ask_question":
            qs = ix.get("questions") or []
            ans_list = ix.get("answers") or []
            for qi, q in enumerate(qs):
                qt = str((q or {}).get("question") or "").strip()
                ans = str(ans_list[qi] if qi < len(ans_list) else "").strip()
                if qt:
                    parts.append(f"[询问选项] {qt}" + (f" -> [已选] {ans}" if ans else ""))
    joined = "\n".join(parts).strip()
    if not joined:
        return ""
    if len(joined) > max_chars:
        joined = joined[: max_chars - 1] + "…"
    return f"[{role}] {joined}"


def _build_desktop_initial_bridge(desktop_cid: str) -> tuple[str, str]:
    """Build initial Desktop->CLI context bridge from pure Desktop-only turns and return (text, latest_iso)."""
    detail = load_conversation_detail(desktop_cid, _include_parent=False, _include_cli_alias=False)
    msgs = detail.get("messages") or []
    if not msgs:
        return "", ""
    recent = [m for m in msgs if str(m.get("text") or "").strip() or (m.get("interactions") or [])][-6:]
    if not recent:
        return "", ""
    latest_iso = ""
    latest_ts = 0.0
    for m in recent:
        mt = str(m.get("time") or "").strip()
        mts = _parse_iso_ts(mt)
        if mt and mts >= latest_ts:
            latest_ts = mts
            latest_iso = mt
    title = str(detail.get("title") or desktop_cid[:8])
    header = f"【衔接电脑桌面端 Antigravity 原会话（标题：{title}，ID：{desktop_cid[:8]}）】"
    budget = max(200, 5500 - len(header) - 2)
    body_lines: list[str] = []
    used = 0
    for m in reversed(recent):
        line = _format_bridge_msg_line(m, 1600)
        if not line:
            continue
        add_len = len(line) + (1 if body_lines else 0)
        if used + add_len > budget:
            if not body_lines:
                body_lines.append(line[: max(80, budget - 1)] + "…")
            break
        body_lines.append(line)
        used += add_len
    body_lines.reverse()
    return f"{header}\n" + "\n".join(body_lines), latest_iso


def _extract_desktop_bridge_context(desktop_cid: str) -> str:
    ctx, _ = _build_desktop_initial_bridge(desktop_cid)
    return ctx


def _extract_desktop_delta_context(
    desktop_cid: str,
    watermark_iso: str = "",
    max_turns: int = 8,
    max_msg_chars: int = 1400,
    max_total_chars: int = 5000,
) -> tuple[str, str]:
    """Extract pure Desktop-only turns strictly newer than `watermark_iso` for incremental CLI sync.

    Returns `(formatted_delta_block, latest_desktop_iso_time)` or `("", "")` if no newer turns exist.
    """
    detail = load_conversation_detail(desktop_cid, _include_parent=False, _include_cli_alias=False)
    msgs = detail.get("messages") or []
    if not msgs:
        return "", ""

    wm_ts = _parse_iso_ts(watermark_iso)
    delta_msgs: list[dict[str, Any]] = []
    for m in msgs:
        has_content = bool(str(m.get("text") or "").strip() or (m.get("interactions") or []))
        if not has_content:
            continue
        m_time = str(m.get("time") or "").strip()
        m_ts = _parse_iso_ts(m_time)
        if wm_ts > 0.0 and m_ts <= wm_ts:
            continue
        delta_msgs.append(m)

    if not delta_msgs:
        return "", ""

    selected = delta_msgs[-max_turns:]
    latest_iso = ""
    latest_ts = 0.0
    for m in selected:
        mt = str(m.get("time") or "").strip()
        mts = _parse_iso_ts(mt)
        if mt and mts >= latest_ts:
            latest_ts = mts
            latest_iso = mt

    title = str(detail.get("title") or desktop_cid[:8])
    header = f"【同步电脑桌面端最新增量对话（标题：{title}，ID：{desktop_cid[:8]}）】"
    footer = "【同步结束，请直接回复用户的最新指令】"
    budget = max(200, max_total_chars - len(header) - len(footer) - 4)
    body_lines: list[str] = []
    used = 0
    for m in reversed(selected):
        line = _format_bridge_msg_line(m, max_msg_chars)
        if not line:
            continue
        add_len = len(line) + (1 if body_lines else 0)
        if used + add_len > budget:
            if not body_lines:
                body_lines.append(line[: max(80, budget - 1)] + "…")
            break
        body_lines.append(line)
        used += add_len
    body_lines.reverse()
    block = f"{header}\n" + "\n".join(body_lines) + f"\n{footer}"
    return block, latest_iso


def _broadcast_ws(payload: dict[str, Any]) -> None:
    if _LOOP is None or not _WS_CLIENTS:
        return
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    async def _send_one(ws: web.WebSocketResponse) -> web.WebSocketResponse | None:
        if ws.closed:
            return ws
        try:
            await asyncio.wait_for(ws.send_str(raw), timeout=3.0)
            return None
        except Exception:
            return ws

    async def _send_all() -> None:
        clients = list(_WS_CLIENTS)
        if not clients:
            return
        if len(clients) == 1:
            dead_ws = await _send_one(clients[0])
            if dead_ws is not None:
                _WS_CLIENTS.discard(dead_ws)
            return
        results = await asyncio.gather(*(_send_one(w) for w in clients), return_exceptions=True)
        for w, res in zip(clients, results):
            if res is not None:
                _WS_CLIENTS.discard(w)

    try:
        asyncio.run_coroutine_threadsafe(_send_all(), _LOOP)
    except Exception:
        pass


class _DeltaCoalescer:
    """Coalesce rapid run_delta WS frames (~45ms) with 0ms first-chunk latency and strict event ordering."""

    def __init__(self, run_id: str, interval_sec: float = 0.045) -> None:
        self._run_id = run_id
        self._interval = interval_sec
        self._lock = threading.Lock()
        self._cid = ""
        self._buf: list[str] = []
        self._last_emit = 0.0
        self._timer: threading.Timer | None = None
        self._closed = False

    def _emit_locked(self, cid: str, text: str) -> None:
        if not text:
            return
        self._last_emit = time.monotonic()
        _broadcast_ws({
            "type": "run_delta",
            "conversation_id": cid,
            "run_id": self._run_id,
            "delta": text,
        })

    def push(self, cid: str, delta: str) -> None:
        if not delta:
            return
        with self._lock:
            if self._closed:
                return
            if self._buf and self._cid and cid and self._cid != cid:
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                prev_text = "".join(self._buf)
                self._buf.clear()
                self._emit_locked(self._cid, prev_text)
            self._cid = cid or self._cid
            now = time.monotonic()
            if not self._buf and (now - self._last_emit) >= self._interval:
                self._emit_locked(self._cid, delta)
                return
            self._buf.append(delta)
            if self._timer is None:
                delay = max(0.005, self._interval - (now - self._last_emit))
                t = threading.Timer(delay, self.flush)
                t.daemon = True
                self._timer = t
                t.start()

    def flush(self, *, close: bool = False) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if self._buf:
                text = "".join(self._buf)
                self._buf.clear()
                self._emit_locked(self._cid, text)
            if close:
                self._closed = True


def _resolve_queue_canonical_cid(cid: str) -> tuple[str, str]:
    """Resolve (canonical_cid, aliased_cid) across desktop_to_cli_alias and pending-<run_id>."""
    c = str(cid or "").strip()
    if not c or c == "__new__":
        return "", ""
    if c.startswith("pending-"):
        with _ACTIVE_RUNS_LOCK:
            rec = _ACTIVE_RUNS.get(c)
            if rec:
                real = str(rec.get("display_cid") or rec.get("cid") or "").strip()
                if real and not real.startswith("pending-"):
                    c = real
    parent_desk = get_desktop_parent_for_cli(c)
    if parent_desk and parent_desk != c:
        return parent_desk, c
    cli_alias = get_desktop_cli_alias(c)
    if cli_alias and cli_alias != c:
        return c, cli_alias
    return c, ""


def _get_cid_alias_candidates(cid: str) -> tuple[str, str, list[str]]:
    canon, alias = _resolve_queue_canonical_cid(cid)
    cands: list[str] = []
    for k in (cid, canon, alias):
        if k and k not in cands:
            cands.append(k)
    return canon, alias, cands


def _find_active_run(cid: str) -> dict[str, Any] | None:
    if not cid or cid == "__new__":
        return None
    _, _, cands = _get_cid_alias_candidates(cid)
    with _ACTIVE_RUNS_LOCK:
        for k in cands:
            rec = _ACTIVE_RUNS.get(k)
            if rec and rec.get("running"):
                return rec
    return None


def _clone_queue_item(item: dict[str, Any]) -> dict[str, Any]:
    pm = str(item.get("permission_mode") or "").strip().lower()
    is_steering = bool(item.get("steering", False)) or str(item.get("status") or "").strip().lower() == "steering"
    st_val = "steering" if is_steering else "queued"
    mode_val = "interrupt" if (is_steering or str(item.get("mode") or "").strip().lower() == "interrupt") else "queue"
    raw_metas = item.get("attachment_metas")
    att_metas = [dict(m) for m in raw_metas if isinstance(m, dict)] if isinstance(raw_metas, list) else []
    return {
        "id": str(item.get("id") or ""),
        "prompt": str(item.get("prompt") or ""),
        "model": str(item.get("model") or ""),
        "orchestrator_planner": str(item.get("orchestrator_planner") or "").strip(),
        "orchestrator_executor": str(item.get("orchestrator_executor") or "").strip(),
        "attachments": list(item.get("attachments") or []),
        "attachment_metas": att_metas,
        "swarm_mode": bool(item.get("swarm_mode", False)),
        "priority": "urgent" if (is_steering or str(item.get("priority") or "") == "urgent") else "normal",
        "status": st_val,
        "steering": is_steering,
        "mode": mode_val,
        "permission_mode": pm if pm in _VALID_PERMISSION_MODES else "",
        "created_at": str(item.get("created_at") or ""),
    }


def _record_started_qid_unlocked(item_id: str, cid: str, run_id: str = "", status: str = "starting") -> None:
    if not item_id:
        return
    _RECENT_STARTED_QIDS[item_id] = {
        "cid": cid,
        "run_id": run_id,
        "status": status,
        "started_at": time.time(),
    }
    _RECENT_STARTED_QIDS.move_to_end(item_id)
    while len(_RECENT_STARTED_QIDS) > _RECENT_STARTED_QIDS_MAX:
        _RECENT_STARTED_QIDS.popitem(last=False)


def _lookup_started_qid(item_id: str, cands: list[str]) -> dict[str, Any] | None:
    if not item_id:
        return None
    cand_set = {c for c in cands if c}
    with _ACTIVE_RUNS_LOCK:
        for k in cand_set:
            rec = _ACTIVE_RUNS.get(k)
            if rec and rec.get("running") and str(rec.get("queue_id") or "") == item_id:
                return {
                    "cid": str(rec.get("display_cid") or rec.get("cid") or k),
                    "run_id": str(rec.get("run_id") or ""),
                    "status": "running",
                }
    with _CONV_QUEUES_LOCK:
        entry = _RECENT_STARTED_QIDS.get(item_id)
        if entry is not None:
            e_cid = str(entry.get("cid") or "")
            if (not cand_set or e_cid in cand_set) and (time.time() - float(entry.get("started_at") or 0.0)) < 300.0:
                return dict(entry)
    return None


def _consolidate_queue_unlocked(canon: str, cands: list[str]) -> list[dict[str, Any]]:
    """Merge any queue entries stored under alternate keys (pending-*/cli alias) into `canon`."""
    if not canon:
        return []
    target = _CONV_QUEUES.get(canon)
    seen_ids = {str(it.get("id") or "") for it in (target or [])}
    for k in cands:
        if not k or k == canon:
            continue
        other = _CONV_QUEUES.pop(k, None)
        if not other:
            continue
        if target is None:
            target = []
            _CONV_QUEUES[canon] = target
        for it in other:
            it_id = str(it.get("id") or "")
            if it_id and it_id in seen_ids:
                continue
            if len(target) >= _CONV_QUEUE_MAX:
                break
            target.append(it)
            if it_id:
                seen_ids.add(it_id)
    if target is not None and not target:
        _CONV_QUEUES.pop(canon, None)
        return []
    return target if target is not None else []


def _migrate_conv_queue(old_cid: str, new_cid: str) -> list[dict[str, Any]] | None:
    """Move queued items from `old_cid` (e.g. pending-<run_id> or CLI alias) to `new_cid`."""
    o = str(old_cid or "").strip()
    n = str(new_cid or "").strip()
    if not o or not n or o == n:
        return None
    canon, _ = _resolve_queue_canonical_cid(n)
    dest = canon or n
    if dest == o:
        return None
    migrated = False
    snap: list[dict[str, Any]] = []
    with _CONV_QUEUES_LOCK:
        old_items = _CONV_QUEUES.pop(o, None)
        if old_items:
            migrated = True
            dst_list = _CONV_QUEUES.setdefault(dest, [])
            seen_ids = {str(it.get("id") or "") for it in dst_list}
            for it in old_items:
                it_id = str(it.get("id") or "")
                if it_id and it_id in seen_ids:
                    continue
                if len(dst_list) >= _CONV_QUEUE_MAX:
                    break
                dst_list.append(it)
                if it_id:
                    seen_ids.add(it_id)
            snap = [_clone_queue_item(it) for it in dst_list]
    if migrated:
        _broadcast_queue_updated(dest, snap)
        return snap
    return None


def get_conv_queue_snapshot(cid: str) -> list[dict[str, Any]]:
    c = str(cid or "").strip()
    if not c or c == "__new__":
        return []
    canon, _, cands = _get_cid_alias_candidates(c)
    if not canon:
        return []
    with _CONV_QUEUES_LOCK:
        items = _consolidate_queue_unlocked(canon, cands)
        return [_clone_queue_item(it) for it in items]


def _broadcast_queue_updated(cid: str, queue_snap: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    canon, alias = _resolve_queue_canonical_cid(cid)
    target_cid = canon or str(cid or "").strip()
    snap = queue_snap if queue_snap is not None else get_conv_queue_snapshot(target_cid)
    payload: dict[str, Any] = {
        "type": "queue_updated",
        "conversation_id": target_cid,
        "queue": snap,
    }
    if alias and alias != target_cid:
        payload["aliased_cid"] = alias
    _broadcast_ws(payload)
    return snap


def _serialize_interaction(rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(rec.get("id") or ""),
        "kind": str(rec.get("kind") or "permission"),
        "run_id": str(rec.get("run_id") or ""),
        "conversation_id": str(rec.get("conversation_id") or ""),
        "live": bool(rec.get("live", True)),
        "status": str(rec.get("status") or "pending"),
        "created_at": str(rec.get("created_at") or ""),
        "tool_name": str(rec.get("tool_name") or ""),
        "tool_kind": str(rec.get("tool_kind") or "other"),
        "title": str(rec.get("title") or ""),
        "command": str(rec.get("command") or ""),
        "description": str(rec.get("description") or ""),
        "options": [dict(o) for o in (rec.get("options") or []) if isinstance(o, dict)],
        "questions": [dict(q) for q in (rec.get("questions") or []) if isinstance(q, dict)],
        "decision": str(rec.get("decision") or ""),
        "option_id": str(rec.get("option_id") or ""),
        "answered_at": str(rec.get("answered_at") or ""),
    }


def get_pending_interactions_for_cid(cid: str, aliased_cli: str = "") -> list[dict[str, Any]]:
    targets = {k for k in (str(cid or "").strip(), str(aliased_cli or "").strip()) if k}
    if not targets:
        return []
    canon, alias, extra = _get_cid_alias_candidates(next(iter(targets)))
    targets.update(k for k in (canon, alias, *extra) if k)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    with _PENDING_INTERACTIONS_LOCK:
        for rec in _PENDING_INTERACTIONS.values():
            if rec.get("status") != "pending":
                continue
            r_cids = {str(rec.get("conversation_id") or ""), str(rec.get("cli_cid") or ""), str(rec.get("desktop_cid") or "")}
            if not (targets & r_cids):
                continue
            ix_id = str(rec.get("id") or "")
            if ix_id and ix_id not in seen:
                seen.add(ix_id)
                out.append(_serialize_interaction(rec))
    out.sort(key=lambda x: str(x.get("created_at") or ""))
    return out


def _get_waiting_interaction_cids() -> set[str]:
    out: set[str] = set()
    with _PENDING_INTERACTIONS_LOCK:
        for rec in _PENDING_INTERACTIONS.values():
            if rec.get("status") != "pending":
                continue
            for k in (rec.get("conversation_id"), rec.get("cli_cid"), rec.get("desktop_cid")):
                s = str(k or "").strip()
                if s:
                    out.add(s)
    return out


def _cancel_pending_interactions_for_run(run_id: str, reason: str = "cancelled") -> None:
    if not run_id:
        return
    resolved_payloads: list[dict[str, Any]] = []
    with _PENDING_INTERACTIONS_LOCK:
        for ix_id, rec in list(_PENDING_INTERACTIONS.items()):
            if str(rec.get("run_id") or "") != run_id:
                continue
            if rec.get("status") == "pending":
                rec["status"] = "cancelled"
                rec["decision"] = reason
                rec["answered_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                rec["_resolution"] = {"cancelled": True, "reason": reason}
                evt = rec.get("_event")
                if isinstance(evt, threading.Event):
                    evt.set()
                resolved_payloads.append({
                    "type": "run_interaction_resolved",
                    "conversation_id": str(rec.get("conversation_id") or ""),
                    "run_id": run_id,
                    "interaction_id": ix_id,
                    "kind": str(rec.get("kind") or "permission"),
                    "status": "cancelled",
                    "decision": reason,
                    "option_id": "",
                })
            _PENDING_INTERACTIONS.pop(ix_id, None)
    for pl in resolved_payloads:
        _broadcast_ws(pl)


def _has_pending_interaction_for_run(run_id: str) -> bool:
    if not run_id:
        return False
    with _PENDING_INTERACTIONS_LOCK:
        return any(
            isinstance(v, dict) and v.get("run_id") == run_id and v.get("status") == "pending"
            for v in _PENDING_INTERACTIONS.values()
        )


def _is_run_swarm_active(run_rec: dict[str, Any], swarm_dir_found: bool = False) -> bool:
    if swarm_dir_found or bool(run_rec.get("swarm_mode")):
        return True
    p_txt = str(run_rec.get("prompt") or "").strip()
    if p_txt == "/swarm" or p_txt.startswith("/swarm "):
        return True
    tools = run_rec.get("tools")
    if isinstance(tools, list):
        for t in tools[-20:]:
            if isinstance(t, dict) and str(t.get("name") or "").strip().lower() in (
                "swarm",
                "swarm_wait",
                "post_message",
                "read_board",
            ):
                return True
    return False


def _probe_run_disk_activity_sig(run_rec: dict[str, Any]) -> tuple[tuple[Any, ...], bool]:
    """Stat-only signature of transcript(s) and swarm board/worker transcripts to prove liveness."""
    cids: list[str] = []
    for k in ("cid", "display_cid"):
        c_val = str(run_rec.get(k) or "").strip()
        if c_val and _is_valid_cid(c_val) and c_val not in cids:
            cids.append(c_val)

    tf_sigs: list[tuple[str, int, int]] = []
    for c_val in cids:
        for tag, root in (("cli", CLI_BRAIN), ("desk", DESKTOP_BRAIN), ("ds", DEEPSEEK_BRAIN)):
            st_pair = _stat_pair_fast(root / c_val / ".system_generated" / "logs" / "transcript.jsonl")
            if st_pair != (0, 0):
                tf_sigs.append((f"{tag}:{c_val}", st_pair[0], st_pair[1]))

    swarm_sig: tuple[Any, ...] = ()
    swarm_found = False
    for c_val in cids:
        sdir, brain_root = _locate_swarm_dir(c_val)
        if sdir is None:
            continue
        swarm_found = True
        b_sig = _stat_pair_fast(sdir / "board.jsonl")
        m_sig = _stat_pair_fast(sdir / "members.json")
        p_sig = _stat_pair_fast(sdir / "plan.json")
        s_sig = _stat_pair_fast(sdir / "swarm.json")
        worker_sigs: list[tuple[str, int, int]] = []
        m_doc = _read_json_file_safe(sdir / "members.json")
        raw_members = m_doc.get("members") if isinstance(m_doc.get("members"), dict) else {}
        alt_root = CLI_BRAIN if brain_root == DESKTOP_BRAIN else DESKTOP_BRAIN
        for nm in sorted(raw_members.keys()):
            m_raw = raw_members.get(nm)
            if not isinstance(m_raw, dict):
                continue
            _, killed = _classify_swarm_member_state(m_raw)
            if killed:
                continue
            mcid = str(m_raw.get("conversation_id") or "").strip()
            if not _is_valid_cid(mcid):
                continue
            w_st = _stat_pair_fast(brain_root / mcid / ".system_generated" / "logs" / "transcript.jsonl")
            if w_st == (0, 0):
                w_st = _stat_pair_fast(alt_root / mcid / ".system_generated" / "logs" / "transcript.jsonl")
            worker_sigs.append((nm, w_st[0], w_st[1]))
        swarm_sig = (sdir.as_posix(), b_sig, m_sig, p_sig, s_sig, tuple(worker_sigs))
        break

    return (tuple(tf_sigs), swarm_sig), swarm_found


class _RunActivityMonitor:
    """Activity-aware timeout monitor for CLI, ACP, and DSH chat & /swarm runs.

    Keeps active runs alive whenever stdout/stderr/transcript/swarm-board/worker-transcript
    activity or a pending user permission prompt is observed, up to the max ceiling
    (`AGY_RUN_SWARM_MAX_TIMEOUT_SEC` for swarm runs, `AGY_RUN_MAX_TIMEOUT_SEC` for standard runs),
    and terminates only when genuinely idle past `AGY_RUN_IDLE_TIMEOUT_SEC` or exceeding max ceiling.
    """

    def __init__(
        self,
        *,
        run_rec: dict[str, Any] | None = None,
        run_id: str = "",
        is_swarm: bool = False,
        max_timeout_sec: float | None = None,
        idle_timeout_sec: float | None = None,
        disk_probe_fn: Any = None,
        pending_interaction_fn: Any = None,
        clock_fn: Any = time.monotonic,
    ) -> None:
        self._run_rec = run_rec if isinstance(run_rec, dict) else {}
        self._run_id = str(run_id or self._run_rec.get("run_id") or "")
        self._is_swarm = bool(is_swarm)
        self._explicit_max = float(max_timeout_sec) if max_timeout_sec is not None else None
        self._explicit_idle = float(idle_timeout_sec) if idle_timeout_sec is not None else None
        self._disk_probe_fn = disk_probe_fn
        self._pending_interaction_fn = pending_interaction_fn
        self._clock = clock_fn
        now = float(self._clock())
        self.started_mono: float = now
        self.last_activity_mono: float = now
        self._last_disk_sig: tuple[Any, ...] | None = None
        self._lock = threading.Lock()
        self.timeout_kind: str = ""
        self.timeout_reason: str = ""

    def touch(self, now: float | None = None) -> None:
        ts = float(self._clock()) if now is None else float(now)
        with self._lock:
            if ts > self.last_activity_mono:
                self.last_activity_mono = ts

    def effective_limits(self, swarm_hint: bool = False) -> tuple[float, float]:
        is_sw = self._is_swarm or _is_run_swarm_active(self._run_rec, swarm_dir_found=swarm_hint)
        if is_sw:
            self._is_swarm = True
        if self._explicit_max is not None:
            max_sec = self._explicit_max
        else:
            max_sec = float(AGY_RUN_SWARM_MAX_TIMEOUT_SEC if is_sw else AGY_RUN_MAX_TIMEOUT_SEC)
        idle_sec = self._explicit_idle if self._explicit_idle is not None else float(AGY_RUN_IDLE_TIMEOUT_SEC)
        return max_sec, idle_sec

    def check(self, now: float | None = None) -> tuple[str, str]:
        cur = float(self._clock()) if now is None else float(now)
        swarm_hint = False
        if callable(self._disk_probe_fn):
            try:
                sig, swarm_hint = self._disk_probe_fn()
                with self._lock:
                    if self._last_disk_sig is None:
                        self._last_disk_sig = sig
                    elif sig != self._last_disk_sig:
                        self._last_disk_sig = sig
                        if cur > self.last_activity_mono:
                            self.last_activity_mono = cur
            except Exception:
                pass
        if callable(self._pending_interaction_fn):
            try:
                if self._pending_interaction_fn():
                    self.touch(cur)
            except Exception:
                pass

        max_sec, idle_sec = self.effective_limits(swarm_hint=swarm_hint)
        with self._lock:
            elapsed = max(0.0, cur - self.started_mono)
            idle_elapsed = max(0.0, cur - self.last_activity_mono)
            if max_sec > 0 and elapsed >= max_sec:
                self.timeout_kind = "max"
                mode_lbl = "/swarm 多智能体" if self._is_swarm else "对话"
                max_s_lbl = f"{int(round(max_sec))}s" if max_sec >= 10.0 else f"{max_sec:.1f}s"
                el_s_lbl = f"{int(elapsed)}s" if elapsed >= 10.0 else f"{elapsed:.1f}s"
                self.timeout_reason = (
                    f"{mode_lbl}任务运行已达最大时长上限（{max_s_lbl} / {max_sec / 3600.0:.1f}h，"
                    f"已运行 {el_s_lbl}），已自动终止 (timeout: max_duration)"
                )
                return self.timeout_kind, self.timeout_reason
            if idle_sec > 0 and idle_elapsed >= idle_sec:
                self.timeout_kind = "idle"
                idle_el_lbl = f"{int(idle_elapsed)}s" if idle_elapsed >= 10.0 else f"{idle_elapsed:.1f}s"
                idle_cap_lbl = f"{int(round(idle_sec))}s" if idle_sec >= 10.0 else f"{idle_sec:.1f}s"
                self.timeout_reason = (
                    f"任务已连续 {idle_el_lbl} 无输出、日志或蜂群看板活动"
                    f"（空闲超时上限 {idle_cap_lbl}），判定为卡死并已自动终止 (timeout: idle)"
                )
                return self.timeout_kind, self.timeout_reason
        return "", ""


def _terminate_proc_safely(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
    except Exception:
        pass
    if os.name != "nt":
        def _kill_if_stuck(p: subprocess.Popen[Any]) -> None:
            try:
                p.wait(timeout=3.0)
            except Exception:
                try:
                    if p.poll() is None:
                        p.kill()
                except Exception:
                    pass
        threading.Thread(target=_kill_if_stuck, args=(proc,), daemon=True).start()


def _is_allowed_brain_user_upload(ap: pathlib.Path, brain_roots: tuple[pathlib.Path, ...]) -> bool:
    """Allow only existing files strictly under <DESKTOP_BRAIN|CLI_BRAIN>/<cid>/.user_uploaded/... (never .system_generated)."""
    for br in brain_roots:
        try:
            rel = ap.relative_to(br)
        except ValueError:
            continue
        parts = rel.parts
        if (
            len(parts) >= 3
            and _is_valid_cid(parts[0])
            and parts[1] == ".user_uploaded"
            and ".system_generated" not in parts
        ):
            return True
    return False


def _validate_chat_attachments(attachments: list[Any] | None) -> tuple[list[pathlib.Path] | None, str]:
    att_roots_list: list[pathlib.Path] = []
    for r in (UPLOAD_DIR, WORKSPACE_ROOT):
        try:
            att_roots_list.append(r.resolve())
        except Exception:
            att_roots_list.append(r)
    att_roots: tuple[pathlib.Path, ...] = tuple(att_roots_list)

    brain_roots_list: list[pathlib.Path] = []
    for r in (DESKTOP_BRAIN, CLI_BRAIN):
        try:
            brain_roots_list.append(r.resolve())
        except Exception:
            brain_roots_list.append(r)
    brain_roots: tuple[pathlib.Path, ...] = tuple(brain_roots_list)

    valid_att_paths: list[pathlib.Path] = []
    for raw_a in (attachments or []):
        s_a = str(raw_a or "").strip()
        if not s_a:
            continue
        if _has_unsafe_raw_path(s_a, allow_absolute=True):
            return None, "附件路径格式无效"
        try:
            ap = pathlib.Path(s_a).resolve()
        except Exception:
            return None, "附件路径解析失败"
        in_allowed = _is_within_allowed_roots(ap, att_roots) or _is_allowed_brain_user_upload(ap, brain_roots)
        if not ap.is_file() or not in_allowed or _is_sensitive_path(ap):
            return None, "附件不存在或超出允许目录范围"
        valid_att_paths.append(ap)
    return valid_att_paths, ""


def _build_queue_item(
    prompt: str,
    model: str,
    attachments: list[str],
    swarm_mode: bool = False,
    priority: str = "normal",
    permission_mode: str = "",
    steering: bool = False,
    mode: str = "queue",
    attachment_metas: list[dict[str, Any]] | None = None,
    orchestrator_planner: str = "",
    orchestrator_executor: str = "",
    offload_mode: str = "auto",
) -> dict[str, Any]:
    pm = str(permission_mode or "").strip().lower()
    om = str(offload_mode or "auto").strip().lower()
    if om not in ("auto", "on", "off"):
        om = "auto"
    is_steering = bool(steering)
    eff_mode = "interrupt" if (is_steering or str(mode or "").strip().lower() == "interrupt") else "queue"
    return {
        "id": f"q_{secrets.token_hex(5)}",
        "prompt": str(prompt or "").strip(),
        "model": str(model or "").strip(),
        "orchestrator_planner": str(orchestrator_planner or "").strip(),
        "orchestrator_executor": str(orchestrator_executor or "").strip(),
        "attachments": list(attachments),
        "attachment_metas": [dict(m) for m in (attachment_metas or []) if isinstance(m, dict)],
        "swarm_mode": bool(swarm_mode),
        "offload_mode": om,
        "priority": "urgent" if (is_steering or priority == "urgent") else "normal",
        "status": "steering" if is_steering else "queued",
        "steering": is_steering,
        "mode": eff_mode,
        "permission_mode": pm if pm in _VALID_PERMISSION_MODES else "",
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _drain_next_queued_run(cid: str) -> dict[str, Any] | None:
    """Atomically pop queue[0] for `cid` when idle and launch the next CLI chat run."""
    canon, _, cands = _get_cid_alias_candidates(cid)
    if not canon:
        return None
    with _CONV_QUEUES_LOCK:
        if canon in _DRAINING_CIDS:
            return None
        _DRAINING_CIDS.add(canon)
    try:
        if _find_active_run(canon) is not None:
            return None
        with _CONV_QUEUES_LOCK:
            q = _consolidate_queue_unlocked(canon, cands)
            if not q:
                return None
            item = q.pop(0)
            item_id = str(item.get("id") or "")
            if not q:
                _CONV_QUEUES.pop(canon, None)
            _record_started_qid_unlocked(item_id, canon, run_id="", status="starting")
            snap = [_clone_queue_item(x) for x in q]
        _broadcast_queue_updated(canon, snap)
        trig_mode = "interrupt" if (item.get("steering") or str(item.get("mode") or "") == "interrupt") else "queue"
        q_orch_p = str(item.get("orchestrator_planner") or "").strip()
        q_orch_e = str(item.get("orchestrator_executor") or "").strip()
        res = start_cli_chat_run(
            canon,
            str(item.get("prompt") or ""),
            str(item.get("model") or ""),
            list(item.get("attachments") or []),
            bool(item.get("swarm_mode", False)),
            permission_mode=str(item.get("permission_mode") or "") or None,
            queue_id=item_id,
            trigger_mode=trig_mode,
            orchestrator_planner=q_orch_p,
            orchestrator_executor=q_orch_e,
            offload_mode=str(item.get("offload_mode") or "auto"),
        )
        if res.get("ok"):
            with _CONV_QUEUES_LOCK:
                _record_started_qid_unlocked(item_id, canon, run_id=str(res.get("run_id") or ""), status="running")
        else:
            # Re-insert at index 0 so the user's queued message is never silently lost
            item["steering"] = False
            item["status"] = "queued"
            with _CONV_QUEUES_LOCK:
                _RECENT_STARTED_QIDS.pop(item_id, None)
                q_re = _CONV_QUEUES.setdefault(canon, [])
                if len(q_re) < _CONV_QUEUE_MAX:
                    q_re.insert(0, item)
                re_snap = [_clone_queue_item(x) for x in q_re]
            _broadcast_queue_updated(canon, re_snap)
            err_clean = _sanitize_error_text(str(res.get("error") or "队列任务启动失败"))
            err_cat = _classify_run_error(err_clean)
            _broadcast_ws({
                "type": "run_error",
                "conversation_id": canon,
                "run_id": "",
                "queue_id": item_id,
                "error": err_clean,
                "error_category": err_cat,
                "prompt": str(item.get("prompt") or ""),
                "attachments": list(item.get("attachments") or []),
                "model": str(item.get("model") or ""),
                "orchestrator_planner": q_orch_p,
                "orchestrator_executor": q_orch_e,
                "swarm_mode": bool(item.get("swarm_mode", False)),
                "queue": re_snap,
            })
        return res
    finally:
        with _CONV_QUEUES_LOCK:
            _DRAINING_CIDS.discard(canon)


# ---------------------------------------------------------------------------
# DeepSeek & DeepSeek Harness (DSH) Multi-Model Execution Engine
# ---------------------------------------------------------------------------

_DEEPSEEK_MODEL_SPECS: dict[str, dict[str, Any]] = {
    "deepseek-v4-pro-max": {"id": "deepseek-v4-pro-max", "wire_model": "deepseek-v4-pro", "effort": "max", "supports_vision": False, "context_window": 1048576},
    "deepseek-v4-pro-high": {"id": "deepseek-v4-pro-high", "wire_model": "deepseek-v4-pro", "effort": "high", "supports_vision": False, "context_window": 1048576},
    "deepseek-v4-pro-low": {"id": "deepseek-v4-pro-low", "wire_model": "deepseek-v4-pro", "effort": "low", "supports_vision": False, "context_window": 1048576},
    "deepseek-v4-pro-off": {"id": "deepseek-v4-pro-off", "wire_model": "deepseek-v4-pro", "effort": "off", "supports_vision": False, "context_window": 1048576},
    "deepseek-flash-max": {"id": "deepseek-flash-max", "wire_model": "deepseek-flash", "effort": "max", "supports_vision": True, "context_window": 1048576},
    "deepseek-flash-high": {"id": "deepseek-flash-high", "wire_model": "deepseek-flash", "effort": "high", "supports_vision": True, "context_window": 1048576},
    "deepseek-flash-low": {"id": "deepseek-flash-low", "wire_model": "deepseek-flash", "effort": "low", "supports_vision": True, "context_window": 1048576},
    "deepseek-flash-off": {"id": "deepseek-flash-off", "wire_model": "deepseek-flash", "effort": "off", "supports_vision": True, "context_window": 1048576},
}

_DEEPSEEK_MODEL_ALIASES: dict[str, str] = {
    "deepseek-v4-pro": "deepseek-v4-pro-high",
    "deepseek-flash": "deepseek-flash-high",
    "deepseek-v4-flash": "deepseek-flash-high",
    "deepseek-v4-flash-vision-exp": "deepseek-flash-high",
    "deepseek-reasoner": "deepseek-flash-high",
    "deepseek-chat": "deepseek-flash-off",
}

_DSH_LAUNCHER_CACHE_LOCK = threading.Lock()
_DSH_LAUNCHER_CACHE: dict[str, Any] = {"ts": 0.0, "cmd": [], "label": ""}
_DEEPSEEK_BALANCE_CACHE_LOCK = threading.Lock()
_DEEPSEEK_BALANCE_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_DEEPSEEK_TRANSCRIPT_WRITE_LOCK = threading.Lock()


def _is_deepseek_model(model_id: str) -> bool:
    return str(model_id or "").strip().lower().startswith("deepseek")


def _resolve_deepseek_model(model_id: str) -> dict[str, Any] | None:
    raw = str(model_id or "").strip().lower()
    if not raw.startswith("deepseek"):
        return None
    if raw in _DEEPSEEK_MODEL_SPECS:
        return dict(_DEEPSEEK_MODEL_SPECS[raw])
    aliased = _DEEPSEEK_MODEL_ALIASES.get(raw)
    if aliased and aliased in _DEEPSEEK_MODEL_SPECS:
        return dict(_DEEPSEEK_MODEL_SPECS[aliased])
    is_pro = "pro" in raw
    base = "deepseek-v4-pro" if is_pro else "deepseek-flash"
    effort = "high"
    if raw.endswith("-max"):
        effort = "max"
    elif raw.endswith("-low"):
        effort = "low"
    elif raw.endswith(("-off", "-none", "-chat")):
        effort = "off"
    elif raw.endswith(("-high", "-medium", "-thinking")):
        effort = "high"
    canon = f"{base}-{effort}"
    return dict(_DEEPSEEK_MODEL_SPECS.get(canon, _DEEPSEEK_MODEL_SPECS["deepseek-flash-high"]))


def _parse_dsh_credentials_api_key() -> str:
    cred_path = DSH_HOME / ".credentials.yaml"
    try:
        if not cred_path.is_file():
            return ""
        raw = cred_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    in_refs = False
    for ln in raw.splitlines():
        stripped = ln.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(ln) - len(ln.lstrip(" \t"))
        if indent == 0:
            in_refs = stripped.startswith("refs:")
            continue
        if in_refs:
            m = re.match(r"^DEEPSEEK_API_KEY\s*:\s*(.+)$", stripped)
            if m:
                val = m.group(1).strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                    val = val[1:-1].strip()
                if val and not val.startswith("#"):
                    return val
    return ""


def _resolve_deepseek_api_key() -> str:
    cfg = load_or_create_config()
    cfg_key = str(cfg.get("deepseek_api_key") or "").strip()
    if cfg_key:
        return cfg_key
    env_key = str(os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    if env_key:
        return env_key
    return _parse_dsh_credentials_api_key()


def _parse_dsh_dotenv() -> dict[str, str]:
    env_path = DSH_HOME / ".env"
    out: dict[str, str] = {}
    try:
        if not env_path.is_file():
            return out
        raw = env_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for ln in raw.splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1].strip()
        if k:
            out[k] = v
    return out


def _is_proxy_reachable(proxy_url: str, timeout: float = 0.12) -> bool:
    u = str(proxy_url or "").strip()
    if not u:
        return False
    try:
        pu = urllib.parse.urlparse(u if "://" in u else f"http://{u}")
        host = (pu.hostname or "").strip().lower()
        port = pu.port
        if not host:
            return False
        if host in ("127.0.0.1", "localhost", "::1"):
            if not port:
                return False
            with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
                return True
        return True
    except OSError:
        return False
    except Exception:
        return False


def _resolve_deepseek_proxy() -> str:
    dsh_env = _parse_dsh_dotenv()
    cands: list[str] = []
    for src in (dsh_env, os.environ):
        for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            v = str(src.get(k) or "").strip()
            if v and v not in cands:
                cands.append(v)
    for px in cands:
        if _is_proxy_reachable(px, timeout=0.12):
            return px
    for port in (7898, 7890, 7897, 10809):
        px = f"http://127.0.0.1:{port}"
        if _is_proxy_reachable(px, timeout=0.06):
            return px
    return ""


def _build_deepseek_openers() -> list[urllib.request.OpenerDirector]:
    openers: list[urllib.request.OpenerDirector] = []
    px = _resolve_deepseek_proxy()
    if px:
        openers.append(urllib.request.build_opener(urllib.request.ProxyHandler({"http": px, "https": px})))
    openers.append(_DIRECT_OPENER)
    return openers


def _sanitize_no_proxy_for_deepseek(raw_no_proxy: str) -> str:
    parts = [p.strip() for p in str(raw_no_proxy or "").split(",") if p.strip()]
    clean = [p for p in parts if "deepseek.com" not in p.lower()]
    for must in ("127.0.0.1", "localhost", "::1"):
        if must not in clean:
            clean.append(must)
    return ",".join(clean)


def _build_dsh_env(api_key: str, perm_mode: str) -> dict[str, str]:
    env = dict(os.environ)
    dsh_env = _parse_dsh_dotenv()
    for k, v in dsh_env.items():
        if not k:
            continue
        if k.upper() == "NO_PROXY":
            env[k] = _sanitize_no_proxy_for_deepseek(v)
        elif k.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            if _is_proxy_reachable(v, timeout=0.12):
                env[k] = v
        else:
            env.setdefault(k, v)
    px = _resolve_deepseek_proxy()
    if px:
        for pk in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            cur = str(env.get(pk) or "").strip()
            if not cur or not _is_proxy_reachable(cur, timeout=0.08):
                env[pk] = px
    env["NO_PROXY"] = _sanitize_no_proxy_for_deepseek(env.get("NO_PROXY") or env.get("no_proxy") or "")
    env["no_proxy"] = env["NO_PROXY"]
    if api_key:
        env["DEEPSEEK_API_KEY"] = api_key
    env["DSH_PERMISSION_MODE"] = "workspace-write" if perm_mode == "ask" else "danger-full-access"
    return env


def _find_node_bin() -> str:
    for name in ("node", "node.exe"):
        found = shutil.which(name)
        if found:
            return str(found)
    return ""


def _find_dsh_launcher(force: bool = False) -> tuple[list[str], str]:
    cfg = load_or_create_config()
    if str(os.environ.get("AGY_DSH_DISABLE") or "").strip().lower() in ("1", "true", "yes") or bool(cfg.get("dsh_disable", False)):
        return [], ""

    now = time.time()
    if not force:
        with _DSH_LAUNCHER_CACHE_LOCK:
            if (now - float(_DSH_LAUNCHER_CACHE.get("ts") or 0.0)) < 60.0:
                cached_cmd = list(_DSH_LAUNCHER_CACHE.get("cmd") or [])
                cached_lbl = str(_DSH_LAUNCHER_CACHE.get("label") or "")
                if not cached_cmd or pathlib.Path(cached_cmd[-1]).is_file():
                    return cached_cmd, cached_lbl

    cmd: list[str] = []
    label = ""
    node_bin = _find_node_bin()

    # 1. Explicit env AGY_DSH_BIN or mobile_config.json dsh_bin
    explicit = str(os.environ.get("AGY_DSH_BIN") or cfg.get("dsh_bin") or "").strip()
    if explicit:
        ep = pathlib.Path(explicit).expanduser()
        if ep.is_file():
            if ep.suffix.lower() in (".js", ".mjs", ".cjs"):
                if node_bin:
                    cmd, label = [node_bin, str(ep)], "dsh_acp"
            else:
                cmd, label = [str(ep)], "dsh_acp"

    # 2. System PATH (`dsh` / `dsh.exe` / `dsh.cmd`)
    if not cmd:
        for name in (("dsh.exe", "dsh.cmd", "dsh") if os.name == "nt" else ("dsh",)):
            found = shutil.which(name)
            if found:
                fp = pathlib.Path(found)
                if fp.suffix.lower() == ".cmd" and node_bin:
                    # Prefer direct node invocation of sibling node_modules/@deepseek-ai/dsh/lib/bin.js
                    sib = fp.parent / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
                    if sib.is_file():
                        cmd, label = [node_bin, str(sib)], "dsh_acp"
                        break
                cmd, label = [str(fp)], "dsh_acp"
                break

    # 3. Dynamic auto-discovery of `@deepseek-ai/dsh/lib/bin.js` in npm npx cache / global npm roots
    if not cmd and node_bin:
        cand_files: list[tuple[float, pathlib.Path]] = []
        search_patterns: list[tuple[pathlib.Path, str]] = []
        if os.name == "nt":
            la = str(os.environ.get("LOCALAPPDATA") or "").strip()
            ap = str(os.environ.get("APPDATA") or "").strip()
            if la:
                search_patterns.append((pathlib.Path(la) / "npm-cache" / "_npx", "*/node_modules/@deepseek-ai/dsh/lib/bin.js"))
            if ap:
                search_patterns.append((pathlib.Path(ap) / "npm" / "node_modules" / "@deepseek-ai" / "dsh" / "lib", "bin.js"))
            search_patterns.append((DSH_HOME / "node_modules" / "@deepseek-ai" / "dsh" / "lib", "bin.js"))
        else:
            search_patterns.extend([
                (HOME_DIR / ".npm" / "_npx", "*/node_modules/@deepseek-ai/dsh/lib/bin.js"),
                (DSH_HOME / "node_modules" / "@deepseek-ai" / "dsh" / "lib", "bin.js"),
                (pathlib.Path("/usr/local/lib/node_modules/@deepseek-ai/dsh/lib"), "bin.js"),
                (pathlib.Path("/opt/homebrew/lib/node_modules/@deepseek-ai/dsh/lib"), "bin.js"),
                (HOME_DIR / ".nvm" / "versions" / "node", "*/lib/node_modules/@deepseek-ai/dsh/lib/bin.js"),
            ])
        for base_dir, pattern in search_patterns:
            try:
                if not base_dir.is_dir():
                    continue
                for hit in base_dir.glob(pattern):
                    if hit.is_file():
                        cand_files.append((hit.stat().st_mtime, hit))
            except OSError:
                continue
        if cand_files:
            cand_files.sort(key=lambda item: item[0], reverse=True)
            cmd, label = [node_bin, str(cand_files[0][1])], "dsh_acp"

    with _DSH_LAUNCHER_CACHE_LOCK:
        _DSH_LAUNCHER_CACHE["ts"] = now
        _DSH_LAUNCHER_CACHE["cmd"] = list(cmd)
        _DSH_LAUNCHER_CACHE["label"] = label
    return cmd, label


def _get_deepseek_engine_status() -> tuple[bool, str]:
    api_key = _resolve_deepseek_api_key()
    if not api_key:
        return False, "none"
    launcher, _ = _find_dsh_launcher()
    return True, ("dsh_acp" if launcher else "direct_api")


def _ensure_dsh_acp_patch_file() -> pathlib.Path:
    DEEPSEEK_BRAIN.mkdir(parents=True, exist_ok=True)
    patch_path = DEEPSEEK_BRAIN / ".dsh_acp_patch.yml"
    desired = "- id: acp\n  config:\n    provider: deepseek-official\n    model: deepseek-flash\n"
    try:
        cur = patch_path.read_text(encoding="utf-8", errors="replace") if patch_path.is_file() else ""
        if cur != desired:
            patch_path.write_text(desired, encoding="utf-8")
    except OSError:
        pass
    return patch_path


def _deepseek_conv_dir(cid: str) -> pathlib.Path:
    return DEEPSEEK_BRAIN / cid


def _deepseek_transcript_path(cid: str) -> pathlib.Path:
    return DEEPSEEK_BRAIN / cid / ".system_generated" / "logs" / "transcript.jsonl"


def _load_deepseek_meta(cid: str) -> dict[str, Any]:
    if not _is_valid_cid(cid):
        return {}
    mp = _deepseek_conv_dir(cid) / "deepseek_meta.json"
    return _read_json_file_safe(mp)


def _save_deepseek_meta(cid: str, meta: dict[str, Any]) -> None:
    if not _is_valid_cid(cid):
        return
    cdir = _deepseek_conv_dir(cid)
    cdir.mkdir(parents=True, exist_ok=True)
    mp = cdir / "deepseek_meta.json"
    tmp = cdir / f".deepseek_meta.json.tmp.{secrets.token_hex(4)}"
    try:
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, mp)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _append_deepseek_turn_to_transcript(
    cid: str,
    user_prompt: str,
    att_paths: list[pathlib.Path],
    model_id: str,
    assistant_text: str,
    thinking_text: str,
    tool_calls: list[dict[str, Any]],
    usage: dict[str, Any],
    engine: str,
    user_time_iso: str,
    assistant_time_iso: str,
    *,
    interrupted: bool = False,
) -> None:
    global _USAGE_GLOBAL_CACHE
    if not _is_valid_cid(cid):
        return
    tf = _deepseek_transcript_path(cid)
    tf.parent.mkdir(parents=True, exist_ok=True)

    user_parts: list[str] = []
    if att_paths:
        att_lines = "\n".join(f"- {ap.as_posix()}" for ap in att_paths)
        user_parts.append(f"【用户从手机上传的无损原始文件/原图（未经压缩，请直接调用 read_file 查看原文件）】\n{att_lines}")
    if user_prompt.strip():
        user_parts.append(user_prompt.strip())
    user_content = "\n\n".join(user_parts).strip()

    media_list = []
    for ap in att_paths:
        ext = ap.suffix.lower()
        mime = _PREVIEW_IMAGE_MIMES.get(ext) or (mimetypes.guess_type(ap.as_posix())[0] or "application/octet-stream")
        media_list.append({"uri": ap.as_posix(), "mime_type": mime})

    in_t = max(0, int(usage.get("input_tokens") or 0))
    ca_t = max(0, int(usage.get("cache_read_tokens") or 0))
    out_t = max(0, int(usage.get("output_tokens") or 0))
    th_t = max(0, int(usage.get("thinking_tokens") or 0))

    with _DEEPSEEK_TRANSCRIPT_WRITE_LOCK:
        next_idx = 1
        if tf.is_file():
            try:
                with tf.open("r", encoding="utf-8", errors="replace") as fh:
                    for ln in fh:
                        if ln.strip():
                            next_idx += 1
            except OSError:
                pass
        u_step: dict[str, Any] = {
            "step_index": next_idx,
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "created_at": user_time_iso,
            "content": user_content,
            "provider": "deepseek",
        }
        if media_list:
            u_step["media"] = media_list

        a_step: dict[str, Any] = {
            "step_index": next_idx + 1,
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": assistant_time_iso,
            "model": model_id,
            "content": assistant_text,
            "thinking": thinking_text,
            "input_tokens": in_t,
            "cache_read_tokens": ca_t,
            "output_tokens": out_t,
            "thinking_tokens": th_t,
            "provider": "deepseek",
            "engine": engine,
        }
        if tool_calls:
            a_step["tool_calls"] = tool_calls
        if interrupted:
            a_step["interrupted"] = True

        lines_to_write = json.dumps(u_step, ensure_ascii=False) + "\n" + json.dumps(a_step, ensure_ascii=False) + "\n"
        with tf.open("a", encoding="utf-8") as fh:
            fh.write(lines_to_write)

    with _USAGE_GLOBAL_CACHE_LOCK:
        _USAGE_GLOBAL_CACHE = None
    with _DEEPSEEK_BALANCE_CACHE_LOCK:
        _DEEPSEEK_BALANCE_CACHE["ts"] = 0.0


def _truncate_deepseek_transcript_from(
    cid: str,
    cut_user_msg: dict[str, Any] | None,
    cut_after_iso: str = "",
    truncate_all: bool = False,
) -> tuple[bool, int]:
    if not _is_valid_cid(cid):
        return False, 0
    tf = _deepseek_transcript_path(cid)
    if not tf.is_file():
        return False, 0
    with _DEEPSEEK_TRANSCRIPT_WRITE_LOCK:
        try:
            raw_lines = [ln for ln in tf.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        except OSError:
            return False, 0
        if not raw_lines:
            return False, 0
        cut_line_idx: int | None = 0 if truncate_all else None
        if cut_line_idx is None:
            parsed: list[dict[str, Any]] = []
            for ln in raw_lines:
                try:
                    o = json.loads(ln)
                except Exception:
                    o = {}
                parsed.append(o if isinstance(o, dict) else {})
            target_time = str((cut_user_msg or {}).get("time") or "").strip()
            target_sha = _msg_text_sha16(str((cut_user_msg or {}).get("text") or ""))

            def _norm_ds_u_text(st: dict[str, Any]) -> str:
                raw_u = str(st.get("content") or "")
                atts = _extract_user_attachments(raw_u, st.get("media"))
                return _clean_user_text(raw_u, strip_att_note=bool(atts))

            for i in range(len(parsed) - 1, -1, -1):
                st = parsed[i]
                if st.get("type") == "USER_INPUT" and st.get("source") == "USER_EXPLICIT":
                    st_time = str(st.get("created_at") or "").strip()
                    if target_time and st_time == target_time and _msg_text_sha16(_norm_ds_u_text(st)) == target_sha:
                        cut_line_idx = i
                        break
            if cut_line_idx is None and cut_user_msg is not None:
                for i in range(len(parsed) - 1, -1, -1):
                    st = parsed[i]
                    if st.get("type") == "USER_INPUT" and st.get("source") == "USER_EXPLICIT":
                        if _msg_text_sha16(_norm_ds_u_text(st)) == target_sha:
                            cut_line_idx = i
                            break
            if cut_line_idx is None and cut_after_iso:
                cut_ts = _parse_iso_ts(cut_after_iso)
                if cut_ts > 0.0:
                    for i, st in enumerate(parsed):
                        st_ts = _parse_iso_ts(str(st.get("created_at") or "").strip())
                        if st_ts >= cut_ts:
                            cut_line_idx = i
                            break
            if cut_line_idx is None:
                return False, 0

        keep_lines = raw_lines[:cut_line_idx]
        removed_count = len(raw_lines) - len(keep_lines)
        if removed_count <= 0:
            return False, 0
        ts_tag = int(time.time())
        try:
            tf.with_name(f"transcript.jsonl.bak.{ts_tag}").write_bytes(tf.read_bytes())
            tmp = tf.with_name(f".transcript.jsonl.tmp.{ts_tag}")
            tmp.write_text(("\n".join(keep_lines) + "\n") if keep_lines else "", encoding="utf-8")
            os.replace(tmp, tf)
        except OSError:
            return False, 0

    # Reset bound DSH session id so next turn seeds cleanly from the truncated history
    meta = _load_deepseek_meta(cid)
    if meta:
        meta["dsh_session_id"] = ""
        meta["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        _save_deepseek_meta(cid, meta)
    return True, removed_count


def _decompress_zstd_bytes(raw_bytes: bytes) -> bytes:
    if not raw_bytes:
        return b""
    try:
        from compression import zstd as _stdlib_zstd  # type: ignore

        return _stdlib_zstd.decompress(raw_bytes)
    except Exception:
        pass
    try:
        import zstandard as _zstd_pkg  # type: ignore

        dctx = _zstd_pkg.ZstdDecompressor()
        with dctx.stream_reader(raw_bytes) as reader:
            return reader.read()
    except Exception:
        return b""


def _read_dsh_session_latest_usage(dsh_sid: str) -> dict[str, int]:
    """Read exact token usage of the latest assistant message from `~/.dsh/sessions/**/<sid>/session.v4.jsonl.zstd`."""
    sid = str(dsh_sid or "").strip()
    if not sid or not _is_valid_cid(sid):
        return {}
    sess_root = DSH_HOME / "sessions"
    if not sess_root.is_dir():
        return {}
    target_file: pathlib.Path | None = None
    try:
        for cand in sess_root.glob(f"*/{sid}/session.v4.jsonl.zstd"):
            if cand.is_file():
                target_file = cand
                break
    except OSError:
        return {}
    if target_file is None:
        return {}
    try:
        raw = _decompress_zstd_bytes(target_file.read_bytes())
        if not raw:
            return {}
        text = raw.decode("utf-8", errors="replace")
    except Exception:
        return {}
    in_sum = 0
    ca_sum = 0
    out_sum = 0
    last_in = 0
    last_ca = 0
    last_out = 0
    last_user_idx = -1
    lines = text.splitlines()
    for idx, ln in enumerate(lines):
        if '"user/message"' in ln:
            last_user_idx = idx
    scan_lines = lines[last_user_idx + 1 :] if last_user_idx >= 0 else lines[-40:]
    for ln in scan_lines:
        if '"assistant/message"' not in ln or '"usage"' not in ln:
            continue
        try:
            obj = json.loads(ln)
        except Exception:
            continue
        if not isinstance(obj, dict) or obj.get("type") != "assistant/message":
            continue
        u = (obj.get("data") or {}).get("usage")
        if not isinstance(u, dict):
            continue
        it = max(0, int(u.get("inputTokens") or 0))
        ct = max(0, int(u.get("cacheReadTokens") or 0))
        ot = max(0, int(u.get("outputTokens") or 0))
        if it > 0 or ct > 0 or ot > 0:
            in_sum += it
            ca_sum += ct
            out_sum += ot
            last_in, last_ca, last_out = it, ct, ot
    if last_in > 0 or last_ca > 0 or last_out > 0:
        return {
            "input_tokens": last_in,
            "cache_read_tokens": last_ca,
            "output_tokens": out_sum,
            "turn_input_sum": in_sum,
            "turn_cache_sum": ca_sum,
        }
    return {}


def _encode_image_for_deepseek(p: pathlib.Path, max_bytes: int = 15 * 1024 * 1024) -> tuple[str, str] | None:
    ext = p.suffix.lower()
    mime_map = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".jfif": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
    }
    mime = mime_map.get(ext)
    if not mime:
        return None
    try:
        st = p.stat()
        if st.st_size <= 0 or st.st_size > max_bytes:
            return None
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return mime, b64
    except OSError:
        return None


def _build_deepseek_history_bridge(cid: str, max_turns: int = 12, max_chars: int = 12000) -> str:
    if not _is_valid_cid(cid):
        return ""
    detail = load_conversation_detail(cid, _apply_revert_filter=True)
    msgs = [m for m in (detail.get("messages") or []) if str(m.get("text") or "").strip()]
    if not msgs:
        return ""
    recent = msgs[-max_turns:]
    header = "【以下是本会话此前的历史上下文，请衔接继续回复用户的最新指令】"
    footer = "【历史上下文结束，以下是用户最新指令】"
    budget = max(400, max_chars - len(header) - len(footer) - 8)
    lines: list[str] = []
    used = 0
    for m in reversed(recent):
        line = _format_bridge_msg_line(m, 2000)
        if not line:
            continue
        add_len = len(line) + (1 if lines else 0)
        if used + add_len > budget:
            if not lines:
                lines.append(line[: max(120, budget - 1)] + "…")
            break
        lines.append(line)
        used += add_len
    if not lines:
        return ""
    lines.reverse()
    return f"{header}\n" + "\n".join(lines) + f"\n{footer}"


def _build_deepseek_api_messages(
    cid: str,
    prompt: str,
    valid_att_paths: list[pathlib.Path],
    supports_vision: bool,
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "You are DeepSeek, a helpful, concise, and accurate AI assistant."},
    ]
    if cid and _is_valid_cid(cid):
        detail = load_conversation_detail(cid, _apply_revert_filter=True)
        hist = detail.get("messages") or []
        budget = 160000
        selected: list[dict[str, str]] = []
        used = 0
        for m in reversed(hist[-40:]):
            role = "user" if m.get("role") == "user" else "assistant"
            txt = str(m.get("text") or "").strip()
            if not txt:
                continue
            if len(txt) > 16000:
                txt = txt[:16000] + "\n…[truncated]"
            if used + len(txt) > budget:
                break
            selected.append({"role": role, "content": txt})
            used += len(txt)
        selected.reverse()
        messages.extend(selected)

    text_parts: list[str] = []
    image_blocks: list[dict[str, Any]] = []
    non_vision_img_names: list[str] = []

    for ap in valid_att_paths:
        ext = ap.suffix.lower()
        if ext in _IMAGE_EXTS:
            if supports_vision:
                enc = _encode_image_for_deepseek(ap)
                if enc is not None:
                    mime, b64 = enc
                    image_blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
                    continue
            non_vision_img_names.append(ap.name)
        else:
            # Inline small UTF-8 text attachments for direct API mode
            try:
                st = ap.stat()
                if 0 < st.st_size <= 65536:
                    raw_b = ap.read_bytes()
                    if b"\x00" not in raw_b[:512]:
                        txt_body = raw_b.decode("utf-8", errors="replace")
                        text_parts.append(f"[Attached file: {ap.name}]\n```\n{txt_body}\n```")
                        continue
            except OSError:
                pass
            text_parts.append(f"[Attached file path: {ap.as_posix()}]")

    if non_vision_img_names and not supports_vision:
        text_parts.append(
            f"[提示：用户附带了图片 {', '.join(non_vision_img_names)}，但当前模型 DeepSeek V4 Pro 仅支持纯文本输入；"
            "如需识图请切换为 DeepSeek V4.1 Flash。]"
        )
    if prompt.strip():
        text_parts.append(prompt.strip())

    combined_text = "\n\n".join(text_parts).strip() or "请查看以上附件。"
    if image_blocks:
        content_blocks: list[dict[str, Any]] = [{"type": "text", "text": combined_text}, *image_blocks]
        messages.append({"role": "user", "content": content_blocks})
    else:
        messages.append({"role": "user", "content": combined_text})
    return messages


def _start_dsh_acp_run(
    launcher_cmd: list[str],
    api_key: str,
    ds_spec: dict[str, Any],
    eff_perm_mode: str,
    disp_cid: str,
    is_new: bool,
    prompt: str,
    valid_att_paths: list[pathlib.Path],
    att_metas: list[dict[str, Any]],
    queue_id: str = "",
    trigger_mode: str = "normal",
) -> dict[str, Any] | None:
    """Launch a live interactive DeepSeek Harness (`dsh acp`) subprocess with tools, thinking, vision & permissions."""
    patch_file = _ensure_dsh_acp_patch_file()
    acp_cmd = [*launcher_cmd, "acp", "--patch", str(patch_file)]
    run_cwd = str(WORKSPACE_ROOT)

    try:
        proc = subprocess.Popen(
            acp_cmd,
            cwd=run_cwd,
            env=_build_dsh_env(api_key, eff_perm_mode),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=_NO_WINDOW,
        )
    except Exception:
        return None

    write_lock = threading.Lock()
    rpc_lock = threading.Lock()
    rpc_seq = 0
    rpc_pending: dict[int, queue.Queue[dict[str, Any]]] = {}
    run_id = uuid.uuid4().hex[:10]
    delta_coalescer = _DeltaCoalescer(run_id)
    stderr_lines: collections.deque[str] = collections.deque(maxlen=40)
    tool_idx_by_id: dict[str, int] = {}
    raw_tool_calls: list[dict[str, Any]] = []
    raw_tool_idx_by_id: dict[str, int] = {}

    eff_model = str(ds_spec["id"])
    wire_model = str(ds_spec["wire_model"])
    effort = str(ds_spec["effort"])
    supports_vision = bool(ds_spec.get("supports_vision", False))

    started_ts = time.time()
    started_iso = datetime.fromtimestamp(started_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    display_text = prompt.strip()
    img_metas = [dict(a) for a in att_metas if isinstance(a, dict) and a.get("is_image")]

    run_rec: dict[str, Any] = {
        "run_id": run_id,
        "queue_id": str(queue_id or ""),
        "trigger_mode": str(trigger_mode or "normal"),
        "cid": disp_cid,
        "display_cid": disp_cid,
        # Keep `proc` None so cancel sends session/cancel -> worker calls session/close (releases Win32 semaphore!)
        "proc": None,
        "dsh_proc": proc,
        "dsh_session_id": "",
        "prompt": prompt,
        "display_text": display_text,
        "attachments": att_metas,
        "images": img_metas,
        "model": eff_model,
        "provider": "deepseek",
        "engine": "dsh_acp",
        "permission_mode": eff_perm_mode,
        "swarm_mode": False,
        "tools": [],
        "chunks": [],
        "thinking_chunks": [],
        "usage_update": None,
        "running": True,
        "canceled": False,
        "cancel_reason": "",
        "timeout_kind": "",
        "timeout_reason": "",
        "started_at": started_ts,
        "started_at_iso": started_iso,
        "stderr": "",
        "acp": True,
    }
    activity_mon = _RunActivityMonitor(
        run_rec=run_rec,
        run_id=run_id,
        is_swarm=False,
        disk_probe_fn=lambda: _probe_run_disk_activity_sig(run_rec),
        pending_interaction_fn=lambda: _has_pending_interaction_for_run(run_id),
    )

    def _acp_send_raw(payload: dict[str, Any]) -> bool:
        if proc.poll() is not None or proc.stdin is None:
            return False
        raw_ln = json.dumps(payload, ensure_ascii=False) + "\n"
        try:
            with write_lock:
                proc.stdin.write(raw_ln)
                proc.stdin.flush()
            return True
        except Exception:
            return False

    def _acp_rpc(
        method: str,
        params: dict[str, Any],
        timeout: float = 30.0,
        activity_monitor: _RunActivityMonitor | None = None,
    ) -> dict[str, Any]:
        nonlocal rpc_seq
        with rpc_lock:
            rpc_seq += 1
            rid = rpc_seq
            q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=4)
            rpc_pending[rid] = q
        try:
            if not _acp_send_raw({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}):
                return {"error": {"code": -32000, "message": "failed to write DSH ACP stdin"}}
            if activity_monitor is None:
                try:
                    return q.get(timeout=timeout)
                except queue.Empty:
                    return {"error": {"code": -32001, "message": f"DSH ACP timeout after {timeout:.0f}s ({method})"}}
            poll_sec = max(0.05, min(float(AGY_RUN_WATCHDOG_POLL_SEC), 5.0))
            while True:
                try:
                    return q.get(timeout=poll_sec)
                except queue.Empty:
                    if run_rec.get("canceled") or proc.poll() is not None:
                        try:
                            return q.get(timeout=0.5)
                        except queue.Empty:
                            return {"error": {"code": -32000, "message": "DSH ACP process exited"}}
                    t_kind, t_reason = activity_monitor.check()
                    if t_kind:
                        run_rec["timeout_kind"] = t_kind
                        run_rec["timeout_reason"] = t_reason
                        sid_cur = str(run_rec.get("dsh_session_id") or "").strip()
                        if sid_cur:
                            _acp_send_raw({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid_cur}})
                        return {"error": {"code": -32001, "message": t_reason}}
        finally:
            rpc_pending.pop(rid, None)

    def _dsh_cancel() -> None:
        _cancel_pending_interactions_for_run(run_id, reason="cancelled")
        sid_cur = str(run_rec.get("dsh_session_id") or "").strip()
        if sid_cur:
            _acp_send_raw({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid_cur}})

        def _watchdog() -> None:
            try:
                proc.wait(timeout=6.0)
            except Exception:
                _terminate_proc_safely(proc)

        threading.Thread(target=_watchdog, name=f"dsh-cancel-wd-{run_id}", daemon=True).start()

    run_rec["acp_cancel"] = _dsh_cancel

    def _wait_perm_and_reply(raw_req_id: Any, ix_rec: dict[str, Any]) -> None:
        ix_id = str(ix_rec.get("id") or "")
        evt: threading.Event = ix_rec["_event"]
        timed_out = not evt.wait(timeout=600.0)
        res = ix_rec.get("_resolution") if isinstance(ix_rec.get("_resolution"), dict) else None
        with _PENDING_INTERACTIONS_LOCK:
            _PENDING_INTERACTIONS.pop(ix_id, None)
            if timed_out and ix_rec.get("status") == "pending":
                ix_rec["status"] = "cancelled"
                ix_rec["decision"] = "timeout"
        if timed_out:
            _broadcast_ws({
                "type": "run_interaction_resolved",
                "conversation_id": disp_cid,
                "run_id": run_id,
                "interaction_id": ix_id,
                "kind": "permission",
                "status": "cancelled",
                "decision": "timeout",
                "option_id": "",
            })
        if res and not res.get("cancelled") and res.get("option_id"):
            _acp_send_raw({
                "jsonrpc": "2.0",
                "id": raw_req_id,
                "result": {"outcome": {"outcome": "selected", "optionId": str(res["option_id"])}},
            })
        else:
            _acp_send_raw({
                "jsonrpc": "2.0",
                "id": raw_req_id,
                "result": {"outcome": {"outcome": "cancelled"}},
            })

    def _handle_server_request(msg: dict[str, Any]) -> None:
        raw_req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if "permission" in method.lower():
            tc = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
            raw_opts = params.get("options") if isinstance(params.get("options"), list) else []
            norm_opts: list[dict[str, str]] = []
            for o in raw_opts:
                if isinstance(o, dict) and o.get("optionId"):
                    norm_opts.append({
                        "option_id": str(o.get("optionId") or ""),
                        "name": str(o.get("name") or o.get("optionId") or ""),
                        "kind": str(o.get("kind") or "allow_once"),
                    })
            if not norm_opts:
                norm_opts = [
                    {"option_id": "allow-once", "name": "Allow once", "kind": "allow_once"},
                    {"option_id": "reject-once", "name": "Reject", "kind": "reject_once"},
                ]
            tname, tkind, title, cmd_preview, desc = _extract_acp_perm_details(tc, params)
            ix_id = f"int_{secrets.token_hex(6)}"
            ix_rec: dict[str, Any] = {
                "id": ix_id,
                "kind": "permission",
                "run_id": run_id,
                "conversation_id": disp_cid,
                "cli_cid": disp_cid,
                "desktop_cid": "",
                "live": True,
                "status": "pending",
                "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "tool_name": tname,
                "tool_kind": tkind,
                "title": title,
                "command": cmd_preview,
                "description": desc,
                "options": norm_opts,
                "questions": [],
                "decision": "",
                "option_id": "",
                "answered_at": "",
                "_event": threading.Event(),
                "_resolution": None,
            }
            with _PENDING_INTERACTIONS_LOCK:
                _PENDING_INTERACTIONS[ix_id] = ix_rec
            delta_coalescer.flush()
            _broadcast_ws({
                "type": "run_interaction",
                "conversation_id": disp_cid,
                "run_id": run_id,
                "interaction": _serialize_interaction(ix_rec),
            })
            threading.Thread(
                target=_wait_perm_and_reply,
                args=(raw_req_id, ix_rec),
                name=f"dsh-perm-{ix_id}",
                daemon=True,
            ).start()
            return
        _acp_send_raw({
            "jsonrpc": "2.0",
            "id": raw_req_id,
            "error": {"code": -32601, "message": f"Unsupported method {method}"},
        })

    def _stderr_reader() -> None:
        try:
            if proc.stderr is not None:
                for ln in proc.stderr:
                    s = ln.strip()
                    if s:
                        activity_mon.touch()
                        stderr_lines.append(s[:300])
        except Exception:
            pass

    def _stdout_reader() -> None:
        try:
            if proc.stdout is None:
                return
            for raw_ln in proc.stdout:
                activity_mon.touch()
                s_ln = raw_ln.strip()
                if not s_ln or not s_ln.startswith("{"):
                    continue
                try:
                    msg = json.loads(s_ln)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "method" in msg and "id" in msg:
                    _handle_server_request(msg)
                    continue
                if "id" in msg and msg["id"] is not None:
                    try:
                        rid_i = int(msg["id"])
                    except Exception:
                        rid_i = -1
                    q = rpc_pending.get(rid_i)
                    if q is not None:
                        try:
                            q.put_nowait(msg)
                        except Exception:
                            pass
                    continue
                if msg.get("method") == "session/update":
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    upd = params.get("update") if isinstance(params.get("update"), dict) else {}
                    ukind = str(upd.get("sessionUpdate") or "")
                    if ukind == "agent_thought_chunk":
                        content = upd.get("content") if isinstance(upd.get("content"), dict) else {}
                        th_delta = str(content.get("text") or "")
                        if th_delta:
                            th_len = _record_live_thinking_delta(run_rec, th_delta)
                            _broadcast_ws({
                                "type": "run_thinking",
                                "conversation_id": disp_cid,
                                "run_id": run_id,
                                "delta": th_delta,
                                "thinking_len": th_len,
                            })
                    elif ukind == "agent_message_chunk":
                        _close_live_thinking_step(run_rec)
                        content = upd.get("content") if isinstance(upd.get("content"), dict) else {}
                        delta = str(content.get("text") or "")
                        if delta:
                            run_rec["chunks"].append(delta)
                            delta_coalescer.push(disp_cid, delta)
                    elif ukind in ("tool_call", "tool_call_update"):
                        tc_id = str(upd.get("toolCallId") or "").strip()
                        raw_st = str(upd.get("status") or "").lower()
                        if raw_st == "completed":
                            tstate = "DONE"
                        elif raw_st in ("failed", "cancelled", "rejected", "error"):
                            tstate = "REJECTED" if raw_st == "rejected" else "DONE"
                        else:
                            tstate = "ACTIVE"
                        prev_item: dict[str, Any] | None = None
                        if tc_id and tc_id in tool_idx_by_id:
                            cand_i = tool_idx_by_id[tc_id]
                            if 0 <= cand_i < len(run_rec["tools"]):
                                prev_item = run_rec["tools"][cand_i]
                        # DSH ACP puts tool name in `title` (not `name`) and input args in `rawInput`
                        tname = str(upd.get("title") or upd.get("name") or (prev_item.get("name") if prev_item else "") or "").strip()
                        targs = upd.get("rawInput") if isinstance(upd.get("rawInput"), dict) else (
                            upd.get("args") if isinstance(upd.get("args"), dict) else {}
                        )
                        if tname:
                            now_iso_t = _utc_now_iso_ms()
                            raw_out = upd.get("rawOutput") if "rawOutput" in upd else upd.get("content")
                            tool_item = _enrich_tool_item(
                                tname,
                                targs,
                                call_id=tc_id,
                                state=tstate,
                                raw_output=raw_out,
                                step_status=raw_st or tstate,
                                started_at=(prev_item.get("started_at") if prev_item else "") or now_iso_t,
                                completed_at=now_iso_t if tstate != "ACTIVE" else "",
                                locations=upd.get("locations") if isinstance(upd.get("locations"), list) else None,
                                title_hint=str(upd.get("title") or ""),
                                kind_hint=str(upd.get("kind") or ""),
                                has_later_turn=(tstate != "ACTIVE"),
                                prev_item=prev_item,
                            )
                            idx_t, changed_tool = _upsert_tool_item(
                                run_rec["tools"],
                                tool_item,
                                tool_idx_by_id=tool_idx_by_id,
                                fallback_prefix="dsh",
                            )
                            eff_cid_dsh = str(run_rec["tools"][idx_t].get("call_id") or tc_id or "")
                            _close_live_thinking_step(run_rec, eff_cid_dsh)
                            if tc_id and tc_id in raw_tool_idx_by_id:
                                if targs:
                                    raw_tool_calls[raw_tool_idx_by_id[tc_id]]["args"] = targs
                            else:
                                r_idx = len(raw_tool_calls)
                                raw_tool_calls.append({
                                    "call_id": eff_cid_dsh,
                                    "name": str(run_rec["tools"][idx_t].get("name") or tname),
                                    "args": targs if isinstance(targs, dict) else {},
                                })
                                if tc_id:
                                    raw_tool_idx_by_id[tc_id] = r_idx
                            if changed_tool:
                                delta_coalescer.flush()
                                _broadcast_ws({
                                    "type": "run_tool",
                                    "conversation_id": disp_cid,
                                    "run_id": run_id,
                                    "tool": run_rec["tools"][idx_t],
                                })
                    elif ukind == "usage_update":
                        u_used = _safe_int(upd.get("used"), 0)
                        u_size = _safe_int(upd.get("size"), 1048576)
                        if u_used > 0:
                            run_rec["usage_update"] = {"used": u_used, "size": u_size or 1048576}
        except Exception:
            pass
        finally:
            run_rec["stderr"] = "\n".join(stderr_lines)
            for q in list(rpc_pending.values()):
                try:
                    q.put_nowait({"error": {"code": -32000, "message": "DSH ACP process exited unexpectedly"}})
                except Exception:
                    pass

    threading.Thread(target=_stderr_reader, name=f"dsh-err-{run_id}", daemon=True).start()
    threading.Thread(target=_stdout_reader, name=f"dsh-out-{run_id}", daemon=True).start()

    init_resp = _acp_rpc(
        "initialize",
        {
            "protocolVersion": 1,
            "clientCapabilities": {},
            "clientInfo": {"name": "antigravity-mobile", "version": APP_VERSION},
        },
        timeout=30.0,
    )
    if not isinstance(init_resp, dict) or "error" in init_resp:
        _terminate_proc_safely(proc)
        return None

    meta = _load_deepseek_meta(disp_cid)
    prev_dsh_sid = str(meta.get("dsh_session_id") or "").strip()
    prev_dsh_cwd = str(meta.get("dsh_cwd") or "").strip()
    needs_history_bridge = False

    sess_params = {"cwd": run_cwd, "mcpServers": []}
    sess_resp: dict[str, Any] | None = None
    if prev_dsh_sid and prev_dsh_cwd == run_cwd:
        sess_resp = _acp_rpc("session/resume", {"sessionId": prev_dsh_sid, **sess_params}, timeout=25.0)
        if not isinstance(sess_resp, dict) or "error" in sess_resp or not isinstance(sess_resp.get("result"), dict):
            sess_resp = None
    if sess_resp is None:
        sess_resp = _acp_rpc("session/new", sess_params, timeout=25.0)
        if not is_new:
            needs_history_bridge = True

    if not isinstance(sess_resp, dict) or "error" in sess_resp or not isinstance(sess_resp.get("result"), dict):
        _terminate_proc_safely(proc)
        return None

    bound_dsh_sid = str(sess_resp["result"].get("sessionId") or prev_dsh_sid).strip()
    if not bound_dsh_sid:
        _terminate_proc_safely(proc)
        return None
    run_rec["dsh_session_id"] = bound_dsh_sid

    # CRITICAL: DSH ACP uses session/set_config_option with compact JSON (no space after comma)
    model_opt_val = json.dumps(["deepseek-official", wire_model], separators=(",", ":"))
    set_m = _acp_rpc(
        "session/set_config_option",
        {"sessionId": bound_dsh_sid, "configId": "model", "value": model_opt_val},
        timeout=15.0,
    )
    if not isinstance(set_m, dict) or "error" in set_m:
        try:
            _acp_rpc("session/close", {"sessionId": bound_dsh_sid}, timeout=4.0)
        except Exception:
            pass
        _terminate_proc_safely(proc)
        return None

    _acp_rpc(
        "session/set_config_option",
        {"sessionId": bound_dsh_sid, "configId": "reasoning_effort", "value": effort},
        timeout=15.0,
    )

    # Persist session metadata and register standalone mobile cid
    meta_out = dict(meta) if isinstance(meta, dict) else {}
    meta_out.update({
        "cid": disp_cid,
        "provider": "deepseek",
        "dsh_session_id": bound_dsh_sid,
        "dsh_cwd": run_cwd,
        "model": eff_model,
        "updated_at": started_iso,
    })
    if not meta_out.get("created_at"):
        meta_out["created_at"] = started_iso
    if not meta_out.get("title") and display_text:
        meta_out["title"] = display_text.splitlines()[0].strip()[:48]
    _save_deepseek_meta(disp_cid, meta_out)
    if is_new:
        register_mobile_own_cid(disp_cid)

    # Build prompt content blocks (text + optional native image blocks for deepseek-flash)
    text_parts: list[str] = []
    if needs_history_bridge:
        bridge = _build_deepseek_history_bridge(disp_cid)
        if bridge:
            text_parts.append(bridge)
    non_img_paths: list[str] = []
    non_vision_imgs: list[str] = []
    image_blocks: list[dict[str, Any]] = []
    for ap in valid_att_paths:
        if ap.suffix.lower() in _IMAGE_EXTS:
            if supports_vision:
                enc = _encode_image_for_deepseek(ap)
                if enc is not None:
                    image_blocks.append({"type": "image", "mimeType": enc[0], "data": enc[1]})
                    continue
            non_vision_imgs.append(ap.as_posix())
        else:
            non_img_paths.append(ap.as_posix())
    if non_img_paths:
        text_parts.append("【用户上传的本地文件路径（可直接读取）】\n" + "\n".join(f"- {p}" for p in non_img_paths))
    if non_vision_imgs:
        if not supports_vision:
            text_parts.append(
                "【提示：用户附带了以下图片，但当前模型 DeepSeek V4 Pro 仅支持纯文本（如需识图请切换 DeepSeek V4.1 Flash）】\n"
                + "\n".join(f"- {p}" for p in non_vision_imgs)
            )
        else:
            text_parts.append("【用户上传的图片路径】\n" + "\n".join(f"- {p}" for p in non_vision_imgs))
    if display_text:
        text_parts.append(display_text)
    prompt_text = "\n\n".join(text_parts).strip() or "请查看以上附件。"
    prompt_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}, *image_blocks]

    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUNS[disp_cid] = run_rec

    start_q_snap = get_conv_queue_snapshot(disp_cid)
    _broadcast_ws({
        "type": "run_init" if is_new else "run_start",
        "conversation_id": disp_cid,
        "run_id": run_id,
        "queue_id": str(queue_id or ""),
        "mode": str(trigger_mode or "normal"),
        "prompt": prompt,
        "display_text": display_text,
        "attachments": att_metas,
        "images": img_metas,
        "swarm_mode": False,
        "model": eff_model,
        "provider": "deepseek",
        "engine": "dsh_acp",
        "timestamp": started_iso,
        "queue": start_q_snap,
    })

    def _dsh_prompt_worker() -> None:
        prompt_err = ""
        activity_mon.touch()
        try:
            pr = _acp_rpc(
                "session/prompt",
                {"sessionId": bound_dsh_sid, "prompt": prompt_blocks},
                activity_monitor=activity_mon,
            )
            if isinstance(pr, dict) and "error" in pr:
                err_o = pr.get("error") if isinstance(pr.get("error"), dict) else {}
                prompt_err = str(err_o.get("message") or pr["error"] or "DSH ACP execution error")
            elif isinstance(pr, dict) and isinstance(pr.get("result"), dict):
                if str(pr["result"].get("stopReason") or "").lower() == "cancelled" and not run_rec.get("canceled"):
                    run_rec["canceled"] = True
                    run_rec["cancel_reason"] = "user"
        except Exception as exc:
            prompt_err = str(exc)
        finally:
            _cancel_pending_interactions_for_run(run_id, reason="ended")
            # CRITICAL: Always call session/close before terminating so DSH flushes v4 zstd & releases Win32 semaphore
            if proc.poll() is None:
                try:
                    _acp_rpc(
                        "session/close",
                        {"sessionId": bound_dsh_sid},
                        timeout=1.5 if (run_rec.get("canceled") or run_rec.get("timeout_kind")) else 5.0,
                    )
                except Exception:
                    pass
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=3.5)
                except Exception:
                    _terminate_proc_safely(proc)
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass

            run_rec["running"] = False
            final_resp = _clean_assistant_text("".join(run_rec["chunks"]))
            final_thinking = "".join(run_rec["thinking_chunks"]).strip()
            end_iso = _utc_now_iso_ms()
            is_canceled_dsh = bool(run_rec.get("canceled"))
            norm_dsh_tools = _normalize_tool_items_for_snapshot(run_rec.get("tools"), mark_active_done=True)
            _close_live_thinking_step(run_rec)
            th_out, th_trunc_out, th_steps_out, th_dur_out = _snapshot_live_thinking(run_rec, end_iso)
            turn_dur_ms = _calc_duration_ms(started_iso, end_iso)

            # Read exact token usage from flushed DSH v4 zstd session file (fallback to usage_update / estimate)
            usage_rec = _read_dsh_session_latest_usage(bound_dsh_sid)
            if not usage_rec:
                uu = run_rec.get("usage_update")
                if isinstance(uu, dict) and int(uu.get("used") or 0) > 0:
                    est_out = max(1, (len(final_resp) + len(final_thinking)) // 3)
                    est_in = max(0, int(uu["used"]) - est_out)
                    usage_rec = {"input_tokens": est_in, "cache_read_tokens": 0, "output_tokens": est_out}
                elif final_resp or final_thinking:
                    usage_rec = {
                        "input_tokens": max(1, len(prompt_text) // 3),
                        "cache_read_tokens": 0,
                        "output_tokens": max(1, (len(final_resp) + len(final_thinking)) // 3),
                    }

            if (final_resp or final_thinking or raw_tool_calls) and str(run_rec.get("cancel_reason") or "") != "delete":
                try:
                    _append_deepseek_turn_to_transcript(
                        cid=disp_cid,
                        user_prompt=display_text,
                        att_paths=valid_att_paths,
                        model_id=eff_model,
                        assistant_text=final_resp,
                        thinking_text=final_thinking,
                        tool_calls=raw_tool_calls,
                        usage=usage_rec,
                        engine="dsh_acp",
                        user_time_iso=started_iso,
                        assistant_time_iso=end_iso,
                        interrupted=is_canceled_dsh,
                    )
                except Exception:
                    pass

            with _ACTIVE_RUNS_LOCK:
                if _ACTIVE_RUNS.get(disp_cid) is run_rec:
                    _ACTIVE_RUNS.pop(disp_cid, None)

            delta_coalescer.flush(close=True)
            cancel_reason = str(run_rec.get("cancel_reason") or ("user" if run_rec.get("canceled") else ""))
            end_q_snap = get_conv_queue_snapshot(disp_cid)
            should_drain = False
            if run_rec.get("canceled"):
                dsh_segs = _collect_run_segments(
                    run_rec,
                    end_iso=end_iso,
                    fallback_text=final_resp,
                    fallback_tools=norm_dsh_tools,
                    fallback_thinking=final_thinking,
                )
                ev_dsh_c: dict[str, Any] = {
                    "type": "run_canceled",
                    "conversation_id": disp_cid,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "reason": cancel_reason or "user",
                    "interrupted": (cancel_reason == "interrupt"),
                    "response": final_resp,
                    "tools": norm_dsh_tools,
                    "thinking": th_out,
                    "thinking_truncated": th_trunc_out,
                    "thinking_steps": th_steps_out,
                    "thinking_duration_ms": th_dur_out,
                    "started_at": started_iso,
                    "completed_at": end_iso,
                    "duration_ms": turn_dur_ms,
                    "model": eff_model,
                    "timestamp": end_iso,
                    "has_partial": bool(final_resp or norm_dsh_tools or th_out),
                    "queue": end_q_snap,
                }
                if dsh_segs:
                    ev_dsh_c["segments"] = dsh_segs
                _broadcast_ws(ev_dsh_c)
                if cancel_reason == "interrupt":
                    should_drain = True
            elif run_rec.get("timeout_kind") or (prompt_err and not final_resp and not raw_tool_calls):
                t_kind_dsh = str(run_rec.get("timeout_kind") or "")
                err_src = str(run_rec.get("timeout_reason") or "") or prompt_err or "\n".join(stderr_lines) or "DeepSeek DSH 执行失败"
                err_clean = _sanitize_error_text(err_src)
                err_cat = "timeout" if t_kind_dsh else _classify_run_error(err_clean)
                if t_kind_dsh:
                    print(f"[{APP_NAME}] DSH run {run_id} ({disp_cid}) terminated ({t_kind_dsh} timeout): {err_clean}", flush=True)
                ev_dsh_e: dict[str, Any] = {
                    "type": "run_error",
                    "conversation_id": disp_cid,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "error": err_clean,
                    "error_category": err_cat,
                    "prompt": str(run_rec.get("prompt") or ""),
                    "attachments": [str(ap.as_posix()) for ap in valid_att_paths],
                    "model": eff_model,
                    "swarm_mode": False,
                    "queue": end_q_snap,
                }
                if t_kind_dsh:
                    ev_dsh_e["timeout_kind"] = t_kind_dsh
                    ev_dsh_e["response"] = final_resp
                    ev_dsh_e["tools"] = norm_dsh_tools
                    ev_dsh_e["thinking"] = th_out
                    ev_dsh_e["has_partial"] = bool(final_resp or norm_dsh_tools or th_out)
                _broadcast_ws(ev_dsh_e)
                should_drain = err_cat not in ("quota", "rate_limit", "auth")
            else:
                cw = compute_conversation_context_window(disp_cid)
                _broadcast_ws({
                    "type": "run_done",
                    "conversation_id": disp_cid,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "response": final_resp,
                    "tools": norm_dsh_tools,
                    "thinking": th_out,
                    "thinking_truncated": th_trunc_out,
                    "thinking_steps": th_steps_out,
                    "thinking_duration_ms": th_dur_out,
                    "started_at": started_iso,
                    "completed_at": end_iso,
                    "duration_ms": turn_dur_ms,
                    "usage": usage_rec,
                    "model": eff_model,
                    "provider": "deepseek",
                    "engine": "dsh_acp",
                    "context_window": cw,
                    "has_pending_question": False,
                    "queue": end_q_snap,
                })
                should_drain = True

            if should_drain and get_conv_queue_snapshot(disp_cid):
                threading.Thread(
                    target=_drain_next_queued_run,
                    args=(disp_cid,),
                    name=f"queue-drain-{disp_cid[:8]}",
                    daemon=True,
                ).start()

    threading.Thread(target=_dsh_prompt_worker, name=f"dsh-turn-{run_id}", daemon=True).start()
    return {
        "ok": True,
        "conversation_id": disp_cid,
        "run_id": run_id,
        "queue_id": str(queue_id or ""),
        "mode": str(trigger_mode or "normal"),
        "created_new": bool(is_new),
        "model": eff_model,
        "provider": "deepseek",
        "engine": "dsh_acp",
        "permission_mode": eff_perm_mode,
        "queue": start_q_snap,
    }


def _start_deepseek_direct_run(
    api_key: str,
    ds_spec: dict[str, Any],
    disp_cid: str,
    is_new: bool,
    prompt: str,
    valid_att_paths: list[pathlib.Path],
    att_metas: list[dict[str, Any]],
    queue_id: str = "",
    trigger_mode: str = "normal",
) -> dict[str, Any]:
    """Direct `api.deepseek.com/v1/chat/completions` SSE streaming fallback (works without DSH installed)."""
    run_id = uuid.uuid4().hex[:10]
    delta_coalescer = _DeltaCoalescer(run_id)
    eff_model = str(ds_spec["id"])
    wire_model = str(ds_spec["wire_model"])
    effort = str(ds_spec["effort"])
    supports_vision = bool(ds_spec.get("supports_vision", False))

    started_ts = time.time()
    started_iso = datetime.fromtimestamp(started_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    display_text = prompt.strip()
    img_metas = [dict(a) for a in att_metas if isinstance(a, dict) and a.get("is_image")]

    api_messages = _build_deepseek_api_messages(
        cid="" if is_new else disp_cid,
        prompt=display_text,
        valid_att_paths=valid_att_paths,
        supports_vision=supports_vision,
    )

    meta = _load_deepseek_meta(disp_cid)
    meta_out = dict(meta) if isinstance(meta, dict) else {}
    meta_out.update({
        "cid": disp_cid,
        "provider": "deepseek",
        "model": eff_model,
        "updated_at": started_iso,
    })
    if not meta_out.get("created_at"):
        meta_out["created_at"] = started_iso
    if not meta_out.get("title") and display_text:
        meta_out["title"] = display_text.splitlines()[0].strip()[:48]
    _save_deepseek_meta(disp_cid, meta_out)
    if is_new:
        register_mobile_own_cid(disp_cid)

    cancel_evt = threading.Event()
    resp_lock = threading.Lock()
    active_resp_box: list[Any] = [None]

    def _direct_cancel() -> None:
        cancel_evt.set()
        with resp_lock:
            r = active_resp_box[0]
            if r is not None:
                try:
                    r.close()
                except Exception:
                    pass

    run_rec: dict[str, Any] = {
        "run_id": run_id,
        "queue_id": str(queue_id or ""),
        "trigger_mode": str(trigger_mode or "normal"),
        "cid": disp_cid,
        "display_cid": disp_cid,
        "proc": None,
        "acp_cancel": _direct_cancel,
        "prompt": prompt,
        "display_text": display_text,
        "attachments": att_metas,
        "images": img_metas,
        "model": eff_model,
        "provider": "deepseek",
        "engine": "direct_api",
        "swarm_mode": False,
        "tools": [],
        "chunks": [],
        "thinking_chunks": [],
        "running": True,
        "canceled": False,
        "cancel_reason": "",
        "started_at": started_ts,
        "started_at_iso": started_iso,
        "stderr": "",
    }
    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUNS[disp_cid] = run_rec

    start_q_snap = get_conv_queue_snapshot(disp_cid)
    _broadcast_ws({
        "type": "run_init" if is_new else "run_start",
        "conversation_id": disp_cid,
        "run_id": run_id,
        "queue_id": str(queue_id or ""),
        "mode": str(trigger_mode or "normal"),
        "prompt": prompt,
        "display_text": display_text,
        "attachments": att_metas,
        "images": img_metas,
        "swarm_mode": False,
        "model": eff_model,
        "provider": "deepseek",
        "engine": "direct_api",
        "timestamp": started_iso,
        "queue": start_q_snap,
    })

    def _direct_worker() -> None:
        err_msg = ""
        usage_rec: dict[str, int] = {}
        req_payload = {
            "model": wire_model,
            "messages": api_messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "reasoning_effort": "none" if effort == "off" else effort,
        }
        req_bytes = json.dumps(req_payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "User-Agent": f"AntigravityLink/{APP_VERSION}",
        }
        try:
            openers = _build_deepseek_openers()
            resp = None
            last_exc: Exception | None = None
            for attempt in range(3):
                if cancel_evt.is_set() or run_rec.get("canceled"):
                    break
                opener = openers[min(attempt, len(openers) - 1)]
                req = urllib.request.Request(
                    "https://api.deepseek.com/v1/chat/completions",
                    data=req_bytes,
                    headers=headers,
                    method="POST",
                )
                try:
                    resp = opener.open(req, timeout=90.0)
                    break
                except urllib.error.HTTPError as he:
                    body_txt = ""
                    try:
                        body_txt = he.read(2048).decode("utf-8", errors="replace")
                    except Exception:
                        pass
                    if he.code in (429, 500, 502, 503, 504) and attempt < 2:
                        last_exc = RuntimeError(f"HTTP {he.code}: {body_txt[:240]}")
                        time.sleep(0.5 * (attempt + 1))
                        continue
                    err_msg = f"DeepSeek API HTTP {he.code}: {body_txt[:280]}"
                    resp = None
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt < 2:
                        time.sleep(0.45 * (attempt + 1))
                        continue
            if resp is None and not err_msg and not cancel_evt.is_set() and not run_rec.get("canceled"):
                err_msg = f"DeepSeek API 连接失败: {last_exc}"
            if resp is not None:
                with resp_lock:
                    active_resp_box[0] = resp
                try:
                    for raw_line in resp:
                        if cancel_evt.is_set() or run_rec.get("canceled"):
                            break
                        ln = raw_line.decode("utf-8", errors="replace").strip()
                        if not ln or not ln.startswith("data:"):
                            continue
                        data_str = ln[5:].strip()
                        if not data_str or data_str == "[DONE]":
                            if data_str == "[DONE]":
                                break
                            continue
                        try:
                            chunk = json.loads(data_str)
                        except Exception:
                            continue
                        if not isinstance(chunk, dict):
                            continue
                        choices = chunk.get("choices")
                        if isinstance(choices, list) and choices:
                            delta_obj = choices[0].get("delta") if isinstance(choices[0], dict) else None
                            if isinstance(delta_obj, dict):
                                rc = delta_obj.get("reasoning_content")
                                if rc:
                                    rc_s = str(rc)
                                    th_len_dir = _record_live_thinking_delta(run_rec, rc_s)
                                    _broadcast_ws({
                                        "type": "run_thinking",
                                        "conversation_id": disp_cid,
                                        "run_id": run_id,
                                        "delta": rc_s,
                                        "thinking_len": th_len_dir,
                                    })
                                ct = delta_obj.get("content")
                                if ct:
                                    _close_live_thinking_step(run_rec)
                                    ct_s = str(ct)
                                    run_rec["chunks"].append(ct_s)
                                    delta_coalescer.push(disp_cid, ct_s)
                        u_obj = chunk.get("usage")
                        if isinstance(u_obj, dict):
                            ca_hit = max(0, int(u_obj.get("prompt_cache_hit_tokens") or 0))
                            raw_miss = u_obj.get("prompt_cache_miss_tokens")
                            if raw_miss is not None:
                                in_miss = max(0, int(raw_miss or 0))
                            else:
                                in_miss = max(0, int(u_obj.get("prompt_tokens") or 0) - ca_hit)
                            out_tok = max(0, int(u_obj.get("completion_tokens") or 0))
                            ctd = u_obj.get("completion_tokens_details") if isinstance(u_obj.get("completion_tokens_details"), dict) else {}
                            r_tok = max(0, int(ctd.get("reasoning_tokens") or 0))
                            usage_rec = {
                                "input_tokens": in_miss,
                                "cache_read_tokens": ca_hit,
                                "output_tokens": out_tok,
                                "thinking_tokens": r_tok,
                            }
                finally:
                    with resp_lock:
                        active_resp_box[0] = None
                    try:
                        resp.close()
                    except Exception:
                        pass
        except Exception as exc:
            if not cancel_evt.is_set() and not run_rec.get("canceled"):
                err_msg = str(exc)
        finally:
            run_rec["running"] = False
            final_resp = _clean_assistant_text("".join(run_rec["chunks"]))
            final_thinking = "".join(run_rec["thinking_chunks"]).strip()
            end_iso = _utc_now_iso_ms()
            is_canceled_dir = bool(run_rec.get("canceled") or cancel_evt.is_set())

            if (final_resp or final_thinking) and str(run_rec.get("cancel_reason") or "") != "delete":
                try:
                    _append_deepseek_turn_to_transcript(
                        cid=disp_cid,
                        user_prompt=display_text,
                        att_paths=valid_att_paths,
                        model_id=eff_model,
                        assistant_text=final_resp,
                        thinking_text=final_thinking,
                        tool_calls=[],
                        usage=usage_rec,
                        engine="direct_api",
                        user_time_iso=started_iso,
                        assistant_time_iso=end_iso,
                        interrupted=is_canceled_dir,
                    )
                except Exception:
                    pass

            with _ACTIVE_RUNS_LOCK:
                if _ACTIVE_RUNS.get(disp_cid) is run_rec:
                    _ACTIVE_RUNS.pop(disp_cid, None)

            delta_coalescer.flush(close=True)
            _close_live_thinking_step(run_rec)
            dir_th_out, dir_th_trunc, dir_th_steps, dir_th_dur = _snapshot_live_thinking(run_rec, end_iso)
            dir_turn_dur_ms = _calc_duration_ms(started_iso, end_iso)
            cancel_reason = str(run_rec.get("cancel_reason") or ("user" if run_rec.get("canceled") else ""))
            end_q_snap = get_conv_queue_snapshot(disp_cid)
            should_drain = False
            if is_canceled_dir:
                dir_segs = _collect_run_segments(
                    run_rec,
                    end_iso=end_iso,
                    fallback_text=final_resp,
                    fallback_tools=[],
                    fallback_thinking=final_thinking,
                )
                ev_dir_c: dict[str, Any] = {
                    "type": "run_canceled",
                    "conversation_id": disp_cid,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "reason": cancel_reason or "user",
                    "interrupted": (cancel_reason == "interrupt"),
                    "response": final_resp,
                    "tools": [],
                    "thinking": dir_th_out,
                    "thinking_truncated": dir_th_trunc,
                    "thinking_steps": dir_th_steps,
                    "thinking_duration_ms": dir_th_dur,
                    "started_at": started_iso,
                    "completed_at": end_iso,
                    "duration_ms": dir_turn_dur_ms,
                    "model": eff_model,
                    "timestamp": end_iso,
                    "has_partial": bool(final_resp or dir_th_out),
                    "queue": end_q_snap,
                }
                if dir_segs:
                    ev_dir_c["segments"] = dir_segs
                _broadcast_ws(ev_dir_c)
                if cancel_reason == "interrupt":
                    should_drain = True
            elif err_msg and not final_resp:
                err_clean = _sanitize_error_text(err_msg)
                err_cat = _classify_run_error(err_clean)
                _broadcast_ws({
                    "type": "run_error",
                    "conversation_id": disp_cid,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "error": err_clean,
                    "error_category": err_cat,
                    "prompt": str(run_rec.get("prompt") or ""),
                    "attachments": [str(ap.as_posix()) for ap in valid_att_paths],
                    "model": eff_model,
                    "swarm_mode": False,
                    "queue": end_q_snap,
                })
                should_drain = err_cat not in ("quota", "rate_limit", "auth")
            else:
                cw = compute_conversation_context_window(disp_cid)
                _broadcast_ws({
                    "type": "run_done",
                    "conversation_id": disp_cid,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "response": final_resp,
                    "tools": [],
                    "thinking": dir_th_out,
                    "thinking_truncated": dir_th_trunc,
                    "thinking_steps": dir_th_steps,
                    "thinking_duration_ms": dir_th_dur,
                    "started_at": started_iso,
                    "completed_at": end_iso,
                    "duration_ms": dir_turn_dur_ms,
                    "usage": usage_rec,
                    "model": eff_model,
                    "provider": "deepseek",
                    "engine": "direct_api",
                    "context_window": cw,
                    "has_pending_question": False,
                    "queue": end_q_snap,
                })
                should_drain = True

            if should_drain and get_conv_queue_snapshot(disp_cid):
                threading.Thread(
                    target=_drain_next_queued_run,
                    args=(disp_cid,),
                    name=f"queue-drain-{disp_cid[:8]}",
                    daemon=True,
                ).start()

    threading.Thread(target=_direct_worker, name=f"ds-api-{run_id}", daemon=True).start()
    return {
        "ok": True,
        "conversation_id": disp_cid,
        "run_id": run_id,
        "queue_id": str(queue_id or ""),
        "mode": str(trigger_mode or "normal"),
        "created_new": bool(is_new),
        "model": eff_model,
        "provider": "deepseek",
        "engine": "direct_api",
        "queue": start_q_snap,
    }


def _start_deepseek_chat_run(
    requested_cid: str,
    prompt: str,
    model: str,
    valid_att_paths: list[pathlib.Path],
    eff_perm_mode: str,
    queue_id: str = "",
    trigger_mode: str = "normal",
) -> dict[str, Any]:
    global _PENDING_SPAWNS
    ds_spec = _resolve_deepseek_model(model)
    if ds_spec is None:
        return {"ok": False, "error": "不支持的 DeepSeek 模型"}
    api_key = _resolve_deepseek_api_key()
    if not api_key:
        return {
            "ok": False,
            "error": "未配置 DeepSeek API Key（请在 mobile_config.json 设置 deepseek_api_key、设置环境变量 DEEPSEEK_API_KEY，或先登录 ~/.dsh）",
            "error_category": "auth",
        }
    req_cid = str(requested_cid or "").strip()
    is_new = (not req_cid) or req_cid == "__new__" or req_cid.startswith("pending-")
    disp_cid = str(uuid.uuid4()) if is_new else req_cid
    if not prompt.strip() and not valid_att_paths:
        return {"ok": False, "error": "消息内容不能为空"}

    att_metas = [_build_attachment_meta(ap) for ap in valid_att_paths]

    with _ACTIVE_RUNS_LOCK:
        active_cnt = len({id(v) for v in _ACTIVE_RUNS.values() if v.get("running")}) + _PENDING_SPAWNS
        if active_cnt >= _MAX_CONCURRENT_RUNS:
            return {"ok": False, "error": f"当前并发任务数已达上限（{_MAX_CONCURRENT_RUNS}），请等待任务完成或停止后再试"}
        _PENDING_SPAWNS += 1

    try:
        launcher_cmd, _ = _find_dsh_launcher()
        if launcher_cmd:
            dsh_res = _start_dsh_acp_run(
                launcher_cmd=launcher_cmd,
                api_key=api_key,
                ds_spec=ds_spec,
                eff_perm_mode=eff_perm_mode,
                disp_cid=disp_cid,
                is_new=is_new,
                prompt=prompt,
                valid_att_paths=valid_att_paths,
                att_metas=att_metas,
                queue_id=queue_id,
                trigger_mode=trigger_mode,
            )
            if dsh_res is not None:
                return dsh_res

        return _start_deepseek_direct_run(
            api_key=api_key,
            ds_spec=ds_spec,
            disp_cid=disp_cid,
            is_new=is_new,
            prompt=prompt,
            valid_att_paths=valid_att_paths,
            att_metas=att_metas,
            queue_id=queue_id,
            trigger_mode=trigger_mode,
        )
    finally:
        with _ACTIVE_RUNS_LOCK:
            _PENDING_SPAWNS = max(0, _PENDING_SPAWNS - 1)


_ACP_MODEL_ALIASES: dict[str, str] = {
    "gemini-pro-orchestrator-g1-pro": "gemini-pro-orchestrator",
    "claude-opus-5-5-thinking": "claude-opus-5-5-high",
    "claude-sonnet-5-5-thinking": "claude-sonnet-5-5-high",
}


def _resolve_acp_model_id(requested_model: str, available_ids: set[str]) -> str:
    req = str(requested_model or "").strip()
    if not req:
        return "gemini-4-neon-medium"
    if not available_ids or req in available_ids:
        return req
    mapped = _ACP_MODEL_ALIASES.get(req)
    if mapped and mapped in available_ids:
        return mapped
    return req


def _extract_acp_perm_details(tc: dict[str, Any], params: dict[str, Any]) -> tuple[str, str, str, str, str]:
    tname = str(tc.get("name") or params.get("toolName") or "").strip() or "tool"
    tkind = str(tc.get("kind") or "other").strip().lower() or "other"
    title = str(tc.get("title") or tname).strip()
    raw_args = tc.get("args") if isinstance(tc.get("args"), dict) else (tc.get("rawInput") if isinstance(tc.get("rawInput"), dict) else {})
    cmd_preview = ""
    for k in ("CommandLine", "command", "Path", "TargetFile", "path", "Url", "query", "SearchPath", "PackageName"):
        v = raw_args.get(k)
        if v:
            cmd_preview = str(v).strip()
            break
    if not cmd_preview and title and title != tname:
        cmd_preview = title
    desc = str(raw_args.get("toolSummary") or raw_args.get("Description") or "").strip()
    content_items = tc.get("content") if isinstance(tc.get("content"), list) else []
    for ci in content_items:
        if isinstance(ci, dict) and ci.get("type") == "diff" and ci.get("path"):
            diff_hdr = str(ci.get("path") or "").strip()
            if not cmd_preview:
                cmd_preview = diff_hdr
            if not desc:
                desc = f"Diff: {diff_hdr}"
            break
    return tname, tkind, title[:160], cmd_preview[:1500], desc[:400]


def _start_acp_chat_run(
    agy_bin: str,
    eff_model: str,
    eff_perm_mode: str,
    prompt: str,
    full_prompt: str,
    att_metas: list[dict[str, Any]],
    resume_cli_cid: str,
    source_desktop_cid: str,
    pending_watermark: str,
    is_new: bool,
    swarm_mode: bool,
    queue_id: str = "",
    trigger_mode: str = "normal",
    orchestrator_planner: str = "",
    orchestrator_executor: str = "",
) -> dict[str, Any] | None:
    """Launch a live interactive ACP session supporting real-time tool permissions and ask_question turns.

    Returns result dict on successful handshake+dispatch, or None if ACP init/resume fails (caller falls back to -p).
    """
    import queue as _q

    acp_cmd = [agy_bin, "acp"]
    if eff_perm_mode == "bypass":
        acp_cmd.append("--dangerously-skip-permissions")
    elif eff_perm_mode == "ask":
        acp_cmd.extend(["--cli_dir_name", _ensure_mobile_ask_profile()])

    try:
        proc = subprocess.Popen(
            acp_cmd,
            cwd=str(WORKSPACE_ROOT),
            env=_build_cli_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=_NO_WINDOW,
        )
    except Exception:
        return None

    write_lock = threading.Lock()
    rpc_lock = threading.Lock()
    rpc_seq = 0
    rpc_pending: dict[int, _q.Queue[dict[str, Any]]] = {}
    run_id = uuid.uuid4().hex[:10]
    delta_coalescer = _DeltaCoalescer(run_id)
    pending_key = f"pending-{run_id}"
    canonical_disp = source_desktop_cid or resume_cli_cid
    stderr_lines: collections.deque[str] = collections.deque(maxlen=40)
    tool_idx_by_id: dict[str, int] = {}

    started_ts = time.time()
    started_iso = datetime.fromtimestamp(started_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    display_text = prompt.strip()
    img_metas = [dict(a) for a in att_metas if isinstance(a, dict) and a.get("is_image")]
    run_rec: dict[str, Any] = {
        "run_id": run_id,
        "queue_id": str(queue_id or ""),
        "trigger_mode": str(trigger_mode or "normal"),
        "cid": resume_cli_cid,
        "display_cid": canonical_disp,
        # Keep `proc` None so interrupt/cancel uses `session/cancel` + watchdog instead of instant hard-kill
        "proc": None,
        "acp_proc": proc,
        "prompt": prompt,
        "display_text": display_text,
        "attachments": att_metas,
        "images": img_metas,
        "model": eff_model,
        "orchestrator_planner": str(orchestrator_planner or ""),
        "orchestrator_executor": str(orchestrator_executor or ""),
        "permission_mode": eff_perm_mode,
        "swarm_mode": bool(swarm_mode),
        "tools": [],
        "chunks": [],
        "thinking_chunks": [],
        "segments": [],
        "_seg_chunks": [],
        "_seg_tools": [],
        "_seg_thinking": [],
        "_need_para_sep": False,
        "running": True,
        "canceled": False,
        "cancel_reason": "",
        "timeout_kind": "",
        "timeout_reason": "",
        "started_at": started_ts,
        "started_at_iso": started_iso,
        "stderr": "",
        "ended_with_question": False,
        "acp": True,
    }
    activity_mon = _RunActivityMonitor(
        run_rec=run_rec,
        run_id=run_id,
        is_swarm=bool(swarm_mode),
        disk_probe_fn=lambda: _probe_run_disk_activity_sig(run_rec),
        pending_interaction_fn=lambda: _has_pending_interaction_for_run(run_id),
    )

    def _acp_send_raw(payload: dict[str, Any]) -> bool:
        if proc.poll() is not None or proc.stdin is None:
            return False
        raw_ln = json.dumps(payload, ensure_ascii=False) + "\n"
        try:
            with write_lock:
                proc.stdin.write(raw_ln)
                proc.stdin.flush()
            return True
        except Exception:
            return False

    def _acp_rpc(
        method: str,
        params: dict[str, Any],
        timeout: float = 30.0,
        activity_monitor: _RunActivityMonitor | None = None,
    ) -> dict[str, Any]:
        nonlocal rpc_seq
        with rpc_lock:
            rpc_seq += 1
            rid = rpc_seq
            q: _q.Queue[dict[str, Any]] = _q.Queue(maxsize=4)
            rpc_pending[rid] = q
        try:
            if not _acp_send_raw({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}):
                return {"error": {"code": -32000, "message": "failed to write ACP stdin"}}
            if activity_monitor is None:
                try:
                    return q.get(timeout=timeout)
                except _q.Empty:
                    return {"error": {"code": -32001, "message": f"ACP timeout after {timeout:.0f}s ({method})"}}
            poll_sec = max(0.05, min(float(AGY_RUN_WATCHDOG_POLL_SEC), 5.0))
            while True:
                try:
                    return q.get(timeout=poll_sec)
                except _q.Empty:
                    if run_rec.get("canceled") or proc.poll() is not None:
                        try:
                            return q.get(timeout=0.5)
                        except _q.Empty:
                            return {"error": {"code": -32000, "message": "ACP process exited"}}
                    t_kind, t_reason = activity_monitor.check()
                    if t_kind:
                        run_rec["timeout_kind"] = t_kind
                        run_rec["timeout_reason"] = t_reason
                        sid_cur = str(run_rec.get("cid") or "").strip()
                        if sid_cur:
                            _acp_send_raw({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid_cur}})
                        return {"error": {"code": -32001, "message": t_reason}}
        finally:
            rpc_pending.pop(rid, None)

    def _acp_cancel() -> None:
        _cancel_pending_interactions_for_run(run_id, reason="cancelled")
        sid_cur = str(run_rec.get("cid") or "").strip()
        if sid_cur:
            _acp_send_raw({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid_cur}})

        def _watchdog() -> None:
            try:
                proc.wait(timeout=1.5)
            except Exception:
                _terminate_proc_safely(proc)

        threading.Thread(target=_watchdog, name=f"acp-cancel-wd-{run_id}", daemon=True).start()

    run_rec["acp_cancel"] = _acp_cancel

    def _wait_perm_and_reply(raw_req_id: Any, ix_rec: dict[str, Any]) -> None:
        ix_id = str(ix_rec.get("id") or "")
        evt: threading.Event = ix_rec["_event"]
        timed_out = not evt.wait(timeout=600.0)
        res = ix_rec.get("_resolution") if isinstance(ix_rec.get("_resolution"), dict) else None
        with _PENDING_INTERACTIONS_LOCK:
            _PENDING_INTERACTIONS.pop(ix_id, None)
            if timed_out and ix_rec.get("status") == "pending":
                ix_rec["status"] = "cancelled"
                ix_rec["decision"] = "timeout"
        if timed_out:
            _broadcast_ws({
                "type": "run_interaction_resolved",
                "conversation_id": str(ix_rec.get("conversation_id") or ""),
                "run_id": run_id,
                "interaction_id": ix_id,
                "kind": "permission",
                "status": "cancelled",
                "decision": "timeout",
                "option_id": "",
            })
        if res and not res.get("cancelled") and res.get("option_id"):
            _acp_send_raw({
                "jsonrpc": "2.0",
                "id": raw_req_id,
                "result": {"outcome": {"outcome": "selected", "optionId": str(res["option_id"])}},
            })
        else:
            _acp_send_raw({
                "jsonrpc": "2.0",
                "id": raw_req_id,
                "result": {"outcome": {"outcome": "cancelled"}},
            })

    def _handle_server_request(msg: dict[str, Any]) -> None:
        # IMPORTANT: Preserve exact JSON-RPC `id` type (ACP sends string ids like "1").
        raw_req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if "permission" in method.lower():
            tc = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
            raw_opts = params.get("options") if isinstance(params.get("options"), list) else []
            norm_opts: list[dict[str, str]] = []
            for o in raw_opts:
                if isinstance(o, dict) and o.get("optionId"):
                    norm_opts.append({
                        "option_id": str(o.get("optionId") or ""),
                        "name": str(o.get("name") or o.get("optionId") or ""),
                        "kind": str(o.get("kind") or "allow_once"),
                    })
            if not norm_opts:
                norm_opts = [
                    {"option_id": "allow", "name": "Allow", "kind": "allow_once"},
                    {"option_id": "deny", "name": "Deny", "kind": "reject_once"},
                ]
            tname, tkind, title, cmd_preview, desc = _extract_acp_perm_details(tc, params)
            cur_disp = str(run_rec.get("display_cid") or run_rec.get("cid") or canonical_disp or pending_key)
            ix_id = f"int_{secrets.token_hex(6)}"
            ix_rec: dict[str, Any] = {
                "id": ix_id,
                "kind": "permission",
                "run_id": run_id,
                "conversation_id": cur_disp,
                "cli_cid": str(run_rec.get("cid") or ""),
                "desktop_cid": source_desktop_cid,
                "live": True,
                "status": "pending",
                "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "tool_name": tname,
                "tool_kind": tkind,
                "title": title,
                "command": cmd_preview,
                "description": desc,
                "options": norm_opts,
                "questions": [],
                "decision": "",
                "option_id": "",
                "answered_at": "",
                "_event": threading.Event(),
                "_resolution": None,
            }
            with _PENDING_INTERACTIONS_LOCK:
                _PENDING_INTERACTIONS[ix_id] = ix_rec
            delta_coalescer.flush()
            _broadcast_ws({
                "type": "run_interaction",
                "conversation_id": cur_disp,
                "run_id": run_id,
                "interaction": _serialize_interaction(ix_rec),
            })
            threading.Thread(
                target=_wait_perm_and_reply,
                args=(raw_req_id, ix_rec),
                name=f"acp-perm-{ix_id}",
                daemon=True,
            ).start()
            return
        _acp_send_raw({
            "jsonrpc": "2.0",
            "id": raw_req_id,
            "error": {"code": -32601, "message": f"Unsupported method {method}"},
        })

    def _stderr_reader() -> None:
        try:
            if proc.stderr is not None:
                for ln in proc.stderr:
                    s = ln.strip()
                    if s:
                        activity_mon.touch()
                        stderr_lines.append(s[:300])
        except Exception:
            pass

    def _stdout_reader() -> None:
        try:
            if proc.stdout is None:
                return
            for raw_ln in proc.stdout:
                activity_mon.touch()
                s_ln = raw_ln.strip()
                if not s_ln:
                    continue
                try:
                    msg = json.loads(s_ln)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "method" in msg and "id" in msg:
                    _handle_server_request(msg)
                    continue
                if "id" in msg and msg["id"] is not None:
                    try:
                        rid_i = int(msg["id"])
                    except Exception:
                        rid_i = -1
                    q = rpc_pending.get(rid_i)
                    if q is not None:
                        try:
                            q.put_nowait(msg)
                        except Exception:
                            pass
                    continue
                if msg.get("method") == "session/update":
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    upd = params.get("update") if isinstance(params.get("update"), dict) else {}
                    ukind = str(upd.get("sessionUpdate") or "")
                    cur_disp = str(run_rec.get("display_cid") or run_rec.get("cid") or canonical_disp or pending_key)
                    if ukind == "agent_thought_chunk":
                        content = upd.get("content") if isinstance(upd.get("content"), dict) else {}
                        th_delta = str(content.get("text") or "")
                        if th_delta:
                            th_len_acp = _record_live_thinking_delta(run_rec, th_delta)
                            _broadcast_ws({
                                "type": "run_thinking",
                                "conversation_id": cur_disp,
                                "run_id": run_id,
                                "delta": th_delta,
                                "thinking_len": th_len_acp,
                            })
                    elif ukind == "agent_message_chunk":
                        _close_live_thinking_step(run_rec)
                        content = upd.get("content") if isinstance(upd.get("content"), dict) else {}
                        delta = str(content.get("text") or "")
                        if delta:
                            if run_rec.get("_need_para_sep"):
                                run_rec["_need_para_sep"] = False
                                tail_prev = "".join(run_rec["chunks"][-2:])
                                if tail_prev and not tail_prev.endswith("\n\n"):
                                    sep_txt = "\n" if tail_prev.endswith("\n") else "\n\n"
                                    run_rec["chunks"].append(sep_txt)
                                    delta_coalescer.push(cur_disp, sep_txt)
                            run_rec["chunks"].append(delta)
                            run_rec["_seg_chunks"].append(delta)
                            delta_coalescer.push(cur_disp, delta)
                    elif ukind in ("tool_call", "tool_call_update"):
                        tc_id = str(upd.get("toolCallId") or "").strip()
                        raw_st = str(upd.get("status") or "").lower()
                        if raw_st == "completed":
                            tstate = "DONE"
                        elif raw_st in ("failed", "cancelled", "rejected", "error"):
                            tstate = "REJECTED" if raw_st == "rejected" else "DONE"
                        else:
                            tstate = "ACTIVE"
                        prev_t: dict[str, Any] | None = None
                        if tc_id and tc_id in tool_idx_by_id:
                            cand_i = tool_idx_by_id[tc_id]
                            if 0 <= cand_i < len(run_rec["tools"]):
                                prev_t = run_rec["tools"][cand_i]
                        tname = str(upd.get("name") or (prev_t.get("name") if prev_t else "") or upd.get("title") or "").strip()
                        targs = upd.get("args") if isinstance(upd.get("args"), dict) else (upd.get("rawInput") if isinstance(upd.get("rawInput"), dict) else {})
                        if tname == "ask_question" and raw_st in ("in_progress", "pending"):
                            run_rec["ended_with_question"] = True
                        if tname:
                            if run_rec["_seg_chunks"]:
                                _flush_run_segment(run_rec)
                            now_iso_acp = _utc_now_iso_ms()
                            raw_out = upd.get("rawOutput") if "rawOutput" in upd else (upd.get("result") if "result" in upd else upd.get("content"))
                            tool_item = _enrich_tool_item(
                                tname,
                                targs,
                                call_id=tc_id,
                                state=tstate,
                                raw_output=raw_out,
                                step_status=raw_st or tstate,
                                started_at=(prev_t.get("started_at") if prev_t else "") or now_iso_acp,
                                completed_at=now_iso_acp if tstate != "ACTIVE" else "",
                                locations=upd.get("locations") if isinstance(upd.get("locations"), list) else None,
                                title_hint=str(upd.get("title") or ""),
                                kind_hint=str(upd.get("kind") or ""),
                                has_later_turn=(tstate != "ACTIVE"),
                                prev_item=prev_t,
                            )
                            idx_t, changed_tool = _upsert_tool_item(
                                run_rec["tools"],
                                tool_item,
                                tool_idx_by_id=tool_idx_by_id,
                                seg_tools_list=run_rec["_seg_tools"],
                                fallback_prefix="acp",
                            )
                            stored_tool = run_rec["tools"][idx_t]
                            _close_live_thinking_step(run_rec, str(stored_tool.get("call_id") or tc_id or ""))
                            if changed_tool:
                                delta_coalescer.flush()
                                _broadcast_ws({
                                    "type": "run_tool",
                                    "conversation_id": cur_disp,
                                    "run_id": run_id,
                                    "tool": stored_tool,
                                })
        except Exception:
            pass
        finally:
            run_rec["stderr"] = "\n".join(stderr_lines)
            for q in list(rpc_pending.values()):
                try:
                    q.put_nowait({"error": {"code": -32000, "message": "ACP process exited unexpectedly"}})
                except Exception:
                    pass

    threading.Thread(target=_stderr_reader, name=f"acp-err-{run_id}", daemon=True).start()
    threading.Thread(target=_stdout_reader, name=f"acp-out-{run_id}", daemon=True).start()

    init_resp = _acp_rpc(
        "initialize",
        {
            "protocolVersion": 1,
            "clientCapabilities": {},
            "clientInfo": {"name": "antigravity-mobile", "version": APP_VERSION},
        },
        timeout=25.0,
    )
    if not isinstance(init_resp, dict) or "error" in init_resp:
        _terminate_proc_safely(proc)
        return None

    sess_params = {"cwd": str(WORKSPACE_ROOT), "mcpServers": []}
    if resume_cli_cid:
        sess_resp = _acp_rpc(
            "session/resume",
            {"sessionId": resume_cli_cid, **sess_params},
            timeout=20.0,
        )
    else:
        sess_resp = _acp_rpc("session/new", sess_params, timeout=20.0)

    if not isinstance(sess_resp, dict) or "error" in sess_resp or not isinstance(sess_resp.get("result"), dict):
        _terminate_proc_safely(proc)
        return None

    s_res = sess_resp["result"]
    bound_cid = str(s_res.get("sessionId") or resume_cli_cid).strip()
    if not bound_cid:
        _terminate_proc_safely(proc)
        return None

    disp_cid = source_desktop_cid or bound_cid
    run_rec["cid"] = bound_cid
    run_rec["display_cid"] = disp_cid

    models_obj = s_res.get("models") if isinstance(s_res.get("models"), dict) else {}
    avail_model_ids = {
        str(m.get("modelId") or "").strip()
        for m in (models_obj.get("availableModels") or [])
        if isinstance(m, dict) and m.get("modelId")
    }
    acp_current_model = str(models_obj.get("currentModelId") or "").strip()
    acp_model = _resolve_acp_model_id(eff_model, avail_model_ids)
    set_model_resp = _acp_rpc("session/set_model", {"sessionId": bound_cid, "modelId": acp_model}, timeout=12.0)
    set_model_err = ""
    if not isinstance(set_model_resp, dict):
        set_model_err = "invalid set_model response"
    elif "error" in set_model_resp:
        err_obj = set_model_resp.get("error")
        set_model_err = str((err_obj.get("message") if isinstance(err_obj, dict) else err_obj) or "session/set_model failed")

    # Never silently execute on a downgraded free-tier default model (e.g. Hydrogen) when the
    # requested flagship model was rejected because another app (e.g. Antigravity IDE) overwrote
    # the shared OS keyring credential.
    if (avail_model_ids and acp_model not in avail_model_ids) or set_model_err:
        try:
            _acp_rpc("session/close", {"sessionId": bound_cid}, timeout=3.0)
        except Exception:
            pass
        _terminate_proc_safely(proc)
        hub_info = discover_desktop_hub_status(timeout=1.2)
        hub_has_model = acp_model in set(hub_info.get("available_model_ids") or [])
        if hub_info.get("ok") and hub_has_model:
            err_msg = (
                f"模型 {acp_model} 在当前 agy CLI 系统凭据中不可用（桌面端 Antigravity 支持该模型，"
                f"但共享凭据可能已被 Antigravity IDE 切换为其他账号，当前默认回退为 {acp_current_model or 'unknown'}）。"
                "已阻止自动降级调用以免误耗免费额度，请先在 Antigravity Desktop / IDE 保持同一主账号登录。"
            )
        else:
            detail_part = f"（{set_model_err}）" if set_model_err else ""
            err_msg = (
                f"模型 {acp_model} 在当前登录账号中不可用{detail_part}，"
                f"已阻止自动降级为 {acp_current_model or '默认模型'}，请核对 Antigravity 登录账号或切换可用模型。"
            )
        return {
            "ok": False,
            "error": _sanitize_error_text(err_msg),
            "error_category": "auth",
            "requested_model": acp_model,
            "acp_current_model": acp_current_model,
            "acp_available_models_count": len(avail_model_ids),
            "desktop_hub_online": bool(hub_info.get("ok")),
            "desktop_neon_available": bool(hub_info.get("neon_available")),
        }

    avail_modes = [
        str(m.get("id") or "").strip()
        for m in ((s_res.get("modes") or {}).get("availableModes") or [])
        if isinstance(m, dict) and m.get("id")
    ]
    target_mode = ""
    if eff_perm_mode == "ask":
        if "default" in avail_modes:
            target_mode = "default"
    else:
        for cand_m in ("auto", "accept-edits", "default"):
            if cand_m in avail_modes:
                target_mode = cand_m
                break
    if target_mode:
        _acp_rpc("session/set_mode", {"sessionId": bound_cid, "modeId": target_mode}, timeout=10.0)

    if source_desktop_cid and source_desktop_cid != bound_cid:
        set_desktop_cli_alias(source_desktop_cid, bound_cid)
        _migrate_conv_queue(bound_cid, source_desktop_cid)
        if pending_watermark:
            set_desktop_bridge_watermark(bound_cid, pending_watermark)
    elif is_new or not source_desktop_cid:
        register_mobile_own_cid(bound_cid)

    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUNS[bound_cid] = run_rec
        _ACTIVE_RUNS[disp_cid] = run_rec
    _migrate_conv_queue(pending_key, disp_cid)

    start_q_snap = get_conv_queue_snapshot(disp_cid)
    start_ev: dict[str, Any] = {
        "type": "run_init" if is_new else "run_start",
        "conversation_id": disp_cid,
        "run_id": run_id,
        "queue_id": str(queue_id or ""),
        "mode": str(trigger_mode or "normal"),
        "prompt": prompt,
        "display_text": display_text,
        "attachments": att_metas,
        "images": img_metas,
        "swarm_mode": bool(swarm_mode),
        "model": eff_model,
        "orchestrator_planner": str(orchestrator_planner or ""),
        "orchestrator_executor": str(orchestrator_executor or ""),
        "timestamp": started_iso,
        "queue": start_q_snap,
    }
    if bound_cid and bound_cid != disp_cid:
        start_ev["aliased_cid"] = bound_cid
    _broadcast_ws(start_ev)

    def _acp_prompt_worker() -> None:
        final_resp = ""
        usage: dict[str, Any] = {}
        prompt_err = ""
        activity_mon.touch()
        try:
            pr = _acp_rpc(
                "session/prompt",
                {"sessionId": bound_cid, "prompt": [{"type": "text", "text": full_prompt}]},
                activity_monitor=activity_mon,
            )
            if isinstance(pr, dict) and "error" in pr:
                err_o = pr.get("error") if isinstance(pr.get("error"), dict) else {}
                prompt_err = str(err_o.get("message") or pr["error"] or "ACP execution error")
            elif isinstance(pr, dict) and isinstance(pr.get("result"), dict):
                raw_u = pr["result"].get("usage")
                if isinstance(raw_u, dict):
                    usage = dict(raw_u)
                if str(pr["result"].get("stopReason") or "").lower() == "cancelled" and not run_rec.get("canceled"):
                    run_rec["canceled"] = True
                    run_rec["cancel_reason"] = "user"
        except Exception as exc:
            prompt_err = str(exc)
        finally:
            _cancel_pending_interactions_for_run(run_id, reason="ended")
            if proc.poll() is None:
                try:
                    _acp_rpc(
                        "session/close",
                        {"sessionId": bound_cid},
                        timeout=1.5 if (run_rec.get("canceled") or run_rec.get("timeout_kind")) else 4.0,
                    )
                except Exception:
                    pass
            _terminate_proc_safely(proc)
            try:
                proc.wait(timeout=2.5)
            except Exception:
                pass
            run_rec["running"] = False
            if not final_resp and run_rec["chunks"]:
                final_resp = _clean_assistant_text("".join(run_rec["chunks"]))
            end_iso = _utc_now_iso_ms()
            is_canceled_acp = bool(run_rec.get("canceled"))
            norm_acp_tools = _normalize_tool_items_for_snapshot(run_rec.get("tools"), mark_active_done=True)
            _close_live_thinking_step(run_rec)
            final_acp_thinking, acp_th_trunc, acp_th_steps, acp_th_dur = _snapshot_live_thinking(run_rec, end_iso)
            acp_turn_dur_ms = _calc_duration_ms(started_iso, end_iso)
            cid_end = disp_cid or bound_cid or pending_key
            if cid_end != pending_key:
                _migrate_conv_queue(pending_key, cid_end)
            if bound_cid and bound_cid != cid_end:
                _migrate_conv_queue(bound_cid, cid_end)
            with _ACTIVE_RUNS_LOCK:
                for k_rm in (pending_key, cid_end, bound_cid, run_rec.get("display_cid") or "", run_rec.get("cid") or ""):
                    if k_rm and _ACTIVE_RUNS.get(k_rm) is run_rec:
                        _ACTIVE_RUNS.pop(k_rm, None)

            delta_coalescer.flush(close=True)
            cancel_reason = str(run_rec.get("cancel_reason") or ("user" if is_canceled_acp else ""))
            end_q_snap = get_conv_queue_snapshot(cid_end)
            alias_end = bound_cid if (bound_cid and bound_cid != cid_end) else ""
            should_drain = False
            if is_canceled_acp:
                acp_segs = _collect_run_segments(
                    run_rec,
                    end_iso=end_iso,
                    fallback_text=final_resp,
                    fallback_tools=norm_acp_tools,
                    fallback_thinking=final_acp_thinking,
                )
                if cancel_reason != "delete" and acp_segs:
                    _record_preserved_interrupted_reply(
                        cid=cid_end,
                        cli_cid=bound_cid,
                        run_id=run_id,
                        user_prompt=display_text,
                        started_iso=started_iso,
                        end_iso=end_iso,
                        model=eff_model,
                        cancel_reason=cancel_reason or "user",
                        segments=acp_segs,
                    )
                ev_c: dict[str, Any] = {
                    "type": "run_canceled",
                    "conversation_id": cid_end,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "reason": cancel_reason or "user",
                    "interrupted": (cancel_reason == "interrupt"),
                    "response": final_resp,
                    "tools": norm_acp_tools,
                    "thinking": final_acp_thinking,
                    "thinking_truncated": acp_th_trunc,
                    "thinking_steps": acp_th_steps,
                    "thinking_duration_ms": acp_th_dur,
                    "started_at": started_iso,
                    "completed_at": end_iso,
                    "duration_ms": acp_turn_dur_ms,
                    "model": eff_model,
                    "timestamp": end_iso,
                    "has_partial": bool(final_resp or norm_acp_tools or final_acp_thinking),
                    "queue": end_q_snap,
                }
                if acp_segs:
                    ev_c["segments"] = acp_segs
                if alias_end:
                    ev_c["aliased_cid"] = alias_end
                _broadcast_ws(ev_c)
                if cancel_reason == "interrupt":
                    should_drain = True
            elif run_rec.get("timeout_kind") or ((prompt_err or (proc.returncode not in (0, None))) and not final_resp and not run_rec.get("ended_with_question")):
                t_kind_acp = str(run_rec.get("timeout_kind") or "")
                err_src = str(run_rec.get("timeout_reason") or "") or prompt_err or "\n".join(stderr_lines) or f"exit code {proc.returncode}"
                err_clean = _sanitize_error_text(err_src)
                err_cat = "timeout" if t_kind_acp else _classify_run_error(err_clean)
                if t_kind_acp:
                    print(f"[{APP_NAME}] ACP run {run_id} ({cid_end}) terminated ({t_kind_acp} timeout): {err_clean}", flush=True)
                    acp_to_segs = _collect_run_segments(
                        run_rec,
                        end_iso=end_iso,
                        fallback_text=final_resp,
                        fallback_tools=norm_acp_tools,
                        fallback_thinking=final_acp_thinking,
                    )
                    if acp_to_segs:
                        _record_preserved_interrupted_reply(
                            cid=cid_end,
                            cli_cid=bound_cid,
                            run_id=run_id,
                            user_prompt=display_text,
                            started_iso=started_iso,
                            end_iso=end_iso,
                            model=eff_model,
                            cancel_reason=f"timeout_{t_kind_acp}",
                            segments=acp_to_segs,
                        )
                ev_e: dict[str, Any] = {
                    "type": "run_error",
                    "conversation_id": cid_end,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "error": err_clean,
                    "error_category": err_cat,
                    "prompt": str(run_rec.get("prompt") or ""),
                    "attachments": [
                        str(a.get("path") or "")
                        for a in (run_rec.get("attachments") or [])
                        if isinstance(a, dict) and a.get("path")
                    ],
                    "model": eff_model,
                    "orchestrator_planner": str(orchestrator_planner or ""),
                    "orchestrator_executor": str(orchestrator_executor or ""),
                    "swarm_mode": bool(run_rec.get("swarm_mode", False)),
                    "queue": end_q_snap,
                }
                if t_kind_acp:
                    ev_e["timeout_kind"] = t_kind_acp
                    ev_e["response"] = final_resp
                    ev_e["tools"] = norm_acp_tools
                    ev_e["thinking"] = final_acp_thinking
                    ev_e["has_partial"] = bool(final_resp or norm_acp_tools or final_acp_thinking)
                if alias_end:
                    ev_e["aliased_cid"] = alias_end
                _broadcast_ws(ev_e)
                should_drain = err_cat not in ("quota", "rate_limit", "auth")
            else:
                cw = compute_conversation_context_window(cid_end)
                ev_d: dict[str, Any] = {
                    "type": "run_done",
                    "conversation_id": cid_end,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "response": final_resp,
                    "tools": norm_acp_tools,
                    "thinking": final_acp_thinking,
                    "thinking_truncated": acp_th_trunc,
                    "thinking_steps": acp_th_steps,
                    "thinking_duration_ms": acp_th_dur,
                    "started_at": started_iso,
                    "completed_at": end_iso,
                    "duration_ms": acp_turn_dur_ms,
                    "usage": usage,
                    "model": eff_model,
                    "orchestrator_planner": str(orchestrator_planner or ""),
                    "orchestrator_executor": str(orchestrator_executor or ""),
                    "context_window": cw,
                    "has_pending_question": bool(run_rec.get("ended_with_question")),
                    "queue": end_q_snap,
                }
                if alias_end:
                    ev_d["aliased_cid"] = alias_end
                _broadcast_ws(ev_d)
                should_drain = True

            if should_drain and get_conv_queue_snapshot(cid_end):
                threading.Thread(
                    target=_drain_next_queued_run,
                    args=(cid_end,),
                    name=f"queue-drain-{cid_end[:8]}",
                    daemon=True,
                ).start()

    threading.Thread(target=_acp_prompt_worker, name=f"acp-turn-{run_id}", daemon=True).start()
    return {
        "ok": True,
        "conversation_id": disp_cid,
        "run_id": run_id,
        "queue_id": str(queue_id or ""),
        "mode": str(trigger_mode or "normal"),
        "created_new": bool(is_new),
        "model": eff_model,
        "orchestrator_planner": str(orchestrator_planner or ""),
        "orchestrator_executor": str(orchestrator_executor or ""),
        "permission_mode": eff_perm_mode,
        "queue": start_q_snap,
    }


def start_cli_chat_run(
    requested_cid: str,
    prompt: str,
    model: str,
    attachments: list[str] | None = None,
    swarm_mode: bool = False,
    permission_mode: str | None = None,
    queue_id: str = "",
    trigger_mode: str = "normal",
    orchestrator_planner: str | None = None,
    orchestrator_executor: str | None = None,
    offload_mode: str = "auto",
) -> dict[str, Any]:
    global _PENDING_SPAWNS

    req_cid = str(requested_cid or "").strip()
    is_new = (not req_cid) or req_cid == "__new__" or req_cid.startswith("pending-")
    if not is_new and not _is_valid_cid(req_cid):
        return {"ok": False, "error": "无效的会话 ID"}

    eff_model = str(model or "").strip() or str(load_or_create_config().get("default_model") or "gemini-4-neon-medium").strip()
    if not _is_valid_model_id(eff_model):
        return {"ok": False, "error": "无效的模型名称"}
    raw_pm = str(permission_mode or "").strip().lower()
    eff_perm_mode = raw_pm if raw_pm in _VALID_PERMISSION_MODES else get_permission_mode()

    resolved_orch_planner = ""
    resolved_orch_executor = ""
    orch_settings_json = ""
    if _is_orchestrator_model(eff_model):
        saved_p, saved_e = get_orchestrator_pairing()
        req_p = saved_p if orchestrator_planner is None else str(orchestrator_planner or "").strip()
        req_e = saved_e if orchestrator_executor is None else str(orchestrator_executor or "").strip()
        if req_p and not _is_valid_orchestrator_role_model(req_p, "planner"):
            return {"ok": False, "error": f"无效的 Orchestrator Planner 模型: {req_p}"}
        if req_e and not _is_valid_orchestrator_role_model(req_e, "executor"):
            return {"ok": False, "error": f"无效的 Orchestrator Executor 模型: {req_e}"}
        if req_p or req_e:
            hub_snap = discover_desktop_hub_status(timeout=0.6, force=False)
            hub_avail = set(hub_snap.get("available_model_ids") or []) if isinstance(hub_snap, dict) else set()
            eff_model, resolved_orch_planner, resolved_orch_executor, orch_settings_json = (
                _resolve_effective_orchestrator_pairing(eff_model, req_p, req_e, available_ids=hub_avail)
            )
    has_custom_orch = bool(orch_settings_json)

    # Validate attachments strictly against UPLOAD_DIR / WORKSPACE_ROOT before routing
    valid_att_paths, att_err = _validate_chat_attachments(attachments)
    if valid_att_paths is None:
        return {"ok": False, "error": att_err}

    # Route DeepSeek models directly to DeepSeek Harness (dsh acp) / Direct DeepSeek API (no agy CLI required)
    if _is_deepseek_model(eff_model):
        return _start_deepseek_chat_run(
            requested_cid=req_cid,
            prompt=prompt,
            model=eff_model,
            valid_att_paths=valid_att_paths,
            eff_perm_mode=eff_perm_mode,
            queue_id=queue_id,
            trigger_mode=trigger_mode,
        )

    agy_bin = _find_agy_bin()
    if not agy_bin:
        return {"ok": False, "error": "未找到官方 agy CLI（请安装 Antigravity CLI 或设置环境变量 AGY_CLI_BIN）"}

    resume_cli_cid = ""
    source_desktop_cid = ""
    desktop_ctx = ""
    delta_ctx = ""
    pending_watermark = ""

    if not is_new:
        if (CLI_CONV / f"{req_cid}.db").is_file():
            resume_cli_cid = req_cid
            parent_d = get_desktop_parent_for_cli(req_cid)
            if parent_d:
                source_desktop_cid = parent_d
        else:
            aliased = get_desktop_cli_alias(req_cid)
            if aliased and _is_valid_cid(aliased) and (CLI_CONV / f"{aliased}.db").is_file():
                resume_cli_cid = aliased
                source_desktop_cid = req_cid
            elif (DESKTOP_BRAIN / req_cid / ".system_generated" / "logs" / "transcript.jsonl").is_file():
                source_desktop_cid = req_cid
                desktop_ctx, pending_watermark = _build_desktop_initial_bridge(req_cid)
            elif (DEEPSEEK_BRAIN / req_cid / ".system_generated" / "logs" / "transcript.jsonl").is_file():
                # Switching from a DeepSeek conversation to an Antigravity model: preserve history context
                source_desktop_cid = req_cid
                desktop_ctx = _build_deepseek_history_bridge(req_cid)

    # Incremental Desktop->CLI Delta Context Bridge on EVERY resumed CLI run linked to a Desktop parent
    if resume_cli_cid and source_desktop_cid and not desktop_ctx:
        wm_iso = get_desktop_bridge_watermark(resume_cli_cid)
        if not wm_iso:
            wm_iso = _get_cli_first_step_time(resume_cli_cid)
        delta_ctx, pending_watermark = _extract_desktop_delta_context(source_desktop_cid, wm_iso)

    parts: list[str] = []
    if desktop_ctx:
        parts.append(desktop_ctx)
        parts.append("【用户在 Antigravity Mobile 手机端针对以上会话的最新指令】")
    elif delta_ctx:
        parts.append(delta_ctx)
    if valid_att_paths:
        att_txt = "\n".join(f"- {ap.as_posix()}" for ap in valid_att_paths)
        if att_txt:
            parts.append(f"【用户从手机上传的无损原始文件/原图（未经压缩，请直接调用 read_file 查看原文件）】\n{att_txt}")
    eff_offload_mode = str(offload_mode or "auto").strip().lower()
    if eff_offload_mode == "on":
        parts.append(
            "【本轮外包指令：用户已在本轮显式开启网页端算力外包，请优先通过 agent-app-offload（offload_task_to_app / offload_batch_subtasks，默认 mode=\"task\" + preferred_model=\"4 Neon\"）将独立写代码模块、重型研发/重构任务以及大文件/PDF/多卷文档解析与产出任务分流到网页端执行并在本地验收；若外包服务暂停/熔断/需登录再自动回退本地。】"
        )
    elif eff_offload_mode == "off":
        parts.append(
            "【本轮外包指令：用户已在本轮显式关闭网页端算力外包，本轮严禁调用 agent-app-offload（offload_task_to_app / offload_batch_subtasks），请直接使用本地算力完成。】"
        )
    clean_p = prompt.strip()
    has_prefix_parts = bool(parts)
    prompt_has_swarm = bool(re.match(r"^/swarm(?:\s|$)", clean_p))
    if swarm_mode and prompt_has_swarm and has_prefix_parts:
        clean_p = re.sub(r"^/swarm(?:\s+|$)", "", clean_p).strip()
    if clean_p:
        parts.append(clean_p)
    full_prompt = "\n\n".join(parts).strip()
    if not full_prompt:
        return {"ok": False, "error": "消息内容不能为空"}
    if swarm_mode and not (full_prompt == "/swarm" or re.match(r"^/swarm\s", full_prompt)):
        full_prompt = "/swarm " + full_prompt
    if len(full_prompt) > 24000:
        full_prompt = full_prompt[-24000:]

    att_metas_acp: list[dict[str, Any]] = [_build_attachment_meta(ap) for ap in valid_att_paths]

    # For standard interactive chat (non-swarm & no custom Orchestrator pairing), prefer live ACP driver.
    # Custom Orchestrator planner/executor pairing MUST bypass `agy acp` (which rejects `--settings` and
    # never calls SetPlanExecute) and execute via `agy -p --settings '{"orchestrator":{...}}'`.
    if not swarm_mode and not has_custom_orch:
        with _ACTIVE_RUNS_LOCK:
            active_cnt = len({id(v) for v in _ACTIVE_RUNS.values() if v.get("running")}) + _PENDING_SPAWNS
            if active_cnt >= _MAX_CONCURRENT_RUNS:
                return {"ok": False, "error": f"当前并发任务数已达上限（{_MAX_CONCURRENT_RUNS}），请等待任务完成或停止后再试"}
            _PENDING_SPAWNS += 1
        try:
            acp_res = _start_acp_chat_run(
                agy_bin=agy_bin,
                eff_model=eff_model,
                eff_perm_mode=eff_perm_mode,
                prompt=prompt,
                full_prompt=full_prompt,
                att_metas=att_metas_acp,
                resume_cli_cid=resume_cli_cid,
                source_desktop_cid=source_desktop_cid,
                pending_watermark=pending_watermark,
                is_new=is_new,
                swarm_mode=swarm_mode,
                queue_id=queue_id,
                trigger_mode=trigger_mode,
                orchestrator_planner=resolved_orch_planner,
                orchestrator_executor=resolved_orch_executor,
            )
            if acp_res is not None:
                return acp_res
        finally:
            with _ACTIVE_RUNS_LOCK:
                _PENDING_SPAWNS = max(0, _PENDING_SPAWNS - 1)

    cmd = _build_cli_chat_cmd(
        agy_bin=agy_bin,
        full_prompt=full_prompt,
        eff_model=eff_model,
        resume_cli_cid=resume_cli_cid,
        settings_json=orch_settings_json,
    )

    with _ACTIVE_RUNS_LOCK:
        active_cnt = len({id(v) for v in _ACTIVE_RUNS.values() if v.get("running")}) + _PENDING_SPAWNS
        if active_cnt >= _MAX_CONCURRENT_RUNS:
            return {"ok": False, "error": f"当前并发任务数已达上限（{_MAX_CONCURRENT_RUNS}），请等待任务完成或停止后再试"}
        _PENDING_SPAWNS += 1

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(WORKSPACE_ROOT),
            env=_build_cli_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_NO_WINDOW,
        )
    except Exception as exc:
        with _ACTIVE_RUNS_LOCK:
            _PENDING_SPAWNS = max(0, _PENDING_SPAWNS - 1)
        return {"ok": False, "error": f"启动 agy CLI 失败: {exc}"}

    watermark_saved = False
    if resume_cli_cid and pending_watermark:
        set_desktop_bridge_watermark(resume_cli_cid, pending_watermark)
        watermark_saved = True

    run_id = uuid.uuid4().hex[:10]
    delta_coalescer = _DeltaCoalescer(run_id)
    pending_key = f"pending-{run_id}"
    init_evt = threading.Event()
    canonical_disp = source_desktop_cid or resume_cli_cid
    att_metas: list[dict[str, Any]] = [dict(a) for a in att_metas_acp]
    img_metas: list[dict[str, Any]] = [dict(a) for a in att_metas if a.get("is_image")]
    started_ts = time.time()
    started_iso = datetime.fromtimestamp(started_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    display_text = prompt.strip()
    run_rec: dict[str, Any] = {
        "run_id": run_id,
        "queue_id": str(queue_id or ""),
        "trigger_mode": str(trigger_mode or "normal"),
        "cid": resume_cli_cid,
        "display_cid": canonical_disp,
        "proc": proc,
        "prompt": prompt,
        "display_text": display_text,
        "attachments": att_metas,
        "images": img_metas,
        "model": eff_model,
        "orchestrator_planner": resolved_orch_planner,
        "orchestrator_executor": resolved_orch_executor,
        "swarm_mode": bool(swarm_mode),
        "tools": [],
        "chunks": [],
        "thinking_chunks": [],
        "segments": [],
        "_seg_chunks": [],
        "_seg_tools": [],
        "_seg_thinking": [],
        "_need_para_sep": False,
        "running": True,
        "canceled": False,
        "cancel_reason": "",
        "timeout_kind": "",
        "timeout_reason": "",
        "started_at": started_ts,
        "started_at_iso": started_iso,
        "stderr": "",
    }
    activity_mon = _RunActivityMonitor(
        run_rec=run_rec,
        run_id=run_id,
        is_swarm=bool(swarm_mode or prompt_has_swarm),
        disk_probe_fn=lambda: _probe_run_disk_activity_sig(run_rec),
        pending_interaction_fn=lambda: _has_pending_interaction_for_run(run_id),
    )
    with _ACTIVE_RUNS_LOCK:
        _PENDING_SPAWNS = max(0, _PENDING_SPAWNS - 1)
        _ACTIVE_RUNS[pending_key] = run_rec
        if resume_cli_cid:
            _ACTIVE_RUNS[resume_cli_cid] = run_rec
        if canonical_disp:
            _ACTIVE_RUNS[canonical_disp] = run_rec
    if canonical_disp:
        cli_start_ev: dict[str, Any] = {
            "type": "run_start",
            "conversation_id": canonical_disp,
            "run_id": run_id,
            "queue_id": str(queue_id or ""),
            "mode": str(trigger_mode or "normal"),
            "prompt": prompt,
            "display_text": display_text,
            "attachments": att_metas,
            "images": img_metas,
            "swarm_mode": bool(swarm_mode),
            "model": eff_model,
            "orchestrator_planner": resolved_orch_planner,
            "orchestrator_executor": resolved_orch_executor,
            "timestamp": started_iso,
            "queue": get_conv_queue_snapshot(canonical_disp),
        }
        if resume_cli_cid and resume_cli_cid != canonical_disp:
            cli_start_ev["aliased_cid"] = resume_cli_cid
        _broadcast_ws(cli_start_ev)

    def _drain_stderr() -> None:
        err_chunks: collections.deque[str] = collections.deque(maxlen=60)
        try:
            if proc.stderr is not None:
                for ln in proc.stderr:
                    s = ln.rstrip("\r\n")
                    if s:
                        activity_mon.touch()
                        err_chunks.append(s[:400])
        except Exception:
            pass
        if err_chunks:
            run_rec["stderr"] = "\n".join(err_chunks)

    def _stream_worker() -> None:
        t_err = threading.Thread(target=_drain_stderr, daemon=True)
        t_err.start()
        cli_watchdog_stop = threading.Event()

        def _cli_activity_watchdog() -> None:
            poll_sec = max(0.05, min(float(AGY_RUN_WATCHDOG_POLL_SEC), 5.0))
            while not cli_watchdog_stop.wait(timeout=poll_sec):
                if run_rec.get("canceled") or proc.poll() is not None:
                    return
                t_kind, t_reason = activity_mon.check()
                if t_kind:
                    if not run_rec.get("timeout_kind"):
                        run_rec["timeout_kind"] = t_kind
                        run_rec["timeout_reason"] = t_reason
                    _terminate_proc_safely(proc)
                    return

        t_wd = threading.Thread(target=_cli_activity_watchdog, name=f"cli-wd-{run_id}", daemon=True)
        t_wd.start()
        bound_cid = resume_cli_cid
        disp_cid = source_desktop_cid or resume_cli_cid
        wm_persisted = watermark_saved
        final_resp = ""
        usage: dict[str, Any] = {}

        def _persist_binding(cli_id: str) -> None:
            nonlocal wm_persisted
            if not cli_id:
                return
            if source_desktop_cid and source_desktop_cid != cli_id:
                set_desktop_cli_alias(source_desktop_cid, cli_id)
                _migrate_conv_queue(cli_id, source_desktop_cid)
                if pending_watermark and not wm_persisted:
                    set_desktop_bridge_watermark(cli_id, pending_watermark)
                    wm_persisted = True
            elif is_new or not source_desktop_cid:
                register_mobile_own_cid(cli_id)

        try:
            if proc.stdout is not None:
                for raw_ln in proc.stdout:
                    activity_mon.touch()
                    s_ln = raw_ln.strip()
                    if not s_ln:
                        continue
                    try:
                        ev = json.loads(s_ln)
                    except Exception:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    ev_t = str(ev.get("event") or "")
                    if ev_t == "init":
                        cid_i = str(ev.get("conversation_id") or "").strip()
                        if cid_i:
                            bound_cid = cid_i
                            disp_cid = source_desktop_cid or cid_i
                            run_rec["cid"] = cid_i
                            run_rec["display_cid"] = disp_cid
                            with _ACTIVE_RUNS_LOCK:
                                _ACTIVE_RUNS[cid_i] = run_rec
                                _ACTIVE_RUNS[disp_cid] = run_rec
                            _persist_binding(cid_i)
                            _migrate_conv_queue(pending_key, disp_cid)
                            if is_new or not canonical_disp or disp_cid != canonical_disp:
                                cli_init_ev: dict[str, Any] = {
                                    "type": "run_init",
                                    "conversation_id": disp_cid,
                                    "run_id": run_id,
                                    "queue_id": str(queue_id or ""),
                                    "mode": str(trigger_mode or "normal"),
                                    "prompt": prompt,
                                    "display_text": display_text,
                                    "attachments": att_metas,
                                    "images": img_metas,
                                    "swarm_mode": bool(swarm_mode),
                                    "model": eff_model,
                                    "orchestrator_planner": resolved_orch_planner,
                                    "orchestrator_executor": resolved_orch_executor,
                                    "timestamp": started_iso,
                                    "queue": get_conv_queue_snapshot(disp_cid),
                                }
                                if cid_i and cid_i != disp_cid:
                                    cli_init_ev["aliased_cid"] = cid_i
                                _broadcast_ws(cli_init_ev)
                            init_evt.set()
                    elif ev_t == "step_update":
                        su = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else {}
                        if not bound_cid and su.get("conversation_id"):
                            bound_cid = str(su["conversation_id"]).strip()
                            disp_cid = source_desktop_cid or bound_cid
                            run_rec["cid"] = bound_cid
                            run_rec["display_cid"] = disp_cid
                            with _ACTIVE_RUNS_LOCK:
                                _ACTIVE_RUNS[bound_cid] = run_rec
                                _ACTIVE_RUNS[disp_cid] = run_rec
                            _persist_binding(bound_cid)
                            _migrate_conv_queue(pending_key, disp_cid)
                            init_evt.set()
                        st_type = str(su.get("step_type") or "")
                        if st_type in ("thinking", "agent_thought", "thought", "reasoning") or su.get("thinking_delta") or su.get("thinking"):
                            th_delta = str(su.get("thinking_delta") or su.get("text_delta") or su.get("thinking") or "")
                            if th_delta:
                                th_len_cli = _record_live_thinking_delta(run_rec, th_delta)
                                _broadcast_ws({
                                    "type": "run_thinking",
                                    "conversation_id": disp_cid or bound_cid or pending_key,
                                    "run_id": run_id,
                                    "delta": th_delta,
                                    "thinking_len": th_len_cli,
                                })
                        elif st_type == "tool":
                            tinfo = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                            tname = str(su.get("tool_name") or tinfo.get("name") or "").strip()
                            raw_st = str(su.get("state") or "").upper()
                            if raw_st in ("ACTIVE", "RUNNING", "PENDING", "IN_PROGRESS"):
                                tstate = "ACTIVE"
                            elif raw_st in ("REJECTED", "CANCELED", "CANCELLED"):
                                tstate = "REJECTED"
                            else:
                                tstate = "DONE"
                            tparams = tinfo.get("parameters") if isinstance(tinfo.get("parameters"), dict) else {}
                            cli_cid_val = str(
                                su.get("call_id")
                                or su.get("tool_call_id")
                                or tinfo.get("call_id")
                                or su.get("step_index")
                                or ""
                            ).strip()
                            if tname:
                                if run_rec["_seg_chunks"]:
                                    _flush_run_segment(run_rec)
                                now_iso_cli = _utc_now_iso_ms()
                                raw_out = su.get("result") if "result" in su else su.get("output")
                                tool_item = _enrich_tool_item(
                                    tname,
                                    tparams,
                                    call_id=cli_cid_val,
                                    state=tstate,
                                    raw_output=raw_out,
                                    step_status=raw_st or tstate,
                                    started_at=now_iso_cli if tstate == "ACTIVE" else "",
                                    completed_at=now_iso_cli if tstate != "ACTIVE" else "",
                                    has_later_turn=(tstate != "ACTIVE"),
                                )
                                idx_t, changed_tool = _upsert_tool_item(
                                    run_rec["tools"],
                                    tool_item,
                                    seg_tools_list=run_rec["_seg_tools"],
                                    fallback_prefix="cli",
                                )
                                stored_cli_tool = run_rec["tools"][idx_t]
                                _close_live_thinking_step(run_rec, str(stored_cli_tool.get("call_id") or ""))
                                if changed_tool:
                                    delta_coalescer.flush()
                                    _broadcast_ws({
                                        "type": "run_tool",
                                        "conversation_id": disp_cid or bound_cid or pending_key,
                                        "run_id": run_id,
                                        "tool": stored_cli_tool,
                                    })
                        elif st_type == "agent_response":
                            _close_live_thinking_step(run_rec)
                            delta = str(su.get("text_delta") or "")
                            if delta:
                                if run_rec.get("_need_para_sep"):
                                    run_rec["_need_para_sep"] = False
                                    tail_prev = "".join(run_rec["chunks"][-2:])
                                    if tail_prev and not tail_prev.endswith("\n\n"):
                                        sep_txt = "\n" if tail_prev.endswith("\n") else "\n\n"
                                        run_rec["chunks"].append(sep_txt)
                                        delta_coalescer.push(disp_cid or bound_cid or pending_key, sep_txt)
                                run_rec["chunks"].append(delta)
                                run_rec["_seg_chunks"].append(delta)
                                delta_coalescer.push(disp_cid or bound_cid or pending_key, delta)
                    elif ev_t == "result":
                        ro = ev.get("result") if isinstance(ev.get("result"), dict) else {}
                        if ro.get("conversation_id") and not bound_cid:
                            bound_cid = str(ro["conversation_id"]).strip()
                            disp_cid = source_desktop_cid or bound_cid
                            run_rec["cid"] = bound_cid
                            run_rec["display_cid"] = disp_cid
                            _persist_binding(bound_cid)
                            _migrate_conv_queue(pending_key, disp_cid)
                            init_evt.set()
                        final_resp = _clean_assistant_text(str(ro.get("response") or ""))
                        if isinstance(ro.get("usage"), dict):
                            usage = dict(ro["usage"])
            poll_sec = max(0.05, min(float(AGY_RUN_WATCHDOG_POLL_SEC), 5.0))
            while proc.poll() is None:
                if run_rec.get("canceled"):
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        _terminate_proc_safely(proc)
                    break
                t_kind_w, t_reason_w = activity_mon.check()
                if t_kind_w:
                    if not run_rec.get("timeout_kind"):
                        run_rec["timeout_kind"] = t_kind_w
                        run_rec["timeout_reason"] = t_reason_w
                    _terminate_proc_safely(proc)
                    try:
                        proc.wait(timeout=3.0)
                    except Exception:
                        pass
                    break
                try:
                    proc.wait(timeout=poll_sec)
                except subprocess.TimeoutExpired:
                    continue
            t_err.join(timeout=2.0)
        except Exception as exc:
            run_rec["stderr"] = (run_rec.get("stderr") or "") + f"\n{exc}"
        finally:
            cli_watchdog_stop.set()
            run_rec["running"] = False
            if not final_resp and run_rec["chunks"]:
                final_resp = _clean_assistant_text("".join(run_rec["chunks"]))
            end_iso = _utc_now_iso_ms()
            is_canceled_cli = bool(run_rec.get("canceled"))
            norm_cli_tools = _normalize_tool_items_for_snapshot(run_rec.get("tools"), mark_active_done=True)
            _close_live_thinking_step(run_rec)
            final_cli_thinking, cli_th_trunc, cli_th_steps, cli_th_dur = _snapshot_live_thinking(run_rec, end_iso)
            cli_turn_dur_ms = _calc_duration_ms(started_iso, end_iso)
            cid_end = disp_cid or bound_cid or run_rec.get("display_cid") or run_rec.get("cid") or pending_key
            if cid_end != pending_key:
                _migrate_conv_queue(pending_key, cid_end)
            if bound_cid and bound_cid != cid_end:
                _migrate_conv_queue(bound_cid, cid_end)
            with _ACTIVE_RUNS_LOCK:
                for k_rm in (pending_key, cid_end, bound_cid, run_rec.get("display_cid") or "", run_rec.get("cid") or ""):
                    if k_rm and _ACTIVE_RUNS.get(k_rm) is run_rec:
                        _ACTIVE_RUNS.pop(k_rm, None)
            init_evt.set()
            delta_coalescer.flush(close=True)
            cancel_reason = str(run_rec.get("cancel_reason") or ("user" if is_canceled_cli else ""))
            end_q_snap = get_conv_queue_snapshot(cid_end)
            alias_end = bound_cid if (bound_cid and bound_cid != cid_end) else ""
            should_drain = False
            if is_canceled_cli:
                cli_segs = _collect_run_segments(
                    run_rec,
                    end_iso=end_iso,
                    fallback_text=final_resp,
                    fallback_tools=norm_cli_tools,
                    fallback_thinking=final_cli_thinking,
                )
                if cancel_reason != "delete" and cli_segs:
                    _record_preserved_interrupted_reply(
                        cid=cid_end,
                        cli_cid=bound_cid,
                        run_id=run_id,
                        user_prompt=display_text,
                        started_iso=started_iso,
                        end_iso=end_iso,
                        model=eff_model,
                        cancel_reason=cancel_reason or "user",
                        segments=cli_segs,
                    )
                ev_c: dict[str, Any] = {
                    "type": "run_canceled",
                    "conversation_id": cid_end,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "reason": cancel_reason or "user",
                    "interrupted": (cancel_reason == "interrupt"),
                    "response": final_resp,
                    "tools": norm_cli_tools,
                    "thinking": final_cli_thinking,
                    "thinking_truncated": cli_th_trunc,
                    "thinking_steps": cli_th_steps,
                    "thinking_duration_ms": cli_th_dur,
                    "started_at": started_iso,
                    "completed_at": end_iso,
                    "duration_ms": cli_turn_dur_ms,
                    "model": eff_model,
                    "timestamp": end_iso,
                    "has_partial": bool(final_resp or norm_cli_tools or final_cli_thinking),
                    "queue": end_q_snap,
                }
                if cli_segs:
                    ev_c["segments"] = cli_segs
                if alias_end:
                    ev_c["aliased_cid"] = alias_end
                _broadcast_ws(ev_c)
                if cancel_reason == "interrupt":
                    should_drain = True
            elif run_rec.get("timeout_kind") or (proc.returncode not in (0, None) and not final_resp):
                t_kind_cli = str(run_rec.get("timeout_kind") or "")
                err_src = str(run_rec.get("timeout_reason") or "") or run_rec.get("stderr") or f"exit code {proc.returncode}"
                err_clean = _sanitize_error_text(err_src)
                err_cat = "timeout" if t_kind_cli else _classify_run_error(err_clean)
                if t_kind_cli:
                    print(f"[{APP_NAME}] CLI run {run_id} ({cid_end}) terminated ({t_kind_cli} timeout): {err_clean}", flush=True)
                    cli_to_segs = _collect_run_segments(
                        run_rec,
                        end_iso=end_iso,
                        fallback_text=final_resp,
                        fallback_tools=norm_cli_tools,
                        fallback_thinking=final_cli_thinking,
                    )
                    if cli_to_segs:
                        _record_preserved_interrupted_reply(
                            cid=cid_end,
                            cli_cid=bound_cid,
                            run_id=run_id,
                            user_prompt=display_text,
                            started_iso=started_iso,
                            end_iso=end_iso,
                            model=eff_model,
                            cancel_reason=f"timeout_{t_kind_cli}",
                            segments=cli_to_segs,
                        )
                ev_e: dict[str, Any] = {
                    "type": "run_error",
                    "conversation_id": cid_end,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "error": err_clean,
                    "error_category": err_cat,
                    "prompt": str(run_rec.get("prompt") or ""),
                    "attachments": [
                        str(a.get("path") or "")
                        for a in (run_rec.get("attachments") or [])
                        if isinstance(a, dict) and a.get("path")
                    ],
                    "model": eff_model,
                    "orchestrator_planner": resolved_orch_planner,
                    "orchestrator_executor": resolved_orch_executor,
                    "swarm_mode": bool(run_rec.get("swarm_mode", False)),
                    "queue": end_q_snap,
                }
                if t_kind_cli:
                    ev_e["timeout_kind"] = t_kind_cli
                    ev_e["response"] = final_resp
                    ev_e["tools"] = norm_cli_tools
                    ev_e["thinking"] = final_cli_thinking
                    ev_e["has_partial"] = bool(final_resp or norm_cli_tools or final_cli_thinking)
                if alias_end:
                    ev_e["aliased_cid"] = alias_end
                _broadcast_ws(ev_e)
                should_drain = err_cat not in ("quota", "rate_limit", "auth")
            else:
                ev_d: dict[str, Any] = {
                    "type": "run_done",
                    "conversation_id": cid_end,
                    "run_id": run_id,
                    "queue_id": str(queue_id or ""),
                    "response": final_resp,
                    "tools": norm_cli_tools,
                    "thinking": final_cli_thinking,
                    "thinking_truncated": cli_th_trunc,
                    "thinking_steps": cli_th_steps,
                    "thinking_duration_ms": cli_th_dur,
                    "started_at": started_iso,
                    "completed_at": end_iso,
                    "duration_ms": cli_turn_dur_ms,
                    "usage": usage,
                    "model": eff_model,
                    "orchestrator_planner": resolved_orch_planner,
                    "orchestrator_executor": resolved_orch_executor,
                    "queue": end_q_snap,
                }
                if alias_end:
                    ev_d["aliased_cid"] = alias_end
                _broadcast_ws(ev_d)
                should_drain = True

            if should_drain and get_conv_queue_snapshot(cid_end):
                threading.Thread(
                    target=_drain_next_queued_run,
                    args=(cid_end,),
                    name=f"queue-drain-{cid_end[:8]}",
                    daemon=True,
                ).start()

    threading.Thread(target=_stream_worker, daemon=True).start()
    if not run_rec["display_cid"]:
        init_evt.wait(timeout=8.0)

    final_cid = str(run_rec.get("display_cid") or run_rec.get("cid") or resume_cli_cid or pending_key)
    if (not run_rec["running"]) and (not run_rec.get("canceled")) and (proc.returncode not in (0, None)) and (not run_rec.get("chunks")):
        err_sync = _sanitize_error_text(run_rec.get("stderr") or f"agy CLI 执行失败 (exit code {proc.returncode})")
        return {
            "ok": False,
            "error": err_sync,
            "error_category": _classify_run_error(err_sync),
            "conversation_id": final_cid,
            "run_id": run_id,
        }
    return {
        "ok": True,
        "conversation_id": final_cid,
        "run_id": run_id,
        "queue_id": str(queue_id or ""),
        "mode": str(trigger_mode or "normal"),
        "created_new": bool(is_new),
        "model": eff_model,
        "orchestrator_planner": resolved_orch_planner,
        "orchestrator_executor": resolved_orch_executor,
        "queue": get_conv_queue_snapshot(final_cid),
    }


# ---------------------------------------------------------------------------
# Auth & CORS Middleware
# ---------------------------------------------------------------------------

def _check_auth(request: web.Request) -> bool:
    cfg = load_or_create_config()
    expected = str(cfg.get("token") or "").strip()
    if not expected:
        return False
    auth_h = str(request.headers.get("Authorization") or "").strip()
    if auth_h.startswith("Bearer ") and secrets.compare_digest(auth_h[7:].strip(), expected):
        return True
    q_tok = str(request.query.get("token") or "").strip()
    if q_tok and secrets.compare_digest(q_tok, expected):
        return True
    return False


_PUBLIC_API_PATHS = {"/api/pair/claim", "/api/local-auth"}
_NO_CORS_PATHS = {"/api/local-auth", "/pair", "/api/files/reveal", "/api/files/open"}
_PREVIEW_IMAGE_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jfif": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
_MAX_IMAGE_PREVIEW_BYTES = 25 * 1024 * 1024
_MAX_PDF_PREVIEW_BYTES = 50 * 1024 * 1024
_MAX_TEXT_PREVIEW_BYTES = 256 * 1024
_MAX_TEXT_PREVIEW_LINES = 2000
_MAX_TEXT_LINE_SCAN_BYTES = 25 * 1024 * 1024
_MAX_TEXT_LINE_SCAN_LINES = 250000

_CODE_EXT_LANG_MAP: dict[str, str] = {
    ".py": "python",
    ".pyw": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".jsx": "jsx",
    ".json": "json",
    ".jsonl": "json",
    ".css": "css",
    ".scss": "scss",
    ".less": "less",
    ".html": "html",
    ".htm": "html",
    ".xml": "xml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
    ".conf": "ini",
    ".cfg": "ini",
    ".tex": "latex",
    ".sty": "latex",
    ".cls": "latex",
    ".bib": "latex",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".ps1": "powershell",
    ".psm1": "powershell",
    ".bat": "batch",
    ".cmd": "batch",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".hpp": "cpp",
    ".rs": "rust",
    ".go": "go",
    ".sql": "sql",
    ".rb": "ruby",
    ".php": "php",
    ".vue": "html",
    ".svelte": "html",
    ".gradle": "groovy",
    ".properties": "ini",
    ".pbtxt": "protobuf",
    ".proto": "protobuf",
}


def _is_strict_loopback_request(request: web.Request, *, allow_same_origin_iframe: bool = False) -> bool:
    """Only allow direct localhost/127.0.0.1 same-origin requests (never via proxy/tunnel/LAN/cross-site)."""
    if _is_via_public_tunnel(request):
        return False
    if not _is_loopback_ip(request.remote):
        return False
    host_hdr = str(request.headers.get("Host") or "").strip()
    m_host = _LOOPBACK_HOST_RE.match(host_hdr)
    if not m_host:
        return False
    host_port = int(m_host.group(1)) if m_host.group(1) else 80
    if host_port != PORT:
        return False
    sfs = str(request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sfs and sfs not in ("same-origin", "none"):
        return False
    sfd = str(request.headers.get("Sec-Fetch-Dest") or "").strip().lower()
    if sfd in ("iframe", "frame", "object", "embed"):
        if not (allow_same_origin_iframe and sfd == "iframe" and sfs == "same-origin"):
            return False
    origin = str(request.headers.get("Origin") or "").strip()
    if origin:
        if origin.lower() == "null":
            return False
        try:
            po = urllib.parse.urlparse(origin)
            if (
                po.scheme != "http"
                or (po.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1")
                or (po.port or 80) != PORT
                or po.path not in ("", "/")
            ):
                return False
        except Exception:
            return False
    return True


def _apply_common_sec_headers(resp: web.StreamResponse) -> None:
    if not resp.prepared:
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")


def _etag_matches(if_none_match: str, rev: str) -> bool:
    raw = str(if_none_match or "").strip()
    if not raw or not rev:
        return False
    if raw == "*":
        return True
    for part in raw.split(","):
        tok = part.strip()
        if tok.startswith(("W/", "w/")):
            tok = tok[2:].strip()
        if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
            tok = tok[1:-1]
        if tok == rev:
            return True
    return False


def _prepare_json_etag_payload(
    payload: dict[str, Any],
    if_none_match: str,
    accept_encoding: str,
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
    compress: bool = True,
    inject_revision: bool = True,
    allow_304: bool = True,
    etag_payload: dict[str, Any] | None = None,
) -> tuple[int, bytes | None, dict[str, str]]:
    """Serialize payload, compute weak ETag, check 304, and return (status, body_or_None, headers)."""
    if etag_payload is not None:
        hash_bytes = json.dumps(etag_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        rev = hashlib.blake2b(hash_bytes, digest_size=8).hexdigest()
        raw_bytes = b""
    else:
        raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        rev = hashlib.blake2b(raw_bytes, digest_size=8).hexdigest()
    etag = f'W/"{rev}"'
    out_headers: dict[str, str] = {
        "ETag": etag,
        "X-Revision": rev,
        "Cache-Control": "no-store",
        "Vary": "Accept-Encoding",
    }
    if headers:
        out_headers.update(headers)
    if allow_304 and status == 200 and _etag_matches(if_none_match, rev):
        return 304, None, out_headers

    if etag_payload is not None:
        raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    if inject_revision and raw_bytes.endswith(b"}"):
        if len(raw_bytes) == 2:
            body_bytes = f'{{"revision":"{rev}"}}'.encode("ascii")
        else:
            body_bytes = raw_bytes[:-1] + f',"revision":"{rev}"}}'.encode("ascii")
    else:
        body_bytes = raw_bytes

    accept_enc = str(accept_encoding or "").lower()
    if compress and len(body_bytes) >= 1024 and "gzip" in accept_enc:
        gz_rev = hashlib.blake2b(raw_bytes, digest_size=8).hexdigest() if etag_payload is not None else rev
        gz_key = (gz_rev, inject_revision)
        gz_bytes: bytes | None = None
        with _GZIP_CACHE_LOCK:
            gz_bytes = _GZIP_CACHE.get(gz_key)
            if gz_bytes is not None:
                _GZIP_CACHE.move_to_end(gz_key)
        if gz_bytes is None:
            gz_bytes = gzip.compress(body_bytes, compresslevel=5)
            with _GZIP_CACHE_LOCK:
                _GZIP_CACHE[gz_key] = gz_bytes
                _GZIP_CACHE.move_to_end(gz_key)
                while len(_GZIP_CACHE) > _GZIP_CACHE_MAX:
                    _GZIP_CACHE.popitem(last=False)
        out_headers["Content-Encoding"] = "gzip"
        return status, gz_bytes, out_headers

    return status, body_bytes, out_headers


def _build_prepared_json_response(
    out_status: int,
    body_bytes: bytes | None,
    out_headers: dict[str, str],
) -> web.Response:
    if out_status == 304 or body_bytes is None:
        return web.Response(status=out_status, headers=out_headers)
    return web.Response(
        body=body_bytes,
        status=out_status,
        content_type="application/json",
        charset="utf-8",
        headers=out_headers,
    )


def _json_response_with_etag(
    request: web.Request,
    payload: dict[str, Any],
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
    compress: bool = True,
    inject_revision: bool = True,
    allow_304: bool = True,
) -> web.Response:
    out_status, body_bytes, out_headers = _prepare_json_etag_payload(
        payload,
        request.headers.get("If-None-Match", ""),
        request.headers.get("Accept-Encoding", ""),
        status=status,
        headers=headers,
        compress=compress,
        inject_revision=inject_revision,
        allow_304=allow_304,
    )
    return _build_prepared_json_response(out_status, body_bytes, out_headers)


async def _json_response_with_etag_async(
    request: web.Request,
    payload: dict[str, Any],
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
    compress: bool = True,
    inject_revision: bool = True,
    allow_304: bool = True,
) -> web.Response:
    """Offload JSON serialization, hashing, and gzip compression off the asyncio event loop."""
    if_none_match = request.headers.get("If-None-Match", "")
    accept_enc = request.headers.get("Accept-Encoding", "")
    out_status, body_bytes, out_headers = await asyncio.to_thread(
        _prepare_json_etag_payload,
        payload,
        if_none_match,
        accept_enc,
        status=status,
        headers=headers,
        compress=compress,
        inject_revision=inject_revision,
        allow_304=allow_304,
    )
    return _build_prepared_json_response(out_status, body_bytes, out_headers)


@web.middleware
async def cors_and_auth_middleware(request: web.Request, handler):
    norm_path = request.path.rstrip("/") or "/"
    is_no_cors = norm_path in _NO_CORS_PATHS
    if request.method == "OPTIONS":
        if is_no_cors:
            return web.Response(
                status=403,
                headers={"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"},
            )
        return web.Response(
            status=204,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": "Authorization, Content-Type, X-Requested-With, If-None-Match",
                "Access-Control-Expose-Headers": "ETag, X-Revision, X-APK-SHA256, X-APK-Version-Code, X-APK-Version-Name, X-APK-Source",
                "Access-Control-Max-Age": "86400",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
        )
    path = request.path
    if (path.startswith("/api/") and path not in _PUBLIC_API_PATHS) or path == "/ws":
        if not _check_auth(request):
            err_headers = {
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            }
            if not is_no_cors:
                err_headers["Access-Control-Allow-Origin"] = "*"
            return web.json_response(
                {"ok": False, "error": "Unauthorized: invalid or missing token"},
                status=401,
                headers=err_headers,
            )
    try:
        resp = await handler(request)
    except web.HTTPException as ex:
        resp = ex
    except Exception:
        if path.startswith("/api/"):
            resp = web.json_response(
                {"ok": False, "error": "服务端处理异常，请稍后重试", "retryable": True},
                status=500,
                headers={"Cache-Control": "no-store"},
            )
        else:
            raise
    _apply_common_sec_headers(resp)
    if not resp.prepared and not is_no_cors:
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type, X-Requested-With, If-None-Match"
        resp.headers["Access-Control-Expose-Headers"] = "ETag, X-Revision, X-APK-SHA256, X-APK-Version-Code, X-APK-Version-Name, X-APK-Source"
    return resp


async def handle_local_auth(request: web.Request) -> web.Response:
    """Zero-input auto-login exclusively for local desktop workbench opened on 127.0.0.1 / localhost."""
    sec_headers = {"Cache-Control": "no-store", "Vary": "Origin", "X-Frame-Options": "DENY"}
    if not _is_strict_loopback_request(request):
        return web.json_response(
            {"ok": False, "error": f"本机自动登录仅允许在电脑本机 http://127.0.0.1:{PORT} 访问"},
            status=403,
            headers=sec_headers,
        )
    cfg = load_or_create_config()
    host_hdr = str(request.headers.get("Host") or f"127.0.0.1:{PORT}").strip()
    return web.json_response(
        {
            "ok": True,
            "local": True,
            "url": f"http://{host_hdr}",
            "token": str(cfg.get("token") or ""),
            "hostname": socket.gethostname(),
            "default_model": cfg.get("default_model", "gemini-4-neon-medium"),
            "port": PORT,
        },
        headers=sec_headers,
    )


# ---------------------------------------------------------------------------
# In-App APK Self-Update & Dual-Source (Local dist/ + GitHub Releases) Helpers
# ---------------------------------------------------------------------------

_LATEST_APK_META_FILENAME = "latest_apk_meta.json"
_APK_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_APK_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.apk$", re.IGNORECASE)
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_GITHUB_API_BASE_URL = "https://api.github.com"
_GITHUB_RELEASE_CACHE_TTL_SEC = 600.0
_GITHUB_RELEASE_FAIL_TTL_SEC = 120.0
_GITHUB_RELEASE_TIMEOUT_SEC = 4.0
_GITHUB_APK_DOWNLOAD_TIMEOUT_SEC = 20.0
_MAX_GITHUB_APK_BYTES = 100 * 1024 * 1024

_APK_UPDATE_CACHE_LOCK = threading.Lock()
_APK_UPDATE_CACHE_KEY: tuple[str, int, int, int] | None = None
_APK_UPDATE_CACHE_VAL: dict[str, Any] | None = None

_GITHUB_RELEASE_CACHE_LOCK = threading.Lock()
_GITHUB_RELEASE_FETCH_LOCK = threading.Lock()
_GITHUB_RELEASE_CACHE: dict[str, Any] = {
    "repo": "",
    "checked_at": 0.0,
    "ok": False,
    "data": None,
}


def _compute_file_sha256(file_path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _format_utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_semver_tuple(raw: str) -> tuple[int, ...]:
    s = str(raw or "").strip()
    if not s:
        return ()
    m = re.match(r"^[vV]?(\d+(?:\.\d+)*)", s)
    if not m:
        m = re.search(r"(\d+(?:\.\d+)+)", s)
    if not m:
        return ()
    try:
        return tuple(int(part) for part in m.group(1).split("."))
    except ValueError:
        return ()


def _compare_semver(a: str, b: str) -> int:
    ta = _parse_semver_tuple(a)
    tb = _parse_semver_tuple(b)
    if not ta or not tb:
        return 0
    n = max(len(ta), len(tb))
    pa = ta + (0,) * (n - len(ta))
    pb = tb + (0,) * (n - len(tb))
    if pa > pb:
        return 1
    if pa < pb:
        return -1
    return 0


def _parse_apk_manifest_version(apk_path: pathlib.Path) -> tuple[int | None, str | None]:
    """Extract `(versionCode, versionName)` directly from binary AndroidManifest.xml (AXML) inside an APK."""
    try:
        with zipfile.ZipFile(apk_path, "r") as zf:
            data = zf.read("AndroidManifest.xml")
    except Exception:
        return None, None

    data_len = len(data)
    if data_len < 8:
        return None, None
    try:
        file_type, file_hdr_size, _file_size = struct.unpack_from("<HHI", data, 0)
        if file_type != 0x0003 or file_hdr_size < 8 or file_hdr_size > data_len:
            return None, None

        pos = file_hdr_size
        strings: list[str] = []
        res_ids: list[int] = []
        version_code: int | None = None
        version_name: str | None = None

        while pos + 8 <= data_len:
            chunk_type, hdr_size, chunk_size = struct.unpack_from("<HHI", data, pos)
            if chunk_size < 8 or hdr_size < 8 or pos + chunk_size > data_len:
                break
            chunk_end = pos + chunk_size

            if chunk_type == 0x0001 and hdr_size >= 28 and pos + 28 <= chunk_end:
                # RES_STRING_POOL_TYPE
                string_count, _style_count, flags, strings_start, _styles_start = struct.unpack_from("<IIIII", data, pos + 8)
                is_utf8 = bool(flags & 0x0100)
                offsets_base = pos + hdr_size
                data_base = pos + strings_start
                strings = []
                for idx in range(string_count):
                    off_pos = offsets_base + idx * 4
                    if off_pos + 4 > chunk_end:
                        break
                    rel_off = struct.unpack_from("<I", data, off_pos)[0]
                    s_pos = data_base + rel_off
                    if s_pos >= chunk_end:
                        strings.append("")
                        continue
                    if is_utf8:
                        b0 = data[s_pos]
                        s_pos += 1
                        if b0 & 0x80:
                            s_pos += 1
                        if s_pos >= chunk_end:
                            strings.append("")
                            continue
                        b1 = data[s_pos]
                        s_pos += 1
                        if b1 & 0x80:
                            if s_pos >= chunk_end:
                                strings.append("")
                                continue
                            byte_len = ((b1 & 0x7F) << 8) | data[s_pos]
                            s_pos += 1
                        else:
                            byte_len = b1
                        raw_s = data[s_pos : min(s_pos + byte_len, chunk_end)]
                        strings.append(raw_s.decode("utf-8", errors="replace"))
                    else:
                        if s_pos + 2 > chunk_end:
                            strings.append("")
                            continue
                        u16 = struct.unpack_from("<H", data, s_pos)[0]
                        s_pos += 2
                        if u16 & 0x8000:
                            if s_pos + 2 > chunk_end:
                                strings.append("")
                                continue
                            u16_low = struct.unpack_from("<H", data, s_pos)[0]
                            s_pos += 2
                            char_len = ((u16 & 0x7FFF) << 16) | u16_low
                        else:
                            char_len = u16
                        raw_s = data[s_pos : min(s_pos + char_len * 2, chunk_end)]
                        strings.append(raw_s.decode("utf-16-le", errors="replace"))

            elif chunk_type == 0x0180:
                # RES_XML_RESOURCE_MAP_TYPE
                cnt = max(0, (chunk_size - hdr_size) // 4)
                if cnt > 0 and pos + hdr_size + cnt * 4 <= chunk_end:
                    res_ids = list(struct.unpack_from(f"<{cnt}I", data, pos + hdr_size))

            elif chunk_type == 0x0102:
                # RES_XML_START_ELEMENT_TYPE
                ext_start = pos + hdr_size
                if ext_start + 20 <= chunk_end:
                    _ns_idx, name_idx, attr_start, attr_size, attr_count, _id_i, _cls_i, _sty_i = struct.unpack_from(
                        "<iiHHHHHH", data, ext_start
                    )
                    elem_name = strings[name_idx] if 0 <= name_idx < len(strings) else ""
                    if elem_name == "manifest" and attr_size >= 20:
                        for idx in range(attr_count):
                            a_pos = ext_start + attr_start + idx * attr_size
                            if a_pos + 20 > chunk_end:
                                break
                            _a_ns, a_name, a_raw, _tv_size, _tv_res0, tv_type, tv_data = struct.unpack_from("<iiiHBBI", data, a_pos)
                            attr_name = strings[a_name] if 0 <= a_name < len(strings) else ""
                            attr_res_id = res_ids[a_name] if 0 <= a_name < len(res_ids) else 0
                            if attr_res_id == 0x0101021B or attr_name == "versionCode":
                                if tv_type in (0x10, 0x11):
                                    version_code = int(tv_data)
                                elif tv_type == 0x03 and 0 <= tv_data < len(strings):
                                    try:
                                        version_code = int(strings[tv_data].strip())
                                    except ValueError:
                                        pass
                                elif 0 <= a_raw < len(strings):
                                    try:
                                        version_code = int(strings[a_raw].strip())
                                    except ValueError:
                                        pass
                            elif attr_res_id == 0x0101021C or attr_name == "versionName":
                                if tv_type == 0x03 and 0 <= tv_data < len(strings):
                                    version_name = strings[tv_data].strip()
                                elif 0 <= a_raw < len(strings):
                                    version_name = strings[a_raw].strip()
                                elif tv_type in (0x10, 0x11):
                                    version_name = str(tv_data)
                        break

            pos += chunk_size
        return version_code, (version_name or None)
    except Exception:
        return None, None


def _clone_apk_info(info: dict[str, Any]) -> dict[str, Any]:
    out = dict(info)
    if isinstance(out.get("changelog"), list):
        out["changelog"] = list(out["changelog"])
    return out


def _get_local_apk_update_info(force: bool = False) -> dict[str, Any]:
    """`(apk_path, mtime_ns, size_bytes, meta_mtime_ns)`-cached metadata reader for local `dist/` APK."""
    global _APK_UPDATE_CACHE_KEY, _APK_UPDATE_CACHE_VAL
    apk_name, apk_p = _resolve_current_apk()
    try:
        if not apk_p.is_file():
            raise FileNotFoundError(apk_p)
        apk_st = apk_p.stat()
    except OSError:
        return {
            "available": False,
            "apk_name": apk_name,
            "version_code": 0,
            "version_name": "",
            "size_bytes": 0,
            "sha256": "",
            "built_at": "",
            "changelog": [],
            "download_path": "/download/apk",
        }

    size_bytes = int(apk_st.st_size)
    mtime_ns = int(apk_st.st_mtime_ns)
    meta_path = DIST_DIR / _LATEST_APK_META_FILENAME
    try:
        meta_mtime_ns = int(meta_path.stat().st_mtime_ns) if meta_path.is_file() else 0
    except OSError:
        meta_mtime_ns = 0

    cache_key = (str(apk_p), mtime_ns, size_bytes, meta_mtime_ns)
    if not force:
        with _APK_UPDATE_CACHE_LOCK:
            if _APK_UPDATE_CACHE_KEY == cache_key and _APK_UPDATE_CACHE_VAL is not None:
                return _clone_apk_info(_APK_UPDATE_CACHE_VAL)

    sha256 = _compute_file_sha256(apk_p)
    built_at = _format_utc_iso(apk_st.st_mtime)
    version_code: int | None = None
    version_name: str | None = None
    changelog: list[str] = []

    meta_valid = False
    meta_obj: dict[str, Any] | None = None
    if meta_mtime_ns > 0:
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                meta_name = str(loaded.get("apk_name") or "").strip()
                meta_size = loaded.get("size_bytes")
                meta_sha = str(loaded.get("sha256") or "").strip().lower()
                sha_matches = (not meta_sha) or (bool(_APK_SHA256_RE.match(meta_sha)) and meta_sha == sha256)
                if (
                    meta_name == apk_name
                    and isinstance(meta_size, int)
                    and not isinstance(meta_size, bool)
                    and int(meta_size) == size_bytes
                    and sha_matches
                ):
                    meta_valid = True
                    meta_obj = loaded
        except Exception:
            meta_valid = False

    if meta_valid and meta_obj is not None:
        raw_vc = meta_obj.get("version_code")
        if isinstance(raw_vc, int) and not isinstance(raw_vc, bool) and raw_vc > 0:
            version_code = int(raw_vc)
        elif isinstance(raw_vc, str) and raw_vc.strip().isdigit() and int(raw_vc.strip()) > 0:
            version_code = int(raw_vc.strip())
        raw_vn = str(meta_obj.get("version_name") or "").strip()
        if raw_vn:
            version_name = raw_vn
        raw_built = str(meta_obj.get("built_at") or "").strip()
        if raw_built:
            built_at = raw_built
        raw_cl = meta_obj.get("changelog")
        if isinstance(raw_cl, list):
            changelog = [str(item).strip() for item in raw_cl if str(item).strip()][:20]

    if version_code is None or not version_name:
        axml_vc, axml_vn = _parse_apk_manifest_version(apk_p)
        if version_code is None and axml_vc is not None and axml_vc > 0:
            version_code = axml_vc
        if not version_name and axml_vn:
            version_name = axml_vn

    if version_code is None:
        version_code = _DEFAULT_APK_VERSION_CODE
    if not version_name:
        version_name = APP_VERSION

    result: dict[str, Any] = {
        "available": True,
        "apk_name": apk_name,
        "version_code": int(version_code),
        "version_name": str(version_name),
        "size_bytes": size_bytes,
        "sha256": sha256,
        "built_at": built_at,
        "changelog": changelog,
        "download_path": "/download/apk",
    }
    with _APK_UPDATE_CACHE_LOCK:
        _APK_UPDATE_CACHE_KEY = cache_key
        _APK_UPDATE_CACHE_VAL = _clone_apk_info(result)
    return _clone_apk_info(result)


def _resolve_github_update_repo() -> str:
    """Resolve GitHub `owner/repo` for Releases update checks (env > mobile_config.json > DEFAULT_GITHUB_REPO; empty disables)."""
    if "AGY_GITHUB_REPO" in os.environ:
        raw = str(os.environ.get("AGY_GITHUB_REPO") or "").strip()
    else:
        try:
            cfg = load_or_create_config()
        except Exception:
            cfg = {}
        if "github_update_repo" in cfg:
            raw = str(cfg.get("github_update_repo") or "").strip()
        else:
            raw = DEFAULT_GITHUB_REPO
    if not raw or ".." in raw or not _GITHUB_REPO_RE.match(raw):
        return ""
    return raw


def _is_allowed_github_download_url(url: str) -> bool:
    """Strict allowlist for GitHub Release APK downloads: HTTPS only on `github.com` or `*.githubusercontent.com`."""
    raw = str(url or "").strip()
    if not raw or any(ch in raw for ch in ("\r", "\n", "\x00", " ")):
        return False
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return False
    if parsed.scheme.lower() != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.port not in (None, 443):
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host == "github.com":
        return True
    if host.endswith(".githubusercontent.com") and len(host) > len(".githubusercontent.com"):
        labels = host.split(".")
        if all(lbl and not lbl.startswith("-") and not lbl.endswith("-") for lbl in labels):
            return True
    return False


class _GitHubRedirectBlockedError(ValueError):
    """Raised when an upstream redirect leaves the strict GitHub download host allowlist."""


class _GitHubSafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        if not _is_allowed_github_download_url(target):
            raise _GitHubRedirectBlockedError("Blocked redirect outside GitHub download allowlist")
        next_req = super().redirect_request(req, fp, code, msg, headers, target)
        if next_req is not None:
            try:
                old_host = (urllib.parse.urlparse(req.full_url).hostname or "").lower()
                new_host = (urllib.parse.urlparse(target).hostname or "").lower()
                if old_host != new_host:
                    next_req.remove_header("Authorization")
                    next_req.remove_header("Cookie")
            except Exception:
                pass
        return next_req


def _open_github_url(
    url: str,
    *,
    headers: dict[str, str],
    timeout: float,
    enforce_download_allowlist: bool = False,
):
    """Open a GitHub API or Release asset URL using system proxy with clean direct fallback."""
    if enforce_download_allowlist and not _is_allowed_github_download_url(url):
        raise ValueError("URL rejected by GitHub download allowlist")

    extra_handlers: list[Any] = [_GitHubSafeRedirectHandler()] if enforce_download_allowlist else []
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    is_loopback = host in ("127.0.0.1", "localhost", "::1")

    req = urllib.request.Request(url, headers=headers, method="GET")
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), *extra_handlers)
    if is_loopback:
        return direct_opener.open(req, timeout=timeout)

    sys_opener = urllib.request.build_opener(*extra_handlers)
    t0 = time.monotonic()
    try:
        return sys_opener.open(req, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, OSError, TimeoutError):
        has_proxies = bool(urllib.request.getproxies())
        elapsed = time.monotonic() - t0
        remaining = max(1.0, min(timeout, timeout - elapsed + 1.0))
        if has_proxies and elapsed < max(timeout, 1.5):
            return direct_opener.open(req, timeout=remaining)
        raise


def _parse_github_release_changelog(body: str) -> list[str]:
    text = re.sub(r"<!--.*?-->", "", str(body or ""), flags=re.DOTALL)
    bullets: list[str] = []
    plain: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.match(r"^[-*_]{3,}$", line) or re.match(r"^\|[\s:|-]+\|$", line):
            continue
        if re.match(r"^(?:sha[-_ ]?256|version[_ ]?code)\s*[:=]", line, re.IGNORECASE):
            continue
        m_bullet = re.match(r"^(?:[-*•·]+|\d+[.)])\s+(.+)$", line)
        if m_bullet:
            cleaned = m_bullet.group(1).strip()
            if cleaned and not re.match(r"^[0-9a-fA-F]{64}\b", cleaned):
                bullets.append(cleaned[:240])
            continue
        if line.startswith("#"):
            continue
        if not re.match(r"^[0-9a-fA-F]{64}\b", line):
            plain.append(line[:240])
    chosen = bullets if bullets else plain
    return chosen[:12]


def _parse_github_release_payload(repo: str, raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    tag_name = str(raw.get("tag_name") or "").strip()
    release_name = str(raw.get("name") or "").strip()
    version_name = re.sub(r"^[vV](?=\d)", "", tag_name).strip()
    if not _parse_semver_tuple(version_name):
        m_alt = re.search(r"v?(\d+(?:\.\d+)+)", release_name)
        if m_alt:
            version_name = m_alt.group(1)

    body = str(raw.get("body") or "")
    html_url = str(raw.get("html_url") or "").strip()
    if html_url and not html_url.startswith("https://github.com/"):
        html_url = ""
    published_at = str(raw.get("published_at") or raw.get("created_at") or "").strip()
    changelog = _parse_github_release_changelog(body)

    version_code = 0
    m_vc = re.search(r"(?:version[_ ]?code|build)\s*[:=#]?\s*(\d{1,6})\b", body, re.IGNORECASE)
    if m_vc:
        try:
            vc_val = int(m_vc.group(1))
            if vc_val > 0:
                version_code = vc_val
        except ValueError:
            pass

    apk_candidates: list[tuple[int, str, int, str, str]] = []
    raw_assets = raw.get("assets")
    if isinstance(raw_assets, list):
        for asset in raw_assets:
            if not isinstance(asset, dict):
                continue
            raw_aname = str(asset.get("name") or "").strip().replace("\\", "/")
            aname = pathlib.PurePosixPath(raw_aname).name
            if not aname or not _SAFE_APK_NAME_RE.match(aname):
                continue
            dl_url = str(asset.get("browser_download_url") or "").strip()
            if not _is_allowed_github_download_url(dl_url):
                continue
            raw_sz = asset.get("size")
            asize = int(raw_sz) if isinstance(raw_sz, int) and not isinstance(raw_sz, bool) and raw_sz >= 0 else 0
            sha_val = ""
            raw_digest = str(asset.get("digest") or "").strip()
            if raw_digest:
                cand_sha = re.sub(r"^sha256:", "", raw_digest, flags=re.IGNORECASE).strip().lower()
                if _APK_SHA256_RE.match(cand_sha):
                    sha_val = cand_sha
            if not sha_val and body:
                m_named = re.search(rf"\b([0-9a-fA-F]{{64}})\s+\*?{re.escape(aname)}\b", body)
                if m_named:
                    sha_val = m_named.group(1).lower()
                else:
                    m_sha = re.search(r"sha[-_ ]?256\s*[:=]\s*`?([0-9a-fA-F]{64})`?", body, re.IGNORECASE)
                    if m_sha:
                        sha_val = m_sha.group(1).lower()
            low = aname.lower()
            priority = 0
            if "antigravity" in low:
                priority += 2
            if "universal" in low:
                priority += 1
            apk_candidates.append((priority, aname, asize, dl_url, sha_val))

    apk_name = ""
    size_bytes = 0
    browser_download_url = ""
    sha256 = ""
    if apk_candidates:
        apk_candidates.sort(key=lambda item: item[0], reverse=True)
        _, apk_name, size_bytes, browser_download_url, sha256 = apk_candidates[0]

    return {
        "repo": repo,
        "tag_name": tag_name,
        "version_code": version_code,
        "version_name": version_name,
        "apk_name": apk_name,
        "size_bytes": size_bytes,
        "sha256": sha256,
        "built_at": published_at,
        "published_at": published_at,
        "changelog": changelog,
        "release_url": html_url,
        "has_apk": bool(apk_name and browser_download_url),
        "_browser_download_url": browser_download_url,
    }


def _get_github_latest_release(repo: str, force: bool = False) -> dict[str, Any] | None:
    """Fetch & cache latest GitHub Release for `repo` (10-min TTL, 4s timeout, graceful offline fallback)."""
    if not repo:
        return None
    now = time.monotonic()
    if not force:
        with _GITHUB_RELEASE_CACHE_LOCK:
            if _GITHUB_RELEASE_CACHE["repo"] == repo and _GITHUB_RELEASE_CACHE["checked_at"] > 0:
                ttl = _GITHUB_RELEASE_CACHE_TTL_SEC if _GITHUB_RELEASE_CACHE["ok"] else _GITHUB_RELEASE_FAIL_TTL_SEC
                if (now - float(_GITHUB_RELEASE_CACHE["checked_at"])) < ttl:
                    return copy.deepcopy(_GITHUB_RELEASE_CACHE["data"])

    with _GITHUB_RELEASE_FETCH_LOCK:
        now2 = time.monotonic()
        if not force:
            with _GITHUB_RELEASE_CACHE_LOCK:
                if _GITHUB_RELEASE_CACHE["repo"] == repo and _GITHUB_RELEASE_CACHE["checked_at"] > 0:
                    ttl = _GITHUB_RELEASE_CACHE_TTL_SEC if _GITHUB_RELEASE_CACHE["ok"] else _GITHUB_RELEASE_FAIL_TTL_SEC
                    if (now2 - float(_GITHUB_RELEASE_CACHE["checked_at"])) < ttl:
                        return copy.deepcopy(_GITHUB_RELEASE_CACHE["data"])

        api_url = f"{_GITHUB_API_BASE_URL.rstrip('/')}/repos/{repo}/releases/latest"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"Antigravity-Link-Server/{APP_VERSION}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        parsed_release: dict[str, Any] | None = None
        ok = False
        try:
            with _open_github_url(
                api_url,
                headers=headers,
                timeout=_GITHUB_RELEASE_TIMEOUT_SEC,
                enforce_download_allowlist=False,
            ) as resp:
                raw_bytes = resp.read(1024 * 1024 + 1)
                if len(raw_bytes) <= 1024 * 1024:
                    payload = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                    if isinstance(payload, dict) and not payload.get("draft"):
                        parsed_release = _parse_github_release_payload(repo, payload)
                        ok = parsed_release is not None
        except Exception:
            parsed_release = None
            ok = False

        with _GITHUB_RELEASE_CACHE_LOCK:
            _GITHUB_RELEASE_CACHE["repo"] = repo
            _GITHUB_RELEASE_CACHE["checked_at"] = time.monotonic()
            _GITHUB_RELEASE_CACHE["ok"] = ok
            _GITHUB_RELEASE_CACHE["data"] = copy.deepcopy(parsed_release)
        return copy.deepcopy(parsed_release)


def _project_public_github_release(gh: dict[str, Any] | None, fallback_repo: str) -> dict[str, Any] | None:
    if not isinstance(gh, dict):
        return None
    return {
        "repo": str(gh.get("repo") or fallback_repo),
        "tag_name": str(gh.get("tag_name") or ""),
        "version_code": int(gh.get("version_code") or 0),
        "version_name": str(gh.get("version_name") or ""),
        "apk_name": str(gh.get("apk_name") or ""),
        "size_bytes": int(gh.get("size_bytes") or 0),
        "sha256": str(gh.get("sha256") or ""),
        "built_at": str(gh.get("built_at") or ""),
        "published_at": str(gh.get("published_at") or ""),
        "changelog": list(gh.get("changelog") or []),
        "release_url": str(gh.get("release_url") or ""),
        "has_apk": bool(gh.get("has_apk")),
    }


def _get_latest_apk_update_info(force: bool = False) -> dict[str, Any]:
    """Unified dual-source APK & server update metadata comparing local `dist/` APK against GitHub Releases."""
    local = _get_local_apk_update_info(force=force)
    github_repo = _resolve_github_update_repo()
    gh = _get_github_latest_release(github_repo, force=force) if github_repo else None

    server_update_available = bool(
        gh
        and gh.get("version_name")
        and _compare_semver(str(gh["version_name"]), APP_VERSION) > 0
    )
    local_avail = bool(local.get("available"))
    gh_has_apk = bool(gh and gh.get("has_apk") and gh.get("apk_name") and gh.get("_browser_download_url"))

    use_github = False
    if gh_has_apk and gh is not None:
        if not local_avail:
            use_github = True
        else:
            local_vc = int(local.get("version_code") or 0)
            gh_vc = int(gh.get("version_code") or 0)
            if gh_vc > 0 and local_vc > 0:
                use_github = gh_vc > local_vc
            else:
                use_github = _compare_semver(str(gh.get("version_name") or ""), str(local.get("version_name") or "")) > 0

    gh_public = _project_public_github_release(gh, github_repo)

    if use_github and gh is not None:
        return {
            "available": True,
            "source": "github",
            "apk_name": str(gh.get("apk_name") or ""),
            "version_code": int(gh.get("version_code") or 0),
            "version_name": str(gh.get("version_name") or ""),
            "size_bytes": int(gh.get("size_bytes") or 0),
            "sha256": str(gh.get("sha256") or ""),
            "built_at": str(gh.get("built_at") or ""),
            "changelog": list(gh.get("changelog") or []),
            "download_path": "/download/apk?source=github",
            "release_url": str(gh.get("release_url") or ""),
            "github_repo": github_repo,
            "github_latest": gh_public,
            "server_update_available": server_update_available,
        }

    rel_url = ""
    if gh and gh.get("release_url"):
        if server_update_available or (
            local_avail and _compare_semver(str(gh.get("version_name") or ""), str(local.get("version_name") or "")) == 0
        ):
            rel_url = str(gh.get("release_url") or "")

    return {
        "available": local_avail,
        "source": "local",
        "apk_name": str(local.get("apk_name") or ""),
        "version_code": int(local.get("version_code") or 0),
        "version_name": str(local.get("version_name") or ""),
        "size_bytes": int(local.get("size_bytes") or 0),
        "sha256": str(local.get("sha256") or ""),
        "built_at": str(local.get("built_at") or ""),
        "changelog": list(local.get("changelog") or []),
        "download_path": "/download/apk",
        "release_url": rel_url,
        "github_repo": github_repo,
        "github_latest": gh_public,
        "server_update_available": server_update_available,
    }


# ---------------------------------------------------------------------------
# HTTP & WebSocket Handlers
# ---------------------------------------------------------------------------

async def handle_health(request: web.Request) -> web.Response:
    payload: dict[str, Any] = {
        "ok": True,
        "app": APP_NAME,
        "version": APP_VERSION,
        "port": PORT,
    }
    if not _is_via_public_tunnel(request):
        payload["hostname"] = socket.gethostname()
        hub = await asyncio.to_thread(discover_desktop_hub_status, 1.2, False)
        payload["desktop_hub_online"] = bool(hub.get("ok"))
        payload["desktop_hub_source"] = str(hub.get("source") or "")
        payload["desktop_hub_file"] = str(hub.get("hub_file") or "")
        payload["tier_name"] = str(hub.get("tier_name") or "")
        payload["neon_available"] = bool(hub.get("neon_available"))
        payload["available_models_count"] = len(hub.get("available_model_ids") or [])
        payload["excluded_ide_hubs_count"] = len(hub.get("excluded_ide_hubs") or [])
    return web.json_response(payload)


async def handle_server_info(request: web.Request) -> web.Response:
    cfg = load_or_create_config()
    lans, qqbot_ok, offload_ok, offload_installed, hub, ds_status, app_update = await asyncio.gather(
        asyncio.to_thread(detect_connect_endpoints),
        asyncio.to_thread(check_qqbot_available, True, wait_if_cold=True, timeout_sec=1.8),
        asyncio.to_thread(check_offload_available, True, wait_if_cold=True, timeout_sec=1.2),
        asyncio.to_thread(_detect_offload_installed),
        asyncio.to_thread(discover_desktop_hub_status, 1.5, False),
        asyncio.to_thread(_get_deepseek_engine_status),
        asyncio.to_thread(_get_latest_apk_update_info, False),
    )
    ds_avail, ds_engine = ds_status
    tun = get_tunnel_snapshot()
    apk_name, apk_p = _resolve_current_apk()
    with _ACTIVE_RUNS_LOCK:
        running_cnt = len({id(v) for v in _ACTIVE_RUNS.values() if v.get("running")})
    payload = {
        "ok": True,
        "app": APP_NAME,
        "version": APP_VERSION,
        "hostname": socket.gethostname(),
        "port": PORT,
        "workspace_root": WORKSPACE_ROOT.as_posix(),
        "lan_urls": lans,
        "tunnel_url": tun.get("url", ""),
        "tunnel_status": tun.get("status", "disabled"),
        "tunnel_mode": tun.get("mode", "quick"),
        "tunnel_ready_connections": int(tun.get("ready_connections") or 0),
        "tunnel_auto_heals": int(tun.get("auto_heals") or 0),
        "agy_cli_ready": bool(_find_agy_bin()),
        "deepseek_available": bool(ds_avail),
        "deepseek_engine": ds_engine,
        "qqbot_available": bool(qqbot_ok),
        "offload_available": bool(offload_ok),
        "offload_installed": bool(offload_ok or offload_installed),
        "desktop_hub": _build_public_desktop_hub_summary(hub, include_email=True),
        "default_model": cfg.get("default_model", "gemini-4-neon-medium"),
        "orchestrator_planner": get_orchestrator_pairing()[0],
        "orchestrator_executor": get_orchestrator_pairing()[1],
        "orchestrator_defaults": {
            "planner": _ORCHESTRATOR_DEFAULT_PLANNER,
            "executor": _ORCHESTRATOR_DEFAULT_EXECUTOR,
        },
        "permission_mode": get_permission_mode(),
        "running_tasks": running_cnt,
        "apk_name": apk_name,
        "apk_ready": apk_p.is_file(),
        "apk_size": apk_p.stat().st_size if apk_p.is_file() else 0,
        "app_update": app_update,
    }
    return await _json_response_with_etag_async(request, payload, inject_revision=False)


async def handle_app_update(request: web.Request) -> web.Response:
    raw_refresh = str(request.query.get("refresh") or "").strip().lower()
    force = raw_refresh in ("1", "true", "yes", "on")
    info = await asyncio.to_thread(_get_latest_apk_update_info, force)
    return web.json_response(
        {"ok": True, **info},
        headers={"Cache-Control": "no-store"},
    )


async def handle_set_permission_mode(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)
    raw = str(body.get("permission_mode") or body.get("mode") or "").strip().lower()
    if raw not in _VALID_PERMISSION_MODES:
        return web.json_response(
            {"ok": False, "error": f"invalid permission_mode: {raw}"},
            status=400,
        )
    _update_config(lambda cfg: cfg.__setitem__("permission_mode", raw))
    _broadcast_ws({"type": "settings_updated", "permission_mode": raw})
    return web.json_response({"ok": True, "permission_mode": raw})


async def handle_set_orchestrator_config(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)

    reset = bool(body.get("reset", False))
    has_p = reset or ("orchestrator_planner" in body) or ("planner" in body)
    has_e = reset or ("orchestrator_executor" in body) or ("executor" in body)
    has_m = "model" in body

    cur_p, cur_e = get_orchestrator_pairing()
    raw_p_val = body.get("orchestrator_planner") if "orchestrator_planner" in body else body.get("planner")
    raw_e_val = body.get("orchestrator_executor") if "orchestrator_executor" in body else body.get("executor")
    new_p = "" if reset else (str(raw_p_val or "").strip() if has_p else cur_p)
    new_e = "" if reset else (str(raw_e_val or "").strip() if has_e else cur_e)
    new_m = str(body.get("model") or "").strip() if has_m else ""

    if new_p and not _is_valid_orchestrator_role_model(new_p, "planner"):
        return web.json_response({"ok": False, "error": f"invalid orchestrator_planner: {new_p}"}, status=400)
    if new_e and not _is_valid_orchestrator_role_model(new_e, "executor"):
        return web.json_response({"ok": False, "error": f"invalid orchestrator_executor: {new_e}"}, status=400)
    if new_m and not _is_valid_model_id(new_m):
        return web.json_response({"ok": False, "error": f"invalid model: {new_m}"}, status=400)

    def _mut(cfg: dict[str, Any]) -> None:
        if has_p:
            cfg["orchestrator_planner"] = new_p
        if has_e:
            cfg["orchestrator_executor"] = new_e
        if new_m:
            cfg["default_model"] = new_m

    updated_cfg = _update_config(_mut)
    _broadcast_ws({
        "type": "settings_updated",
        "orchestrator_planner": str(updated_cfg.get("orchestrator_planner") or ""),
        "orchestrator_executor": str(updated_cfg.get("orchestrator_executor") or ""),
        "default_model": str(updated_cfg.get("default_model") or "gemini-4-neon-medium"),
    })
    return web.json_response({
        "ok": True,
        "default_model": str(updated_cfg.get("default_model") or "gemini-4-neon-medium"),
        "orchestrator_planner": str(updated_cfg.get("orchestrator_planner") or ""),
        "orchestrator_executor": str(updated_cfg.get("orchestrator_executor") or ""),
        "default_planner": _ORCHESTRATOR_DEFAULT_PLANNER,
        "default_executor": _ORCHESTRATOR_DEFAULT_EXECUTOR,
    })


async def handle_chat_interaction_respond(request: web.Request) -> web.Response:
    ix_id = str(request.match_info.get("interaction_id") or "").strip()
    if not _INTERACTION_ID_RE.match(ix_id):
        return web.json_response({"ok": False, "error": "invalid interaction_id"}, status=400)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)

    decision = str(body.get("decision") or "").strip().lower()
    option_id = str(body.get("option_id") or body.get("optionId") or "").strip()
    if decision and decision not in _VALID_PERM_DECISIONS:
        return web.json_response({"ok": False, "error": "invalid decision"}, status=400)
    if not decision and not option_id:
        return web.json_response({"ok": False, "error": "decision or option_id required"}, status=400)

    serialized: dict[str, Any] | None = None
    with _PENDING_INTERACTIONS_LOCK:
        rec = _PENDING_INTERACTIONS.get(ix_id)
        if rec is None:
            return web.json_response({"ok": False, "error": "交互请求不存在或已失效"}, status=404)
        if rec.get("status") != "pending":
            return web.json_response({"ok": False, "error": "该交互请求已处理"}, status=409)

        opts = [o for o in (rec.get("options") or []) if isinstance(o, dict)]
        cancelled = decision == "cancel"
        resolved_opt_id = ""
        final_decision = decision

        if not cancelled:
            matched: dict[str, Any] | None = None
            if option_id:
                for o in opts:
                    if str(o.get("option_id") or "") == option_id:
                        matched = o
                        break
                if matched is None:
                    return web.json_response({"ok": False, "error": "invalid option_id"}, status=400)
            elif decision:
                for o in opts:
                    if str(o.get("kind") or "").lower() == decision:
                        matched = o
                        break
                if matched is None and decision.startswith("allow"):
                    for o in opts:
                        if str(o.get("kind") or "").lower().startswith("allow"):
                            matched = o
                            break
                elif matched is None and decision.startswith("reject"):
                    for o in opts:
                        k = str(o.get("kind") or "").lower()
                        if k.startswith("reject") or k == "deny":
                            matched = o
                            break
                if matched is None:
                    if decision.startswith("reject"):
                        cancelled = True
                    elif opts:
                        matched = opts[0]
            if matched is not None:
                resolved_opt_id = str(matched.get("option_id") or "")
                if not final_decision:
                    final_decision = str(matched.get("kind") or "selected").lower()
            elif not cancelled:
                return web.json_response({"ok": False, "error": "no matching option"}, status=400)

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rec["status"] = "cancelled" if cancelled else "resolved"
        rec["decision"] = final_decision or ("cancel" if cancelled else "selected")
        rec["option_id"] = resolved_opt_id
        rec["answered_at"] = now_iso
        rec["_resolution"] = (
            {"cancelled": True, "reason": "user"}
            if cancelled
            else {"cancelled": False, "option_id": resolved_opt_id, "decision": rec["decision"]}
        )
        evt = rec.get("_event")
        if isinstance(evt, threading.Event):
            evt.set()
        _PENDING_INTERACTIONS.pop(ix_id, None)
        serialized = _serialize_interaction(rec)

    if serialized:
        _broadcast_ws({
            "type": "run_interaction_resolved",
            "conversation_id": serialized["conversation_id"],
            "run_id": serialized["run_id"],
            "interaction_id": ix_id,
            "kind": serialized["kind"],
            "status": serialized["status"],
            "decision": serialized["decision"],
            "option_id": serialized["option_id"],
        })
    return web.json_response({"ok": True, "interaction": serialized})


async def handle_pair_claim(request: web.Request) -> web.Response:
    allowed, retry_after = _check_claim_rate_limit(_client_ip_for_rate_limit(request))
    if not allowed:
        return web.json_response(
            {"ok": False, "error": f"配对尝试过于频繁，请 {retry_after} 秒后再试"},
            status=429,
            headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
        )
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "请求格式错误，需传入 JSON {\"pin\": \"123456\"}"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)

    raw_pin = re.sub(r"[\s-]+", "", str(body.get("pin") or "").strip())
    expected_pin = get_pair_pin()
    if not raw_pin or not secrets.compare_digest(raw_pin, expected_pin):
        rotated = _record_pair_pin_failure()
        await asyncio.sleep(0.25)
        msg = "配对码错误次数过多，电脑端已自动刷新为新 6 位配对码，请重新核对" if rotated else "配对码错误，请核对电脑端 /pair 页面显示的 6 位数字"
        return web.json_response(
            {"ok": False, "error": msg},
            status=403,
            headers={"Cache-Control": "no-store"},
        )

    # Rotate PIN immediately after successful claim (single-use PIN)
    init_or_rotate_pair_pin()

    cfg = load_or_create_config()
    lans, qqbot_ok, offload_ok = await asyncio.gather(
        asyncio.to_thread(detect_connect_endpoints),
        asyncio.to_thread(check_qqbot_available),
        asyncio.to_thread(check_offload_available),
    )
    return web.json_response(
        {
            "ok": True,
            "token": str(cfg.get("token") or ""),
            "hostname": socket.gethostname(),
            "default_model": cfg.get("default_model", "gemini-4-neon-medium"),
            "port": PORT,
            "lan_urls": lans,
            "tunnel_url": get_tunnel_snapshot().get("url", ""),
            "qqbot_available": bool(qqbot_ok),
            "offload_available": bool(offload_ok),
        },
        headers={"Cache-Control": "no-store"},
    )


async def handle_pair_rotate(_request: web.Request) -> web.Response:
    new_pin = init_or_rotate_pair_pin()
    return web.json_response({"ok": True, "pin": new_pin, "pair_pin": new_pin}, headers={"Cache-Control": "no-store"})


async def handle_tunnel_restart(_request: web.Request) -> web.Response:
    snap = await asyncio.to_thread(start_cloudflared_tunnel, 12.0, False)
    return web.json_response({"ok": True, "tunnel": snap})


async def handle_pair_info(_request: web.Request) -> web.Response:
    cfg = load_or_create_config()
    lans = await asyncio.to_thread(detect_connect_endpoints)
    tun = get_tunnel_snapshot()
    hostname = socket.gethostname()
    token = str(cfg.get("token") or "")
    main_url = lans[0]["url"] if lans else f"http://127.0.0.1:{PORT}"
    alt_urls = [str(ep.get("url") or "") for ep in lans if ep.get("url") and str(ep.get("url")) != main_url]
    pin = get_pair_pin()
    return web.json_response(
        {
            "ok": True,
            "hostname": hostname,
            "lan_urls": lans,
            "tunnel": tun,
            "pin": pin,
            "pair_uri": build_pair_uri(main_url, token, hostname, alt_urls=alt_urls),
            "token_preview": _mask_token(token),
        },
        headers={"Cache-Control": "no-store"},
    )


async def handle_models(request: web.Request) -> web.Response:
    cfg = load_or_create_config()
    hub, ds_status = await asyncio.gather(
        asyncio.to_thread(discover_desktop_hub_status, 1.5, False),
        asyncio.to_thread(_get_deepseek_engine_status),
    )
    ds_avail, ds_engine = ds_status
    avail_ids = list(hub.get("available_model_ids") or [])
    avail_set = set(avail_ids)
    known_orch_ids = {
        str(m.get("id") or "")
        for g in MODEL_GROUPS
        if str(g.get("brand") or "") == "orchestrator"
        for m in (g.get("models") or [])
    }
    extra_orch_models: list[dict[str, Any]] = []
    for hm in (hub.get("models") or []):
        if not isinstance(hm, dict):
            continue
        hid = str(hm.get("id") or "").strip()
        if not hid or "orchestrator" not in hid.lower() or hid in known_orch_ids:
            continue
        known_orch_ids.add(hid)
        hlabel = str(hm.get("label") or hid).strip()
        m_tier = re.search(r"\(([^()]+)\)", hlabel)
        tier_lbl = m_tier.group(1).strip() if m_tier else hid.replace("gemini-pro-orchestrator-", "").replace("gemini-pro-orchestrator", "Default").capitalize()
        extra_orch_models.append({
            "id": hid,
            "label": f"Orchestrator · {tier_lbl}",
            "desc": f"官方编排 + {tier_lbl} 搭配",
            "brand": "orchestrator",
            "provider": "antigravity",
            "family": "orchestrator",
            "family_label": "Orchestrator 智能编排",
            "tier_label": tier_lbl,
            "thinking_level": "",
            "supports_vision": True,
            "context_window": 512000,
            "available": True,
        })

    groups_out: list[dict[str, Any]] = []
    for grp in MODEL_GROUPS:
        g_copy = dict(grp)
        grp_provider = str(g_copy.get("provider") or "antigravity")
        m_list: list[dict[str, Any]] = []
        for m in (grp.get("models") or []):
            m_copy = dict(m)
            m_provider = str(m_copy.get("provider") or grp_provider)
            if m_provider == "deepseek":
                m_copy["available"] = bool(ds_avail)
            elif avail_set:
                m_copy["available"] = str(m_copy.get("id") or "") in avail_set
            if str(m_copy.get("brand") or "") == "orchestrator":
                mid_o = str(m_copy.get("id") or "")
                m_copy["default_planner"] = _ORCHESTRATOR_PRESET_DEFAULT_PLANNER.get(mid_o, _ORCHESTRATOR_DEFAULT_PLANNER)
                m_copy["default_executor"] = _ORCHESTRATOR_DEFAULT_EXECUTOR
            m_list.append(m_copy)
        if str(g_copy.get("brand") or "") == "orchestrator" and extra_orch_models:
            for em in extra_orch_models:
                em_copy = dict(em)
                em_id = str(em_copy.get("id") or "")
                em_copy["default_planner"] = _ORCHESTRATOR_PRESET_DEFAULT_PLANNER.get(em_id, _ORCHESTRATOR_DEFAULT_PLANNER)
                em_copy["default_executor"] = _ORCHESTRATOR_DEFAULT_EXECUTOR
                m_list.append(em_copy)
        g_copy["models"] = m_list
        groups_out.append(g_copy)
    orch_config = _build_orchestrator_config_payload(cfg, avail_set, hub_models=hub.get("models"))
    payload = {
        "ok": True,
        "default_model": cfg.get("default_model", "gemini-4-neon-medium"),
        "groups": groups_out,
        "orchestrator_config": orch_config,
        "deepseek_available": bool(ds_avail),
        "deepseek_engine": ds_engine,
        "account": str(hub.get("email") or ""),
        "tier_name": str(hub.get("tier_name") or ""),
        "neon_available": bool(hub.get("neon_available")),
        "available_model_ids": avail_ids,
        "desktop_hub": _build_public_desktop_hub_summary(hub, include_email=True),
    }
    return await _json_response_with_etag_async(request, payload, inject_revision=False)


async def handle_conversations(request: web.Request) -> web.Response:
    try:
        limit = min(2000, max(10, int(request.query.get("limit") or 500)))
    except ValueError:
        limit = 500
    source_filter = str(request.query.get("source") or "all").strip().lower()
    if source_filter not in ("all", "desktop", "mobile", "external"):
        source_filter = "all"
    inc_ext_raw = str(request.query.get("include_external_cli") or "").strip().lower()
    include_external_cli = inc_ext_raw in ("1", "true", "yes", "on")
    q = str(request.query.get("q") or "").strip()
    if_none_match = request.headers.get("If-None-Match", "")
    accept_enc = request.headers.get("Accept-Encoding", "")

    def _work() -> tuple[int, bytes | None, dict[str, str]]:
        paged = list_all_conversations(
            limit,
            source_filter,
            include_external_cli,
            q,
            return_meta=True,
        )
        items = paged["conversations"]
        return _prepare_json_etag_payload(
            {
                "ok": True,
                "conversations": items,
                "total": int(paged["total"]),
                "has_more": bool(paged["has_more"]),
                "limit": limit,
            },
            if_none_match,
            accept_enc,
            allow_304=bool(items),
        )

    out_status, body_bytes, out_headers = await asyncio.to_thread(_work)
    return _build_prepared_json_response(out_status, body_bytes, out_headers)


def _build_detail_etag_payload(detail: dict[str, Any]) -> dict[str, Any] | None:
    """Return a shallow ETag-hash view excluding ONLY volatile `activeRun.elapsedMs` so unchanged polls return 304."""
    ar = detail.get("activeRun")
    if not isinstance(ar, dict) or "elapsedMs" not in ar:
        return None
    ar_copy = dict(ar)
    ar_copy.pop("elapsedMs", None)
    det_copy = dict(detail)
    det_copy["activeRun"] = ar_copy
    return {"ok": True, "conversation": det_copy}


async def handle_conversation_detail(request: web.Request) -> web.Response:
    cid = str(request.match_info.get("cid") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)
    if_none_match = request.headers.get("If-None-Match", "")
    accept_enc = request.headers.get("Accept-Encoding", "")

    def _work() -> tuple[int, bytes | None, dict[str, str]]:
        detail = load_conversation_detail(cid, _raise_on_read_error=True)
        has_content = bool((detail.get("messages") or []) or detail.get("activeRun"))
        etag_view = _build_detail_etag_payload(detail)
        return _prepare_json_etag_payload(
            {"ok": True, "conversation": detail},
            if_none_match,
            accept_enc,
            allow_304=has_content,
            etag_payload=etag_view,
        )

    try:
        out_status, body_bytes, out_headers = await asyncio.to_thread(_work)
    except _TransientTranscriptReadError:
        return web.json_response(
            {"ok": False, "error": "会话记录正在同步写入，请稍后重试", "retryable": True},
            status=503,
            headers={"Cache-Control": "no-store", "Retry-After": "1"},
        )
    return _build_prepared_json_response(out_status, body_bytes, out_headers)


async def handle_conversation_context(request: web.Request) -> web.Response:
    cid = str(request.match_info.get("cid") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)
    cw = await asyncio.to_thread(compute_conversation_context_window, cid)
    return await _json_response_with_etag_async(request, {"ok": True, "conversation_id": cid, "context_window": cw})


async def handle_conversation_swarm(request: web.Request) -> web.Response:
    cid = str(request.match_info.get("cid") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)
    inc_board_raw = str(request.query.get("include_board") or "1").strip().lower()
    include_board = inc_board_raw not in ("0", "false", "no", "off")
    try:
        board_limit = min(60, max(0, int(request.query.get("board_limit") or 60)))
    except ValueError:
        board_limit = 60
    try:
        board_since = max(0, int(request.query.get("board_since") or 0))
    except ValueError:
        board_since = 0
    if_none_match = request.headers.get("If-None-Match", "")
    accept_enc = request.headers.get("Accept-Encoding", "")
    out_status, body_bytes, out_headers = await asyncio.to_thread(
        _build_cached_swarm_http_response,
        cid,
        if_none_match,
        accept_enc,
        include_board=include_board,
        board_limit=board_limit,
        board_since=board_since,
    )
    return _build_prepared_json_response(out_status, body_bytes, out_headers)


def _sync_desktop_conv_action(cid: str, *, pinned: bool | None = None, archived: bool | None = None, delete: bool = False) -> bool:
    """Best-effort sync of pin/archive/delete to local Antigravity Desktop Hub ConversationService."""
    try:
        candidates, _ = _select_desktop_hub_candidates()
    except Exception:
        return False
    if not candidates:
        return False
    cand = candidates[0]
    http_port = _safe_int(cand.get("http_port"), 0)
    https_port = _safe_int(cand.get("https_port"), 0)
    csrf = str(cand.get("csrf_token") or "").strip()
    if (http_port <= 0 and https_port <= 0) or not csrf:
        return False
    method = "DeleteConversation" if delete else "UpdateConversation"
    payload: dict[str, Any] = {"conversationId": cid}
    if not delete:
        ann: dict[str, Any] = {}
        if pinned is not None:
            ann["pinned"] = bool(pinned)
        if archived is not None:
            ann["archived"] = bool(archived)
        if not ann:
            return False
        payload["annotations"] = ann
    raw_body = json.dumps(payload).encode("utf-8")
    urls: list[str] = []
    if http_port > 0:
        urls.append(f"http://127.0.0.1:{http_port}/product.v1.ConversationService/{method}")
    if https_port > 0:
        urls.append(f"https://127.0.0.1:{https_port}/product.v1.ConversationService/{method}")
    ctx = ssl._create_unverified_context()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ctx),
    )
    for url in urls:
        req = urllib.request.Request(
            url,
            data=raw_body,
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
                "X-Codeium-Csrf-Token": csrf,
            },
            method="POST",
        )
        try:
            with opener.open(req, timeout=2.0) as resp:
                if getattr(resp, "status", 200) == 200:
                    return True
        except Exception:
            continue
    return False


def _safe_remove_brain_dir(root: pathlib.Path, cid: str) -> bool:
    if not _is_valid_cid(cid) or not root.is_dir():
        return False
    try:
        root_res = root.resolve()
        target = (root / cid).resolve()
        if target.parent != root_res or not target.is_dir():
            return False
        shutil.rmtree(target, ignore_errors=True)
        return not target.exists()
    except Exception:
        return False


async def handle_conversation_meta(request: web.Request) -> web.Response:
    cid = str(request.match_info.get("cid") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)

    has_pin = "pinned" in body and isinstance(body.get("pinned"), bool)
    has_arch = "archived" in body and isinstance(body.get("archived"), bool)
    if not has_pin and not has_arch:
        return web.json_response({"ok": False, "error": "missing pinned or archived boolean"}, status=400)

    canon, _, cands = _get_cid_alias_candidates(cid)
    target_cid = canon or cid
    all_keys = {target_cid, cid} | {str(x).strip() for x in cands if str(x).strip()}

    with _CONFIG_LOCK:
        cfg = _load_config_unlocked()
        pinned = [str(x).strip() for x in (cfg.get("pinned_cids") or []) if str(x).strip()]
        archived = [str(x).strip() for x in (cfg.get("archived_cids") or []) if str(x).strip()]

        if has_arch:
            if body["archived"]:
                archived = [x for x in archived if x not in all_keys]
                archived.append(target_cid)
                pinned = [x for x in pinned if x not in all_keys]
            else:
                archived = [x for x in archived if x not in all_keys]

        if has_pin:
            if body["pinned"]:
                pinned = [x for x in pinned if x not in all_keys]
                pinned.append(target_cid)
                archived = [x for x in archived if x not in all_keys]
            else:
                pinned = [x for x in pinned if x not in all_keys]

        cfg["pinned_cids"] = pinned[-300:]
        cfg["archived_cids"] = archived[-500:]
        _save_config_unlocked(cfg)
        final_pinned = target_cid in cfg["pinned_cids"]
        final_archived = target_cid in cfg["archived_cids"]

    await asyncio.to_thread(
        _sync_desktop_conv_action,
        target_cid,
        pinned=final_pinned,
        archived=final_archived,
        delete=False,
    )
    return web.json_response({
        "ok": True,
        "id": target_cid,
        "pinned": final_pinned,
        "archived": final_archived,
    })


async def handle_conversation_delete(request: web.Request) -> web.Response:
    global _USAGE_GLOBAL_CACHE
    cid = str(request.match_info.get("cid") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)

    canon, _, cands = _get_cid_alias_candidates(cid)
    target_cid = canon or cid
    all_keys = {target_cid, cid} | {str(x).strip() for x in cands if str(x).strip()}

    # 1. Stop any running process on this conversation first
    proc = None
    acp_cancel = None
    with _ACTIVE_RUNS_LOCK:
        for k in list(all_keys):
            rec = _ACTIVE_RUNS.get(k)
            if rec and rec.get("running"):
                rec["canceled"] = True
                rec["cancel_reason"] = "delete"
                proc = rec.get("proc")
                acp_cancel = rec.get("acp_cancel")
    if callable(acp_cancel):
        try:
            acp_cancel()
        except Exception:
            pass
    if proc is not None and proc.poll() is None:
        _terminate_proc_safely(proc)

    # 2. Clear any queued prompts for this conversation
    with _CONV_QUEUES_LOCK:
        for k in list(all_keys):
            _CONV_QUEUES.pop(k, None)

    # 3. Clean up config references
    with _CONFIG_LOCK:
        cfg = _load_config_unlocked()
        cfg["pinned_cids"] = [x for x in (cfg.get("pinned_cids") or []) if str(x).strip() not in all_keys]
        cfg["archived_cids"] = [x for x in (cfg.get("archived_cids") or []) if str(x).strip() not in all_keys]
        cfg["mobile_own_cids"] = [x for x in (cfg.get("mobile_own_cids") or []) if str(x).strip() not in all_keys]
        aliases = cfg.get("desktop_to_cli_alias") or {}
        if isinstance(aliases, dict):
            cfg["desktop_to_cli_alias"] = {
                k: v for k, v in aliases.items()
                if str(k).strip() not in all_keys and str(v).strip() not in all_keys
            }
        watermarks = cfg.get("desktop_bridge_watermark") or {}
        if isinstance(watermarks, dict):
            for k in list(all_keys):
                watermarks.pop(k, None)
            cfg["desktop_bridge_watermark"] = watermarks
        reverts = cfg.get("conv_reverts") or {}
        if isinstance(reverts, dict):
            for k in list(all_keys):
                reverts.pop(k, None)
            cfg["conv_reverts"] = reverts
        _save_config_unlocked(cfg)
    _prune_preserved_replies_for_cids(all_keys)

    # 4. Sync deletion to Desktop Hub + remove local brain directories safely
    def _do_delete_disk() -> list[str]:
        removed: list[str] = []
        for k in list(all_keys):
            _sync_desktop_conv_action(k, delete=True)
            for root_dir in (CLI_BRAIN, DEEPSEEK_BRAIN, DESKTOP_BRAIN):
                if _safe_remove_brain_dir(root_dir, k):
                    removed.append(f"{root_dir.name}/{k}")
        return removed

    removed_dirs = await asyncio.to_thread(_do_delete_disk)
    with _USAGE_GLOBAL_CACHE_LOCK:
        _USAGE_GLOBAL_CACHE = None

    return web.json_response({
        "ok": True,
        "deleted": True,
        "id": target_cid,
        "removed": removed_dirs,
    })


async def handle_conversation_revert(request: web.Request) -> web.Response:
    global _USAGE_GLOBAL_CACHE
    cid = str(request.match_info.get("cid") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)
    msg_index = body.get("msg_index")
    if isinstance(msg_index, bool) or not isinstance(msg_index, int):
        msg_index = None
    user_index = body.get("user_index")
    if isinstance(user_index, bool) or not isinstance(user_index, int):
        user_index = None
    msg_time = str(body.get("time") or "").strip()
    text_sha16 = str(body.get("text_sha16") or "").strip()
    if not text_sha16 and isinstance(body.get("text"), str) and body.get("text"):
        text_sha16 = _msg_text_sha16(body["text"])
    res = await asyncio.to_thread(
        _revert_conversation_sync,
        cid,
        msg_index,
        msg_time,
        text_sha16,
        user_index,
    )
    if not res.get("ok"):
        status = int(res.pop("status", 400))
        return web.json_response(res, status=status)
    if res.get("cli_truncated"):
        with _USAGE_GLOBAL_CACHE_LOCK:
            _USAGE_GLOBAL_CACHE = None
    _broadcast_ws({
        "type": "conversation_reverted",
        "conversation_id": cid,
        "canonical_cid": str(res.get("canonical_cid") or cid),
        "reverted_count": int(res.get("reverted_count") or 0),
    })
    return web.json_response(res)


async def handle_chat_send(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)
    cid = str(body.get("conversation_id") or "").strip()
    if cid and cid != "__new__" and not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid conversation_id"}, status=400)
    prompt = str(body.get("prompt") or "")
    client_msg_id = str(body.get("client_msg_id") or "").strip()[:64]
    model = str(body.get("model") or "").strip()
    if model and not _is_valid_model_id(model):
        return web.json_response({"ok": False, "error": "invalid model"}, status=400)
    has_orch_planner = "orchestrator_planner" in body
    has_orch_executor = "orchestrator_executor" in body
    req_orch_planner = str(body.get("orchestrator_planner") or "").strip() if has_orch_planner else None
    req_orch_executor = str(body.get("orchestrator_executor") or "").strip() if has_orch_executor else None
    if req_orch_planner and not _is_valid_orchestrator_role_model(req_orch_planner, "planner"):
        return web.json_response({"ok": False, "error": f"invalid orchestrator_planner: {req_orch_planner}"}, status=400)
    if req_orch_executor and not _is_valid_orchestrator_role_model(req_orch_executor, "executor"):
        return web.json_response({"ok": False, "error": f"invalid orchestrator_executor: {req_orch_executor}"}, status=400)
    attachments = body.get("attachments") if isinstance(body.get("attachments"), list) else []
    swarm_mode = bool(body.get("swarm_mode", False))
    offload_mode = str(body.get("offload_mode") or "auto").strip().lower()
    if offload_mode not in ("auto", "on", "off"):
        offload_mode = "auto"
    mode = str(body.get("mode") or "normal").strip().lower()
    if mode not in ("normal", "queue", "interrupt"):
        return web.json_response({"ok": False, "error": "invalid mode"}, status=400)
    priority = "urgent" if str(body.get("priority") or "").strip().lower() == "urgent" else "normal"
    raw_pm = str(body.get("permission_mode") or "").strip().lower()
    if raw_pm and raw_pm not in _VALID_PERMISSION_MODES:
        return web.json_response({"ok": False, "error": "invalid permission_mode"}, status=400)

    valid_att_paths, att_err = await asyncio.to_thread(_validate_chat_attachments, attachments)
    if valid_att_paths is None:
        return web.json_response({"ok": False, "error": att_err}, status=400)
    norm_atts = [ap.as_posix() for ap in valid_att_paths]
    if not prompt.strip() and not norm_atts:
        return web.json_response({"ok": False, "error": "消息内容不能为空"}, status=400)

    if model or has_orch_planner or has_orch_executor:
        def _mut_send_prefs(cfg: dict[str, Any]) -> None:
            if model:
                cfg["default_model"] = model
            if has_orch_planner:
                cfg["orchestrator_planner"] = req_orch_planner or ""
            if has_orch_executor:
                cfg["orchestrator_executor"] = req_orch_executor or ""
        _update_config(_mut_send_prefs)
    eff_model = model or str(load_or_create_config().get("default_model") or "gemini-4-neon-medium").strip()
    saved_orch_p, saved_orch_e = get_orchestrator_pairing()
    eff_orch_planner = (req_orch_planner or "") if has_orch_planner else saved_orch_p
    eff_orch_executor = (req_orch_executor or "") if has_orch_executor else saved_orch_e
    if not _is_orchestrator_model(eff_model):
        eff_orch_planner = ""
        eff_orch_executor = ""

    is_new = (not cid) or cid == "__new__"
    canon = ""
    cands: list[str] = []
    active_rec: dict[str, Any] | None = None
    if not is_new:
        canon, _, cands = _get_cid_alias_candidates(cid)
        active_rec = _find_active_run(canon or cid)

    now_send_ts = time.time()
    norm_prompt_key = prompt.strip()
    norm_atts_tuple = tuple(norm_atts)

    # Idempotency guard: deduplicate identical client_msg_id retries (e.g. mobile 5G / tunnel HTTP drops)
    if client_msg_id:
        prev_cm_hit: dict[str, Any] | None = None
        with _CONV_QUEUES_LOCK:
            prev_cm = _RECENT_CLIENT_MSG_IDS.get(client_msg_id)
            if prev_cm and (now_send_ts - float(prev_cm.get("ts") or 0.0)) < 120.0:
                prev_cm_hit = dict(prev_cm)
        if prev_cm_hit is not None:
            prev_cid = str(prev_cm_hit.get("cid") or canon or cid)
            prev_run_id = str(prev_cm_hit.get("run_id") or "")
            prev_queued = bool(prev_cm_hit.get("queued", False))
            dup_snap = get_conv_queue_snapshot(prev_cid) if prev_cid else []
            return web.json_response({
                "ok": True,
                "queued": prev_queued and any(str(x.get("id") or "") == str(prev_cm_hit.get("queue_id") or "") for x in dup_snap),
                "deduplicated": True,
                "conversation_id": prev_cid,
                "run_id": prev_run_id,
                "queue": dup_snap,
            })

    # Per-conversation startup guard: if an idle run is already mid-spawn (3-8s ACP init), avoid duplicate spawn/queue
    start_key = canon or cid
    starting_hit: dict[str, Any] | None = None
    if active_rec is None and not is_new and start_key:
        with _ACTIVE_RUNS_LOCK:
            for k in cands:
                st_rec = _STARTING_CIDS.get(k)
                if st_rec and (now_send_ts - float(st_rec.get("started_at") or 0.0)) < 60.0:
                    starting_hit = dict(st_rec)
                    break
            if starting_hit is None:
                _STARTING_CIDS[start_key] = {
                    "prompt": norm_prompt_key,
                    "attachments": norm_atts_tuple,
                    "client_msg_id": client_msg_id,
                    "started_at": now_send_ts,
                }

    if starting_hit is not None:
        if mode == "normal" and (
            (client_msg_id and client_msg_id == str(starting_hit.get("client_msg_id") or ""))
            or (
                norm_prompt_key == str(starting_hit.get("prompt") or "")
                and norm_atts_tuple == tuple(starting_hit.get("attachments") or ())
            )
        ):
            return web.json_response({
                "ok": True,
                "queued": False,
                "deduplicated": True,
                "conversation_id": start_key,
                "run_id": "",
                "queue": get_conv_queue_snapshot(start_key),
            })
        # Different prompt arrived while another run is mid-spawn -> treat as active so it queues cleanly
        active_rec = {"running": True, "starting": True, "cancel_reason": ""}

    # Idle conversation (or new chat): execute immediately
    if active_rec is None:
        try:
            res = await asyncio.to_thread(
                start_cli_chat_run,
                canon or cid,
                prompt,
                eff_model,
                norm_atts,
                swarm_mode,
                raw_pm or None,
                "",
                "normal",
                eff_orch_planner,
                eff_orch_executor,
                offload_mode,
            )
        finally:
            if not is_new and start_key:
                with _ACTIVE_RUNS_LOCK:
                    cur_st = _STARTING_CIDS.get(start_key)
                    if cur_st and cur_st.get("started_at") == now_send_ts:
                        _STARTING_CIDS.pop(start_key, None)
        if res.get("ok"):
            res["queued"] = False
            if client_msg_id:
                with _CONV_QUEUES_LOCK:
                    _RECENT_CLIENT_MSG_IDS[client_msg_id] = {
                        "cid": str(res.get("conversation_id") or start_key),
                        "run_id": str(res.get("run_id") or ""),
                        "queue_id": "",
                        "queued": False,
                        "ts": time.time(),
                    }
                    _RECENT_CLIENT_MSG_IDS.move_to_end(client_msg_id)
                    while len(_RECENT_CLIENT_MSG_IDS) > _RECENT_CLIENT_MSG_IDS_MAX:
                        _RECENT_CLIENT_MSG_IDS.popitem(last=False)
        return web.json_response(res, status=200 if res.get("ok") else 400)

    target_cid = canon or cid
    # Normal-send duplicate guard: if the exact same prompt just started running (<45s ago), never enqueue a ghost duplicate
    if mode == "normal" and not active_rec.get("starting"):
        ar_prompt = str(active_rec.get("prompt") or "").strip()
        ar_atts = tuple(
            str(a.get("path") or "")
            for a in (active_rec.get("attachments") or [])
            if isinstance(a, dict) and a.get("path")
        )
        ar_age = now_send_ts - float(active_rec.get("started_at") or 0.0)
        if ar_age < 45.0 and norm_prompt_key == ar_prompt and norm_atts_tuple == ar_atts:
            dup_snap = get_conv_queue_snapshot(target_cid)
            return web.json_response({
                "ok": True,
                "queued": False,
                "deduplicated": True,
                "conversation_id": target_cid,
                "run_id": str(active_rec.get("run_id") or ""),
                "queue": dup_snap,
            })
    is_interrupt = mode == "interrupt"
    item_priority = "urgent" if (is_interrupt or priority == "urgent") else "normal"
    att_metas_q = [_build_attachment_meta(ap) for ap in valid_att_paths]
    item = _build_queue_item(
        prompt,
        eff_model,
        norm_atts,
        swarm_mode=swarm_mode,
        priority=item_priority,
        permission_mode=raw_pm,
        steering=is_interrupt,
        mode=mode,
        attachment_metas=att_metas_q,
        orchestrator_planner=eff_orch_planner,
        orchestrator_executor=eff_orch_executor,
        offload_mode=offload_mode,
    )
    with _CONV_QUEUES_LOCK:
        q = _consolidate_queue_unlocked(target_cid, cands)
        if len(q) >= _CONV_QUEUE_MAX:
            return web.json_response(
                {"ok": False, "error": f"当前会话排队消息已达上限（{_CONV_QUEUE_MAX} 条），请先等待或删减后再试"},
                status=400,
            )
        if target_cid not in _CONV_QUEUES:
            _CONV_QUEUES[target_cid] = q
        if is_interrupt:
            for existing in q:
                if existing.get("steering") or existing.get("status") == "steering":
                    existing["steering"] = False
                    existing["status"] = "queued"
            q.insert(0, item)
        elif item_priority == "urgent":
            insert_pos = 1 if (q and (q[0].get("steering") or q[0].get("status") == "steering")) else 0
            q.insert(insert_pos, item)
        else:
            q.append(item)
        snap = [_clone_queue_item(x) for x in q]

    item_snap = _clone_queue_item(item)
    item_id = str(item_snap["id"])

    if is_interrupt:
        proc = None
        acp_cancel = None
        still_running = False
        with _ACTIVE_RUNS_LOCK:
            for k in cands:
                cur_rec = _ACTIVE_RUNS.get(k)
                if cur_rec and cur_rec.get("running"):
                    cur_rec["canceled"] = True
                    cur_rec["cancel_reason"] = "interrupt"
                    proc = cur_rec.get("proc")
                    acp_cancel = cur_rec.get("acp_cancel")
                    still_running = True
                    break
        _broadcast_queue_updated(target_cid, snap)
        if still_running:
            if callable(acp_cancel):
                try:
                    acp_cancel()
                except Exception:
                    pass
            if proc is not None:
                _terminate_proc_safely(proc)
            fresh_snap = get_conv_queue_snapshot(target_cid)
            started_now = not any(str(x.get("id") or "") == item_id for x in fresh_snap)
            started_info = _lookup_started_qid(item_id, cands) if started_now else None
            return web.json_response({
                "ok": True,
                "queued": not started_now,
                "interrupting": True,
                "steering": not started_now,
                "started": started_now,
                "run_id": str((started_info or {}).get("run_id") or ""),
                "conversation_id": target_cid,
                "item": item_snap,
                "queue": fresh_snap,
            })

        res = await asyncio.to_thread(_drain_next_queued_run, target_cid)
        fresh_snap = get_conv_queue_snapshot(target_cid)
        started_ok = bool(res and res.get("ok"))
        return web.json_response({
            "ok": True,
            "queued": not started_ok and any(str(x.get("id") or "") == item_id for x in fresh_snap),
            "interrupting": True,
            "steering": False,
            "started": started_ok,
            "run_id": str((res or {}).get("run_id") or ""),
            "conversation_id": target_cid,
            "item": item_snap,
            "queue": fresh_snap,
        })

    _broadcast_queue_updated(target_cid, snap)
    # Race guard: if the active run finished just before enqueue landed (and wasn't user-canceled), drain synchronously before responding
    started_res: dict[str, Any] | None = None
    if (
        not active_rec.get("running")
        and str(active_rec.get("cancel_reason") or "") != "user"
        and _find_active_run(target_cid) is None
    ):
        started_res = await asyncio.to_thread(_drain_next_queued_run, target_cid)
    fresh_snap = get_conv_queue_snapshot(target_cid)
    still_queued = any(str(x.get("id") or "") == item_id for x in fresh_snap)
    started_ok = bool(started_res and started_res.get("ok")) and not still_queued
    if client_msg_id:
        with _CONV_QUEUES_LOCK:
            _RECENT_CLIENT_MSG_IDS[client_msg_id] = {
                "cid": target_cid,
                "run_id": str((started_res or {}).get("run_id") or ""),
                "queue_id": item_id,
                "queued": still_queued,
                "ts": time.time(),
            }
            _RECENT_CLIENT_MSG_IDS.move_to_end(client_msg_id)
            while len(_RECENT_CLIENT_MSG_IDS) > _RECENT_CLIENT_MSG_IDS_MAX:
                _RECENT_CLIENT_MSG_IDS.popitem(last=False)
    return web.json_response({
        "ok": True,
        "queued": still_queued,
        "started": started_ok,
        "run_id": str((started_res or {}).get("run_id") or ""),
        "conversation_id": target_cid,
        "item": item_snap,
        "queue": fresh_snap,
    })


async def handle_chat_queue_get(request: web.Request) -> web.Response:
    cid = str(request.match_info.get("cid") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)
    canon, _ = _resolve_queue_canonical_cid(cid)
    target_cid = canon or cid
    snap = get_conv_queue_snapshot(target_cid)
    return web.json_response({"ok": True, "conversation_id": target_cid, "queue": snap})


async def handle_chat_queue_update(request: web.Request) -> web.Response:
    cid = str(request.match_info.get("cid") or "").strip()
    item_id = str(request.match_info.get("item_id") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)
    if not item_id or not _QUEUE_ITEM_ID_RE.match(item_id):
        return web.json_response({"ok": False, "error": "invalid item_id"}, status=400)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)

    has_model = "model" in body
    new_model = ""
    if has_model:
        new_model = str(body.get("model") or "").strip()
        if new_model and not _is_valid_model_id(new_model):
            return web.json_response({"ok": False, "error": "invalid model"}, status=400)
    has_orch_p = "orchestrator_planner" in body
    new_orch_p = str(body.get("orchestrator_planner") or "").strip() if has_orch_p else ""
    if has_orch_p and new_orch_p and not _is_valid_orchestrator_role_model(new_orch_p, "planner"):
        return web.json_response({"ok": False, "error": f"invalid orchestrator_planner: {new_orch_p}"}, status=400)
    has_orch_e = "orchestrator_executor" in body
    new_orch_e = str(body.get("orchestrator_executor") or "").strip() if has_orch_e else ""
    if has_orch_e and new_orch_e and not _is_valid_orchestrator_role_model(new_orch_e, "executor"):
        return web.json_response({"ok": False, "error": f"invalid orchestrator_executor: {new_orch_e}"}, status=400)

    has_atts = "attachments" in body
    norm_atts: list[str] | None = None
    norm_att_metas: list[dict[str, Any]] | None = None
    if has_atts:
        if not isinstance(body.get("attachments"), list):
            return web.json_response({"ok": False, "error": "invalid attachments"}, status=400)
        valid_att_paths, att_err = await asyncio.to_thread(_validate_chat_attachments, body.get("attachments"))
        if valid_att_paths is None:
            return web.json_response({"ok": False, "error": att_err}, status=400)
        norm_atts = [ap.as_posix() for ap in valid_att_paths]
        norm_att_metas = [_build_attachment_meta(ap) for ap in valid_att_paths]

    has_prompt = "prompt" in body
    new_prompt = str(body.get("prompt") or "").strip() if has_prompt else ""
    has_swarm = "swarm_mode" in body
    new_swarm = bool(body.get("swarm_mode")) if has_swarm else False
    has_priority = "priority" in body
    new_priority = str(body.get("priority") or "").strip().lower() if has_priority else ""
    if has_priority and new_priority not in ("normal", "urgent"):
        return web.json_response({"ok": False, "error": "invalid priority"}, status=400)
    move_to_front = bool(body.get("move_to_front", False))

    canon, _, cands = _get_cid_alias_candidates(cid)
    target_cid = canon or cid
    item_snap: dict[str, Any] | None = None
    snap: list[dict[str, Any]] = []
    empty_err = False
    with _CONV_QUEUES_LOCK:
        q = _consolidate_queue_unlocked(target_cid, cands)
        idx = -1
        for i, it in enumerate(q):
            if str(it.get("id") or "") == item_id:
                idx = i
                break
        if idx >= 0:
            it = q[idx]
            eff_prompt = new_prompt if has_prompt else str(it.get("prompt") or "").strip()
            eff_atts = norm_atts if (has_atts and norm_atts is not None) else list(it.get("attachments") or [])
            if not eff_prompt and not eff_atts:
                empty_err = True
            else:
                if has_prompt:
                    it["prompt"] = eff_prompt
                if has_atts and norm_atts is not None:
                    it["attachments"] = list(norm_atts)
                    if norm_att_metas is not None:
                        it["attachment_metas"] = [dict(m) for m in norm_att_metas]
                if has_model and new_model:
                    it["model"] = new_model
                if has_orch_p:
                    it["orchestrator_planner"] = new_orch_p
                if has_orch_e:
                    it["orchestrator_executor"] = new_orch_e
                if has_swarm:
                    it["swarm_mode"] = new_swarm
                if has_priority:
                    it["priority"] = new_priority
                if move_to_front:
                    q.pop(idx)
                    if not has_priority:
                        it["priority"] = "urgent"
                    q.insert(0, it)
                item_snap = _clone_queue_item(it)
                snap = [_clone_queue_item(x) for x in q]
    if empty_err:
        return web.json_response({"ok": False, "error": "消息内容不能为空"}, status=400)
    if item_snap is None:
        fresh_snap = get_conv_queue_snapshot(target_cid)
        _broadcast_queue_updated(target_cid, fresh_snap)
        return web.json_response(
            {
                "ok": False,
                "code": "not_in_queue",
                "error": "排队消息不存在或已开始执行",
                "conversation_id": target_cid,
                "queue": fresh_snap,
            },
            status=404,
        )
    _broadcast_queue_updated(target_cid, snap)
    return web.json_response({"ok": True, "conversation_id": target_cid, "item": item_snap, "queue": snap})


async def handle_chat_queue_delete(request: web.Request) -> web.Response:
    cid = str(request.match_info.get("cid") or "").strip()
    item_id = str(request.match_info.get("item_id") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)
    if not item_id or not _QUEUE_ITEM_ID_RE.match(item_id):
        return web.json_response({"ok": False, "error": "invalid item_id"}, status=400)
    canon, _, cands = _get_cid_alias_candidates(cid)
    target_cid = canon or cid
    found = False
    snap: list[dict[str, Any]] = []
    with _CONV_QUEUES_LOCK:
        q = _consolidate_queue_unlocked(target_cid, cands)
        for i, it in enumerate(q):
            if str(it.get("id") or "") == item_id:
                q.pop(i)
                found = True
                break
        if found:
            if not q:
                _CONV_QUEUES.pop(target_cid, None)
            snap = [_clone_queue_item(x) for x in q]
    if not found:
        fresh_snap = get_conv_queue_snapshot(target_cid)
        _broadcast_queue_updated(target_cid, fresh_snap)
        return web.json_response(
            {
                "ok": False,
                "code": "not_in_queue",
                "error": "排队消息不存在或已开始执行",
                "conversation_id": target_cid,
                "queue": fresh_snap,
            },
            status=404,
        )
    _broadcast_queue_updated(target_cid, snap)
    return web.json_response({"ok": True, "conversation_id": target_cid, "deleted": True, "queue": snap})


async def handle_chat_queue_interrupt(request: web.Request) -> web.Response:
    cid = str(request.match_info.get("cid") or "").strip()
    item_id = str(request.match_info.get("item_id") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)
    if not item_id or not _QUEUE_ITEM_ID_RE.match(item_id):
        return web.json_response({"ok": False, "error": "invalid item_id"}, status=400)
    canon, _, cands = _get_cid_alias_candidates(cid)
    target_cid = canon or cid
    found = False
    was_steering = False
    snap: list[dict[str, Any]] = []
    with _CONV_QUEUES_LOCK:
        q = _consolidate_queue_unlocked(target_cid, cands)
        for i, it in enumerate(q):
            if str(it.get("id") or "") == item_id:
                moved = q.pop(i)
                was_steering = bool(moved.get("steering")) or str(moved.get("status") or "") == "steering"
                for existing in q:
                    if existing.get("steering") or existing.get("status") == "steering":
                        existing["steering"] = False
                        existing["status"] = "queued"
                moved["priority"] = "urgent"
                moved["status"] = "steering"
                moved["steering"] = True
                moved["mode"] = "interrupt"
                q.insert(0, moved)
                found = True
                break
        if found:
            snap = [_clone_queue_item(x) for x in q]
    if not found:
        fresh_snap = get_conv_queue_snapshot(target_cid)
        _broadcast_queue_updated(target_cid, fresh_snap)
        started_info = _lookup_started_qid(item_id, cands)
        if started_info is not None:
            return web.json_response({
                "ok": True,
                "conversation_id": target_cid,
                "interrupting": False,
                "steering": False,
                "already_started": True,
                "started": True,
                "run_id": str(started_info.get("run_id") or ""),
                "queue": fresh_snap,
            })
        return web.json_response(
            {
                "ok": False,
                "code": "not_in_queue",
                "error": "排队消息不存在或已开始执行",
                "conversation_id": target_cid,
                "queue": fresh_snap,
            },
            status=404,
        )

    proc = None
    acp_cancel = None
    still_running = False
    with _ACTIVE_RUNS_LOCK:
        for k in cands:
            cur_rec = _ACTIVE_RUNS.get(k)
            if cur_rec and cur_rec.get("running"):
                cur_rec["canceled"] = True
                cur_rec["cancel_reason"] = "interrupt"
                proc = cur_rec.get("proc")
                acp_cancel = cur_rec.get("acp_cancel")
                still_running = True
                break

    if still_running:
        _broadcast_queue_updated(target_cid, snap)
        if callable(acp_cancel):
            try:
                acp_cancel()
            except Exception:
                pass
        if proc is not None:
            _terminate_proc_safely(proc)
        fresh_snap = get_conv_queue_snapshot(target_cid)
        started_now = not any(str(x.get("id") or "") == item_id for x in fresh_snap)
        started_info = _lookup_started_qid(item_id, cands) if started_now else None
        return web.json_response({
            "ok": True,
            "conversation_id": target_cid,
            "interrupting": True,
            "steering": not started_now,
            "already_steering": was_steering and not started_now,
            "started": started_now,
            "run_id": str((started_info or {}).get("run_id") or ""),
            "queue": fresh_snap,
        })

    # Conversation is idle: pop index 0 and launch immediately
    res = await asyncio.to_thread(_drain_next_queued_run, target_cid)
    after_snap = get_conv_queue_snapshot(target_cid)
    if res is not None and not res.get("ok"):
        return web.json_response(
            {
                "ok": False,
                "error": str(res.get("error") or "插队启动失败"),
                "conversation_id": target_cid,
                "interrupting": False,
                "steering": False,
                "queue": after_snap,
            },
            status=400,
        )
    return web.json_response({
        "ok": True,
        "conversation_id": target_cid,
        "interrupting": True,
        "steering": False,
        "started": bool(res and res.get("ok")),
        "run_id": str((res or {}).get("run_id") or ""),
        "queue": after_snap,
    })


async def handle_chat_queue_resume(request: web.Request) -> web.Response:
    cid = str(request.match_info.get("cid") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)
    canon, _ = _resolve_queue_canonical_cid(cid)
    target_cid = canon or cid
    if _find_active_run(target_cid) is not None:
        return web.json_response({
            "ok": True,
            "conversation_id": target_cid,
            "started": False,
            "queue": get_conv_queue_snapshot(target_cid),
        })
    if not get_conv_queue_snapshot(target_cid):
        return web.json_response({
            "ok": True,
            "conversation_id": target_cid,
            "started": False,
            "queue": [],
        })
    res = await asyncio.to_thread(_drain_next_queued_run, target_cid)
    after_snap = get_conv_queue_snapshot(target_cid)
    if res is not None and not res.get("ok"):
        return web.json_response(
            {
                "ok": False,
                "error": str(res.get("error") or "继续执行队列失败"),
                "conversation_id": target_cid,
                "started": False,
                "queue": after_snap,
            },
            status=400,
        )
    return web.json_response({
        "ok": True,
        "conversation_id": target_cid,
        "started": bool(res and res.get("ok")),
        "run_id": str((res or {}).get("run_id") or ""),
        "queue": after_snap,
    })


async def handle_chat_cancel(request: web.Request) -> web.Response:
    cid = str(request.match_info.get("cid") or "").strip()
    if not _is_valid_cid(cid):
        return web.json_response({"ok": False, "error": "invalid cid"}, status=400)
    canon, _, cands = _get_cid_alias_candidates(cid)
    target_cid = canon or cid
    proc = None
    acp_cancel = None
    with _ACTIVE_RUNS_LOCK:
        for k in cands:
            rec = _ACTIVE_RUNS.get(k)
            if rec and rec.get("running"):
                rec["canceled"] = True
                rec["cancel_reason"] = "user"
                proc = rec.get("proc")
                acp_cancel = rec.get("acp_cancel")
                break
    did_cancel = False
    if callable(acp_cancel):
        try:
            acp_cancel()
            did_cancel = True
        except Exception:
            pass
    steering_cleared = False
    with _CONV_QUEUES_LOCK:
        q_cur = _consolidate_queue_unlocked(target_cid, cands)
        for it in q_cur:
            if it.get("steering") or it.get("status") == "steering":
                it["steering"] = False
                it["status"] = "queued"
                steering_cleared = True
        q_snap = [_clone_queue_item(x) for x in q_cur]
    if steering_cleared:
        _broadcast_queue_updated(target_cid, q_snap)
    if proc is not None and proc.poll() is None:
        _terminate_proc_safely(proc)
        did_cancel = True
    if did_cancel:
        return web.json_response({"ok": True, "conversation_id": target_cid, "canceled": True, "queue": q_snap})
    return web.json_response({"ok": True, "conversation_id": target_cid, "canceled": False, "note": "无正在运行的手机端任务", "queue": q_snap})


async def handle_upload(request: web.Request) -> web.Response:
    try:
        reader = await request.multipart()
        field = await reader.next()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid multipart request"}, status=400)
    if field is None:
        return web.json_response({"ok": False, "error": "no file"}, status=400)
    orig_name = pathlib.Path(field.filename or "upload.bin").name
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", orig_name).strip(" ._") or "upload.bin"
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = UPLOAD_DIR / f"{int(time.time() * 1000)}_{safe_name[:100]}"
    size = 0
    max_bytes = 50 * 1024 * 1024
    with dest.open("wb") as fh:
        while True:
            chunk = await field.read_chunk(65536)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                fh.close()
                dest.unlink(missing_ok=True)
                return web.json_response({"ok": False, "error": "文件超过 50MB 限制"}, status=413)
            fh.write(chunk)
    meta = _build_attachment_meta(dest.resolve(), orig_name=orig_name)
    meta["size"] = size
    return web.json_response({"ok": True, **meta})


async def handle_files_list(request: web.Request) -> web.Response:
    raw_dir = str(request.query.get("dir") or "").strip()
    allowed_roots = _get_allowed_file_roots()
    if not raw_dir:
        target = WORKSPACE_ROOT.resolve()
    else:
        if _has_unsafe_raw_path(raw_dir, allow_absolute=True):
            return web.json_response({"ok": False, "error": "非法目录路径"}, status=403)
        try:
            target = pathlib.Path(raw_dir).resolve()
        except Exception:
            return web.json_response({"ok": False, "error": "目录路径无效"}, status=400)
        if not _is_within_allowed_roots(target, allowed_roots) or _is_sensitive_path(target):
            return web.json_response({"ok": False, "error": "禁止访问工作区之外或受保护的目录"}, status=403)
        if not target.is_dir():
            return web.json_response({"ok": False, "error": "目录不存在"}, status=404)

    def _scan_dir() -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        dirs_loc: list[dict[str, Any]] = []
        files_loc: list[dict[str, Any]] = []
        with os.scandir(target) as it:
            for e in it:
                p = pathlib.Path(e.path)
                if e.name.startswith(".") or e.name in ("__pycache__", "node_modules", ".venv", "venv"):
                    continue
                try:
                    rp = p.resolve()
                except Exception:
                    continue
                if not _is_within_allowed_roots(rp, allowed_roots) or _is_sensitive_path(rp):
                    continue
                try:
                    st = e.stat()
                except OSError:
                    continue
                if e.is_dir():
                    dirs_loc.append({"name": e.name, "path": rp.as_posix(), "is_dir": True, "mtime": st.st_mtime})
                else:
                    files_loc.append({
                        "name": e.name,
                        "path": rp.as_posix(),
                        "is_dir": False,
                        "size": st.st_size,
                        "ext": rp.suffix.lower(),
                        "mtime": st.st_mtime,
                    })
        dirs_loc.sort(key=lambda x: x["name"].lower())
        files_loc.sort(key=lambda x: -float(x["mtime"]))
        parent_loc = ""
        if target.parent != target:
            try:
                p_res = target.parent.resolve()
                if _is_within_allowed_roots(p_res, allowed_roots) and not _is_sensitive_path(p_res):
                    parent_loc = p_res.as_posix()
            except Exception:
                parent_loc = ""
        return dirs_loc, files_loc, parent_loc

    try:
        dirs, files, parent = await asyncio.to_thread(_scan_dir)
    except Exception as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=500)

    return await _json_response_with_etag_async(
        request,
        {
            "ok": True,
            "dir": target.as_posix(),
            "parent": parent,
            "items": (dirs[:60] + files[:100]),
        },
        inject_revision=False,
    )


_PREVIEW_THUMB_CACHE: dict[tuple[str, int, int, int], bytes] = {}
_PREVIEW_THUMB_LOCK = threading.Lock()
_PREVIEW_THUMB_MAX_ITEMS = 160


def _build_image_thumbnail_bytes(p: pathlib.Path, max_dim: int = 720) -> bytes | None:
    """Generate a compact EXIF-oriented JPEG thumbnail (~25-60KB) for fast mobile chat preview."""
    try:
        from PIL import Image, ImageOps  # type: ignore
    except Exception:
        return None
    try:
        with Image.open(p) as im:
            if getattr(im, "is_animated", False) and getattr(im, "n_frames", 1) > 1:
                return None
            im = ImageOps.exif_transpose(im)
            if im.width <= max_dim and im.height <= max_dim and p.stat().st_size <= 95 * 1024:
                return None
            if im.mode in ("RGBA", "LA", "P"):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (24, 25, 28))
                bg.paste(rgba, mask=rgba.split()[-1])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=82, optimize=True)
            data = buf.getvalue()
            return data if data else None
    except Exception:
        return None


def _resolve_requested_file_path(
    raw_p: str,
    *,
    allow_dir: bool = False,
    use_preview_roots: bool = True,
) -> tuple[pathlib.Path | None, int, str]:
    s = str(raw_p or "").strip()
    if not s:
        return None, 400, "missing path"
    if _has_unsafe_raw_path(s, allow_absolute=True):
        return None, 403, "非法文件路径"
    cand = pathlib.Path(s)
    if not cand.is_absolute():
        if _has_unsafe_raw_path(s, allow_absolute=False):
            return None, 403, "非法文件路径"
        cand = WORKSPACE_ROOT / s
    try:
        p = cand.resolve()
    except Exception:
        return None, 400, "invalid path"
    roots = _get_preview_allowed_roots() if use_preview_roots else _get_allowed_file_roots()
    if not _is_within_allowed_roots(p, roots) or _is_sensitive_path(p):
        return None, 403, "禁止访问工作区之外或受保护的文件"
    if allow_dir:
        if not p.exists():
            return None, 404, "文件或文件夹不存在"
    elif not p.is_file():
        return None, 404, "文件不存在"
    return p, 200, ""


def _infer_preview_kind_and_lang(p: pathlib.Path, *, is_pdf: bool = False) -> tuple[str, str, str]:
    ext = p.suffix.lower()
    if is_pdf or ext == ".pdf":
        return "pdf", "application/pdf", "pdf"
    if ext == ".svg":
        return "svg", "image/svg+xml", "svg"
    if ext in (".md", ".markdown", ".mdx"):
        return "markdown", "text/markdown", "markdown"
    if ext in (".txt", ".log", ".csv", ".tsv"):
        return "text", "text/plain", "text"
    if ext in _CODE_EXT_LANG_MAP:
        mime = mimetypes.guess_type(p.name)[0] or "text/plain"
        return "code", mime, _CODE_EXT_LANG_MAP[ext]
    name_low = p.name.lower()
    if name_low in ("dockerfile", "makefile", "cmakelists.txt", ".gitignore", ".gitattributes"):
        return "code", "text/plain", name_low.lstrip(".")
    mime = mimetypes.guess_type(p.name)[0] or "text/plain"
    return "text", mime, "text"


def _read_text_file_window(
    p: pathlib.Path,
    *,
    start_line: int | None = None,
    end_line: int | None = None,
    max_bytes: int = _MAX_TEXT_PREVIEW_BYTES,
    max_lines: int = _MAX_TEXT_PREVIEW_LINES,
) -> dict[str, Any]:
    with p.open("rb") as bfh:
        head_bytes = bfh.read(4096)
    if head_bytes.lstrip().startswith(b"%PDF-"):
        return {"is_pdf": True, "is_binary": True}
    if b"\x00" in head_bytes[:1024]:
        return {"is_pdf": False, "is_binary": True}

    hl_start: int | None = None
    hl_end: int | None = None
    if start_line is not None:
        req_start = max(1, int(start_line))
        req_end = max(req_start, int(end_line) if end_line is not None else req_start)
        hl_start = req_start
        hl_end = req_end
        if (req_end - req_start) < 200:
            win_start = max(1, req_start - 30)
        else:
            win_start = req_start
    else:
        win_start = 1

    def _scan_from(target_start: int) -> tuple[list[str], int, int, int, bool]:
        buf: list[str] = []
        used_bytes = 0
        total_ln = 0
        scanned_bytes = 0
        actual_end = 0
        hit_cap = False
        stopped_scan = False
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for lineno, line in enumerate(fh, 1):
                total_ln = lineno
                scanned_bytes += len(line)
                clean_ln = line.rstrip("\r\n")
                if lineno >= target_start and not hit_cap:
                    ln_bytes = len(clean_ln.encode("utf-8", errors="replace")) + 1
                    if buf and (len(buf) >= max_lines or (used_bytes + ln_bytes) > max_bytes):
                        hit_cap = True
                    else:
                        if not buf and ln_bytes > max_bytes:
                            clean_ln = clean_ln[:max_bytes]
                            buf.append(clean_ln)
                            used_bytes += len(clean_ln.encode("utf-8", errors="replace"))
                            actual_end = lineno
                            hit_cap = True
                        else:
                            buf.append(clean_ln)
                            used_bytes += ln_bytes
                            actual_end = lineno
                if hit_cap and (lineno >= _MAX_TEXT_LINE_SCAN_LINES or scanned_bytes >= _MAX_TEXT_LINE_SCAN_BYTES):
                    stopped_scan = True
                    break
        return buf, total_ln, (target_start if buf else 0), actual_end, hit_cap, stopped_scan

    lines_buf, total_lines, actual_start, actual_end, hit_cap, stopped_scan = _scan_from(win_start)
    if not lines_buf and total_lines > 0 and win_start > total_lines:
        win_start = max(1, total_lines - 199)
        lines_buf, total_lines, actual_start, actual_end, hit_cap, stopped_scan = _scan_from(win_start)

    if total_lines == 0:
        actual_start = 1
        actual_end = 0
    has_prev = actual_start > 1
    has_next = (actual_end < total_lines) or stopped_scan
    return {
        "is_pdf": False,
        "is_binary": False,
        "content": "\n".join(lines_buf),
        "total_lines": total_lines,
        "start_line": actual_start,
        "end_line": actual_end,
        "highlight_start": hl_start,
        "highlight_end": hl_end,
        "has_prev": has_prev,
        "has_next": has_next,
        "truncated": bool(has_prev or has_next or hit_cap),
    }


async def handle_file_preview(request: web.Request) -> web.StreamResponse:
    raw_p = str(request.query.get("path") or "").strip()
    p, err_status, err_msg = _resolve_requested_file_path(raw_p, allow_dir=False, use_preview_roots=True)
    if p is None:
        return web.json_response({"ok": False, "error": err_msg}, status=err_status)

    try:
        st_p = p.stat()
        fsize = st_p.st_size
    except OSError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=500)

    ext = p.suffix.lower()
    ps = p.as_posix()
    rel_path = _format_display_rel_path(p)
    q_path = urllib.parse.quote(ps)
    preview_url = f"/api/files/preview?path={q_path}"
    raw_url = f"/api/files/preview?path={q_path}&raw=1"
    download_url = f"/api/files/download?path={q_path}"
    is_loopback = _is_strict_loopback_request(request)
    can_reveal = is_loopback
    can_open = is_loopback and (ext in _SAFE_OPEN_EXTS)

    want_raw = str(request.query.get("raw") or "").strip().lower() in ("1", "true", "yes")
    want_meta = str(request.query.get("meta") or "").strip().lower() in ("1", "true", "yes")

    if ext in _PREVIEW_IMAGE_MIMES:
        if want_meta and not want_raw:
            return await _json_response_with_etag_async(
                request,
                {
                    "ok": True,
                    "binary": True,
                    "kind": "image",
                    "name": p.name,
                    "path": ps,
                    "rel_path": rel_path,
                    "ext": ext,
                    "mime": _PREVIEW_IMAGE_MIMES[ext],
                    "size": fsize,
                    "can_reveal": can_reveal,
                    "can_open": can_open,
                    "preview_url": preview_url,
                    "raw_url": raw_url,
                    "download_url": download_url,
                },
                inject_revision=False,
            )
        if fsize > _MAX_IMAGE_PREVIEW_BYTES:
            return web.json_response({"ok": False, "error": "图片文件超过 25MB 预览限制，请直接下载"}, status=413)
        want_thumb = str(request.query.get("thumb") or "").strip().lower() in ("1", "true", "yes")
        if want_thumb and ext != ".gif" and fsize > 90 * 1024:
            thumb_dim = 720
            try:
                req_w = int(request.query.get("w") or 0)
                if 120 <= req_w <= 1280:
                    thumb_dim = req_w
            except Exception:
                pass
            thumb_rev = f"t{thumb_dim}-{st_p.st_mtime_ns:x}-{fsize:x}"
            thumb_hdrs = {
                "ETag": f'"{thumb_rev}"',
                "X-Revision": thumb_rev,
                "Cache-Control": "private, max-age=3600",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            }
            if _etag_matches(request.headers.get("If-None-Match", ""), thumb_rev):
                return web.Response(status=304, headers=thumb_hdrs)
            cache_k = (str(p), int(st_p.st_mtime_ns), int(fsize), thumb_dim)
            with _PREVIEW_THUMB_LOCK:
                thumb_bytes = _PREVIEW_THUMB_CACHE.get(cache_k)
            if thumb_bytes is None:
                thumb_bytes = await asyncio.to_thread(_build_image_thumbnail_bytes, p, thumb_dim)
                if thumb_bytes:
                    with _PREVIEW_THUMB_LOCK:
                        if len(_PREVIEW_THUMB_CACHE) >= _PREVIEW_THUMB_MAX_ITEMS:
                            try:
                                _PREVIEW_THUMB_CACHE.pop(next(iter(_PREVIEW_THUMB_CACHE)))
                            except StopIteration:
                                pass
                        _PREVIEW_THUMB_CACHE[cache_k] = thumb_bytes
            if thumb_bytes:
                return web.Response(body=thumb_bytes, content_type="image/jpeg", headers=thumb_hdrs)

        img_rev = f"{st_p.st_mtime_ns:x}-{fsize:x}"
        img_etag = f'"{img_rev}"'
        img_hdrs = {
            "ETag": img_etag,
            "X-Revision": img_rev,
            "Cache-Control": "private, max-age=3600",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        }
        if _etag_matches(request.headers.get("If-None-Match", ""), img_rev):
            return web.Response(status=304, headers=img_hdrs)
        resp = web.FileResponse(p)
        resp.headers["Content-Type"] = _PREVIEW_IMAGE_MIMES[ext]
        for hk, hv in img_hdrs.items():
            resp.headers[hk] = hv
        return resp

    if ext == ".svg" and want_raw:
        if fsize > _MAX_IMAGE_PREVIEW_BYTES:
            return web.json_response({"ok": False, "error": "SVG 文件超过 25MB 预览限制，请直接下载"}, status=413)
        svg_rev = f"{st_p.st_mtime_ns:x}-{fsize:x}"
        qname = urllib.parse.quote(p.name)
        svg_hdrs = {
            "ETag": f'"{svg_rev}"',
            "X-Revision": svg_rev,
            "Cache-Control": "private, max-age=3600",
            "Content-Disposition": f"inline; filename*=UTF-8''{qname}",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        }
        if _etag_matches(request.headers.get("If-None-Match", ""), svg_rev):
            return web.Response(status=304, headers=svg_hdrs)
        resp = web.FileResponse(p)
        resp.headers["Content-Type"] = "image/svg+xml"
        for hk, hv in svg_hdrs.items():
            resp.headers[hk] = hv
        return resp

    req_start = _parse_pos_int(request.query.get("start_line"))
    req_end = _parse_pos_int(request.query.get("end_line"))
    sandbox_hdrs = {
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }

    if ext == ".pdf":
        if want_raw:
            if fsize > _MAX_PDF_PREVIEW_BYTES:
                return web.json_response({"ok": False, "error": "PDF 文件超过 50MB 预览限制，请直接下载"}, status=413)
            pdf_rev = f"{st_p.st_mtime_ns:x}-{fsize:x}"
            qname = urllib.parse.quote(p.name)
            pdf_hdrs = {
                "ETag": f'"{pdf_rev}"',
                "X-Revision": pdf_rev,
                "Cache-Control": "private, max-age=3600",
                "Content-Disposition": f"inline; filename*=UTF-8''{qname}",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            }
            if _etag_matches(request.headers.get("If-None-Match", ""), pdf_rev):
                return web.Response(status=304, headers=pdf_hdrs)
            resp = web.FileResponse(p)
            resp.headers["Content-Type"] = "application/pdf"
            for hk, hv in pdf_hdrs.items():
                resp.headers[hk] = hv
            return resp
        return await _json_response_with_etag_async(
            request,
            {
                "ok": True,
                "binary": True,
                "kind": "pdf",
                "name": p.name,
                "path": ps,
                "rel_path": rel_path,
                "ext": ".pdf",
                "mime": "application/pdf",
                "size": fsize,
                "can_reveal": can_reveal,
                "can_open": can_open,
                "preview_url": preview_url,
                "raw_url": raw_url,
                "download_url": download_url,
            },
            headers=sandbox_hdrs,
            inject_revision=False,
        )

    try:
        scan_res = await asyncio.to_thread(
            _read_text_file_window,
            p,
            start_line=req_start,
            end_line=req_end,
        )
        if scan_res.get("is_pdf"):
            if want_raw:
                if fsize > _MAX_PDF_PREVIEW_BYTES:
                    return web.json_response({"ok": False, "error": "PDF 文件超过 50MB 预览限制，请直接下载"}, status=413)
                qname = urllib.parse.quote(p.name)
                resp = web.FileResponse(p)
                resp.headers["Content-Type"] = "application/pdf"
                resp.headers["Content-Disposition"] = f"inline; filename*=UTF-8''{qname}"
                resp.headers["X-Content-Type-Options"] = "nosniff"
                resp.headers["Referrer-Policy"] = "no-referrer"
                return resp
            return await _json_response_with_etag_async(
                request,
                {
                    "ok": True,
                    "binary": True,
                    "kind": "pdf",
                    "name": p.name,
                    "path": ps,
                    "rel_path": rel_path,
                    "ext": ext or ".pdf",
                    "mime": "application/pdf",
                    "size": fsize,
                    "can_reveal": can_reveal,
                    "can_open": can_open,
                    "preview_url": preview_url,
                    "raw_url": raw_url,
                    "download_url": download_url,
                },
                headers=sandbox_hdrs,
                inject_revision=False,
            )
        if scan_res.get("is_binary"):
            return await _json_response_with_etag_async(
                request,
                {
                    "ok": True,
                    "binary": True,
                    "kind": "binary",
                    "name": p.name,
                    "path": ps,
                    "rel_path": rel_path,
                    "ext": ext,
                    "mime": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                    "size": fsize,
                    "can_reveal": can_reveal,
                    "can_open": can_open,
                    "content": "",
                    "preview_url": preview_url,
                    "raw_url": "",
                    "download_url": download_url,
                },
                headers=sandbox_hdrs,
                inject_revision=False,
            )
        kind, mime_str, lang_str = _infer_preview_kind_and_lang(p)
        return await _json_response_with_etag_async(
            request,
            {
                "ok": True,
                "binary": False,
                "kind": kind,
                "name": p.name,
                "path": ps,
                "rel_path": rel_path,
                "ext": ext,
                "mime": mime_str,
                "language": lang_str,
                "size": fsize,
                "total_lines": scan_res["total_lines"],
                "start_line": scan_res["start_line"],
                "end_line": scan_res["end_line"],
                "highlight_start": scan_res["highlight_start"],
                "highlight_end": scan_res["highlight_end"],
                "truncated": scan_res["truncated"],
                "has_prev": scan_res["has_prev"],
                "has_next": scan_res["has_next"],
                "content": scan_res["content"],
                "can_reveal": can_reveal,
                "can_open": can_open,
                "preview_url": preview_url,
                "raw_url": raw_url if kind == "svg" else preview_url,
                "download_url": download_url,
            },
            headers=sandbox_hdrs,
            inject_revision=False,
        )
    except Exception as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=500)


async def handle_file_download(request: web.Request) -> web.StreamResponse:
    raw_p = str(request.query.get("path") or "").strip()
    p, err_status, _ = _resolve_requested_file_path(raw_p, allow_dir=False, use_preview_roots=True)
    if p is None:
        msg = "missing path" if err_status == 400 else ("forbidden" if err_status == 403 else "not found")
        return web.Response(status=err_status, text=msg)
    resp = web.FileResponse(p)
    qname = urllib.parse.quote(p.name)
    resp.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{qname}"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def _win_sh_open_folder_and_select_item(win_path: str) -> bool:
    """Open Explorer and highlight `win_path` via Win32 Shell API (handles commas/spaces/Unicode & reuses window)."""
    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.SHOpenFolderAndSelectItems.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.ILFree.restype = None

    coinit_apartmentthreaded = 0x2
    hr_init = int(ole32.CoInitializeEx(None, coinit_apartmentthreaded))
    need_uninit = hr_init in (0, 1)  # S_OK or S_FALSE
    if hr_init < 0:
        return False
    pidl = None
    try:
        pidl = shell32.ILCreateFromPathW(win_path)
        if not pidl:
            return False
        hr = int(shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0))
        return hr >= 0
    finally:
        if pidl:
            try:
                shell32.ILFree(pidl)
            except Exception:
                pass
        if need_uninit:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def _reveal_path_in_os(p: pathlib.Path) -> None:
    """Reveal a validated file or open a validated directory in the host OS file manager (shell=False always)."""
    if os.name == "nt":
        win_path = os.path.normpath(str(p))
        if any(ch in win_path for ch in ("\r", "\n", "\x00", '"')):
            raise ValueError("unsafe path characters")
        if p.is_dir():
            subprocess.Popen(
                ["explorer.exe", win_path],
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        try:
            if _win_sh_open_folder_and_select_item(win_path):
                return
        except Exception:
            pass
        if "," not in win_path:
            try:
                subprocess.Popen(
                    ["explorer.exe", "/select,", win_path],
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except Exception:
                pass
        os.startfile(os.path.normpath(str(p.parent)))
        return

    if sys.platform == "darwin":
        cmd = ["open", "--", str(p)] if p.is_dir() else ["open", "-R", "--", str(p)]
    else:
        cmd = ["xdg-open", str(p.parent if p.is_file() else p)]
    subprocess.Popen(
        cmd,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _open_path_in_os_default(p: pathlib.Path) -> None:
    """Open a strictly allowlisted non-executable document/media file in the OS default viewer (shell=False)."""
    if p.suffix.lower() not in _SAFE_OPEN_EXTS:
        raise ValueError("disallowed file extension")
    if os.name == "nt":
        win_path = os.path.normpath(str(p))
        if any(ch in win_path for ch in ("\r", "\n", "\x00", '"')):
            raise ValueError("unsafe path characters")
        os.startfile(win_path)
        return
    cmd = ["open", "--", str(p)] if sys.platform == "darwin" else ["xdg-open", str(p)]
    subprocess.Popen(
        cmd,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


async def handle_file_reveal(request: web.Request) -> web.Response:
    if not _is_strict_loopback_request(request):
        return web.json_response({"ok": False, "error": "仅允许本机电脑端定位文件夹"}, status=403)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)
    raw_p = str(body.get("path") or "").strip()
    p, err_status, err_msg = _resolve_requested_file_path(raw_p, allow_dir=True, use_preview_roots=True)
    if p is None:
        return web.json_response({"ok": False, "error": err_msg}, status=err_status)
    is_dir = p.is_dir()
    try:
        await asyncio.to_thread(_reveal_path_in_os, p)
    except Exception as exc:
        return web.json_response({"ok": False, "error": f"打开文件夹失败: {exc}"}, status=500)
    return web.json_response({"ok": True, "path": str(p), "is_dir": is_dir})


async def handle_file_open(request: web.Request) -> web.Response:
    if not _is_strict_loopback_request(request):
        return web.json_response({"ok": False, "error": "仅允许本机电脑端外部打开文件"}, status=403)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)
    raw_p = str(body.get("path") or "").strip()
    p, err_status, err_msg = _resolve_requested_file_path(raw_p, allow_dir=False, use_preview_roots=True)
    if p is None:
        return web.json_response({"ok": False, "error": err_msg}, status=err_status)
    if p.suffix.lower() not in _SAFE_OPEN_EXTS:
        return web.json_response({"ok": False, "error": "出于安全限制，仅允许外部打开安全文档或媒体格式"}, status=403)
    try:
        await asyncio.to_thread(_open_path_in_os_default, p)
    except Exception as exc:
        return web.json_response({"ok": False, "error": f"打开文件失败: {exc}"}, status=500)
    return web.json_response({"ok": True, "path": str(p)})


_TRANSLATE_CACHE_LOCK = threading.Lock()
_TRANSLATE_CACHE: collections.OrderedDict[str, str] = collections.OrderedDict()
_TRANSLATE_CACHE_MAX = 512
_TRANSLATE_CHUNK_CHARS = 1350
_TRANSLATE_GTX_COOLDOWN_UNTIL = 0.0
_TRANSLATE_PROTECT_RE = re.compile(
    r"(```[\s\S]*?```|`[^`\n]{1,220}`|(?:[A-Za-z]:[/\\]|/(?:Users|home|etc|var|opt|usr)/)[^\s`'\"<>|),;，。；）]{2,200}|#L\d+(?:-L?\d+)?)"
)
_TRANSLATE_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _resolve_translate_target(sample_text: str, raw_target: str) -> str:
    t_norm = str(raw_target or "").strip().lower()
    if t_norm in ("zh", "zh-cn", "zh_cn", "zh-hans"):
        cjk = len(_TRANSLATE_CJK_RE.findall(sample_text))
        non_ws = max(1, len(re.sub(r"\s+", "", sample_text)))
        if cjk / non_ws >= 0.45:
            return "en"
        return "zh-CN"
    if t_norm in ("en", "en-us", "en-gb"):
        cjk = len(_TRANSLATE_CJK_RE.findall(sample_text))
        non_ws = max(1, len(re.sub(r"\s+", "", sample_text)))
        if cjk / non_ws < 0.08:
            return "zh-CN"
        return "en"
    cjk = len(_TRANSLATE_CJK_RE.findall(sample_text))
    non_ws = max(1, len(re.sub(r"\s+", "", sample_text)))
    return "en" if (cjk / non_ws >= 0.35) else "zh-CN"


def _protect_code_tokens_for_translate(text: str) -> tuple[str, list[str]]:
    tokens: list[str] = []

    def _repl(match: re.Match[str]) -> str:
        idx = len(tokens)
        tokens.append(match.group(0))
        return f"[[AGYCODE{idx}]]"

    return _TRANSLATE_PROTECT_RE.sub(_repl, text), tokens


def _restore_code_tokens_after_translate(text: str, tokens: list[str]) -> str:
    if not tokens:
        return text

    def _repl(match: re.Match[str]) -> str:
        idx = int(match.group(1))
        if 0 <= idx < len(tokens):
            return tokens[idx]
        return match.group(0)

    return re.sub(r"\[\[\s*AGYCODE\s*(\d+)\s*\]\]", _repl, text, flags=re.IGNORECASE)


def _split_translate_chunks(text: str, max_chars: int = _TRANSLATE_CHUNK_CHARS) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    paras = text.split("\n\n")
    cur = ""
    for para in paras:
        sep = "\n\n" if cur else ""
        if len(cur) + len(sep) + len(para) <= max_chars:
            cur = f"{cur}{sep}{para}"
            continue
        if cur:
            chunks.append(cur)
            cur = ""
        if len(para) <= max_chars:
            cur = para
            continue
        # Split oversized single paragraph by lines / sentences
        lines = para.split("\n")
        for ln in lines:
            lsep = "\n" if cur else ""
            if len(cur) + len(lsep) + len(ln) <= max_chars:
                cur = f"{cur}{lsep}{ln}"
                continue
            if cur:
                chunks.append(cur)
                cur = ""
            if len(ln) <= max_chars:
                cur = ln
                continue
            start = 0
            while start < len(ln):
                end = min(len(ln), start + max_chars)
                if end < len(ln):
                    cut = max(ln.rfind(". ", start, end), ln.rfind(" ", start, end))
                    if cut > start + max_chars // 2:
                        end = cut + 1
                chunks.append(ln[start:end])
                start = end
    if cur:
        chunks.append(cur)
    return chunks


def _google_translate_chunk_sync(chunk: str, target_lang: str, timeout_sec: float = 12.0) -> str:
    global _TRANSLATE_GTX_COOLDOWN_UNTIL
    if not chunk.strip():
        return chunk
    q_enc = urllib.parse.quote(chunk)
    tl_enc = urllib.parse.quote(target_lang)
    hdrs = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json,text/plain,*/*",
    }
    errors: list[str] = []
    now_ts = time.time()

    # 1. Primary A: clients5.google.com (high reliability, Google neural quality, low rate-limit sensitivity)
    try:
        url_c5 = f"https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl=auto&tl={tl_enc}&q={q_enc}"
        with urllib.request.urlopen(urllib.request.Request(url_c5, method="GET", headers=hdrs), timeout=timeout_sec) as resp:
            parsed2 = json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(parsed2, list) and parsed2:
            if isinstance(parsed2[0], str):
                out2 = "".join(str(x) for x in parsed2 if isinstance(x, str))
                if out2.strip():
                    return out2
            if isinstance(parsed2[0], list) and parsed2[0] and isinstance(parsed2[0][0], str):
                out2 = "".join(str(seg[0]) for seg in parsed2 if isinstance(seg, list) and seg and isinstance(seg[0], str))
                if out2.strip():
                    return out2
    except Exception as exc:
        errors.append(f"clients5:{exc}")

    # 2. Fallback B: translate.googleapis.com (with 5-min cooldown on HTTP 429)
    if now_ts >= _TRANSLATE_GTX_COOLDOWN_UNTIL:
        try:
            url1 = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl={tl_enc}&dt=t&q={q_enc}"
            with urllib.request.urlopen(urllib.request.Request(url1, method="GET", headers=hdrs), timeout=timeout_sec) as resp:
                parsed = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(parsed, list) and parsed and isinstance(parsed[0], list):
                parts = [seg[0] for seg in parsed[0] if isinstance(seg, list) and seg and isinstance(seg[0], str)]
                if parts:
                    return "".join(parts)
        except Exception as exc:
            if "429" in str(exc):
                _TRANSLATE_GTX_COOLDOWN_UNTIL = time.time() + 300.0
            errors.append(f"gtx:{exc}")

    # 3. Fallback C: MyMemory public translate (<= 450 chars per slice)
    try:
        src_lang = "zh-CN" if target_lang.lower().startswith("en") else "en"
        mm_chunks = _split_translate_chunks(chunk, 450)
        mm_parts: list[str] = []
        for mc in mm_chunks:
            url3 = (
                "https://api.mymemory.translated.net/get"
                f"?q={urllib.parse.quote(mc)}&langpair={urllib.parse.quote(src_lang)}|{tl_enc}"
            )
            with urllib.request.urlopen(urllib.request.Request(url3, method="GET", headers=hdrs), timeout=timeout_sec) as resp:
                parsed3 = json.loads(resp.read().decode("utf-8", errors="replace"))
            tr_txt = str((parsed3.get("responseData") or {}).get("translatedText") or "").strip()
            if not tr_txt:
                raise ValueError("empty mymemory response")
            mm_parts.append(tr_txt)
        if mm_parts:
            return "\n\n".join(mm_parts) if len(mm_parts) > 1 and "\n\n" in chunk else "".join(mm_parts)
    except Exception as exc:
        errors.append(f"mymemory:{exc}")

    raise RuntimeError("; ".join(errors) or "translate failed")


def _translate_single_text_sync(raw_text: str, target_lang: str) -> tuple[str, bool]:
    txt = str(raw_text or "")
    if not txt.strip():
        return txt, True
    cache_key = hashlib.sha256(f"{target_lang}\n{txt}".encode("utf-8", errors="replace")).hexdigest()
    with _TRANSLATE_CACHE_LOCK:
        hit = _TRANSLATE_CACHE.get(cache_key)
        if hit is not None:
            _TRANSLATE_CACHE.move_to_end(cache_key)
            return hit, True

    protected, tokens = _protect_code_tokens_for_translate(txt)
    chunks = _split_translate_chunks(protected, _TRANSLATE_CHUNK_CHARS)
    if len(chunks) <= 1:
        out_parts = [_google_translate_chunk_sync(chunks[0], target_lang)] if chunks else [""]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(chunks))) as pool:
            out_parts = list(pool.map(lambda c: _google_translate_chunk_sync(c, target_lang), chunks))
    joined = "\n\n".join(out_parts) if len(out_parts) > 1 and "\n\n" in protected else "".join(out_parts)
    restored = _restore_code_tokens_after_translate(joined, tokens)
    with _TRANSLATE_CACHE_LOCK:
        _TRANSLATE_CACHE[cache_key] = restored
        _TRANSLATE_CACHE.move_to_end(cache_key)
        while len(_TRANSLATE_CACHE) > _TRANSLATE_CACHE_MAX:
            _TRANSLATE_CACHE.popitem(last=False)
    return restored, False


async def handle_translate(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)

    raw_texts = body.get("texts")
    is_batch = isinstance(raw_texts, list)
    items: list[str] = []
    if is_batch:
        if len(raw_texts) > 40:
            return web.json_response({"ok": False, "error": "单次最多翻译 40 段思考内容"}, status=400)
        items = [str(x or "") for x in raw_texts]
    else:
        single = str(body.get("text") or "")
        if not single.strip():
            return web.json_response({"ok": False, "error": "缺少待翻译文本"}, status=400)
        items = [single]

    total_chars = sum(len(s) for s in items)
    if total_chars > 45000:
        return web.json_response({"ok": False, "error": "待翻译内容超过 45000 字符上限"}, status=400)

    sample = "\n".join(s[:1200] for s in items if s.strip())[:4000]
    target_lang = _resolve_translate_target(sample, str(body.get("target") or "auto"))

    def _run_batch() -> tuple[list[str], bool]:
        if len(items) <= 1:
            results = []
            all_cached = True
            for item in items:
                tr, was_cached = _translate_single_text_sync(item, target_lang)
                results.append(tr)
                if not was_cached:
                    all_cached = False
            return results, all_cached
        max_w = min(3, len(items))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_w) as pool:
            paired = list(pool.map(lambda s: _translate_single_text_sync(s, target_lang), items))
        results = [p[0] for p in paired]
        all_cached = all(p[1] for p in paired)
        return results, all_cached

    try:
        translations, all_cached = await asyncio.to_thread(_run_batch)
    except Exception as exc:
        # Return HTTP 200 with ok:false so Cloudflare/Tailscale proxies never strip CORS headers on 502
        return web.json_response({"ok": False, "error": f"翻译服务暂时不可用: {exc}"}, status=200)

    return web.json_response({
        "ok": True,
        "target": target_lang,
        "cached": all_cached,
        "translated": translations[0] if translations else "",
        "translations": translations,
    })


def _sanitize_qqbot_config_patch(body: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Strictly allowlist and type/range-validate POST /api/qqbot/config payloads."""
    clean: dict[str, Any] = {}

    for bkey in _QQ_CFG_BOOL_KEYS:
        if bkey in body:
            clean[bkey] = bool(body[bkey])

    if "persona_preset" in body:
        val = str(body.get("persona_preset") or "").strip()
        if val and not _QQ_SLUG_RE.match(val):
            return {}, "invalid persona_preset"
        clean["persona_preset"] = val

    if "persona_prompt" in body:
        raw_p = body.get("persona_prompt")
        if raw_p is not None and not isinstance(raw_p, str):
            return {}, "invalid persona_prompt"
        val = str(raw_p or "").strip()
        if len(val) > 8000:
            return {}, "persona_prompt 超过 8000 字符上限"
        clean["persona_prompt"] = val

    if "group_chat_model" in body:
        val = str(body.get("group_chat_model") or "").strip()
        if val and not _is_valid_model_id(val):
            return {}, "invalid group_chat_model"
        clean["group_chat_model"] = val

    if "reply_freq_preset" in body:
        val = str(body.get("reply_freq_preset") or "").strip()
        if val and not _QQ_SLUG_RE.match(val):
            return {}, "invalid reply_freq_preset"
        clean["reply_freq_preset"] = val

    if "video_recognition_mode" in body:
        val = str(body.get("video_recognition_mode") or "").strip().lower()
        if val not in ("keyframes", "full"):
            return {}, "invalid video_recognition_mode"
        clean["video_recognition_mode"] = val

    if "auto_clean_interval_hours" in body:
        raw_v = body.get("auto_clean_interval_hours")
        if isinstance(raw_v, bool):
            return {}, "invalid auto_clean_interval_hours"
        try:
            fv = float(raw_v)
        except (TypeError, ValueError):
            return {}, "invalid auto_clean_interval_hours"
        if not math.isfinite(fv):
            return {}, "invalid auto_clean_interval_hours"
        clean["auto_clean_interval_hours"] = round(max(0.25, min(720.0, fv)), 2)

    int_specs = (
        ("auto_clean_keep_days", 1, 365),
        ("free_chat_cooldown_sec", 10, 3600),
        ("free_chat_min_msgs", 1, 200),
        ("free_chat_prob", 1, 100),
        ("group_context_limit", 5, 500),
    )
    for ikey, lo, hi in int_specs:
        if ikey in body:
            raw_v = body.get(ikey)
            if isinstance(raw_v, bool):
                return {}, f"invalid {ikey}"
            try:
                iv = int(raw_v)
            except (TypeError, ValueError):
                return {}, f"invalid {ikey}"
            clean[ikey] = max(lo, min(hi, iv))

    if "free_chat_groups" in body:
        raw_list = body.get("free_chat_groups")
        if not isinstance(raw_list, list):
            return {}, "invalid free_chat_groups"
        if len(raw_list) > 500:
            return {}, "free_chat_groups 超过 500 项上限"
        out_groups: list[str] = []
        seen_g: set[str] = set()
        for item in raw_list:
            gs = str(item or "").strip()
            if not gs:
                continue
            if not _QQ_GROUP_ID_RE.match(gs):
                return {}, f"invalid group id: {gs[:32]}"
            if gs not in seen_g:
                seen_g.add(gs)
                out_groups.append(gs)
        clean["free_chat_groups"] = out_groups

    if "group_permissions" in body:
        raw_gp = body.get("group_permissions")
        if not isinstance(raw_gp, dict):
            return {}, "invalid group_permissions"
        if len(raw_gp) > 500:
            return {}, "group_permissions 超过 500 项上限"
        out_gp: dict[str, int] = {}
        for gk, gv in raw_gp.items():
            gks = str(gk or "").strip()
            if not _QQ_GROUP_ID_RE.match(gks):
                return {}, f"invalid group_permissions key: {gks[:32]}"
            if isinstance(gv, bool):
                return {}, f"invalid group_permissions value for {gks}"
            try:
                gvi = int(gv)
            except (TypeError, ValueError):
                return {}, f"invalid group_permissions value for {gks}"
            out_gp[gks] = 2 if gvi >= 2 else 1
        clean["group_permissions"] = out_gp

    if "wake_words" in body:
        raw_ww = body.get("wake_words")
        if not isinstance(raw_ww, list):
            return {}, "invalid wake_words"
        if len(raw_ww) > 100:
            return {}, "wake_words 超过 100 项上限"
        out_ww: list[str] = []
        seen_w: set[str] = set()
        for item in raw_ww:
            ws = str(item or "").strip()
            if not ws:
                continue
            if len(ws) > 64 or "\r" in ws or "\n" in ws:
                return {}, "invalid wake_word"
            if ws not in seen_w:
                seen_w.add(ws)
                out_ww.append(ws)
        clean["wake_words"] = out_ww

    for qq_list_key in ("dm_whitelist", "blocked_users"):
        if qq_list_key in body:
            raw_qqs = body.get(qq_list_key)
            if not isinstance(raw_qqs, list):
                return {}, f"invalid {qq_list_key}"
            if len(raw_qqs) > 500:
                return {}, f"{qq_list_key} 超过 500 项上限"
            out_qqs: list[str] = []
            seen_q: set[str] = set()
            for item in raw_qqs:
                qs = str(item or "").strip()
                if not qs:
                    continue
                if not _QQ_ID_RE.match(qs):
                    return {}, f"invalid QQ id in {qq_list_key}: {qs[:32]}"
                if qs not in seen_q:
                    seen_q.add(qs)
                    out_qqs.append(qs)
            clean[qq_list_key] = out_qqs

    for akey in _QQ_CFG_ACTION_KEYS:
        if body.get(akey) is True:
            clean[akey] = True

    # Explicitly drop hard-locked / internal keys even if ever injected
    for fkey in _QQ_CFG_FORBIDDEN_KEYS:
        clean.pop(fkey, None)

    return clean, ""


def _build_qqbot_status_payload(d: dict[str, Any]) -> dict[str, Any]:
    """Project whitelisted QQ Bot status fields (never exposes acp_auth/desktop_hub/dm_cascade_ids/recent_logs/armor)."""
    q_proj = _project_qqbot_quotas(d.get("quotas"))
    pools = q_proj.get("pools") if isinstance(q_proj.get("pools"), dict) else {}
    ai_usage = d.get("ai_usage") if isinstance(d.get("ai_usage"), dict) else {}
    all_t = (((ai_usage.get("periods") or {}).get("allTime")) if isinstance(ai_usage.get("periods"), dict) else None) or {}
    acct_obj = q_proj.get("account") if isinstance(q_proj.get("account"), dict) else {}
    return {
        "ok": True,
        "qqbot_available": True,
        "ls_online": bool(d.get("ls_online")),
        "bridge_online": bool(d.get("bridge_online")),
        "gateway_online": bool(d.get("gateway_online")),
        "active_model": d.get("active_model"),
        "active_model_info": d.get("active_model_info") if isinstance(d.get("active_model_info"), dict) else {},
        "group_chat_model": d.get("group_chat_model"),
        "group_chat_model_info": d.get("group_chat_model_info") if isinstance(d.get("group_chat_model_info"), dict) else {},
        "models": list(d.get("models") or []) if isinstance(d.get("models"), list) else [],
        "quotas": q_proj,
        "usage_stats": d.get("usage_stats") if isinstance(d.get("usage_stats"), dict) else {},
        "qqbot_usage": _read_qqbot_scene_usage(),
        "ai_usage": ai_usage,
        "catalog": list(d.get("catalog") or q_proj.get("catalog") or []),
        "deepseek_cny": (pools.get("deepseek") or {}).get("remaining_cny") if isinstance(pools.get("deepseek"), dict) else None,
        "total_calls": all_t.get("calls", 0) if isinstance(all_t, dict) else 0,
        "total_tokens": all_t.get("total_tokens", 0) if isinstance(all_t, dict) else 0,
        "account": str(acct_obj.get("email") or ""),
    }


async def handle_qqbot_status(request: web.Request) -> web.Response:
    refresh = str(request.query.get("refresh") or "").strip().lower() in ("1", "true", "yes")

    def _fetch() -> tuple[int, dict[str, Any]]:
        d = _fetch_local_bridge_status(
            force=refresh,
            timeout_sec=6.0 if refresh else 4.0,
            allow_stale=False,
            refresh_upstream=refresh,
        )
        if not isinstance(d, dict):
            return 503, {"ok": False, "qqbot_available": False, "error": "本机未启用 QQ Bot 服务"}
        return 200, _build_qqbot_status_payload(d)

    st_code, payload = await asyncio.to_thread(_fetch)
    return await _json_response_with_etag_async(
        request,
        payload,
        status=st_code,
        inject_revision=False,
        allow_304=(st_code == 200 and not refresh),
    )


async def handle_qqbot_switch(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)
    model = str(body.get("model") or "").strip()
    if not _is_valid_model_id(model):
        return web.json_response({"ok": False, "error": "invalid model"}, status=400)
    raw_target = str(body.get("target") or "group").strip().lower()
    norm_target = _QQ_SWITCH_TARGET_MAP.get(raw_target)
    if not norm_target:
        return web.json_response({"ok": False, "error": "invalid target"}, status=400)

    st_code, data = await asyncio.to_thread(
        _bridge_request_json,
        "POST",
        "/api/switch-model",
        {"model": model, "target": norm_target},
        timeout=8.0,
    )
    if 200 <= st_code < 300:
        _invalidate_local_bridge_cache()
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_qqbot_qrcode(request: web.Request) -> web.Response:
    refresh = str(request.query.get("refresh") or "").strip().lower() in ("1", "true", "yes")
    path = "/api/qrcode?refresh=1" if refresh else "/api/qrcode"
    st_code, data = await asyncio.to_thread(
        _bridge_request_json,
        "GET",
        path,
        None,
        timeout=15.0,
    )
    return await _json_response_with_etag_async(
        request,
        data,
        status=st_code,
        headers={"Cache-Control": "no-store"},
        inject_revision=False,
        allow_304=False,
    )


async def handle_qqbot_napcat_start(_request: web.Request) -> web.Response:
    st_code, data = await asyncio.to_thread(
        _bridge_request_json,
        "POST",
        "/api/start-napcat",
        {"mode": "quick_first"},
        timeout=20.0,
    )
    if 200 <= st_code < 300:
        _invalidate_local_bridge_cache()
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_qqbot_napcat_stop(_request: web.Request) -> web.Response:
    st_code, data = await asyncio.to_thread(
        _bridge_request_json,
        "POST",
        "/api/stop-napcat",
        {},
        timeout=12.0,
    )
    if 200 <= st_code < 300:
        _invalidate_local_bridge_cache()
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_qqbot_config_get(request: web.Request) -> web.Response:
    st_code, data = await asyncio.to_thread(
        _bridge_request_json,
        "GET",
        "/api/qq-config",
        None,
        timeout=6.0,
    )
    return await _json_response_with_etag_async(
        request,
        data,
        status=st_code,
        headers={"Cache-Control": "no-store"},
        inject_revision=False,
        allow_304=False,
    )


async def handle_qqbot_config_post(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)
    clean_patch, err_msg = _sanitize_qqbot_config_patch(body)
    if err_msg:
        return web.json_response({"ok": False, "error": err_msg}, status=400)
    if not clean_patch:
        return web.json_response({"ok": False, "error": "没有可保存的有效配置项"}, status=400)

    st_code, data = await asyncio.to_thread(
        _bridge_request_json,
        "POST",
        "/api/qq-config",
        clean_patch,
        timeout=8.0,
    )
    if 200 <= st_code < 300:
        _invalidate_local_bridge_cache()
    return await _json_response_with_etag_async(
        request,
        data,
        status=st_code,
        headers={"Cache-Control": "no-store"},
        inject_revision=False,
        allow_304=False,
    )


async def handle_qqbot_google_accounts_get(request: web.Request) -> web.Response:
    st_code, data = await asyncio.to_thread(
        _bridge_request_json,
        "GET",
        "/api/google-accounts",
        None,
        timeout=10.0,
    )
    if isinstance(data, dict) and "quotas" in data:
        data = dict(data)
        data["quotas"] = _project_qqbot_quotas(data.get("quotas"))
    return await _json_response_with_etag_async(
        request,
        data,
        status=st_code,
        headers={"Cache-Control": "no-store"},
        inject_revision=False,
        allow_304=False,
    )


async def handle_qqbot_google_accounts_post(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)

    clean: dict[str, Any] = {}
    if "account" in body and body.get("account") is not None:
        acc = str(body.get("account") or "").strip()
        if acc:
            if len(acc) > 160 or not _QQ_ACCOUNT_RE.match(acc):
                return web.json_response({"ok": False, "error": "invalid account"}, status=400)
            clean["account"] = acc
    if "follow_desktop_account" in body:
        clean["follow_desktop_account"] = bool(body["follow_desktop_account"])
    if "auto_failover" in body:
        clean["auto_failover"] = bool(body["auto_failover"])
    if not clean:
        return web.json_response({"ok": False, "error": "缺少有效的 Google 账号操作参数"}, status=400)

    st_code, data = await asyncio.to_thread(
        _bridge_request_json,
        "POST",
        "/api/google-accounts",
        clean,
        timeout=12.0,
    )
    if 200 <= st_code < 300:
        _invalidate_local_bridge_cache()
    if isinstance(data, dict) and "quotas" in data:
        data = dict(data)
        data["quotas"] = _project_qqbot_quotas(data.get("quotas"))
    return await _json_response_with_etag_async(
        request,
        data,
        status=st_code,
        headers={"Cache-Control": "no-store"},
        inject_revision=False,
        allow_304=False,
    )


async def handle_qqbot_storage_get(request: web.Request) -> web.Response:
    st_code, data = await asyncio.to_thread(
        _bridge_request_json,
        "GET",
        "/api/storage",
        None,
        timeout=10.0,
    )
    return await _json_response_with_etag_async(
        request,
        data,
        status=st_code,
        headers={"Cache-Control": "no-store"},
        inject_revision=False,
        allow_304=False,
    )


async def handle_qqbot_storage_post(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)

    target = str(body.get("target") or "safe_all").strip()
    if target not in _QQ_STORAGE_TARGETS:
        return web.json_response({"ok": False, "error": "invalid storage target"}, status=400)
    clean: dict[str, Any] = {"target": target}
    if "keep_days" in body and body.get("keep_days") is not None:
        raw_kd = body.get("keep_days")
        if isinstance(raw_kd, bool):
            return web.json_response({"ok": False, "error": "invalid keep_days"}, status=400)
        try:
            kd = int(raw_kd)
        except (TypeError, ValueError):
            return web.json_response({"ok": False, "error": "invalid keep_days"}, status=400)
        clean["keep_days"] = max(1, min(365, kd))

    st_code, data = await asyncio.to_thread(
        _bridge_request_json,
        "POST",
        "/api/storage",
        clean,
        timeout=30.0,
    )
    if 200 <= st_code < 300:
        _invalidate_local_bridge_cache()
    return await _json_response_with_etag_async(
        request,
        data,
        status=st_code,
        headers={"Cache-Control": "no-store"},
        inject_revision=False,
        allow_304=False,
    )


async def handle_qqbot_test_model(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "invalid payload"}, status=400)

    model = str(body.get("model") or "").strip()
    if not _is_valid_model_id(model):
        return web.json_response({"ok": False, "error": "invalid model"}, status=400)
    target_scope = str(body.get("target_scope") or "dm").strip().lower()
    if target_scope not in ("dm", "group"):
        return web.json_response({"ok": False, "error": "invalid target_scope"}, status=400)
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return web.json_response({"ok": False, "error": "prompt 不能为空"}, status=400)
    if len(prompt) > 500:
        prompt = prompt[:500]

    req_body = {
        "model": model,
        "target_scope": target_scope,
        "force_model": True,
        "stream": False,
        "messages": [{"role": "user", "content": prompt}],
    }
    t0 = time.perf_counter()
    st_code, data = await asyncio.to_thread(
        _bridge_request_json,
        "POST",
        "/v1/chat/completions",
        req_body,
        timeout=45.0,
    )
    latency_ms = int(round((time.perf_counter() - t0) * 1000.0))
    if not (200 <= st_code < 300):
        return web.json_response(
            {
                "ok": False,
                "model": model,
                "reply": "",
                "latency_ms": latency_ms,
                "bridge_error": str(data.get("error") or data.get("bridge_error") or f"HTTP {st_code}"),
                "error": str(data.get("error") or data.get("bridge_error") or f"HTTP {st_code}"),
            },
            status=st_code,
            headers={"Cache-Control": "no-store"},
        )

    _invalidate_local_bridge_cache()
    reply = ""
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        msg = choices[0].get("message")
        if isinstance(msg, dict) and msg.get("content") is not None:
            reply = str(msg.get("content") or "")
    used_model = str(data.get("model") or model)
    bridge_error = str(data.get("bridge_error") or "")
    ok_flag = bool(reply) or not bridge_error
    out: dict[str, Any] = {
        "ok": ok_flag,
        "model": used_model,
        "reply": reply,
        "latency_ms": latency_ms,
        "bridge_error": bridge_error,
    }
    if not ok_flag:
        out["error"] = bridge_error
    return web.json_response(out, status=200, headers={"Cache-Control": "no-store"})


def _reject_non_finite_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token}")


async def _read_strict_json_dict(request: web.Request) -> tuple[dict[str, Any] | None, str]:
    """Parse strict RFC-8259 JSON object body (rejecting NaN/Infinity constants)."""
    try:
        raw_text = await request.text()
        parsed = json.loads(raw_text, parse_constant=_reject_non_finite_json_constant)
    except Exception:
        return None, "invalid json"
    if not isinstance(parsed, dict):
        return None, "invalid payload"
    return parsed, ""


def _parse_offload_int(val: Any, lo: int, hi: int, field_name: str) -> tuple[int, str]:
    if isinstance(val, bool) or val is None:
        return 0, f"invalid {field_name}"
    if isinstance(val, int):
        iv = val
    elif isinstance(val, float):
        if not math.isfinite(val) or not val.is_integer():
            return 0, f"invalid {field_name}"
        iv = int(val)
    elif isinstance(val, str):
        s = val.strip()
        if not s or not re.match(r"^-?\d+\Z", s):
            return 0, f"invalid {field_name}"
        iv = int(s)
    else:
        return 0, f"invalid {field_name}"
    if iv < lo or iv > hi:
        return 0, f"{field_name} 超出允许范围 ({lo}..{hi})"
    return iv, ""


def _normalize_offload_policy_preset(raw: Any, default: str = "auto_smart") -> str:
    s = str(raw or "").strip().lower()
    s = _OFFLOAD_POLICY_PRESET_ALIASES.get(s, s)
    if s in _OFFLOAD_POLICY_CANONICAL_PRESETS:
        return s
    return default


def _clean_offload_custom_prompt(raw: str) -> str:
    txt = raw.replace("\r\n", "\n").replace("\r", "\n")
    txt = "".join(ch for ch in txt if ch == "\n" or (ord(ch) >= 32 and ord(ch) != 127)).strip()
    if len(txt) > _OFFLOAD_POLICY_CUSTOM_PROMPT_MAX_CHARS:
        txt = txt[:_OFFLOAD_POLICY_CUSTOM_PROMPT_MAX_CHARS].rstrip()
    return txt


def _sanitize_offload_config_patch(body: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Strictly allowlist and type/range-validate POST /api/offload/config payloads (rejects unknown/forbidden keys)."""
    if not isinstance(body, dict):
        return {}, "invalid payload"
    for raw_k in body.keys():
        if not isinstance(raw_k, str) or raw_k not in _OFFLOAD_CFG_ALLOWED_KEYS:
            return {}, f"不允许的配置项: {str(raw_k)[:64]}"

    clean: dict[str, Any] = {}

    if "enabled" in body:
        if not isinstance(body["enabled"], bool):
            return {}, "invalid enabled"
        clean["enabled"] = body["enabled"]

    if "default_mode" in body:
        raw_m = body.get("default_mode")
        if not isinstance(raw_m, str):
            return {}, "invalid default_mode"
        m_val = raw_m.strip().lower()
        if m_val not in _OFFLOAD_VALID_MODES:
            return {}, "invalid default_mode"
        clean["default_mode"] = m_val

    if "account_index" in body:
        iv, err = _parse_offload_int(body.get("account_index"), 0, 9, "account_index")
        if err:
            return {}, err
        clean["account_index"] = iv

    if "target_url" in body:
        raw_u = body.get("target_url")
        if not isinstance(raw_u, str) or "\r" in raw_u or "\n" in raw_u:
            return {}, "invalid target_url"
        u_val = raw_u.strip()
        if not _OFFLOAD_TARGET_URL_RE.match(u_val):
            return {}, "invalid target_url"
        clean["target_url"] = u_val

    if "target_model" in body:
        raw_tm = body.get("target_model")
        if not isinstance(raw_tm, str) or "\r" in raw_tm or "\n" in raw_tm:
            return {}, "invalid target_model"
        tm_raw = raw_tm.strip()
        if not tm_raw or len(tm_raw) > 64:
            return {}, "invalid target_model"
        tm_val = _normalize_offload_model_name(tm_raw)
        if not tm_val or len(tm_val) > 64 or not _OFFLOAD_MODEL_NAME_RE.match(tm_val):
            return {}, "invalid target_model"
        clean["target_model"] = tm_val

    if "target_thinking_level" in body:
        raw_tl = body.get("target_thinking_level")
        if not isinstance(raw_tl, str) or "\r" in raw_tl or "\n" in raw_tl:
            return {}, "invalid target_thinking_level"
        tl_val = raw_tl.strip().lower()
        if tl_val not in _OFFLOAD_VALID_THINKING_LEVEL_SET:
            return {}, "invalid target_thinking_level"
        clean["target_thinking_level"] = tl_val

    if "window_limit" in body:
        iv, err = _parse_offload_int(body.get("window_limit"), 1, 500, "window_limit")
        if err:
            return {}, err
        clean["window_limit"] = iv

    if "remaining_pct" in body:
        raw_rp = body.get("remaining_pct")
        if isinstance(raw_rp, bool) or raw_rp is None or not isinstance(raw_rp, (int, float, str)):
            return {}, "invalid remaining_pct"
        try:
            fv = float(raw_rp)
        except (TypeError, ValueError):
            return {}, "invalid remaining_pct"
        if not math.isfinite(fv) or fv < 0.0 or fv > 100.0:
            return {}, "invalid remaining_pct"
        clean["remaining_pct"] = round(fv, 2)

    if "reset_circuit_breaker" in body:
        if not isinstance(body["reset_circuit_breaker"], bool):
            return {}, "invalid reset_circuit_breaker"
        clean["reset_circuit_breaker"] = body["reset_circuit_breaker"]

    if "max_concurrency" in body:
        raw_mc = body.get("max_concurrency")
        if isinstance(raw_mc, bool) or not isinstance(raw_mc, int):
            return {}, "invalid max_concurrency"
        if raw_mc < 1 or raw_mc > 3:
            return {}, "max_concurrency 超出允许范围 (1..3)"
        clean["max_concurrency"] = raw_mc

    if "policy" in body:
        raw_pol = body.get("policy")
        if not isinstance(raw_pol, dict) or not raw_pol:
            return {}, "invalid policy"
        for raw_pk in raw_pol.keys():
            if not isinstance(raw_pk, str) or raw_pk not in _OFFLOAD_POLICY_ALLOWED_KEYS:
                return {}, f"不允许的策略配置项: {str(raw_pk)[:64]}"
        clean_pol: dict[str, Any] = {}
        if "preset" in raw_pol:
            raw_pr = raw_pol.get("preset")
            if not isinstance(raw_pr, str):
                return {}, "invalid policy.preset"
            pr_val = raw_pr.strip().lower()
            if pr_val not in _OFFLOAD_POLICY_PRESETS:
                return {}, "invalid policy.preset"
            clean_pol["preset"] = _OFFLOAD_POLICY_PRESET_ALIASES.get(pr_val, pr_val)
        if "commander_model" in raw_pol:
            raw_cm = raw_pol.get("commander_model")
            if not isinstance(raw_cm, str) or "\r" in raw_cm or "\n" in raw_cm:
                return {}, "invalid policy.commander_model"
            cm_val = raw_cm.strip()
            if cm_val and (len(cm_val) > 64 or not _OFFLOAD_MODEL_NAME_RE.match(cm_val)):
                return {}, "invalid policy.commander_model"
            clean_pol["commander_model"] = cm_val or "auto"
        if "executor_mode" in raw_pol:
            raw_em = raw_pol.get("executor_mode")
            if not isinstance(raw_em, str):
                return {}, "invalid policy.executor_mode"
            em_val = raw_em.strip().lower()
            if em_val not in _OFFLOAD_VALID_MODES:
                return {}, "invalid policy.executor_mode"
            clean_pol["executor_mode"] = em_val
        if "executor_model" in raw_pol:
            raw_exm = raw_pol.get("executor_model")
            if not isinstance(raw_exm, str) or "\r" in raw_exm or "\n" in raw_exm:
                return {}, "invalid policy.executor_model"
            exm_raw = raw_exm.strip()
            if not exm_raw or len(exm_raw) > 64:
                return {}, "invalid policy.executor_model"
            exm_val = _normalize_offload_model_name(exm_raw)
            if not exm_val or len(exm_val) > 64 or not _OFFLOAD_MODEL_NAME_RE.match(exm_val):
                return {}, "invalid policy.executor_model"
            clean_pol["executor_model"] = exm_val
        if "executor_thinking_level" in raw_pol:
            raw_extl = raw_pol.get("executor_thinking_level")
            if not isinstance(raw_extl, str) or "\r" in raw_extl or "\n" in raw_extl:
                return {}, "invalid policy.executor_thinking_level"
            extl_val = raw_extl.strip().lower()
            if extl_val not in _OFFLOAD_VALID_THINKING_LEVEL_SET:
                return {}, "invalid policy.executor_thinking_level"
            clean_pol["executor_thinking_level"] = extl_val
        if "min_lines" in raw_pol:
            iv, err = _parse_offload_int(raw_pol.get("min_lines"), 10, 2000, "policy.min_lines")
            if err:
                return {}, err
            clean_pol["min_lines"] = iv
        if "min_tokens" in raw_pol:
            iv, err = _parse_offload_int(raw_pol.get("min_tokens"), 100, 50000, "policy.min_tokens")
            if err:
                return {}, err
            clean_pol["min_tokens"] = iv
        if "auto_verify_by_commander" in raw_pol:
            if not isinstance(raw_pol["auto_verify_by_commander"], bool):
                return {}, "invalid policy.auto_verify_by_commander"
            clean_pol["auto_verify_by_commander"] = raw_pol["auto_verify_by_commander"]
        if "direct_to_disk_default" in raw_pol:
            if not isinstance(raw_pol["direct_to_disk_default"], bool):
                return {}, "invalid policy.direct_to_disk_default"
            clean_pol["direct_to_disk_default"] = raw_pol["direct_to_disk_default"]
        if "custom_prompt" in raw_pol:
            raw_cp = raw_pol.get("custom_prompt")
            if not isinstance(raw_cp, str):
                return {}, "invalid policy.custom_prompt"
            clean_pol["custom_prompt"] = _clean_offload_custom_prompt(raw_cp)
        if "task_cooldown_s" in raw_pol:
            iv, err = _parse_offload_int(raw_pol.get("task_cooldown_s"), 0, 60, "policy.task_cooldown_s")
            if err:
                return {}, err
            clean_pol["task_cooldown_s"] = iv
        if "visible_browser" in raw_pol:
            if not isinstance(raw_pol["visible_browser"], bool):
                return {}, "invalid policy.visible_browser"
            clean_pol["visible_browser"] = raw_pol["visible_browser"]
        if not clean_pol:
            return {}, "invalid policy"
        clean["policy"] = clean_pol

    if not clean:
        return {}, "没有可保存的有效配置项"
    return clean, ""


def _project_offload_browser(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {k: raw[k] for k in _OFFLOAD_BROWSER_ALLOWED_KEYS if k in raw}


def _project_offload_quota(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {k: raw[k] for k in _OFFLOAD_QUOTA_ALLOWED_KEYS if k in raw}


def _project_offload_policy(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out = {k: raw[k] for k in _OFFLOAD_POLICY_STATUS_KEYS if k in raw}
    if out:
        out["preset"] = _normalize_offload_policy_preset(out.get("preset"), default="auto_smart")
        raw_cp = out.get("custom_prompt")
        out["custom_prompt"] = _clean_offload_custom_prompt(raw_cp) if isinstance(raw_cp, str) else ""
        raw_cd = out.get("task_cooldown_s", _OFFLOAD_POLICY_DEFAULT_COOLDOWN_S)
        try:
            cd_val = int(raw_cd) if not isinstance(raw_cd, bool) else _OFFLOAD_POLICY_DEFAULT_COOLDOWN_S
        except (TypeError, ValueError):
            cd_val = _OFFLOAD_POLICY_DEFAULT_COOLDOWN_S
        out["task_cooldown_s"] = max(0, min(60, cd_val))
        out["visible_browser"] = bool(out.get("visible_browser", False))
    if "executor_model" in out:
        out["executor_model"] = _normalize_offload_model_name(
            out.get("executor_model"),
            default=_OFFLOAD_DEFAULT_MODEL,
        )
    if "executor_thinking_level" in out:
        out["executor_thinking_level"] = _normalize_offload_thinking_level(
            out.get("executor_thinking_level"),
            default=_OFFLOAD_DEFAULT_THINKING_LEVEL,
        )
    elif out:
        out["executor_thinking_level"] = _OFFLOAD_DEFAULT_THINKING_LEVEL
    return out


def _project_offload_task(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out = {k: raw[k] for k in _OFFLOAD_TASK_ALLOWED_KEYS if k in raw}
    if "model" in out and isinstance(out["model"], str):
        out["model"] = _normalize_offload_model_name(out["model"])
    if "thinking_level" in out:
        out["thinking_level"] = _normalize_offload_thinking_level(out["thinking_level"], default="")
    if "remote_deleted" in out:
        out["remote_deleted"] = bool(out["remote_deleted"])
    if "archive_available" in out:
        out["archive_available"] = bool(out["archive_available"])
    if "is_legacy" in out:
        out["is_legacy"] = bool(out["is_legacy"])
    else:
        tid_chk = str(out.get("id") or out.get("task_id") or "").strip()
        if tid_chk.startswith("leg_"):
            out["is_legacy"] = True
        elif tid_chk:
            out["is_legacy"] = False
    return out


def _project_offload_archives_summary(raw: Any) -> dict[str, int]:
    local_count = 0
    remote_uncleaned_count = 0
    if isinstance(raw, dict):
        v_loc = raw.get("local_count", 0)
        try:
            local_count = max(0, int(v_loc)) if not isinstance(v_loc, bool) else 0
        except (TypeError, ValueError):
            local_count = 0
        v_rem = raw.get("remote_uncleaned_count", 0)
        try:
            remote_uncleaned_count = max(0, int(v_rem)) if not isinstance(v_rem, bool) else 0
        except (TypeError, ValueError):
            remote_uncleaned_count = 0
    return {
        "local_count": local_count,
        "remote_uncleaned_count": remote_uncleaned_count,
    }


def _cap_utf8_text(val: Any, max_bytes: int = _OFFLOAD_ARCHIVE_TEXT_MAX_BYTES) -> tuple[str, bool]:
    s = str(val or "")
    raw = s.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return s, False
    return raw[:max_bytes].decode("utf-8", errors="ignore"), True


def _project_offload_archive_item(raw: Any) -> dict[str, Any]:
    """Project strictly whitelisted archive metadata (never exposes raw PC filesystem paths)."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {k: raw[k] for k in _OFFLOAD_ARCHIVE_ITEM_ALLOWED_KEYS if k in raw}
    if "model" in out and isinstance(out["model"], str):
        out["model"] = _normalize_offload_model_name(out["model"])
    if "thinking_level" in out:
        out["thinking_level"] = _normalize_offload_thinking_level(out["thinking_level"], default="")
    if "task_id" not in out and out.get("id"):
        out["task_id"] = str(out["id"])
    if "summary" not in out and out.get("task_summary"):
        out["summary"] = str(out["task_summary"])
    if "remote_deleted" in out:
        out["remote_deleted"] = bool(out["remote_deleted"])
    if "local_deleted" in out:
        out["local_deleted"] = bool(out["local_deleted"])
    arch_fn = _safe_basename_only(
        raw.get("archive_filename")
        or raw.get("md_path")
        or raw.get("json_path")
        or ""
    )
    if arch_fn:
        out["archive_filename"] = arch_fn
    target_fn = _safe_basename_only(raw.get("target_filename") or raw.get("target_file_path") or "")
    if target_fn:
        out["target_filename"] = target_fn
    return out


def _project_offload_archive_detail(raw: Any) -> dict[str, Any]:
    """Project full single archive detail with safe 256KB UTF-8 text caps for mobile memory."""
    if not isinstance(raw, dict):
        return {}
    out = _project_offload_archive_item(raw)
    prompt_txt, prompt_trunc = _cap_utf8_text(raw.get("prompt"), _OFFLOAD_ARCHIVE_TEXT_MAX_BYTES)
    resp_raw = raw.get("response") if "response" in raw else raw.get("reply")
    resp_txt, resp_trunc = _cap_utf8_text(resp_raw, _OFFLOAD_ARCHIVE_TEXT_MAX_BYTES)
    out["prompt"] = prompt_txt
    out["response"] = resp_txt
    out["prompt_truncated"] = prompt_trunc
    out["response_truncated"] = resp_trunc
    out.setdefault("task_id", str(raw.get("task_id") or raw.get("id") or ""))
    out.setdefault("summary", str(raw.get("summary") or raw.get("task_summary") or ""))
    out.setdefault("subtask_label", str(raw.get("subtask_label") or ""))
    out.setdefault("parent_job_id", str(raw.get("parent_job_id") or ""))
    out.setdefault("mode", str(raw.get("mode") or "task"))
    out.setdefault("model", _normalize_offload_model_name(raw.get("model"), default=""))
    out.setdefault("thinking_level", _normalize_offload_thinking_level(raw.get("thinking_level"), default=""))
    out.setdefault("conv_url", str(raw.get("conv_url") or ""))
    out.setdefault("remote_conv_id", str(raw.get("remote_conv_id") or ""))
    out["remote_deleted"] = bool(raw.get("remote_deleted", False))
    out.setdefault("created_at", raw.get("created_at") or "")
    out.setdefault("duration_s", raw.get("duration_s", 0.0))
    out.setdefault("saved_tokens", raw.get("saved_tokens", 0))
    out.setdefault("receipt_code", str(raw.get("receipt_code") or ""))
    return out


def _parse_offload_archive_task_ids(raw: Any) -> tuple[list[str], str]:
    if not isinstance(raw, list):
        return [], "invalid task_ids"
    if len(raw) > _OFFLOAD_ARCHIVE_DELETE_MAX_IDS:
        return [], f"task_ids 超过上限 ({_OFFLOAD_ARCHIVE_DELETE_MAX_IDS})"
    clean_ids: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            return [], "invalid task_id"
        tid = item.strip()
        if not _OFFLOAD_TASK_ID_RE.match(tid):
            return [], "invalid task_id"
        if tid not in seen:
            seen.add(tid)
            clean_ids.append(tid)
    return clean_ids, ""


def _build_offload_status_payload(d: dict[str, Any]) -> dict[str, Any]:
    """Project strictly whitelisted status fields from local offload daemon `/api/status`."""
    raw_mode = str(d.get("default_mode") or "task").strip().lower()
    default_mode = raw_mode if raw_mode in _OFFLOAD_VALID_MODES else "task"
    raw_idx = d.get("account_index", 1)
    try:
        account_index = max(0, min(9, int(raw_idx))) if not isinstance(raw_idx, bool) else 1
    except (TypeError, ValueError):
        account_index = 1
    raw_mc = d.get("max_concurrency", 2)
    try:
        max_concurrency = max(1, min(3, int(raw_mc))) if not isinstance(raw_mc, bool) else 2
    except (TypeError, ValueError):
        max_concurrency = 2
    raw_models = d.get("available_models")
    if isinstance(raw_models, list):
        avail_models: list[str] = []
        seen_models: set[str] = set()
        for m in raw_models:
            if isinstance(m, str):
                nm = _normalize_offload_model_name(m)
                if nm and nm not in seen_models:
                    seen_models.add(nm)
                    avail_models.append(nm)
            if len(avail_models) >= 20:
                break
        if not avail_models:
            avail_models = list(_OFFLOAD_CANONICAL_MODELS)
    else:
        avail_models = list(_OFFLOAD_CANONICAL_MODELS)
    raw_tls = d.get("available_thinking_levels")
    if isinstance(raw_tls, list):
        avail_tls: list[str] = []
        for tl in raw_tls:
            ntl = _normalize_offload_thinking_level(tl)
            if ntl and ntl not in avail_tls:
                avail_tls.append(ntl)
        if not avail_tls:
            avail_tls = list(_OFFLOAD_VALID_THINKING_LEVELS)
    else:
        avail_tls = list(_OFFLOAD_VALID_THINKING_LEVELS)
    target_model = _normalize_offload_model_name(
        d.get("target_model"),
        default=_OFFLOAD_DEFAULT_MODEL,
    )
    target_thinking_level = _normalize_offload_thinking_level(
        d.get("target_thinking_level"),
        default=_OFFLOAD_DEFAULT_THINKING_LEVEL,
    )
    raw_qlen = d.get("queue_len", 0)
    try:
        queue_len = max(0, int(raw_qlen)) if not isinstance(raw_qlen, bool) else 0
    except (TypeError, ValueError):
        queue_len = 0
    active_raw = d.get("active_task")
    raw_active_tasks = d.get("active_tasks")
    if isinstance(raw_active_tasks, list):
        active_tasks = [_project_offload_task(it) for it in raw_active_tasks if isinstance(it, dict)][:10]
    elif isinstance(active_raw, dict):
        active_tasks = [_project_offload_task(active_raw)]
    else:
        active_tasks = []
    active_task_proj = (
        _project_offload_task(active_raw)
        if isinstance(active_raw, dict)
        else (dict(active_tasks[0]) if active_tasks else None)
    )
    out: dict[str, Any] = {
        "ok": True,
        "offload_available": True,
        "revision": d.get("revision", 0),
        "enabled": bool(d.get("enabled")),
        "default_mode": default_mode,
        "account_index": account_index,
        "max_concurrency": max_concurrency,
        "target_url": str(d.get("target_url") or ""),
        "target_model": target_model,
        "available_models": avail_models,
        "target_thinking_level": target_thinking_level,
        "available_thinking_levels": avail_tls,
        "browser": _project_offload_browser(d.get("browser")),
        "quota": _project_offload_quota(d.get("quota")),
        "policy": _project_offload_policy(d.get("policy")),
        "active_task": active_task_proj,
        "active_tasks": active_tasks,
        "queue_len": queue_len,
        "archives_summary": _project_offload_archives_summary(d.get("archives_summary")),
    }
    return out


_project_offload_status = _build_offload_status_payload


def _project_offload_browser_action_payload(d: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": bool(d.get("ok", True)),
        "offload_available": True,
    }
    if isinstance(d.get("browser"), dict):
        out["browser"] = _project_offload_browser(d.get("browser"))
    if isinstance(d.get("status"), dict):
        out["status"] = _build_offload_status_payload(d.get("status"))
    for key in (
        "state",
        "visible",
        "logged_in",
        "current_url",
        "last_error",
        "last_checked_at",
        "message",
        "error",
        "error_code",
        "opened",
        "closed",
    ):
        if key in d:
            out[key] = d[key]
    return out


def _project_offload_stats_payload(d: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": bool(d.get("ok", True)),
        "offload_available": True,
    }
    for key in _OFFLOAD_STATS_ALLOWED_KEYS:
        if key in d:
            out[key] = d[key]
    return out


async def handle_offload_status(request: web.Request) -> web.Response:
    refresh = str(request.query.get("refresh") or "").strip().lower() in ("1", "true", "yes")
    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "GET",
        "/api/status",
        None,
        timeout=5.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        payload = _build_offload_status_payload(data)
    else:
        payload = data if isinstance(data, dict) else dict(_OFFLOAD_OFFLINE_ERROR_PAYLOAD)
    return await _json_response_with_etag_async(
        request,
        payload,
        status=st_code,
        inject_revision=False,
        allow_304=(st_code == 200 and not refresh),
    )


async def handle_offload_start(_request: web.Request) -> web.Response:
    st_code, data = await asyncio.to_thread(_start_offload_daemon_sync, 8.0)
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_config_post(request: web.Request) -> web.Response:
    body, parse_err = await _read_strict_json_dict(request)
    if parse_err or body is None:
        return web.json_response({"ok": False, "error": parse_err or "invalid json"}, status=400)
    clean_patch, err_msg = _sanitize_offload_config_patch(body)
    if err_msg:
        return web.json_response({"ok": False, "error": err_msg}, status=400)
    if not clean_patch:
        return web.json_response({"ok": False, "error": "没有可保存的有效配置项"}, status=400)

    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "POST",
        "/api/config",
        clean_patch,
        timeout=8.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        src = data.get("status") if ("enabled" not in data and isinstance(data.get("status"), dict)) else data
        data = _build_offload_status_payload(src)
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_tasks_list(request: web.Request) -> web.Response:
    try:
        limit = max(1, min(50, int(request.query.get("limit") or 30)))
    except (TypeError, ValueError):
        limit = 30
    try:
        offset = max(0, min(100000, int(request.query.get("offset") or 0)))
    except (TypeError, ValueError):
        offset = 0
    status_filter = str(request.query.get("status") or "all").strip().lower()
    if status_filter not in _OFFLOAD_TASK_STATUS_FILTERS:
        return web.json_response({"ok": False, "error": "invalid status"}, status=400)
    raw_inc_legacy = request.query.get("include_legacy")
    if raw_inc_legacy is None or str(raw_inc_legacy).strip() == "":
        include_legacy = 0
    else:
        inc_s = str(raw_inc_legacy).strip().lower()
        if inc_s in ("0", "false", "no"):
            include_legacy = 0
        elif inc_s in ("1", "true", "yes"):
            include_legacy = 1
        else:
            return web.json_response({"ok": False, "error": "invalid include_legacy"}, status=400)

    qs = urllib.parse.urlencode({
        "limit": limit,
        "offset": offset,
        "status": status_filter,
        "include_legacy": include_legacy,
    })
    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "GET",
        f"/api/tasks?{qs}",
        None,
        timeout=6.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        raw_items = data.get("items")
        items = [_project_offload_task(it) for it in raw_items if isinstance(it, dict)] if isinstance(raw_items, list) else []
        raw_total = data.get("total", len(items))
        try:
            total = max(0, int(raw_total)) if not isinstance(raw_total, bool) else len(items)
        except (TypeError, ValueError):
            total = len(items)
        raw_legacy_cnt = data.get("legacy_count", 0)
        try:
            legacy_count = max(0, int(raw_legacy_cnt)) if not isinstance(raw_legacy_cnt, bool) else 0
        except (TypeError, ValueError):
            legacy_count = 0
        data = {
            "ok": bool(data.get("ok", True)),
            "offload_available": True,
            "total": total,
            "legacy_count": legacy_count,
            "include_legacy": bool(include_legacy),
            "items": items,
        }
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_task_detail(request: web.Request) -> web.Response:
    task_id = str(request.match_info.get("task_id") or "").strip()
    if not _OFFLOAD_TASK_ID_RE.match(task_id):
        return web.json_response({"ok": False, "error": "invalid task_id"}, status=400)

    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "GET",
        f"/api/tasks/{task_id}",
        None,
        timeout=6.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        out: dict[str, Any] = {
            "ok": bool(data.get("ok", True)),
            "offload_available": True,
        }
        if isinstance(data.get("task"), dict):
            out["task"] = _project_offload_task(data.get("task"))
        out.update(_project_offload_task(data))
        data = out
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_dispatch(request: web.Request) -> web.Response:
    body, parse_err = await _read_strict_json_dict(request)
    if parse_err or body is None:
        return web.json_response({"ok": False, "error": parse_err or "invalid json"}, status=400)

    raw_prompt = body.get("prompt")
    if not isinstance(raw_prompt, str):
        return web.json_response({"ok": False, "error": "invalid prompt"}, status=400)
    prompt_str = raw_prompt.strip()
    if not prompt_str:
        return web.json_response({"ok": False, "error": "prompt 不能为空"}, status=400)
    if len(prompt_str) > 24000:
        return web.json_response({"ok": False, "error": "prompt 超过 24000 字符上限"}, status=400)

    clean: dict[str, Any] = {"prompt": prompt_str}

    raw_summary = body.get("task_summary") if "task_summary" in body else body.get("summary")
    if raw_summary is not None:
        if not isinstance(raw_summary, str):
            return web.json_response({"ok": False, "error": "invalid task_summary"}, status=400)
        summary_str = raw_summary.strip()
        if len(summary_str) > 200:
            return web.json_response({"ok": False, "error": "task_summary 超过 200 字符上限"}, status=400)
        if summary_str:
            clean["task_summary"] = summary_str

    raw_mode = body.get("mode")
    if raw_mode is not None:
        if not isinstance(raw_mode, str):
            return web.json_response({"ok": False, "error": "invalid mode"}, status=400)
        mode_str = raw_mode.strip().lower()
        if mode_str:
            if mode_str not in _OFFLOAD_VALID_MODES:
                return web.json_response({"ok": False, "error": "invalid mode"}, status=400)
            clean["mode"] = mode_str

    raw_model = body.get("model")
    if raw_model is not None:
        if not isinstance(raw_model, str) or "\r" in raw_model or "\n" in raw_model:
            return web.json_response({"ok": False, "error": "invalid model"}, status=400)
        model_str = raw_model.strip()
        if model_str:
            norm_model = _normalize_offload_model_name(model_str)
            if len(norm_model) > 64 or not _OFFLOAD_MODEL_NAME_RE.match(norm_model):
                return web.json_response({"ok": False, "error": "invalid model"}, status=400)
            clean["model"] = norm_model

    raw_thinking = body.get("thinking_level")
    if raw_thinking is not None:
        if not isinstance(raw_thinking, str) or "\r" in raw_thinking or "\n" in raw_thinking:
            return web.json_response({"ok": False, "error": "invalid thinking_level"}, status=400)
        tl_str = raw_thinking.strip().lower()
        if tl_str:
            if tl_str not in _OFFLOAD_VALID_THINKING_LEVEL_SET:
                return web.json_response({"ok": False, "error": "invalid thinking_level"}, status=400)
            clean["thinking_level"] = tl_str

    # REMOTE SECURITY GUARD: force source="mobile" and strictly strip target_file_path
    # so remote mobile test dispatch can never overwrite arbitrary PC files.
    clean["source"] = "mobile"
    clean.pop("target_file_path", None)

    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "POST",
        "/api/tasks/dispatch",
        clean,
        timeout=10.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        out: dict[str, Any] = {
            "ok": bool(data.get("ok", True)),
            "offload_available": True,
        }
        for key in (
            "task_id",
            "id",
            "status",
            "stage",
            "mode",
            "model",
            "thinking_level",
            "source",
            "queue_position",
            "queue_len",
            "message",
            "error",
            "error_code",
        ):
            if key in data:
                out[key] = data[key]
        if "model" in out and isinstance(out["model"], str):
            out["model"] = _normalize_offload_model_name(out["model"])
        if "thinking_level" in out:
            out["thinking_level"] = _normalize_offload_thinking_level(out["thinking_level"], default="")
        if isinstance(data.get("task"), dict):
            out["task"] = _project_offload_task(data.get("task"))
        data = out
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_task_cancel(request: web.Request) -> web.Response:
    task_id = str(request.match_info.get("task_id") or "").strip()
    if not _OFFLOAD_TASK_ID_RE.match(task_id):
        return web.json_response({"ok": False, "error": "invalid task_id"}, status=400)

    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "POST",
        f"/api/tasks/{task_id}/cancel",
        {},
        timeout=10.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        out: dict[str, Any] = {
            "ok": bool(data.get("ok", True)),
            "offload_available": True,
        }
        for key in ("task_id", "id", "status", "cancelled", "message", "error", "error_code"):
            if key in data:
                out[key] = data[key]
        data = out
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_browser_open_login(_request: web.Request) -> web.Response:
    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "POST",
        "/api/browser/open-login",
        {},
        timeout=25.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        data = _project_offload_browser_action_payload(data)
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_browser_finish_login(_request: web.Request) -> web.Response:
    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "POST",
        "/api/browser/finish-login",
        {},
        timeout=25.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        data = _project_offload_browser_action_payload(data)
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_browser_check(_request: web.Request) -> web.Response:
    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "POST",
        "/api/browser/check",
        {},
        timeout=20.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        data = _project_offload_browser_action_payload(data)
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_browser_close(_request: web.Request) -> web.Response:
    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "POST",
        "/api/browser/close",
        {},
        timeout=15.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        data = _project_offload_browser_action_payload(data)
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_stats(request: web.Request) -> web.Response:
    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "GET",
        "/api/stats",
        None,
        timeout=6.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        data = _project_offload_stats_payload(data)
    return await _json_response_with_etag_async(
        request,
        data,
        status=st_code,
        headers={"Cache-Control": "no-store"},
        inject_revision=False,
        allow_304=False,
    )


async def handle_offload_archives_list(request: web.Request) -> web.Response:
    raw_lim = request.query.get("limit")
    try:
        limit = max(1, min(50, int(raw_lim))) if raw_lim is not None and str(raw_lim).strip() != "" else 50
    except (TypeError, ValueError):
        limit = 50
    raw_off = request.query.get("offset")
    try:
        offset = max(0, min(100000, int(raw_off))) if raw_off is not None and str(raw_off).strip() != "" else 0
    except (TypeError, ValueError):
        offset = 0
    raw_q = str(request.query.get("q") or "")
    q_val = raw_q.replace("\r", " ").replace("\n", " ").replace("\x00", "").strip()[:120]
    remote_filter = str(request.query.get("remote") or "all").strip().lower()
    if remote_filter not in _OFFLOAD_ARCHIVE_REMOTE_FILTERS:
        return web.json_response({"ok": False, "error": "invalid remote"}, status=400)

    qs = urllib.parse.urlencode({
        "limit": limit,
        "offset": offset,
        "q": q_val,
        "remote": remote_filter,
    })
    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "GET",
        f"/api/archives?{qs}",
        None,
        timeout=8.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        raw_items = data.get("items")
        items = [_project_offload_archive_item(it) for it in raw_items if isinstance(it, dict)] if isinstance(raw_items, list) else []
        try:
            raw_total = data.get("total", len(items))
            total = max(0, int(raw_total)) if not isinstance(raw_total, bool) else len(items)
        except (TypeError, ValueError):
            total = len(items)
        try:
            raw_lc = data.get("local_count", total)
            local_count = max(0, int(raw_lc)) if not isinstance(raw_lc, bool) else total
        except (TypeError, ValueError):
            local_count = total
        try:
            raw_rc = data.get("remote_uncleaned_count", 0)
            remote_uncleaned_count = max(0, int(raw_rc)) if not isinstance(raw_rc, bool) else 0
        except (TypeError, ValueError):
            remote_uncleaned_count = 0
        data = {
            "ok": bool(data.get("ok", True)),
            "offload_available": True,
            "total": total,
            "local_count": local_count,
            "remote_uncleaned_count": remote_uncleaned_count,
            "items": items,
        }
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_archive_detail(request: web.Request) -> web.Response:
    task_id = str(request.match_info.get("task_id") or "").strip()
    if not _OFFLOAD_TASK_ID_RE.match(task_id):
        return web.json_response({"ok": False, "error": "invalid task_id"}, status=400)

    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "GET",
        f"/api/archives/{task_id}",
        None,
        timeout=8.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        src = data.get("archive") if isinstance(data.get("archive"), dict) else data
        proj = _project_offload_archive_detail(src)
        out: dict[str, Any] = {
            "ok": bool(data.get("ok", True)),
            "offload_available": True,
            "archive": proj,
        }
        out.update(proj)
        data = out
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_archives_delete_remote(request: web.Request) -> web.Response:
    body, parse_err = await _read_strict_json_dict(request)
    if parse_err or body is None:
        return web.json_response({"ok": False, "error": parse_err or "invalid json"}, status=400)
    for raw_k in body.keys():
        if not isinstance(raw_k, str) or raw_k not in ("task_ids", "all_uncleaned"):
            return web.json_response({"ok": False, "error": f"不允许的参数: {str(raw_k)[:64]}"}, status=400)

    clean: dict[str, Any] = {}
    all_uncleaned = False
    if "all_uncleaned" in body:
        if not isinstance(body["all_uncleaned"], bool):
            return web.json_response({"ok": False, "error": "invalid all_uncleaned"}, status=400)
        all_uncleaned = body["all_uncleaned"]
        clean["all_uncleaned"] = all_uncleaned

    clean_ids: list[str] = []
    if "task_ids" in body:
        clean_ids, id_err = _parse_offload_archive_task_ids(body.get("task_ids"))
        if id_err:
            return web.json_response({"ok": False, "error": id_err}, status=400)
        if clean_ids:
            clean["task_ids"] = clean_ids

    if not all_uncleaned and not clean_ids:
        return web.json_response({"ok": False, "error": "请指定待清理的 task_ids 或启用 all_uncleaned"}, status=400)

    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "POST",
        "/api/archives/delete-remote",
        clean,
        timeout=90.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        out: dict[str, Any] = {
            "ok": bool(data.get("ok", True)),
            "offload_available": True,
        }
        for key in (
            "deleted_ids",
            "skipped_ids",
            "failed",
            "deleted_count",
            "remaining_remote_count",
            "remaining_local_count",
            "message",
            "error",
            "error_message",
            "error_code",
        ):
            if key in data:
                out[key] = data[key]
        if not out["ok"] and not str(out.get("error") or "").strip():
            out["error"] = str(data.get("error") or data.get("error_message") or data.get("error_code") or "")
        if isinstance(data.get("archives_summary"), dict):
            out["archives_summary"] = _project_offload_archives_summary(data.get("archives_summary"))
        data = out
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


async def handle_offload_archives_delete_local(request: web.Request) -> web.Response:
    body, parse_err = await _read_strict_json_dict(request)
    if parse_err or body is None:
        return web.json_response({"ok": False, "error": parse_err or "invalid json"}, status=400)
    for raw_k in body.keys():
        if not isinstance(raw_k, str) or raw_k not in ("task_ids", "all"):
            return web.json_response({"ok": False, "error": f"不允许的参数: {str(raw_k)[:64]}"}, status=400)

    clean: dict[str, Any] = {}
    delete_all = False
    if "all" in body:
        if not isinstance(body["all"], bool):
            return web.json_response({"ok": False, "error": "invalid all"}, status=400)
        delete_all = body["all"]
        clean["all"] = delete_all

    clean_ids: list[str] = []
    if "task_ids" in body:
        clean_ids, id_err = _parse_offload_archive_task_ids(body.get("task_ids"))
        if id_err:
            return web.json_response({"ok": False, "error": id_err}, status=400)
        if clean_ids:
            clean["task_ids"] = clean_ids

    if not delete_all and not clean_ids:
        return web.json_response({"ok": False, "error": "请指定待删除的 task_ids 或启用 all"}, status=400)

    st_code, data = await asyncio.to_thread(
        _offload_request_json,
        "POST",
        "/api/archives/delete-local",
        clean,
        timeout=15.0,
    )
    if 200 <= st_code < 300 and isinstance(data, dict):
        out: dict[str, Any] = {
            "ok": bool(data.get("ok", True)),
            "offload_available": True,
        }
        for key in (
            "deleted_ids",
            "skipped_ids",
            "failed",
            "deleted_count",
            "remaining_local_count",
            "remaining_remote_count",
            "message",
            "error",
            "error_message",
            "error_code",
        ):
            if key in data:
                out[key] = data[key]
        if not out["ok"] and not str(out.get("error") or "").strip():
            out["error"] = str(data.get("error") or data.get("error_message") or data.get("error_code") or "")
        if isinstance(data.get("archives_summary"), dict):
            out["archives_summary"] = _project_offload_archives_summary(data.get("archives_summary"))
        data = out
    return web.json_response(data, status=st_code, headers={"Cache-Control": "no-store"})


_USD_TO_CNY = 7.25

# Antigravity-only equivalent API pricing & estimated 5h-window quota weight (ported from AI Usage logic).
# Strictly excludes third-party APIs such as DeepSeek / AI Studio.
_AGY_MODEL_PRICING: dict[str, tuple[float, float, float]] = {
    # model_id -> (input_usd_per_1m, output_usd_per_1m, quota_pct_per_10k_net_tokens)
    "gemini-4-neon-xhigh": (1.50, 6.00, 0.16),
    "gemini-4-neon-high": (1.00, 4.00, 0.12),
    "gemini-4-neon-medium": (0.60, 2.40, 0.09),
    "gemini-4-neon-low": (0.35, 1.40, 0.06),
    "gemini-4-neon-thinking": (1.00, 4.00, 0.12),
    "gemini-4-neon": (0.60, 2.40, 0.09),
    "gemini-pro-orchestrator-neon": (1.50, 6.00, 0.16),
    "gemini-pro-orchestrator-argon": (2.00, 8.00, 0.18),
    "gemini-pro-orchestrator": (2.00, 8.00, 0.20),
    "gemini-4-hydrogen-xhigh": (1.50, 6.00, 0.16),
    "gemini-4-hydrogen-high": (1.00, 4.00, 0.12),
    "gemini-4-hydrogen-medium": (0.60, 2.40, 0.09),
    "gemini-4-hydrogen-low": (0.35, 1.40, 0.06),
    "gemini-4-hydrogen-thinking": (1.00, 4.00, 0.12),
    "gemini-4-hydrogen": (0.60, 2.40, 0.09),
    "gemini-4-carbon-high": (2.50, 10.00, 0.24),
    "gemini-4-carbon-medium": (2.00, 8.00, 0.20),
    "gemini-4-carbon-low": (1.25, 5.00, 0.14),
    "gemini-4-carbon-thinking": (2.50, 10.00, 0.24),
    "gemini-4-carbon": (2.00, 8.00, 0.20),
    "gemini-4-argon-high": (2.50, 10.00, 0.22),
    "gemini-4-argon-medium": (2.00, 8.00, 0.18),
    "gemini-4-argon-low": (1.25, 5.00, 0.13),
    "gemini-4-argon-thinking": (2.50, 10.00, 0.22),
    "gemini-4-argon": (2.00, 8.00, 0.20),
    "gemini-3.8-flash-high": (0.30, 1.20, 0.06),
    "gemini-3.8-flash-medium": (0.20, 0.80, 0.06),
    "gemini-3.8-flash-low": (0.15, 0.60, 0.05),
    "gemini-3.8-flash-thinking": (0.30, 1.20, 0.06),
    "gemini-3.8-flash": (0.15, 0.60, 0.06),
    "claude-opus-5-5-thinking": (15.00, 75.00, 0.45),
    "claude-opus-5-5": (15.00, 75.00, 0.45),
    "claude-sonnet-5-5-thinking": (3.00, 15.00, 0.25),
    "claude-sonnet-5-5": (3.00, 15.00, 0.25),
    "gpt-oss-120b-medium": (0.40, 1.60, 0.06),
}


def _is_antigravity_usage_model(model_id: str) -> bool:
    """Include ONLY Antigravity platform models (exclude third-party DeepSeek / AI Studio APIs)."""
    m = str(model_id or "").strip().lower()
    if not m:
        return False
    if m.startswith(("deepseek", "aistudio", "openai/", "qwen", "doubao", "glm")):
        return False
    return True


def _lookup_agy_pricing(model_id: str) -> tuple[float, float, float]:
    m = str(model_id or "").strip().lower()
    if m in _AGY_MODEL_PRICING:
        return _AGY_MODEL_PRICING[m]
    if "opus" in m:
        return (15.00, 75.00, 0.45)
    if "sonnet" in m or "claude" in m:
        return (3.00, 15.00, 0.25)
    if "carbon" in m:
        return (2.00, 8.00, 0.20)
    if "argon" in m:
        return (2.00, 8.00, 0.18)
    if "flash" in m:
        return (0.15, 0.60, 0.06)
    if "neon" in m or "hydrogen" in m or "orchestrator" in m:
        if "xhigh" in m:
            return (1.50, 6.00, 0.16)
        if "high" in m:
            return (1.00, 4.00, 0.12)
        if "low" in m:
            return (0.35, 1.40, 0.06)
        return (0.60, 2.40, 0.09)
    return (0.60, 2.40, 0.09)


def _is_deepseek_peak_cst(ts: float) -> bool:
    """Return True if UTC epoch `ts` falls in DeepSeek peak hours (CST Mon-Fri 09:00-12:00 or 14:00-18:00)."""
    t_val = ts if ts > 0.0 else time.time()
    # CST = UTC+8
    dt = datetime.fromtimestamp(t_val + 8.0 * 3600.0, tz=timezone.utc)
    if dt.weekday() >= 5:
        return False
    return (9 <= dt.hour < 12) or (14 <= dt.hour < 18)


def _calc_deepseek_cost_cny(model_id: str, in_t: int, ca_t: int, out_t: int, ts: float = 0.0) -> float:
    """Official DeepSeek V4 CNY pricing per 1M tokens (peak vs off-peak CST)."""
    m = str(model_id or "").strip().lower()
    peak = _is_deepseek_peak_cst(ts)
    if "pro" in m:
        hit_p, miss_p, out_p = (0.30, 9.0, 27.0) if peak else (0.15, 4.5, 13.5)
    else:
        hit_p, miss_p, out_p = (0.04, 2.0, 8.0) if peak else (0.02, 1.0, 4.0)
    return (max(0, in_t) * miss_p + max(0, ca_t) * hit_p + max(0, out_t) * out_p) / 1_000_000.0


_STV_QUOTA_DB_PATH = pathlib.Path.home() / ".gemini" / "antigravity" / "scratch" / "simple-token-view" / "quota.db"
_STV_RATES_CACHE_LOCK = threading.Lock()
_STV_RATES_CACHE: dict[str, Any] = {"ts": 0.0, "mtime": 0.0, "data": None}
_STV_DEFAULT_RATES = {
    "tier_key": "ultra",
    "tier_short": "Ultra",
    "gemini": {"pw_per_usd": 0.63, "p5_per_usd": 0.63 * 2.84, "ratio": 2.84},
    "3p": {"pw_per_usd": 3.45, "p5_per_usd": 3.45 * 2.0, "ratio": 2.0},
}
_SUMMARY_TITLES_CACHE_LOCK = threading.Lock()
_SUMMARY_TITLES_CACHE: dict[str, Any] = {"d_mt": 0.0, "c_mt": 0.0, "map": {}}
_USAGE_SUBAGENT_SENDER_RE = re.compile(
    r"sender=([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.I,
)
_USAGE_NOISE_MARKERS = (
    "纯云端只读联网检索子引擎",
    "会话运行环境约束",
    "Security audit test:",
    "Use search_web ONCE",
    "Run `echo hi`",
)


def _get_stv_quota_rates() -> dict[str, Any]:
    """Read-only 5s-cached calibrated Ultra/Pro/Starter quota multipliers from local AI Usage (quota.db)."""
    now = time.time()
    with _STV_RATES_CACHE_LOCK:
        cached = _STV_RATES_CACHE.get("data")
        if isinstance(cached, dict) and (now - float(_STV_RATES_CACHE.get("ts") or 0.0)) < 5.0:
            return cached
    out = {
        "tier_key": _STV_DEFAULT_RATES["tier_key"],
        "tier_short": _STV_DEFAULT_RATES["tier_short"],
        "gemini": dict(_STV_DEFAULT_RATES["gemini"]),
        "3p": dict(_STV_DEFAULT_RATES["3p"]),
        "calibrated": False,
    }
    try:
        if _STV_QUOTA_DB_PATH.is_file():
            con = sqlite3.connect(f"file:{_STV_QUOTA_DB_PATH.as_posix()}?mode=ro", uri=True, timeout=1.5)
            rows = dict(
                con.execute(
                    "select k, v from meta where k in ('current_account', 'rates_by_tier', 'rates_by_account')"
                ).fetchall()
            )
            con.close()
            cur_acc = json.loads(rows.get("current_account") or "{}") if rows.get("current_account") else {}
            r_tier = json.loads(rows.get("rates_by_tier") or "{}") if rows.get("rates_by_tier") else {}
            r_acc = json.loads(rows.get("rates_by_account") or "{}") if rows.get("rates_by_account") else {}
            tk = str(cur_acc.get("tier_key") or "ultra").strip().lower() or "ultra"
            ts_lbl = str(cur_acc.get("tier_short") or ("Ultra" if tk == "ultra" else "Pro" if tk == "pro" else "Starter")).strip()
            em = str(cur_acc.get("email") or "").strip()
            out["tier_key"] = tk
            out["tier_short"] = ts_lbl
            for grp in ("gemini", "3p"):
                src = (r_acc.get(em) or {}).get(grp) if (em and isinstance(r_acc, dict)) else None
                if not isinstance(src, dict) or not src.get("pw_per_usd"):
                    src = (r_tier.get(tk) or {}).get(grp) if isinstance(r_tier, dict) else None
                if isinstance(src, dict) and src.get("pw_per_usd"):
                    pw = float(src["pw_per_usd"])
                    rat = float(src.get("ratio") or (2.84 if grp == "gemini" else 2.0))
                    p5 = float(src.get("p5_per_usd") or (pw * rat))
                    out[grp] = {"pw_per_usd": pw, "p5_per_usd": p5, "ratio": rat}
                    out["calibrated"] = True
    except Exception:
        pass
    with _STV_RATES_CACHE_LOCK:
        _STV_RATES_CACHE["ts"] = now
        _STV_RATES_CACHE["data"] = out
    return out


def _estimate_aligned_agy_usd(model_id: str, in_t: int, ca_t: int, out_t: int) -> float:
    """Official-parity USD cost basis matching AI Usage (simple-token-view/quota.py `_estimate_cost`)."""
    m = str(model_id or "").strip().lower()
    if "claude-sonnet" in m:
        return (in_t * 3.0 + out_t * 15.0 + ca_t * 0.30) / 1_000_000.0
    if "claude" in m or "opus" in m:
        return (in_t * 5.0 + out_t * 25.0 + ca_t * 0.50) / 1_000_000.0
    if "gemini-4-neon" in m or "orchestrator-neon" in m:
        return (in_t * 2.0 + out_t * 12.0 + ca_t * 0.50) / 1_000_000.0
    if "gemini-4-carbon" in m or "orchestrator" in m:
        return (in_t * 1.25 + out_t * 10.0 + ca_t * 0.3125) / 1_000_000.0
    if "gemini-4-argon" in m:
        return (in_t * 0.75 + out_t * 4.5 + ca_t * 0.1875) / 1_000_000.0
    if "gemini-4-hydrogen" in m:
        return (in_t * 0.30 + out_t * 1.80 + ca_t * 0.075) / 1_000_000.0
    if "gemini-4" in m:
        return (in_t * 1.25 + out_t * 10.0 + ca_t * 0.3125) / 1_000_000.0
    if "gemini" in m:
        return (in_t * 0.15 + out_t * 0.60 + ca_t * 0.0375) / 1_000_000.0
    return (in_t * 0.50 + out_t * 1.50 + ca_t * 0.05) / 1_000_000.0


def _agy_quota_group_for_model(model_id: str) -> str:
    m = str(model_id or "").strip().lower()
    if "claude" in m or "opus" in m or "sonnet" in m or "gpt" in m:
        return "3p"
    return "gemini"


def _calc_aligned_step_metrics(
    model_id: str, in_t: int, ca_t: int, out_t: int, ts: float = 0.0
) -> tuple[float, float, float, float]:
    """Return `(cost_usd, quota_5h_pct, quota_week_pct, cost_cny)` aligned 1:1 with AI Usage."""
    if _is_deepseek_model(model_id):
        cost_cny = _calc_deepseek_cost_cny(model_id, in_t, ca_t, out_t, ts=ts)
        return (cost_cny / _USD_TO_CNY), 0.0, 0.0, cost_cny
    cost_usd = _estimate_aligned_agy_usd(model_id, in_t, ca_t, out_t)
    rates = _get_stv_quota_rates()
    grp = _agy_quota_group_for_model(model_id)
    r_obj = rates.get(grp) or _STV_DEFAULT_RATES[grp]
    qw = cost_usd * float(r_obj.get("pw_per_usd") or 0.63)
    q5 = cost_usd * float(r_obj.get("p5_per_usd") or (qw * float(r_obj.get("ratio") or 2.84)))
    return cost_usd, q5, qw, (cost_usd * _USD_TO_CNY)


def _calc_step_cost_and_quota(model_id: str, in_t: int, ca_t: int, out_t: int, ts: float = 0.0) -> tuple[float, float]:
    cost_usd, q5, _, _ = _calc_aligned_step_metrics(model_id, in_t, ca_t, out_t, ts=ts)
    return cost_usd, q5


def _load_all_summary_titles() -> dict[str, str]:
    """Read-only mtime-cached official conversation titles from both Desktop and CLI `conversation_summaries.db`."""
    d_db = DESKTOP_BRAIN.parent / "conversation_summaries.db"
    c_db = CLI_BRAIN.parent / "conversation_summaries.db"

    def _mt(p: pathlib.Path) -> float:
        if not p.is_file():
            return 0.0
        try:
            wal = p.with_name(p.name + "-wal")
            return max(p.stat().st_mtime, wal.stat().st_mtime if wal.is_file() else 0.0)
        except OSError:
            return 0.0

    d_mt = _mt(d_db)
    c_mt = _mt(c_db)
    with _SUMMARY_TITLES_CACHE_LOCK:
        if d_mt == _SUMMARY_TITLES_CACHE["d_mt"] and c_mt == _SUMMARY_TITLES_CACHE["c_mt"] and _SUMMARY_TITLES_CACHE["map"]:
            return _SUMMARY_TITLES_CACHE["map"]

    tmap: dict[str, str] = {}
    for db_p, overwrite in ((d_db, True), (c_db, False)):
        if not db_p.is_file():
            continue
        try:
            con = sqlite3.connect(f"file:{db_p.as_posix()}?mode=ro", uri=True, timeout=1.5)
            rows = con.execute("SELECT conversation_id, title, preview FROM conversation_summaries").fetchall()
            con.close()
            for r_cid, r_title, r_prev in rows:
                cs = str(r_cid or "").strip()
                if not cs or (not overwrite and cs in tmap):
                    continue
                ct = str(r_title or "").strip()
                if not ct and r_prev:
                    cleaned = _clean_user_text(str(r_prev), strip_att_note=True)
                    cleaned = re.sub(r"^/swarm\s+", "", cleaned.strip(), flags=re.I).strip()
                    for ln in cleaned.splitlines():
                        ln = re.sub(r"^[#*\->\s`]+", "", ln.strip()).strip()
                        if ln and not ln.startswith(("<", "【")):
                            ct = ln[:48]
                            break
                if ct:
                    tmap[cs] = ct[:64]
        except Exception:
            pass
    with _SUMMARY_TITLES_CACHE_LOCK:
        _SUMMARY_TITLES_CACHE["d_mt"] = d_mt
        _SUMMARY_TITLES_CACHE["c_mt"] = c_mt
        _SUMMARY_TITLES_CACHE["map"] = tmap
    return tmap


def _lookup_stv_session_turns(cand_cids: list[str]) -> list[dict[str, Any]]:
    """Read-only lookup of calibrated per-turn quota rows from AI Usage `quota.db` (zero personal emails)."""
    clean_cids = [str(x).strip() for x in cand_cids if str(x or "").strip()]
    if not clean_cids or not _STV_QUOTA_DB_PATH.is_file():
        return []
    try:
        con = sqlite3.connect(f"file:{_STV_QUOTA_DB_PATH.as_posix()}?mode=ro", uri=True, timeout=1.5)
        cols = {r[1] for r in con.execute("pragma table_info(turns)").fetchall()}
        has_sub = "subagent_tokens" in cols and "subagent_steps" in cols
        has_xgrp = "xgrp_p5" in cols and "xgrp_pw" in cols
        sub_sql = "subagent_tokens, subagent_steps" if has_sub else "0, 0"
        xgrp_sql = "xgrp_p5, xgrp_pw" if has_xgrp else "0.0, 0.0"
        out: list[dict[str, Any]] = []
        for sid in clean_cids:
            rows = con.execute(
                f"select turn, tokens, p5, pw, first_ts, last_ts, steps, input, output, cache, cost, tier, {sub_sql}, g5, gw, {xgrp_sql} "
                "from turns where client='antigravity' and sid=? order by turn asc",
                (sid,),
            ).fetchall()
            if rows:
                for r in rows:
                    raw_tier = str(r[11] or "")
                    tl = "Ultra" if "ultra" in raw_tier.lower() else ("Pro" if "pro" in raw_tier.lower() else ("Starter" if "starter" in raw_tier.lower() else "Ultra"))
                    is_3p_turn = float(r[15] or 0.0) > 0.0 and float(r[14] or 0.0) <= 0.0
                    out.append({
                        "turn": int(r[0] or 0),
                        "tokens": int(r[1] or 0),
                        "p5": float(r[2] or 0.0),
                        "pw": float(r[3] or 0.0),
                        "first_ts": float(r[4] or 0.0),
                        "last_ts": float(r[5] or 0.0),
                        "steps": int(r[6] or 0),
                        "input": int(r[7] or 0),
                        "output": int(r[8] or 0),
                        "cache": int(r[9] or 0),
                        "cost": float(r[10] or 0.0),
                        "tier": tl,
                        "subagent_tokens": int(r[12] or 0),
                        "subagent_steps": int(r[13] or 0),
                        "pool": "3p" if is_3p_turn else "gemini",
                        "xgrp_p5": float(r[16] or 0.0),
                        "xgrp_pw": float(r[17] or 0.0),
                    })
                break
        con.close()
        return out
    except Exception:
        return []


def _enrich_messages_with_calibrated_turn_usage(
    messages: list[dict[str, Any]],
    cand_cids: list[str],
) -> list[dict[str, Any]]:
    """Align each assistant turn's `usage` with AI Usage's calibrated `quota.db` rows without mutating cached dicts."""
    if not messages:
        return messages
    stv_turns = _lookup_stv_session_turns(cand_cids)
    if not stv_turns:
        return messages

    # Group assistant message indices belonging to each user turn
    out_msgs = [dict(m) for m in messages]
    turn_groups: list[tuple[float, float, list[int]]] = []
    cur_u_ts = 0.0
    cur_asst_idxs: list[int] = []
    for idx, m in enumerate(out_msgs):
        role = m.get("role")
        m_ts = _parse_iso_ts(str(m.get("time") or m.get("started_at") or ""))
        if role == "user":
            if cur_asst_idxs:
                turn_groups.append((cur_u_ts, m_ts, cur_asst_idxs))
                cur_asst_idxs = []
            cur_u_ts = m_ts
        elif role == "assistant":
            cur_asst_idxs.append(idx)
    if cur_asst_idxs:
        turn_groups.append((cur_u_ts, float("inf"), cur_asst_idxs))

    if not turn_groups:
        return out_msgs

    used_stv: set[int] = set()
    for u_ts, next_u_ts, a_idxs in turn_groups:
        asst_with_usage = [i for i in a_idxs if isinstance(out_msgs[i].get("usage"), dict) and not out_msgs[i]["usage"].get("is_deepseek")]
        if not asst_with_usage:
            continue
        # Match closest unused stv_turn within [u_ts - 20s, next_u_ts + 5s]
        first_a_ts = _parse_iso_ts(str(out_msgs[asst_with_usage[0]].get("started_at") or out_msgs[asst_with_usage[0]].get("time") or ""))
        ref_ts = u_ts if u_ts > 0.0 else first_a_ts
        best_j = -1
        best_diff = 1e18
        for j, st in enumerate(stv_turns):
            if j in used_stv:
                continue
            st_ft = float(st.get("first_ts") or st.get("last_ts") or 0.0)
            if ref_ts > 0.0 and st_ft > 0.0:
                if st_ft < ref_ts - 30.0 or (next_u_ts < 1e15 and st_ft > next_u_ts + 15.0):
                    continue
                diff = abs(st_ft - ref_ts)
                if diff < best_diff:
                    best_diff = diff
                    best_j = j
        if best_j < 0:
            continue
        used_stv.add(best_j)
        st = stv_turns[best_j]
        st_p5 = float(st.get("p5") or 0.0)
        st_pw = float(st.get("pw") or 0.0)
        st_tier = str(st.get("tier") or "Ultra")
        st_sub_tok = int(st.get("subagent_tokens") or 0)
        st_sub_stp = int(st.get("subagent_steps") or 0)
        st_cost_total = float(st.get("cost") or 0.0)
        st_pool = str(st.get("pool") or "gemini")
        st_xgrp_p5 = float(st.get("xgrp_p5") or 0.0)
        st_xgrp_pw = float(st.get("xgrp_pw") or 0.0)

        # Separate each bubble's OWN main-agent cost from subagent cost so small earlier bubbles
        # NEVER absorb subagent quota, and the subagent-owning bubble reflects the true total cost & quota.
        seg_costs = [max(1e-6, float(out_msgs[i]["usage"].get("cost_usd") or 0.0)) for i in asst_with_usage]
        sum_main_cost = sum(seg_costs) or 1e-6
        sub_cost_extra = max(0.0, st_cost_total - sum_main_cost) if st_sub_tok > 0 else 0.0
        denom_cost = (sum_main_cost + sub_cost_extra) if sub_cost_extra > 0.0 else sum_main_cost
        sub_owner_pos = len(asst_with_usage) - 1
        for k_pos, msg_i in enumerate(asst_with_usage):
            u_copy = dict(out_msgs[msg_i]["usage"])
            own_cost = seg_costs[k_pos]
            eff_cost = own_cost + (sub_cost_extra if k_pos == sub_owner_pos else 0.0)
            frac = eff_cost / denom_cost
            u_copy["quota_5h_pct"] = round(st_p5 * frac, 3)
            u_copy["quota_week_pct"] = round(st_pw * frac, 3)
            u_copy["tier"] = st_tier
            u_copy["quota_pool"] = st_pool
            u_copy["calibrated"] = True
            if k_pos == sub_owner_pos:
                if sub_cost_extra > 0.0:
                    u_copy["cost_usd"] = round(eff_cost, 4)
                    u_copy["cost_cny"] = round(eff_cost * _USD_TO_CNY, 3)
                if st_sub_tok > 0:
                    u_copy["subagent_tokens"] = st_sub_tok
                    u_copy["subagent_steps"] = st_sub_stp
                    u_copy["total_with_subagents"] = int(u_copy.get("total_tokens") or 0) + st_sub_tok
                if st_xgrp_p5 >= 0.01:
                    u_copy["xgrp_5h_pct"] = round(st_xgrp_p5, 2)
                    u_copy["xgrp_week_pct"] = round(st_xgrp_pw, 2)
            out_msgs[msg_i]["usage"] = u_copy

    return out_msgs


def _classify_usage_pool(model_id: str) -> tuple[str, str]:
    m = str(model_id or "").strip().lower()
    if "deepseek" in m:
        return ("deepseek", "DeepSeek V4")
    if "orchestrator" in m:
        return ("orchestrator", "Orchestrator 智能编排")
    if "neon" in m:
        return ("neon", "Gemini 4 Neon")
    if "hydrogen" in m:
        return ("hydrogen", "Gemini 4 Hydrogen")
    if "carbon" in m:
        return ("carbon", "Gemini 4 Carbon")
    if "argon" in m or "flash" in m:
        return ("argon_flash", "Gemini 4 Argon & Flash")
    if "claude" in m or "opus" in m or "sonnet" in m:
        return ("claude", "Claude 5.5")
    if "gpt" in m:
        return ("oss", "GPT-OSS / 开源")
    return ("other", "其他 Antigravity 模型")


# ---------------------------------------------------------------------------
# Antigravity Context Window Engine (100% Standalone + Optional Live Enrich)
# ---------------------------------------------------------------------------

_MODEL_DISPLAY_OVERRIDES: dict[str, str] = {
    "gemini-pro-orchestrator-neon": "Orchestrator · Neon",
    "gemini-pro-orchestrator": "Orchestrator · Carbon",
    "gemini-pro-orchestrator-argon": "Orchestrator · Argon",
    "gpt-oss-120b-medium": "GPT-OSS 120B (Medium)",
    "gpt-oss-120b": "GPT-OSS 120B",
    "deepseek-v4-pro-max": "DeepSeek V4 Pro (Max)",
    "deepseek-v4-pro-high": "DeepSeek V4 Pro (High)",
    "deepseek-v4-pro-low": "DeepSeek V4 Pro (Low)",
    "deepseek-v4-pro-off": "DeepSeek V4 Pro (Off)",
    "deepseek-v4-pro": "DeepSeek V4 Pro",
    "deepseek-flash-max": "DeepSeek V4.1 Flash (Max)",
    "deepseek-flash-high": "DeepSeek V4.1 Flash (High)",
    "deepseek-flash-low": "DeepSeek V4.1 Flash (Low)",
    "deepseek-flash-off": "DeepSeek V4.1 Flash (Off)",
    "deepseek-flash": "DeepSeek V4.1 Flash",
    "deepseek-v4-flash": "DeepSeek V4.1 Flash",
    "deepseek-v4-flash-vision-exp": "DeepSeek V4.1 Flash",
    "deepseek-reasoner": "DeepSeek V4.1 Flash (High)",
    "deepseek-chat": "DeepSeek V4.1 Flash (Off)",
}
_MODEL_EFFORT_LABELS: dict[str, str] = {
    "max": "Max",
    "xhigh": "XHigh",
    "high": "High",
    "medium": "Medium",
    "low": "Low",
    "off": "Off",
    "thinking": "Thinking",
}


def _lookup_model_context_limit(model_id: str) -> int:
    m = str(model_id or "").strip().lower()
    if not m:
        return 512000
    if m.startswith(("deepseek-flash", "deepseek-v4", "deepseek-chat", "deepseek-reasoner")):
        return 1048576
    if m.startswith((
        "gemini-4-neon",
        "gemini-4-carbon",
        "gemini-4-hydrogen",
        "gemini-4-argon",
        "gemini-pro-orchestrator",
    )):
        return 512000
    if m.startswith((
        "gemini-3.8-flash",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
    )):
        return 256000
    if m.startswith((
        "claude-opus-4",
        "claude-sonnet-4",
        "claude-3.",
        "claude-3-",
    )):
        return 200000
    if m.startswith((
        "gemini-3-flash",
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
        "gemini-2.5-",
    )):
        return 128000
    if m.startswith("deepseek-"):
        return 1048576
    if m.startswith("gpt-oss-120b"):
        return 80000
    if "orchestrator" in m or any(k in m for k in ("neon", "carbon", "hydrogen", "argon")):
        return 512000
    if "opus-5" in m or "sonnet-5" in m or "3.8-flash" in m:
        return 256000
    if "claude" in m:
        return 200000
    if "gpt-oss" in m:
        return 80000
    return 512000


def _format_window_limit_label(limit: int) -> str:
    n = max(0, int(limit or 0))
    if n in (1_000_000, 1_048_576):
        return "1M"
    if n in (2_000_000, 2_097_152):
        return "2M"
    if n >= 1_000_000:
        lbl = f"{n / 1_000_000:.1f}M"
        return lbl[:-3] + "M" if lbl.endswith(".0M") else lbl
    if n >= 1000:
        return f"{round(n / 1000)}K"
    return str(n)


def _format_model_display_label(model_id: str) -> str:
    raw = str(model_id or "").strip()
    if not raw:
        return "Unknown"
    low = raw.lower()
    if low in _MODEL_DISPLAY_OVERRIDES:
        return _MODEL_DISPLAY_OVERRIDES[low]
    m_cl = re.match(r"^claude-([a-z]+)-(\d+)[-.](\d+)(?:-(xhigh|high|medium|low|thinking))?$", low)
    if m_cl:
        fam = m_cl.group(1).capitalize()
        ver = f"{m_cl.group(2)}.{m_cl.group(3)}"
        eff = _MODEL_EFFORT_LABELS.get(m_cl.group(4) or "", "")
        return f"Claude {fam} {ver}" + (f" ({eff})" if eff else "")
    m_gm = re.match(r"^gemini-([0-9.]+)-([a-z0-9-]+?)(?:-(xhigh|high|medium|low|thinking))?$", low)
    if m_gm:
        ver = m_gm.group(1)
        fam = " ".join(p.capitalize() for p in m_gm.group(2).split("-") if p)
        eff = _MODEL_EFFORT_LABELS.get(m_gm.group(3) or "", "")
        return f"Gemini {ver} {fam}" + (f" ({eff})" if eff else "")
    parts = [p for p in re.split(r"[-_]+", raw) if p]
    if parts and parts[-1].lower() in _MODEL_EFFORT_LABELS and len(parts) > 1:
        eff = _MODEL_EFFORT_LABELS[parts[-1].lower()]
        base = " ".join(p.upper() if p.lower() in ("gpt", "oss") else p.capitalize() for p in parts[:-1])
        return f"{base} ({eff})"
    return " ".join(p.upper() if p.lower() in ("gpt", "oss") else p.capitalize() for p in parts)


def _calc_context_status_level(used_pct: float) -> str:
    if used_pct < 50.0:
        return "low"
    if used_pct < 75.0:
        return "mid"
    if used_pct < 90.0:
        return "high"
    return "critical"


def _parse_transcript_context_file(tf: pathlib.Path) -> dict[str, Any] | None:
    """mtime+size cached standalone extraction of context-window metrics from transcript.jsonl."""
    try:
        st = tf.stat()
    except OSError:
        return None
    if st.st_size <= 0:
        return None
    key = tf.as_posix()
    with _CTX_CACHE_LOCK:
        cached = _CTX_FILE_CACHE.get(key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return dict(cached[2]) if cached[2] is not None else None

    turns = 0
    steps = 0
    has_explicit_user = False
    sess_in = 0
    sess_ca = 0
    turn_in = 0
    turn_ca = 0
    last_in = 0
    last_ca = 0
    last_out = 0
    last_think_out = 0
    last_resp_out = 0
    last_model = ""
    prev_step_ts = 0.0
    last_speed_tps: float | None = None
    speed_out_sum = 0
    speed_dt_sum = 0.0

    try:
        with tf.open("r", encoding="utf-8", errors="ignore") as fh:
            for ln in fh:
                s = ln.strip()
                if not s:
                    continue
                if '"PLANNER_RESPONSE"' not in s and '"USER_INPUT"' not in s:
                    if '"created_at"' in s:
                        try:
                            o_ts = json.loads(s)
                            if isinstance(o_ts, dict):
                                ts_any = _parse_iso_ts(o_ts.get("created_at"))
                                if ts_any > 0.0:
                                    prev_step_ts = ts_any
                        except Exception:
                            pass
                    continue
                try:
                    obj = json.loads(s)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                st_t = str(obj.get("type") or "")
                ts = _parse_iso_ts(obj.get("created_at"))
                if st_t == "USER_INPUT":
                    if obj.get("source") == "USER_EXPLICIT":
                        has_explicit_user = True
                        turns += 1
                        turn_in = 0
                        turn_ca = 0
                    elif not has_explicit_user:
                        turn_in = 0
                        turn_ca = 0
                elif st_t == "PLANNER_RESPONSE":
                    mod = str(obj.get("model") or "").strip()
                    if mod:
                        last_model = mod
                    in_t = max(0, int(obj.get("input_tokens") or 0))
                    ca_t = max(0, int(obj.get("cache_read_tokens") or 0))
                    out_t = max(0, int(obj.get("output_tokens") or 0))
                    if in_t > 0 or ca_t > 0 or out_t > 0:
                        steps += 1
                        sess_in += in_t
                        sess_ca += ca_t
                        turn_in += in_t
                        turn_ca += ca_t
                        last_in = in_t
                        last_ca = ca_t
                        last_out = out_t
                        if prev_step_ts > 0.0 and ts > prev_step_ts:
                            dt = ts - prev_step_ts
                            if 0.4 <= dt <= 120.0 and out_t >= 16:
                                last_speed_tps = out_t / dt
                                speed_out_sum += out_t
                                speed_dt_sum += dt
                        raw_think_tok = obj.get("thinking_tokens")
                        if isinstance(raw_think_tok, int) and raw_think_tok >= 0:
                            last_think_out = min(out_t, raw_think_tok)
                            last_resp_out = max(0, out_t - last_think_out)
                        elif out_t <= 0:
                            last_think_out = 0
                            last_resp_out = 0
                        else:
                            th_len = len(str(obj.get("thinking") or ""))
                            ct_len = len(str(obj.get("content") or ""))
                            tcs = obj.get("tool_calls")
                            tc_len = len(json.dumps(tcs, ensure_ascii=False)) if tcs else 0
                            resp_len = ct_len + tc_len
                            if th_len > 0 and resp_len > 0:
                                last_think_out = round(out_t * th_len / (th_len + resp_len))
                                last_resp_out = max(0, out_t - last_think_out)
                            elif th_len > 0:
                                last_think_out = out_t
                                last_resp_out = 0
                            else:
                                last_think_out = 0
                                last_resp_out = out_t
                if ts > 0.0:
                    prev_step_ts = ts
    except OSError:
        return None

    result: dict[str, Any] | None = None
    if steps > 0:
        used_tokens = last_in + last_ca + last_out
        window_limit = _lookup_model_context_limit(last_model)
        remaining_tokens = max(0, window_limit - used_tokens)
        used_pct = round((used_tokens * 100.0 / window_limit), 1) if window_limit > 0 else 0.0
        turn_prompt = turn_in + turn_ca
        sess_prompt = sess_in + sess_ca
        denom = used_tokens if used_tokens > 0 else 1
        usage_breakdown = [
            {"key": "cache_read", "label": "缓存读取", "tokens": last_ca, "pct": round(last_ca * 100.0 / denom, 1), "color": "#34d399"},
            {"key": "uncached_input", "label": "新增输入", "tokens": last_in, "pct": round(last_in * 100.0 / denom, 1), "color": "#38bdf8"},
            {"key": "thinking_output", "label": "思考推理", "tokens": last_think_out, "pct": round(last_think_out * 100.0 / denom, 1), "color": "#a78bfa"},
            {"key": "response_output", "label": "正文回复", "tokens": last_resp_out, "pct": round(last_resp_out * 100.0 / denom, 1), "color": "#f59e0b"},
        ]
        result = {
            "used_tokens": used_tokens,
            "window_limit": window_limit,
            "window_limit_label": _format_window_limit_label(window_limit),
            "remaining_tokens": remaining_tokens,
            "used_pct": used_pct,
            "status_level": _calc_context_status_level(used_pct),
            "model_id": last_model,
            "model_label": _format_model_display_label(last_model),
            "turn_cache_hit_pct": round((turn_ca * 100.0 / turn_prompt), 1) if turn_prompt > 0 else 0.0,
            "turn_cache_tokens": turn_ca,
            "session_cache_hit_pct": round((sess_ca * 100.0 / sess_prompt), 1) if sess_prompt > 0 else 0.0,
            "session_cache_tokens": sess_ca,
            "speed_tps": round(last_speed_tps, 1) if last_speed_tps is not None else None,
            "avg_speed_tps": round(speed_out_sum / speed_dt_sum, 1) if speed_dt_sum > 0.0 else None,
            "breakdown": None,
            "usage_breakdown": usage_breakdown,
            "turns": turns if turns > 0 else 1,
            "steps": steps,
            "source": "transcript",
            "is_live": False,
            "is_generating": False,
        }

    with _CTX_CACHE_LOCK:
        if len(_CTX_FILE_CACHE) >= _CTX_CACHE_MAX:
            for drop_k in list(_CTX_FILE_CACHE.keys())[: _CTX_CACHE_MAX // 4]:
                _CTX_FILE_CACHE.pop(drop_k, None)
        _CTX_FILE_CACHE[key] = (st.st_mtime_ns, st.st_size, dict(result) if result is not None else None)
    return result


def _sanitize_breakdown_list(raw_list: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw_list, list) or not raw_list:
        return None
    out: list[dict[str, Any]] = []
    for item in raw_list[:12]:
        if not isinstance(item, dict):
            continue
        k = str(item.get("key") or "").strip()[:32]
        if not k:
            continue
        color_raw = str(item.get("color") or "#38bdf8").strip()
        color = color_raw if _SAFE_HEX_COLOR_RE.match(color_raw) else "#38bdf8"
        try:
            tok = max(0, int(item.get("tokens") or 0))
        except (TypeError, ValueError):
            tok = 0
        try:
            pct = round(max(0.0, float(item.get("pct") or 0.0)), 1)
        except (TypeError, ValueError):
            pct = 0.0
        entry: dict[str, Any] = {
            "key": k,
            "tokens": tok,
            "pct": pct,
            "color": color,
        }
        lbl = str(item.get("label") or "").strip()[:48]
        if lbl:
            entry["label"] = lbl
        out.append(entry)
    return out or None


def _probe_live_context_window_once(cid: str) -> tuple[dict[str, Any] | None, bool]:
    """Perform a single loopback/env HTTP probe for live context window. Returns (data_or_None, reachable)."""
    env_url = str(os.environ.get("AGY_CONTEXT_WINDOW_API_URL") or "").strip()
    target_url = ""
    use_direct = True
    if env_url:
        try:
            if "{cid}" in env_url:
                cand_url = env_url.replace("{cid}", urllib.parse.quote(cid))
            else:
                sep = "&" if "?" in env_url else "?"
                cand_url = f"{env_url}{sep}sid={urllib.parse.quote(cid)}"
            pu = urllib.parse.urlparse(cand_url)
            host_lc = (pu.hostname or "").lower()
            is_local = pu.scheme == "http" and host_lc in ("127.0.0.1", "localhost", "::1")
            is_https = pu.scheme == "https" and bool(host_lc)
            if is_local or is_https:
                target_url = cand_url
                use_direct = is_local
        except Exception:
            target_url = ""
    else:
        target_url = f"http://127.0.0.1:18492/context-window?sid={urllib.parse.quote(cid)}"
        use_direct = True

    sanitized: dict[str, Any] | None = None
    reachable = False
    if target_url:
        try:
            req = urllib.request.Request(target_url, headers={"Accept": "application/json"}, method="GET")
            opener = _DIRECT_OPENER if use_direct else urllib.request.build_opener()
            with opener.open(req, timeout=0.35 if use_direct else 0.75) as resp:
                reachable = True
                if getattr(resp, "status", 200) == 200:
                    raw = json.loads(resp.read(262144).decode("utf-8", errors="replace"))
                    cw = raw.get("context_window") if isinstance(raw, dict) and isinstance(raw.get("context_window"), dict) else (raw if isinstance(raw, dict) else None)
                    if isinstance(cw, dict):
                        out: dict[str, Any] = {}
                        for ik in ("used_tokens", "remaining_tokens", "window_limit", "turn_cache_tokens", "session_cache_tokens", "turns", "turn_count", "steps"):
                            if cw.get(ik) is not None:
                                try:
                                    out[ik] = max(0, int(cw[ik]))
                                except (TypeError, ValueError):
                                    pass
                        for fk in ("used_pct", "speed_tps", "avg_speed_tps", "turn_cache_hit_pct", "session_cache_hit_pct"):
                            if cw.get(fk) is not None:
                                try:
                                    out[fk] = round(float(cw[fk]), 1)
                                except (TypeError, ValueError):
                                    pass
                        for sk in ("window_limit_label", "model_id", "model_label", "source"):
                            if cw.get(sk):
                                out[sk] = str(cw[sk]).strip()[:64]
                        if "is_live" in cw:
                            out["is_live"] = bool(cw["is_live"])
                        if "is_generating" in cw:
                            out["is_generating"] = bool(cw["is_generating"])
                        bd = _sanitize_breakdown_list(cw.get("breakdown"))
                        if bd:
                            out["breakdown"] = bd
                        ubd = _sanitize_breakdown_list(cw.get("usage_breakdown"))
                        if ubd:
                            out["usage_breakdown"] = ubd
                        if out:
                            sanitized = out
        except urllib.error.HTTPError:
            reachable = True
            sanitized = None
        except Exception:
            reachable = False
            sanitized = None
    return sanitized, reachable


def _store_live_context_cache(cid: str, sanitized: dict[str, Any] | None, reachable: bool) -> None:
    global _LIVE_CTX_UNREACHABLE_UNTIL
    now = time.time()
    now_m = time.monotonic()
    with _LIVE_CTX_CACHE_LOCK:
        if not reachable:
            _LIVE_CTX_UNREACHABLE_UNTIL = now_m + _LIVE_CTX_NEG_BACKOFF_SEC
        else:
            _LIVE_CTX_UNREACHABLE_UNTIL = 0.0
        if len(_LIVE_CTX_CACHE) >= _LIVE_CTX_CACHE_MAX:
            for drop_k in list(_LIVE_CTX_CACHE.keys())[: _LIVE_CTX_CACHE_MAX // 4]:
                _LIVE_CTX_CACHE.pop(drop_k, None)
        _LIVE_CTX_CACHE[cid] = (now, dict(sanitized) if sanitized is not None else None)


def _fetch_optional_live_context_window(cid: str, *, allow_stale: bool = False) -> dict[str, Any] | None:
    """Strictly fail-silent optional live context-window enrichment (env URL or loopback :18492), cached with backoff & SWR."""
    if not _is_valid_cid(cid):
        return None
    now = time.time()
    now_m = time.monotonic()
    need_bg = False
    stale_data: dict[str, Any] | None = None
    with _LIVE_CTX_CACHE_LOCK:
        cached = _LIVE_CTX_CACHE.get(cid)
        if cached is not None:
            age = now - cached[0]
            if age < _LIVE_CTX_CACHE_TTL_SEC:
                return dict(cached[1]) if cached[1] is not None else None
            if cached[1] is None and age < _LIVE_CTX_NEG_BACKOFF_SEC and now_m < _LIVE_CTX_UNREACHABLE_UNTIL:
                return None
            if allow_stale and age < 20.0:
                stale_data = dict(cached[1]) if cached[1] is not None else None
                if cid not in _LIVE_CTX_REFRESHING_CIDS and now_m >= _LIVE_CTX_UNREACHABLE_UNTIL:
                    _LIVE_CTX_REFRESHING_CIDS.add(cid)
                    need_bg = True
                else:
                    return stale_data
        elif now_m < _LIVE_CTX_UNREACHABLE_UNTIL:
            return None

    if need_bg:
        def _bg_ctx(target_cid: str) -> None:
            try:
                data_bg, reach_bg = _probe_live_context_window_once(target_cid)
                _store_live_context_cache(target_cid, data_bg, reach_bg)
            finally:
                with _LIVE_CTX_CACHE_LOCK:
                    _LIVE_CTX_REFRESHING_CIDS.discard(target_cid)

        threading.Thread(target=_bg_ctx, args=(cid,), name="live-ctx-refresh", daemon=True).start()
        return stale_data

    sanitized, reachable = _probe_live_context_window_once(cid)
    _store_live_context_cache(cid, sanitized, reachable)
    return sanitized


def compute_conversation_context_window(cid: str, *, allow_stale_live: bool = False) -> dict[str, Any]:
    """Compute standalone Antigravity context-window metrics from transcript.jsonl, with optional live enrichment."""
    default_model = str(load_or_create_config().get("default_model") or "gemini-4-neon-medium").strip()
    default_limit = _lookup_model_context_limit(default_model)
    is_local_active = _find_active_run(cid) is not None

    base: dict[str, Any] = {
        "used_tokens": 0,
        "window_limit": default_limit,
        "window_limit_label": _format_window_limit_label(default_limit),
        "remaining_tokens": default_limit,
        "used_pct": 0.0,
        "status_level": "low",
        "model_id": default_model,
        "model_label": _format_model_display_label(default_model),
        "turn_cache_hit_pct": 0.0,
        "turn_cache_tokens": 0,
        "session_cache_hit_pct": 0.0,
        "session_cache_tokens": 0,
        "speed_tps": None,
        "avg_speed_tps": None,
        "breakdown": None,
        "usage_breakdown": [
            {"key": "cache_read", "label": "缓存读取", "tokens": 0, "pct": 0.0, "color": "#34d399"},
            {"key": "uncached_input", "label": "新增输入", "tokens": 0, "pct": 0.0, "color": "#38bdf8"},
            {"key": "thinking_output", "label": "思考推理", "tokens": 0, "pct": 0.0, "color": "#a78bfa"},
            {"key": "response_output", "label": "正文回复", "tokens": 0, "pct": 0.0, "color": "#f59e0b"},
        ],
        "turns": 0,
        "steps": 0,
        "source": "transcript",
        "is_live": False,
        "is_generating": is_local_active,
    }

    if not _is_valid_cid(cid):
        return base

    # Gather candidate transcripts (primary + desktop/cli alias) and pick the freshest one with token data
    tf_cands: list[tuple[float, pathlib.Path, str]] = []
    seen_p: set[str] = set()

    def _add_tf(p: pathlib.Path | None, probe_cid: str) -> None:
        if p is None:
            return
        ps = p.as_posix()
        if ps in seen_p:
            return
        try:
            st = p.stat()
            if st.st_size > 0:
                seen_p.add(ps)
                tf_cands.append((st.st_mtime, p, probe_cid))
        except OSError:
            pass

    tf_main, src_main = _locate_transcript(cid)
    _add_tf(tf_main, cid)
    _add_tf(DEEPSEEK_BRAIN / cid / ".system_generated" / "logs" / "transcript.jsonl", cid)
    if src_main == "desktop":
        aliased = get_desktop_cli_alias(cid)
        if aliased and aliased != cid:
            _add_tf(CLI_BRAIN / aliased / ".system_generated" / "logs" / "transcript.jsonl", aliased)
    elif src_main == "mobile":
        parent_d = get_desktop_parent_for_cli(cid)
        if parent_d and parent_d != cid:
            _add_tf(DESKTOP_BRAIN / parent_d / ".system_generated" / "logs" / "transcript.jsonl", parent_d)

    tf_cands.sort(key=lambda item: item[0], reverse=True)
    live_probe_cid = cid
    for _, tf_path, p_cid in tf_cands:
        parsed = _parse_transcript_context_file(tf_path)
        if parsed is not None:
            base = dict(parsed)
            base["is_generating"] = is_local_active
            live_probe_cid = p_cid
            break

    # Optional fail-silent live enrichment (zero personal data hardcoded)
    live = _fetch_optional_live_context_window(live_probe_cid, allow_stale=allow_stale_live)
    if live is None and live_probe_cid != cid:
        live = _fetch_optional_live_context_window(cid, allow_stale=allow_stale_live)

    if isinstance(live, dict) and int(live.get("used_tokens") or 0) > 0:
        used_tokens = int(live["used_tokens"])
        window_limit = int(live.get("window_limit") or base.get("window_limit") or default_limit)
        if window_limit <= 0:
            window_limit = default_limit
        base["used_tokens"] = used_tokens
        base["window_limit"] = window_limit
        base["window_limit_label"] = str(live.get("window_limit_label") or _format_window_limit_label(window_limit))[:16]
        if live.get("remaining_tokens") is not None:
            base["remaining_tokens"] = max(0, int(live["remaining_tokens"]))
        else:
            base["remaining_tokens"] = max(0, window_limit - used_tokens)
        if live.get("used_pct") is not None:
            base["used_pct"] = round(max(0.0, float(live["used_pct"])), 1)
        else:
            base["used_pct"] = round((used_tokens * 100.0 / window_limit), 1) if window_limit > 0 else 0.0
        if live.get("model_id"):
            base["model_id"] = str(live["model_id"])
            base["model_label"] = str(live.get("model_label") or _format_model_display_label(base["model_id"]))
        elif live.get("model_label"):
            base["model_label"] = str(live["model_label"])
        for opt_k in ("speed_tps", "avg_speed_tps", "turn_cache_hit_pct", "turn_cache_tokens", "session_cache_hit_pct", "session_cache_tokens"):
            if live.get(opt_k) is not None:
                base[opt_k] = live[opt_k]
        if live.get("breakdown"):
            base["breakdown"] = live["breakdown"]
        if live.get("usage_breakdown"):
            base["usage_breakdown"] = live["usage_breakdown"]
        live_turns = live.get("turns") if live.get("turns") is not None else live.get("turn_count")
        if live_turns is not None:
            base["turns"] = max(int(base.get("turns") or 0), int(live_turns))
        if live.get("steps") is not None:
            base["steps"] = max(int(base.get("steps") or 0), int(live["steps"]))
        base["is_live"] = bool(live.get("is_live", True))
        base["is_generating"] = bool(live.get("is_generating", False)) or is_local_active
        base["source"] = str(live.get("source") or "live")[:32]
        # Always normalize status_level to canonical contract: low / mid / high / critical
        base["status_level"] = _calc_context_status_level(float(base["used_pct"]))

    return base


# ---------------------------------------------------------------------------
# Live Swarm Status Engine (100% Read-Only, Privacy-Safe)
# ---------------------------------------------------------------------------

def _sanitize_swarm_snippet(raw: str, max_len: int = 90) -> str:
    """Collapse whitespace, redact emails, and replace absolute host paths with basenames only."""
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not s:
        return ""
    s = _EMAIL_RE.sub("[redacted]", s)

    def _to_basename(m: re.Match[str]) -> str:
        tok = m.group(0).rstrip(".,;:!?`'\"])}")
        parts = [p for p in re.split(r"[/\\]+", tok) if p]
        return parts[-1] if parts else ""

    s = _WIN_ABS_PATH_RE.sub(_to_basename, s)
    s = _UNIX_HOME_PATH_RE.sub(_to_basename, s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        return s[: max_len - 1].rstrip() + "…"
    return s


def _locate_swarm_dir(cid: str) -> tuple[pathlib.Path | None, pathlib.Path]:
    """Locate .system_generated/swarm across DESKTOP_BRAIN & CLI_BRAIN (and desktop_to_cli_alias)."""
    if not _is_valid_cid(cid):
        return None, DESKTOP_BRAIN
    cands: list[str] = [cid]
    cli_alias = get_desktop_cli_alias(cid)
    if cli_alias and _is_valid_cid(cli_alias) and cli_alias not in cands:
        cands.append(cli_alias)
    parent_d = get_desktop_parent_for_cli(cid)
    if parent_d and _is_valid_cid(parent_d) and parent_d not in cands:
        cands.append(parent_d)

    found: list[tuple[float, pathlib.Path, pathlib.Path]] = []
    for c in cands:
        for root in (DESKTOP_BRAIN, CLI_BRAIN):
            sdir = root / c / ".system_generated" / "swarm"
            if not sdir.is_dir():
                continue
            mt = 0.0
            for fname in ("members.json", "board.jsonl", "plan.json", "swarm.json"):
                fp = sdir / fname
                try:
                    st = fp.stat()
                    if st.st_mtime > mt:
                        mt = st.st_mtime
                except OSError:
                    continue
            found.append((mt, sdir, root))
    if not found:
        return None, DESKTOP_BRAIN
    found.sort(key=lambda item: item[0], reverse=True)
    return found[0][1], found[0][2]


def _read_member_current_action(member_cid: str, primary_root: pathlib.Path) -> str:
    """Fast 16KB tail-read (mtime+size cached) of a member's transcript.jsonl for a privacy-safe action summary."""
    mcid = str(member_cid or "").strip()
    if not _is_valid_cid(mcid):
        return ""
    roots = (primary_root, CLI_BRAIN if primary_root == DESKTOP_BRAIN else DESKTOP_BRAIN)
    tf: pathlib.Path | None = None
    st = None
    for root in roots:
        cand = root / mcid / ".system_generated" / "logs" / "transcript.jsonl"
        try:
            cand_st = cand.stat()
            if cand_st.st_size > 0:
                tf = cand
                st = cand_st
                break
        except OSError:
            continue
    if tf is None or st is None:
        return ""

    cache_key = tf.as_posix()
    with _SWARM_ACTION_CACHE_LOCK:
        cached = _SWARM_ACTION_CACHE.get(cache_key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]

    action = ""
    try:
        tail_bytes = 16384
        with tf.open("rb") as fh:
            if st.st_size > tail_bytes:
                fh.seek(st.st_size - tail_bytes)
                raw = fh.read(tail_bytes)
                nl_idx = raw.find(b"\n")
                if nl_idx >= 0:
                    raw = raw[nl_idx + 1 :]
            else:
                raw = fh.read()
        lines = raw.decode("utf-8", errors="ignore").splitlines()
        for ln in reversed(lines):
            s = ln.strip()
            if not s or '"PLANNER_RESPONSE"' not in s:
                continue
            try:
                obj = json.loads(s)
            except Exception:
                continue
            if not isinstance(obj, dict) or obj.get("type") != "PLANNER_RESPONSE":
                continue
            tcs = obj.get("tool_calls") or []
            if isinstance(tcs, list) and tcs:
                def _unquote_arg(v: Any) -> str:
                    s_v = str(v or "").strip()
                    if len(s_v) >= 2 and s_v[0] == '"' and s_v[-1] == '"':
                        try:
                            dec = json.loads(s_v)
                            if isinstance(dec, str):
                                return dec.strip()
                        except Exception:
                            return s_v.strip('"').strip()
                    return s_v

                tc = tcs[-1] if isinstance(tcs[-1], dict) else {}
                tname = str(tc.get("name") or "").strip()
                targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                summary = _unquote_arg(targs.get("toolSummary"))
                if summary:
                    action = _sanitize_swarm_snippet(summary, 240)
                elif tname in ("read_file", "edit_file", "write_file", "write_to_file", "replace_file_content"):
                    raw_fp = _unquote_arg(targs.get("Path") or targs.get("TargetFile") or targs.get("path"))
                    fname = pathlib.Path(raw_fp).name if raw_fp else ""
                    action = _sanitize_swarm_snippet(f"{tname} {fname}".strip(), 240)
                elif tname == "run_command":
                    cmd_s = _unquote_arg(targs.get("CommandLine")).splitlines()[0] if targs.get("CommandLine") else ""
                    action = _sanitize_swarm_snippet(f"run: {cmd_s}" if cmd_s else "run_command", 240)
                elif tname == "swarm":
                    act = _unquote_arg(targs.get("action"))
                    nm = _unquote_arg(targs.get("name"))
                    action = _sanitize_swarm_snippet(f"swarm {act} {nm}".strip(), 240)
                elif tname == "post_message":
                    msg_s = _unquote_arg(targs.get("text")).splitlines()[0] if targs.get("text") else ""
                    action = _sanitize_swarm_snippet(f"post: {msg_s}" if msg_s else "post_message", 240)
                elif tname:
                    target = ""
                    for tk in ("query", "Url", "Role", "Action"):
                        if targs.get(tk):
                            target = _unquote_arg(targs.get(tk)).splitlines()[0]
                            break
                    action = _sanitize_swarm_snippet(f"{tname} {target}".strip(), 240)
            if not action:
                c_txt = _clean_assistant_text(str(obj.get("content") or ""))
                if c_txt:
                    action = _sanitize_swarm_snippet(c_txt, 240)
            if not action:
                th_txt = str(obj.get("thinking") or "").strip()
                if th_txt:
                    action = _sanitize_swarm_snippet(th_txt, 240)
            if action:
                break
    except OSError:
        action = ""

    with _SWARM_ACTION_CACHE_LOCK:
        if len(_SWARM_ACTION_CACHE) >= _SWARM_ACTION_CACHE_MAX:
            for drop_k in list(_SWARM_ACTION_CACHE.keys())[: _SWARM_ACTION_CACHE_MAX // 4]:
                _SWARM_ACTION_CACHE.pop(drop_k, None)
        _SWARM_ACTION_CACHE[cache_key] = (st.st_mtime_ns, st.st_size, action)
    return action


def _classify_swarm_member_state(m_raw: dict[str, Any]) -> tuple[str, bool]:
    killed = bool(m_raw.get("killed")) or str(m_raw.get("phase") or "").upper() == "KILLED"
    if killed:
        return "killed", True
    phase = str(m_raw.get("phase") or "").upper()
    wake_mode = str(m_raw.get("wake_mode") or "").lower()
    if phase == "RUNNING" and wake_mode == "working":
        return "working", False
    if phase == "RUNNING":
        return "waiting", False
    return "stopped", False


def _is_active_swarm_cli_run(cid: str) -> dict[str, Any] | None:
    rec = _find_active_run(cid)
    if rec and rec.get("running") and bool(rec.get("swarm_mode")):
        return rec
    return None


def _read_json_file_safe(p: pathlib.Path) -> dict[str, Any]:
    try:
        st = p.stat()
    except OSError:
        return {}
    key = p.as_posix()
    with _JSON_FILE_CACHE_LOCK:
        cached = _JSON_FILE_CACHE.get(key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        parsed = data if isinstance(data, dict) else {}
    except Exception:
        parsed = {}
    with _JSON_FILE_CACHE_LOCK:
        if len(_JSON_FILE_CACHE) >= _JSON_FILE_CACHE_MAX:
            for drop_k in list(_JSON_FILE_CACHE.keys())[: _JSON_FILE_CACHE_MAX // 4]:
                _JSON_FILE_CACHE.pop(drop_k, None)
        _JSON_FILE_CACHE[key] = (st.st_mtime_ns, st.st_size, parsed)
    return parsed


def _parse_swarm_board_cached(
    board_file: pathlib.Path,
) -> tuple[int, list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, str]]:
    try:
        st = board_file.stat()
    except OSError:
        return 0, [], {}, {}
    key = board_file.as_posix()
    with _SWARM_BOARD_CACHE_LOCK:
        cached = _SWARM_BOARD_CACHE.get(key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            _SWARM_BOARD_CACHE.move_to_end(key)
            return cached[2], cached[3], cached[4], cached[5]

    board_count = 0
    board_tail_dq: collections.deque[dict[str, Any]] = collections.deque(maxlen=60)
    agent_last_post: dict[str, dict[str, Any]] = {}
    agent_briefs: dict[str, str] = {}
    try:
        with board_file.open("r", encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                s = ln.strip()
                if not s:
                    continue
                try:
                    row = json.loads(s)
                except Exception:
                    continue
                if not isinstance(row, dict):
                    continue
                board_count += 1
                seq_val = int(row.get("seq") or board_count)
                agent_nm = str(row.get("agent") or "").strip()
                kind_str = str(row.get("kind") or "").strip()[:32]
                raw_txt = str(row.get("text") or "")
                clean_txt = _EMAIL_RE.sub("[redacted]", raw_txt)
                if len(clean_txt) > 24000:
                    clean_txt = clean_txt[:23999] + "…"
                t_str = str(row.get("time") or "").strip()[:32]
                entry: dict[str, Any] = {
                    "seq": seq_val,
                    "agent": agent_nm,
                    "text": clean_txt,
                    "time": t_str,
                }
                if kind_str:
                    entry["kind"] = kind_str
                board_tail_dq.append(entry)
                if agent_nm:
                    agent_last_post[agent_nm] = {
                        "seq": seq_val,
                        "preview": _sanitize_swarm_snippet(raw_txt, 300),
                        "time": t_str,
                        "has_done": "[done]" in raw_txt[:140].lower(),
                    }
                if kind_str == "brief" or (agent_nm == "coordinator" and raw_txt.startswith("@")):
                    m_b = re.match(r"^@([A-Za-z0-9][A-Za-z0-9_-]{0,31})\b\s*([\s\S]*)", raw_txt)
                    if m_b:
                        target_nm = m_b.group(1).strip()
                        brief_body = _sanitize_swarm_snippet(m_b.group(2), 600)
                        if target_nm and brief_body and (kind_str == "brief" or target_nm not in agent_briefs):
                            agent_briefs[target_nm] = brief_body
    except OSError:
        pass

    board_tail = list(board_tail_dq)
    with _SWARM_BOARD_CACHE_LOCK:
        _SWARM_BOARD_CACHE[key] = (st.st_mtime_ns, st.st_size, board_count, board_tail, agent_last_post, agent_briefs)
        _SWARM_BOARD_CACHE.move_to_end(key)
        while len(_SWARM_BOARD_CACHE) > _SWARM_BOARD_CACHE_MAX:
            _SWARM_BOARD_CACHE.popitem(last=False)
    return board_count, board_tail, agent_last_post, agent_briefs


def load_conversation_swarm_summary(cid: str) -> dict[str, Any]:
    """Fast compact swarm summary for conversation detail (no board/transcript scan)."""
    active_swarm_rec = _is_active_swarm_cli_run(cid)
    sdir, _ = _locate_swarm_dir(cid)
    if sdir is None:
        if active_swarm_rec is not None:
            return {
                "has_swarm": True,
                "is_live": True,
                "active_count": 1,
                "working_count": 1,
                "title": _sanitize_swarm_snippet(str(active_swarm_rec.get("prompt") or "Swarm"), 64),
            }
        return {
            "has_swarm": False,
            "is_live": False,
            "active_count": 0,
            "working_count": 0,
            "title": "",
        }

    m_doc = _read_json_file_safe(sdir / "members.json")
    raw_members = m_doc.get("members") if isinstance(m_doc.get("members"), dict) else {}
    title = str(m_doc.get("title") or "").strip()
    if not title:
        p_doc = _read_json_file_safe(sdir / "plan.json")
        g_obj = p_doc.get("goal") if isinstance(p_doc.get("goal"), dict) else {}
        title = str(g_obj.get("title") or "").strip()

    active_count = 0
    worker_working = 0
    for nm, m_raw in raw_members.items():
        if not isinstance(m_raw, dict):
            continue
        st_str, killed = _classify_swarm_member_state(m_raw)
        if not killed:
            active_count += 1
            role = str(m_raw.get("role") or ("coordinator" if nm == "coordinator" else "worker")).strip().lower()
            if st_str == "working" and role != "coordinator" and str(nm).strip().lower() != "monitor":
                worker_working += 1

    is_live = (worker_working > 0) or (active_swarm_rec is not None)
    working_count = max(worker_working, 1 if active_swarm_rec is not None else 0)
    return {
        "has_swarm": True,
        "is_live": is_live,
        "active_count": active_count,
        "working_count": working_count,
        "title": _sanitize_swarm_snippet(title, 80),
    }


def load_conversation_swarm_status(cid: str, *, include_details: bool = True) -> dict[str, Any]:
    """Read-only full Swarm status payload (members, plan/threads, board tail, live worker actions)."""
    active_swarm_rec = _is_active_swarm_cli_run(cid)
    sdir, brain_root = _locate_swarm_dir(cid)

    if sdir is None:
        if active_swarm_rec is not None:
            title = _sanitize_swarm_snippet(str(active_swarm_rec.get("prompt") or "Swarm"), 64)
            mod = str(active_swarm_rec.get("model") or "").strip()
            return {
                "has_swarm": True,
                "is_live": True,
                "title": title,
                "goal": {"title": title, "line": ""},
                "active_count": 1,
                "working_count": 1,
                "total_members": 1,
                "killed_count": 0,
                "board_count": 0,
                "tasks_done": 0,
                "tasks_total": 1,
                "threads": [],
                "members": [{
                    "name": "coordinator",
                    "role": "coordinator",
                    "model": mod,
                    "state": "working",
                    "killed": False,
                    "last_post_seq": 0,
                    "last_post_preview": "",
                    "last_post_time": "",
                    "current_action": "正在启动蜂群协同...",
                    "task": "",
                    "brief": "",
                    "thread_title": "",
                    "workspace_mode": "",
                    "color_idx": 0,
                }],
                "archived_members": [],
                "board": [],
            }
        return {
            "has_swarm": False,
            "is_live": False,
            "active_count": 0,
            "working_count": 0,
            "threads": [],
            "members": [],
            "archived_members": [],
            "board": [],
        }

    m_doc = _read_json_file_safe(sdir / "members.json")
    p_doc = _read_json_file_safe(sdir / "plan.json")
    raw_members = m_doc.get("members") if isinstance(m_doc.get("members"), dict) else {}
    plan_goal_raw = p_doc.get("goal") if isinstance(p_doc.get("goal"), dict) else {}
    plan_tasks_raw = p_doc.get("tasks") if isinstance(p_doc.get("tasks"), dict) else {}
    plan_threads_raw = p_doc.get("threads") if isinstance(p_doc.get("threads"), list) else []

    plan_tasks: dict[str, str] = {
        str(k).strip(): _sanitize_swarm_snippet(str(v or ""), 400)
        for k, v in plan_tasks_raw.items()
        if str(k).strip()
    }
    member_thread_title: dict[str, str] = {}
    for t_raw in plan_threads_raw:
        if not isinstance(t_raw, dict):
            continue
        t_lbl = _sanitize_swarm_snippet(str(t_raw.get("title") or t_raw.get("id") or ""), 200)
        if not t_lbl:
            continue
        for tn in (t_raw.get("tasks") or []):
            tn_s = str(tn).strip()
            if tn_s and tn_s not in member_thread_title:
                member_thread_title[tn_s] = t_lbl
    title = _sanitize_swarm_snippet(str(plan_goal_raw.get("title") or m_doc.get("title") or ""), 200)
    goal = {
        "title": title,
        "line": _sanitize_swarm_snippet(str(plan_goal_raw.get("line") or ""), 500),
    }

    # Parse board.jsonl (mtime+size cached: total count, latest post per agent, briefs, and last 60 entries)
    board_count = 0
    board_tail_list: list[dict[str, Any]] = []
    agent_last_post: dict[str, dict[str, Any]] = {}
    agent_briefs: dict[str, str] = {}
    if include_details:
        board_count, board_tail_list, agent_last_post, agent_briefs = _parse_swarm_board_cached(sdir / "board.jsonl")

    # Deterministic bee palette indices: coordinator=0, active workers=1..5 sequentially, archived=hashed 1..5
    active_non_coord_names = sorted(
        nm for nm, m_raw in raw_members.items()
        if isinstance(m_raw, dict)
        and not _classify_swarm_member_state(m_raw)[1]
        and str(m_raw.get("role") or ("coordinator" if nm == "coordinator" else "worker")).lower() != "coordinator"
    )
    color_map: dict[str, int] = {"coordinator": 0}
    for idx, nm in enumerate(active_non_coord_names):
        color_map[nm] = 1 + (idx % 5)

    def _get_color_idx(nm: str, role: str) -> int:
        if role == "coordinator" or nm == "coordinator":
            return 0
        if nm in color_map:
            return color_map[nm]
        c_idx = 1 + (sum((i + 1) * ord(ch) for i, ch in enumerate(nm)) % 5)
        color_map[nm] = c_idx
        return c_idx

    all_member_map: dict[str, dict[str, Any]] = {}
    active_members: list[dict[str, Any]] = []
    archived_members: list[dict[str, Any]] = []
    worker_working = 0

    for nm, m_raw in raw_members.items():
        if not isinstance(m_raw, dict):
            continue
        name = str(nm).strip()
        if not name:
            continue
        role = str(m_raw.get("role") or ("coordinator" if name == "coordinator" else "worker")).strip().lower()
        state, killed = _classify_swarm_member_state(m_raw)
        model_id = str(m_raw.get("applied_model") or m_raw.get("model") or m_raw.get("desired_model") or "").strip()
        lp = agent_last_post.get(name) or {}
        cur_action = ""
        if include_details and not killed:
            cur_action = _read_member_current_action(str(m_raw.get("conversation_id") or ""), brain_root)
        item = {
            "name": name,
            "role": role,
            "model": model_id,
            "state": state,
            "killed": killed,
            "last_post_seq": int(lp.get("seq") or 0),
            "last_post_preview": str(lp.get("preview") or ""),
            "last_post_time": str(lp.get("time") or ""),
            "current_action": cur_action,
            "task": plan_tasks.get(name, ""),
            "brief": agent_briefs.get(name, ""),
            "thread_title": member_thread_title.get(name, ""),
            "workspace_mode": str(m_raw.get("workspace_mode") or "").strip()[:32],
            "color_idx": _get_color_idx(name, role),
        }
        all_member_map[name] = item
        if killed:
            archived_members.append(item)
        else:
            active_members.append(item)
            if state == "working" and role != "coordinator" and name.lower() != "monitor":
                worker_working += 1

    # Order active members: coordinator first, then working workers, then waiting/stopped workers, monitor last
    def _active_sort_key(it: dict[str, Any]) -> tuple[int, int, str]:
        if it["role"] == "coordinator" or it["name"] == "coordinator":
            return (0, 0, it["name"])
        if it["name"].lower() == "monitor":
            return (3, 0, it["name"])
        st_rank = 0 if it["state"] == "working" else (1 if it["state"] == "waiting" else 2)
        return (1, st_rank, it["name"])

    active_members.sort(key=_active_sort_key)
    archived_members.sort(key=lambda it: (-int(it["last_post_seq"]), it["name"]))

    def _is_member_done(name: str) -> bool:
        m_it = all_member_map.get(name)
        if m_it is None:
            return False
        if m_it["killed"]:
            return True
        lp = agent_last_post.get(name) or {}
        return m_it["state"] in ("waiting", "stopped") and bool(lp.get("has_done"))

    # Build threads list from plan.json
    threads_out: list[dict[str, Any]] = []
    for t_raw in plan_threads_raw:
        if not isinstance(t_raw, dict):
            continue
        tid = str(t_raw.get("id") or "").strip()[:48]
        t_title = _sanitize_swarm_snippet(str(t_raw.get("title") or tid), 200)
        t_goal = _sanitize_swarm_snippet(str(t_raw.get("goal") or ""), 500)
        t_task_names = [str(x).strip() for x in (t_raw.get("tasks") or []) if str(x).strip()]
        t_members: list[dict[str, Any]] = []
        done_cnt = 0
        any_working = False
        now_action = ""
        fallback_action = ""
        for m_name in t_task_names:
            m_it = all_member_map.get(m_name)
            m_state = str(m_it["state"]) if m_it else "waiting"
            m_cidx = int(m_it["color_idx"]) if m_it else _get_color_idx(m_name, "worker")
            m_task = (m_it.get("task") if m_it else "") or plan_tasks.get(m_name, "")
            t_members.append({
                "name": m_name,
                "state": m_state,
                "task": m_task,
                "color_idx": m_cidx,
            })
            if _is_member_done(m_name):
                done_cnt += 1
            if m_state == "working":
                any_working = True
                if not now_action and m_it and m_it.get("current_action"):
                    now_action = str(m_it["current_action"])
            if not fallback_action and m_it:
                fallback_action = str(m_it.get("current_action") or m_it.get("last_post_preview") or "")
        total_cnt = len(t_task_names)
        if total_cnt > 0 and done_cnt >= total_cnt:
            t_status = "done"
        elif any_working:
            t_status = "moving"
        else:
            t_status = "waiting"
        threads_out.append({
            "id": tid or f"thread-{len(threads_out) + 1}",
            "title": t_title,
            "goal": t_goal,
            "status": t_status,
            "done_count": done_cnt,
            "total_count": total_cnt,
            "now_action": now_action or fallback_action,
            "members": t_members,
        })

    all_task_names = {
        nm for nm, m_it in all_member_map.items()
        if m_it["role"] != "coordinator" and nm.lower() != "monitor"
    } | set(plan_tasks.keys())
    tasks_total = len(all_task_names)
    tasks_done = sum(1 for nm in all_task_names if _is_member_done(nm))

    is_live = (worker_working > 0) or (active_swarm_rec is not None)
    working_count = max(worker_working, 1 if active_swarm_rec is not None else 0)

    return {
        "has_swarm": True,
        "is_live": is_live,
        "title": title,
        "goal": goal,
        "active_count": len(active_members),
        "working_count": working_count,
        "total_members": len(all_member_map),
        "killed_count": len(archived_members),
        "board_count": board_count,
        "tasks_done": tasks_done,
        "tasks_total": tasks_total,
        "threads": threads_out,
        "members": active_members,
        "archived_members": archived_members,
        "board": list(board_tail_list),
    }


def _stat_pair_fast(p: pathlib.Path) -> tuple[int, int]:
    try:
        st = p.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, 0)


def _compute_swarm_stat_sig(cid: str) -> tuple[Any, ...] | None:
    """Fast stat-only signature covering all files that affect load_conversation_swarm_status(cid)."""
    active_swarm_rec = _is_active_swarm_cli_run(cid)
    act_sig = (
        (True, str(active_swarm_rec.get("model") or ""), str(active_swarm_rec.get("prompt") or ""))
        if active_swarm_rec is not None
        else (False, "", "")
    )
    sdir, brain_root = _locate_swarm_dir(cid)
    if sdir is None:
        return ("none", act_sig)
    m_sig = _stat_pair_fast(sdir / "members.json")
    p_sig = _stat_pair_fast(sdir / "plan.json")
    b_sig = _stat_pair_fast(sdir / "board.jsonl")
    m_doc = _read_json_file_safe(sdir / "members.json")
    raw_members = m_doc.get("members") if isinstance(m_doc.get("members"), dict) else {}
    alt_root = CLI_BRAIN if brain_root == DESKTOP_BRAIN else DESKTOP_BRAIN
    tf_sigs: list[tuple[str, int, int]] = []
    for nm in sorted(raw_members.keys()):
        m_raw = raw_members.get(nm)
        if not isinstance(m_raw, dict):
            continue
        _, killed = _classify_swarm_member_state(m_raw)
        if killed:
            continue
        mcid = str(m_raw.get("conversation_id") or "").strip()
        if not _is_valid_cid(mcid):
            continue
        st_pair = _stat_pair_fast(brain_root / mcid / ".system_generated" / "logs" / "transcript.jsonl")
        if st_pair == (0, 0):
            st_pair = _stat_pair_fast(alt_root / mcid / ".system_generated" / "logs" / "transcript.jsonl")
        tf_sigs.append((nm, st_pair[0], st_pair[1]))
    return (sdir.as_posix(), act_sig, m_sig, p_sig, b_sig, tuple(tf_sigs))


def _build_cached_swarm_http_response(
    cid: str,
    if_none_match: str,
    accept_encoding: str,
    *,
    include_board: bool = True,
    board_limit: int = 60,
    board_since: int = 0,
) -> tuple[int, bytes | None, dict[str, str]]:
    """Stat-signature cached Swarm HTTP payload builder (answers unchanged 304 polls in <0.3ms with zero JSON dumps)."""
    sig = _compute_swarm_stat_sig(cid)
    cache_key = (cid, bool(include_board), int(board_limit), int(board_since))
    accept_gz = "gzip" in str(accept_encoding or "").lower()

    cached_hit: tuple[str, bytes, bytes | None] | None = None
    if sig is not None:
        with _SWARM_STATUS_CACHE_LOCK:
            entry = _SWARM_STATUS_CACHE.get(cache_key)
            if entry is not None and entry[0] == sig:
                _SWARM_STATUS_CACHE.move_to_end(cache_key)
                cached_hit = (entry[1], entry[2], entry[3])

    if cached_hit is not None:
        rev, body_bytes, gz_bytes = cached_hit
        out_headers: dict[str, str] = {
            "ETag": f'W/"{rev}"',
            "X-Revision": rev,
            "Cache-Control": "no-store",
            "Vary": "Accept-Encoding",
        }
        if _etag_matches(if_none_match, rev):
            return 304, None, out_headers
        if accept_gz and len(body_bytes) >= 1024:
            if gz_bytes is None:
                gz_bytes = gzip.compress(body_bytes, compresslevel=5)
                with _SWARM_STATUS_CACHE_LOCK:
                    cur = _SWARM_STATUS_CACHE.get(cache_key)
                    if cur is not None and cur[0] == sig:
                        _SWARM_STATUS_CACHE[cache_key] = (sig, rev, body_bytes, gz_bytes)
            out_headers["Content-Encoding"] = "gzip"
            return 200, gz_bytes, out_headers
        return 200, body_bytes, out_headers

    swarm = load_conversation_swarm_status(cid, include_details=True)
    if not include_board:
        swarm["board"] = []
    else:
        board_list = swarm.get("board") or []
        if board_since > 0:
            board_list = [b for b in board_list if isinstance(b, dict) and int(b.get("seq") or 0) > board_since]
        if board_limit < len(board_list):
            board_list = board_list[-board_limit:] if board_limit > 0 else []
        swarm["board"] = board_list

    payload = {"ok": True, "conversation_id": cid, "swarm": swarm}
    raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    rev = hashlib.blake2b(raw_bytes, digest_size=8).hexdigest()
    body_bytes = raw_bytes[:-1] + f',"revision":"{rev}"}}'.encode("ascii")
    out_headers = {
        "ETag": f'W/"{rev}"',
        "X-Revision": rev,
        "Cache-Control": "no-store",
        "Vary": "Accept-Encoding",
    }

    gz_bytes: bytes | None = None
    is_304 = _etag_matches(if_none_match, rev)
    if not is_304 and accept_gz and len(body_bytes) >= 1024:
        gz_bytes = gzip.compress(body_bytes, compresslevel=5)

    if sig is not None:
        with _SWARM_STATUS_CACHE_LOCK:
            _SWARM_STATUS_CACHE[cache_key] = (sig, rev, body_bytes, gz_bytes)
            _SWARM_STATUS_CACHE.move_to_end(cache_key)
            while len(_SWARM_STATUS_CACHE) > _SWARM_STATUS_CACHE_MAX:
                _SWARM_STATUS_CACHE.popitem(last=False)

    if is_304:
        return 304, None, out_headers
    if gz_bytes is not None:
        out_headers["Content-Encoding"] = "gzip"
        return 200, gz_bytes, out_headers
    return 200, body_bytes, out_headers


def _parse_transcript_usage_file_with_meta(
    tf: pathlib.Path,
) -> tuple[list[tuple[float, str, int, int, int]], int, dict[str, Any]]:
    """Read-only mtime-cached extraction of (ts, model, in, cache, out), turns, and lightweight origin/subagent meta."""
    empty_meta: dict[str, Any] = {"parent_sid": "", "is_subagent": False, "first_user": "", "is_noise": False}
    try:
        st = tf.stat()
    except OSError:
        return ([], 0, empty_meta)
    if st.st_size <= 0:
        return ([], 0, empty_meta)
    key = tf.as_posix()
    with _USAGE_CACHE_LOCK:
        cached = _USAGE_FILE_CACHE.get(key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            _USAGE_FILE_CACHE.move_to_end(key)
            return (cached[2], cached[3], cached[4])

    records: list[tuple[float, str, int, int, int]] = []
    turns = 0
    parent_sid = ""
    first_user = ""
    is_noise = False
    self_cid = tf.parent.parent.parent.name if tf.parent and tf.parent.parent and tf.parent.parent.parent else ""
    try:
        with tf.open("r", encoding="utf-8", errors="ignore") as fh:
            for ln in fh:
                if '"PLANNER_RESPONSE"' in ln:
                    try:
                        obj = json.loads(ln)
                    except Exception:
                        continue
                    if obj.get("type") != "PLANNER_RESPONSE":
                        continue
                    in_t = int(obj.get("input_tokens") or 0)
                    ca_t = int(obj.get("cache_read_tokens") or 0)
                    out_t = int(obj.get("output_tokens") or 0)
                    if in_t <= 0 and ca_t <= 0 and out_t <= 0:
                        continue
                    ts = _parse_iso_ts(str(obj.get("created_at") or ""))
                    if ts <= 0.0:
                        ts = float(st.st_mtime)
                    mod = str(obj.get("model") or "unknown").strip()
                    records.append((ts, mod, max(0, in_t), max(0, ca_t), max(0, out_t)))
                elif '"USER_INPUT"' in ln and '"USER_EXPLICIT"' in ln:
                    turns += 1
                    if not first_user and not is_noise:
                        try:
                            uobj = json.loads(ln)
                            u_raw = str(uobj.get("content") or "")
                            if any(mk in u_raw for mk in _USAGE_NOISE_MARKERS):
                                is_noise = True
                            else:
                                u_cln = _clean_user_text(u_raw, strip_att_note=True)
                                u_cln = re.sub(r"^/swarm\s+", "", u_cln.strip(), flags=re.I).strip()
                                for ul in u_cln.splitlines():
                                    ul = re.sub(r"^[#*\->\s`]+", "", ul.strip()).strip()
                                    if ul and not ul.startswith(("【", "<")):
                                        first_user = ul[:48]
                                        break
                        except Exception:
                            pass
                elif turns == 0 and not parent_sid and '"SYSTEM_MESSAGE"' in ln and "sender=" in ln:
                    ms = _USAGE_SUBAGENT_SENDER_RE.search(ln)
                    if ms and ms.group(1).lower() != self_cid.lower():
                        parent_sid = ms.group(1)
    except OSError:
        return ([], 0, empty_meta)

    meta: dict[str, Any] = {
        "parent_sid": parent_sid,
        "is_subagent": bool(turns == 0 and parent_sid),
        "first_user": first_user,
        "is_noise": is_noise,
    }
    with _USAGE_CACHE_LOCK:
        _USAGE_FILE_CACHE[key] = (st.st_mtime_ns, st.st_size, records, turns, meta)
        _USAGE_FILE_CACHE.move_to_end(key)
        while len(_USAGE_FILE_CACHE) > _USAGE_CACHE_MAX:
            _USAGE_FILE_CACHE.popitem(last=False)
    return (records, turns, meta)


def _parse_transcript_usage_file(tf: pathlib.Path) -> tuple[list[tuple[float, str, int, int, int]], int]:
    """Read-only mtime-cached extraction of (ts, model, input_tok, cache_tok, output_tok) + explicit user turns."""
    recs, turns, _ = _parse_transcript_usage_file_with_meta(tf)
    return (recs, turns)


def _aggregate_usage_bucket(
    records: list[tuple[float, str, int, int, int]],
    turns: int = 0,
    *,
    window_sec: float | None = None,
    daily_days: int = 0,
    include_deepseek: bool = False,
) -> dict[str, Any]:
    total_in = 0
    total_cache = 0
    total_out = 0
    total_cost_usd = 0.0
    total_cost_cny = 0.0
    total_quota_5h = 0.0
    total_quota_wk = 0.0
    steps = 0
    oldest_ts = 0.0
    pools_acc: dict[str, dict[str, Any]] = {}
    models_acc: dict[str, dict[str, Any]] = {}
    daily_acc: dict[str, dict[str, Any]] = {}
    rates_info = _get_stv_quota_rates()

    for ts, mod, in_t, ca_t, out_t in records:
        if not _is_antigravity_usage_model(mod):
            if not (include_deepseek and _is_deepseek_model(mod)):
                continue
        steps += 1
        total_in += in_t
        total_cache += ca_t
        total_out += out_t
        tot = in_t + ca_t + out_t
        step_usd, step_q5, step_qw, step_cny = _calc_aligned_step_metrics(mod, in_t, ca_t, out_t, ts=ts)
        total_cost_usd += step_usd
        total_cost_cny += step_cny
        total_quota_5h += step_q5
        total_quota_wk += step_qw
        if ts > 0.0 and (oldest_ts == 0.0 or ts < oldest_ts):
            oldest_ts = ts

        pid, plabel = _classify_usage_pool(mod)
        pa = pools_acc.get(pid)
        if pa is None:
            pa = {
                "id": pid, "label": plabel, "steps": 0,
                "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0,
                "cost_usd": 0.0, "cost_cny": 0.0, "quota_used_est_pct": 0.0, "quota_week_pct": 0.0,
            }
            pools_acc[pid] = pa
        pa["steps"] += 1
        pa["input_tokens"] += in_t
        pa["cache_read_tokens"] += ca_t
        pa["output_tokens"] += out_t
        pa["total_tokens"] += tot
        pa["cost_usd"] += step_usd
        pa["cost_cny"] += step_cny
        pa["quota_used_est_pct"] += step_q5
        pa["quota_week_pct"] += step_qw

        ma = models_acc.get(mod)
        if ma is None:
            ma = {
                "model": mod, "steps": 0,
                "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "total_tokens": 0,
                "cost_usd": 0.0, "cost_cny": 0.0, "quota_used_est_pct": 0.0, "quota_week_pct": 0.0,
            }
            models_acc[mod] = ma
        ma["steps"] += 1
        ma["input_tokens"] += in_t
        ma["cache_read_tokens"] += ca_t
        ma["output_tokens"] += out_t
        ma["total_tokens"] += tot
        ma["cost_usd"] += step_usd
        ma["cost_cny"] += step_cny
        ma["quota_used_est_pct"] += step_q5
        ma["quota_week_pct"] += step_qw

        if daily_days > 0 and ts > 0.0:
            day_key = datetime.fromtimestamp(ts).strftime("%m-%d")
            da = daily_acc.get(day_key)
            if da is None:
                da = {"date": day_key, "steps": 0, "total_tokens": 0, "input_tokens": 0, "output_tokens": 0, "cost_cny": 0.0}
                daily_acc[day_key] = da
            da["steps"] += 1
            da["total_tokens"] += tot
            da["input_tokens"] += in_t
            da["output_tokens"] += out_t
            da["cost_cny"] += step_cny

    total_all = total_in + total_cache + total_out
    prompt_total = total_in + total_cache
    cache_hit_pct = round((total_cache * 100.0 / prompt_total), 1) if prompt_total > 0 else 0.0

    pools_list = sorted(pools_acc.values(), key=lambda x: x["total_tokens"], reverse=True)
    for p_item in pools_list:
        p_in_ca = p_item["input_tokens"] + p_item["cache_read_tokens"]
        p_item["cache_hit_pct"] = round((p_item["cache_read_tokens"] * 100.0 / p_in_ca), 1) if p_in_ca > 0 else 0.0
        p_item["share_pct"] = round((p_item["total_tokens"] * 100.0 / total_all), 1) if total_all > 0 else 0.0
        p_item["cost_usd"] = round(p_item["cost_usd"], 4)
        p_item["cost_cny"] = round(p_item["cost_cny"], 2)
        p_item["quota_used_est_pct"] = round(p_item["quota_used_est_pct"], 2)
        p_item["quota_5h_pct"] = p_item["quota_used_est_pct"]
        p_item["quota_week_pct"] = round(p_item["quota_week_pct"], 2)

    models_list = sorted(models_acc.values(), key=lambda x: x["total_tokens"], reverse=True)[:12]
    for m_item in models_list:
        m_item["cost_usd"] = round(m_item["cost_usd"], 4)
        m_item["cost_cny"] = round(m_item["cost_cny"], 2)
        m_item["quota_used_est_pct"] = round(m_item["quota_used_est_pct"], 2)
        m_item["quota_5h_pct"] = m_item["quota_used_est_pct"]
        m_item["quota_week_pct"] = round(m_item["quota_week_pct"], 2)

    out_dict: dict[str, Any] = {
        "steps": steps,
        "turns": turns,
        "input_tokens": total_in,
        "cache_read_tokens": total_cache,
        "output_tokens": total_out,
        "total_tokens": total_all,
        "cache_hit_pct": cache_hit_pct,
        "cost_usd": round(total_cost_usd, 4),
        "cost_cny": round(total_cost_cny, 2),
        "quota_used_est_pct": round(total_quota_5h, 2),
        "quota_5h_pct": round(total_quota_5h, 2),
        "quota_week_pct": round(total_quota_wk, 2),
        "quota_tier": str(rates_info.get("tier_short") or "Ultra"),
        "pools": pools_list,
        "models": models_list,
    }
    if window_sec is not None and oldest_ts > 0.0:
        relief_ts = oldest_ts + window_sec
        out_dict["oldest_ts"] = oldest_ts
        out_dict["relief_at"] = datetime.fromtimestamp(relief_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if daily_days > 0:
        now_dt = datetime.now()
        daily_series: list[dict[str, Any]] = []
        for off in range(daily_days - 1, -1, -1):
            d_key = datetime.fromtimestamp(now_dt.timestamp() - off * 86400.0).strftime("%m-%d")
            item = daily_acc.get(d_key, {"date": d_key, "steps": 0, "total_tokens": 0, "input_tokens": 0, "output_tokens": 0, "cost_cny": 0.0})
            item = dict(item)
            item["cost_cny"] = round(float(item.get("cost_cny") or 0.0), 2)
            daily_series.append(item)
        out_dict["daily"] = daily_series
    return out_dict


_LAST_QUOTA_CACHE_FILE = CONFIG_FILE.parent / ".agy_last_quota.json"


def _save_last_agy_quota_snapshot(payload: dict[str, Any]) -> None:
    """Persist sanitized last-known Antigravity quota pools (no emails/secrets) for offline fallback."""
    try:
        pools = payload.get("pools")
        if not isinstance(pools, list) or not pools:
            return
        snap = {
            "plan": str(payload.get("plan") or "")[:48],
            "pools": pools,
            "saved_at": time.time(),
        }
        tmp = _LAST_QUOTA_CACHE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _LAST_QUOTA_CACHE_FILE)
    except Exception:
        pass


def _load_last_agy_quota_snapshot(max_age_sec: float = 7.0 * 86400.0) -> dict[str, Any] | None:
    try:
        if not _LAST_QUOTA_CACHE_FILE.is_file():
            return None
        raw = json.loads(_LAST_QUOTA_CACHE_FILE.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(raw, dict):
            return None
        saved_at = float(raw.get("saved_at") or 0.0)
        pools = raw.get("pools")
        if not isinstance(pools, list) or not pools:
            return None
        if saved_at > 0 and (time.time() - saved_at) > max_age_sec:
            return None
        return {
            "source": "Antigravity 离线缓存额度",
            "plan": str(raw.get("plan") or "")[:48],
            "live": False,
            "stale": True,
            "cached_at": saved_at,
            "offline_reason": "desktop_hub_offline",
            "pools": pools,
        }
    except Exception:
        return None


def _fetch_optional_external_quota() -> dict[str, Any] | None:
    """Fetch Antigravity-ONLY live remaining quota from either user-configured AGY_QUOTA_API_URL
    or optional local bridge (127.0.0.1:8788/api/status). Never exposes personal emails or third-party APIs."""
    cfg = load_or_create_config()
    raw_url = str(os.environ.get("AGY_QUOTA_API_URL") or cfg.get("quota_api_url") or "").strip()
    if raw_url:
        try:
            pu = urllib.parse.urlparse(raw_url)
            host_lc = (pu.hostname or "").lower()
            is_local = pu.scheme == "http" and host_lc in ("127.0.0.1", "localhost", "::1")
            is_https = pu.scheme == "https" and bool(host_lc)
            if is_local or is_https:
                req = urllib.request.Request(raw_url, headers={"Accept": "application/json"}, method="GET")
                opener = _DIRECT_OPENER if is_local else urllib.request.build_opener()
                with opener.open(req, timeout=3.0) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read(262144).decode("utf-8", errors="replace"))
                        if isinstance(data, dict) and isinstance(data.get("pools"), list):
                            clean_pools: list[dict[str, Any]] = []
                            for p in data["pools"][:16]:
                                if not isinstance(p, dict):
                                    continue
                                clean_pools.append({
                                    "name": str(p.get("name") or p.get("label") or "")[:56],
                                    "remaining_pct": float(p["remaining_pct"]) if p.get("remaining_pct") is not None else None,
                                    "h5_pct": float(p["h5_pct"]) if p.get("h5_pct") is not None else None,
                                    "weekly_pct": float(p["weekly_pct"]) if p.get("weekly_pct") is not None else None,
                                    "reset_at": str(p.get("reset_at") or p.get("reset_time") or "")[:48],
                                    "h5_reset_at": str(p.get("h5_reset_at") or p.get("h5_reset_time") or "")[:48],
                                    "weekly_reset_at": str(p.get("weekly_reset_at") or p.get("weekly_reset_time") or "")[:48],
                                    "note": str(p.get("note") or "")[:80],
                                })
                            return {"source": str(data.get("source") or "custom")[:48], "plan": str(data.get("plan") or "")[:48], "pools": clean_pools}
        except Exception:
            pass

    agy_pool_specs = [
        ("gemini", "Gemini 额度"),
        ("opus", "Claude / GPT 额度"),
        ("argon", "Gemini Argon 额度"),
    ]

    # Discover Antigravity Desktop Hub (strictly excluding Antigravity IDE) as authoritative account/quota anchor
    hub = discover_desktop_hub_status(timeout=1.5, force=False)
    hub_email = str(hub.get("email") or "").strip().lower() if isinstance(hub, dict) and hub.get("ok") else ""
    hub_pools = hub.get("quota_pools") if isinstance(hub, dict) and isinstance(hub.get("quota_pools"), dict) else {}

    # Optional local companion bridge on 127.0.0.1:8788 provides rich 5h+weekly dual-window bars;
    # accept it only when its active account matches Desktop Hub (or when Desktop Hub is offline).
    bridge = _fetch_local_bridge_status(force=False, timeout_sec=3.5, allow_stale=True)
    if isinstance(bridge, dict):
        quotas = bridge.get("quotas")
        raw_pools = quotas.get("pools") if isinstance(quotas, dict) else None
        acct = quotas.get("account") if isinstance(quotas, dict) and isinstance(quotas.get("account"), dict) else {}
        bridge_email = str(acct.get("email") or "").strip().lower()
        account_matches_desktop = (not hub_email) or (not bridge_email) or (bridge_email == hub_email)
        if isinstance(raw_pools, dict) and account_matches_desktop:
            plan = str(acct.get("plan") or (hub.get("tier_name") if isinstance(hub, dict) else "") or "").strip()[:48]
            out_pools: list[dict[str, Any]] = []
            for key, default_label in agy_pool_specs:
                p = raw_pools.get(key)
                if not isinstance(p, dict):
                    continue
                rem = p.get("remaining_pct")
                h5 = p.get("h5_pct")
                wk = p.get("weekly_pct")
                if rem is None and h5 is None and wk is None:
                    continue
                out_pools.append({
                    "id": key,
                    "name": default_label[:64],
                    "remaining_pct": round(float(rem), 1) if rem is not None else None,
                    "h5_pct": round(float(h5), 1) if h5 is not None else None,
                    "weekly_pct": round(float(wk), 1) if wk is not None else None,
                    "reset_at": str(p.get("reset_time") or p.get("reset_at") or "")[:48],
                    "h5_reset_at": str(p.get("h5_reset_time") or p.get("h5_reset_at") or "")[:48],
                    "weekly_reset_at": str(p.get("weekly_reset_time") or p.get("weekly_reset_at") or "")[:48],
                    "note": str(p.get("remaining_text") or "")[:80],
                })
            if out_pools:
                res_obj = {
                    "source": "Antigravity 实时额度",
                    "plan": plan,
                    "live": bool(quotas.get("ls_quota_live", True)),
                    "pools": out_pools,
                }
                _save_last_agy_quota_snapshot(res_obj)
                return res_obj

    # Direct Antigravity Desktop Hub fallback (works even if :8788 is offline or mismatched)
    if isinstance(hub, dict) and hub.get("ok") and hub_pools:
        direct_pools: list[dict[str, Any]] = []
        for key, default_label in agy_pool_specs:
            hp = hub_pools.get(key)
            if not isinstance(hp, dict) or hp.get("remaining_pct") is None:
                continue
            direct_pools.append({
                "id": key,
                "name": default_label[:64],
                "remaining_pct": round(float(hp["remaining_pct"]), 1),
                "h5_pct": None,
                "weekly_pct": None,
                "reset_at": str(hp.get("reset_time") or "")[:48],
                "h5_reset_at": "",
                "weekly_reset_at": "",
                "note": "",
            })
        if direct_pools:
            res_obj = {
                "source": "Antigravity Desktop 实时额度",
                "plan": str(hub.get("tier_name") or hub.get("plan_name") or "").strip()[:48],
                "live": True,
                "pools": direct_pools,
            }
            _save_last_agy_quota_snapshot(res_obj)
            return res_obj

    # Desktop Hub is currently offline: return last-known cached snapshot if available,
    # otherwise an explicit offline status marker so the UI explains why live Antigravity pools paused.
    cached_snap = _load_last_agy_quota_snapshot()
    if cached_snap:
        return cached_snap
    return {
        "source": "Antigravity 实时额度",
        "plan": "",
        "live": False,
        "stale": False,
        "offline_reason": "desktop_hub_offline",
        "pools": [],
    }


def _load_stv_window_session_quotas(cutoffs: dict[str, float]) -> dict[str, dict[str, dict[str, Any]]]:
    """Read-only per-window pool-separated `(gem_p5, gem_pw, tp_p5, tp_pw, turns)` lookup from AI Usage `quota.db`."""
    out: dict[str, dict[str, dict[str, Any]]] = {wk: {} for wk in cutoffs}
    if not _STV_QUOTA_DB_PATH.is_file():
        return out
    try:
        con = sqlite3.connect(f"file:{_STV_QUOTA_DB_PATH.as_posix()}?mode=ro", uri=True, timeout=1.5)
        cols = {r[1] for r in con.execute("pragma table_info(turns)").fetchall()}
        has_xgrp = "xgrp_p5" in cols and "xgrp_pw" in cols
        x_sql = "xgrp_p5, xgrp_pw" if has_xgrp else "0.0, 0.0"
        rows = con.execute(
            f"select sid, g5, gw, p5, pw, {x_sql}, coalesce(last_ts, first_ts, 0) from turns where client='antigravity'"
        ).fetchall()
        con.close()
        for sid, g5, gw, p5, pw, xp5, xpw, ts_val in rows:
            s_id = str(sid or "").strip()
            if not s_id:
                continue
            ts_f = float(ts_val or 0.0)
            is_3p = float(gw or 0.0) > 0.0 and float(g5 or 0.0) <= 0.0
            p5_f = float(p5 or 0.0)
            pw_f = float(pw or 0.0)
            xp5_f = float(xp5 or 0.0)
            xpw_f = float(xpw or 0.0)
            add_g5 = 0.0 if is_3p else p5_f
            add_gw = 0.0 if is_3p else pw_f
            add_tp5 = p5_f if is_3p else xp5_f
            add_tpw = pw_f if is_3p else xpw_f
            if is_3p and xp5_f > 0.0:
                add_g5 += xp5_f
                add_gw += xpw_f
            for wk, c_ts in cutoffs.items():
                if c_ts <= 0.0 or ts_f >= c_ts:
                    prev = out[wk].get(s_id)
                    if prev is None:
                        out[wk][s_id] = {
                            "gem_p5": add_g5,
                            "gem_pw": add_gw,
                            "tp_p5": add_tp5,
                            "tp_pw": add_tpw,
                            "turns": 1,
                        }
                    else:
                        prev["gem_p5"] += add_g5
                        prev["gem_pw"] += add_gw
                        prev["tp_p5"] += add_tp5
                        prev["tp_pw"] += add_tpw
                        prev["turns"] += 1
    except Exception:
        pass
    return out


def _compute_global_usage_buckets(now: float) -> dict[str, Any]:
    local_now = datetime.now()
    today_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    cut_7d = now - 7.0 * 86400.0
    cut_3d = now - 3.0 * 86400.0
    cut_24h = now - 86400.0
    cut_5h = now - 5.0 * 3600.0

    cfg = load_or_create_config()
    aliases_raw = cfg.get("desktop_to_cli_alias") or {}
    cli_to_desk: dict[str, str] = {}
    desk_to_cli: dict[str, str] = {}
    for dk, cv in aliases_raw.items():
        ds = str(dk or "").strip()
        cs = str(cv or "").strip()
        if ds and cs:
            desk_to_cli[ds] = cs
            cli_to_desk[cs] = ds
    mobile_own = get_mobile_own_cids()
    qq_dm = get_qq_dm_cids()
    known_cli_user = mobile_own | set(cli_to_desk.keys()) | qq_dm
    summary_titles = _load_all_summary_titles()

    # Pass 1: collect all Desktop & CLI transcripts (using fast mtime cache)
    # raw_entries[cid_key] = (cid, root_tag, recs, turns, meta)
    user_convs: dict[str, dict[str, Any]] = {}
    subagent_entries: dict[str, tuple[str, list[tuple[float, str, int, int, int]]]] = {}
    seen_paths: set[str] = set()

    for root, root_tag in ((DESKTOP_BRAIN, "desktop"), (CLI_BRAIN, "cli")):
        if not root.is_dir():
            continue
        try:
            with os.scandir(root) as it:
                for e in it:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                    tf = pathlib.Path(e.path) / ".system_generated" / "logs" / "transcript.jsonl"
                    try:
                        st = tf.stat()
                    except OSError:
                        continue
                    if st.st_size <= 0:
                        continue
                    norm_p = tf.as_posix()
                    if norm_p in seen_paths:
                        continue
                    seen_paths.add(norm_p)
                    recs, turns_cnt, meta = _parse_transcript_usage_file_with_meta(tf)
                    if not recs:
                        continue
                    cid = e.name
                    if meta.get("is_subagent") and meta.get("parent_sid"):
                        subagent_entries[cid] = (str(meta["parent_sid"]), recs)
                        continue
                    if root_tag == "cli":
                        # Exclude tiny background Hermes/QQ one-shot search/bridge calls from conversation list
                        if cid not in known_cli_user and meta.get("is_noise"):
                            continue
                        if cid not in known_cli_user and turns_cnt <= 1 and not summary_titles.get(cid):
                            # Check if tiny non-mobile one-shot CLI utility call
                            tot_rec_tok = sum(r[2] + r[3] + r[4] for r in recs)
                            if tot_rec_tok < 80_000:
                                continue
                    canon_cid = cli_to_desk.get(cid, cid) if root_tag == "cli" else cid
                    ent = user_convs.get(canon_cid)
                    if ent is None:
                        src_label = "desktop"
                        if root_tag == "cli":
                            if cid in cli_to_desk:
                                src_label = "synced"
                            elif cid in qq_dm and cid not in mobile_own:
                                src_label = "qq_dm"
                            else:
                                src_label = "mobile"
                        ent = {
                            "id": canon_cid,
                            "cli_sid": cid if (root_tag == "cli" and cid != canon_cid) else desk_to_cli.get(canon_cid, ""),
                            "source": src_label,
                            "turns": 0,
                            "recs": [],
                            "sub_recs": [],
                            "first_user": "",
                        }
                        user_convs[canon_cid] = ent
                    else:
                        if root_tag == "cli" and ent["source"] == "desktop":
                            ent["source"] = "synced"
                            ent["cli_sid"] = cid
                        elif root_tag == "desktop" and ent["source"] in ("mobile", "synced"):
                            ent["source"] = "synced"
                    ent["turns"] += turns_cnt
                    ent["recs"].extend(recs)
                    if not ent["first_user"] and meta.get("first_user"):
                        ent["first_user"] = str(meta["first_user"])
        except OSError:
            continue

    # Pass 2: resolve subagent / swarm worker transcripts up to root conversation
    def _resolve_usage_root(start_parent: str) -> str:
        cur = str(start_parent or "").strip()
        visited: set[str] = set()
        for _ in range(8):
            if not cur or cur in visited:
                return ""
            visited.add(cur)
            mapped = cli_to_desk.get(cur, cur)
            if mapped in user_convs:
                return mapped
            if cur in user_convs:
                return cur
            sub_info = subagent_entries.get(cur) or subagent_entries.get(mapped)
            if sub_info and sub_info[0]:
                cur = sub_info[0]
            else:
                return ""
        return ""

    for _sub_cid, (p_sid, s_recs) in subagent_entries.items():
        root_cid = _resolve_usage_root(p_sid)
        if root_cid and root_cid in user_convs:
            user_convs[root_cid]["sub_recs"].extend(s_recs)

    # Pass 3: aggregate windows, daily calendar, and per-window conversation breakdown
    win_cutoffs: dict[str, float] = {
        "5h": cut_5h,
        "today": today_midnight,
        "24h": cut_24h,
        "3d": cut_3d,
        "7d": cut_7d,
        "all": 0.0,
    }
    stv_win_quotas = _load_stv_window_session_quotas(win_cutoffs)
    rates_info = _get_stv_quota_rates()
    active_tier = str(rates_info.get("tier_short") or "Ultra")

    win_recs: dict[str, list[tuple[float, str, int, int, int]]] = {wk: [] for wk in win_cutoffs}
    win_conv_maps: dict[str, dict[str, dict[str, Any]]] = {wk: {} for wk in win_cutoffs}
    daily_map: dict[str, dict[str, Any]] = {}
    daily_conv_sets: dict[str, set[str]] = {}
    scanned_convs = 0

    def _resolve_conv_display_title(cid_val: str, cli_sid_val: str, fallback_u: str) -> str:
        t_val = summary_titles.get(cid_val) or (summary_titles.get(cli_sid_val) if cli_sid_val else "")
        if not t_val:
            t_val = _read_pbtxt_title(cid_val) or (cli_sid_val and _read_pbtxt_title(cli_sid_val)) or ""
        if not t_val:
            t_val = fallback_u
        return (str(t_val or "").strip() or f"对话 {cid_val[:8]}")[:64]

    for canon_cid, ent in user_convs.items():
        all_conv_recs: list[tuple[tuple[float, str, int, int, int], bool]] = (
            [(r, False) for r in ent["recs"]] + [(r, True) for r in ent["sub_recs"]]
        )
        conv_has_agy = False
        conv_title = ""
        for r, is_sub in all_conv_recs:
            ts, mod, in_t, ca_t, out_t = r
            if not _is_antigravity_usage_model(mod):
                continue
            conv_has_agy = True
            tot = in_t + ca_t + out_t
            step_usd, step_q5, step_qw, step_cny = _calc_aligned_step_metrics(mod, in_t, ca_t, out_t, ts=ts)
            if not conv_title:
                conv_title = _resolve_conv_display_title(canon_cid, ent.get("cli_sid") or "", ent.get("first_user") or "")

            for wk, c_ts in win_cutoffs.items():
                if c_ts <= 0.0 or ts >= c_ts:
                    win_recs[wk].append(r)
                    cmap = win_conv_maps[wk]
                    c_acc = cmap.get(canon_cid)
                    if c_acc is None:
                        c_acc = {
                            "id": canon_cid,
                            "title": conv_title,
                            "source": ent["source"],
                            "turns": max(1, int(ent["turns"] or 1)) if wk == "all" else 0,
                            "steps": 0,
                            "input_tokens": 0,
                            "cache_read_tokens": 0,
                            "output_tokens": 0,
                            "total_tokens": 0,
                            "subagent_tokens": 0,
                            "cost_usd": 0.0,
                            "cost_cny": 0.0,
                            "quota_5h_pct": 0.0,
                            "quota_week_pct": 0.0,
                            "models_tok": {},
                            "last_ts": 0.0,
                            "is_deepseek": False,
                        }
                        cmap[canon_cid] = c_acc
                    c_acc["steps"] += 1
                    c_acc["input_tokens"] += in_t
                    c_acc["cache_read_tokens"] += ca_t
                    c_acc["output_tokens"] += out_t
                    c_acc["total_tokens"] += tot
                    if is_sub:
                        c_acc["subagent_tokens"] += tot
                    c_acc["cost_usd"] += step_usd
                    c_acc["cost_cny"] += step_cny
                    c_acc["quota_5h_pct"] += step_q5
                    c_acc["quota_week_pct"] += step_qw
                    c_acc["models_tok"][mod] = c_acc["models_tok"].get(mod, 0) + tot
                    if ts > c_acc["last_ts"]:
                        c_acc["last_ts"] = ts

            if ts > 0.0:
                day_iso = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
                d_rec = daily_map.get(day_iso)
                if d_rec is None:
                    d_rec = {
                        "date": day_iso,
                        "steps": 0,
                        "input_tokens": 0,
                        "cache_read_tokens": 0,
                        "output_tokens": 0,
                        "total_tokens": 0,
                        "cost_usd": 0.0,
                        "cost_cny": 0.0,
                        "quota_used_est_pct": 0.0,
                        "quota_week_pct": 0.0,
                    }
                    daily_map[day_iso] = d_rec
                d_rec["steps"] += 1
                d_rec["input_tokens"] += in_t
                d_rec["cache_read_tokens"] += ca_t
                d_rec["output_tokens"] += out_t
                d_rec["total_tokens"] += tot
                d_rec["cost_usd"] += step_usd
                d_rec["cost_cny"] += step_cny
                d_rec["quota_used_est_pct"] += step_q5
                d_rec["quota_week_pct"] += step_qw
                daily_conv_sets.setdefault(day_iso, set()).add(canon_cid)
        if conv_has_agy:
            scanned_convs += 1

    def _finalize_window_convs(wk: str) -> list[dict[str, Any]]:
        cmap = win_conv_maps[wk]
        stv_map = stv_win_quotas.get(wk) or {}
        items: list[dict[str, Any]] = []
        tot_q5_sum = 0.0
        tot_tok_sum = 0
        for cid_k, c_acc in cmap.items():
            mtok = c_acc.pop("models_tok", {})
            top_m = max(mtok, key=mtok.get) if mtok else "unknown"
            pid, _ = _classify_usage_pool(top_m)
            top_is_3p = _agy_quota_group_for_model(top_m) == "3p"
            stv_hit = stv_map.get(cid_k)
            c_acc["quota_pool"] = "3p" if top_is_3p else "gemini"
            c_acc["tp_quota_5h_pct"] = 0.0
            c_acc["tp_quota_week_pct"] = 0.0
            if isinstance(stv_hit, dict) and (stv_hit["gem_p5"] > 0.0 or stv_hit["tp_p5"] > 0.0):
                if top_is_3p or (stv_hit["gem_p5"] <= 0.0 and stv_hit["tp_p5"] > 0.0):
                    c_acc["quota_pool"] = "3p"
                    c_acc["quota_5h_pct"] = stv_hit["tp_p5"]
                    c_acc["quota_week_pct"] = stv_hit["tp_pw"]
                else:
                    c_acc["quota_pool"] = "gemini"
                    c_acc["quota_5h_pct"] = stv_hit["gem_p5"]
                    c_acc["quota_week_pct"] = stv_hit["gem_pw"]
                    if stv_hit["tp_p5"] >= 0.01:
                        c_acc["tp_quota_5h_pct"] = round(stv_hit["tp_p5"], 2)
                        c_acc["tp_quota_week_pct"] = round(stv_hit["tp_pw"], 2)
                if stv_hit["turns"] > 0:
                    c_acc["turns"] = stv_hit["turns"]
            elif c_acc["turns"] <= 0:
                c_acc["turns"] = max(1, int(user_convs.get(cid_k, {}).get("turns") or 1)) if wk == "all" else 1
            tot_q5_sum += float(c_acc["quota_5h_pct"])
            tot_tok_sum += int(c_acc["total_tokens"])
            p_tot = c_acc["input_tokens"] + c_acc["cache_read_tokens"]
            c_acc["model"] = top_m
            c_acc["pool"] = pid
            c_acc["cache_hit_pct"] = round((c_acc["cache_read_tokens"] * 100.0 / p_tot), 1) if p_tot > 0 else 0.0
            c_acc["cost_usd"] = round(float(c_acc["cost_usd"]), 4)
            c_acc["cost_cny"] = round(float(c_acc["cost_cny"]), 2)
            c_acc["quota_5h_pct"] = round(float(c_acc["quota_5h_pct"]), 2)
            c_acc["quota_week_pct"] = round(float(c_acc["quota_week_pct"]), 2)
            c_acc["quota_tier"] = active_tier
            c_acc["last_at"] = (
                datetime.fromtimestamp(c_acc["last_ts"], tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                if c_acc["last_ts"] > 0.0
                else ""
            )
            items.append(c_acc)
        items.sort(key=lambda x: (x["quota_5h_pct"], x["total_tokens"], x["last_ts"]), reverse=True)
        for it_c in items:
            if tot_q5_sum > 0.0:
                it_c["share_pct"] = round(it_c["quota_5h_pct"] * 100.0 / tot_q5_sum, 1)
            elif tot_tok_sum > 0:
                it_c["share_pct"] = round(it_c["total_tokens"] * 100.0 / tot_tok_sum, 1)
            else:
                it_c["share_pct"] = 0.0
        return items[:80]

    def _build_win_bucket(wk: str, *, window_sec: float | None = None, daily_days: int = 0) -> dict[str, Any]:
        b = _aggregate_usage_bucket(win_recs[wk], window_sec=window_sec, daily_days=daily_days)
        convs_list = _finalize_window_convs(wk)
        b["conversations"] = convs_list
        b["conversations_count"] = len(win_conv_maps[wk])
        # Align top-level window quota total with calibrated per-conversation sum when present
        if convs_list:
            q5_tot = round(sum(float(c.get("quota_5h_pct") or 0.0) for c in convs_list), 2)
            qw_tot = round(sum(float(c.get("quota_week_pct") or 0.0) for c in convs_list), 2)
            b["quota_5h_pct"] = q5_tot
            b["quota_used_est_pct"] = q5_tot
            b["quota_week_pct"] = qw_tot
        return b

    daily_calendar: list[dict[str, Any]] = []
    for day_iso in sorted(daily_map.keys()):
        d_item = dict(daily_map[day_iso])
        p_tot = d_item["input_tokens"] + d_item["cache_read_tokens"]
        d_item["cache_hit_pct"] = round((d_item["cache_read_tokens"] * 100.0 / p_tot), 1) if p_tot > 0 else 0.0
        d_item["cost_usd"] = round(float(d_item["cost_usd"]), 4)
        d_item["cost_cny"] = round(float(d_item["cost_cny"]), 2)
        d_item["quota_used_est_pct"] = round(float(d_item["quota_used_est_pct"]), 2)
        d_item["quota_week_pct"] = round(float(d_item["quota_week_pct"]), 2)
        d_item["conversations"] = len(daily_conv_sets.get(day_iso) or ())
        daily_calendar.append(d_item)

    window_all = _build_win_bucket("all")
    window_all["first_date"] = daily_calendar[0]["date"] if daily_calendar else ""
    window_all["last_date"] = daily_calendar[-1]["date"] if daily_calendar else ""
    window_all["active_days"] = len(daily_calendar)
    window_all["total_conversations"] = scanned_convs

    return {
        "scanned_conversations": scanned_convs,
        "total_conversations": scanned_convs,
        "window_5h": _build_win_bucket("5h", window_sec=5.0 * 3600.0),
        "window_today": _build_win_bucket("today", window_sec=86400.0),
        "window_24h": _build_win_bucket("24h", window_sec=86400.0),
        "window_3d": _build_win_bucket("3d", window_sec=3.0 * 86400.0, daily_days=3),
        "window_7d": _build_win_bucket("7d", window_sec=7.0 * 86400.0, daily_days=7),
        "window_all": window_all,
        "daily_calendar": daily_calendar,
    }


def _fetch_deepseek_usage_and_balance(force: bool = False) -> dict[str, Any]:
    """Fetch live DeepSeek account balance (30s cached, proxy+retry) and merge `~/.dsh/.dshw-usage.json` + local DeepSeek transcripts."""
    now = time.time()
    if not force:
        with _DEEPSEEK_BALANCE_CACHE_LOCK:
            cached = _DEEPSEEK_BALANCE_CACHE.get("data")
            if isinstance(cached, dict) and (now - float(_DEEPSEEK_BALANCE_CACHE.get("ts") or 0.0)) < 30.0:
                return dict(cached)

    api_key = _resolve_deepseek_api_key()
    _, ds_engine = _get_deepseek_engine_status()

    currency = "CNY"
    total_balance: float | None = None
    granted_balance: float | None = None
    topped_up_balance: float | None = None
    is_available = False
    source_label = ""

    # 1. Live GET https://api.deepseek.com/user/balance
    if api_key:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": f"AntigravityLink/{APP_VERSION}",
        }
        openers = _build_deepseek_openers()
        for attempt in range(3):
            opener = openers[min(attempt, len(openers) - 1)]
            req = urllib.request.Request("https://api.deepseek.com/user/balance", headers=headers, method="GET")
            try:
                with opener.open(req, timeout=4.0) as resp:
                    if getattr(resp, "status", 200) == 200:
                        body = json.loads(resp.read(131072).decode("utf-8", errors="replace"))
                        if isinstance(body, dict):
                            is_available = bool(body.get("is_available", False))
                            infos = body.get("balance_infos") if isinstance(body.get("balance_infos"), list) else []
                            chosen = None
                            for info in infos:
                                if isinstance(info, dict) and str(info.get("currency") or "").upper() == "CNY":
                                    chosen = info
                                    break
                            if chosen is None and infos and isinstance(infos[0], dict):
                                chosen = infos[0]
                            if isinstance(chosen, dict):
                                currency = str(chosen.get("currency") or "CNY").upper()[:8]
                                try:
                                    total_balance = float(chosen.get("total_balance"))
                                except (TypeError, ValueError):
                                    pass
                                try:
                                    granted_balance = float(chosen.get("granted_balance"))
                                except (TypeError, ValueError):
                                    pass
                                try:
                                    topped_up_balance = float(chosen.get("topped_up_balance"))
                                except (TypeError, ValueError):
                                    pass
                            source_label = "api.deepseek.com"
                            break
            except urllib.error.HTTPError as he:
                if he.code in (401, 403):
                    break
                if attempt < 2:
                    time.sleep(0.35 * (attempt + 1))
            except Exception:
                if attempt < 2:
                    time.sleep(0.35 * (attempt + 1))

    # 2. Optional enrichment from ~/.dsh/.dshw-usage.json (never required)
    local_now = datetime.now()
    today_str = local_now.strftime("%Y-%m-%d")
    today_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    cut_7d = now - 7.0 * 86400.0
    valid_week_days = {
        datetime.fromtimestamp(now - off * 86400.0).strftime("%Y-%m-%d")
        for off in range(7)
    }

    today_spend = 0.0
    week_spend = 0.0
    total_tokens = 0
    calls = 0
    dshw_mtime = 0.0

    dshw_path = DSH_HOME / ".dshw-usage.json"
    if dshw_path.is_file():
        try:
            dshw_mtime = float(dshw_path.stat().st_mtime)
        except OSError:
            dshw_mtime = 0.0
        u_doc = _read_json_file_safe(dshw_path)
        if u_doc:
            if total_balance is None and u_doc.get("lastBalance") is not None:
                try:
                    total_balance = float(u_doc["lastBalance"])
                    is_available = total_balance > 0.0
                    source_label = source_label or "dshw-cache"
                except (TypeError, ValueError):
                    pass
            hist = u_doc.get("history") if isinstance(u_doc.get("history"), dict) else {}
            if str(u_doc.get("date") or "") == today_str and u_doc.get("todayUsage") is not None:
                try:
                    today_spend = max(0.0, float(u_doc["todayUsage"]))
                except (TypeError, ValueError):
                    pass
            elif today_str in hist:
                try:
                    today_spend = max(0.0, float(hist[today_str]))
                except (TypeError, ValueError):
                    pass
            for d_k, d_v in hist.items():
                if str(d_k) in valid_week_days:
                    try:
                        week_spend += max(0.0, float(d_v))
                    except (TypeError, ValueError):
                        pass
            if today_str not in hist and today_spend > 0.0:
                week_spend += today_spend
            evs = u_doc.get("events") if isinstance(u_doc.get("events"), list) else []
            for ev in evs:
                if not isinstance(ev, dict):
                    continue
                if str(ev.get("day") or "") in valid_week_days:
                    calls += 1
                    total_tokens += max(0, _safe_int(ev.get("tokens"), 0))

    # 3. Scan local DEEPSEEK_BRAIN transcripts (adds standalone/new mobile DeepSeek spend & tokens)
    local_today_spend = 0.0
    local_week_spend = 0.0
    local_tokens = 0
    local_calls = 0
    if DEEPSEEK_BRAIN.is_dir():
        try:
            with os.scandir(DEEPSEEK_BRAIN) as it:
                for e in it:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                    tf = pathlib.Path(e.path) / ".system_generated" / "logs" / "transcript.jsonl"
                    recs, _ = _parse_transcript_usage_file(tf)
                    for ts, mod, in_t, ca_t, out_t in recs:
                        if not _is_deepseek_model(mod):
                            continue
                        tot = in_t + ca_t + out_t
                        if tot <= 0:
                            continue
                        cost_cny = _calc_deepseek_cost_cny(mod, in_t, ca_t, out_t, ts=ts)
                        if ts >= cut_7d:
                            local_calls += 1
                            local_tokens += tot
                            if dshw_mtime <= 0.0 or ts > dshw_mtime:
                                local_week_spend += cost_cny
                                if ts >= today_midnight:
                                    local_today_spend += cost_cny
        except OSError:
            pass

    today_spend += local_today_spend
    week_spend += local_week_spend
    total_tokens += local_tokens
    calls += local_calls

    available = bool(api_key or (total_balance is not None))
    result: dict[str, Any] = {
        "available": available,
        "is_available": bool(is_available) if api_key or total_balance is not None else False,
        "engine": ds_engine,
        "currency": currency,
        "total_balance": round(total_balance, 2) if total_balance is not None else None,
        "granted_balance": round(granted_balance, 2) if granted_balance is not None else None,
        "topped_up_balance": round(topped_up_balance, 2) if topped_up_balance is not None else None,
        "today_spend": round(today_spend, 4),
        "week_spend": round(week_spend, 4),
        "total_tokens": total_tokens,
        "calls": calls,
        "source": source_label or ("local" if available else "none"),
    }
    with _DEEPSEEK_BALANCE_CACHE_LOCK:
        _DEEPSEEK_BALANCE_CACHE["ts"] = now
        _DEEPSEEK_BALANCE_CACHE["data"] = dict(result)
    return result


def compute_usage_summary(current_cid: str = "", force: bool = False) -> dict[str, Any]:
    global _USAGE_GLOBAL_CACHE
    now = time.time()
    cached_global: dict[str, Any] | None = None
    if not force:
        with _USAGE_GLOBAL_CACHE_LOCK:
            if _USAGE_GLOBAL_CACHE is not None and (now - _USAGE_GLOBAL_CACHE[0]) < _USAGE_GLOBAL_TTL_SEC:
                cached_global = _USAGE_GLOBAL_CACHE[1]
    if cached_global is None:
        cached_global = _compute_global_usage_buckets(now)
        with _USAGE_GLOBAL_CACHE_LOCK:
            _USAGE_GLOBAL_CACHE = (now, cached_global)

    conv_usage: dict[str, Any] | None = None
    if current_cid and _is_valid_cid(current_cid):
        conv_recs: list[tuple[float, str, int, int, int]] = []
        conv_turns = 0
        conv_files: list[pathlib.Path] = []
        seen_cf: set[str] = set()

        def _add_cf(p: pathlib.Path | None) -> None:
            if p is None or not p.is_file():
                return
            ps = p.as_posix()
            if ps not in seen_cf:
                seen_cf.add(ps)
                conv_files.append(p)

        tf_main, src_main = _locate_transcript(current_cid)
        _add_cf(tf_main)
        _add_cf(DEEPSEEK_BRAIN / current_cid / ".system_generated" / "logs" / "transcript.jsonl")
        if src_main == "desktop":
            aliased = get_desktop_cli_alias(current_cid)
            if aliased and aliased != current_cid:
                _add_cf(CLI_BRAIN / aliased / ".system_generated" / "logs" / "transcript.jsonl")
        elif src_main == "mobile":
            parent_d = get_desktop_parent_for_cli(current_cid)
            if parent_d and parent_d != current_cid:
                _add_cf(DESKTOP_BRAIN / parent_d / ".system_generated" / "logs" / "transcript.jsonl")
        for cf in conv_files:
            r_list, t_cnt = _parse_transcript_usage_file(cf)
            conv_recs.extend(r_list)
            conv_turns += t_cnt
        conv_usage = _aggregate_usage_bucket(conv_recs, turns=conv_turns, include_deepseek=True)
        conv_usage["conversation_id"] = current_cid
        # Reconcile current conversation with calibrated AI Usage totals (includes subagents & exact 5h/weekly %)
        stv_cands = [current_cid]
        if src_main == "mobile":
            pd_c = get_desktop_parent_for_cli(current_cid)
            if pd_c and pd_c not in stv_cands:
                stv_cands.insert(0, pd_c)
        stv_rows = _lookup_stv_session_turns(stv_cands)
        if stv_rows:
            conv_usage["quota_5h_pct"] = round(sum(float(r["p5"]) for r in stv_rows), 2)
            conv_usage["quota_used_est_pct"] = conv_usage["quota_5h_pct"]
            conv_usage["quota_week_pct"] = round(sum(float(r["pw"]) for r in stv_rows), 2)
            conv_usage["quota_tier"] = str(stv_rows[-1].get("tier") or conv_usage.get("quota_tier") or "Ultra")
            sub_tok_sum = sum(int(r.get("subagent_tokens") or 0) for r in stv_rows)
            if sub_tok_sum > 0:
                conv_usage["subagent_tokens"] = sub_tok_sum
                conv_usage["total_tokens"] = max(int(conv_usage.get("total_tokens") or 0), sum(int(r.get("tokens") or 0) for r in stv_rows))
                conv_usage["steps"] = max(int(conv_usage.get("steps") or 0), sum(int(r.get("steps") or 0) for r in stv_rows))

    return {
        "ok": True,
        "generated_at": datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scanned_conversations": cached_global["scanned_conversations"],
        "total_conversations": cached_global["total_conversations"],
        "window_5h": cached_global["window_5h"],
        "window_today": cached_global["window_today"],
        "window_24h": cached_global["window_24h"],
        "window_3d": cached_global["window_3d"],
        "window_7d": cached_global["window_7d"],
        "window_all": cached_global["window_all"],
        "daily_calendar": cached_global["daily_calendar"],
        "current_conversation": conv_usage,
        "external_quota": _fetch_optional_external_quota(),
        "deepseek": _fetch_deepseek_usage_and_balance(force=force),
    }


async def handle_usage(request: web.Request) -> web.Response:
    cid = str(request.query.get("cid") or "").strip()
    if cid and not _is_valid_cid(cid):
        cid = ""
    force = str(request.query.get("force") or "").strip().lower() in ("1", "true", "yes")
    if_none_match = request.headers.get("If-None-Match", "")
    accept_enc = request.headers.get("Accept-Encoding", "")

    def _work() -> tuple[int, bytes | None, dict[str, str]]:
        summary = compute_usage_summary(cid, force)
        return _prepare_json_etag_payload(summary, if_none_match, accept_enc)

    out_status, body_bytes, out_headers = await asyncio.to_thread(_work)
    return _build_prepared_json_response(out_status, body_bytes, out_headers)


def _build_ws_active_runs_snapshot(now_ts: float | None = None) -> list[dict[str, Any]]:
    """Build compact deduplicated summaries of currently active runs for WS hello / run_sync catch-up."""
    now = float(now_ts if now_ts is not None else time.time())
    out: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    with _ACTIVE_RUNS_LOCK:
        for k, ar in _ACTIVE_RUNS.items():
            if not isinstance(ar, dict) or not ar.get("running"):
                continue
            obj_id = id(ar)
            if obj_id in seen_ids:
                continue
            seen_ids.add(obj_id)
            disp_cid = str(ar.get("display_cid") or ar.get("cid") or k or "").strip()
            if not disp_cid:
                continue
            cli_cid = str(ar.get("cid") or "").strip()
            started_num = float(ar.get("started_at") or 0.0)
            elapsed_ms = max(0, int(round((now - started_num) * 1000.0))) if started_num > 0.0 else 0
            chunks = ar.get("chunks") or []
            stream_len = sum(len(str(x)) for x in chunks)
            tools_cnt = len(ar.get("tools") or [])
            item: dict[str, Any] = {
                "conversation_id": disp_cid,
                "run_id": str(ar.get("run_id") or ""),
                "started_at": started_num,
                "elapsed_ms": elapsed_ms,
                "tools_count": tools_cnt,
                "stream_len": stream_len,
                "swarm_mode": bool(ar.get("swarm_mode", False)),
                "model": str(ar.get("model") or ""),
            }
            if cli_cid and cli_cid != disp_cid:
                item["aliased_cid"] = cli_cid
            out.append(item)
    return out


async def handle_ws(request: web.Request) -> web.StreamResponse:
    for w in list(_WS_CLIENTS):
        if w.closed:
            _WS_CLIENTS.discard(w)
    if len(_WS_CLIENTS) >= _MAX_WS_CLIENTS:
        return web.json_response({"ok": False, "error": "WebSocket 连接数已达上限"}, status=503)
    ws = web.WebSocketResponse(heartbeat=18.0)
    await ws.prepare(request)
    _WS_CLIENTS.add(ws)
    try:
        now_ts = time.time()
        active_runs = _build_ws_active_runs_snapshot(now_ts)
        await ws.send_str(json.dumps({
            "type": "hello",
            "ts": now_ts,
            "active_runs": active_runs,
        }, ensure_ascii=False, separators=(",", ":")))
        for ar_item in active_runs:
            await ws.send_str(json.dumps({
                "type": "run_sync",
                "ts": now_ts,
                **ar_item,
            }, ensure_ascii=False, separators=(",", ":")))
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                    if isinstance(data, dict):
                        mtype = str(data.get("type") or "")
                        if mtype == "ping":
                            await ws.send_str(json.dumps({"type": "pong", "ts": time.time()}))
                        elif mtype == "resync":
                            rs_now = time.time()
                            req_cid = str(data.get("conversation_id") or "").strip()
                            snaps = _build_ws_active_runs_snapshot(rs_now)
                            for ar_item in snaps:
                                if req_cid and req_cid not in (ar_item.get("conversation_id"), ar_item.get("aliased_cid")):
                                    continue
                                await ws.send_str(json.dumps({
                                    "type": "run_sync",
                                    "ts": rs_now,
                                    **ar_item,
                                }, ensure_ascii=False, separators=(",", ":")))
                except Exception:
                    pass
    finally:
        _WS_CLIENTS.discard(ws)
    return ws


async def _stream_github_apk_download(request: web.Request) -> web.StreamResponse:
    """Safely stream ONLY the cached latest GitHub Release `.apk` asset from `github.com` / `*.githubusercontent.com`."""
    repo = _resolve_github_update_repo()
    if not repo:
        return web.Response(
            status=404,
            text="GitHub release update source is disabled",
            headers={"Cache-Control": "no-store"},
        )
    gh = await asyncio.to_thread(_get_github_latest_release, repo, False)
    if not gh or not gh.get("has_apk"):
        return web.Response(
            status=404,
            text="No GitHub release APK asset available",
            headers={"Cache-Control": "no-store"},
        )
    dl_url = str(gh.get("_browser_download_url") or "").strip()
    apk_name = pathlib.PurePosixPath(str(gh.get("apk_name") or "").strip().replace("\\", "/")).name
    if not apk_name or not _SAFE_APK_NAME_RE.match(apk_name) or not _is_allowed_github_download_url(dl_url):
        return web.Response(
            status=403,
            text="GitHub APK asset URL rejected by security allowlist",
            headers={"Cache-Control": "no-store"},
        )

    req_headers = {
        "User-Agent": f"Antigravity-Link-Server/{APP_VERSION}",
        "Accept": "application/octet-stream, application/vnd.android.package-archive, */*",
    }
    try:
        upstream = await asyncio.to_thread(
            _open_github_url,
            dl_url,
            headers=req_headers,
            timeout=_GITHUB_APK_DOWNLOAD_TIMEOUT_SEC,
            enforce_download_allowlist=True,
        )
    except Exception:
        return web.Response(
            status=502,
            text="Failed to fetch APK asset from GitHub Releases",
            headers={"Cache-Control": "no-store"},
        )

    try:
        status = int(getattr(upstream, "status", 200) or 200)
        if status != 200:
            return web.Response(
                status=502,
                text=f"Upstream GitHub release returned HTTP {status}",
                headers={"Cache-Control": "no-store"},
            )
        final_url = str(getattr(upstream, "url", dl_url) or dl_url)
        if not _is_allowed_github_download_url(final_url):
            return web.Response(
                status=502,
                text="Upstream redirect left GitHub allowlist",
                headers={"Cache-Control": "no-store"},
            )

        content_length = 0
        raw_cl = upstream.headers.get("Content-Length") if hasattr(upstream, "headers") else None
        if raw_cl and str(raw_cl).strip().isdigit():
            content_length = int(str(raw_cl).strip())
        if content_length <= 0:
            content_length = int(gh.get("size_bytes") or 0)
        if content_length > _MAX_GITHUB_APK_BYTES:
            return web.Response(
                status=502,
                text="Upstream APK exceeds maximum allowed size",
                headers={"Cache-Control": "no-store"},
            )

        resp_headers: dict[str, str] = {
            "Content-Type": "application/vnd.android.package-archive",
            "Content-Disposition": f'attachment; filename="{apk_name}"',
            "Cache-Control": "no-store",
            "X-APK-Source": "github",
            "X-APK-Version-Code": str(int(gh.get("version_code") or 0)),
            "X-APK-Version-Name": str(gh.get("version_name") or ""),
        }
        if content_length > 0:
            resp_headers["Content-Length"] = str(content_length)
        sha256 = str(gh.get("sha256") or "").strip().lower()
        if sha256 and _APK_SHA256_RE.match(sha256):
            resp_headers["X-APK-SHA256"] = sha256

        resp = web.StreamResponse(status=200, headers=resp_headers)
        await resp.prepare(request)
        if request.method != "HEAD":
            total_sent = 0
            while True:
                chunk = await asyncio.to_thread(upstream.read, 65536)
                if not chunk:
                    break
                total_sent += len(chunk)
                if total_sent > _MAX_GITHUB_APK_BYTES:
                    break
                try:
                    await resp.write(chunk)
                except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
                    break
        try:
            await resp.write_eof()
        except Exception:
            pass
        return resp
    finally:
        try:
            upstream.close()
        except Exception:
            pass


async def handle_download_apk(request: web.Request) -> web.StreamResponse:
    source = str(request.query.get("source") or "").strip().lower()
    if source == "github":
        return await _stream_github_apk_download(request)

    apk_name, apk_p = _resolve_current_apk()
    if not apk_p.is_file():
        return web.Response(
            status=404,
            text=f"{apk_name} not built yet",
            headers={"Cache-Control": "no-store"},
        )
    info = await asyncio.to_thread(_get_local_apk_update_info, False)
    if not info.get("available"):
        return web.Response(
            status=404,
            text=f"{apk_name} not built yet",
            headers={"Cache-Control": "no-store"},
        )
    resp = web.FileResponse(apk_p)
    resp.headers["Content-Type"] = "application/vnd.android.package-archive"
    resp.headers["Content-Disposition"] = f'attachment; filename="{apk_name}"'
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-APK-Source"] = "local"
    resp.headers["X-APK-SHA256"] = str(info.get("sha256") or "")
    resp.headers["X-APK-Version-Code"] = str(int(info.get("version_code") or 0))
    resp.headers["X-APK-Version-Name"] = str(info.get("version_name") or "")
    return resp


def _js_lit(val: Any) -> str:
    """Safely serialize a Python value into an inline <script> JS literal."""
    return (
        json.dumps(val, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


async def handle_pair_page(request: web.Request) -> web.Response:
    if not _is_strict_loopback_request(request, allow_same_origin_iframe=True):
        return web.Response(
            status=403,
            text=f"为保护您的访问令牌安全，/pair 配对页面仅允许在电脑本机打开，请在电脑浏览器访问 http://127.0.0.1:{PORT}/pair",
            content_type="text/plain",
            headers={"Cache-Control": "no-store", "Vary": "Origin", "X-Frame-Options": "DENY"},
        )
    cfg = load_or_create_config()
    lans = await asyncio.to_thread(detect_connect_endpoints)
    tun = get_tunnel_snapshot()
    hostname = socket.gethostname()
    token = str(cfg.get("token") or "")
    pin = get_pair_pin()

    selected_ip = str(request.query.get("ip") or "").strip()
    active_entry = None
    if selected_ip:
        for item in lans:
            if item["ip"] == selected_ip:
                active_entry = item
                break
    if active_entry is None:
        active_entry = lans[0] if lans else {"iface": "Localhost", "ip": "127.0.0.1", "url": f"http://127.0.0.1:{PORT}", "kind": "lan"}

    active_url = active_entry["url"]
    alt_urls = [str(ep.get("url") or "") for ep in lans if ep.get("url") and str(ep.get("url")) != active_url]
    pair_uri = build_pair_uri(active_url, token, hostname, alt_urls=alt_urls)
    qr_svg = await asyncio.to_thread(render_qr_svg, pair_uri, "#131314", "#EAECEF")

    apk_name, apk_p = _resolve_current_apk()
    if apk_p.is_file():
        apk_mb = apk_p.stat().st_size / (1024 * 1024)
        apk_badge = f"已就绪 · {apk_mb:.2f} MB"
        apk_btn_cls = "m3-btn-filled"
        apk_btn_label = f"下载 {apk_name}"
    else:
        apk_badge = "等待构建中"
        apk_btn_cls = "m3-btn-tonal"
        apk_btn_label = f"下载 {apk_name}（构建完成后可用）"

    kind_labels = {
        "permanent": "永久固定公网域名（重启/断网重连不变，强烈推荐）",
        "tunnel": "Cloudflare 加密公网直连（推荐：免 Tailscale，手机可同时挂 v2rayNG / 校园网 / 5G）",
        "lan": "同 Wi-Fi 局域网（家里直连可选；校园网若隔离请用公网隧道）",
        "tailscale": "Tailscale 内网穿透（需手机端切 Tailscale）",
        "vpn": "电脑 VPN 网卡（手机通常不可直连）",
        "other": "网络接口",
    }
    tun_status = str(tun.get("status") or "disabled")
    tun_error = str(tun.get("error") or "").strip()
    tun_ready_cnt = int(tun.get("ready_connections") or 0)
    tun_hint_html = ""
    if tun_status == "online" and tun.get("url"):
        ready_lbl = f" · {tun_ready_cnt} 通道" if tun_ready_cnt > 0 else ""
        tun_pill_html = f'<span class="pill pill-green"><span class="dot"></span>公网隧道在线（免VPN{ready_lbl}）</span>'
    elif tun_status == "reconnecting":
        tun_pill_html = '<span class="pill pill-warn">公网隧道断连 · 自动自愈中…</span>'
        tun_hint_html = (
            '<div class="tun-hint">检测到 Cloudflare 边缘连接已断开（常见于电脑休眠醒来或代理切换），'
            '后台守护正在自动自愈重连，页面将在数秒后自动刷新出新二维码；也可直接点右上角「重连隧道」立即刷新。</div>'
        )
    elif tun_status == "starting":
        tun_pill_html = '<span class="pill pill-host">公网隧道建连中…</span>'
    elif tun_status == "missing":
        tun_pill_html = '<span class="pill pill-warn">未安装 cloudflared · 仅局域网</span>'
        tun_hint_html = (
            '<div class="tun-hint">未检测到 <code>cloudflared</code>，当前已自动回退为同 Wi-Fi 局域网配对。'
            '如需 5G / 校园网免 VPN 公网直连，请将 <code>cloudflared.exe</code>（或 macOS/Linux 二进制）'
            '放入项目 <code>bin/</code> 目录或系统 PATH 后点击右上角「重连隧道」。</div>'
        )
    elif tun_status == "disabled":
        tun_pill_html = '<span class="pill pill-host">公网隧道已关闭 · 局域网模式</span>'
        tun_hint_html = (
            '<div class="tun-hint">公网隧道当前已通过配置或环境变量关闭，请确保手机与电脑处于同一局域网后扫码或输入 6 位配对码。</div>'
        )
    else:
        tun_pill_html = '<span class="pill pill-warn">公网隧道未就绪</span>'
        err_desc = html_lib.escape(tun_error) if tun_error else "连接 Cloudflare 边缘节点失败"
        tun_hint_html = (
            f'<div class="tun-hint">公网隧道暂不可用：{err_desc}。可先使用下方局域网地址扫码，或点击右上角「重连隧道」重试。</div>'
        )
    chips_html_parts: list[str] = []
    addrs_html_parts: list[str] = []
    for item in lans:
        is_active = item["ip"] == active_entry["ip"]
        k_txt = kind_labels.get(item.get("kind", "lan"), "网络")
        esc_iface = html_lib.escape(item["iface"])
        esc_ip = html_lib.escape(item["ip"])
        esc_url = html_lib.escape(item["url"])
        cls = "iface-chip active" if is_active else "iface-chip"
        chip_lbl = f'{esc_iface} ★' if item.get("kind") in ("tunnel", "permanent") else f'{esc_iface} · {esc_ip}'
        chips_html_parts.append(
            f'<a class="{cls}" href="/pair?ip={urllib.parse.quote(item["ip"])}">'
            f'{chip_lbl}</a>'
        )
        addrs_html_parts.append(
            f'<div class="addr-row">'
            f'<div class="addr-meta"><span class="addr-iface">{esc_iface}</span>'
            f'<span class="addr-kind">{html_lib.escape(k_txt)}</span></div>'
            f'<div class="addr-right"><code class="addr-url">{esc_url}</code>'
            f'<button class="copy-mini" type="button" data-copy="{esc_url}">复制</button></div>'
            f"</div>"
        )
    if not addrs_html_parts:
        fallback_u = html_lib.escape(f"http://127.0.0.1:{PORT}")
        addrs_html_parts.append(
            f'<div class="addr-row"><div class="addr-meta"><span class="addr-iface">本机回环</span>'
            f'<span class="addr-kind">未检测到局域网 IP</span></div>'
            f'<div class="addr-right"><code class="addr-url">{fallback_u}</code>'
            f'<button class="copy-mini" type="button" data-copy="{fallback_u}">复制</button></div></div>'
        )

    pin_digits_html = "".join(
        f'<span class="pin-box">{html_lib.escape(ch)}</span>' for ch in pin
    )
    esc_host = html_lib.escape(hostname)
    esc_uri = html_lib.escape(pair_uri)
    esc_active_url = html_lib.escape(active_url)
    esc_token = html_lib.escape(token)
    esc_apk_name = html_lib.escape(apk_name)
    js_token = _js_lit(token)
    js_tun_status = _js_lit(tun_status)

    page_html = f"""<!doctype html>
<html lang="zh-CN" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark light">
<link rel="icon" href="/favicon.ico">
<title>配对设备 · {APP_NAME}</title>
<script>
try {{
  var saved = localStorage.getItem('agylink_pair_theme');
  if (saved === 'light' || saved === 'dark') document.documentElement.setAttribute('data-theme', saved);
}} catch (_) {{}}
</script>
<style>
:root, [data-theme="dark"] {{
  --bg: #131314;
  --surface: #1E1F20;
  --surface-container: #282A2C;
  --surface-high: #333537;
  --primary: #A8C7FA;
  --primary-hover: #8AB4F8;
  --on-primary: #062E6F;
  --primary-container: #0842A0;
  --primary-container-hover: #0B57D0;
  --on-primary-container: #D3E3FD;
  --text: #E3E3E3;
  --text-2: #B8BCBA;
  --outline: #3C4043;
  --green-bg: #143622;
  --green-fg: #81C995;
  --dot: #81C995;
  --qr-bg: #EAECEF;
  --toast-bg: #E3E3E3;
  --toast-fg: #131314;
  --ease: cubic-bezier(0.2, 0, 0, 1);
}}
[data-theme="light"] {{
  --bg: #F8F9FA;
  --surface: #FFFFFF;
  --surface-container: #F0F4F9;
  --surface-high: #E9EEF6;
  --primary: #0B57D0;
  --primary-hover: #0842A0;
  --on-primary: #FFFFFF;
  --primary-container: #D3E3FD;
  --primary-container-hover: #C2D7FC;
  --on-primary-container: #041E49;
  --text: #1F1F1F;
  --text-2: #444746;
  --outline: #DFE3EB;
  --green-bg: #E6F4EA;
  --green-fg: #137333;
  --dot: #1E8E3E;
  --qr-bg: #FFFFFF;
  --toast-bg: #303030;
  --toast-fg: #FFFFFF;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
}}
.prism-bar {{
  height: 3px;
  width: 100%;
  background: linear-gradient(90deg, #4285F4 0%, #9B6BFF 34%, #34A853 68%, #FBBC05 100%);
}}
.wrap {{
  max-width: 960px;
  margin: 0 auto;
  padding: 28px 20px 56px;
}}
.header {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 16px;
  margin-bottom: 24px;
}}
.brand {{
  display: flex;
  align-items: center;
  gap: 14px;
}}
.logo {{
  width: 44px;
  height: 44px;
  border-radius: 14px;
  background: var(--surface);
  border: 1px solid var(--outline);
  display: grid;
  place-items: center;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.05);
}}
.title-group h1 {{
  margin: 0;
  font-size: 22px;
  font-weight: 600;
  letter-spacing: -0.01em;
}}
.title-group p {{
  margin: 2px 0 0;
  font-size: 13px;
  color: var(--text-2);
}}
.status-row {{
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}}
.pill {{
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
}}
.pill-green {{ background: var(--green-bg); color: var(--green-fg); }}
.pill-host {{ background: var(--surface-container); color: var(--text); }}
.pill-warn {{ background: rgba(251, 188, 5, 0.16); color: #F5B400; border: 1px solid rgba(251, 188, 5, 0.35); }}
[data-theme="light"] .pill-warn {{ background: #FEF7E0; color: #B06000; border-color: #F6D88C; }}
.tun-hint {{
  margin: 0 0 18px;
  padding: 12px 16px;
  border-radius: 16px;
  background: var(--surface-container);
  border: 1px solid var(--outline);
  font-size: 13px;
  color: var(--text-2);
  line-height: 1.55;
}}
.tun-hint code {{
  background: var(--surface);
  padding: 1px 6px;
  border-radius: 6px;
  color: var(--text);
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px;
}}
.theme-toggle {{
  background: var(--surface-container);
  color: var(--text);
  border: 1px solid var(--outline);
  cursor: pointer;
  font-family: inherit;
  transition: background 0.18s var(--ease);
}}
.theme-toggle:hover {{ background: var(--surface-high); }}
.dot {{ width: 8px; height: 8px; border-radius: 50%; background: var(--dot); }}

.grid {{
  display: grid;
  grid-template-columns: 1.05fr 1fr;
  gap: 20px;
  align-items: start;
}}
@media (max-width: 780px) {{
  .grid {{ grid-template-columns: 1fr; }}
}}
.stack {{ display: flex; flex-direction: column; gap: 20px; }}
.card {{
  background: var(--surface);
  border: 1px solid var(--outline);
  border-radius: 28px;
  padding: 24px;
}}
.card-eyebrow {{
  display: inline-block;
  font-size: 12px;
  font-weight: 600;
  color: var(--primary);
  background: var(--primary-container);
  color: var(--on-primary-container);
  padding: 4px 12px;
  border-radius: 999px;
  margin-bottom: 10px;
}}
.card h2 {{
  margin: 0 0 6px;
  font-size: 18px;
  font-weight: 600;
}}
.card .sub {{
  margin: 0 0 18px;
  font-size: 13.5px;
  color: var(--text-2);
}}
.qr-stage {{
  display: flex;
  flex-direction: column;
  align-items: center;
  background: var(--surface-container);
  border-radius: 24px;
  padding: 22px 18px 18px;
  margin-bottom: 16px;
}}
.qr-frame {{
  background: var(--qr-bg);
  padding: 12px;
  border-radius: 20px;
  border: 1px solid var(--outline);
  line-height: 0;
  box-shadow: 0 2px 12px rgba(0, 0, 0, 0.22);
}}
.qr-frame svg {{
  width: 224px;
  height: 224px;
  max-width: 100%;
  height: auto;
  display: block;
}}
.qr-target {{
  margin-top: 12px;
  font-size: 12.5px;
  color: var(--text-2);
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
}}
.iface-chips {{
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 16px;
}}
.iface-chip {{
  text-decoration: none;
  font-size: 12.5px;
  padding: 6px 12px;
  border-radius: 999px;
  background: var(--surface-container);
  color: var(--text-2);
  border: 1px solid transparent;
  transition: all 0.18s var(--ease);
}}
.iface-chip:hover {{ background: var(--surface-high); color: var(--text); }}
.iface-chip.active {{
  background: var(--primary-container);
  color: var(--on-primary-container);
  font-weight: 600;
}}
.actions-row {{
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}}
.m3-btn-filled, .m3-btn-tonal, .m3-btn-outline {{
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 11px 20px;
  border-radius: 999px;
  font-size: 14px;
  font-weight: 500;
  cursor: pointer;
  text-decoration: none;
  border: none;
  transition: background 0.18s var(--ease), transform 0.12s var(--ease);
}}
.m3-btn-filled {{
  background: var(--primary);
  color: var(--on-primary);
  width: 100%;
}}
.m3-btn-filled:hover {{ background: var(--primary-hover); }}
.m3-btn-tonal {{
  background: var(--primary-container);
  color: var(--on-primary-container);
  flex: 1;
}}
.m3-btn-tonal:hover {{ background: var(--primary-container-hover); }}
.m3-btn-outline {{
  background: var(--surface);
  color: var(--primary);
  border: 1px solid var(--outline);
}}
.m3-btn-outline:hover {{ background: var(--surface-container); }}

.pin-row {{
  display: flex;
  gap: 8px;
  justify-content: space-between;
  margin: 14px 0 16px;
}}
.pin-box {{
  flex: 1;
  height: 54px;
  display: grid;
  place-items: center;
  background: var(--surface-container);
  border-radius: 16px;
  font-size: 26px;
  font-weight: 700;
  color: var(--text);
  font-variant-numeric: tabular-nums;
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
}}
.addr-list {{
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 14px;
}}
.addr-row {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 14px;
  background: var(--surface-container);
  border-radius: 16px;
  flex-wrap: wrap;
}}
.addr-meta {{ display: flex; flex-direction: column; }}
.addr-iface {{ font-size: 13px; font-weight: 600; color: var(--text); }}
.addr-kind {{ font-size: 11.5px; color: var(--text-2); }}
.addr-right {{ display: flex; align-items: center; gap: 8px; }}
.addr-url {{
  font-size: 12.5px;
  color: var(--primary);
  background: var(--surface);
  padding: 4px 10px;
  border-radius: 10px;
  border: 1px solid var(--outline);
}}
.copy-mini {{
  border: none;
  background: var(--surface);
  color: var(--text);
  border: 1px solid var(--outline);
  border-radius: 999px;
  padding: 5px 12px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}}
.copy-mini:hover {{ background: var(--primary-container); color: var(--on-primary-container); border-color: transparent; }}

.apk-meta {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: var(--surface-container);
  padding: 12px 16px;
  border-radius: 16px;
  margin-bottom: 14px;
  font-size: 13px;
}}
.apk-name {{ font-weight: 600; word-break: break-all; }}
.apk-badge {{ color: var(--green-fg); font-weight: 600; white-space: nowrap; margin-left: 10px; }}

details.adv {{
  margin-top: 18px;
  background: var(--surface);
  border: 1px solid var(--outline);
  border-radius: 20px;
  padding: 14px 20px;
}}
details.adv summary {{
  cursor: pointer;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-2);
  list-style: none;
}}
.adv-body {{
  margin-top: 12px;
  font-size: 13px;
  color: var(--text-2);
  display: flex;
  flex-direction: column;
  gap: 8px;
}}
.adv-code {{
  display: block;
  background: var(--surface-container);
  padding: 10px 12px;
  border-radius: 12px;
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px;
  color: var(--text);
  word-break: break-all;
}}
.footer-links {{
  margin-top: 22px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 13px;
  color: var(--text-2);
}}
.footer-links a {{ color: var(--primary); text-decoration: none; font-weight: 500; }}
.footer-links a:hover {{ text-decoration: underline; }}

.toast {{
  position: fixed;
  left: 50%;
  bottom: 24px;
  transform: translateX(-50%) translateY(20px);
  background: var(--toast-bg);
  color: var(--toast-fg);
  padding: 10px 18px;
  border-radius: 999px;
  font-size: 13px;
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.2s var(--ease), transform 0.2s var(--ease);
}}
.toast.show {{ opacity: 1; transform: translateX(-50%) translateY(0); }}
</style>
</head>
<body>
<div class="prism-bar"></div>
<div class="wrap">
  <header class="header">
    <div class="brand">
      <div class="logo" aria-hidden="true">
        <img src="/logo-mark.png" alt="Antigravity" width="30" height="30" style="display:block;object-fit:contain;">
      </div>
      <div class="title-group">
        <h1>{APP_NAME}</h1>
        <p>通用手机伴侣服务端 · 扫码或输入 6 位配对码即可安全连接你的电脑</p>
      </div>
    </div>
    <div class="status-row">
      <span class="pill pill-green"><span class="dot"></span>在线 · 端口 {PORT}</span>
      {tun_pill_html}
      <span class="pill pill-host">主机：{esc_host}</span>
      <button class="pill theme-toggle" type="button" id="restartTunnelBtn" title="重新连接 Cloudflare 公网隧道">重连隧道</button>
      <button class="pill theme-toggle" type="button" id="themeToggleBtn" aria-label="切换深浅色主题">深色</button>
    </div>
  </header>

  {tun_hint_html}

  <main class="grid">
    <section class="card">
      <span class="card-eyebrow">方式一 · 推荐</span>
      <h2>扫码一键配对</h2>
      <p class="sub">用手机系统相机扫描下方二维码，将直接唤起 Antigravity App 并自动填入地址与令牌。</p>

      {('<div class="iface-chips">' + ''.join(chips_html_parts) + '</div>') if len(lans) > 1 else ''}

      <div class="qr-stage">
        <div class="qr-frame">{qr_svg}</div>
        <div class="qr-target">{esc_active_url}</div>
      </div>

      <div class="actions-row">
        <button class="m3-btn-tonal" type="button" data-copy="{esc_uri}">复制配对链接 (agylink://)</button>
        <a class="m3-btn-outline" href="{esc_uri}">直接唤起 App</a>
      </div>
    </section>

    <div class="stack">
      <section class="card">
        <span class="card-eyebrow">方式二 · 局域网快连</span>
        <h2>6 位数字配对码</h2>
        <p class="sub">在手机 App 输入任一服务器地址与下方 6 位数字即可自动换取访问令牌（每分钟限流 10 次）。</p>

        <div class="pin-row" aria-label="6 位配对码">{pin_digits_html}</div>

        <div class="actions-row">
          <button class="m3-btn-tonal" type="button" id="copyPinBtn" data-copy="{html_lib.escape(pin)}">复制 6 位配对码</button>
          <button class="m3-btn-outline" type="button" id="rotatePinBtn">刷新配对码</button>
        </div>

        <div class="addr-list">
          {''.join(addrs_html_parts)}
        </div>
      </section>

      <section class="card">
        <span class="card-eyebrow">通用安装包 · 可安全分享</span>
        <h2>安装 Android 客户端</h2>
        <p class="sub">安装包零个人隐私硬编码，可随时分享给好友，在各自电脑启动本服务即可独立配对。</p>
        <div class="apk-meta">
          <span class="apk-name">{esc_apk_name}</span>
          <span class="apk-badge">{html_lib.escape(apk_badge)}</span>
        </div>
        <a class="{apk_btn_cls}" href="/download-apk">{html_lib.escape(apk_btn_label)}</a>
      </section>
    </div>
  </main>

  <details class="adv">
    <summary>手动配置参数（高级 / 复制 Token 或配对 URI）</summary>
    <div class="adv-body">
      <div>访问令牌 Token（保存在本机 <code>mobile_config.json</code>）：</div>
      <code class="adv-code">{esc_token}</code>
      <div>完整 Deep-Link 配对 URI：</div>
      <code class="adv-code">{esc_uri}</code>
    </div>
  </details>

  <footer class="footer-links">
    <span>工作区：{html_lib.escape(WORKSPACE_ROOT.as_posix())}</span>
    <a href="/" target="_top">在浏览器打开 Web 工作台 →</a>
  </footer>
</div>
<div class="toast" id="toast">已复制</div>
<script>
const AUTH_TOKEN = {js_token};
const TUN_STATUS = {js_tun_status};
const toastEl = document.getElementById('toast');
let toastTimer = null;
function showToast(msg) {{
  toastEl.textContent = msg;
  toastEl.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.remove('show'), 2600);
}}
const themeBtn = document.getElementById('themeToggleBtn');
function syncThemeBtn() {{
  if (!themeBtn) return;
  const cur = document.documentElement.getAttribute('data-theme') || 'dark';
  themeBtn.textContent = cur === 'dark' ? '☾ 深色' : '☀ 浅色';
}}
syncThemeBtn();
if (themeBtn) {{
  themeBtn.addEventListener('click', () => {{
    const cur = document.documentElement.getAttribute('data-theme') || 'dark';
    const next = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try {{ localStorage.setItem('agylink_pair_theme', next); }} catch (_) {{}}
    syncThemeBtn();
  }});
}}
document.querySelectorAll('[data-copy]').forEach(btn => {{
  btn.addEventListener('click', async () => {{
    const val = btn.getAttribute('data-copy') || '';
    try {{
      await navigator.clipboard.writeText(val);
      showToast('已复制到剪贴板');
    }} catch (_) {{
      const ta = document.createElement('textarea');
      ta.value = val;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
      showToast('已复制到剪贴板');
    }}
  }});
}});
const rotateBtn = document.getElementById('rotatePinBtn');
if (rotateBtn) {{
  rotateBtn.addEventListener('click', async () => {{
    rotateBtn.disabled = true;
    try {{
      const res = await fetch('/api/pair/rotate', {{
        method: 'POST',
        headers: {{ 'Authorization': 'Bearer ' + AUTH_TOKEN }}
      }});
      const data = await res.json();
      if (data && data.ok && data.pin) {{
        const boxes = document.querySelectorAll('.pin-box');
        data.pin.split('').forEach((ch, idx) => {{ if (boxes[idx]) boxes[idx].textContent = ch; }});
        const copyBtn = document.getElementById('copyPinBtn');
        if (copyBtn) copyBtn.setAttribute('data-copy', data.pin);
        showToast('已刷新为新配对码：' + data.pin);
      }} else {{
        showToast('刷新失败');
      }}
    }} catch (_) {{
      showToast('网络错误');
    }} finally {{
      rotateBtn.disabled = false;
    }}
  }});
}}
const restartTunnelBtn = document.getElementById('restartTunnelBtn');
if (restartTunnelBtn) {{
  restartTunnelBtn.addEventListener('click', async () => {{
    restartTunnelBtn.disabled = true;
    restartTunnelBtn.textContent = '隧道重连中…';
    try {{
      const res = await fetch('/api/tunnel/restart', {{
        method: 'POST',
        headers: {{ 'Authorization': 'Bearer ' + AUTH_TOKEN }}
      }});
      const data = await res.json();
      const tun = data && data.tunnel ? data.tunnel : null;
      if (data && data.ok && tun && tun.url && tun.status === 'online') {{
        showToast('公网隧道已就绪，正在刷新二维码…');
        setTimeout(() => location.replace('/pair?ip=tunnel'), 400);
      }} else if (tun && tun.error) {{
        showToast(tun.error);
        restartTunnelBtn.disabled = false;
        restartTunnelBtn.textContent = '重连隧道';
      }} else if (tun && tun.status === 'disabled') {{
        showToast('公网隧道已关闭，请在 mobile_config.json 开启 tunnel_enabled');
        restartTunnelBtn.disabled = false;
        restartTunnelBtn.textContent = '重连隧道';
      }} else {{
        showToast('隧道重连中，请稍候刷新');
        restartTunnelBtn.disabled = false;
        restartTunnelBtn.textContent = '重连隧道';
      }}
    }} catch (_) {{
      showToast('请求失败');
      restartTunnelBtn.disabled = false;
      restartTunnelBtn.textContent = '重连隧道';
    }}
  }});
}}
if (TUN_STATUS === 'starting' || TUN_STATUS === 'reconnecting') {{
  setTimeout(() => location.reload(), 3500);
}}
</script>
</body>
</html>"""
    return web.Response(
        text=page_html,
        content_type="text/html",
        headers={
            "Cache-Control": "no-store",
            "Vary": "Origin",
            "X-Frame-Options": "SAMEORIGIN",
            "Content-Security-Policy": "frame-ancestors 'self'",
        },
    )


def _load_static_www_cached(p: pathlib.Path, mtime_ns: int, size: int, want_gzip: bool) -> tuple[bytes, bool]:
    """Load & optionally gzip-compress a static www/ text asset, cached in memory by (path, mtime_ns, size)."""
    key = (p.as_posix(), mtime_ns, size)
    raw_from_cache: bytes | None = None
    with _STATIC_GZIP_CACHE_LOCK:
        cached = _STATIC_GZIP_CACHE.get(key)
        if cached is not None:
            _STATIC_GZIP_CACHE.move_to_end(key)
            raw_b, gz_b = cached
            if want_gzip and gz_b is not None:
                return gz_b, True
            if not want_gzip:
                return raw_b, False
            raw_from_cache = raw_b

    if raw_from_cache is not None:
        gz_b = gzip.compress(raw_from_cache, compresslevel=6)
        with _STATIC_GZIP_CACHE_LOCK:
            _STATIC_GZIP_CACHE[key] = (raw_from_cache, gz_b)
            _STATIC_GZIP_CACHE.move_to_end(key)
        return gz_b, True

    raw_b = p.read_bytes()
    gz_b: bytes | None = gzip.compress(raw_b, compresslevel=6) if (want_gzip and len(raw_b) >= 1024) else None
    with _STATIC_GZIP_CACHE_LOCK:
        _STATIC_GZIP_CACHE[key] = (raw_b, gz_b)
        _STATIC_GZIP_CACHE.move_to_end(key)
        while len(_STATIC_GZIP_CACHE) > _STATIC_GZIP_CACHE_MAX:
            _STATIC_GZIP_CACHE.popitem(last=False)
    if want_gzip and gz_b is not None:
        return gz_b, True
    return raw_b, False


async def handle_static_www(request: web.Request) -> web.StreamResponse:
    raw_path = str(request.path or "")
    raw_url_path = str(request.raw_path or "")
    raw_url_path_only = raw_url_path.split("?", 1)[0]
    raw_url_low = raw_url_path_only.lower()
    unquoted_raw_path = urllib.parse.unquote(raw_url_path_only)
    # Reject raw or percent-encoded path traversal BEFORE aiohttp/yarl normalization or WWW_DIR join
    if (
        "%2e%2e" in raw_url_low
        or any(seg == ".." for seg in re.split(r"[/\\]+", raw_url_path_only))
        or any(seg == ".." for seg in re.split(r"[/\\]+", unquoted_raw_path))
    ):
        return web.Response(status=403, text="forbidden")
    # Reject UNC/backslash/traversal/drive tricks BEFORE joining with WWW_DIR or calling .resolve()
    if (
        raw_path.startswith(("//", "/\\"))
        or "\\" in raw_path
        or "%5c" in raw_url_low
        or "%2f%2f" in raw_url_low
    ):
        return web.Response(status=403, text="forbidden")
    name = raw_path.lstrip("/") or "index.html"
    if _has_unsafe_raw_path(name, allow_absolute=False):
        return web.Response(status=403, text="forbidden")
    www_root = WWW_DIR.resolve()
    try:
        p = (www_root / name).resolve()
    except (OSError, ValueError):
        return web.Response(status=403, text="forbidden")
    if not p.is_relative_to(www_root):
        return web.Response(status=403, text="forbidden")
    if not p.is_file():
        return web.Response(status=404, text="not found")
    try:
        st = p.stat()
    except OSError:
        return web.Response(status=404, text="not found")

    ext = p.suffix.lower()
    rev = f"{st.st_mtime_ns:x}-{st.st_size:x}"
    etag = f'W/"{rev}"'
    is_mutable_text = ext in (".html", ".htm", ".css", ".js", ".mjs", ".json", ".webmanifest")
    cache_ctrl = "no-cache" if is_mutable_text else "public, max-age=3600"
    common_hdrs = {
        "ETag": etag,
        "Cache-Control": cache_ctrl,
        "Vary": "Accept-Encoding",
    }
    if _etag_matches(request.headers.get("If-None-Match", ""), rev):
        return web.Response(status=304, headers=common_hdrs)

    accept_enc = str(request.headers.get("Accept-Encoding") or "").lower()
    if ext in _STATIC_COMPRESSIBLE_EXTS and st.st_size <= 4 * 1024 * 1024:
        want_gzip = ("gzip" in accept_enc) and st.st_size >= 1024
        body_b, is_gz = await asyncio.to_thread(_load_static_www_cached, p, st.st_mtime_ns, st.st_size, want_gzip)
        if p.name.lower() == "manifest.json":
            ct = "application/manifest+json"
        elif ext in (".js", ".mjs"):
            ct = "application/javascript"
        elif ext == ".css":
            ct = "text/css"
        elif ext in (".html", ".htm"):
            ct = "text/html"
        elif ext == ".json":
            ct = "application/json"
        elif ext == ".svg":
            ct = "image/svg+xml"
        else:
            ct = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        out_hdrs = dict(common_hdrs)
        if is_gz:
            out_hdrs["Content-Encoding"] = "gzip"
        return web.Response(body=body_b, content_type=ct, charset="utf-8", headers=out_hdrs)

    resp = web.FileResponse(p)
    if p.name.lower() == "manifest.json":
        resp.headers["Content-Type"] = "application/manifest+json; charset=utf-8"
    elif ext in (".js", ".mjs"):
        resp.headers["Content-Type"] = "application/javascript; charset=utf-8"
    elif ext == ".css":
        resp.headers["Content-Type"] = "text/css; charset=utf-8"
    for hk, hv in common_hdrs.items():
        resp.headers[hk] = hv
    return resp


def _has_visible_transcript_delta(tf_str: str, prev_size: int, cur_size: int) -> bool:
    """Return False only when newly appended JSONL lines are strictly internal EPHEMERAL_MESSAGE/CHECKPOINT entries."""
    if prev_size <= 0 or cur_size <= prev_size or (cur_size - prev_size) > 524288:
        return True
    try:
        with open(tf_str, "rb") as fh:
            fh.seek(prev_size)
            raw = fh.read(cur_size - prev_size)
    except OSError:
        return True
    text = raw.decode("utf-8", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    for ln in lines:
        try:
            obj = json.loads(ln)
        except Exception:
            return True
        if not isinstance(obj, dict):
            return True
        if str(obj.get("type") or "") not in ("EPHEMERAL_MESSAGE", "CHECKPOINT"):
            return True
    return False


def _slice_has_user_explicit(tf_str: str, offset: int) -> bool:
    """Check whether bytes from `offset` to EOF contain a USER_EXPLICIT USER_INPUT step."""
    try:
        with open(tf_str, "rb") as fh:
            if offset > 0:
                fh.seek(offset)
            raw = fh.read()
    except OSError:
        return False
    if b"USER_EXPLICIT" not in raw or b"USER_INPUT" not in raw:
        return False
    for ln in raw.decode("utf-8", errors="replace").splitlines():
        if "USER_EXPLICIT" in ln and "USER_INPUT" in ln:
            try:
                o = json.loads(ln)
                if isinstance(o, dict) and o.get("type") == "USER_INPUT" and o.get("source") == "USER_EXPLICIT":
                    return True
            except Exception:
                continue
    return False


def _collect_tracked_cli_watch_state(
    cfg: dict[str, Any] | None = None,
) -> tuple[set[str], dict[str, str], dict[str, str], dict[str, str]]:
    """Collect tracked CLI_BRAIN CIDs (O(tracked), avoiding full scandir of thousands of worker dirs).

    Returns `(tracked_cli_cids, aliases_desk_to_cli, cli_to_desktop_parent, active_run_id_by_cid)`.
    """
    eff_cfg = cfg if isinstance(cfg, dict) else load_or_create_config()
    raw_aliases = eff_cfg.get("desktop_to_cli_alias") or {}
    aliases_desk_to_cli: dict[str, str] = {}
    cli_to_desktop_parent: dict[str, str] = {}
    tracked_cli_cids: set[str] = set()
    active_run_id_by_cid: dict[str, str] = {}

    for d_raw, c_raw in raw_aliases.items():
        d_s = str(d_raw or "").strip()
        c_s = str(c_raw or "").strip()
        if d_s and c_s and _is_valid_cid(c_s):
            aliases_desk_to_cli[d_s] = c_s
            tracked_cli_cids.add(c_s)
            if _is_valid_cid(d_s) and d_s != c_s:
                cli_to_desktop_parent[c_s] = d_s

    for mc in (eff_cfg.get("mobile_own_cids") or []):
        m_s = str(mc or "").strip()
        if m_s and _is_valid_cid(m_s):
            tracked_cli_cids.add(m_s)

    try:
        for qc in get_qq_dm_cids():
            q_s = str(qc or "").strip()
            if q_s and _is_valid_cid(q_s):
                tracked_cli_cids.add(q_s)
    except Exception:
        pass

    with _ACTIVE_RUNS_LOCK:
        for k, rec in _ACTIVE_RUNS.items():
            if not isinstance(rec, dict) or not rec.get("running"):
                continue
            rid = str(rec.get("run_id") or "").strip()
            cli_c = str(rec.get("cid") or "").strip()
            disp_c = str(rec.get("display_cid") or cli_c or k or "").strip()
            if cli_c and _is_valid_cid(cli_c):
                tracked_cli_cids.add(cli_c)
                if rid:
                    active_run_id_by_cid[cli_c] = rid
            if disp_c and _is_valid_cid(disp_c):
                if rid:
                    active_run_id_by_cid[disp_c] = rid
            if cli_c and disp_c and cli_c != disp_c and _is_valid_cid(cli_c) and _is_valid_cid(disp_c):
                cli_to_desktop_parent.setdefault(cli_c, disp_c)

    return tracked_cli_cids, aliases_desk_to_cli, cli_to_desktop_parent, active_run_id_by_cid


class _TranscriptWatchTracker:
    """Stat-incremental watcher across DESKTOP_BRAIN, tracked CLI_BRAIN CIDs, and DEEPSEEK_BRAIN."""

    def __init__(self) -> None:
        self.last_sigs: dict[tuple[str, str], tuple[int, int]] = {}
        self.known_real_chats: set[tuple[str, str]] = set()
        self.known_swarm_workers: dict[tuple[str, str], int] = {}

    def _seed_root_scandir(self, root: pathlib.Path, src_tag: str) -> None:
        if not root.is_dir():
            return
        try:
            with os.scandir(root) as it:
                for e in it:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                    tf_str = os.path.join(e.path, ".system_generated", "logs", "transcript.jsonl")
                    try:
                        st = os.stat(tf_str)
                        if st.st_size > 0:
                            self.last_sigs[(src_tag, e.name)] = (st.st_mtime_ns, st.st_size)
                    except OSError:
                        continue
        except Exception:
            pass

    def seed(self) -> None:
        self._seed_root_scandir(DESKTOP_BRAIN, "desktop")
        self._seed_root_scandir(DEEPSEEK_BRAIN, "deepseek")
        if CLI_BRAIN.is_dir():
            tracked_cli_cids, _, _, _ = _collect_tracked_cli_watch_state()
            for cid in tracked_cli_cids:
                tf_str = os.path.join(str(CLI_BRAIN), cid, ".system_generated", "logs", "transcript.jsonl")
                try:
                    st = os.stat(tf_str)
                    if st.st_size > 0:
                        self.last_sigs[("mobile", cid)] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    continue

    def _check_transcript_entry(
        self,
        src_tag: str,
        cid: str,
        tf_str: str,
        now_ts: float,
        *,
        skip_worker_filter: bool = False,
    ) -> int | None:
        try:
            st = os.stat(tf_str)
        except OSError:
            return None
        if st.st_size <= 0 or (now_ts - st.st_mtime > 300.0):
            return None
        key = (src_tag, cid)
        sig = (st.st_mtime_ns, st.st_size)
        prev = self.last_sigs.get(key)
        if prev == sig:
            return None
        prev_size = prev[1] if prev is not None else 0
        self.last_sigs[key] = sig
        if not skip_worker_filter and key not in self.known_real_chats:
            sw_off = self.known_swarm_workers.get(key)
            if sw_off is not None and st.st_size >= sw_off:
                if not _slice_has_user_explicit(tf_str, sw_off):
                    self.known_swarm_workers[key] = st.st_size
                    return None
                self.known_swarm_workers.pop(key, None)
                self.known_real_chats.add(key)
            else:
                if _is_swarm_worker_file(pathlib.Path(tf_str)):
                    self.known_swarm_workers[key] = st.st_size
                    return None
                self.known_swarm_workers.pop(key, None)
                self.known_real_chats.add(key)
        if prev is not None and not _has_visible_transcript_delta(tf_str, prev_size, st.st_size):
            return None
        return st.st_mtime_ns

    def scan_changes(self, now_ts: float) -> list[dict[str, Any]]:
        cfg = load_or_create_config()
        tracked_cli_cids, aliases_desk_to_cli, cli_to_desktop_parent, active_run_id_by_cid = (
            _collect_tracked_cli_watch_state(cfg)
        )
        raw_events: list[tuple[int, dict[str, Any]]] = []

        # 1. Desktop IDE conversations (DESKTOP_BRAIN)
        if DESKTOP_BRAIN.is_dir():
            try:
                with os.scandir(DESKTOP_BRAIN) as it:
                    for e in it:
                        if not e.is_dir(follow_symlinks=False):
                            continue
                        tf_str = os.path.join(e.path, ".system_generated", "logs", "transcript.jsonl")
                        mt_ns = self._check_transcript_entry("desktop", e.name, tf_str, now_ts)
                        if mt_ns is None:
                            continue
                        aliased_cid = aliases_desk_to_cli.get(e.name, "")
                        ar_id = active_run_id_by_cid.get(e.name) or (aliased_cid and active_run_id_by_cid.get(aliased_cid)) or ""
                        ev: dict[str, Any] = {
                            "type": "desktop_update",
                            "conversation_id": e.name,
                            "source": "desktop",
                            "ts": now_ts,
                        }
                        if aliased_cid:
                            ev["aliased_cid"] = aliased_cid
                        if ar_id:
                            ev["active_run_id"] = ar_id
                        raw_events.append((mt_ns, ev))
            except Exception:
                pass

        # 2. Tracked Mobile / Swarm / Aliased CLI conversations (CLI_BRAIN)
        if CLI_BRAIN.is_dir() and tracked_cli_cids:
            cli_root_str = str(CLI_BRAIN)
            for cid in tracked_cli_cids:
                tf_str = os.path.join(cli_root_str, cid, ".system_generated", "logs", "transcript.jsonl")
                is_known_live_or_aliased = (cid in active_run_id_by_cid) or (cid in cli_to_desktop_parent)
                mt_ns = self._check_transcript_entry(
                    "mobile",
                    cid,
                    tf_str,
                    now_ts,
                    skip_worker_filter=is_known_live_or_aliased,
                )
                if mt_ns is None:
                    continue
                parent_desk = cli_to_desktop_parent.get(cid, "")
                canon_cid = parent_desk or cid
                ar_id = active_run_id_by_cid.get(cid) or active_run_id_by_cid.get(canon_cid) or ""
                ev = {
                    "type": "desktop_update",
                    "conversation_id": canon_cid,
                    "source": "mobile",
                    "ts": now_ts,
                }
                if parent_desk:
                    ev["aliased_cid"] = cid
                if ar_id:
                    ev["active_run_id"] = ar_id
                raw_events.append((mt_ns, ev))

        # 3. Standalone & mixed DeepSeek conversations (DEEPSEEK_BRAIN)
        if DEEPSEEK_BRAIN.is_dir():
            try:
                with os.scandir(DEEPSEEK_BRAIN) as it:
                    for e in it:
                        if not e.is_dir(follow_symlinks=False):
                            continue
                        tf_str = os.path.join(e.path, ".system_generated", "logs", "transcript.jsonl")
                        mt_ns = self._check_transcript_entry("deepseek", e.name, tf_str, now_ts, skip_worker_filter=True)
                        if mt_ns is None:
                            continue
                        parent_desk = cli_to_desktop_parent.get(e.name, "")
                        canon_cid = parent_desk or e.name
                        ar_id = active_run_id_by_cid.get(e.name) or active_run_id_by_cid.get(canon_cid) or ""
                        ev = {
                            "type": "desktop_update",
                            "conversation_id": canon_cid,
                            "source": "deepseek",
                            "ts": now_ts,
                        }
                        if parent_desk:
                            ev["aliased_cid"] = e.name
                        if ar_id:
                            ev["active_run_id"] = ar_id
                        raw_events.append((mt_ns, ev))
            except Exception:
                pass

        raw_events.sort(key=lambda item: item[0], reverse=True)
        dedup_out: list[dict[str, Any]] = []
        seen_canon: set[str] = set()
        for _, ev in raw_events:
            cc = str(ev.get("conversation_id") or "")
            if not cc or cc in seen_canon:
                continue
            seen_canon.add(cc)
            dedup_out.append(ev)
            if len(dedup_out) >= 8:
                break
        return dedup_out


async def _desktop_transcript_push_loop(_app: web.Application) -> None:
    """Broadcast real-time `desktop_update` pings whenever any Desktop, tracked CLI/Swarm, or DeepSeek transcript changes visibly."""
    tracker = _TranscriptWatchTracker()
    await asyncio.to_thread(tracker.seed)

    while True:
        await asyncio.sleep(2.0)
        if not _WS_CLIENTS:
            continue
        try:
            now = time.time()
            events = await asyncio.to_thread(tracker.scan_changes, now)
            for payload in events:
                _broadcast_ws(payload)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass


async def _tunnel_health_watchdog_loop(_app: web.Application) -> None:
    """Detect zombie cloudflared processes (owned or reused, readyConnections==0, 530/1033, sleep/wake) and auto-heal."""
    tick = 0
    last_wall_ts = time.time()
    while True:
        await asyncio.sleep(15.0)
        tick += 1
        try:
            now = time.time()
            wake_jump = (now - last_wall_ts) > 45.0
            last_wall_ts = now
            if wake_jump:
                await asyncio.sleep(3.0)
                now = time.time()

            with _TUNNEL_LOCK:
                enabled = bool(_TUNNEL_STATE.get("enabled"))
                status = str(_TUNNEL_STATE.get("status") or "disabled")
                t_mode = str(_TUNNEL_STATE.get("mode") or "quick")
                proc = _TUNNEL_STATE.get("proc")
                ext_pid = int(_TUNNEL_STATE.get("external_pid") or 0)
                m_port = int(_TUNNEL_STATE.get("metrics_port") or 0)
                cur_url = str(_TUNNEL_STATE.get("url") or "")
                started_at = float(_TUNNEL_STATE.get("started_at") or 0.0)
                last_heal_at = float(_TUNNEL_STATE.get("last_heal_at") or 0.0)
            if not enabled or status in ("disabled", "missing"):
                continue
            if proc is not None and proc.poll() is not None:
                continue
            if proc is None and not cur_url and ext_pid <= 0:
                continue
            if proc is None and m_port <= 0:
                d_pid, d_mport = await asyncio.to_thread(_discover_running_cloudflared)
                if d_pid > 0 or d_mport > 0:
                    with _TUNNEL_LOCK:
                        if _TUNNEL_STATE.get("proc") is None:
                            if d_pid > 0:
                                _TUNNEL_STATE["external_pid"] = d_pid
                                ext_pid = d_pid
                            if d_mport > 0:
                                _TUNNEL_STATE["metrics_port"] = d_mport
                                m_port = d_mport

            # Startup grace period so fresh cloudflared has time to establish edge HTTP/2 connections
            if proc is not None and (now - started_at) < 25.0 and not wake_jump:
                continue

            if m_port > 0:
                ok, ready_cnt = await asyncio.to_thread(_probe_cloudflared_ready, m_port)
            else:
                ok, ready_cnt = (True, 0)
            fail_reason = ""
            if m_port > 0 and not ok:
                fail_reason = "readyConnections=0"
            elif cur_url and (wake_jump or (now - started_at) >= 45.0) and (wake_jump or tick % 3 == 0 or status == "reconnecting" or m_port <= 0):
                pub_ok, pub_reason = await asyncio.to_thread(_probe_tunnel_public_health, cur_url, m_port)
                if not pub_ok:
                    # When local /ready confirms active edge connections, only treat definitive HTTP 530
                    # (dead tunnel route) as fatal; ignore transient PC-side outbound proxy/TLS blips.
                    is_definitive_dead = pub_reason.startswith("HTTP 530")
                    if m_port <= 0 or ready_cnt <= 0 or is_definitive_dead:
                        ok = False
                        fail_reason = pub_reason or "公网边缘 530/1033"

            need_heal_proc = None
            need_heal_ext_pid = 0
            need_restart_owned = False
            broadcast_snap = False
            with _TUNNEL_LOCK:
                if _TUNNEL_STATE.get("proc") is not proc:
                    continue
                if ok:
                    prev_status = str(_TUNNEL_STATE.get("status") or "")
                    if m_port > 0:
                        _TUNNEL_STATE["ready_connections"] = ready_cnt
                    _TUNNEL_STATE["unhealthy_streak"] = 0
                    _TUNNEL_STATE["last_healthy_at"] = now
                    if prev_status == "reconnecting" and _TUNNEL_STATE.get("url"):
                        _TUNNEL_STATE["status"] = "online"
                        _TUNNEL_STATE["error"] = ""
                        broadcast_snap = True
                else:
                    streak = int(_TUNNEL_STATE.get("unhealthy_streak") or 0) + 1
                    _TUNNEL_STATE["unhealthy_streak"] = streak
                    if fail_reason == "readyConnections=0":
                        _TUNNEL_STATE["ready_connections"] = 0
                    # Quick tunnels rotate hostname on restart, so require stronger confirmation before healing
                    if t_mode == "quick":
                        heal_threshold = 2 if wake_jump else (3 if fail_reason.startswith("HTTP 530") else 4)
                    else:
                        heal_threshold = 1 if wake_jump else (2 if fail_reason.startswith("HTTP 530") else 3)
                    if streak == 1 and _TUNNEL_STATE.get("status") == "online" and heal_threshold > 1:
                        _TUNNEL_STATE["status"] = "reconnecting"
                        _TUNNEL_STATE["error"] = f"检测到公网隧道异常（{fail_reason}），正在自愈重连…"
                        broadcast_snap = True
                    elif streak >= heal_threshold and (wake_jump or (now - last_heal_at) >= 90.0):
                        _TUNNEL_STATE["unhealthy_streak"] = 0
                        _TUNNEL_STATE["last_heal_at"] = now
                        _TUNNEL_STATE["auto_heals"] = int(_TUNNEL_STATE.get("auto_heals") or 0) + 1
                        _TUNNEL_STATE["status"] = "reconnecting"
                        _TUNNEL_STATE["error"] = f"僵尸隧道（{fail_reason}）已触发自动自愈，正在重新建连…"
                        if proc is not None:
                            need_heal_proc = proc
                        else:
                            need_heal_ext_pid = ext_pid
                            need_restart_owned = True
                        broadcast_snap = True

            if need_heal_proc is not None:
                print(f"[{APP_NAME}] Zombie cloudflared detected ({fail_reason}, wake={wake_jump}), auto-healing...", flush=True)
                try:
                    need_heal_proc.terminate()
                except Exception:
                    pass
            elif need_restart_owned:
                print(f"[{APP_NAME}] Zombie reused cloudflared (pid={need_heal_ext_pid}, reason={fail_reason}, wake={wake_jump}), taking ownership & restarting...", flush=True)
                if need_heal_ext_pid > 0:
                    await asyncio.to_thread(_kill_pid, need_heal_ext_pid)
                await asyncio.to_thread(start_cloudflared_tunnel, 10.0, False)
                broadcast_snap = True
            if broadcast_snap:
                _broadcast_ws({"type": "tunnel_status", "tunnel": get_tunnel_snapshot(), "ts": now})
        except asyncio.CancelledError:
            raise
        except Exception:
            pass


async def _autostart_offload_daemon_bg() -> None:
    """Non-blocking startup task: auto-launch local Offload daemon (18796) if installed and offline."""
    if str(os.environ.get("AGY_AUTOSTART_OFFLOAD", "1")).strip().lower() in ("0", "false", "no", "off"):
        return

    def _safe_log(msg: str) -> None:
        try:
            print(msg, flush=True)
        except Exception:
            pass

    loop = asyncio.get_running_loop()
    try:
        installed = await loop.run_in_executor(None, _detect_offload_installed)
        if not installed:
            return
        online = await loop.run_in_executor(None, _probe_offload_health_once, 1.2)
        if online:
            _safe_log(f"[{APP_NAME}] Offload daemon (18796) already online.")
            return
        st_code, data = await loop.run_in_executor(None, _start_offload_daemon_sync, 10.0)
        if 200 <= st_code < 300 and isinstance(data, dict) and data.get("ok"):
            _safe_log(f"[{APP_NAME}] Offload daemon (18796) auto-started: {data.get('detail', 'ok')}")
        else:
            detail = (
                data.get("detail") or data.get("error")
                if isinstance(data, dict)
                else f"HTTP {st_code}"
            )
            _safe_log(f"[{APP_NAME}] Offload daemon auto-start skipped/failed: {detail}")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        _safe_log(f"[{APP_NAME}] Offload daemon auto-start error: {exc}")


async def _on_startup(app: web.Application) -> None:
    global _LOOP
    _LOOP = asyncio.get_running_loop()
    get_pair_pin()
    _trigger_local_bridge_bg_refresh(2.5)
    _trigger_offload_bg_refresh(1.5)
    app["desktop_watch_task"] = asyncio.create_task(_desktop_transcript_push_loop(app))
    app["tunnel_watchdog_task"] = asyncio.create_task(_tunnel_health_watchdog_loop(app))
    if str(os.environ.get("AGY_AUTOSTART_OFFLOAD", "1")).strip().lower() not in ("0", "false", "no", "off"):
        app["offload_autostart_task"] = asyncio.create_task(_autostart_offload_daemon_bg())


async def _on_cleanup(app: web.Application) -> None:
    _stop_cloudflared_tunnel()
    for key in ("desktop_watch_task", "tunnel_watchdog_task", "offload_autostart_task"):
        t = app.get(key)
        if t:
            t.cancel()
    with _ACTIVE_RUNS_LOCK:
        for rec in list(_ACTIVE_RUNS.values()):
            for pk in ("proc", "acp_proc", "dsh_proc"):
                p = rec.get(pk)
                if p is not None and p.poll() is None:
                    try:
                        p.terminate()
                    except Exception:
                        pass


def create_app() -> web.Application:
    app = web.Application(middlewares=[cors_and_auth_middleware], client_max_size=64 * 1024 * 1024)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)

    app.router.add_get("/health", handle_health)
    app.router.add_get("/pair", handle_pair_page)
    app.router.add_get("/download-apk", handle_download_apk)
    app.router.add_get("/download/apk", handle_download_apk)
    app.router.add_get("/ws", handle_ws)

    app.router.add_post("/api/pair/claim", handle_pair_claim)
    app.router.add_post("/api/pair/rotate", handle_pair_rotate)
    app.router.add_post("/api/tunnel/restart", handle_tunnel_restart)
    app.router.add_get("/api/pair-info", handle_pair_info)
    app.router.add_get("/api/local-auth", handle_local_auth)

    app.router.add_get("/api/server-info", handle_server_info)
    app.router.add_get("/api/app-update", handle_app_update)
    app.router.add_post("/api/settings/permission-mode", handle_set_permission_mode)
    app.router.add_post("/api/settings/orchestrator", handle_set_orchestrator_config)
    app.router.add_get("/api/models", handle_models)
    app.router.add_get("/api/conversations", handle_conversations)
    app.router.add_get("/api/conversations/{cid}", handle_conversation_detail)
    app.router.add_delete("/api/conversations/{cid}", handle_conversation_delete)
    app.router.add_post("/api/conversations/{cid}/meta", handle_conversation_meta)
    app.router.add_get("/api/conversations/{cid}/context", handle_conversation_context)
    app.router.add_get("/api/conversations/{cid}/swarm", handle_conversation_swarm)
    app.router.add_post("/api/conversations/{cid}/revert", handle_conversation_revert)
    app.router.add_post("/api/chat/send", handle_chat_send)
    app.router.add_post("/api/chat/interaction/{interaction_id}/respond", handle_chat_interaction_respond)
    app.router.add_get("/api/chat/queue/{cid}", handle_chat_queue_get)
    app.router.add_post("/api/chat/queue/{cid}/resume", handle_chat_queue_resume)
    app.router.add_put("/api/chat/queue/{cid}/{item_id}", handle_chat_queue_update)
    app.router.add_patch("/api/chat/queue/{cid}/{item_id}", handle_chat_queue_update)
    app.router.add_delete("/api/chat/queue/{cid}/{item_id}", handle_chat_queue_delete)
    app.router.add_post("/api/chat/queue/{cid}/{item_id}/interrupt", handle_chat_queue_interrupt)
    app.router.add_post("/api/chat/cancel/{cid}", handle_chat_cancel)
    app.router.add_post("/api/upload", handle_upload)
    app.router.add_get("/api/files", handle_files_list)
    app.router.add_get("/api/files/preview", handle_file_preview)
    app.router.add_get("/api/files/download", handle_file_download)
    app.router.add_post("/api/files/reveal", handle_file_reveal)
    app.router.add_post("/api/files/open", handle_file_open)
    app.router.add_post("/api/translate", handle_translate)
    app.router.add_get("/api/usage", handle_usage)
    app.router.add_get("/api/qqbot/status", handle_qqbot_status)
    app.router.add_post("/api/qqbot/switch-model", handle_qqbot_switch)
    app.router.add_get("/api/qqbot/qrcode", handle_qqbot_qrcode)
    app.router.add_post("/api/qqbot/napcat/start", handle_qqbot_napcat_start)
    app.router.add_post("/api/qqbot/napcat/stop", handle_qqbot_napcat_stop)
    app.router.add_get("/api/qqbot/config", handle_qqbot_config_get)
    app.router.add_post("/api/qqbot/config", handle_qqbot_config_post)
    app.router.add_get("/api/qqbot/google-accounts", handle_qqbot_google_accounts_get)
    app.router.add_post("/api/qqbot/google-accounts", handle_qqbot_google_accounts_post)
    app.router.add_get("/api/qqbot/storage", handle_qqbot_storage_get)
    app.router.add_post("/api/qqbot/storage", handle_qqbot_storage_post)
    app.router.add_post("/api/qqbot/test-model", handle_qqbot_test_model)

    app.router.add_get("/api/offload/status", handle_offload_status)
    app.router.add_post("/api/offload/start", handle_offload_start)
    app.router.add_post("/api/offload/config", handle_offload_config_post)
    app.router.add_get("/api/offload/tasks", handle_offload_tasks_list)
    app.router.add_get("/api/offload/tasks/{task_id}", handle_offload_task_detail)
    app.router.add_post("/api/offload/dispatch", handle_offload_dispatch)
    app.router.add_post("/api/offload/tasks/{task_id}/cancel", handle_offload_task_cancel)
    app.router.add_post("/api/offload/browser/open-login", handle_offload_browser_open_login)
    app.router.add_post("/api/offload/browser/finish-login", handle_offload_browser_finish_login)
    app.router.add_post("/api/offload/browser/check", handle_offload_browser_check)
    app.router.add_post("/api/offload/browser/close", handle_offload_browser_close)
    app.router.add_get("/api/offload/stats", handle_offload_stats)
    app.router.add_get("/api/offload/archives", handle_offload_archives_list)
    app.router.add_post("/api/offload/archives/delete-remote", handle_offload_archives_delete_remote)
    app.router.add_post("/api/offload/archives/delete-local", handle_offload_archives_delete_local)
    app.router.add_get("/api/offload/archives/{task_id}", handle_offload_archive_detail)

    app.router.add_get("/", handle_static_www)
    app.router.add_get("/{tail:.*}", handle_static_www)
    return app


if __name__ == "__main__":
    cfg = load_or_create_config()
    pin = init_or_rotate_pair_pin()
    tun_snap = start_cloudflared_tunnel(wait_sec=10.0)
    lans = detect_connect_endpoints()
    lan_only = [ep for ep in lans if ep.get("kind") != "tunnel"]
    lan_url = lan_only[0]["url"] if lan_only else f"http://127.0.0.1:{PORT}"
    pair_url = f"http://127.0.0.1:{PORT}/pair"
    print(f"[{APP_NAME}] Listening on http://{HOST}:{PORT}", flush=True)
    print(f"[{APP_NAME}] Workspace : {WORKSPACE_ROOT.as_posix()}", flush=True)
    print(f"[{APP_NAME}] agy CLI   : {_find_agy_bin() or 'NOT FOUND'}", flush=True)
    if tun_snap.get("url"):
        print(f"[{APP_NAME}] Public URL: {tun_snap['url']} (Zero-VPN Cloudflare Tunnel)", flush=True)
    else:
        print(f"[{APP_NAME}] Tunnel    : {tun_snap.get('status')} {tun_snap.get('error', '')}", flush=True)
    print(f"[{APP_NAME}] LAN URL   : {lan_url}", flush=True)
    print(f"[{APP_NAME}] Pair URL  : {pair_url} (Localhost only)", flush=True)
    print(f"[{APP_NAME}] Pair PIN  : {pin}", flush=True)
    print(f"[{APP_NAME}] Token     : {_mask_token(str(cfg.get('token') or ''))}", flush=True)
    web.run_app(create_app(), host=HOST, port=PORT, print=None)
