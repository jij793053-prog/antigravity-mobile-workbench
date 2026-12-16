import asyncio
import json
import threading
import time
import unittest
from pathlib import Path

from aiohttp import WSMsgType, web
from playwright.sync_api import sync_playwright


PROJECT_ROOT = Path(__file__).resolve().parent.parent
WWW_DIR = PROJECT_ROOT / "www"
CONV_ID = "swarm-50-turn-scroll-test"


def _make_long_paragraph(turn: int, idx: int) -> str:
    return (
        f"Paragraph {idx} for Turn {turn}: Implementing geometry, navigation mesh, "
        f"lighting probes, ambient sound zones, and multiplayer spawn balancing for "
        f"the Backrooms Level expansion map. Deterministic verification token T{turn}P{idx}."
    )


def _build_50_turn_swarm_messages(extra_tail_rows=None):
    messages = []
    for t in range(1, 51):
        messages.append(
            {
                "role": "user",
                "text": f"Turn {t}: 请推进逃离后室新地图模块 #{t} 并检查所有碰撞体积与光影烘焙结果。",
                "time": f"2026-12-15T10:{(t // 60):02d}:{(t % 60):02d}Z",
            }
        )
        # Include empty-text tool-only /swarm coordinator rows (reproduces RC3 rowKey collision)
        if t % 2 == 0:
            messages.append(
                {
                    "role": "assistant",
                    "model": "hydrogen-xh",
                    "text": "",
                    "thinking": f"Coordinating swarm workers for map sector {t}.",
                    "tools": [
                        {
                            "id": f"tool-swarm-{t}-a",
                            "name": "swarm",
                            "status": "done",
                            "summary": f"Dispatched worker sector-{t}",
                        },
                        {
                            "id": f"tool-swarm-{t}-b",
                            "name": "read_board",
                            "status": "done",
                            "summary": f"Read board seq {t * 2}",
                        },
                    ],
                }
            )
        # Tall assistant turn (especially turns 40..50) to expose content-visibility height drift (RC1)
        para_count = 6 if t >= 35 else 4
        body_lines = [f"### Turn {t} Architecture Update\n"]
        for p in range(1, para_count + 1):
            body_lines.append(_make_long_paragraph(t, p))
        messages.append(
            {
                "role": "assistant",
                "model": "hydrogen-xh",
                "text": "\n\n".join(body_lines),
                "thinking": f"Verified lighting, portal occlusion, and navmesh continuity for turn {t}.",
                "tools": [
                    {
                        "id": f"tool-build-{t}",
                        "name": "run_command",
                        "status": "done",
                        "summary": f"validate_map_sector --turn {t}",
                    }
                ],
                "duration_ms": 1450 + t * 10,
            }
        )
    if extra_tail_rows:
        messages.extend(extra_tail_rows)
    return messages


class MockAgyMobileServer:
    """In-process aiohttp server serving real www/ assets + controllable /api & /ws."""

    def __init__(self):
        self.loop = None
        self.thread = None
        self.runner = None
        self.port = 0
        self.ws_clients = set()
        self.lock = threading.Lock()
        self.conv_version = 1
        self.swarm_board_count = 60
        self.conv_data = self._default_conv()

    def _default_conv(self):
        return {
            "id": CONV_ID,
            "title": "能不能给逃离后室做个新地图",
            "source": "desktop",
            "model": "hydrogen-xh",
            "status": "running",
            "messages": _build_50_turn_swarm_messages(),
            "deliverables": [],
            "queue": [],
            "pendingInteractions": [],
            "swarm_summary": {
                "has_swarm": True,
                "is_live": True,
                "active_count": 2,
                "working_count": 2,
                "title": "Backrooms New Map Swarm",
            },
            "activeRun": {
                "running": True,
                "runId": "run-50",
                "model": "hydrogen-xh",
                "startedAt": "2026-12-15T12:00:00Z",
                "thinking": "Analyzing sector 50 lighting probes...\nChecking corridor geometry...\nSyncing swarm workers...",
                "streamText": "\n\n".join(
                    [f"Live Turn 50 streaming line {i}: verifying portal occlusion and ambient fog density." for i in range(1, 14)]
                ),
                "tools": [
                    {"id": "live-t-1", "name": "read_board", "status": "done", "summary": "Read seq #60"},
                    {"id": "live-t-2", "name": "run_command", "status": "running", "summary": "bake_lightmaps.py"},
                ],
            },
        }

    def reset_conv(self, active_stream_paragraphs=13, running=True, run_id="run-50"):
        with self.lock:
            self.conv_data = self._default_conv()
            self.conv_version += 1
            if running:
                self.conv_data["status"] = "running"
                self.conv_data["activeRun"]["runId"] = run_id
                self.conv_data["activeRun"]["streamText"] = "\n\n".join(
                    [
                        f"Live streaming paragraph {i}: detailed corridor mesh & reflection probe verification data for backrooms level."
                        for i in range(1, active_stream_paragraphs + 1)
                    ]
                )
            else:
                self.conv_data["status"] = "idle"
                self.conv_data["activeRun"] = None

    def mutate_conv(self, fn):
        with self.lock:
            fn(self.conv_data)
            self.conv_version += 1

    def broadcast_ws(self, payload: dict):
        if not self.loop:
            return
        msg = json.dumps(payload, ensure_ascii=False)

        async def _send_all():
            dead = []
            for ws in list(self.ws_clients):
                try:
                    await ws.send_str(msg)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self.ws_clients.discard(ws)

        fut = asyncio.run_coroutine_threadsafe(_send_all(), self.loop)
        fut.result(timeout=5)

    def start(self):
        ready = threading.Event()

        def _run():
            self.loop = asyncio.new_event_loop()
            self.loop.set_exception_handler(lambda _loop, _ctx: None)
            asyncio.set_event_loop(self.loop)
            self.loop.run_until_complete(self._start_async())
            ready.set()
            self.loop.run_forever()

        self.thread = threading.Thread(target=_run, daemon=True)
        self.thread.start()
        if not ready.wait(timeout=10):
            raise RuntimeError("MockAgyMobileServer failed to start")

    def stop(self):
        if not self.loop:
            return

        async def _shutdown():
            for ws in list(self.ws_clients):
                try:
                    await ws.close()
                except Exception:
                    pass
            if self.runner:
                await self.runner.cleanup()
            self.loop.stop()

        fut = asyncio.run_coroutine_threadsafe(_shutdown(), self.loop)
        try:
            fut.result(timeout=5)
        except Exception:
            pass
        if self.thread:
            self.thread.join(timeout=5)
        try:
            if not self.loop.is_closed():
                self.loop.close()
        except Exception:
            pass

    async def _start_async(self):
        app = web.Application()
        app.router.add_get("/api/local-auth", self._handle_local_auth)
        app.router.add_get("/api/info", self._handle_info)
        app.router.add_get("/api/models", self._handle_models)
        app.router.add_get("/api/conversations", self._handle_conversations)
        app.router.add_get("/api/conversations/{cid}", self._handle_conv_detail)
        app.router.add_get("/api/conversations/{cid}/swarm", self._handle_swarm)
        app.router.add_get("/api/offload/status", self._handle_offload_status)
        app.router.add_get("/api/usage", self._handle_usage)
        app.router.add_get("/api/app/latest", self._handle_empty_ok)
        app.router.add_get("/ws", self._handle_ws)
        app.router.add_get("/", self._handle_index)
        app.router.add_static("/", str(WWW_DIR), show_index=False)

        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def _handle_index(self, _req):
        return web.FileResponse(WWW_DIR / "index.html")

    async def _handle_local_auth(self, _req):
        return web.json_response(
            {
                "ok": True,
                "token": "scroll-test-token",
                "hostname": "scroll-test-host",
                "default_model": "hydrogen-xh",
            }
        )

    async def _handle_info(self, _req):
        return web.json_response(
            {
                "ok": True,
                "version": "1.9.22",
                "hostname": "scroll-test-host",
                "workspace": str(PROJECT_ROOT),
                "permission_mode": "auto",
                "offload_available": False,
                "qqbot_available": False,
            }
        )

    async def _handle_models(self, _req):
        return web.json_response(
            {
                "ok": True,
                "default_model": "hydrogen-xh",
                "groups": [
                    {
                        "label": "Test Models",
                        "models": [
                            {"id": "hydrogen-xh", "label": "Hydrogen XH", "provider": "antigravity"}
                        ],
                    }
                ],
            }
        )

    async def _handle_conversations(self, _req):
        with self.lock:
            conv = self.conv_data
            item = {
                "id": conv["id"],
                "title": conv["title"],
                "source": conv["source"],
                "model": conv["model"],
                "status": conv["status"],
                "preview": "Swarm live progress",
                "stepCount": len(conv["messages"]) + self.conv_version,
                "updatedAt": "2026-12-15T12:00:00Z",
                "swarm_summary": conv.get("swarm_summary"),
            }
        return web.json_response({"ok": True, "conversations": [item], "total": 1, "has_more": False})

    async def _handle_conv_detail(self, req):
        cid = req.match_info["cid"]
        if cid != CONV_ID:
            return web.json_response({"ok": False, "error": "not found"}, status=404)
        with self.lock:
            etag = f'"v-{self.conv_version}"'
            if req.headers.get("If-None-Match") == etag:
                return web.Response(status=304, headers={"ETag": etag})
            payload = {"ok": True, "conversation": json.loads(json.dumps(self.conv_data))}
        return web.json_response(payload, headers={"ETag": etag})

    async def _handle_swarm(self, _req):
        with self.lock:
            sw = self.conv_data.get("swarm_summary") or {}
            is_live = bool(sw.get("is_live"))
            board_count = self.swarm_board_count
        return web.json_response(
            {
                "ok": True,
                "swarm": {
                    "has_swarm": True,
                    "is_live": is_live,
                    "title": "Backrooms New Map Swarm",
                    "active_count": 2 if is_live else 0,
                    "working_count": 2 if is_live else 0,
                    "board_count": board_count,
                    "members": [],
                    "board": [],
                },
            }
        )

    async def _handle_offload_status(self, _req):
        return web.json_response({"ok": True, "available": False, "installed": False, "active_tasks": []})

    async def _handle_usage(self, _req):
        return web.json_response({"ok": True, "windows": {}, "conversations": []})

    async def _handle_empty_ok(self, _req):
        return web.json_response({"ok": True})

    async def _handle_ws(self, req):
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        self.ws_clients.add(ws)
        with self.lock:
            ar = self.conv_data.get("activeRun")
            active_runs = []
            if ar and ar.get("running"):
                active_runs.append(
                    {
                        "conversation_id": CONV_ID,
                        "run_id": ar.get("runId", "run-50"),
                        "tools_count": len(ar.get("tools") or []),
                        "stream_len": len(ar.get("streamText") or ""),
                        "elapsed_ms": 1500,
                    }
                )
        await ws.send_str(json.dumps({"type": "hello", "active_runs": active_runs}))
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                    except Exception:
                        data = {}
                    if data.get("type") == "ping":
                        await ws.send_str(json.dumps({"type": "pong"}))
        finally:
            self.ws_clients.discard(ws)
        return ws


def _launch_chromium(pw):
    last_err = None
    for kwargs in (
        {"headless": True},
        {"channel": "msedge", "headless": True},
        {"channel": "chrome", "headless": True},
    ):
        try:
            return pw.chromium.launch(**kwargs)
        except Exception as err:
            last_err = err
    raise last_err


class TestScrollStability(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = MockAgyMobileServer()
        cls.server.start()
        cls.pw = sync_playwright().start()
        cls.browser = _launch_chromium(cls.pw)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.stop()

    def _open_swarm_conversation(self):
        context = self.browser.new_context(viewport={"width": 480, "height": 820})
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.goto(f"http://127.0.0.1:{self.server.port}/", wait_until="domcontentloaded")
        # Wait for local-auth auto-bootstrap to show main #app workspace
        page.wait_for_function(
            """() => {
                const appEl = document.getElementById('app');
                return appEl && !appEl.classList.contains('hidden');
            }""",
            timeout=15000,
        )
        # Open drawer on 480px sidecar-like viewport so deferred conversation list renders
        page.locator("#btn-drawer").click()
        conv_btn = page.locator(f'.conv-item[data-cid="{CONV_ID}"]').first
        conv_btn.wait_for(state="visible", timeout=15000)
        conv_btn.click()
        # Wait for all 50 turns & #streaming-row to render
        page.locator('#messages-list .msg-row[data-turn-index="50"]').first.wait_for(
            state="attached", timeout=15000
        )
        page.wait_for_function(
            """() => {
                const sc = document.getElementById('chat-scroll');
                const badge = document.getElementById('turn-nav-badge');
                if (!sc || !badge) return false;
                const dist = sc.scrollHeight - sc.scrollTop - sc.clientHeight;
                return sc.scrollHeight > sc.clientHeight * 10 && dist <= 6 && badge.textContent.includes('50');
            }""",
            timeout=15000,
        )
        # Let initial rAF / ResizeObserver settle
        page.wait_for_timeout(200)
        return context, page, page_errors

    def _scroll_metrics(self, page):
        return page.evaluate(
            """() => {
                const sc = document.getElementById('chat-scroll');
                const t49 = document.querySelector('#messages-list .msg-row[data-turn-index="49"]');
                const t50 = document.querySelector('#messages-list .msg-row[data-turn-index="50"]');
                const badge = document.getElementById('turn-nav-badge');
                const scRect = sc.getBoundingClientRect();
                const maxScroll = Math.max(0, sc.scrollHeight - sc.clientHeight);
                return {
                    scrollTop: sc.scrollTop,
                    scrollHeight: sc.scrollHeight,
                    clientHeight: sc.clientHeight,
                    maxScroll,
                    distFromBottom: Math.max(0, maxScroll - sc.scrollTop),
                    isPinnedClass: sc.classList.contains('is-pinned-bottom'),
                    turn49Top: t49 ? (t49.getBoundingClientRect().top - scRect.top) : null,
                    turn50Top: t50 ? (t50.getBoundingClientRect().top - scRect.top) : null,
                    badgeText: badge ? badge.textContent.trim() : '',
                    hasStreamingRow: Boolean(document.getElementById('streaming-row')),
                };
            }"""
        )

    def test_case1_scrolled_up_turn49_locked_during_swarm_churn_and_next_run(self):
        """User scrolled up reading Turn 49 stays locked (<=3px) across desktop_update,
        tool-only row inserts, #streaming-row shrink/unmount, run_done, composer focus,
        and next swarm turn run_start/run_thinking/run_delta."""
        self.server.reset_conv(active_stream_paragraphs=12, running=True, run_id="run-50")
        context, page, page_errors = self._open_swarm_conversation()
        try:
            # Move mouse over #chat-scroll and wheel UP smoothly until Turn 49 is near top of viewport
            box = page.locator("#chat-scroll").bounding_box()
            cx = box["x"] + box["width"] * 0.5
            cy = box["y"] + box["height"] * 0.5
            page.mouse.move(cx, cy)
            for _ in range(12):
                page.mouse.wheel(0, -240)
                page.wait_for_timeout(35)
                m = self._scroll_metrics(page)
                if m["turn49Top"] is not None and m["turn49Top"] >= 30:
                    break
            page.wait_for_timeout(250)

            anchor_m = self._scroll_metrics(page)
            self.assertFalse(anchor_m["isPinnedClass"], "Wheel up must unpin chat")
            self.assertIsNotNone(anchor_m["turn49Top"])
            self.assertGreater(anchor_m["distFromBottom"], 500)
            initial_t49_top = anchor_m["turn49Top"]

            # Phase A: Swarm server commits intermediate empty-text tool-only row & trims streamText
            def _commit_intermediate_swarm_row(conv):
                conv["messages"].append(
                    {
                        "role": "assistant",
                        "model": "hydrogen-xh",
                        "text": "",
                        "thinking": "Coordinating parallel geometry builder...",
                        "tools": [
                            {
                                "id": "tool-swarm-50-mid",
                                "name": "swarm",
                                "status": "done",
                                "summary": "Assigned builder-1",
                            }
                        ],
                    }
                )
                conv["activeRun"]["streamText"] = ""
                conv["activeRun"]["thinking"] = ""

            self.server.mutate_conv(_commit_intermediate_swarm_row)
            self.server.broadcast_ws(
                {
                    "type": "desktop_update",
                    "conversation_id": CONV_ID,
                    "active_run_id": "run-50",
                }
            )
            page.wait_for_timeout(260)
            m_a = self._scroll_metrics(page)
            self.assertFalse(m_a["isPinnedClass"], "desktop_update + shrink must NOT re-pin")
            self.assertLessEqual(
                abs(m_a["turn49Top"] - initial_t49_top),
                3.0,
                f"Turn 49 drifted on desktop_update: {initial_t49_top} -> {m_a['turn49Top']}",
            )

            # Phase B: Live streaming bursts (run_thinking + run_delta)
            self.server.broadcast_ws(
                {
                    "type": "run_thinking",
                    "conversation_id": CONV_ID,
                    "run_id": "run-50",
                    "delta": "Inspecting portal graph across 12 rooms...\n",
                }
            )
            for idx in range(5):
                self.server.broadcast_ws(
                    {
                        "type": "run_delta",
                        "conversation_id": CONV_ID,
                        "run_id": "run-50",
                        "delta": f"\n\nStreaming delta chunk {idx}: adding volumetric fog and hallway decals.",
                    }
                )
                page.wait_for_timeout(45)

            page.wait_for_timeout(220)
            m_b = self._scroll_metrics(page)
            self.assertFalse(m_b["isPinnedClass"], "run_delta burst must NOT re-pin")
            self.assertLessEqual(
                abs(m_b["turn49Top"] - initial_t49_top),
                3.0,
                f"Turn 49 drifted on run_delta: {initial_t49_top} -> {m_b['turn49Top']}",
            )

            # Phase C: run_done unmounts #streaming-row & triggers silent openConversation(bypassEtag=true)
            def _finish_run_50(conv):
                conv["status"] = "idle"
                conv["activeRun"] = None
                conv["messages"].append(
                    {
                        "role": "assistant",
                        "model": "hydrogen-xh",
                        "text": "Turn 50 phase completed cleanly with lighting probes baked.",
                        "thinking": "All workers reported green.",
                        "duration_ms": 3200,
                    }
                )

            self.server.mutate_conv(_finish_run_50)
            self.server.broadcast_ws(
                {
                    "type": "run_done",
                    "conversation_id": CONV_ID,
                    "run_id": "run-50",
                    "model": "hydrogen-xh",
                    "response": "Turn 50 phase completed cleanly with lighting probes baked.",
                    "thinking": "All workers reported green.",
                    "duration_ms": 3200,
                }
            )
            page.wait_for_timeout(450)
            m_c = self._scroll_metrics(page)
            self.assertFalse(m_c["isPinnedClass"], "run_done must NOT re-pin")
            self.assertLessEqual(
                abs(m_c["turn49Top"] - initial_t49_top),
                3.0,
                f"Turn 49 drifted on run_done: {initial_t49_top} -> {m_c['turn49Top']}",
            )

            # Phase D: Composer tap / focus (tests RC7 snapshotChatPinState)
            page.locator("#prompt-input").click()
            page.wait_for_timeout(120)
            m_d = self._scroll_metrics(page)
            self.assertFalse(m_d["isPinnedClass"], "Composer focus must NOT re-pin")
            self.assertLessEqual(abs(m_d["turn49Top"] - initial_t49_top), 3.0)

            # Phase E: Next swarm wakeup (run_start + run_thinking + run_delta + run_sync + desktop_update)
            def _start_run_51(conv):
                conv["status"] = "running"
                conv["activeRun"] = {
                    "running": True,
                    "runId": "run-51",
                    "model": "hydrogen-xh",
                    "startedAt": "2026-12-15T12:01:00Z",
                    "thinking": "Swarm wakeup: worker-2 reported collision fix.",
                    "streamText": "\n\n".join(
                        [f"Swarm wakeup run-51 paragraph {k}: integrating geometry patch." for k in range(1, 10)]
                    ),
                    "tools": [{"id": "t51-1", "name": "read_board", "status": "done", "summary": "seq #61"}],
                }

            self.server.mutate_conv(_start_run_51)
            self.server.broadcast_ws(
                {
                    "type": "run_start",
                    "conversation_id": CONV_ID,
                    "run_id": "run-51",
                    "model": "hydrogen-xh",
                }
            )
            self.server.broadcast_ws(
                {
                    "type": "run_thinking",
                    "conversation_id": CONV_ID,
                    "run_id": "run-51",
                    "delta": "Swarm wakeup: reviewing worker-2 output...\n",
                }
            )
            for idx in range(6):
                self.server.broadcast_ws(
                    {
                        "type": "run_delta",
                        "conversation_id": CONV_ID,
                        "run_id": "run-51",
                        "delta": f"\n\nSwarm wakeup output block {idx}: updating navmesh and lighting table.",
                    }
                )
                page.wait_for_timeout(40)
            self.server.broadcast_ws(
                {
                    "type": "run_sync",
                    "conversation_id": CONV_ID,
                    "run_id": "run-51",
                }
            )
            self.server.broadcast_ws(
                {
                    "type": "desktop_update",
                    "conversation_id": CONV_ID,
                    "active_run_id": "run-51",
                }
            )
            page.wait_for_timeout(600)

            m_e = self._scroll_metrics(page)
            self.assertFalse(m_e["isPinnedClass"], "Next swarm wakeup must NOT pull viewport to bottom")
            self.assertGreater(m_e["distFromBottom"], 500, "Viewport must NOT jump to bottom")
            self.assertLessEqual(
                abs(m_e["turn49Top"] - initial_t49_top),
                3.0,
                f"Turn 49 drifted after next swarm wakeup: {initial_t49_top} -> {m_e['turn49Top']}",
            )
            self.assertEqual(page_errors, [], f"Unexpected JS page errors: {page_errors}")
        finally:
            context.close()

    def test_case2_pinned_at_bottom_turn50_never_snaps_upward(self):
        """User pinned at Turn 50 (bottom) stays pinned at bottom across #streaming-row
        trim/shrink/unmount/remount, run_done, desktop_update, and next swarm turn —
        NEVER snapping upward to Turn 49."""
        self.server.reset_conv(active_stream_paragraphs=12, running=True, run_id="run-50")
        context, page, page_errors = self._open_swarm_conversation()
        try:
            # Install continuous rAF monitor to catch even transient upward snaps or unpins
            page.evaluate(
                """() => {
                    window.__scrollProbe = {
                        unpinCount: 0,
                        maxDistFromBottom: 0,
                        everSawTurn49Badge: false,
                        running: true,
                    };
                    const tick = () => {
                        if (!window.__scrollProbe.running) return;
                        const sc = document.getElementById('chat-scroll');
                        const badge = document.getElementById('turn-nav-badge');
                        if (sc) {
                            const maxScroll = Math.max(0, sc.scrollHeight - sc.clientHeight);
                            const dist = Math.max(0, maxScroll - sc.scrollTop);
                            if (!sc.classList.contains('is-pinned-bottom')) {
                                window.__scrollProbe.unpinCount += 1;
                            }
                            if (dist > window.__scrollProbe.maxDistFromBottom) {
                                window.__scrollProbe.maxDistFromBottom = dist;
                            }
                        }
                        if (badge && badge.textContent && badge.textContent.includes('49/50')) {
                            window.__scrollProbe.everSawTurn49Badge = true;
                        }
                        requestAnimationFrame(tick);
                    };
                    requestAnimationFrame(tick);
                }"""
            )

            # 1. Server commits intermediate row and trims streamText to empty (causes #streaming-row shrink!)
            def _trim_and_commit(conv):
                conv["messages"].append(
                    {
                        "role": "assistant",
                        "model": "hydrogen-xh",
                        "text": "Committed intermediate sector 50 checkpoint.",
                        "tools": [{"id": "t50-mid", "name": "swarm", "status": "done", "summary": "checkpoint"}],
                    }
                )
                conv["activeRun"]["streamText"] = ""
                conv["activeRun"]["thinking"] = ""

            self.server.mutate_conv(_trim_and_commit)
            self.server.broadcast_ws(
                {"type": "desktop_update", "conversation_id": CONV_ID, "active_run_id": "run-50"}
            )
            page.wait_for_timeout(120)

            # 2. Rapid regrowth burst right after shrink (tests RC2 movedUpByUser race!)
            for idx in range(6):
                self.server.broadcast_ws(
                    {
                        "type": "run_delta",
                        "conversation_id": CONV_ID,
                        "run_id": "run-50",
                        "delta": f"\n\nRegrowth paragraph {idx}: streaming final map metadata and collision meshes.",
                    }
                )
                page.wait_for_timeout(40)
            page.wait_for_timeout(250)

            # 3. run_done unmounts #streaming-row (expanded trace -> collapsed trace shrink!)
            def _finish_50(conv):
                conv["status"] = "idle"
                conv["activeRun"] = None
                conv["messages"].append(
                    {
                        "role": "assistant",
                        "model": "hydrogen-xh",
                        "text": "Turn 50 finished cleanly.",
                        "thinking": "Final check passed.",
                        "duration_ms": 2100,
                    }
                )

            self.server.mutate_conv(_finish_50)
            self.server.broadcast_ws(
                {
                    "type": "run_done",
                    "conversation_id": CONV_ID,
                    "run_id": "run-50",
                    "model": "hydrogen-xh",
                    "response": "Turn 50 finished cleanly.",
                    "thinking": "Final check passed.",
                    "duration_ms": 2100,
                }
            )
            page.wait_for_timeout(400)

            # 4. Next swarm wakeup remounts #streaming-row and streams more output
            def _start_51(conv):
                conv["status"] = "running"
                conv["activeRun"] = {
                    "running": True,
                    "runId": "run-51",
                    "model": "hydrogen-xh",
                    "startedAt": "2026-12-15T12:02:00Z",
                    "thinking": "Waking up for next swarm message...",
                    "streamText": "Continuing Backrooms map verification.",
                    "tools": [],
                }

            self.server.mutate_conv(_start_51)
            self.server.broadcast_ws(
                {"type": "run_start", "conversation_id": CONV_ID, "run_id": "run-51", "model": "hydrogen-xh"}
            )
            for idx in range(5):
                self.server.broadcast_ws(
                    {
                        "type": "run_delta",
                        "conversation_id": CONV_ID,
                        "run_id": "run-51",
                        "delta": f"\n\nNext swarm output block {idx}: all rooms verified.",
                    }
                )
                page.wait_for_timeout(50)
            page.wait_for_timeout(450)

            probe = page.evaluate(
                """() => {
                    window.__scrollProbe.running = false;
                    return window.__scrollProbe;
                }"""
            )
            final_m = self._scroll_metrics(page)

            self.assertEqual(probe["unpinCount"], 0, f"Pinned viewport was falsely unpinned: {probe}")
            self.assertFalse(probe["everSawTurn49Badge"], f"Turn badge snapped upward to 49/50: {probe}")
            self.assertTrue(final_m["isPinnedClass"], "Viewport must remain pinned at bottom")
            self.assertLessEqual(
                final_m["distFromBottom"],
                6.0,
                f"Viewport drifted away from bottom: dist={final_m['distFromBottom']}",
            )
            self.assertIn("50/50", final_m["badgeText"])
            self.assertEqual(page_errors, [], f"Unexpected JS page errors: {page_errors}")
        finally:
            context.close()

    def test_case3_shrink_clamp_while_unpinned_near_bottom_never_repins(self):
        """Directly reproduces RC4/RC5: user unpins ~300px above bottom while #streaming-row
        is tall; run_done unmounts #streaming-row so browser clamps scrollTop to distFromBottom===0.
        Must NEVER silently re-pin, and next swarm turn growth must NOT pull viewport to bottom."""
        self.server.reset_conv(active_stream_paragraphs=24, running=True, run_id="run-50")
        context, page, page_errors = self._open_swarm_conversation()
        try:
            box = page.locator("#chat-scroll").bounding_box()
            page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
            # Scroll up ~320px so we're still within #streaming-row's height above bottom
            page.mouse.wheel(0, -160)
            page.wait_for_timeout(60)
            page.mouse.wheel(0, -160)
            page.wait_for_timeout(250)

            m_before = self._scroll_metrics(page)
            self.assertFalse(m_before["isPinnedClass"], "User wheel-up must unpin")
            self.assertGreater(m_before["distFromBottom"], 150)

            # Unmount tall #streaming-row via run_done -> forces browser scrollTop clamp to distFromBottom===0
            def _compact_done(conv):
                conv["status"] = "idle"
                conv["activeRun"] = None
                conv["messages"].append(
                    {
                        "role": "assistant",
                        "model": "hydrogen-xh",
                        "text": "Compact done.",
                        "duration_ms": 900,
                    }
                )

            self.server.mutate_conv(_compact_done)
            self.server.broadcast_ws(
                {
                    "type": "run_done",
                    "conversation_id": CONV_ID,
                    "run_id": "run-50",
                    "model": "hydrogen-xh",
                    "response": "Compact done.",
                    "duration_ms": 900,
                }
            )
            # Wait well beyond the 220ms suppression window so any async scroll rAF fires!
            page.wait_for_timeout(500)

            m_clamped = self._scroll_metrics(page)
            self.assertFalse(
                m_clamped["isPinnedClass"],
                f"RC4 regression: shrink-clamping to dist={m_clamped['distFromBottom']} silently re-pinned!",
            )
            clamped_top = m_clamped["scrollTop"]

            # Next swarm turn starts and appends 1200px of live output below
            self.server.broadcast_ws(
                {"type": "run_start", "conversation_id": CONV_ID, "run_id": "run-51", "model": "hydrogen-xh"}
            )
            for idx in range(12):
                self.server.broadcast_ws(
                    {
                        "type": "run_delta",
                        "conversation_id": CONV_ID,
                        "run_id": "run-51",
                        "delta": f"\n\nNew tall swarm reply paragraph {idx}: should grow strictly below viewport without pulling scrollTop down.",
                    }
                )
                page.wait_for_timeout(30)
            page.wait_for_timeout(450)

            m_after = self._scroll_metrics(page)
            self.assertFalse(m_after["isPinnedClass"], "Must remain unpinned when next swarm turn grows")
            self.assertLessEqual(
                abs(m_after["scrollTop"] - clamped_top),
                3.0,
                f"RC4/RC5 jump to bottom: scrollTop jumped {clamped_top} -> {m_after['scrollTop']}",
            )
            self.assertGreater(m_after["distFromBottom"], 250, "New content must remain below locked viewport")
            self.assertEqual(page_errors, [], f"Unexpected JS page errors: {page_errors}")
        finally:
            context.close()

    def test_case4_explicit_user_repin_via_fab_and_wheel_down(self):
        """Explicit user actions (scroll-to-bottom FAB & scrolling down to bottom with wheel)
        still cleanly re-pin and resume live bottom tracking."""
        self.server.reset_conv(active_stream_paragraphs=10, running=True, run_id="run-50")
        context, page, page_errors = self._open_swarm_conversation()
        try:
            box = page.locator("#chat-scroll").bounding_box()
            cx = box["x"] + box["width"] * 0.5
            cy = box["y"] + box["height"] * 0.5
            page.mouse.move(cx, cy)

            # 1. Scroll up enough to reveal FAB (>220px)
            for _ in range(4):
                page.mouse.wheel(0, -180)
                page.wait_for_timeout(40)
            page.wait_for_timeout(200)
            m1 = self._scroll_metrics(page)
            self.assertFalse(m1["isPinnedClass"])
            self.assertGreater(m1["distFromBottom"], 240)

            # Click Scroll-to-Bottom FAB
            page.locator("#btn-scroll-bottom").click()
            page.wait_for_function(
                """() => {
                    const sc = document.getElementById('chat-scroll');
                    const maxScroll = Math.max(0, sc.scrollHeight - sc.clientHeight);
                    return sc.classList.contains('is-pinned-bottom') && (maxScroll - sc.scrollTop) <= 4;
                }""",
                timeout=5000,
            )

            # 2. Move pointer back into #chat-scroll, scroll up, then wheel back DOWN to bottom
            page.mouse.move(cx, cy)
            page.mouse.wheel(0, -220)
            page.wait_for_timeout(420)
            m2 = self._scroll_metrics(page)
            self.assertFalse(m2["isPinnedClass"])

            for _ in range(4):
                page.mouse.wheel(0, 120)
                page.wait_for_timeout(45)
            page.wait_for_timeout(250)
            m3 = self._scroll_metrics(page)
            self.assertTrue(m3["isPinnedClass"], f"Explicit user wheel-down to bottom must re-pin: {m3}")
            self.assertLessEqual(m3["distFromBottom"], 6.0)

            # 3. Verify live delta follows bottom again once re-pinned
            self.server.broadcast_ws(
                {
                    "type": "run_delta",
                    "conversation_id": CONV_ID,
                    "run_id": "run-50",
                    "delta": "\n\nPost-repin live line 1.\n\nPost-repin live line 2.\n\nPost-repin live line 3.",
                }
            )
            page.wait_for_timeout(400)
            m4 = self._scroll_metrics(page)
            self.assertTrue(m4["isPinnedClass"])
            self.assertLessEqual(m4["distFromBottom"], 6.0)
            self.assertEqual(page_errors, [], f"Unexpected JS page errors: {page_errors}")
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
