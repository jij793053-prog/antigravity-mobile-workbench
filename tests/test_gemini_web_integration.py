#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Integration tests for GeminiMcpBridge mounting & `gemini-web:*` provider in agy_mobile_server.py."""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from typing import Any
from unittest import mock

from aiohttp import WSMsgType
from aiohttp.test_utils import AioHTTPTestCase

PROJECT_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import agy_mobile_server as srv
from gemini_mcp_server import GeminiMcpBridge

SCRATCH_TEST_BASE = (
    PROJECT_DIR.parent.parent / "scratch" / "agy_mobile_tests"
    if (PROJECT_DIR.parent.name.lower() == "projects" and (PROJECT_DIR.parent.parent / "scratch").is_dir())
    else pathlib.Path(tempfile.gettempdir()) / "agy_mobile_tests"
)


class GeminiWebPureUnitTests(unittest.TestCase):
    """Pure unit tests for model ID parsing, Task/Auto guardrails, and public base URL classification."""

    def test_parse_gemini_web_model_valid_and_guardrails(self) -> None:
        t_neon = srv._parse_gemini_web_model("gemini-web:task:4-neon")
        self.assertIsNotNone(t_neon)
        assert t_neon is not None
        self.assertEqual(t_neon["id"], "gemini-web:task:4-neon")
        self.assertEqual(t_neon["mode"], "task")
        self.assertEqual(t_neon["model_slug"], "4-neon")
        self.assertEqual(t_neon["model_name"], "4 Neon")
        self.assertEqual(t_neon["thinking_level"], "")
        self.assertFalse(t_neon["chat_warning"])

        # Task mode strictly forbids Auto and thinking_level -> auto-fallback to 4 Neon & clear thinking
        t_auto = srv._parse_gemini_web_model("gemini-web:task:auto")
        self.assertIsNotNone(t_auto)
        assert t_auto is not None
        self.assertEqual(t_auto["id"], "gemini-web:task:4-neon")
        self.assertEqual(t_auto["model_slug"], "4-neon")
        self.assertEqual(t_auto["model_name"], "4 Neon")
        self.assertEqual(t_auto["thinking_level"], "")

        t_auto_hi = srv._parse_gemini_web_model("gemini-web:task:auto:high")
        self.assertIsNotNone(t_auto_hi)
        assert t_auto_hi is not None
        self.assertEqual(t_auto_hi["id"], "gemini-web:task:4-neon")
        self.assertEqual(t_auto_hi["model_name"], "4 Neon")
        self.assertEqual(t_auto_hi["thinking_level"], "")

        t_carb_hi = srv._parse_gemini_web_model("gemini-web:task:4-carbon:high")
        self.assertIsNotNone(t_carb_hi)
        assert t_carb_hi is not None
        self.assertEqual(t_carb_hi["id"], "gemini-web:task:4-carbon")
        self.assertEqual(t_carb_hi["model_name"], "4 Carbon")
        self.assertEqual(t_carb_hi["thinking_level"], "")

        # Chat mode preserves auto, thinking_level, and chat_warning on 4-neon
        c_hydro = srv._parse_gemini_web_model("gemini-web:chat:4-hydrogen:medium")
        self.assertIsNotNone(c_hydro)
        assert c_hydro is not None
        self.assertEqual(c_hydro["id"], "gemini-web:chat:4-hydrogen:medium")
        self.assertEqual(c_hydro["mode"], "chat")
        self.assertEqual(c_hydro["model_name"], "4 Hydrogen")
        self.assertEqual(c_hydro["thinking_level"], "medium")
        self.assertFalse(c_hydro["chat_warning"])

        c_auto = srv._parse_gemini_web_model("gemini-web:chat:auto:high")
        self.assertIsNotNone(c_auto)
        assert c_auto is not None
        self.assertEqual(c_auto["id"], "gemini-web:chat:auto:high")
        self.assertEqual(c_auto["model_name"], "Auto")
        self.assertEqual(c_auto["thinking_level"], "high")

        c_neon = srv._parse_gemini_web_model("gemini-web:chat:4-neon:low")
        self.assertIsNotNone(c_neon)
        assert c_neon is not None
        self.assertTrue(c_neon["chat_warning"])
        self.assertEqual(c_neon["thinking_level"], "low")

    def test_parse_gemini_web_model_invalid(self) -> None:
        for bad in (
            "",
            "gemini-4-neon-medium",
            "gemini-web:",
            "gemini-web:task",
            "gemini-web:invalid:4-neon",
            "gemini-web:task:unknown-slug",
            "gemini-web:chat:4-hydrogen:ultra",
            "gemini-web:chat:4-neon:low:extra",
        ):
            self.assertIsNone(srv._parse_gemini_web_model(bad), f"expected None for {bad!r}")
        self.assertFalse(srv._is_valid_model_id("gemini-web:invalid:4-neon"))
        self.assertFalse(srv._is_valid_model_id("gemini-web:chat:4-hydrogen:ultra"))
        self.assertTrue(srv._is_valid_model_id("gemini-web:task:4-neon"))
        self.assertTrue(srv._is_valid_model_id("gemini-web:chat:auto:medium"))
        # Excluded from Antigravity quota/cost accounting
        self.assertFalse(srv._is_antigravity_usage_model("gemini-web:task:4-neon"))
        self.assertEqual(srv._calc_aligned_step_metrics("gemini-web:task:4-neon", 1000, 0, 500), (0.0, 0.0, 0.0, 0.0))

    def test_get_mcp_public_base_url_is_fixed_rules(self) -> None:
        # 1. Tailscale Funnel -> is_fixed=True
        with mock.patch.object(srv, "_detect_tailscale_funnel_url", return_value="https://my-pc.ts.net"):
            info = srv._get_mcp_public_base_url()
            self.assertEqual(info, {"url": "https://my-pc.ts.net", "kind": "tailscale_funnel", "is_fixed": True})

        # 2. Cloudflare Named Tunnel -> is_fixed=True
        with (
            mock.patch.object(srv, "_detect_tailscale_funnel_url", return_value=""),
            mock.patch.object(srv, "get_tunnel_snapshot", return_value={"mode": "named", "status": "online", "url": "https://agy.example.com"}),
            mock.patch.object(srv, "load_or_create_config", return_value={}),
        ):
            info = srv._get_mcp_public_base_url()
            self.assertEqual(info, {"url": "https://agy.example.com", "kind": "cloudflare_named", "is_fixed": True})

        # 3. Cloudflare Quick Tunnel -> is_fixed=False
        with (
            mock.patch.object(srv, "_detect_tailscale_funnel_url", return_value=""),
            mock.patch.object(srv, "get_tunnel_snapshot", return_value={"mode": "quick", "status": "online", "url": "https://abc.trycloudflare.com"}),
            mock.patch.object(srv, "load_or_create_config", return_value={}),
        ):
            info = srv._get_mcp_public_base_url()
            self.assertEqual(info, {"url": "https://abc.trycloudflare.com", "kind": "cloudflare_quick", "is_fixed": False})

        # 4. LAN fallback -> is_fixed=False
        with (
            mock.patch.object(srv, "_detect_tailscale_funnel_url", return_value=""),
            mock.patch.object(srv, "get_tunnel_snapshot", return_value={"mode": "disabled", "status": "disabled", "url": ""}),
            mock.patch.object(srv, "load_or_create_config", return_value={}),
            mock.patch.object(srv, "detect_lan_addresses", return_value=[{"url": "http://192.168.1.50:18795"}]),
        ):
            info = srv._get_mcp_public_base_url()
            self.assertEqual(info, {"url": "http://192.168.1.50:18795", "kind": "lan", "is_fixed": False})

        # 5. None -> is_fixed=False
        with (
            mock.patch.object(srv, "_detect_tailscale_funnel_url", return_value=""),
            mock.patch.object(srv, "get_tunnel_snapshot", return_value={"mode": "disabled", "status": "disabled", "url": ""}),
            mock.patch.object(srv, "load_or_create_config", return_value={}),
            mock.patch.object(srv, "detect_lan_addresses", return_value=[]),
        ):
            info = srv._get_mcp_public_base_url()
            self.assertEqual(info, {"url": "", "kind": "none", "is_fixed": False})

    def test_error_code_normalization_and_hints(self) -> None:
        for raw_code, expected_code, expected_substr in (
            ("APPROVAL_REQUIRED", "APPROVAL_REQUIRED", "始终允许"),
            ("LOGIN_REQUIRED", "LOGIN_REQUIRED", "登录"),
            ("CHALLENGE_REQUIRED", "CHALLENGE_REQUIRED", "验证"),
            ("OFFLOAD_PAUSED", "PAUSED", "暂停"),
            ("PAUSED", "PAUSED", "暂停"),
            ("MODEL_LOCKED", "MODEL_LOCKED", "锁定"),
            ("UPSTREAM_REFUSAL", "UPSTREAM_REFUSAL", "任务模式"),
            ("DAEMON_OFFLINE", "DAEMON_OFFLINE", "18796"),
        ):
            code, err_txt, hint, _cat = srv._normalize_gemini_web_error(raw_code, "")
            self.assertEqual(code, expected_code)
            self.assertIn(expected_substr, err_txt + hint)

    def test_is_valid_gemini_web_conv_url(self) -> None:
        self.assertFalse(srv._is_valid_gemini_web_conv_url(""))
        self.assertFalse(srv._is_valid_gemini_web_conv_url("https://gemini.google.com/app"))
        self.assertFalse(srv._is_valid_gemini_web_conv_url("https://gemini.google.com/u/1/app"))
        self.assertFalse(srv._is_valid_gemini_web_conv_url("https://gemini.google.com/u/1/app/"))
        self.assertFalse(srv._is_valid_gemini_web_conv_url("https://gemini.google.com/u/1/app/short"))
        self.assertFalse(srv._is_valid_gemini_web_conv_url("http://gemini.google.com/u/1/app/conv_abc123"))
        self.assertTrue(srv._is_valid_gemini_web_conv_url("https://gemini.google.com/app/conv_abc123"))
        self.assertTrue(srv._is_valid_gemini_web_conv_url("https://gemini.google.com/u/1/app/conv_abc12345"))
        self.assertTrue(srv._is_valid_gemini_web_conv_url("https://gemini.google.com/u/0/app/a1b2c3d4e5?hl=zh"))

    def test_gemini_web_poll_interval_and_approval_stage(self) -> None:
        self.assertLessEqual(srv._GEMINI_WEB_POLL_INTERVAL_SEC, 0.5)
        self.assertGreaterEqual(srv._GEMINI_WEB_POLL_INTERVAL_SEC, 0.1)
        self.assertIn("awaiting_approval", srv._GEMINI_WEB_STAGE_LABELS)
        self.assertEqual(srv._GEMINI_WEB_VALID_APPROVAL_DECISIONS, frozenset({"allow", "always_allow", "deny"}))


class GeminiWebServerIntegrationTests(AioHTTPTestCase):
    """End-to-end aiohttp TestClient integration tests against isolated temp state."""

    async def get_application(self):
        SCRATCH_TEST_BASE.mkdir(parents=True, exist_ok=True)
        self._tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="gweb_int_", dir=str(SCRATCH_TEST_BASE)))
        self._workspace = self._tmpdir / "workspace"
        self._workspace.mkdir(parents=True, exist_ok=True)
        (self._workspace / "hello.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        self._uploads = self._tmpdir / "uploads"
        self._uploads.mkdir(parents=True, exist_ok=True)
        self._desktop_brain = self._tmpdir / "desktop_brain"
        self._cli_brain = self._tmpdir / "cli_brain"
        self._ds_brain = self._tmpdir / "ds_brain"
        self._gw_brain = self._tmpdir / "gw_brain"
        self._mcp_state = self._tmpdir / "mcp_state"
        for d in (self._desktop_brain, self._cli_brain, self._ds_brain, self._gw_brain, self._mcp_state):
            d.mkdir(parents=True, exist_ok=True)

        self._config_file = self._tmpdir / "mobile_config.json"
        self._token = "agymob_test_token_0123456789abcdef0123456789abcdef"
        self._config_file.write_text(
            json.dumps(
                {
                    "token": self._token,
                    "default_model": "gemini-4-neon-medium",
                    "workspace_root": self._workspace.as_posix(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # Save original globals & patch cleanly for full isolation
        self._saved_env_autostart = os.environ.get("AGY_AUTOSTART_OFFLOAD")
        os.environ["AGY_AUTOSTART_OFFLOAD"] = "0"

        self._patches = [
            mock.patch.object(srv, "CONFIG_FILE", self._config_file),
            mock.patch.object(srv, "WORKSPACE_ROOT", self._workspace),
            mock.patch.object(srv, "UPLOAD_DIR", self._uploads),
            mock.patch.object(srv, "DESKTOP_BRAIN", self._desktop_brain),
            mock.patch.object(srv, "CLI_BRAIN", self._cli_brain),
            mock.patch.object(srv, "DEEPSEEK_BRAIN", self._ds_brain),
            mock.patch.object(srv, "GEMINI_WEB_BRAIN", self._gw_brain),
            mock.patch.object(srv, "_GEMINI_WEB_POLL_INTERVAL_SEC", 0.02),
            mock.patch.object(srv, "_CONFIG_CACHE", None),
            mock.patch.object(srv, "_ALLOWED_ROOTS_CACHE", None),
            mock.patch.object(srv, "_PREVIEW_ALLOWED_ROOTS_CACHE", None),
            mock.patch.object(srv, "_detect_tailscale_funnel_url", return_value="https://fixed-test.ts.net"),
            mock.patch.object(srv, "discover_desktop_hub_status", return_value={"available_model_ids": [], "models": []}),
            mock.patch.object(srv, "_get_deepseek_engine_status", return_value=(False, "none")),
        ]
        for p in self._patches:
            p.start()

        self._bridge = GeminiMcpBridge(
            state_dir=self._mcp_state.as_posix(),
            get_workspace_root=srv._get_mcp_workspace_root,
            get_allowed_roots=srv._get_allowed_file_roots,
            is_sensitive_path=srv._is_sensitive_path_compat,
            redact_secrets=srv._redact_secrets,
            get_public_base_url=srv._get_mcp_public_base_url,
        )
        self._bridge_patch = mock.patch.object(srv, "_GEMINI_MCP_BRIDGE", self._bridge)
        self._bridge_patch.start()
        return srv.create_app(mcp_bridge=self._bridge)

    async def tearDownAsync(self) -> None:
        await super().tearDownAsync()
        self._bridge_patch.stop()
        for p in reversed(self._patches):
            p.stop()
        if self._saved_env_autostart is None:
            os.environ.pop("AGY_AUTOSTART_OFFLOAD", None)
        else:
            os.environ["AGY_AUTOSTART_OFFLOAD"] = self._saved_env_autostart
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    # ------------------------------------------------------------------
    # 1. GET /api/models upgrade & backward compatibility
    # ------------------------------------------------------------------
    async def test_models_includes_gemini_web_and_preserves_existing(self) -> None:
        # Unauthenticated request must still be rejected by agy-mobile auth
        resp_unauth = await self.client.get("/api/models")
        self.assertEqual(resp_unauth.status, 401)
        self.assertEqual(resp_unauth.headers.get("Access-Control-Allow-Origin"), "*")

        mock_status = {
            "ok": True,
            "enabled": True,
            "quota": {"remaining_pct": 74.5, "circuit_breaker_tripped": False},
        }
        with mock.patch.object(srv, "_offload_request_json", return_value=(200, mock_status)):
            resp = await self.client.get("/api/models", headers=self._auth_headers())
            self.assertEqual(resp.status, 200)
            data = await resp.json()

        # Backward compatibility checks
        self.assertTrue(data["ok"])
        self.assertEqual(data["default_model"], "gemini-4-neon-medium")
        self.assertIsInstance(data["groups"], list)
        self.assertGreater(len(data["groups"]), 0)
        self.assertIn("orchestrator_config", data)

        # New `gemini_web` contract checks
        gw = data["gemini_web"]
        self.assertTrue(gw["available"])
        self.assertTrue(gw["daemon_online"])
        self.assertFalse(gw["paused"])
        self.assertEqual(gw["quota_remaining_pct"], 74.5)
        self.assertEqual(gw["default_model"], "gemini-web:task:4-neon")
        self.assertTrue(gw["mcp_enabled"])
        self.assertEqual(gw["mcp_app_name"], "AntigravityLocal")
        self.assertTrue(gw["mcp_url_fixed"])
        self.assertTrue(gw["mcp_attach_default"])
        self.assertEqual(gw["thinking_levels"], ["low", "medium", "high"])

        modes_by_id = {m["id"]: m for m in gw["modes"]}
        self.assertTrue(modes_by_id["task"]["recommended"])
        self.assertFalse(modes_by_id["task"]["supports_auto"])
        self.assertFalse(modes_by_id["task"]["supports_thinking"])
        self.assertTrue(modes_by_id["chat"]["supports_auto"])
        self.assertTrue(modes_by_id["chat"]["supports_thinking"])

        models_by_slug = {m["slug"]: m for m in gw["models"]}
        self.assertTrue(models_by_slug["4-neon"]["chat_warning"])
        self.assertEqual(models_by_slug["auto"]["modes"], ["chat"])
        self.assertIn("4-hydrogen", models_by_slug)
        self.assertIn("4-carbon", models_by_slug)

        # Offline 18796 -> non-blocking graceful fallback
        with mock.patch.object(srv, "_offload_request_json", return_value=(503, {"ok": False})):
            resp_off = await self.client.get("/api/models", headers=self._auth_headers())
            self.assertEqual(resp_off.status, 200)
            gw_off = (await resp_off.json())["gemini_web"]
            self.assertFalse(gw_off["daemon_online"])
            self.assertFalse(gw_off["available"])
            self.assertIsNone(gw_off["quota_remaining_pct"])

    # ------------------------------------------------------------------
    # 2. CORS & Auth isolation between /mcp and /api/* + /api/gemini-mcp/*
    # ------------------------------------------------------------------
    async def test_mcp_cors_isolation_and_route_precedence(self) -> None:
        # 1) Unauthenticated POST /mcp returns 401 with OAuth discovery header and NO wildcard CORS
        resp_401 = await self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            headers={"Origin": "https://gemini.google.com"},
        )
        self.assertEqual(resp_401.status, 401)
        self.assertIn("resource_metadata=", resp_401.headers.get("WWW-Authenticate", ""))
        self.assertNotEqual(resp_401.headers.get("Access-Control-Allow-Origin"), "*")
        self.assertEqual(resp_401.headers.get("Access-Control-Allow-Origin"), "https://gemini.google.com")

        # 2) Disallowed Origin on OPTIONS /mcp must be rejected (403) without wildcard CORS
        resp_evil = await self.client.options(
            "/mcp",
            headers={"Origin": "https://evil.attacker.invalid"},
        )
        self.assertEqual(resp_evil.status, 403)
        self.assertIsNone(resp_evil.headers.get("Access-Control-Allow-Origin"))

        # 3) Allowed Origin on OPTIONS /mcp returns strict echoed Origin & MCP headers
        resp_opt = await self.client.options(
            "/mcp",
            headers={"Origin": "https://gemini.google.com"},
        )
        self.assertEqual(resp_opt.status, 204)
        self.assertEqual(resp_opt.headers.get("Access-Control-Allow-Origin"), "https://gemini.google.com")
        self.assertIn("Mcp-Session-Id", resp_opt.headers.get("Access-Control-Expose-Headers", ""))

        # 4) Path-secret endpoint works BEFORE static /{tail:.*} catch-all (no agy-mobile Bearer needed)
        status = self._bridge.get_status()
        secret_path = status["mcp_secret_url"].split("https://fixed-test.ts.net", 1)[1]
        resp_init = await self.client.post(
            secret_path,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            headers={"Origin": "https://gemini.google.com"},
        )
        self.assertEqual(resp_init.status, 200)
        self.assertNotEqual(resp_init.headers.get("Access-Control-Allow-Origin"), "*")
        init_json = await resp_init.json()
        self.assertIn("result", init_json)

        # 5) OAuth discovery endpoint bypasses wildcard CORS and static catch-all
        resp_wk = await self.client.get(
            "/.well-known/oauth-protected-resource",
            headers={"Origin": "https://gemini.google.com"},
        )
        self.assertEqual(resp_wk.status, 200)
        wk_json = await resp_wk.json()
        self.assertIn("authorization_servers", wk_json)
        self.assertNotEqual(resp_wk.headers.get("Access-Control-Allow-Origin"), "*")

        # 6) Existing /api/* auth is completely intact
        resp_api_noauth = await self.client.get("/api/conversations")
        self.assertEqual(resp_api_noauth.status, 401)
        resp_api_auth = await self.client.get("/api/conversations", headers=self._auth_headers())
        self.assertEqual(resp_api_auth.status, 200)
        self.assertEqual(resp_api_auth.headers.get("Access-Control-Allow-Origin"), "*")

    # ------------------------------------------------------------------
    # 3. /api/gemini-mcp/* management endpoints & dispatch-task-note
    # ------------------------------------------------------------------
    async def test_gemini_mcp_management_routes_and_dispatch(self) -> None:
        # Must require Bearer auth
        r_unauth = await self.client.get("/api/gemini-mcp/status")
        self.assertEqual(r_unauth.status, 401)

        # GET status
        r_st = await self.client.get("/api/gemini-mcp/status", headers=self._auth_headers())
        self.assertEqual(r_st.status, 200)
        st = await r_st.json()
        self.assertTrue(st["ok"])
        self.assertEqual(st["permission_tier"], "handoff")
        old_secret_url = st["mcp_secret_url"]
        old_pwd = st["oauth_password"]

        # POST config
        r_cfg = await self.client.post(
            "/api/gemini-mcp/config",
            headers=self._auth_headers(),
            json={"permission_tier": "readonly", "app_name": "MyLocalMCP"},
        )
        self.assertEqual(r_cfg.status, 200)
        cfg_d = await r_cfg.json()
        self.assertEqual(cfg_d["permission_tier"], "readonly")
        self.assertEqual(cfg_d["app_name"], "MyLocalMCP")

        # POST rotate-secret / reset-password / revoke-tokens
        r_rot = await self.client.post("/api/gemini-mcp/rotate-secret", headers=self._auth_headers())
        self.assertEqual(r_rot.status, 200)
        self.assertNotEqual((await r_rot.json())["mcp_secret_url"], old_secret_url)

        r_pwd = await self.client.post("/api/gemini-mcp/reset-password", headers=self._auth_headers())
        self.assertEqual(r_pwd.status, 200)
        self.assertNotEqual((await r_pwd.json())["oauth_password"], old_pwd)

        r_rev = await self.client.post("/api/gemini-mcp/revoke-tokens", headers=self._auth_headers())
        self.assertEqual(r_rev.status, 200)
        self.assertEqual((await r_rev.json())["active_tokens_count"], 0)

        # GET audit
        r_aud = await self.client.get("/api/gemini-mcp/audit?limit=10", headers=self._auth_headers())
        self.assertEqual(r_aud.status, 200)
        aud_d = await r_aud.json()
        self.assertTrue(aud_d["ok"])
        self.assertIsInstance(aud_d["logs"], list)

        # POST rollback when no backup exists -> 400 JSON
        r_rb = await self.client.post("/api/gemini-mcp/rollback", headers=self._auth_headers(), json={})
        self.assertEqual(r_rb.status, 400)
        self.assertFalse((await r_rb.json())["ok"])

        # GET task-note & POST dispatch-task-note when GEMINI_TASK.md does not exist -> 404
        r_tn0 = await self.client.get("/api/gemini-mcp/task-note", headers=self._auth_headers())
        self.assertEqual(r_tn0.status, 200)
        self.assertFalse((await r_tn0.json())["exists"])

        r_disp_404 = await self.client.post("/api/gemini-mcp/dispatch-task-note", headers=self._auth_headers(), json={})
        self.assertEqual(r_disp_404.status, 404)

        # Create GEMINI_TASK.md & verify dispatch never loops back to gemini-web:*
        note_file = self._workspace / "GEMINI_TASK.md"
        note_file.write_text("# 交接任务\n请完成模块 A 的单元测试。\n", encoding="utf-8")

        r_tn1 = await self.client.get("/api/gemini-mcp/task-note", headers=self._auth_headers())
        self.assertEqual(r_tn1.status, 200)
        tn1 = await r_tn1.json()
        self.assertTrue(tn1["exists"])
        self.assertIn("模块 A", tn1["content"])

        captured_args: list[tuple[Any, ...]] = []

        def _fake_start_cli(*args: Any, **kwargs: Any) -> dict[str, Any]:
            captured_args.append(args)
            return {"ok": True, "conversation_id": "agy_conv_12345678", "run_id": "run_abc123", "model": args[2]}

        with mock.patch.object(srv, "start_cli_chat_run", side_effect=_fake_start_cli):
            r_disp = await self.client.post(
                "/api/gemini-mcp/dispatch-task-note",
                headers=self._auth_headers(),
                json={"model": "gemini-web:task:4-neon"},  # Must NOT dispatch back to gemini-web:*!
            )
            self.assertEqual(r_disp.status, 200)
            disp_d = await r_disp.json()
            self.assertTrue(disp_d["ok"])
            self.assertEqual(disp_d["conversation_id"], "agy_conv_12345678")
            self.assertEqual(disp_d["run_id"], "run_abc123")
            self.assertEqual(len(captured_args), 1)
            dispatched_model = captured_args[0][2]
            self.assertFalse(srv._is_gemini_web_model(dispatched_model))
            self.assertEqual(dispatched_model, "gemini-4-neon-medium")
            self.assertIn("模块 A", captured_args[0][1])

    # ------------------------------------------------------------------
    # 4. GEMINI_WEB_BRAIN multi-turn chat, continue_task_id, WS streaming,
    #    CRUD (list/detail/pin/rename/model/delete) & zero desktop pollution
    # ------------------------------------------------------------------
    async def test_gemini_web_multiturn_streaming_and_brain_crud(self) -> None:
        # Create a safe uploaded attachment file
        att_file = self._uploads / "sample_note.txt"
        att_file.write_text("attachment content", encoding="utf-8")

        run_payloads: list[dict[str, Any]] = []
        poll_counts: dict[str, int] = {}

        def _fake_offload(method: str, path: str, payload: dict[str, Any] | None = None, **kwargs: Any) -> tuple[int, dict[str, Any]]:
            if method == "POST" and path == "/api/tasks/run":
                assert isinstance(payload, dict)
                run_payloads.append(dict(payload))
                turn_no = len(run_payloads)
                tid = f"task_gw_{turn_no:03d}"
                poll_counts[tid] = 0
                return 200, {"ok": True, "task_id": tid, "status": "queued"}
            if method == "GET" and path.startswith("/api/tasks/"):
                tid = path.rsplit("/", 1)[-1]
                poll_counts[tid] = poll_counts.get(tid, 0) + 1
                cnt = poll_counts[tid]
                if tid == "task_gw_001":
                    if cnt == 1:
                        return 200, {
                            "ok": True,
                            "task_id": tid,
                            "status": "running",
                            "stage": "generating",
                            "elapsed_s": 1.2,
                            "partial_text": "第一段",
                            "conv_url": "https://gemini.google.com/u/1/app/conv_abc12345",
                        }
                    return 200, {
                        "ok": True,
                        "task_id": tid,
                        "status": "ok",
                        "stage": "done",
                        "elapsed_s": 2.4,
                        "partial_text": "第一段，已完成。",
                        "reply": "第一段，已完成。",
                        "conv_url": "https://gemini.google.com/u/1/app/conv_abc12345",
                    }
                if tid == "task_gw_002":
                    return 200, {
                        "ok": True,
                        "task_id": tid,
                        "status": "ok",
                        "stage": "done",
                        "elapsed_s": 1.5,
                        "partial_text": "第二轮续聊回复。",
                        "reply": "第二轮续聊回复。",
                        "conv_url": "https://gemini.google.com/u/1/app/conv_abc12345",
                    }
            return 404, {"ok": False, "error": "not found"}

        async with self.client.ws_connect(f"/ws?token={self._token}") as ws:
            with (
                mock.patch.object(srv, "_ensure_offload_daemon_running", return_value=(True, "")),
                mock.patch.object(srv, "_offload_request_json", side_effect=_fake_offload),
            ):
                # --- Turn 1 (fresh, Task + 4 Neon, MCP attached, with upload file) ---
                r1 = await self.client.post(
                    "/api/chat/send",
                    headers=self._auth_headers(),
                    json={
                        "conversation_id": "__new__",
                        "prompt": "帮我分析架构",
                        "model": "gemini-web:task:4-neon",
                        "gemini_web_use_mcp": True,
                        "attachments": [att_file.as_posix()],
                    },
                )
                self.assertEqual(r1.status, 200)
                d1 = await r1.json()
                self.assertTrue(d1["ok"])
                self.assertEqual(d1["provider"], "gemini_web")
                cid = d1["conversation_id"]
                self.assertTrue(cid)

                ws_events_1: list[dict[str, Any]] = []
                for _ in range(30):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        ws_events_1.append(ev)
                        if ev.get("type") == "run_done" and ev.get("conversation_id") == cid:
                            break

                ev_types_1 = [e.get("type") for e in ws_events_1]
                self.assertIn("run_delta", ev_types_1)
                self.assertIn("run_done", ev_types_1)
                done_ev_1 = next(e for e in ws_events_1 if e.get("type") == "run_done")
                self.assertEqual(done_ev_1["response"], "第一段，已完成。")
                self.assertEqual(done_ev_1["remote_conv_url"], "https://gemini.google.com/u/1/app/conv_abc12345")
                self.assertEqual(done_ev_1["offload_task_id"], "task_gw_001")

                # Verify Turn 1 dispatch payload to 18796
                self.assertEqual(len(run_payloads), 1)
                p1 = run_payloads[0]
                self.assertEqual(p1["wait"], False)
                self.assertEqual(p1["keep_conversation"], True)
                self.assertEqual(p1["interactive_approval"], True)
                self.assertEqual(p1["source"], "mobile_web_chat")
                self.assertEqual(p1["conversation_policy"], "fresh")
                self.assertEqual(p1["mode"], "task")
                self.assertEqual(p1["preferred_model"], "4 Neon")
                self.assertEqual(p1["mcp_app_name"], "AntigravityLocal")
                self.assertEqual(p1["attachment_paths"], [att_file.resolve().as_posix()])
                self.assertNotIn("target_file_path", p1)
                self.assertNotIn("thinking_level", p1)

                # Default AGY model must NOT be overwritten by gemini-web:*
                self.assertEqual(srv.load_or_create_config().get("default_model"), "gemini-4-neon-medium")

                # --- Turn 2 (same cid -> must pass continue_task_id & continue_conv_url, MCP off) ---
                r2 = await self.client.post(
                    "/api/chat/send",
                    headers=self._auth_headers(),
                    json={
                        "conversation_id": cid,
                        "prompt": "继续细化第二部分",
                        "model": "gemini-web:chat:4-hydrogen:medium",
                        "gemini_web_use_mcp": False,
                    },
                )
                self.assertEqual(r2.status, 200)
                d2 = await r2.json()
                self.assertTrue(d2["ok"])

                done_ev_2 = None
                for _ in range(30):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        if ev.get("type") == "run_done" and ev.get("conversation_id") == cid and ev.get("offload_task_id") == "task_gw_002":
                            done_ev_2 = ev
                            break
                self.assertIsNotNone(done_ev_2)

                self.assertEqual(len(run_payloads), 2)
                p2 = run_payloads[1]
                self.assertEqual(p2["conversation_policy"], "continue")
                self.assertEqual(p2["interactive_approval"], True)
                self.assertEqual(p2["continue_task_id"], "task_gw_001")
                self.assertEqual(p2["continue_conv_url"], "https://gemini.google.com/u/1/app/conv_abc12345")
                self.assertEqual(p2["mode"], "chat")
                self.assertEqual(p2["preferred_model"], "4 Hydrogen")
                self.assertEqual(p2["thinking_level"], "medium")
                self.assertNotIn("mcp_app_name", p2)

        # Verify zero Desktop/CLI pollution
        self.assertEqual(list(self._desktop_brain.iterdir()), [])
        self.assertEqual(list(self._cli_brain.iterdir()), [])

        # Verify list_all_conversations includes it under all/mobile and excludes from desktop
        r_list = await self.client.get("/api/conversations", headers=self._auth_headers())
        convs = (await r_list.json())["conversations"]
        matched = [c for c in convs if c["id"] == cid]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["provider"], "gemini_web")

        r_desk = await self.client.get("/api/conversations?source=desktop", headers=self._auth_headers())
        self.assertEqual([c for c in (await r_desk.json())["conversations"] if c["id"] == cid], [])

        # Verify load_conversation_detail has both turns & metadata
        r_det = await self.client.get(f"/api/conversations/{cid}", headers=self._auth_headers())
        self.assertEqual(r_det.status, 200)
        det = (await r_det.json())["conversation"]
        self.assertEqual(det["provider"], "gemini_web")
        self.assertEqual(det["remote_conv_url"], "https://gemini.google.com/u/1/app/conv_abc12345")
        self.assertEqual(det["last_offload_task_id"], "task_gw_002")
        self.assertEqual(len(det["messages"]), 4)

        # Verify pin & rename via /api/conversations/{cid}/meta
        r_meta = await self.client.post(
            f"/api/conversations/{cid}/meta",
            headers=self._auth_headers(),
            json={"pinned": True, "title": "网页端架构评审"},
        )
        self.assertEqual(r_meta.status, 200)
        meta_d = await r_meta.json()
        self.assertTrue(meta_d["pinned"])
        self.assertEqual(meta_d["title"], "网页端架构评审")

        r_det2 = await self.client.get(f"/api/conversations/{cid}", headers=self._auth_headers())
        self.assertEqual((await r_det2.json())["conversation"]["title"], "网页端架构评审")

        # Verify /api/conversations/{cid}/model persistence with Task/Auto guardrail
        r_mod = await self.client.post(
            f"/api/conversations/{cid}/model",
            headers=self._auth_headers(),
            json={"model": "gemini-web:task:auto:high"},
        )
        self.assertEqual(r_mod.status, 200)
        self.assertEqual((await r_mod.json())["model"], "gemini-web:task:4-neon")

        # Verify DELETE /api/conversations/{cid} cleans GEMINI_WEB_BRAIN cleanly
        r_del = await self.client.delete(f"/api/conversations/{cid}", headers=self._auth_headers())
        self.assertEqual(r_del.status, 200)
        self.assertTrue((await r_del.json())["deleted"])
        self.assertFalse((self._gw_brain / cid).exists())

    # ------------------------------------------------------------------
    # 5. Error code propagation (APPROVAL_REQUIRED / DAEMON_OFFLINE) & cancel
    # ------------------------------------------------------------------
    async def test_gemini_web_approval_required_and_cancel(self) -> None:
        # Part A: APPROVAL_REQUIRED error code + Chinese actionable hint
        def _fake_approval(method: str, path: str, payload: dict[str, Any] | None = None, **kwargs: Any) -> tuple[int, dict[str, Any]]:
            if method == "POST" and path == "/api/tasks/run":
                return 200, {"ok": True, "task_id": "task_appr_1", "status": "queued"}
            if method == "GET" and path == "/api/tasks/task_appr_1":
                return 200, {
                    "ok": True,
                    "task_id": "task_appr_1",
                    "status": "error",
                    "error_code": "APPROVAL_REQUIRED",
                    "error_message": "需要点击允许",
                }
            return 404, {"ok": False}

        async with self.client.ws_connect(f"/ws?token={self._token}") as ws:
            with (
                mock.patch.object(srv, "_ensure_offload_daemon_running", return_value=(True, "")),
                mock.patch.object(srv, "_offload_request_json", side_effect=_fake_approval),
            ):
                r = await self.client.post(
                    "/api/chat/send",
                    headers=self._auth_headers(),
                    json={"conversation_id": "__new__", "prompt": "修改文件", "model": "gemini-web:task:4-neon"},
                )
                self.assertEqual(r.status, 200)
                cid_err = (await r.json())["conversation_id"]

                err_ev = None
                for _ in range(30):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        if ev.get("type") == "run_error" and ev.get("conversation_id") == cid_err:
                            err_ev = ev
                            break
                self.assertIsNotNone(err_ev)
                assert err_ev is not None
                self.assertEqual(err_ev["error_code"], "APPROVAL_REQUIRED")
                self.assertEqual(err_ev["provider"], "gemini_web")
                self.assertIn("始终允许", err_ev["hint"])

        # Part B: Cancellation invokes 18796 /api/tasks/{tid}/cancel
        cancelled_remote: list[str] = []

        def _fake_slow(method: str, path: str, payload: dict[str, Any] | None = None, **kwargs: Any) -> tuple[int, dict[str, Any]]:
            if method == "POST" and path == "/api/tasks/run":
                return 200, {"ok": True, "task_id": "task_slow_9", "status": "running"}
            if method == "GET" and path == "/api/tasks/task_slow_9":
                return 200, {"ok": True, "task_id": "task_slow_9", "status": "running", "stage": "generating", "elapsed_s": 0.5}
            if method == "POST" and path == "/api/tasks/task_slow_9/cancel":
                cancelled_remote.append(path)
                return 200, {"ok": True, "cancelled": True}
            return 404, {"ok": False}

        async with self.client.ws_connect(f"/ws?token={self._token}") as ws:
            with (
                mock.patch.object(srv, "_ensure_offload_daemon_running", return_value=(True, "")),
                mock.patch.object(srv, "_offload_request_json", side_effect=_fake_slow),
            ):
                r = await self.client.post(
                    "/api/chat/send",
                    headers=self._auth_headers(),
                    json={"conversation_id": "__new__", "prompt": "慢任务", "model": "gemini-web:task:4-neon"},
                )
                self.assertEqual(r.status, 200)
                cid_slow = (await r.json())["conversation_id"]

                # Wait briefly until task_id is recorded on the active run
                for _ in range(50):
                    ar = srv._find_active_run(cid_slow)
                    if ar and ar.get("offload_task_id") == "task_slow_9":
                        break
                    await asyncio.sleep(0.02)

                r_can = await self.client.post(
                    "/api/chat/cancel",
                    headers=self._auth_headers(),
                    json={"conversation_id": cid_slow},
                )
                self.assertEqual(r_can.status, 200)
                self.assertTrue((await r_can.json())["canceled"])

                can_ev = None
                for _ in range(30):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        if ev.get("type") == "run_canceled" and ev.get("conversation_id") == cid_slow:
                            can_ev = ev
                            break
                self.assertIsNotNone(can_ev)
                for _ in range(30):
                    if cancelled_remote:
                        break
                    await asyncio.sleep(0.02)
                self.assertIn("/api/tasks/task_slow_9/cancel", cancelled_remote)

        # Part C: Path-param /api/chat/cancel/{cid} & DAEMON_OFFLINE + sensitive attachment block
        secret_file = self._workspace / ".env"
        secret_file.write_text("SECRET_KEY=topsecret\n", encoding="utf-8")
        r_sens = await self.client.post(
            "/api/chat/send",
            headers=self._auth_headers(),
            json={
                "conversation_id": "__new__",
                "prompt": "read secret",
                "model": "gemini-web:task:4-neon",
                "attachments": [secret_file.as_posix()],
            },
        )
        self.assertEqual(r_sens.status, 400)

        async with self.client.ws_connect(f"/ws?token={self._token}") as ws:
            with mock.patch.object(srv, "_ensure_offload_daemon_running", return_value=(False, "daemon stopped")):
                r_off = await self.client.post(
                    "/api/chat/send",
                    headers=self._auth_headers(),
                    json={"conversation_id": "__new__", "prompt": "测试离线", "model": "gemini-web:task:4-neon"},
                )
                self.assertEqual(r_off.status, 200)
                cid_off = (await r_off.json())["conversation_id"]
                off_ev = None
                for _ in range(30):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        if ev.get("type") == "run_error" and ev.get("conversation_id") == cid_off:
                            off_ev = ev
                            break
                self.assertIsNotNone(off_ev)
                assert off_ev is not None
                self.assertEqual(off_ev["error_code"], "DAEMON_OFFLINE")
                self.assertIn("18796", off_ev["error"])

    # ------------------------------------------------------------------
    # 6. Regression: Turn 1 failure with bare `/app` URL must NOT brick Turn 2 retry
    # ------------------------------------------------------------------
    async def test_turn1_fail_with_bare_app_url_retries_fresh_successfully(self) -> None:
        run_payloads: list[dict[str, Any]] = []

        def _fake_bare_then_ok(
            method: str, path: str, payload: dict[str, Any] | None = None, **kwargs: Any
        ) -> tuple[int, dict[str, Any]]:
            if method == "POST" and path == "/api/tasks/run":
                assert isinstance(payload, dict)
                run_payloads.append(dict(payload))
                n = len(run_payloads)
                if n == 2 and payload.get("conversation_policy") == "continue":
                    return 400, {
                        "ok": False,
                        "status": "CONTINUE_URL_MISSING",
                        "error_code": "CONTINUE_URL_MISSING",
                        "error_message": "bare /app URL has no conv_id",
                    }
                return 200, {"ok": True, "task_id": f"task_retry_{n}", "status": "queued"}
            if method == "GET" and path == "/api/tasks/task_retry_1":
                # Simulate offload_daemon starting stage bare homepage URL + failure (e.g. LOGIN_REQUIRED)
                return 200, {
                    "ok": True,
                    "task_id": "task_retry_1",
                    "status": "error",
                    "stage": "starting",
                    "conv_url": "https://gemini.google.com/u/1/app",
                    "error_code": "LOGIN_REQUIRED",
                    "error_message": "请先登录",
                }
            if method == "GET" and path == "/api/tasks/task_retry_2":
                return 200, {
                    "ok": True,
                    "task_id": "task_retry_2",
                    "status": "ok",
                    "stage": "done",
                    "conv_url": "https://gemini.google.com/u/1/app/valid_conv_987654",
                    "reply": "重试后成功建立真实会话。",
                }
            if method == "GET" and path == "/api/tasks/task_retry_3":
                # Simulate Turn 3 early failure (PAUSED) with bare URL -> must preserve Turn 2's valid conv_url & task_id!
                return 200, {
                    "ok": True,
                    "task_id": "task_retry_3",
                    "status": "error",
                    "stage": "starting",
                    "conv_url": "https://gemini.google.com/app",
                    "error_code": "OFFLOAD_PAUSED",
                    "error_message": "已暂停",
                }
            return 404, {"ok": False}

        async with self.client.ws_connect(f"/ws?token={self._token}") as ws:
            with (
                mock.patch.object(srv, "_ensure_offload_daemon_running", return_value=(True, "")),
                mock.patch.object(srv, "_offload_request_json", side_effect=_fake_bare_then_ok),
            ):
                # Turn 1 fails with bare `/u/1/app` URL
                r1 = await self.client.post(
                    "/api/chat/send",
                    headers=self._auth_headers(),
                    json={"conversation_id": "__new__", "prompt": "首次尝试", "model": "gemini-web:task:4-neon"},
                )
                self.assertEqual(r1.status, 200)
                cid = (await r1.json())["conversation_id"]

                for _ in range(30):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        if ev.get("type") == "run_error" and ev.get("conversation_id") == cid:
                            self.assertEqual(ev.get("error_code"), "LOGIN_REQUIRED")
                            break

                # Meta MUST NOT persist the bare `/u/1/app` URL or failed task_id
                meta_after_t1 = srv._load_gemini_web_meta(cid)
                self.assertEqual(meta_after_t1.get("remote_conv_url", ""), "")
                self.assertEqual(meta_after_t1.get("last_offload_task_id", ""), "")

                # Turn 2 retry on the same cid MUST use conversation_policy="fresh" and succeed
                r2 = await self.client.post(
                    "/api/chat/send",
                    headers=self._auth_headers(),
                    json={"conversation_id": cid, "prompt": "登录后重试", "model": "gemini-web:task:4-neon"},
                )
                self.assertEqual(r2.status, 200)
                done2 = None
                for _ in range(30):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        if ev.get("type") == "run_done" and ev.get("conversation_id") == cid:
                            done2 = ev
                            break
                self.assertIsNotNone(done2)
                self.assertEqual(run_payloads[1]["conversation_policy"], "fresh")
                self.assertNotIn("continue_task_id", run_payloads[1])
                self.assertNotIn("continue_conv_url", run_payloads[1])

                meta_after_t2 = srv._load_gemini_web_meta(cid)
                self.assertEqual(meta_after_t2["remote_conv_url"], "https://gemini.google.com/u/1/app/valid_conv_987654")
                self.assertEqual(meta_after_t2["last_offload_task_id"], "task_retry_2")

                # Turn 3 continues from Turn 2, fails early with bare URL -> Turn 2's valid meta must remain intact!
                r3 = await self.client.post(
                    "/api/chat/send",
                    headers=self._auth_headers(),
                    json={"conversation_id": cid, "prompt": "第三轮遇暂停", "model": "gemini-web:task:4-neon"},
                )
                self.assertEqual(r3.status, 200)
                for _ in range(30):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        if ev.get("type") == "run_error" and ev.get("conversation_id") == cid:
                            self.assertEqual(ev.get("error_code"), "PAUSED")
                            break
                self.assertEqual(run_payloads[2]["conversation_policy"], "continue")
                self.assertEqual(run_payloads[2]["continue_task_id"], "task_retry_2")
                meta_after_t3 = srv._load_gemini_web_meta(cid)
                self.assertEqual(meta_after_t3["remote_conv_url"], "https://gemini.google.com/u/1/app/valid_conv_987654")
                self.assertEqual(meta_after_t3["last_offload_task_id"], "task_retry_2")

    async def test_graceful_fallback_when_bridge_unavailable_and_patch_rollback(self) -> None:
        # Part A: Real safe_patch via MCP secret URL + rollback via /api/gemini-mcp/rollback
        r_cfg = await self.client.post(
            "/api/gemini-mcp/config",
            headers=self._auth_headers(),
            json={"permission_tier": "patch"},
        )
        self.assertEqual(r_cfg.status, 200)
        st = await r_cfg.json()
        secret_path = st["mcp_secret_url"].split("https://fixed-test.ts.net", 1)[1]

        r_patch = await self.client.post(
            secret_path,
            headers={"Origin": "https://gemini.google.com"},
            json={
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "safe_patch",
                    "arguments": {
                        "edits": [
                            {
                                "path": "hello.py",
                                "hunks": [{"old": "return 'hi'", "new": "return 'hello world'"}],
                            }
                        ]
                    },
                },
            },
        )
        self.assertEqual(r_patch.status, 200)
        self.assertIn("hello world", (self._workspace / "hello.py").read_text(encoding="utf-8"))

        r_rb = await self.client.post(
            "/api/gemini-mcp/rollback",
            headers=self._auth_headers(),
            json={},
        )
        self.assertEqual(r_rb.status, 200)
        rb_d = await r_rb.json()
        self.assertTrue(rb_d["ok"])
        self.assertIn("return 'hi'", (self._workspace / "hello.py").read_text(encoding="utf-8"))

        # Part B: Graceful degradation if GeminiMcpBridge is unavailable
        with (
            mock.patch.object(srv, "_GEMINI_MCP_BRIDGE", None),
            mock.patch.object(srv, "_load_gemini_mcp_bridge_class", return_value=None),
        ):
            degraded_app = srv.create_app()
            self.assertIsNone(degraded_app[srv._APP_KEY_GEMINI_MCP_BRIDGE])
            with mock.patch.object(srv, "_get_gemini_mcp_bridge", return_value=None):
                r_503 = await self.client.get("/api/gemini-mcp/status", headers=self._auth_headers())
                self.assertEqual(r_503.status, 503)
                with mock.patch.object(srv, "_offload_request_json", return_value=(503, {"ok": False})):
                    gw_deg = srv._build_gemini_web_models_payload(None)
                    self.assertFalse(gw_deg["mcp_enabled"])
                    self.assertFalse(gw_deg["daemon_online"])

    async def test_gemini_mcp_checkpoint_management_routes(self) -> None:
        # Unauthenticated request must return 401
        r_unauth = await self.client.get("/api/gemini-mcp/checkpoints")
        self.assertEqual(r_unauth.status, 401)

        # Create manual checkpoint on workspace
        r_cr = await self.client.post(
            "/api/gemini-mcp/checkpoints/create",
            headers=self._auth_headers(),
            json={"path": self._workspace.as_posix(), "label": "before breaking hello.py"},
        )
        self.assertEqual(r_cr.status, 200)
        cr_d = await r_cr.json()
        self.assertTrue(cr_d["ok"])
        cid = cr_d["checkpoint_id"]
        self.assertTrue(cid.startswith("cp_"))

        # List checkpoints
        r_ls = await self.client.get("/api/gemini-mcp/checkpoints", headers=self._auth_headers())
        self.assertEqual(r_ls.status, 200)
        ls_d = await r_ls.json()
        self.assertTrue(ls_d["ok"])
        self.assertTrue(any(c["checkpoint_id"] == cid for c in ls_d["checkpoints"]))

        # Break workspace & add stray file
        (self._workspace / "hello.py").write_text("BROKEN SYNTAX(((\n", encoding="utf-8")
        (self._workspace / "stray_junk.tmp").write_text("junk\n", encoding="utf-8")

        # Restore checkpoint
        r_rs = await self.client.post(
            "/api/gemini-mcp/checkpoints/restore",
            headers=self._auth_headers(),
            json={"checkpoint_id": cid, "delete_extra_files": True},
        )
        self.assertEqual(r_rs.status, 200)
        rs_d = await r_rs.json()
        self.assertTrue(rs_d["ok"])
        self.assertEqual(rs_d["restored_count"], 1)
        self.assertEqual(rs_d["deleted_extra_count"], 1)
        self.assertTrue(str(rs_d["safety_checkpoint_id"]).startswith("cp_"))
        self.assertIn("return 'hi'", (self._workspace / "hello.py").read_text(encoding="utf-8"))
        self.assertFalse((self._workspace / "stray_junk.tmp").exists())

        # Delete checkpoint
        r_del = await self.client.post(
            "/api/gemini-mcp/checkpoints/delete",
            headers=self._auth_headers(),
            json={"checkpoint_id": cid},
        )
        self.assertEqual(r_del.status, 200)
        self.assertTrue((await r_del.json())["ok"])

    # ------------------------------------------------------------------
    # 7. Interactive MCP approval bridge (dispatch -> WS -> hydration ->
    #    POST /api/chat/approval -> sequential approvals -> resolve -> done)
    # ------------------------------------------------------------------
    async def test_gemini_web_interactive_approval_end_to_end(self) -> None:
        # 1) Unauthenticated request must return 401 with standard API CORS
        r_unauth = await self.client.post(
            "/api/chat/approval",
            json={"conversation_id": "conv_unauth_1", "approval_id": "appr_1", "decision": "allow"},
        )
        self.assertEqual(r_unauth.status, 401)
        self.assertEqual(r_unauth.headers.get("Access-Control-Allow-Origin"), "*")

        # 2) Input validation & no-active-run errors
        r_bad_cid = await self.client.post(
            "/api/chat/approval",
            headers=self._auth_headers(),
            json={"conversation_id": "../bad", "approval_id": "appr_1", "decision": "allow"},
        )
        self.assertEqual(r_bad_cid.status, 400)
        self.assertEqual((await r_bad_cid.json())["error_code"], "INVALID_CID")

        r_bad_dec = await self.client.post(
            "/api/chat/approval",
            headers=self._auth_headers(),
            json={"conversation_id": "valid_cid_1234", "approval_id": "appr_1", "decision": "auto_bypass"},
        )
        self.assertEqual(r_bad_dec.status, 400)
        self.assertEqual((await r_bad_dec.json())["error_code"], "INVALID_DECISION")

        r_no_run = await self.client.post(
            "/api/chat/approval",
            headers=self._auth_headers(),
            json={"conversation_id": "valid_cid_1234", "approval_id": "appr_1", "decision": "allow"},
        )
        self.assertEqual(r_no_run.status, 404)
        self.assertEqual((await r_no_run.json())["error_code"], "NO_ACTIVE_RUN")

        # 3) Full interactive lifecycle with two sequential MCP approval prompts
        appr_1 = {
            "approval_id": "appr_1_a1b2c3d4",
            "task_id": "task_int_appr_1",
            "tool_name": "workspace_snapshot",
            "prompt_text": "允许 AntigravityLocal 读取工作区快照？",
            "buttons": [
                {"action": "allow", "label": "允许一次"},
                {"action": "always_allow", "label": "始终允许"},
                {"action": "deny", "label": "拒绝"},
            ],
            "reason": "turn_paired_buttons",
            "detected_at": 1765702020.123,
            "expires_at": 1765702320.123,
            "timeout_s": 300,
        }
        appr_2 = {
            "approval_id": "appr_2_e5f60718",
            "task_id": "task_int_appr_1",
            "tool_name": "safe_patch",
            "prompt_text": "允许 AntigravityLocal 应用代码补丁？",
            "buttons": [
                {"action": "allow", "label": "允许一次"},
                {"action": "always_allow", "label": "始终允许"},
                {"action": "deny", "label": "拒绝"},
            ],
            "reason": "turn_paired_buttons",
            "detected_at": 1765702050.456,
            "expires_at": 1765702350.456,
            "timeout_s": 300,
        }

        state_box: dict[str, Any] = {
            "phase": "await_1",
            "run_payloads": [],
            "approval_posts": [],
            "simulate_503": False,
        }

        def _fake_interactive_offload(
            method: str, path: str, payload: dict[str, Any] | None = None, **kwargs: Any
        ) -> tuple[int, dict[str, Any]]:
            if method == "POST" and path == "/api/tasks/run":
                assert isinstance(payload, dict)
                state_box["run_payloads"].append(dict(payload))
                return 200, {"ok": True, "task_id": "task_int_appr_1", "status": "queued"}
            if method == "GET" and path == "/api/tasks/task_int_appr_1":
                ph = state_box["phase"]
                if ph == "await_1":
                    return 200, {
                        "ok": True,
                        "task_id": "task_int_appr_1",
                        "status": "running",
                        "stage": "awaiting_approval",
                        "elapsed_s": 1.0,
                        "partial_text": "正在调用工作区快照…",
                        "pending_approval": dict(appr_1),
                        "conv_url": "https://gemini.google.com/u/1/app/conv_appr_999",
                    }
                if ph == "between":
                    return 200, {
                        "ok": True,
                        "task_id": "task_int_appr_1",
                        "status": "running",
                        "stage": "generating",
                        "elapsed_s": 2.0,
                        "partial_text": "快照完成，准备修补文件…",
                        "pending_approval": None,
                        "conv_url": "https://gemini.google.com/u/1/app/conv_appr_999",
                    }
                if ph == "await_2":
                    return 200, {
                        "ok": True,
                        "task_id": "task_int_appr_1",
                        "status": "running",
                        "stage": "awaiting_approval",
                        "elapsed_s": 3.0,
                        "partial_text": "快照完成，准备修补文件…",
                        "pending_approval": dict(appr_2),
                        "conv_url": "https://gemini.google.com/u/1/app/conv_appr_999",
                    }
                return 200, {
                    "ok": True,
                    "task_id": "task_int_appr_1",
                    "status": "ok",
                    "stage": "done",
                    "elapsed_s": 4.2,
                    "partial_text": "两步 MCP 审批均已处理，任务完成。",
                    "reply": "两步 MCP 审批均已处理，任务完成。",
                    "pending_approval": None,
                    "conv_url": "https://gemini.google.com/u/1/app/conv_appr_999",
                }
            if method == "POST" and path == "/api/tasks/task_int_appr_1/approval":
                if state_box["simulate_503"]:
                    return 503, {"ok": False, "error": "daemon unreachable"}
                assert isinstance(payload, dict)
                state_box["approval_posts"].append(dict(payload))
                aid = str(payload.get("approval_id") or "")
                dec = str(payload.get("decision") or "")
                ph = state_box["phase"]
                expected_id = appr_1["approval_id"] if ph == "await_1" else (appr_2["approval_id"] if ph == "await_2" else "")
                if not expected_id:
                    return 409, {"ok": False, "error": "no pending approval", "error_code": "NO_PENDING_APPROVAL"}
                if aid and aid != expected_id:
                    return 409, {"ok": False, "error": "approval_id mismatch", "error_code": "APPROVAL_ID_MISMATCH"}
                if ph == "await_1":
                    state_box["phase"] = "between"
                elif ph == "await_2":
                    state_box["phase"] = "done"
                return 200, {
                    "ok": True,
                    "task_id": "task_int_appr_1",
                    "approval_id": expected_id,
                    "decision": dec,
                }
            return 404, {"ok": False, "error": "not found"}

        async with self.client.ws_connect(f"/ws?token={self._token}") as ws:
            with (
                mock.patch.object(srv, "_ensure_offload_daemon_running", return_value=(True, "")),
                mock.patch.object(srv, "_offload_request_json", side_effect=_fake_interactive_offload),
            ):
                r_send = await self.client.post(
                    "/api/chat/send",
                    headers=self._auth_headers(),
                    json={
                        "conversation_id": "__new__",
                        "prompt": "读取快照并修复 hello.py",
                        "model": "gemini-web:task:4-neon",
                        "gemini_web_use_mcp": True,
                    },
                )
                self.assertEqual(r_send.status, 200)
                send_d = await r_send.json()
                cid = send_d["conversation_id"]
                run_id = send_d["run_id"]

                # Wait for first run_approval_required WS event
                req_ev_1 = None
                for _ in range(40):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        if ev.get("type") == "run_approval_required" and ev.get("conversation_id") == cid:
                            req_ev_1 = ev
                            break
                self.assertIsNotNone(req_ev_1)
                assert req_ev_1 is not None
                self.assertEqual(req_ev_1["run_id"], run_id)
                self.assertEqual(req_ev_1["offload_task_id"], "task_int_appr_1")
                self.assertEqual(req_ev_1["provider"], "gemini_web")
                self.assertEqual(req_ev_1["approval"]["approval_id"], appr_1["approval_id"])
                self.assertEqual(req_ev_1["approval"]["tool_name"], "workspace_snapshot")
                self.assertEqual(len(req_ev_1["approval"]["buttons"]), 3)

                # Verify interactive_approval=True was dispatched to 18796
                self.assertEqual(len(state_box["run_payloads"]), 1)
                self.assertTrue(state_box["run_payloads"][0]["interactive_approval"])

                # Verify reload hydration via GET /api/conversations/{cid}
                r_det = await self.client.get(f"/api/conversations/{cid}", headers=self._auth_headers())
                self.assertEqual(r_det.status, 200)
                conv_det = (await r_det.json())["conversation"]
                self.assertIsNotNone(conv_det["activeRun"])
                self.assertEqual(conv_det["activeRun"]["pending_approval"]["approval_id"], appr_1["approval_id"])
                self.assertEqual(conv_det["pending_approval"]["approval_id"], appr_1["approval_id"])
                self.assertEqual(conv_det["activeRun"]["stage"], "awaiting_approval")

                # Verify WS reconnect hydration (hello + run_sync include pending_approval)
                async with self.client.ws_connect(f"/ws?token={self._token}") as ws2:
                    hello_msg = json.loads((await asyncio.wait_for(ws2.receive(), timeout=2.0)).data)
                    self.assertEqual(hello_msg["type"], "hello")
                    ar_hits = [a for a in hello_msg["active_runs"] if a.get("conversation_id") == cid]
                    self.assertEqual(len(ar_hits), 1)
                    self.assertEqual(ar_hits[0]["pending_approval"]["approval_id"], appr_1["approval_id"])
                    sync_msg = json.loads((await asyncio.wait_for(ws2.receive(), timeout=2.0)).data)
                    self.assertEqual(sync_msg["type"], "run_sync")
                    self.assertEqual(sync_msg["pending_approval"]["approval_id"], appr_1["approval_id"])

                # Test 502 error handling when 18796 is temporarily unreachable
                state_box["simulate_503"] = True
                r_502 = await self.client.post(
                    "/api/chat/approval",
                    headers=self._auth_headers(),
                    json={"conversation_id": cid, "approval_id": appr_1["approval_id"], "decision": "allow"},
                )
                self.assertEqual(r_502.status, 502)
                self.assertEqual((await r_502.json())["error_code"], "DAEMON_OFFLINE")
                state_box["simulate_503"] = False

                # Test 409 mismatch pass-through
                r_409 = await self.client.post(
                    "/api/chat/approval",
                    headers=self._auth_headers(),
                    json={"conversation_id": cid, "approval_id": "appr_wrong", "decision": "allow"},
                )
                self.assertEqual(r_409.status, 409)
                self.assertEqual((await r_409.json())["error_code"], "APPROVAL_ID_MISMATCH")

                # Submit approval #1 ("allow")
                r_ap1 = await self.client.post(
                    "/api/chat/approval",
                    headers=self._auth_headers(),
                    json={"conversation_id": cid, "approval_id": appr_1["approval_id"], "decision": "allow"},
                )
                self.assertEqual(r_ap1.status, 200)
                ap1_d = await r_ap1.json()
                self.assertTrue(ap1_d["ok"])
                self.assertEqual(ap1_d["decision"], "allow")
                self.assertEqual(ap1_d["approval_id"], appr_1["approval_id"])
                self.assertEqual(ap1_d["offload_task_id"], "task_int_appr_1")

                # Wait for run_approval_resolved for approval #1
                res_ev_1 = None
                for _ in range(40):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        if ev.get("type") == "run_approval_resolved" and ev.get("conversation_id") == cid:
                            res_ev_1 = ev
                            break
                self.assertIsNotNone(res_ev_1)
                assert res_ev_1 is not None
                self.assertEqual(res_ev_1["approval_id"], appr_1["approval_id"])

                # Trigger second sequential approval in same turn
                state_box["phase"] = "await_2"
                req_ev_2 = None
                for _ in range(40):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        if ev.get("type") == "run_approval_required" and ev.get("conversation_id") == cid:
                            req_ev_2 = ev
                            break
                self.assertIsNotNone(req_ev_2)
                assert req_ev_2 is not None
                self.assertEqual(req_ev_2["approval"]["approval_id"], appr_2["approval_id"])
                self.assertEqual(req_ev_2["approval"]["tool_name"], "safe_patch")

                # Submit approval #2 ("always_allow") -> transitions straight to done
                r_ap2 = await self.client.post(
                    "/api/chat/approval",
                    headers=self._auth_headers(),
                    json={"conversation_id": cid, "approval_id": appr_2["approval_id"], "decision": "always_allow"},
                )
                self.assertEqual(r_ap2.status, 200)
                self.assertEqual((await r_ap2.json())["decision"], "always_allow")

                # Collect remaining events until run_done; verify resolved #2 arrives BEFORE run_done
                tail_events: list[dict[str, Any]] = []
                for _ in range(40):
                    msg = await asyncio.wait_for(ws.receive(), timeout=3.0)
                    if msg.type == WSMsgType.TEXT:
                        ev = json.loads(msg.data)
                        if ev.get("conversation_id") == cid:
                            tail_events.append(ev)
                            if ev.get("type") == "run_done":
                                break
                tail_types = [e.get("type") for e in tail_events]
                self.assertIn("run_approval_resolved", tail_types)
                self.assertIn("run_done", tail_types)
                res_idx = tail_types.index("run_approval_resolved")
                done_idx = tail_types.index("run_done")
                self.assertLess(res_idx, done_idx)
                self.assertEqual(tail_events[res_idx]["approval_id"], appr_2["approval_id"])
                self.assertEqual(tail_events[done_idx]["response"], "两步 MCP 审批均已处理，任务完成。")

                # After completion, pending_approval must be cleared
                r_det_after = await self.client.get(f"/api/conversations/{cid}", headers=self._auth_headers())
                self.assertEqual(r_det_after.status, 200)
                conv_after = (await r_det_after.json())["conversation"]
                self.assertIsNone(conv_after["activeRun"])
                self.assertIsNone(conv_after["pending_approval"])

    async def test_gemini_web_interactive_approval_deny_and_direct_switch(self) -> None:
        # 1) Non-gemini_web active run must return 400 NOT_GEMINI_WEB_RUN
        fake_cli_cid = "cli_active_conv_01"
        with srv._ACTIVE_RUNS_LOCK:
            srv._ACTIVE_RUNS[fake_cli_cid] = {
                "run_id": "run_cli_1",
                "cid": fake_cli_cid,
                "display_cid": fake_cli_cid,
                "provider": "antigravity",
                "running": True,
            }
        try:
            r_non_gw = await self.client.post(
                "/api/chat/approval",
                headers=self._auth_headers(),
                json={"conversation_id": fake_cli_cid, "approval_id": "appr_x", "decision": "deny"},
            )
            self.assertEqual(r_non_gw.status, 400)
            self.assertEqual((await r_non_gw.json())["error_code"], "NOT_GEMINI_WEB_RUN")
        finally:
            with srv._ACTIVE_RUNS_LOCK:
                srv._ACTIVE_RUNS.pop(fake_cli_cid, None)

        # 2) Direct approval switch (appr_a -> appr_b without intermediate null) + deny decision
        appr_a = {
            "approval_id": "appr_a_1111",
            "task_id": "task_deny_1",
            "tool_name": "read_file",
            "prompt_text": "允许读取？",
            "buttons": [{"action": "allow", "label": "允许一次"}, {"action": "deny", "label": "拒绝"}],
        }
        appr_b = {
            "approval_id": "appr_b_2222",
            "task_id": "task_deny_1",
            "tool_name": "run_cmd",
            "prompt_text": "允许执行？",
            "buttons": [{"action": "allow", "label": "允许一次"}, {"action": "deny", "label": "拒绝"}],
        }
        st: dict[str, Any] = {"phase": "a", "decisions": []}

        def _fake_deny_flow(
            method: str, path: str, payload: dict[str, Any] | None = None, **kwargs: Any
        ) -> tuple[int, dict[str, Any]]:
            if method == "POST" and path == "/api/tasks/run":
                return 200, {"ok": True, "task_id": "task_deny_1", "status": "queued"}
            if method == "GET" and path == "/api/tasks/task_deny_1":
                if st["phase"] == "a":
                    return 200, {"ok": True, "task_id": "task_deny_1", "status": "running", "stage": "awaiting_approval", "pending_approval": dict(appr_a)}
                if st["phase"] == "b":
                    return 200, {"ok": True, "task_id": "task_deny_1", "status": "running", "stage": "awaiting_approval", "pending_approval": dict(appr_b)}
                return 200, {"ok": True, "task_id": "task_deny_1", "status": "ok", "stage": "done", "pending_approval": None, "reply": "用户已拒绝该工具调用，已优雅结束。"}
            if method == "POST" and path == "/api/tasks/task_deny_1/approval":
                assert isinstance(payload, dict)
                st["decisions"].append(dict(payload))
                if st["phase"] == "a":
                    st["phase"] = "b"
                    return 200, {"ok": True, "task_id": "task_deny_1", "approval_id": "appr_a_1111", "decision": payload["decision"]}
                st["phase"] = "done"
                return 200, {"ok": True, "task_id": "task_deny_1", "approval_id": "appr_b_2222", "decision": payload["decision"]}
            return 404, {"ok": False}

        async with self.client.ws_connect(f"/ws?token={self._token}") as ws:
            with (
                mock.patch.object(srv, "_ensure_offload_daemon_running", return_value=(True, "")),
                mock.patch.object(srv, "_offload_request_json", side_effect=_fake_deny_flow),
            ):
                r_s = await self.client.post(
                    "/api/chat/send",
                    headers=self._auth_headers(),
                    json={"conversation_id": "__new__", "prompt": "测试拒绝", "model": "gemini-web:task:4-neon"},
                )
                self.assertEqual(r_s.status, 200)
                cid = (await r_s.json())["conversation_id"]

                # Wait for appr_a
                for _ in range(30):
                    ev = json.loads((await asyncio.wait_for(ws.receive(), timeout=3.0)).data)
                    if ev.get("type") == "run_approval_required" and ev.get("conversation_id") == cid:
                        self.assertEqual(ev["approval"]["approval_id"], "appr_a_1111")
                        break

                # Approve a (omitting approval_id -> auto-uses current active run pending_approval id) -> switches directly to appr_b
                r_1 = await self.client.post(
                    "/api/chat/approval",
                    headers=self._auth_headers(),
                    json={"conversation_id": cid, "decision": "allow"},
                )
                self.assertEqual(r_1.status, 200)
                self.assertEqual((await r_1.json())["approval_id"], "appr_a_1111")

                # Expect resolved(appr_a) followed by required(appr_b)
                seen_a_res = False
                seen_b_req = False
                for _ in range(30):
                    ev = json.loads((await asyncio.wait_for(ws.receive(), timeout=3.0)).data)
                    if ev.get("conversation_id") != cid:
                        continue
                    if ev.get("type") == "run_approval_resolved" and ev.get("approval_id") == "appr_a_1111":
                        seen_a_res = True
                    elif ev.get("type") == "run_approval_required" and ev.get("approval", {}).get("approval_id") == "appr_b_2222":
                        self.assertTrue(seen_a_res)
                        seen_b_req = True
                        break
                self.assertTrue(seen_a_res and seen_b_req)

                # Deny b -> graceful done
                r_2 = await self.client.post(
                    "/api/chat/approval",
                    headers=self._auth_headers(),
                    json={"conversation_id": cid, "approval_id": "appr_b_2222", "decision": "deny"},
                )
                self.assertEqual(r_2.status, 200)
                self.assertEqual((await r_2.json())["decision"], "deny")

                done_ev = None
                for _ in range(30):
                    ev = json.loads((await asyncio.wait_for(ws.receive(), timeout=3.0)).data)
                    if ev.get("type") == "run_done" and ev.get("conversation_id") == cid:
                        done_ev = ev
                        break
                self.assertIsNotNone(done_ev)
                assert done_ev is not None
                self.assertIn("优雅结束", done_ev["response"])
                self.assertEqual(
                    st["decisions"],
                    [
                        {"decision": "allow", "approval_id": "appr_a_1111"},
                        {"decision": "deny", "approval_id": "appr_b_2222"},
                    ],
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
