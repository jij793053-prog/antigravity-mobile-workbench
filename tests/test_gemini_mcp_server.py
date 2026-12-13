"""Comprehensive unit tests for gemini_mcp_server.GeminiMcpBridge.

Covers:
- Path matching (`is_mcp_or_oauth_path`)
- OAuth 2.1 Discovery (`/.well-known/*`), 401 `WWW-Authenticate`
- Dynamic Client Registration (`/register`) + open-redirect whitelist enforcement
- OAuth 2.1 Authorization Code + PKCE (S256) + Refresh Token rotation + multi-account + persistence + revocation
- 256-bit path-secret access, rotation, disablement, and global enable toggle
- Strict Origin / CORS enforcement (no wildcard `*`, rejects disallowed origins)
- Streamable HTTP MCP (`2025-03-26` & `2025-11-25`) JSON-RPC lifecycle & tier gating
- All 8 sandboxed tools (happy paths, sensitive path blocking, traversal/symlink blocking,
  secret redaction, CRLF preservation, two-phase atomic `safe_patch` CAS conflict rollback,
  and `rollback_last` restoration)
- Management API (`get_status`, `update_config`, `rotate_secret`, `reset_oauth_password`,
  `revoke_all_tokens`, `get_audit_logs`, `read_task_note`, `rollback_last_patch`)
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import pathlib
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.parse

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

_PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from gemini_mcp_server import GeminiMcpBridge  # noqa: E402

_SCRATCH_BASE = (
    _PROJECT_ROOT.parent.parent / "scratch" / "test_gemini_mcp_server"
    if (_PROJECT_ROOT.parent.name.lower() == "projects" and (_PROJECT_ROOT.parent.parent / "scratch").is_dir())
    else pathlib.Path(tempfile.gettempdir()) / "test_gemini_mcp_server"
)
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    return verifier, challenge


def _init_git_repo(repo_dir: pathlib.Path) -> None:
    env = dict(os.environ)
    env["GIT_AUTHOR_NAME"] = "Test User"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test User"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"

    def _run(*cmd: str) -> None:
        proc = subprocess.run(
            list(cmd),
            cwd=str(repo_dir),
            env=env,
            capture_output=True,
            text=True,
            creationflags=_NO_WINDOW,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git command failed: {cmd}\n{proc.stderr}")

    _run("git", "init", "-b", "main")
    _run("git", "config", "user.name", "Test User")
    _run("git", "config", "user.email", "test@example.com")
    _run("git", "add", "app.py", "module.ts", "lib.rs", "README.md", "crlf.txt")
    _run("git", "commit", "-m", "initial commit")


class TestGeminiMcpBridge(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        _SCRATCH_BASE.mkdir(parents=True, exist_ok=True)
        self.tmp_root = pathlib.Path(tempfile.mkdtemp(prefix="run_", dir=str(_SCRATCH_BASE)))
        self.workspace = self.tmp_root / "workspace"
        self.sub_workspace = self.workspace / "subproject"
        self.outside_dir = self.tmp_root / "outside"
        self.state_dir = self.tmp_root / "mcp_state"

        self.workspace.mkdir(parents=True)
        self.sub_workspace.mkdir(parents=True)
        self.outside_dir.mkdir(parents=True)
        self.state_dir.mkdir(parents=True)

        # Populate sample workspace files
        (self.workspace / "app.py").write_text(
            '"""Sample app."""\n\n'
            'SECRET_INLINE = "CUSTOM_LEAK_TOKEN_999"\n\n'
            "class Greeter:\n"
            "    def hello(self, name):\n"
            '        return f"Hello {name}"\n\n'
            "async def run_job(task_id):\n"
            "    return task_id\n",
            encoding="utf-8",
        )
        (self.workspace / "module.ts").write_text(
            "export interface User {\n  id: string;\n}\n\n"
            "export class UserService {\n  get() { return null; }\n}\n\n"
            "export async function fetchUser(id: string) {\n  return id;\n}\n\n"
            "export const formatUser = (u: User) => u.id;\n",
            encoding="utf-8",
        )
        (self.workspace / "lib.rs").write_text(
            "pub struct Engine;\n\n"
            "impl Engine {\n"
            "    pub async fn start(&self) {}\n"
            "}\n",
            encoding="utf-8",
        )
        (self.workspace / "README.md").write_text(
            "# Project Title\n\n"
            "```markdown\n# Not A Real Heading\n```\n\n"
            "## Architecture\nDetails here.\n",
            encoding="utf-8",
        )
        # CRLF file for line-ending preservation test
        (self.workspace / "crlf.txt").write_bytes(
            b"line_one\r\nline_two\r\nline_three\r\n"
        )
        # Noise directories that must be skipped
        (self.workspace / "node_modules" / "pkg").mkdir(parents=True)
        (self.workspace / "node_modules" / "pkg" / "index.js").write_text("console.log('noise');\n", encoding="utf-8")
        (self.workspace / "__pycache__").mkdir(parents=True)
        (self.workspace / "__pycache__" / "app.cpython-314.pyc").write_bytes(b"\x00\x01\x02")

        # Sensitive files that MUST be blocked everywhere
        (self.workspace / ".env").write_text("DB_PASS=supersecret\n", encoding="utf-8")
        (self.workspace / ".env.local").write_text("API_KEY=local_secret\n", encoding="utf-8")
        (self.workspace / "mobile_config.json").write_text('{"token":"topsecret"}\n', encoding="utf-8")
        (self.workspace / "private.key").write_text("PRIVATE KEY MATERIAL\n", encoding="utf-8")
        (self.workspace / "cert.pem").write_text("PEM MATERIAL\n", encoding="utf-8")
        (self.workspace / "keystore.jks").write_bytes(b"JKS_BINARY_DATA")
        (self.workspace / ".ssh").mkdir(parents=True)
        (self.workspace / ".ssh" / "id_rsa").write_text("SSH KEY\n", encoding="utf-8")

        # Outside file for path traversal checks
        (self.outside_dir / "secret_outside.txt").write_text("OUTSIDE_SECRET_DATA\n", encoding="utf-8")

        # Initialize git repo (creates .git/config too)
        _init_git_repo(self.workspace)

        self.public_info = {
            "url": "https://mybox.ts.net",
            "kind": "tailscale_funnel",
            "is_fixed": True,
        }

        self.bridge = self._make_bridge()
        self.app = web.Application()
        self.bridge.register_routes(self.app)
        self.server = TestServer(self.app)
        await self.server.start_server()
        self.client = TestClient(self.server)

    async def asyncTearDown(self) -> None:
        await self.client.close()
        await self.server.close()
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def _make_bridge(self) -> GeminiMcpBridge:
        def _is_sensitive(p: pathlib.Path) -> bool:
            # Mirrors agy_mobile_server._is_sensitive_path expecting pathlib.Path
            rp = p.resolve()
            return rp.name.lower() == "custom_secret.txt"

        def _redact(text: str) -> str:
            return text.replace("CUSTOM_LEAK_TOKEN_999", "[REDACTED_CUSTOM]")

        return GeminiMcpBridge(
            state_dir=str(self.state_dir),
            get_workspace_root=lambda: self.workspace,
            get_allowed_roots=lambda: (self.workspace,),
            is_sensitive_path=_is_sensitive,
            redact_secrets=_redact,
            get_public_base_url=lambda: dict(self.public_info),
        )

    async def _oauth_full_flow(
        self,
        *,
        redirect_uri: str = "https://gemini.google.com/oauth/callback",
        client_name: str = "Gemini Web Test",
        auth_method: str = "none",
    ) -> dict[str, str]:
        reg_resp = await self.client.post(
            "/register",
            json={
                "client_name": client_name,
                "redirect_uris": [redirect_uri],
                "token_endpoint_auth_method": auth_method,
            },
        )
        self.assertEqual(reg_resp.status, 201)
        reg = await reg_resp.json()
        cid = reg["client_id"]
        csec = reg.get("client_secret", "")

        verifier, challenge = _pkce_pair()
        status = self.bridge.get_status()
        auth_resp = await self.client.post(
            "/oauth/authorize",
            data={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "st_12345",
                "password": status["oauth_password"],
                "action": "approve",
            },
            allow_redirects=False,
        )
        self.assertEqual(auth_resp.status, 302)
        loc = auth_resp.headers["Location"]
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(loc).query)
        self.assertEqual(q["state"][0], "st_12345")
        code = q["code"][0]

        tok_form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": cid,
            "code_verifier": verifier,
        }
        if csec:
            tok_form["client_secret"] = csec

        tok_resp = await self.client.post("/oauth/token", data=tok_form)
        self.assertEqual(tok_resp.status, 200)
        tok = await tok_resp.json()
        return {
            "client_id": cid,
            "client_secret": csec,
            "code": code,
            "verifier": verifier,
            "access_token": tok["access_token"],
            "refresh_token": tok["refresh_token"],
            "expires_in": tok["expires_in"],
        }

    async def _rpc_oauth(
        self,
        token: str,
        method: str,
        params: dict | None = None,
        req_id: int | None = 1,
        extra_headers: dict[str, str] | None = None,
    ):
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if req_id is not None:
            payload["id"] = req_id
        if params is not None:
            payload["params"] = params
        headers = {"Authorization": f"Bearer {token}"}
        if extra_headers:
            headers.update(extra_headers)
        return await self.client.post("/mcp", json=payload, headers=headers)

    async def _rpc_secret(
        self,
        method: str,
        params: dict | None = None,
        req_id: int | None = 1,
        secret: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ):
        if secret is None:
            secret = self.bridge.get_status()["mcp_secret_url"].rsplit("/", 1)[-1]
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if req_id is not None:
            payload["id"] = req_id
        if params is not None:
            payload["params"] = params
        return await self.client.post(f"/mcp/{secret}", json=payload, headers=extra_headers or {})

    # ------------------------------------------------------------------
    # 1. Path Helper & Management Status Contract
    # ------------------------------------------------------------------

    def test_is_mcp_or_oauth_path(self) -> None:
        for p in (
            "/mcp",
            "/mcp/",
            "/mcp/secret123",
            "/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/mcp",
            "/.well-known/oauth-authorization-server",
            "/oauth/authorize",
            "/oauth/token",
            "/register",
        ):
            self.assertTrue(self.bridge.is_mcp_or_oauth_path(p), f"Expected True for {p}")

        for p in (
            "/",
            "/health",
            "/ws",
            "/api/gemini-mcp/status",
            "/api/models",
            "/mcp2",
            "/mcp-other",
            "/.well-known/other",
            "/register-extra",
        ):
            self.assertFalse(self.bridge.is_mcp_or_oauth_path(p), f"Expected False for {p}")

    def test_status_contract_and_config_updates(self) -> None:
        st = self.bridge.get_status()
        expected_keys = {
            "enabled",
            "permission_tier",
            "app_name",
            "allow_path_secret",
            "workspace_root",
            "custom_workspace_root",
            "extra_roots",
            "auto_checkpoint_before_cmd",
            "checkpoints_count",
            "public_base_url",
            "public_url_kind",
            "public_url_fixed",
            "mcp_url",
            "mcp_secret_url",
            "oauth_password",
            "oauth_client_id",
            "oauth_client_secret",
            "active_tokens_count",
            "tools",
            "task_note_exists",
            "last_patch_id",
            "patch_backups_count",
            "audit_count",
        }
        self.assertEqual(set(st.keys()), expected_keys)
        self.assertTrue(st["enabled"])
        self.assertEqual(st["permission_tier"], "handoff")
        self.assertEqual(st["app_name"], "AntigravityLocal")
        self.assertTrue(st["allow_path_secret"])
        self.assertEqual(st["mcp_url"], "https://mybox.ts.net/mcp")
        self.assertTrue(st["mcp_secret_url"].startswith("https://mybox.ts.net/mcp/"))
        self.assertEqual(len(st["tools"]), 15)
        self.assertTrue(st["auto_checkpoint_before_cmd"])
        self.assertEqual(st["checkpoints_count"], 0)
        self.assertFalse(st["task_note_exists"])

        # Valid config update
        st2 = self.bridge.update_config({
            "app_name": "MyLocalAgy",
            "permission_tier": "patch",
            "custom_workspace_root": str(self.sub_workspace),
        })
        self.assertEqual(st2["app_name"], "MyLocalAgy")
        self.assertEqual(st2["permission_tier"], "patch")
        self.assertEqual(st2["workspace_root"], self.sub_workspace.resolve().as_posix())

        # Invalid updates rejected
        with self.assertRaises(ValueError):
            self.bridge.update_config({"permission_tier": "root_shell"})
        with self.assertRaises(ValueError):
            self.bridge.update_config({"custom_workspace_root": str(self.outside_dir)})
        with self.assertRaises(ValueError):
            self.bridge.update_config({"custom_workspace_root": str(self.state_dir)})

        # Clear custom_workspace_root back to default
        st3 = self.bridge.update_config({"custom_workspace_root": ""})
        self.assertEqual(st3["workspace_root"], self.workspace.resolve().as_posix())

    # ------------------------------------------------------------------
    # 2. Unauthenticated 401 WWW-Authenticate + Discovery + CORS
    # ------------------------------------------------------------------

    async def test_unauthenticated_401_and_discovery(self) -> None:
        resp = await self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        self.assertEqual(resp.status, 401)
        www_auth = resp.headers.get("WWW-Authenticate", "")
        self.assertIn("Bearer", www_auth)
        self.assertIn(
            'resource_metadata="https://mybox.ts.net/.well-known/oauth-protected-resource"',
            www_auth,
        )

        # Discovery endpoints
        for path in (
            "/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/mcp",
        ):
            r = await self.client.get(path)
            self.assertEqual(r.status, 200)
            data = await r.json()
            self.assertEqual(data["resource"], "https://mybox.ts.net/mcp")
            self.assertEqual(data["authorization_servers"], ["https://mybox.ts.net"])

        r_as = await self.client.get("/.well-known/oauth-authorization-server")
        self.assertEqual(r_as.status, 200)
        as_data = await r_as.json()
        self.assertEqual(as_data["issuer"], "https://mybox.ts.net")
        self.assertEqual(as_data["authorization_endpoint"], "https://mybox.ts.net/oauth/authorize")
        self.assertEqual(as_data["token_endpoint"], "https://mybox.ts.net/oauth/token")
        self.assertEqual(as_data["registration_endpoint"], "https://mybox.ts.net/register")
        self.assertIn("S256", as_data["code_challenge_methods_supported"])

    async def test_strict_cors_origin_filtering(self) -> None:
        # Illegal origins MUST be rejected with 403 and NO Access-Control-Allow-Origin
        for bad_origin in (
            "https://evil.example.com",
            "https://gemini.google.com.evil.com",
            "http://gemini.google.com",
            "null",
        ):
            r_opt = await self.client.options("/mcp", headers={"Origin": bad_origin})
            self.assertEqual(r_opt.status, 403, f"OPTIONS should reject {bad_origin}")
            self.assertNotIn("Access-Control-Allow-Origin", r_opt.headers)
            self.assertEqual(r_opt.headers.get("Vary"), "Origin")

            r_post = await self.client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                headers={"Origin": bad_origin},
            )
            self.assertEqual(r_post.status, 403, f"POST should reject {bad_origin}")
            self.assertNotIn("Access-Control-Allow-Origin", r_post.headers)

        # Allowed origins MUST echo exact Origin (never '*') and expose MCP headers
        for good_origin in (
            "https://gemini.google.com",
            "https://gemini.google.com:443",
            "http://127.0.0.1:18795",
            "http://localhost:5173",
        ):
            r_opt = await self.client.options("/mcp", headers={"Origin": good_origin})
            self.assertEqual(r_opt.status, 204, f"OPTIONS should allow {good_origin}")
            self.assertEqual(r_opt.headers.get("Access-Control-Allow-Origin"), good_origin)
            self.assertNotEqual(r_opt.headers.get("Access-Control-Allow-Origin"), "*")
            self.assertEqual(r_opt.headers.get("Vary"), "Origin")
            expose = r_opt.headers.get("Access-Control-Expose-Headers", "")
            self.assertIn("Mcp-Session-Id", expose)
            self.assertIn("MCP-Protocol-Version", expose)

    # ------------------------------------------------------------------
    # 3. OAuth 2.1 + PKCE + DCR + Refresh + Multi-Account + Revoke
    # ------------------------------------------------------------------

    async def test_oauth_dcr_open_redirect_and_pkce_security(self) -> None:
        # Reject open redirect URIs in /register
        for bad_uri in (
            "https://evil.com/callback",
            "http://gemini.google.com/callback",
            "https://gemini.google.com.evil.com/cb",
            "javascript:alert(1)",
            "https://user:pass@gemini.google.com/cb",
        ):
            r = await self.client.post("/register", json={"redirect_uris": [bad_uri]})
            self.assertEqual(r.status, 400, f"Should reject redirect_uri {bad_uri}")

        # Register valid client
        r_ok = await self.client.post(
            "/register",
            json={
                "client_name": "Gemini App",
                "redirect_uris": ["https://gemini.google.com/oauth/cb"],
            },
        )
        self.assertEqual(r_ok.status, 201)
        cid = (await r_ok.json())["client_id"]
        verifier, challenge = _pkce_pair()

        # GET /oauth/authorize rejects plain PKCE & mismatched redirect_uri
        r_plain = await self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "https://gemini.google.com/oauth/cb",
                "code_challenge": challenge,
                "code_challenge_method": "plain",
            },
        )
        self.assertEqual(r_plain.status, 400)

        r_mismatch = await self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "https://accounts.google.com/other",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        self.assertEqual(r_mismatch.status, 400)

        # Valid GET renders bilingual HTML form with CSP + X-Frame-Options
        r_form = await self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "https://gemini.google.com/oauth/cb",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "xyz",
            },
        )
        self.assertEqual(r_form.status, 200)
        self.assertEqual(r_form.headers.get("X-Frame-Options"), "DENY")
        html_body = await r_form.text()
        self.assertIn("OAuth 授权口令", html_body)
        self.assertIn("Gemini App", html_body)

        # Wrong password -> 401
        r_bad_pw = await self.client.post(
            "/oauth/authorize",
            data={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "https://gemini.google.com/oauth/cb",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "password": "wrong-password-123",
                "action": "approve",
            },
            allow_redirects=False,
        )
        self.assertEqual(r_bad_pw.status, 401)

        # Deny action -> 302 with error=access_denied
        r_deny = await self.client.post(
            "/oauth/authorize",
            data={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "https://gemini.google.com/oauth/cb",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "deny_state",
                "action": "deny",
            },
            allow_redirects=False,
        )
        self.assertEqual(r_deny.status, 302)
        q_deny = urllib.parse.parse_qs(urllib.parse.urlsplit(r_deny.headers["Location"]).query)
        self.assertEqual(q_deny["error"][0], "access_denied")
        self.assertEqual(q_deny["state"][0], "deny_state")

        # Valid password -> code, but WRONG code_verifier fails & burns one-time code
        r_ok_auth = await self.client.post(
            "/oauth/authorize",
            data={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "https://gemini.google.com/oauth/cb",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "password": self.bridge.get_status()["oauth_password"],
                "action": "approve",
            },
            allow_redirects=False,
        )
        self.assertEqual(r_ok_auth.status, 302)
        code = urllib.parse.parse_qs(urllib.parse.urlsplit(r_ok_auth.headers["Location"]).query)["code"][0]

        r_wrong_v = await self.client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "https://gemini.google.com/oauth/cb",
                "client_id": cid,
                "code_verifier": "a" * 64,
            },
        )
        self.assertEqual(r_wrong_v.status, 400)

        # Replaying the burned code even with correct verifier MUST fail
        r_replay = await self.client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "https://gemini.google.com/oauth/cb",
                "client_id": cid,
                "code_verifier": verifier,
            },
        )
        self.assertEqual(r_replay.status, 400)

    async def test_oauth_multi_account_refresh_persistence_and_revoke(self) -> None:
        acc1 = await self._oauth_full_flow(client_name="Gemini Account 1")
        acc2 = await self._oauth_full_flow(
            redirect_uri="http://127.0.0.1:4321/cb",
            client_name="Gemini Account 2",
            auth_method="client_secret_post",
        )
        self.assertEqual(acc1["expires_in"], 30 * 24 * 3600)
        self.assertEqual(self.bridge.get_status()["active_tokens_count"], 2)

        # Raw tokens MUST NOT appear in plaintext inside tokens.json (hashed at rest)
        raw_tokens_file = (self.state_dir / "tokens.json").read_text(encoding="utf-8")
        self.assertNotIn(acc1["access_token"], raw_tokens_file)
        self.assertNotIn(acc1["refresh_token"], raw_tokens_file)

        # Both accounts concurrently call /mcp without displacing each other
        r1 = await self._rpc_oauth(acc1["access_token"], "ping")
        r2 = await self._rpc_oauth(acc2["access_token"], "ping")
        self.assertEqual(r1.status, 200)
        self.assertEqual(r2.status, 200)

        # Refresh Account 1 token; Account 2 remains unaffected
        r_ref = await self.client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": acc1["refresh_token"],
                "client_id": acc1["client_id"],
            },
        )
        self.assertEqual(r_ref.status, 200)
        ref_data = await r_ref.json()
        new_acc1_token = ref_data["access_token"]
        self.assertNotEqual(new_acc1_token, acc1["access_token"])

        # Old Account 1 access & refresh tokens are now invalid
        r_old1 = await self._rpc_oauth(acc1["access_token"], "ping")
        self.assertEqual(r_old1.status, 401)
        r_old_ref = await self.client.post(
            "/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": acc1["refresh_token"]},
        )
        self.assertEqual(r_old_ref.status, 400)

        # New Account 1 token & Account 2 token BOTH work
        self.assertEqual((await self._rpc_oauth(new_acc1_token, "ping")).status, 200)
        self.assertEqual((await self._rpc_oauth(acc2["access_token"], "ping")).status, 200)

        # Restart persistence: a brand-new GeminiMcpBridge instance loads tokens & config cleanly
        restarted_bridge = self._make_bridge()
        self.assertEqual(restarted_bridge.get_status()["active_tokens_count"], 2)

        # Password reset invalidates old password
        old_pw = self.bridge.get_status()["oauth_password"]
        new_pw = self.bridge.reset_oauth_password()["oauth_password"]
        self.assertNotEqual(old_pw, new_pw)

        # Revoke all tokens immediately blocks both accounts
        st_rev = self.bridge.revoke_all_tokens()
        self.assertEqual(st_rev["active_tokens_count"], 0)
        self.assertEqual((await self._rpc_oauth(new_acc1_token, "ping")).status, 401)
        self.assertEqual((await self._rpc_oauth(acc2["access_token"], "ping")).status, 401)

    # ------------------------------------------------------------------
    # 4. Path Secret, Rotation, Disablement & MCP Protocol Lifecycle
    # ------------------------------------------------------------------

    async def test_path_secret_and_protocol_lifecycle(self) -> None:
        # Wrong secret -> 401
        r_bad = await self._rpc_secret("ping", secret="wrong-secret-token")
        self.assertEqual(r_bad.status, 401)

        # Initialize negotiates 2025-11-25 and issues Mcp-Session-Id
        r_init = await self._rpc_secret(
            "initialize",
            params={"protocolVersion": "2025-11-25", "clientInfo": {"name": "gemini"}},
            extra_headers={"Origin": "https://gemini.google.com"},
        )
        self.assertEqual(r_init.status, 200)
        sid = r_init.headers.get("Mcp-Session-Id", "")
        self.assertTrue(len(sid) >= 16)
        self.assertEqual(r_init.headers.get("MCP-Protocol-Version"), "2025-11-25")
        init_body = await r_init.json()
        self.assertEqual(init_body["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(init_body["result"]["serverInfo"]["name"], "AntigravityLocal")

        # notifications/initialized -> 202 Accepted
        r_notif = await self._rpc_secret(
            "notifications/initialized",
            req_id=None,
            extra_headers={"Mcp-Session-Id": sid},
        )
        self.assertEqual(r_notif.status, 202)

        # resources/list & prompts/list
        r_res = await self._rpc_secret("resources/list")
        self.assertEqual((await r_res.json())["result"], {"resources": []})
        r_prm = await self._rpc_secret("prompts/list")
        self.assertEqual((await r_prm.json())["result"], {"prompts": []})

        # GET /mcp/{secret} -> 405 Method Not Allowed; DELETE -> 204
        cur_sec = self.bridge.get_status()["mcp_secret_url"].rsplit("/", 1)[-1]
        r_get = await self.client.get(f"/mcp/{cur_sec}")
        self.assertEqual(r_get.status, 405)
        r_del = await self.client.delete(f"/mcp/{cur_sec}", headers={"Mcp-Session-Id": sid})
        self.assertEqual(r_del.status, 204)

        # Rotate secret -> old fails, new succeeds
        old_sec = cur_sec
        new_sec = self.bridge.rotate_secret()["mcp_secret_url"].rsplit("/", 1)[-1]
        self.assertNotEqual(old_sec, new_sec)
        self.assertEqual((await self._rpc_secret("ping", secret=old_sec)).status, 401)
        self.assertEqual((await self._rpc_secret("ping", secret=new_sec)).status, 200)

        # Disable path secret -> 403
        self.bridge.update_config({"allow_path_secret": False})
        self.assertEqual((await self._rpc_secret("ping", secret=new_sec)).status, 403)
        self.bridge.update_config({"allow_path_secret": True})

        # Disable entire MCP bridge -> 503
        self.bridge.update_config({"enabled": False})
        self.assertEqual((await self._rpc_secret("ping", secret=new_sec)).status, 503)
        self.assertEqual((await self.client.get("/.well-known/oauth-protected-resource")).status, 503)
        self.bridge.update_config({"enabled": True})

    # ------------------------------------------------------------------
    # 5. Permission Tier Gating (`readonly` / `handoff` / `patch`)
    # ------------------------------------------------------------------

    async def test_permission_tier_tools_visibility_and_enforcement(self) -> None:
        # Default: handoff -> 8 tools (6 readonly incl. system_info + write_task_note + create_checkpoint)
        r_h = await self._rpc_secret("tools/list")
        h_tools = {t["name"]: t for t in (await r_h.json())["result"]["tools"]}
        self.assertEqual(
            set(h_tools.keys()),
            {
                "workspace_snapshot",
                "code_outline",
                "code_search",
                "batch_read",
                "git_diff",
                "system_info",
                "write_task_note",
                "create_checkpoint",
            },
        )
        self.assertTrue(h_tools["batch_read"]["annotations"]["readOnlyHint"])
        self.assertFalse(h_tools["batch_read"]["annotations"]["destructiveHint"])
        self.assertFalse(h_tools["write_task_note"]["annotations"]["readOnlyHint"])
        self.assertFalse(h_tools["write_task_note"]["annotations"]["destructiveHint"])
        self.assertFalse(h_tools["create_checkpoint"]["annotations"]["destructiveHint"])

        # Calling safe_patch or run_command in handoff MUST be rejected with JSON-RPC error -32003
        r_block = await self._rpc_secret(
            "tools/call",
            params={"name": "safe_patch", "arguments": {"edits": []}},
        )
        block_data = await r_block.json()
        self.assertIn("error", block_data)
        self.assertEqual(block_data["error"]["code"], -32003)

        r_cmd_block = await self._rpc_secret(
            "tools/call",
            params={"name": "run_command", "arguments": {"command": "echo hi"}},
        )
        self.assertEqual((await r_cmd_block.json())["error"]["code"], -32003)

        # Readonly -> 6 tools; write_task_note blocked
        self.bridge.update_config({"permission_tier": "readonly"})
        r_ro = await self._rpc_secret("tools/list")
        ro_names = {t["name"] for t in (await r_ro.json())["result"]["tools"]}
        self.assertEqual(
            ro_names,
            {"workspace_snapshot", "code_outline", "code_search", "batch_read", "git_diff", "system_info"},
        )
        r_ro_block = await self._rpc_secret(
            "tools/call",
            params={"name": "write_task_note", "arguments": {"content": "hello"}},
        )
        self.assertEqual((await r_ro_block.json())["error"]["code"], -32003)

        # Patch -> 11 tools; safe_patch, rollback_last & restore_checkpoint have destructiveHint=True; run_command still blocked
        self.bridge.update_config({"permission_tier": "patch"})
        r_p = await self._rpc_secret("tools/list")
        p_tools = {t["name"]: t for t in (await r_p.json())["result"]["tools"]}
        self.assertEqual(len(p_tools), 11)
        self.assertTrue(p_tools["safe_patch"]["annotations"]["destructiveHint"])
        self.assertTrue(p_tools["rollback_last"]["annotations"]["destructiveHint"])
        self.assertTrue(p_tools["restore_checkpoint"]["annotations"]["destructiveHint"])

        # Full Agent -> all 15 tools
        self.bridge.update_config({"permission_tier": "full_agent"})
        r_fa = await self._rpc_secret("tools/list")
        fa_tools = {t["name"]: t for t in (await r_fa.json())["result"]["tools"]}
        self.assertEqual(len(fa_tools), 15)
        self.assertTrue(fa_tools["run_command"]["annotations"]["destructiveHint"])
        self.assertTrue(fa_tools["command_status"]["annotations"]["readOnlyHint"])
        self.assertTrue(fa_tools["write_file"]["annotations"]["destructiveHint"])
        self.assertTrue(fa_tools["file_ops"]["annotations"]["destructiveHint"])

    # ------------------------------------------------------------------
    # 6. All 8 Tools + Security Sandbox + Redaction + CAS/Rollback
    # ------------------------------------------------------------------

    async def test_readonly_tools_and_security_boundaries(self) -> None:
        # 1) workspace_snapshot: skips node_modules, __pycache__, .git, .env, mobile_config.json, .ssh
        r_snap = await self._rpc_secret("tools/call", params={"name": "workspace_snapshot", "arguments": {}})
        snap_res = (await r_snap.json())["result"]
        self.assertFalse(snap_res["isError"])
        snap_text = snap_res["content"][0]["text"]
        self.assertIn("app.py", snap_text)
        self.assertIn("branch: main", snap_text)
        for forbidden in (".env", "mobile_config.json", "private.key", "cert.pem", "keystore.jks", "id_rsa", "node_modules", "__pycache__"):
            self.assertNotIn(forbidden, snap_text)

        # 2) code_outline: Python AST, TypeScript, Rust, Markdown (ignores fenced heading)
        r_py = await self._rpc_secret("tools/call", params={"name": "code_outline", "arguments": {"path": "app.py"}})
        py_out = (await r_py.json())["result"]["content"][0]["text"]
        self.assertIn("class Greeter", py_out)
        self.assertIn("def Greeter.hello(self, name)", py_out)
        self.assertIn("async def run_job(task_id)", py_out)

        r_ts = await self._rpc_secret("tools/call", params={"name": "code_outline", "arguments": {"path": "module.ts"}})
        ts_out = (await r_ts.json())["result"]["content"][0]["text"]
        self.assertIn("interface User", ts_out)
        self.assertIn("class UserService", ts_out)
        self.assertIn("function fetchUser", ts_out)
        self.assertIn("const_fn formatUser", ts_out)

        r_rs = await self._rpc_secret("tools/call", params={"name": "code_outline", "arguments": {"path": "lib.rs"}})
        rs_out = (await r_rs.json())["result"]["content"][0]["text"]
        self.assertIn("struct Engine", rs_out)
        self.assertIn("impl Engine", rs_out)
        self.assertIn("fn start", rs_out)

        r_md = await self._rpc_secret("tools/call", params={"name": "code_outline", "arguments": {"path": "README.md"}})
        md_out = (await r_md.json())["result"]["content"][0]["text"]
        self.assertIn("# Project Title", md_out)
        self.assertIn("## Architecture", md_out)
        self.assertNotIn("Not A Real Heading", md_out)

        # 3) code_search: finds code, redacts secrets, NEVER leaks .env / mobile_config.json
        r_srch = await self._rpc_secret(
            "tools/call",
            params={"name": "code_search", "arguments": {"query": "supersecret|topsecret|SECRET_INLINE", "is_regex": True}},
        )
        srch_out = (await r_srch.json())["result"]["content"][0]["text"]
        srch_body = srch_out.split("\n\n", 1)[1] if "\n\n" in srch_out else srch_out
        self.assertIn("-> 1 match(es)", srch_out)
        self.assertIn("SECRET_INLINE", srch_body)
        self.assertIn("[REDACTED_CUSTOM]", srch_body)
        self.assertNotIn("CUSTOM_LEAK_TOKEN_999", srch_out)
        self.assertNotIn("supersecret", srch_body)
        self.assertNotIn("topsecret", srch_body)
        self.assertNotIn(".env", srch_body)
        self.assertNotIn("mobile_config.json", srch_body)

        # 4) batch_read: CAS sha256 header, line numbers, redaction, chunk truncation
        r_br = await self._rpc_secret(
            "tools/call",
            params={
                "name": "batch_read",
                "arguments": {
                    "requests": [
                        {"path": "app.py", "start_line": 1, "end_line": 6},
                        {"path": "crlf.txt"},
                    ]
                },
            },
        )
        br_res = (await r_br.json())["result"]
        self.assertFalse(br_res["isError"])
        br_text = br_res["content"][0]["text"]
        self.assertRegex(br_text, r"sha256:[0-9a-f]{16}")
        self.assertIn("eol:CRLF", br_text)
        self.assertIn("[REDACTED_CUSTOM]", br_text)
        self.assertNotIn("CUSTOM_LEAK_TOKEN_999", br_text)

        # Sensitive files & traversal MUST be rejected
        for blocked in (
            ".env",
            ".env.local",
            "mobile_config.json",
            "private.key",
            "cert.pem",
            "keystore.jks",
            ".ssh/id_rsa",
            ".git/config",
            "../outside/secret_outside.txt",
            str(self.outside_dir / "secret_outside.txt"),
            str(self.state_dir / "config.json"),
        ):
            r_blk = await self._rpc_secret(
                "tools/call",
                params={"name": "batch_read", "arguments": {"requests": [{"path": blocked}]}},
            )
            res_blk = (await r_blk.json())["result"]
            self.assertTrue(res_blk["isError"], f"batch_read MUST reject {blocked}")
            self.assertNotIn("supersecret", res_blk["content"][0]["text"])
            self.assertNotIn("OUTSIDE_SECRET_DATA", res_blk["content"][0]["text"])

        # Custom callback sensitive file
        (self.workspace / "custom_secret.txt").write_text("SHOULD_NOT_READ\n", encoding="utf-8")
        r_cb = await self._rpc_secret(
            "tools/call",
            params={"name": "batch_read", "arguments": {"requests": [{"path": "custom_secret.txt"}]}},
        )
        self.assertTrue((await r_cb.json())["result"]["isError"])

        # 5) git_diff: unstaged & staged + option injection blocked
        (self.workspace / "app.py").write_text(
            (self.workspace / "app.py").read_text(encoding="utf-8") + "\n# unstaged change\n",
            encoding="utf-8",
        )
        r_gd = await self._rpc_secret("tools/call", params={"name": "git_diff", "arguments": {"mode": "unstaged"}})
        gd_text = (await r_gd.json())["result"]["content"][0]["text"]
        self.assertIn("# unstaged change", gd_text)
        self.assertIn("app.py", gd_text)

        # Option injection in git_diff ref MUST fail
        r_inj = await self._rpc_secret(
            "tools/call",
            params={"name": "git_diff", "arguments": {"mode": "ref", "ref": "--output=pwned.txt"}},
        )
        self.assertTrue((await r_inj.json())["result"]["isError"])
        self.assertFalse((self.workspace / "pwned.txt").exists())

    async def test_write_task_note_safe_patch_cas_crlf_and_rollback(self) -> None:
        self.bridge.update_config({"permission_tier": "patch"})

        # 6) write_task_note (overwrite + append) + read_task_note()
        r_w1 = await self._rpc_secret(
            "tools/call",
            params={"name": "write_task_note", "arguments": {"content": "# Plan\n- Step 1\n", "mode": "overwrite"}},
        )
        self.assertFalse((await r_w1.json())["result"]["isError"])
        r_w2 = await self._rpc_secret(
            "tools/call",
            params={"name": "write_task_note", "arguments": {"content": "- Step 2\n", "mode": "append"}},
        )
        self.assertFalse((await r_w2.json())["result"]["isError"])

        note = self.bridge.read_task_note()
        self.assertTrue(note["exists"])
        self.assertEqual(note["content"], "# Plan\n- Step 1\n- Step 2\n")
        self.assertGreater(note["size_bytes"], 0)
        self.assertTrue(self.bridge.get_status()["task_note_exists"])

        # Capture exact CAS digest of crlf.txt before patching
        crlf_orig = (self.workspace / "crlf.txt").read_bytes()
        crlf_sha = hashlib.sha256(crlf_orig).hexdigest()[:16]
        app_orig = (self.workspace / "app.py").read_bytes()

        # 7a) CAS mismatch on 2nd file MUST abort atomically with ZERO writes to 1st file
        r_cas_fail = await self._rpc_secret(
            "tools/call",
            params={
                "name": "safe_patch",
                "arguments": {
                    "summary": "should fail CAS",
                    "edits": [
                        {
                            "path": "crlf.txt",
                            "expected_sha256": f"sha256:{crlf_sha}",
                            "hunks": [{"old": "line_two", "new": "line_TWO_NEW"}],
                        },
                        {
                            "path": "app.py",
                            "expected_sha256": "sha256:0000000000000000",
                            "hunks": [{"old": "Hello {name}", "new": "Hi {name}"}],
                        },
                    ],
                },
            },
        )
        cas_res = (await r_cas_fail.json())["result"]
        self.assertTrue(cas_res["isError"])
        self.assertIn("CAS mismatch", cas_res["content"][0]["text"])
        # Verify ZERO files modified and ZERO backups created
        self.assertEqual((self.workspace / "crlf.txt").read_bytes(), crlf_orig)
        self.assertEqual((self.workspace / "app.py").read_bytes(), app_orig)
        self.assertEqual(self.bridge.get_status()["patch_backups_count"], 0)

        # 7b) Ambiguous hunk MUST abort with ZERO writes
        r_amb = await self._rpc_secret(
            "tools/call",
            params={
                "name": "safe_patch",
                "arguments": {
                    "edits": [
                        {"path": "crlf.txt", "hunks": [{"old": "line_", "new": "row_"}]},
                    ]
                },
            },
        )
        self.assertTrue((await r_amb.json())["result"]["isError"])
        self.assertIn("ambiguous", (await r_amb.json())["result"]["content"][0]["text"])
        self.assertEqual((self.workspace / "crlf.txt").read_bytes(), crlf_orig)

        # 7c) Sensitive path in safe_patch MUST be rejected
        r_sens = await self._rpc_secret(
            "tools/call",
            params={
                "name": "safe_patch",
                "arguments": {
                    "edits": [{"path": ".env", "hunks": [{"old": "supersecret", "new": "hacked"}]}]
                },
            },
        )
        self.assertTrue((await r_sens.json())["result"]["isError"])

        # 7d) Valid two-file atomic safe_patch: patch CRLF file + create new file
        r_ok = await self._rpc_secret(
            "tools/call",
            params={
                "name": "safe_patch",
                "arguments": {
                    "summary": "update crlf and create helper",
                    "edits": [
                        {
                            "path": "crlf.txt",
                            "expected_sha256": f"sha256:{crlf_sha}",
                            "hunks": [{"old": "line_one\nline_two", "new": "line_one\nline_TWO_PATCHED"}],
                        },
                        {
                            "path": "new_dir/helper.py",
                            "mode": "create",
                            "content": "def helper():\n    return 42\n",
                        },
                    ],
                },
            },
        )
        ok_res = (await r_ok.json())["result"]
        self.assertFalse(ok_res["isError"])
        ok_text = ok_res["content"][0]["text"]
        m_pid = re.search(r"(patch_\d+_[0-9a-f]+)", ok_text)
        self.assertIsNotNone(m_pid)
        patch_id = m_pid.group(1)

        # Verify CRLF preserved byte-for-byte!
        self.assertEqual(
            (self.workspace / "crlf.txt").read_bytes(),
            b"line_one\r\nline_TWO_PATCHED\r\nline_three\r\n",
        )
        self.assertEqual(
            (self.workspace / "new_dir" / "helper.py").read_text(encoding="utf-8"),
            "def helper():\n    return 42\n",
        )
        # Verify workspace is NOT polluted with .mcp-trash
        self.assertFalse((self.workspace / ".mcp-trash").exists())
        st_after = self.bridge.get_status()
        self.assertEqual(st_after["last_patch_id"], patch_id)
        self.assertEqual(st_after["patch_backups_count"], 1)

        # 8) rollback_last restores CRLF file & removes newly created file
        r_rb = await self._rpc_secret("tools/call", params={"name": "rollback_last", "arguments": {}})
        rb_res = (await r_rb.json())["result"]
        self.assertFalse(rb_res["isError"])
        self.assertIn(patch_id, rb_res["content"][0]["text"])
        self.assertEqual((self.workspace / "crlf.txt").read_bytes(), crlf_orig)
        self.assertFalse((self.workspace / "new_dir" / "helper.py").exists())

        # Audit logs recorded newest-first with all required fields
        logs = self.bridge.get_audit_logs(limit=20)
        self.assertGreaterEqual(len(logs), 6)
        self.assertEqual(logs[0]["tool"], "rollback_last")
        required_audit_keys = {
            "timestamp",
            "tool",
            "args_summary",
            "ok",
            "duration_ms",
            "bytes",
            "auth_mode",
            "files_touched",
            "error",
        }
        for entry in logs:
            self.assertEqual(set(entry.keys()), required_audit_keys)
            self.assertEqual(entry["auth_mode"], "path_secret")

    async def test_batch_read_chunking_git_sensitive_stripping_and_jsonrpc_edge_cases(self) -> None:
        # 1) batch_read truncation + char_offset continuation + bridge own-secret redaction
        st = self.bridge.get_status()
        big_lines = [f"row_{i:04d}: " + ("x" * 60) for i in range(60)]
        big_lines[0] += f" leaked={st['oauth_password']}"
        (self.workspace / "big.txt").write_text("\n".join(big_lines) + "\n", encoding="utf-8")

        r1 = await self._rpc_secret(
            "tools/call",
            params={
                "name": "batch_read",
                "arguments": {
                    "requests": [{"path": "big.txt"}],
                    "max_total_bytes": 1024,
                },
            },
        )
        t1 = (await r1.json())["result"]["content"][0]["text"]
        self.assertIn("[REDACTED_OAUTH_PASSWORD]", t1)
        self.assertNotIn(st["oauth_password"], t1)
        m_off = re.search(r"char_offset=(\d+)", t1)
        self.assertIsNotNone(m_off)
        next_off = int(m_off.group(1))
        self.assertGreater(next_off, 100)

        r2 = await self._rpc_secret(
            "tools/call",
            params={
                "name": "batch_read",
                "arguments": {
                    "requests": [{"path": "big.txt", "char_offset": next_off}],
                    "max_total_bytes": 1024,
                },
            },
        )
        t2 = (await r2.json())["result"]["content"][0]["text"]
        self.assertIn("row_", t2)
        self.assertNotIn("row_0000", t2)

        # 2) git_diff MUST strip staged sensitive files (.env)
        subprocess.run(
            ["git", "add", "-f", ".env"],
            cwd=str(self.workspace),
            capture_output=True,
            creationflags=_NO_WINDOW,
            check=True,
        )
        r_staged = await self._rpc_secret(
            "tools/call",
            params={"name": "git_diff", "arguments": {"mode": "staged"}},
        )
        staged_text = (await r_staged.json())["result"]["content"][0]["text"]
        self.assertIn("[OMITTED: sensitive file]", staged_text)
        self.assertNotIn("supersecret", staged_text)

        # 3) OAuth-authenticated tool call logs auth_mode == 'oauth'
        acc = await self._oauth_full_flow(client_name="Audit OAuth Client")
        r_oa = await self._rpc_oauth(
            acc["access_token"],
            "tools/call",
            params={"name": "workspace_snapshot", "arguments": {"include_git": False}},
        )
        self.assertEqual(r_oa.status, 200)
        self.assertFalse((await r_oa.json())["result"]["isError"])
        latest_log = self.bridge.get_audit_logs(limit=1)[0]
        self.assertEqual(latest_log["tool"], "workspace_snapshot")
        self.assertEqual(latest_log["auth_mode"], "oauth")

        # 4) JSON-RPC parse error (-32700), unknown method (-32601), unknown tool (-32601), batch request
        cur_sec = self.bridge.get_status()["mcp_secret_url"].rsplit("/", 1)[-1]
        r_bad_json = await self.client.post(f"/mcp/{cur_sec}", data=b"{not-json")
        self.assertEqual(r_bad_json.status, 400)
        self.assertEqual((await r_bad_json.json())["error"]["code"], -32700)

        r_unk_m = await self._rpc_secret("does/not/exist")
        self.assertEqual((await r_unk_m.json())["error"]["code"], -32601)

        r_unk_t = await self._rpc_secret("tools/call", params={"name": "shell_exec", "arguments": {"cmd": "whoami"}})
        self.assertEqual((await r_unk_t.json())["error"]["code"], -32601)

        r_batch = await self.client.post(
            f"/mcp/{cur_sec}",
            json=[
                {"jsonrpc": "2.0", "id": 10, "method": "ping"},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
            ],
        )
        self.assertEqual(r_batch.status, 200)
        batch_data = await r_batch.json()
        self.assertEqual(len(batch_data), 1)
        self.assertEqual(batch_data[0]["id"], 10)
        self.assertEqual(batch_data[0]["result"], {})

    async def test_stacked_safe_patch_and_explicit_patch_id_rollback(self) -> None:
        self.bridge.update_config({"permission_tier": "patch"})
        p1 = await self._rpc_secret(
            "tools/call",
            params={
                "name": "safe_patch",
                "arguments": {
                    "summary": "patch 1",
                    "edits": [{"path": "crlf.txt", "hunks": [{"old": "line_one", "new": "line_ONE"}]}],
                },
            },
        )
        pid1 = re.search(r"(patch_\d+_[0-9a-f]+)", (await p1.json())["result"]["content"][0]["text"]).group(1)

        p2 = await self._rpc_secret(
            "tools/call",
            params={
                "name": "safe_patch",
                "arguments": {
                    "summary": "patch 2",
                    "edits": [{"path": "crlf.txt", "hunks": [{"old": "line_two", "new": "line_TWO"}]}],
                },
            },
        )
        pid2 = re.search(r"(patch_\d+_[0-9a-f]+)", (await p2.json())["result"]["content"][0]["text"]).group(1)
        self.assertNotEqual(pid1, pid2)
        self.assertEqual(self.bridge.get_status()["patch_backups_count"], 2)

        # First rollback_last_patch("") rolls back pid2
        rb2 = self.bridge.rollback_last_patch("")
        self.assertTrue(rb2["ok"])
        self.assertEqual(rb2["patch_id"], pid2)
        self.assertEqual((self.workspace / "crlf.txt").read_bytes(), b"line_ONE\r\nline_two\r\nline_three\r\n")

        # Second rollback_last_patch("") rolls back pid1
        rb1 = self.bridge.rollback_last_patch("")
        self.assertTrue(rb1["ok"])
        self.assertEqual(rb1["patch_id"], pid1)
        self.assertEqual((self.workspace / "crlf.txt").read_bytes(), b"line_one\r\nline_two\r\nline_three\r\n")

        # Invalid patch_id fails cleanly
        rb_bad = self.bridge.rollback_last_patch("patch_nonexistent_0000")
        self.assertFalse(rb_bad["ok"])
        self.assertTrue(bool(rb_bad["error"]))

    async def test_oauth_authorize_browser_referrer_csp_and_forwarded_origin(self) -> None:
        redirect_uri = "https://gemini.google.com/oauth/callback"
        reg_resp = await self.client.post(
            "/register",
            json={
                "client_name": "Browser OAuth Test",
                "redirect_uris": [redirect_uri, "http://127.0.0.1:4321/cb"],
            },
        )
        self.assertEqual(reg_resp.status, 201)
        cid = (await reg_resp.json())["client_id"]
        _, challenge = _pkce_pair()

        # 1) GET /oauth/authorize MUST send Referrer-Policy: same-origin & CSP form-action including redirect origin
        r_get = await self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "browser_state",
            },
        )
        self.assertEqual(r_get.status, 200)
        self.assertEqual(r_get.headers.get("Referrer-Policy"), "same-origin")
        csp = r_get.headers.get("Content-Security-Policy", "")
        self.assertIn("form-action 'self' https://gemini.google.com", csp)

        # Also verify loopback redirect origin is placed into form-action
        r_get_lb = await self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "http://127.0.0.1:4321/cb",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        self.assertEqual(r_get_lb.status, 200)
        self.assertIn("form-action 'self' http://127.0.0.1:4321", r_get_lb.headers.get("Content-Security-Policy", ""))

        # 2) POST /oauth/authorize with wrong password re-renders HTML with same-origin Referrer-Policy & CSP form-action
        r_bad = await self.client.post(
            "/oauth/authorize",
            data={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "password": "wrong-pw",
                "action": "approve",
            },
            headers={
                "Origin": "https://tunnel.example.net",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "tunnel.example.net",
            },
            allow_redirects=False,
        )
        self.assertEqual(r_bad.status, 401)
        self.assertEqual(r_bad.headers.get("Referrer-Policy"), "same-origin")
        self.assertIn("form-action 'self' https://gemini.google.com", r_bad.headers.get("Content-Security-Policy", ""))

        # 3) POST /oauth/authorize behind reverse proxy / tunnel with matching X-Forwarded-* Origin succeeds -> 302
        r_ok = await self.client.post(
            "/oauth/authorize",
            data={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "proxy_ok",
                "password": self.bridge.get_status()["oauth_password"],
                "action": "approve",
            },
            headers={
                "Origin": "https://tunnel.example.net",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "tunnel.example.net",
            },
            allow_redirects=False,
        )
        self.assertEqual(r_ok.status, 302)
        loc = r_ok.headers.get("Location", "")
        self.assertTrue(loc.startswith(redirect_uri + "?"))
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(loc).query)
        self.assertEqual(q["state"][0], "proxy_ok")
        self.assertTrue(len(q["code"][0]) >= 20)

        # 4) Cross-site Origin on POST /oauth/authorize MUST still be rejected with 403
        r_evil = await self.client.post(
            "/oauth/authorize",
            data={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "password": self.bridge.get_status()["oauth_password"],
                "action": "approve",
            },
            headers={
                "Origin": "https://evil.example.com",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "tunnel.example.net",
            },
            allow_redirects=False,
        )
        self.assertEqual(r_evil.status, 403)

        # 5) /mcp still rejects reverse-proxy non-Gemini Origin (strict CORS unchanged)
        r_mcp_bad = await self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={
                "Origin": "https://tunnel.example.net",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "tunnel.example.net",
            },
        )
        self.assertEqual(r_mcp_bad.status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", r_mcp_bad.headers)

    async def test_full_agent_tools_extra_roots_and_command_execution(self) -> None:
        # 1) system_info works even in default handoff tier
        r_sys = await self._rpc_secret("tools/call", params={"name": "system_info", "arguments": {"include_gpu": False, "include_tools": False}})
        sys_res = (await r_sys.json())["result"]
        self.assertFalse(sys_res["isError"])
        self.assertIn("Workspace root:", sys_res["content"][0]["text"])

        # 2) Mount an external game/mod root via extra_roots + enable full_agent
        game_dir = self.tmp_root / "game_mods"
        game_dir.mkdir(parents=True, exist_ok=True)
        st = self.bridge.update_config({"permission_tier": "full_agent", "extra_roots": [str(game_dir)]})
        self.assertEqual(st["permission_tier"], "full_agent")
        self.assertEqual(len(st["extra_roots"]), 1)

        # 3) write_file inside mounted game_dir + backup + rollback
        mod_cfg = game_dir / "mod.json"
        r_w = await self._rpc_secret(
            "tools/call",
            params={"name": "write_file", "arguments": {"path": str(mod_cfg), "content": '{"name":"TestMod","ver":1}\n'}},
        )
        self.assertFalse((await r_w.json())["result"]["isError"])
        self.assertTrue(mod_cfg.is_file())

        # Overwrite and rollback_last restores version 1
        r_w2 = await self._rpc_secret(
            "tools/call",
            params={"name": "write_file", "arguments": {"path": str(mod_cfg), "content": '{"name":"TestMod","ver":2}\n'}},
        )
        self.assertFalse((await r_w2.json())["result"]["isError"])
        self.assertIn('"ver":2', mod_cfg.read_text(encoding="utf-8"))
        r_rb = await self._rpc_secret("tools/call", params={"name": "rollback_last", "arguments": {}})
        self.assertFalse((await r_rb.json())["result"]["isError"])
        self.assertIn('"ver":1', mod_cfg.read_text(encoding="utf-8"))

        # 4) file_ops: mkdir, copy, list_dir, delete (with backup)
        sub = game_dir / "assets"
        self.assertFalse((await (await self._rpc_secret("tools/call", params={"name": "file_ops", "arguments": {"op": "mkdir", "path": str(sub)}})).json())["result"]["isError"])
        copied = sub / "mod_copy.json"
        self.assertFalse((await (await self._rpc_secret("tools/call", params={"name": "file_ops", "arguments": {"op": "copy", "path": str(mod_cfg), "dest": str(copied)}})).json())["result"]["isError"])
        self.assertTrue(copied.is_file())
        r_ld = await self._rpc_secret("tools/call", params={"name": "file_ops", "arguments": {"op": "list_dir", "path": str(sub)}})
        self.assertIn("mod_copy.json", (await r_ld.json())["result"]["content"][0]["text"])
        r_del = await self._rpc_secret("tools/call", params={"name": "file_ops", "arguments": {"op": "delete", "path": str(copied)}})
        self.assertFalse((await r_del.json())["result"]["isError"])
        self.assertFalse(copied.exists())

        # 5) run_command foreground inside mounted game_dir
        r_cmd = await self._rpc_secret(
            "tools/call",
            params={"name": "run_command", "arguments": {"command": "echo MOD_BUILD_OK", "cwd": str(game_dir), "shell": "cmd"}},
        )
        cmd_res = (await r_cmd.json())["result"]
        self.assertFalse(cmd_res["isError"])
        self.assertIn("MOD_BUILD_OK", cmd_res["content"][0]["text"])

        # 6) Catastrophic command blocked even in full_agent
        r_bad_cmd = await self._rpc_secret(
            "tools/call",
            params={"name": "run_command", "arguments": {"command": "format C: /q", "cwd": str(game_dir)}},
        )
        self.assertTrue((await r_bad_cmd.json())["result"]["isError"])

        # 7) Background run_command + command_status
        r_bg = await self._rpc_secret(
            "tools/call",
            params={"name": "run_command", "arguments": {"command": "echo BG_DONE_123", "cwd": str(game_dir), "shell": "cmd", "background": True}},
        )
        bg_txt = (await r_bg.json())["result"]["content"][0]["text"]
        self.assertIn("job_", bg_txt)
        m_jid = re.search(r"(job_[0-9a-f]+)", bg_txt)
        self.assertIsNotNone(m_jid)
        jid = m_jid.group(1)
        # Poll briefly until done
        final_st_txt = ""
        for _ in range(20):
            await asyncio.sleep(0.15)
            r_st = await self._rpc_secret("tools/call", params={"name": "command_status", "arguments": {"job_id": jid}})
            final_st_txt = (await r_st.json())["result"]["content"][0]["text"]
            if "status: done" in final_st_txt:
                break
        self.assertIn("BG_DONE_123", final_st_txt)

    async def test_time_machine_checkpoints_auto_cmd_restore_and_gc(self) -> None:
        mod_dir = self.tmp_root / "skyrim_mod"
        (mod_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (mod_dir / "mod.json").write_text('{"damage": 10}\n', encoding="utf-8")
        (mod_dir / "scripts" / "main.lua").write_text("return 10\n", encoding="utf-8")

        self.bridge.update_config({
            "permission_tier": "full_agent",
            "extra_roots": [str(mod_dir)],
            "auto_checkpoint_before_cmd": True,
        })

        # 1) Create first checkpoint via bridge API & verify CAS deduplication on second identical snapshot
        cp1 = self.bridge.create_checkpoint(str(mod_dir), "initial clean mod")
        self.assertTrue(cp1["ok"])
        self.assertEqual(cp1["file_count"], 2)
        self.assertGreater(cp1["new_blob_bytes"], 0)
        cp1_id = cp1["checkpoint_id"]

        cp2 = self.bridge.create_checkpoint(str(mod_dir), "duplicate clean mod")
        self.assertTrue(cp2["ok"])
        self.assertEqual(cp2["new_blob_bytes"], 0)  # 100% deduplicated!

        # 2) Corrupt/delete files & add stray files/dirs (simulating broken AI edit)
        (mod_dir / "mod.json").write_text('{"damage": 999999, BROKEN}\n', encoding="utf-8")
        (mod_dir / "scripts" / "main.lua").unlink()
        (mod_dir / "broken_extra").mkdir(parents=True, exist_ok=True)
        (mod_dir / "broken_extra" / "junk.txt").write_text("junk data\n", encoding="utf-8")

        # 3) Restore via MCP tool restore_checkpoint -> restores originals, removes stray, creates pre_restore safety cp
        r_rest = await self._rpc_secret(
            "tools/call",
            params={"name": "restore_checkpoint", "arguments": {"checkpoint_id": cp1_id}},
        )
        rest_res = (await r_rest.json())["result"]
        self.assertFalse(rest_res["isError"])
        rest_txt = rest_res["content"][0]["text"]
        self.assertIn("pre-restore safety checkpoint: cp_", rest_txt)
        self.assertEqual((mod_dir / "mod.json").read_text(encoding="utf-8"), '{"damage": 10}\n')
        self.assertEqual((mod_dir / "scripts" / "main.lua").read_text(encoding="utf-8"), "return 10\n")
        self.assertFalse((mod_dir / "broken_extra" / "junk.txt").exists())
        self.assertFalse((mod_dir / "broken_extra").exists())

        # Verify pre_restore safety checkpoint actually exists and can undo the restore!
        cps_after = self.bridge.list_checkpoints(limit=20)
        safety_cps = [c for c in cps_after if c.get("trigger") == "pre_restore"]
        self.assertGreaterEqual(len(safety_cps), 1)

        # 4) Auto pre-command checkpoint shield on run_command
        r_cmd = await self._rpc_secret(
            "tools/call",
            params={"name": "run_command", "arguments": {"command": "echo AUTO_CP_TEST", "cwd": str(mod_dir), "shell": "cmd"}},
        )
        cmd_res = (await r_cmd.json())["result"]
        self.assertFalse(cmd_res["isError"])
        self.assertIn("auto_checkpoint: cp_", cmd_res["content"][0]["text"])
        auto_cps = [c for c in self.bridge.list_checkpoints(limit=20) if c.get("trigger") == "auto_cmd"]
        self.assertGreaterEqual(len(auto_cps), 1)

        # 5) Delete unique broken safety checkpoint -> GC removes its unreferenced blobs
        safety_id = safety_cps[0]["checkpoint_id"]
        del_res = self.bridge.delete_checkpoint(safety_id)
        self.assertTrue(del_res["ok"])
        self.assertGreaterEqual(del_res["gc_blobs_removed"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
