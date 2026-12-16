#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit & integration tests for agy_mobile_server.py new backend features:
1. Usage Stats: account_directory, per-conversation accounts, GET /api/usage/conversation/{cid}
2. QQ Bidirectional Drop Inbox: /api/qq-drop/inbox, /delete, /config, /push & security guards
3. Resumable Chunked Upload: /api/upload/chunk, /api/upload/finish, stale chunk cleanup & /api/upload compat
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
import pathlib
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

PROJECT_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import agy_mobile_server as srv  # noqa: E402


def _make_scratch_tempdir(prefix: str) -> pathlib.Path:
    scratch_root = PROJECT_DIR.parent.parent / "scratch"
    base = scratch_root if scratch_root.is_dir() else PROJECT_DIR
    return pathlib.Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))


def _create_mock_quota_db(db_path: pathlib.Path, rows: list[tuple], meta_rows: list[tuple] | None = None) -> None:
    con = sqlite3.connect(str(db_path))
    con.execute(
        """
        CREATE TABLE turns (
            client TEXT,
            sid TEXT,
            turn INTEGER,
            tokens INTEGER,
            g5 REAL,
            gw REAL,
            p5 REAL,
            pw REAL,
            first_ts REAL,
            last_ts REAL,
            steps INTEGER,
            input INTEGER,
            output INTEGER,
            cache INTEGER,
            cost REAL,
            model TEXT,
            model_label TEXT,
            account TEXT,
            tier TEXT,
            user_text TEXT,
            origin TEXT,
            subagent_tokens INTEGER,
            subagent_steps INTEGER,
            xgrp_p5 REAL,
            xgrp_pw REAL
        )
        """
    )
    con.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
    con.executemany(
        """
        INSERT INTO turns (
            client, sid, turn, tokens, g5, gw, p5, pw, first_ts, last_ts,
            steps, input, output, cache, cost, model, model_label,
            account, tier, user_text, origin, subagent_tokens, subagent_steps,
            xgrp_p5, xgrp_pw
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        rows,
    )
    if meta_rows:
        con.executemany("INSERT INTO meta (k, v) VALUES (?, ?)", meta_rows)
    con.commit()
    con.close()


def _write_transcript(
    brain_root: pathlib.Path,
    cid: str,
    turns: list[tuple[float, str, str, int, int, int]],
) -> pathlib.Path:
    log_dir = brain_root / cid / ".system_generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    tf = log_dir / "transcript.jsonl"
    lines: list[str] = []
    for idx, (ts_val, user_txt, model_id, in_t, ca_t, out_t) in enumerate(turns, start=1):
        u_iso = datetime.fromtimestamp(ts_val, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        p_iso = datetime.fromtimestamp(ts_val + 2.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(
            json.dumps(
                {
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "step_index": idx * 2 - 1,
                    "created_at": u_iso,
                    "content": user_txt,
                },
                ensure_ascii=False,
            )
        )
        lines.append(
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "step_index": idx * 2,
                    "created_at": p_iso,
                    "model": model_id,
                    "input_tokens": in_t,
                    "cache_read_tokens": ca_t,
                    "output_tokens": out_t,
                },
                ensure_ascii=False,
            )
        )
    tf.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tf


class _BaseIsolatedServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmpdir = _make_scratch_tempdir("agy_mob_test_")
        self.ws_dir = self.tmpdir / "workspace"
        self.upload_dir = self.ws_dir / "scratch" / "agy_mobile_uploads"
        self.qq_images_dir = self.ws_dir / "scratch" / "qq_images"
        self.qq_drop_files_dir = self.ws_dir / "scratch" / "qq_drop_files"
        self.qq_inbox_file = self.ws_dir / "scratch" / "qq_drop_inbox.json"
        self.qq_bridge_dir = self.ws_dir / "projects" / "hermes-agy-bridge"
        self.qq_cfg_file = self.qq_bridge_dir / "qq_bot_config.json"
        self.desktop_brain = self.tmpdir / "desktop_brain"
        self.cli_brain = self.tmpdir / "cli_brain"
        self.deepseek_brain = self.tmpdir / "deepseek_brain"
        self.gweb_brain = self.tmpdir / "gweb_brain"
        self.cfg_file = self.tmpdir / "mobile_config.json"
        self.quota_db = self.tmpdir / "quota.db"

        for d in (
            self.ws_dir,
            self.upload_dir,
            self.qq_images_dir,
            self.qq_drop_files_dir,
            self.qq_bridge_dir,
            self.desktop_brain,
            self.cli_brain,
            self.deepseek_brain,
            self.gweb_brain,
        ):
            d.mkdir(parents=True, exist_ok=True)

        self.token = "agymob_test_token_0123456789abcdef"
        self.cfg_file.write_text(
            json.dumps(
                {
                    "token": self.token,
                    "default_model": "gemini-4-neon-medium",
                    "desktop_to_cli_alias": {},
                    "desktop_bridge_watermark": {},
                    "mobile_own_cids": [],
                    "pinned_cids": [],
                    "archived_cids": [],
                    "conv_reverts": {},
                    "conv_models": {},
                    "custom_titles": {},
                    "permission_mode": "auto",
                    "orchestrator_planner": "",
                    "orchestrator_executor": "",
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        self.auth_headers = {"Authorization": f"Bearer {self.token}"}

        self._patches = [
            mock.patch.object(srv, "WORKSPACE_ROOT", self.ws_dir),
            mock.patch.object(srv, "UPLOAD_DIR", self.upload_dir),
            mock.patch.object(srv, "DESKTOP_BRAIN", self.desktop_brain),
            mock.patch.object(srv, "CLI_BRAIN", self.cli_brain),
            mock.patch.object(srv, "DEEPSEEK_BRAIN", self.deepseek_brain),
            mock.patch.object(srv, "GEMINI_WEB_BRAIN", self.gweb_brain),
            mock.patch.object(srv, "CONFIG_FILE", self.cfg_file),
            mock.patch.object(srv, "_STV_QUOTA_DB_PATH", self.quota_db),
            mock.patch.dict(
                os.environ,
                {
                    "AGY_AUTOSTART_OFFLOAD": "0",
                    "AGY_QQ_BRIDGE_DIR": str(self.qq_bridge_dir),
                    "AGY_QQ_BOT_CONFIG_FILE": str(self.qq_cfg_file),
                    "AGY_QQ_DROP_INBOX_FILE": str(self.qq_inbox_file),
                    "AGY_QQ_IMAGES_DIR": str(self.qq_images_dir),
                    "AGY_QQ_DROP_FILES_DIR": str(self.qq_drop_files_dir),
                },
                clear=False,
            ),
        ]
        for p in self._patches:
            p.start()

        # Clear in-memory caches between tests
        srv._CONFIG_CACHE = None
        srv._ALLOWED_ROOTS_CACHE = None
        srv._PREVIEW_ALLOWED_ROOTS_CACHE = None
        srv._USAGE_GLOBAL_CACHE = None
        with srv._USAGE_CACHE_LOCK:
            srv._USAGE_FILE_CACHE.clear()
        with srv._STV_RATES_CACHE_LOCK:
            srv._STV_RATES_CACHE["ts"] = 0.0
            srv._STV_RATES_CACHE["data"] = None
        with srv._QQ_DROP_LOCK:
            srv._QQ_DROP_DISMISSED_PATHS.clear()
            srv._QQ_DROP_CLEAR_CUTOFF_TS = 0.0
        with srv._QQ_ONEBOT_PROBE_LOCK:
            srv._QQ_ONEBOT_PROBE_CACHE["ts"] = 0.0
            srv._QQ_ONEBOT_PROBE_CACHE["url"] = ""
            srv._QQ_ONEBOT_PROBE_CACHE["online"] = False
        with srv._CONV_SEARCH_CACHE_LOCK:
            srv._CONV_SEARCH_TEXT_CACHE.clear()
        with srv._CONV_META_CACHE_LOCK:
            srv._CONV_META_CACHE.clear()

        app = srv.create_app(mcp_bridge=None)
        # Disable background tasks during isolated unit tests
        app.on_startup.clear()
        app.on_cleanup.clear()
        self.server = TestServer(app)
        await self.server.start_server()
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        try:
            await self.client.close()
        finally:
            await self.server.close()
            for p in reversed(self._patches):
                p.stop()
            srv._CONFIG_CACHE = None
            srv._ALLOWED_ROOTS_CACHE = None
            srv._PREVIEW_ALLOWED_ROOTS_CACHE = None
            srv._USAGE_GLOBAL_CACHE = None
            shutil.rmtree(self.tmpdir, ignore_errors=True)


class TestChunkedUpload(_BaseIsolatedServerTest):
    async def test_auth_required_for_chunked_upload(self) -> None:
        r1 = await self.client.post("/api/upload/chunk?upload_id=abcd1234_test&chunk_index=0&total_chunks=1", data=b"hi")
        self.assertEqual(r1.status, 401)
        r2 = await self.client.post(
            "/api/upload/finish",
            json={"upload_id": "abcd1234_test", "filename": "a.txt", "total_chunks": 1},
        )
        self.assertEqual(r2.status, 401)

    async def test_chunked_upload_happy_path_retry_and_backward_compat(self) -> None:
        part0 = b"A" * 120_000
        part1_bad = b"X" * 120_000
        part1_good = b"B" * 120_000
        part2 = b"C" * 34_567
        expected_bytes = part0 + part1_good + part2
        uid = "up_test_0123456789"

        # Upload chunk 0, chunk 1 (bad), retry chunk 1 (good), chunk 2
        for idx, data in ((0, part0), (1, part1_bad), (1, part1_good), (2, part2)):
            resp = await self.client.post(
                f"/api/upload/chunk?upload_id={uid}&chunk_index={idx}&total_chunks=3",
                data=data,
                headers={**self.auth_headers, "Content-Type": "application/octet-stream"},
            )
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["upload_id"], uid)
            self.assertEqual(body["chunk_index"], idx)
            self.assertEqual(body["received_bytes"], len(data))

        # Finish assembly
        fin = await self.client.post(
            "/api/upload/finish",
            json={
                "upload_id": uid,
                "filename": "sample_photo.png",
                "total_chunks": 3,
                "total_size": len(expected_bytes),
            },
            headers=self.auth_headers,
        )
        self.assertEqual(fin.status, 200)
        fbody = await fin.json()
        self.assertTrue(fbody["ok"])
        self.assertEqual(fbody["name"], "sample_photo.png")
        self.assertEqual(fbody["size"], len(expected_bytes))
        self.assertTrue(fbody["is_image"])
        self.assertIn("/api/files/preview?path=", fbody["preview_url"])
        self.assertIn("/api/files/download?path=", fbody["download_url"])

        out_path = pathlib.Path(fbody["path"])
        self.assertTrue(out_path.is_file())
        self.assertEqual(hashlib.sha256(out_path.read_bytes()).hexdigest(), hashlib.sha256(expected_bytes).hexdigest())
        self.assertFalse((self.upload_dir / ".chunks" / uid).exists())

        # Backward-compatible single-POST /api/upload
        form = FormData()
        form.add_field("file", b"legacy payload", filename="legacy.txt", content_type="text/plain")
        leg = await self.client.post("/api/upload", data=form, headers=self.auth_headers)
        self.assertEqual(leg.status, 200)
        lbody = await leg.json()
        self.assertTrue(lbody["ok"])
        self.assertEqual(lbody["size"], len(b"legacy payload"))
        self.assertEqual(pathlib.Path(lbody["path"]).read_bytes(), b"legacy payload")

    async def test_chunked_upload_validation_and_limits(self) -> None:
        # Invalid upload_id (traversal / too short / bad chars)
        for bad_id in ("../escape01", "short", "bad/slash123", "bad\\slash123", "has space 123"):
            r = await self.client.post(
                f"/api/upload/chunk?upload_id={bad_id}&chunk_index=0&total_chunks=1",
                data=b"abc",
                headers=self.auth_headers,
            )
            self.assertEqual(r.status, 400, f"expected 400 for bad upload_id={bad_id!r}")

        # Out-of-range chunk_index / total_chunks (max 1024 chunks, index 0..1023)
        r_oob = await self.client.post(
            "/api/upload/chunk?upload_id=valid_id_1234&chunk_index=2&total_chunks=2",
            data=b"abc",
            headers=self.auth_headers,
        )
        self.assertEqual(r_oob.status, 400)

        r_ok_1023 = await self.client.post(
            "/api/upload/chunk?upload_id=valid_id_1024&chunk_index=1023&total_chunks=1024",
            data=b"abc",
            headers=self.auth_headers,
        )
        self.assertEqual(r_ok_1023.status, 200)

        r_tc = await self.client.post(
            "/api/upload/chunk?upload_id=valid_id_1234&chunk_index=0&total_chunks=1025",
            data=b"abc",
            headers=self.auth_headers,
        )
        self.assertEqual(r_tc.status, 400)
        self.assertEqual(srv.APP_VERSION, "1.9.26")
        self.assertEqual(srv.APK_FILENAME, "Antigravity-Mobile-Universal-v2.24.apk")
        self.assertEqual(srv._DEFAULT_APK_VERSION_CODE, 55)
        self.assertIn("Antigravity-Mobile-Universal-v2.23.apk", srv._APK_FALLBACK_FILENAMES)

        # Oversized single chunk (>4MB, patched to 10KB for fast test)
        with mock.patch.object(srv, "_UPLOAD_CHUNK_MAX_BYTES", 1024):
            r_big = await self.client.post(
                "/api/upload/chunk?upload_id=valid_id_big1&chunk_index=0&total_chunks=1",
                data=b"z" * 2048,
                headers=self.auth_headers,
            )
            self.assertEqual(r_big.status, 413)

        # Oversized total dir (>50MB, patched to 1500B for fast test)
        with mock.patch.object(srv, "_UPLOAD_TOTAL_MAX_BYTES", 1500):
            r_c0 = await self.client.post(
                "/api/upload/chunk?upload_id=valid_id_tot1&chunk_index=0&total_chunks=2",
                data=b"a" * 1000,
                headers=self.auth_headers,
            )
            self.assertEqual(r_c0.status, 200)
            r_c1 = await self.client.post(
                "/api/upload/chunk?upload_id=valid_id_tot1&chunk_index=1&total_chunks=2",
                data=b"b" * 1000,
                headers=self.auth_headers,
            )
            self.assertEqual(r_c1.status, 413)

        # Missing chunk on finish
        r_m0 = await self.client.post(
            "/api/upload/chunk?upload_id=valid_id_miss&chunk_index=0&total_chunks=2",
            data=b"part0",
            headers=self.auth_headers,
        )
        self.assertEqual(r_m0.status, 200)
        r_fin_miss = await self.client.post(
            "/api/upload/finish",
            json={"upload_id": "valid_id_miss", "filename": "m.bin", "total_chunks": 2},
            headers=self.auth_headers,
        )
        self.assertEqual(r_fin_miss.status, 400)
        miss_body = await r_fin_miss.json()
        self.assertEqual(miss_body.get("missing_chunks"), [1])

        # Mismatched total_size on finish
        r_m1 = await self.client.post(
            "/api/upload/chunk?upload_id=valid_id_miss&chunk_index=1&total_chunks=2",
            data=b"part1",
            headers=self.auth_headers,
        )
        self.assertEqual(r_m1.status, 200)
        r_bad_sz = await self.client.post(
            "/api/upload/finish",
            json={"upload_id": "valid_id_miss", "filename": "m.bin", "total_chunks": 2, "total_size": 999},
            headers=self.auth_headers,
        )
        self.assertEqual(r_bad_sz.status, 400)

    async def test_stale_chunk_cleanup(self) -> None:
        chunks_root = self.upload_dir / ".chunks"
        stale_dir = chunks_root / "stale_session_0001"
        fresh_dir = chunks_root / "fresh_session_0002"
        stale_dir.mkdir(parents=True, exist_ok=True)
        fresh_dir.mkdir(parents=True, exist_ok=True)
        stale_part = stale_dir / "00000.part"
        fresh_part = fresh_dir / "00000.part"
        stale_part.write_bytes(b"old")
        fresh_part.write_bytes(b"new")

        old_ts = time.time() - 3 * 3600.0
        os.utime(stale_part, (old_ts, old_ts))
        os.utime(stale_dir, (old_ts, old_ts))

        removed = srv._cleanup_stale_upload_chunks(max_age_sec=7200.0, force=True)
        self.assertEqual(removed, 1)
        self.assertFalse(stale_dir.exists())
        self.assertTrue(fresh_dir.exists())


class TestUsageAccountsAndTurns(_BaseIsolatedServerTest):
    async def test_usage_summary_accounts_and_paginated_turns_with_alias_and_live_merge(self) -> None:
        now = time.time()
        desk_cid = "11111111-2222-3333-4444-555555555555"
        cli_alias_cid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        unrec_cid = "99999999-8888-7777-6666-555555555555"

        # Register desktop_to_cli_alias in isolated mobile_config.json
        cfg = json.loads(self.cfg_file.read_text(encoding="utf-8"))
        cfg["desktop_to_cli_alias"] = {desk_cid: cli_alias_cid}
        self.cfg_file.write_text(json.dumps(cfg), encoding="utf-8")
        srv._CONFIG_CACHE = None

        # Populate quota.db:
        # - Turns 1..2 on desk_cid are 10 days old (outside 5h window) under bob.ops@example.com (Pro)
        # - Turns 3..5 on desk_cid are recent (1h..30m ago) under alice.dev@example.com (Ultra)
        # - Turn 1 on cli_alias_cid is 10m ago under bob.ops@example.com (Pro)
        t_old1 = now - 10 * 86400.0
        t_old2 = now - 9 * 86400.0
        t_r1 = now - 3600.0
        t_r2 = now - 2400.0
        t_r3 = now - 1200.0
        t_cli = now - 600.0

        db_rows = [
            ("antigravity", desk_cid, 1, 100000, 0.2, 0.05, 0.2, 0.05, t_old1, t_old1 + 5, 2, 20000, 5000, 75000, 0.15, "gemini-4-carbon", "Gemini 4 Carbon", "bob.ops@example.com", "Google AI Pro", "old question 1", "desktop", 0, 0, 0.0, 0.0),
            ("antigravity", desk_cid, 2, 120000, 0.25, 0.06, 0.25, 0.06, t_old2, t_old2 + 5, 2, 25000, 5000, 90000, 0.18, "gemini-4-carbon", "Gemini 4 Carbon", "bob.ops@example.com", "Google AI Pro", "old question 2", "desktop", 0, 0, 0.0, 0.0),
            ("antigravity", desk_cid, 3, 300000, 0.5, 0.12, 0.5, 0.12, t_r1, t_r1 + 8, 4, 50000, 10000, 240000, 0.40, "gemini-4-neon", "Gemini 4 Neon (High)", "alice.dev@example.com", "Google AI Ultra", "recent turn 3", "desktop", 50000, 3, 0.0, 0.0),
            ("antigravity", desk_cid, 4, 400000, 0.7, 0.18, 0.7, 0.18, t_r2, t_r2 + 8, 5, 60000, 15000, 325000, 0.55, "gemini-4-neon", "Gemini 4 Neon (High)", "alice.dev@example.com", "Google AI Ultra", "recent turn 4", "desktop", 0, 0, 0.0, 0.0),
            ("antigravity", desk_cid, 5, 500000, 0.9, 0.22, 0.9, 0.22, t_r3, t_r3 + 8, 6, 80000, 20000, 400000, 0.70, "gemini-4-neon", "Gemini 4 Neon (XHigh)", "alice.dev@example.com", "Google AI Ultra", "recent turn 5", "desktop", 100000, 5, 0.0, 0.0),
            ("antigravity", cli_alias_cid, 1, 200000, 0.4, 0.10, 0.4, 0.10, t_cli, t_cli + 6, 3, 40000, 10000, 150000, 0.30, "gemini-4-hydrogen", "Gemini 4 Hydrogen", "bob.ops@example.com", "Google AI Pro", "aliased mobile turn", "mobile", 0, 0, 0.0, 0.0),
        ]
        _create_mock_quota_db(self.quota_db, db_rows)

        # Write transcripts: desk_cid (5 turns matching DB), cli_alias_cid (1 DB turn + 1 brand-new <20s live turn!), and unrec_cid (not in DB)
        _write_transcript(
            self.desktop_brain,
            desk_cid,
            [
                (t_old1, "old question 1", "gemini-4-carbon-high", 20000, 75000, 5000),
                (t_old2, "old question 2", "gemini-4-carbon-high", 25000, 90000, 5000),
                (t_r1, "recent turn 3", "gemini-4-neon-high", 50000, 240000, 10000),
                (t_r2, "recent turn 4", "gemini-4-neon-high", 60000, 325000, 15000),
                (t_r3, "recent turn 5", "gemini-4-neon-xhigh", 80000, 400000, 20000),
            ],
        )
        t_live = now - 5.0
        _write_transcript(
            self.cli_brain,
            cli_alias_cid,
            [
                (t_cli, "aliased mobile turn", "gemini-4-hydrogen-high", 40000, 150000, 10000),
                (t_live, "brand new live turn not in db yet", "gemini-4-neon-high", 30000, 120000, 8000),
            ],
        )
        _write_transcript(
            self.desktop_brain,
            unrec_cid,
            [(now - 120.0, "unrecorded conv prompt", "gemini-4-neon-medium", 10000, 80000, 2000)],
        )

        fake_hub = {
            "ok": True,
            "email": "alice.dev@example.com",
            "tier_name": "Google AI Ultra",
            "plan_name": "Google AI Ultra",
        }
        with mock.patch.object(srv, "discover_desktop_hub_status", return_value=fake_hub), \
             mock.patch.object(srv, "_fetch_optional_external_quota", return_value={"available": False}), \
             mock.patch.object(srv, "_fetch_deepseek_usage_and_balance", return_value={"available": False}):

            # 1. Test GET /api/usage
            u_resp = await self.client.get("/api/usage?force=1", headers=self.auth_headers)
            self.assertEqual(u_resp.status, 200)
            u_data = await u_resp.json()
            self.assertTrue(u_data["ok"])
            acc_dir = u_data["account_directory"]
            self.assertIn("alice.dev@example.com", acc_dir)
            self.assertIn("bob.ops@example.com", acc_dir)
            self.assertEqual(acc_dir["alice.dev@example.com"]["prefix"], "alice.dev")
            self.assertEqual(acc_dir["alice.dev@example.com"]["short"], "账号 1")
            self.assertEqual(acc_dir["alice.dev@example.com"]["tier"], "Ultra")
            self.assertEqual(acc_dir["alice.dev@example.com"]["index"], 1)
            self.assertEqual(acc_dir["bob.ops@example.com"]["short"], "账号 2")
            self.assertEqual(acc_dir["bob.ops@example.com"]["tier"], "Pro")

            all_convs = {c["id"]: c for c in u_data["window_all"]["conversations"]}
            self.assertIn(desk_cid, all_convs)
            self.assertIn(unrec_cid, all_convs)
            # Multi-account conversation has BOTH alice & bob merged across desktop + cli alias
            desk_accs = {a["email"]: a for a in all_convs[desk_cid]["accounts"]}
            self.assertEqual(set(desk_accs.keys()), {"alice.dev@example.com", "bob.ops@example.com"})
            self.assertEqual(desk_accs["alice.dev@example.com"]["turns"], 3)
            self.assertEqual(desk_accs["bob.ops@example.com"]["turns"], 3)
            # Unrecorded conversation falls back to live hub account
            self.assertEqual(len(all_convs[unrec_cid]["accounts"]), 1)
            self.assertEqual(all_convs[unrec_cid]["accounts"][0]["email"], "alice.dev@example.com")

            # 2. Test GET /api/usage/conversation/{cid} auth & bad cid
            r_unauth = await self.client.get(f"/api/usage/conversation/{desk_cid}")
            self.assertEqual(r_unauth.status, 401)
            r_badcid = await self.client.get("/api/usage/conversation/bad$cid", headers=self.auth_headers)
            self.assertEqual(r_badcid.status, 400)

            # 3. Test window=5h, scope=window, pagination offset=0 limit=3
            # Total turns = 7 (5 desk DB + 1 cli DB + 1 live transcript); in 5h window = 5 (turns 3..7)
            p1 = await self.client.get(
                f"/api/usage/conversation/{desk_cid}?win=5h&scope=window&offset=0&limit=3",
                headers=self.auth_headers,
            )
            self.assertEqual(p1.status, 200)
            d1 = await p1.json()
            self.assertTrue(d1["ok"])
            self.assertEqual(d1["conversation_id"], desk_cid)
            self.assertEqual(d1["total_turns"], 7)
            self.assertEqual(d1["window_turns"], 5)
            self.assertEqual(d1["returned_total"], 5)
            self.assertEqual(d1["offset"], 0)
            self.assertEqual(d1["limit"], 3)
            self.assertTrue(d1["has_more"])
            self.assertEqual(d1["next_offset"], 3)
            self.assertEqual(len(d1["turns"]), 3)
            # Newest-first: first item is live transcript turn!
            t0 = d1["turns"][0]
            self.assertIn("brand new live turn", t0["user_text"])
            self.assertEqual(t0["account"]["email"], "alice.dev@example.com")
            self.assertEqual(t0["account"]["short"], "账号 1")
            self.assertTrue(t0["in_window"])
            for req_key in (
                "turn", "first_ts", "last_ts", "last_at", "account", "model", "model_label",
                "tokens", "input_tokens", "output_tokens", "cache_read_tokens", "cache_hit_pct",
                "steps", "subagent_tokens", "subagent_steps", "quota_5h_pct", "quota_week_pct",
                "cost_usd", "cost_cny", "user_text", "origin", "in_window",
            ):
                self.assertIn(req_key, t0)
            # Verify strictly descending turn order
            self.assertGreater(d1["turns"][0]["turn"], d1["turns"][1]["turn"])
            self.assertGreater(d1["turns"][1]["turn"], d1["turns"][2]["turn"])

            # Page 2: offset=3, limit=3 -> remaining 2 turns in window
            p2 = await self.client.get(
                f"/api/usage/conversation/{desk_cid}?win=5h&scope=window&offset=3&limit=3",
                headers=self.auth_headers,
            )
            self.assertEqual(p2.status, 200)
            d2 = await p2.json()
            self.assertEqual(len(d2["turns"]), 2)
            self.assertFalse(d2["has_more"])
            self.assertEqual(d2["next_offset"], 5)
            self.assertTrue(all(t["in_window"] for t in d2["turns"]))

            # Query via aliased CLI ID with scope=all -> returns all 7 turns including in_window=False old turns
            p_all = await self.client.get(
                f"/api/usage/conversation/{cli_alias_cid}?win=5h&scope=all&offset=0&limit=10",
                headers=self.auth_headers,
            )
            self.assertEqual(p_all.status, 200)
            dall = await p_all.json()
            self.assertEqual(dall["conversation_id"], cli_alias_cid)
            self.assertEqual(dall["total_turns"], 7)
            self.assertEqual(dall["window_turns"], 5)
            self.assertEqual(dall["returned_total"], 7)
            self.assertFalse(dall["has_more"])
            in_win_flags = [t["in_window"] for t in dall["turns"]]
            self.assertEqual(in_win_flags.count(True), 5)
            self.assertEqual(in_win_flags.count(False), 2)


class TestQQDropInbox(_BaseIsolatedServerTest):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.onebot_calls: list[dict] = []
        self.fail_send_private_msg = False
        self.expected_onebot_token = "test_onebot_secret_tok_98765"

        # Create isolated qq_bot_config.json + onebot.json
        self.qq_cfg_file.write_text(
            json.dumps(
                {
                    "bot_enabled": True,
                    "owner_qqs": ["9000012345"],
                    "home_channel": "9000012345",
                    "qq_drop_mode": "auto_media",
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        ob_cfg = self.qq_bridge_dir / "qq_env" / "SnowLuma" / "config" / "onebot.json"
        ob_cfg.parent.mkdir(parents=True, exist_ok=True)
        ob_cfg.write_text(
            json.dumps(
                {
                    "networks": {
                        "httpServers": [
                            {
                                "name": "test-http",
                                "enabled": True,
                                "host": "127.0.0.1",
                                "port": 3000,
                                "accessToken": self.expected_onebot_token,
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

        # Start real loopback mock OneBot server
        ob_app = web.Application()

        async def _ob_get_status(req: web.Request) -> web.Response:
            self.onebot_calls.append({"action": "get_status", "auth": req.headers.get("Authorization", "")})
            return web.json_response({"status": "ok", "retcode": 0, "data": {"online": True, "good": True}})

        async def _ob_send_private(req: web.Request) -> web.Response:
            body = await req.json()
            self.onebot_calls.append({"action": "send_private_msg", "auth": req.headers.get("Authorization", ""), "body": body})
            if self.fail_send_private_msg:
                return web.json_response({"status": "failed", "retcode": 1200, "wording": "mock image send failure"})
            return web.json_response({"status": "ok", "retcode": 0, "data": {"message_id": 4242}})

        async def _ob_upload_file(req: web.Request) -> web.Response:
            body = await req.json()
            self.onebot_calls.append({"action": "upload_private_file", "auth": req.headers.get("Authorization", ""), "body": body})
            return web.json_response({"status": "ok", "retcode": 0, "data": {}})

        ob_app.router.add_get("/get_status", _ob_get_status)
        ob_app.router.add_post("/send_private_msg", _ob_send_private)
        ob_app.router.add_post("/upload_private_file", _ob_upload_file)
        self.ob_server = TestServer(ob_app)
        await self.ob_server.start_server()
        self.ob_url = f"http://127.0.0.1:{self.ob_server.port}"
        self._ob_env_patch = mock.patch.dict(os.environ, {"AGY_QQ_ONEBOT_URL": self.ob_url}, clear=False)
        self._ob_env_patch.start()

    async def asyncTearDown(self) -> None:
        self._ob_env_patch.stop()
        await self.ob_server.close()
        await super().asyncTearDown()

    async def test_server_info_and_qq_drop_detection(self) -> None:
        with mock.patch.object(srv, "check_qqbot_available", return_value=False), \
             mock.patch.object(srv, "check_offload_available", return_value=False), \
             mock.patch.object(srv, "discover_desktop_hub_status", return_value={"ok": False}), \
             mock.patch.object(srv, "_get_latest_apk_update_info", return_value={}):
            r = await self.client.get("/api/server-info", headers=self.auth_headers)
            self.assertEqual(r.status, 200)
            body = await r.json()
            self.assertTrue(body["qq_drop_available"])
            self.assertTrue(body["qq_drop_online"])
            self.assertEqual(body["qq_drop_mode"], "auto_media")
            self.assertTrue(body["chunked_upload"])

            # When neither config nor OneBot exists -> qq_drop_available == False
            self.qq_cfg_file.unlink()
            with mock.patch.dict(os.environ, {"AGY_QQ_ONEBOT_URL": "http://127.0.0.1:1"}, clear=False):
                with srv._QQ_ONEBOT_PROBE_LOCK:
                    srv._QQ_ONEBOT_PROBE_CACHE["ts"] = 0.0
                r2 = await self.client.get("/api/server-info", headers=self.auth_headers)
                self.assertEqual(r2.status, 200)
                b2 = await r2.json()
                self.assertFalse(b2["qq_drop_available"])
                self.assertTrue(b2["chunked_upload"])

    async def test_inbox_fallback_scan_security_filter_and_delete(self) -> None:
        # Unauth blocked
        r0 = await self.client.get("/api/qq-drop/inbox")
        self.assertEqual(r0.status, 401)

        # Create legitimate files + sensitive/outside traps
        img_file = self.qq_images_dir / "photo_1.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        scan_file = self.qq_drop_files_dir / "notes.txt"
        scan_file.write_text("hello from qq drop", encoding="utf-8")
        sens_file = self.qq_drop_files_dir / ".env"
        sens_file.write_text("API_KEY=secret", encoding="utf-8")
        cred_file = self.qq_drop_files_dir / "credentials.json"
        cred_file.write_text("{}", encoding="utf-8")
        outside_file = self.ws_dir / "outside.txt"
        outside_file.write_text("not in qq drop", encoding="utf-8")

        now = time.time()
        self.qq_inbox_file.write_text(
            json.dumps(
                [
                    {
                        "id": "qqd_1001_abcd",
                        "name": "photo_1.png",
                        "path": img_file.resolve().as_posix(),
                        "size": img_file.stat().st_size,
                        "mime": "image/png",
                        "is_image": True,
                        "ts": now - 10.0,
                        "source": "silent_drop",
                    },
                    {
                        "id": "qqd_missing",
                        "name": "gone.png",
                        "path": (self.qq_images_dir / "gone.png").as_posix(),
                        "ts": now - 5.0,
                        "source": "silent_drop",
                    },
                    {
                        "id": "qqd_sens",
                        "name": "credentials.json",
                        "path": cred_file.resolve().as_posix(),
                        "ts": now - 3.0,
                        "source": "silent_drop",
                    },
                    {
                        "id": "qqd_outside",
                        "name": "outside.txt",
                        "path": outside_file.resolve().as_posix(),
                        "ts": now - 2.0,
                        "source": "silent_drop",
                    },
                    {
                        "id": "qqd_trav",
                        "name": "trav",
                        "path": "../mobile_config.json",
                        "ts": now - 1.0,
                        "source": "silent_drop",
                    },
                ]
            ),
            encoding="utf-8",
        )

        r = await self.client.get("/api/qq-drop/inbox?limit=40", headers=self.auth_headers)
        self.assertEqual(r.status, 200)
        data = await r.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["available"])
        self.assertTrue(data["online"])
        self.assertEqual(data["qq_drop_mode"], "auto_media")
        names = [it["name"] for it in data["items"]]
        # Only photo_1.png (indexed) + notes.txt (fallback scan) should appear; sensitive/missing/outside/traversal blocked!
        self.assertEqual(set(names), {"photo_1.png", "notes.txt"})
        by_name = {it["name"]: it for it in data["items"]}
        self.assertEqual(by_name["photo_1.png"]["id"], "qqd_1001_abcd")
        self.assertEqual(by_name["photo_1.png"]["source"], "silent_drop")
        self.assertTrue(by_name["photo_1.png"]["is_image"])
        self.assertIn("/api/files/preview?path=", by_name["photo_1.png"]["preview_url"])
        self.assertEqual(by_name["notes.txt"]["source"], "scan")

        # Allowed roots & chat attachment validation accept qq drop files, block sensitive files
        valid_paths, err = srv._validate_chat_attachments([img_file.as_posix(), scan_file.as_posix()])
        self.assertIsNotNone(valid_paths)
        self.assertEqual(err, "")
        self.assertEqual(len(valid_paths), 2)
        bad_paths, bad_err = srv._validate_chat_attachments([cred_file.as_posix()])
        self.assertIsNone(bad_paths)
        self.assertTrue(bool(bad_err))

        # Preview route allows qq_drop_files
        prev = await self.client.get(by_name["notes.txt"]["preview_url"], headers=self.auth_headers)
        self.assertEqual(prev.status, 200)

        # Single delete removes indexed item atomically and prevents scan resurrection
        d1 = await self.client.post("/api/qq-drop/delete", json={"id": "qqd_1001_abcd"}, headers=self.auth_headers)
        self.assertEqual(d1.status, 200)
        self.assertEqual((await d1.json())["removed"], 1)
        # Verify qq_drop_inbox.json remains a JSON list
        disk_inbox = json.loads(self.qq_inbox_file.read_text(encoding="utf-8"))
        self.assertIsInstance(disk_inbox, list)
        self.assertFalse(any(e.get("id") == "qqd_1001_abcd" for e in disk_inbox))

        r_after1 = await self.client.get("/api/qq-drop/inbox", headers=self.auth_headers)
        self.assertEqual([it["name"] for it in (await r_after1.json())["items"]], ["notes.txt"])

        # clear_all clears remaining items and blocks old fallback scan resurrection
        d2 = await self.client.post("/api/qq-drop/delete", json={"clear_all": True}, headers=self.auth_headers)
        self.assertEqual(d2.status, 200)
        self.assertGreaterEqual((await d2.json())["removed"], 1)
        r_after2 = await self.client.get("/api/qq-drop/inbox", headers=self.auth_headers)
        self.assertEqual((await r_after2.json())["items"], [])

    async def test_qq_drop_config_atomic_update(self) -> None:
        r_bad = await self.client.post("/api/qq-drop/config", json={"qq_drop_mode": "bogus"}, headers=self.auth_headers)
        self.assertEqual(r_bad.status, 400)

        for mode in ("cmd_only", "off", "auto_media"):
            r = await self.client.post("/api/qq-drop/config", json={"qq_drop_mode": mode}, headers=self.auth_headers)
            self.assertEqual(r.status, 200)
            self.assertEqual((await r.json())["qq_drop_mode"], mode)
            saved = json.loads(self.qq_cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["qq_drop_mode"], mode)
            # Existing fields preserved untouched
            self.assertEqual(saved["owner_qqs"], ["9000012345"])
            self.assertTrue(saved["bot_enabled"])

    async def test_qq_drop_push_image_fallback_file_and_security(self) -> None:
        img_p = self.ws_dir / "diagram.png"
        img_p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 128)
        pdf_p = self.ws_dir / "report.pdf"
        pdf_p.write_bytes(b"%PDF-1.4\nhello")
        env_p = self.ws_dir / ".env"
        env_p.write_text("SECRET=123456", encoding="utf-8")

        # 1. Image <= 10MB -> send_private_msg with image segment + dynamic owner QQ + OneBot Bearer token
        r_img = await self.client.post("/api/qq-drop/push", json={"path": img_p.as_posix()}, headers=self.auth_headers)
        self.assertEqual(r_img.status, 200)
        b_img = await r_img.json()
        self.assertTrue(b_img["ok"])
        self.assertEqual(b_img["action"], "send_private_msg")
        last_call = self.onebot_calls[-1]
        self.assertEqual(last_call["action"], "send_private_msg")
        self.assertEqual(last_call["auth"], f"Bearer {self.expected_onebot_token}")
        self.assertEqual(last_call["body"]["user_id"], 9000012345)
        self.assertEqual(last_call["body"]["message"][0]["type"], "image")
        self.assertTrue(last_call["body"]["message"][0]["data"]["file"].startswith("file:///"))

        # 2. Image send_private_msg failure -> automatic fallback to upload_private_file
        self.fail_send_private_msg = True
        r_fb = await self.client.post("/api/qq-drop/push", json={"path": img_p.as_posix()}, headers=self.auth_headers)
        self.assertEqual(r_fb.status, 200)
        b_fb = await r_fb.json()
        self.assertTrue(b_fb["ok"])
        self.assertEqual(b_fb["action"], "upload_private_file")
        self.assertTrue(b_fb.get("fallback"))
        self.fail_send_private_msg = False

        # 3. Non-image file -> upload_private_file directly
        r_pdf = await self.client.post("/api/qq-drop/push", json={"path": pdf_p.as_posix()}, headers=self.auth_headers)
        self.assertEqual(r_pdf.status, 200)
        b_pdf = await r_pdf.json()
        self.assertEqual(b_pdf["action"], "upload_private_file")
        pdf_call = self.onebot_calls[-1]
        self.assertEqual(pdf_call["action"], "upload_private_file")
        self.assertEqual(pdf_call["body"]["user_id"], 9000012345)
        self.assertEqual(pdf_call["body"]["name"], "report.pdf")

        # 4. Security guards: sensitive files, traversal, UNC paths, outside-workspace files MUST be blocked (403)
        calls_before = len(self.onebot_calls)
        for bad_path in (
            env_p.as_posix(),
            self.cfg_file.as_posix(),
            "../mobile_config.json",
            "\\\\127.0.0.1\\c$\\Windows\\win.ini",
            "//evil-host/share/file.txt",
            "C:/Windows/System32/drivers/etc/hosts",
        ):
            r_sec = await self.client.post("/api/qq-drop/push", json={"path": bad_path}, headers=self.auth_headers)
            self.assertEqual(r_sec.status, 403, f"expected 403 for bad_path={bad_path!r}, got {r_sec.status}")
        self.assertEqual(len(self.onebot_calls), calls_before)


def _write_rich_transcript(
    brain_root: pathlib.Path,
    cid: str,
    steps: list[dict],
) -> pathlib.Path:
    log_dir = brain_root / cid / ".system_generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    tf = log_dir / "transcript.jsonl"
    tf.write_text("\n".join(json.dumps(s, ensure_ascii=False) for s in steps) + "\n", encoding="utf-8")
    return tf


class TestConversationSearch(_BaseIsolatedServerTest):
    async def test_full_text_search_ranking_snippets_alias_reverts_external_and_cache(self) -> None:
        now = time.time()

        def _iso(offset_sec: float) -> str:
            return datetime.fromtimestamp(now + offset_sec, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        # 1. Desktop conv with exact title match for "Backrooms"
        cid_title = "10000000-0000-0000-0000-000000000001"
        _write_rich_transcript(
            self.desktop_brain,
            cid_title,
            [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": _iso(-500), "content": "Backrooms"},
                {"type": "PLANNER_RESPONSE", "created_at": _iso(-498), "model": "gemini-4-neon-medium", "content": "Let us plan level geometry."},
            ],
        )

        # 2. Desktop conv whose title does NOT contain keyword, only deep body content (Chinese + English + noise/base64/tool dump + reverted turn)
        cid_body = "10000000-0000-0000-0000-000000000002"
        reverted_text = "这条被撤回的消息包含秘密词汇 REVERTED_GHOST_TOKEN 不应该被搜到"
        reverted_time = _iso(-200)
        b64_blob = "data:image/png;base64," + ("A" * 200)
        _write_rich_transcript(
            self.desktop_brain,
            cid_body,
            [
                {
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "created_at": _iso(-400),
                    "content": (
                        "<SYSTEM_MESSAGE>hidden_sys_token_xyz</SYSTEM_MESSAGE>\n"
                        "<USER_REQUEST>日常架构梳理任务\n"
                        "【用户从手机上传的无损原始文件/原图（位于本机路径，请直接读取或分析）】\n"
                        "- F:/antigravity/scratch/upload_hidden_token_999.png</USER_REQUEST>"
                    ),
                },
                {
                    "type": "GENERIC",
                    "created_at": _iso(-395),
                    "status": "DONE",
                    "content": "TOOL_DUMP_ONLY_TOKEN_777 should never appear in search",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(-390),
                    "model": "gemini-4-neon-high",
                    "content": f"前面有很多背景说明文字用来验证摘要居中截断功能，我们在 Turn 1 分析了 Backrooms 光影烘焙管线与碰撞体积优化方案，同时忽略内联图 {b64_blob} 的噪声数据。",
                },
                {
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "created_at": _iso(-300),
                    "content": "请补充一下 Backrooms 导航网格与光影烘焙的性能指标对比，谢谢。",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(-295),
                    "model": "gemini-4-neon-high",
                    "content": "好的，第二轮针对 Backrooms 的光照贴图分辨率与 DrawCall 开销做了详细拆解。",
                },
                {
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "created_at": reverted_time,
                    "content": reverted_text,
                },
            ],
        )

        # 3. Aliased Desktop + CLI conversation: keyword ONLY in CLI continuation!
        cid_desk_alias = "10000000-0000-0000-0000-000000000003"
        cid_cli_alias = "20000000-0000-0000-0000-000000000003"
        _write_rich_transcript(
            self.desktop_brain,
            cid_desk_alias,
            [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": _iso(-350), "content": "桌面端初始讨论"},
                {"type": "PLANNER_RESPONSE", "created_at": _iso(-348), "model": "gemini-4-neon-medium", "content": "收到，已完成初始化。"},
            ],
        )
        _write_rich_transcript(
            self.cli_brain,
            cid_cli_alias,
            [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": _iso(-150), "content": "手机端追问 QuantumShader 材质节点配置"},
                {"type": "PLANNER_RESPONSE", "created_at": _iso(-148), "model": "gemini-4-neon-medium", "content": "已在手机续接轮次里配置好 QuantumShader 的金属度与粗糙度参数。"},
            ],
        )

        # 4. External CLI conversation (NOT in mobile_own_cids)
        cid_ext = "30000000-0000-0000-0000-000000000004"
        _write_rich_transcript(
            self.cli_brain,
            cid_ext,
            [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": _iso(-120), "content": "外部终端排查 EXTERNAL_CLI_ONLY_KEY"},
                {"type": "PLANNER_RESPONSE", "created_at": _iso(-118), "model": "gemini-4-hydrogen-high", "content": "外部 CLI 已定位 EXTERNAL_CLI_ONLY_KEY 问题。"},
            ],
        )

        # 5. Subagent / swarm worker transcript (NO USER_EXPLICIT -> must be excluded!)
        cid_sub = "40000000-0000-0000-0000-000000000005"
        _write_rich_transcript(
            self.cli_brain,
            cid_sub,
            [
                {"type": "SYSTEM_MESSAGE", "created_at": _iso(-110), "content": "sender=10000000-0000-0000-0000-000000000001 SUBAGENT_SECRET_KEY"},
                {"type": "PLANNER_RESPONSE", "created_at": _iso(-108), "model": "gemini-4-hydrogen-high", "content": "SUBAGENT_SECRET_KEY worker output"},
            ],
        )

        # 6. Standalone DeepSeek conversation
        cid_ds = "50000000-0000-0000-0000-000000000006"
        tf_ds = _write_rich_transcript(
            self.deepseek_brain,
            cid_ds,
            [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": _iso(-90), "content": "DeepSeek 深度推理实验"},
                {"type": "PLANNER_RESPONSE", "created_at": _iso(-88), "model": "deepseek-v4-pro-max", "content": "这是一个验证缓存失效的初始回答。"},
            ],
        )

        # Wire alias + revert signature into isolated config
        cfg = json.loads(self.cfg_file.read_text(encoding="utf-8"))
        cfg["desktop_to_cli_alias"] = {cid_desk_alias: cid_cli_alias}
        cfg["conv_reverts"] = {
            cid_body: {
                "desktop_reverted_sigs": [
                    ["user", reverted_time, srv._msg_text_sha16(reverted_text)]
                ]
            }
        }
        self.cfg_file.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        srv._CONFIG_CACHE = None

        # A. Auth guard & missing query guard
        r_unauth = await self.client.get("/api/conversations/search?q=Backrooms")
        self.assertEqual(r_unauth.status, 401)
        r_empty = await self.client.get("/api/conversations/search?q=   ", headers=self.auth_headers)
        self.assertEqual(r_empty.status, 400)

        # B. Title match ranks ahead of content-only match ("backrooms" case-insensitive)
        r_br = await self.client.get("/api/conversations/search?q=backrooms", headers=self.auth_headers)
        self.assertEqual(r_br.status, 200)
        d_br = await r_br.json()
        self.assertTrue(d_br["ok"])
        self.assertEqual(d_br["query"], "backrooms")
        self.assertEqual(d_br["total"], 2)
        self.assertFalse(d_br["truncated"])
        self.assertEqual([x["id"] for x in d_br["results"]], [cid_title, cid_body])
        self.assertTrue(d_br["results"][0]["match_in_title"])
        self.assertFalse(d_br["results"][1]["match_in_title"])
        self.assertTrue(d_br["results"][1]["match_in_content"])
        self.assertGreaterEqual(d_br["results"][1]["match_count"], 3)
        self.assertEqual(len(d_br["results"][1]["snippets"]), 2)
        for sn in d_br["results"][1]["snippets"]:
            self.assertIn(sn["role"], ("user", "assistant"))
            self.assertGreaterEqual(sn["turn"], 1)
            self.assertTrue(bool(sn["time"]))
            ms, me = sn["match_start"], sn["match_end"]
            self.assertEqual(sn["text"][ms:me].lower(), "backrooms")

        # C. Multi-term Chinese + English AND matching (phrase match + non-adjacent multi-term match)
        r_and = await self.client.get("/api/conversations/search?q=Backrooms%20%E5%85%89%E5%BD%B1%E7%83%98%E7%84%99", headers=self.auth_headers)
        self.assertEqual(r_and.status, 200)
        d_and = await r_and.json()
        self.assertEqual([x["id"] for x in d_and["results"]], [cid_body])
        self.assertFalse(d_and["results"][0]["match_in_title"])
        self.assertTrue(d_and["results"][0]["match_in_content"])
        sn0 = d_and["results"][0]["snippets"][0]
        self.assertEqual(sn0["text"][sn0["match_start"]:sn0["match_end"]].lower(), "backrooms 光影烘焙")

        r_and_split = await self.client.get("/api/conversations/search?q=Backrooms%20DrawCall", headers=self.auth_headers)
        self.assertEqual(r_and_split.status, 200)
        d_and_split = await r_and_split.json()
        self.assertEqual([x["id"] for x in d_and_split["results"]], [cid_body])
        sn_sp = d_and_split["results"][0]["snippets"][0]
        self.assertIn(sn_sp["text"][sn_sp["match_start"]:sn_sp["match_end"]].lower(), ("backrooms", "drawcall"))

        # D. Alias merging: keyword only in CLI continuation maps to canonical Desktop ID with source == "synced"
        r_al = await self.client.get("/api/conversations/search?q=quantumshader", headers=self.auth_headers)
        self.assertEqual(r_al.status, 200)
        d_al = await r_al.json()
        self.assertEqual(d_al["total"], 1)
        al_item = d_al["results"][0]
        self.assertEqual(al_item["id"], cid_desk_alias)
        self.assertEqual(al_item["source"], "synced")
        self.assertTrue(al_item["match_in_content"])
        self.assertEqual(al_item["snippets"][0]["turn"], 2)
        ms_a, me_a = al_item["snippets"][0]["match_start"], al_item["snippets"][0]["match_end"]
        self.assertEqual(al_item["snippets"][0]["text"][ms_a:me_a].lower(), "quantumshader")

        # E. Noise, system wrapper, upload path, tool dump, base64, reverted turn, and subagent are all excluded
        for excluded_q in (
            "REVERTED_GHOST_TOKEN",
            "TOOL_DUMP_ONLY_TOKEN_777",
            "hidden_sys_token_xyz",
            "upload_hidden_token_999",
            "SUBAGENT_SECRET_KEY",
            "AAAAAAAAAAAAAAAAAAAA",
        ):
            r_ex = await self.client.get(f"/api/conversations/search?q={excluded_q}", headers=self.auth_headers)
            self.assertEqual(r_ex.status, 200)
            d_ex = await r_ex.json()
            self.assertEqual(d_ex["total"], 0, f"expected 0 hits for excluded query {excluded_q!r}")

        # F. External CLI filter & source filter
        r_ext0 = await self.client.get("/api/conversations/search?q=EXTERNAL_CLI_ONLY_KEY", headers=self.auth_headers)
        self.assertEqual((await r_ext0.json())["total"], 0)
        r_ext1 = await self.client.get(
            "/api/conversations/search?q=EXTERNAL_CLI_ONLY_KEY&include_external=1",
            headers=self.auth_headers,
        )
        d_ext1 = await r_ext1.json()
        self.assertEqual(d_ext1["total"], 1)
        self.assertEqual(d_ext1["results"][0]["id"], cid_ext)
        self.assertEqual(d_ext1["results"][0]["source"], "external")

        r_ext_src = await self.client.get(
            "/api/conversations/search?q=EXTERNAL_CLI_ONLY_KEY&include_external=1&source=desktop",
            headers=self.auth_headers,
        )
        self.assertEqual((await r_ext_src.json())["total"], 0)

        # G. Incremental cache invalidation on transcript mtime/size update
        r_before = await self.client.get("/api/conversations/search?q=FRESH_CACHE_INVALIDATION_KW", headers=self.auth_headers)
        self.assertEqual((await r_before.json())["total"], 0)

        with tf_ds.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "type": "USER_INPUT",
                        "source": "USER_EXPLICIT",
                        "created_at": _iso(-5),
                        "content": "追加轮次验证 FRESH_CACHE_INVALIDATION_KW 实时检索",
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        # Ensure mtime advances even on coarse filesystems
        st_now = tf_ds.stat()
        os.utime(tf_ds, (st_now.st_atime + 2.0, st_now.st_mtime + 2.0))

        r_after = await self.client.get("/api/conversations/search?q=FRESH_CACHE_INVALIDATION_KW&source=mobile", headers=self.auth_headers)
        d_after = await r_after.json()
        self.assertEqual(d_after["total"], 1)
        self.assertEqual(d_after["results"][0]["id"], cid_ds)
        self.assertEqual(d_after["results"][0]["source"], "deepseek")
        self.assertEqual(d_after["results"][0]["snippets"][0]["turn"], 2)


class TestAppUpdateAndRangeDownload(_BaseIsolatedServerTest):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.dist_dir = self.tmpdir / "dist"
        self.dist_dir.mkdir(parents=True, exist_ok=True)
        self._dist_patch = mock.patch.object(srv, "DIST_DIR", self.dist_dir)
        self._dist_patch.start()
        with srv._APK_UPDATE_CACHE_LOCK:
            srv._APK_UPDATE_CACHE_KEY = None
            srv._APK_UPDATE_CACHE_VAL = None
        with srv._GITHUB_RELEASE_CACHE_LOCK:
            srv._GITHUB_RELEASE_CACHE["repo"] = ""
            srv._GITHUB_RELEASE_CACHE["checked_at"] = 0.0
            srv._GITHUB_RELEASE_CACHE["ok"] = False
            srv._GITHUB_RELEASE_CACHE["data"] = None
        with srv._GITHUB_RAW_META_CACHE_LOCK:
            srv._GITHUB_RAW_META_CACHE["repo"] = ""
            srv._GITHUB_RAW_META_CACHE["checked_at"] = 0.0
            srv._GITHUB_RAW_META_CACHE["ok"] = False
            srv._GITHUB_RAW_META_CACHE["data"] = None

    async def asyncTearDown(self) -> None:
        self._dist_patch.stop()
        with srv._APK_UPDATE_CACHE_LOCK:
            srv._APK_UPDATE_CACHE_KEY = None
            srv._APK_UPDATE_CACHE_VAL = None
        await super().asyncTearDown()

    def _write_local_apk(self, apk_name: str, payload: bytes, version_code: int, version_name: str) -> str:
        apk_p = self.dist_dir / apk_name
        apk_p.write_bytes(payload)
        sha = hashlib.sha256(payload).hexdigest()
        (self.dist_dir / "latest_apk_meta.json").write_text(
            json.dumps(
                {
                    "apk_name": apk_name,
                    "version_code": version_code,
                    "version_name": version_name,
                    "size_bytes": len(payload),
                    "sha256": sha,
                    "built_at": "2026-12-16T07:30:00Z",
                    "changelog": ["Test build"],
                }
            ),
            encoding="utf-8",
        )
        return sha

    async def test_app_update_download_candidates_and_raw_meta_discovery(self) -> None:
        repo = "jij793053-prog/antigravity-mobile-workbench"
        local_name = "Antigravity-Mobile-Universal-v2.24.apk"
        local_bytes = b"PK\x03\x04" + bytes(range(256)) * 16
        local_sha = self._write_local_apk(local_name, local_bytes, 55, "1.9.26")

        # 1. Local APK only (no remote GitHub release/raw meta): synthesizes raw.githubusercontent.com candidates
        with mock.patch.object(srv, "_get_github_latest_release", return_value=None), \
             mock.patch.object(srv, "_get_github_raw_apk_meta", return_value=None):
            resp = await self.client.get("/api/app-update?refresh=1", headers=self.auth_headers)
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertTrue(body["ok"])
            self.assertTrue(body["available"])
            self.assertEqual(body["source"], "local")
            self.assertEqual(body["download_path"], "/download/apk")
            self.assertEqual(body["download_url"], "/download/apk")
            expected_raw_url = f"https://raw.githubusercontent.com/{repo}/main/dist/{local_name}"
            self.assertEqual(body["browser_download_url"], expected_raw_url)
            cands = body["download_candidates"]
            self.assertEqual(len(cands), 4)
            self.assertEqual(cands[0], {"url": f"https://ghfast.top/{expected_raw_url}", "source": "github_mirror", "label": "GitHub 国内加速", "requires_auth": False})
            self.assertEqual(cands[1], {"url": f"https://gh-proxy.com/{expected_raw_url}", "source": "github_mirror", "label": "GitHub 备用镜像", "requires_auth": False})
            self.assertEqual(cands[2], {"url": expected_raw_url, "source": "github_direct", "label": "GitHub 直连", "requires_auth": False})
            self.assertEqual(cands[3], {"url": "/download/apk", "source": "local_host", "label": "本机中转", "requires_auth": True})
            self.assertEqual(body["sha256"], local_sha)

        # 2. Strict validation in _parse_github_raw_apk_meta rejects malformed names / bad sha / bad size
        good_sha = "a" * 64
        self.assertIsNone(srv._parse_github_raw_apk_meta(repo, {"apk_name": "Evil.apk", "version_code": 60, "version_name": "1.9.30", "sha256": good_sha, "size_bytes": 1024}))
        self.assertIsNone(srv._parse_github_raw_apk_meta(repo, {"apk_name": "Antigravity-Mobile-Universal-v2.25.apk", "version_code": 60, "version_name": "1.9.30", "sha256": "not-hex", "size_bytes": 1024}))
        self.assertIsNone(srv._parse_github_raw_apk_meta(repo, {"apk_name": "Antigravity-Mobile-Universal-v2.25.apk", "version_code": 60, "version_name": "1.9.30", "sha256": good_sha, "size_bytes": 0}))

        # 3. Live loopback raw latest_apk_meta.json discovery (newer v2.25 on main beats local v2.24 even without GitHub Release)
        remote_name = "Antigravity-Mobile-Universal-v2.25.apk"
        remote_sha = "b" * 64
        raw_app = web.Application()

        async def _serve_raw_meta(_req: web.Request) -> web.Response:
            return web.json_response(
                {
                    "apk_name": remote_name,
                    "version_code": 56,
                    "version_name": "1.9.27",
                    "size_bytes": 1350000,
                    "sha256": remote_sha,
                    "built_at": "2026-12-16T08:00:00Z",
                    "changelog": ["Raw main dist update"],
                }
            )

        raw_app.router.add_get(f"/{repo}/main/dist/latest_apk_meta.json", _serve_raw_meta)
        raw_srv = TestServer(raw_app)
        await raw_srv.start_server()
        try:
            with mock.patch.object(srv, "_GITHUB_RAW_BASE_URL", f"http://127.0.0.1:{raw_srv.port}"), \
                 mock.patch.object(srv, "_get_github_latest_release", return_value=None):
                r2 = await self.client.get("/api/app-update?refresh=1", headers=self.auth_headers)
                self.assertEqual(r2.status, 200)
                b2 = await r2.json()
                self.assertEqual(b2["source"], "github")
                self.assertEqual(b2["apk_name"], remote_name)
                self.assertEqual(b2["version_code"], 56)
                self.assertEqual(b2["version_name"], "1.9.27")
                self.assertTrue(b2["server_update_available"])
                self.assertEqual(b2["download_path"], "/download/apk?source=github")
                self.assertEqual(b2["download_url"], "/download/apk?source=github")
                exp_remote_url = f"https://raw.githubusercontent.com/{repo}/main/dist/{remote_name}"
                self.assertEqual(b2["browser_download_url"], exp_remote_url)
                c2 = b2["download_candidates"]
                self.assertEqual([c["source"] for c in c2], ["github_mirror", "github_mirror", "github_direct", "local_host"])
                self.assertEqual([c["requires_auth"] for c in c2], [False, False, False, True])
                self.assertEqual(c2[0]["url"], f"https://ghfast.top/{exp_remote_url}")
                self.assertEqual(c2[3]["url"], "/download/apk?source=github")
        finally:
            await raw_srv.close()

    async def test_download_apk_http_range_206_416_and_head(self) -> None:
        apk_name = "Antigravity-Mobile-Universal-v2.24.apk"
        payload = bytes((i * 31) % 256 for i in range(4096))
        sha = self._write_local_apk(apk_name, payload, 55, "1.9.26")

        # 1. HEAD /download/apk
        r_head = await self.client.head("/download/apk")
        self.assertEqual(r_head.status, 200)
        self.assertEqual(r_head.headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(r_head.headers.get("Content-Length"), str(len(payload)))
        self.assertEqual(r_head.headers.get("X-APK-SHA256"), sha)
        self.assertEqual(await r_head.read(), b"")

        # 2. Full GET /download/apk
        r_full = await self.client.get("/download/apk")
        self.assertEqual(r_full.status, 200)
        self.assertEqual(r_full.headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(r_full.headers.get("Content-Length"), str(len(payload)))
        self.assertEqual(await r_full.read(), payload)

        # 3. 206 Partial Content: explicit start-end
        r_p1 = await self.client.get("/download/apk", headers={"Range": "bytes=100-299"})
        self.assertEqual(r_p1.status, 206)
        self.assertEqual(r_p1.headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(r_p1.headers.get("Content-Range"), f"bytes 100-299/{len(payload)}")
        self.assertEqual(r_p1.headers.get("Content-Length"), "200")
        self.assertEqual(await r_p1.read(), payload[100:300])

        # 4. 206 Partial Content: open-ended start-
        r_p2 = await self.client.get("/download/apk", headers={"Range": "bytes=3500-"})
        self.assertEqual(r_p2.status, 206)
        self.assertEqual(r_p2.headers.get("Content-Range"), f"bytes 3500-4095/{len(payload)}")
        self.assertEqual(r_p2.headers.get("Content-Length"), str(len(payload) - 3500))
        self.assertEqual(await r_p2.read(), payload[3500:])

        # 5. 206 Partial Content: suffix -128
        r_p3 = await self.client.get("/download/apk", headers={"Range": "bytes=-128"})
        self.assertEqual(r_p3.status, 206)
        self.assertEqual(r_p3.headers.get("Content-Range"), f"bytes 3968-4095/{len(payload)}")
        self.assertEqual(r_p3.headers.get("Content-Length"), "128")
        self.assertEqual(await r_p3.read(), payload[-128:])

        # 6. 206 Partial Content: end past EOF clamps to total-1
        r_p4 = await self.client.get("/download/apk", headers={"Range": "bytes=4000-99999"})
        self.assertEqual(r_p4.status, 206)
        self.assertEqual(r_p4.headers.get("Content-Range"), f"bytes 4000-4095/{len(payload)}")
        self.assertEqual(await r_p4.read(), payload[4000:])

        # 7. 416 Range Not Satisfiable on invalid / out-of-bounds ranges
        for bad_rng in ("bytes=4096-", "bytes=99999-100000", "bytes=500-100", "bytes=-0", "bytes=0-10, 20-30", "items=0-10"):
            r_416 = await self.client.get("/download/apk", headers={"Range": bad_rng})
            self.assertEqual(r_416.status, 416, f"expected 416 for Range={bad_rng!r}, got {r_416.status}")
            self.assertEqual(r_416.headers.get("Content-Range"), f"bytes */{len(payload)}")
            self.assertEqual(r_416.headers.get("Accept-Ranges"), "bytes")


if __name__ == "__main__":
    unittest.main(verbosity=2)
