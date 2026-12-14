#!/usr/bin/env python3
"""Integration tests for wb_bridge.py (/hub/* native UI APIs, model merge, Anthropic bridge) and hub_launcher.py."""

import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import wb_bridge  # noqa: E402
import hub_launcher  # noqa: E402


class MockWBHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            return self._send(200, {
                "object": "list",
                "data": [
                    {"id": "cn:deepseek-v3", "object": "model"},
                    {"id": "minimax:MiniMax-M1", "object": "model"},
                ],
            })
        if self.path == "/panel/api/overview":
            return self._send(200, {"accounts": [{"uid": "wb1", "realm": "cn", "balance": 100}]})
        if self.path in (
            "/panel/api/ide/minimax/accounts",
            "/panel/api/trae/accounts",
            "/panel/api/ide/doubao/accounts",
            "/panel/api/ide/codearts/accounts",
        ):
            return self._send(200, {"accounts": []})
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or "0")
        payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        if self.path in (
            "/panel/api/checkin_all",
            "/panel/api/ide/minimax/checkin",
            "/panel/api/trae/checkin",
            "/panel/api/ide/doubao/checkin",
            "/panel/api/ide/codearts/checkin",
        ):
            return self._send(200, {"ok": True})
        if self.path == "/panel/api/login/start":
            return self._send(200, {"state": "st123", "authUrl": "https://example.com/oauth"})
        if self.path == "/v1/chat/completions":
            if payload.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for c in (
                    {"choices": [{"delta": {"content": "你好"}, "finish_reason": None}]},
                    {"choices": [{"delta": {"content": "世界"}, "finish_reason": "stop"}], "usage": {"completion_tokens": 4}},
                ):
                    self.wfile.write(f"data: {json.dumps(c, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return
            return self._send(200, {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": f"echo:{payload['model']}"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            })
        self.send_response(404)
        self.end_headers()


class MockGatewayHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/hub/"):
            return wb_bridge.handle_hub_api(self, "GET", self.path)
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length else b""
        if self.path.startswith("/hub/"):
            return wb_bridge.handle_hub_api(self, "POST", self.path, raw_body=raw)
        payload = json.loads(raw.decode("utf-8")) if raw else {}
        if self.path == "/v1/messages":
            return wb_bridge.proxy_anthropic_to_wb(self, payload)
        return wb_bridge.proxy_http(self, "POST", self.path, raw)


class TestWBBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.wb_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockWBHandler)
        cls.wb_port = cls.wb_srv.server_address[1]
        threading.Thread(target=cls.wb_srv.serve_forever, daemon=True).start()

        wb_bridge.WB_ENABLED = True
        wb_bridge.WB_BASE_URL = f"http://127.0.0.1:{cls.wb_port}"
        wb_bridge.WB_GEMINI_PATH = os.path.join(cls.tmp.name, "gemini_api_keys.json")
        wb_bridge._MODELS_CACHE["at"] = 0.0

        cls.gw_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockGatewayHandler)
        cls.gw_port = cls.gw_srv.server_address[1]
        threading.Thread(target=cls.gw_srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.wb_srv.shutdown()
        cls.gw_srv.shutdown()
        cls.tmp.cleanup()

    def test_hub_platforms_summary(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.gw_port}/hub/platforms/summary") as resp:
            data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["enabled"])
            self.assertEqual(data["wb_models_count"], 2)
            self.assertEqual(data["platforms"]["workbuddy"]["data"]["accounts"][0]["uid"], "wb1")

    def test_hub_checkin_all(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.gw_port}/hub/platforms/checkin_all",
            data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["ok"])
            for k in ("workbuddy", "minimax", "trae", "doubao", "codearts"):
                self.assertEqual(data["results"][k]["status"], 200)

    def test_hub_wb_login_passthrough(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.gw_port}/hub/wb/login/start",
            data=json.dumps({"realm": "cn"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["state"], "st123")

    def test_hub_gemini_keys_save(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.gw_port}/hub/gemini/keys",
            data=json.dumps({"enabled": True, "keys": "AIza-1\nAIza-2"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["ok"])
            self.assertEqual(data["config"]["groups"][0]["keys"], ["AIza-1", "AIza-2"])

    def test_model_merge_and_detection(self):
        qoder_models = [{"id": "Qwen3.8-Max", "object": "model"}]
        merged = wb_bridge.merge_models_list(qoder_models)
        ids = [m["id"] for m in merged]
        self.assertIn("Qwen3.8-Max", ids)
        self.assertIn("cn:deepseek-v3", ids)
        self.assertTrue(wb_bridge.is_wb_model("cn:deepseek-v3"))
        self.assertFalse(wb_bridge.is_wb_model("Qwen3.8-Max"))

    def test_anthropic_streaming_bridge(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.gw_port}/v1/messages",
            data=json.dumps({
                "model": "cn:deepseek-v3",
                "max_tokens": 128,
                "stream": True,
                "messages": [{"role": "user", "content": "hi"}],
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as resp:
            raw = resp.read().decode("utf-8")
            self.assertIn("event: message_start", raw)
            self.assertIn("你好", raw)
            self.assertIn("世界", raw)
            self.assertIn("event: message_stop", raw)

    def test_launcher_config_init(self):
        with tempfile.TemporaryDirectory() as tmp:
            hub_launcher.WB_CONFIG_PATH = os.path.join(tmp, "config.json")
            hub_launcher.WB_AUTH_DIR = os.path.join(tmp, "auths")
            hub_launcher.WB_STATE_FILE = os.path.join(tmp, "state.json")
            key = hub_launcher.ensure_wb_config()
            self.assertTrue(key.startswith("wb-int-"))


if __name__ == "__main__":
    unittest.main()
