#!/usr/bin/env python3
"""Integration tests for wb_bridge.py and hub_launcher.py."""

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

    def do_GET(self):
        if self.path == "/v1/models":
            body = json.dumps({
                "object": "list",
                "data": [
                    {"id": "cn:deepseek-v3", "object": "model"},
                    {"id": "minimax:MiniMax-M1", "object": "model"},
                ],
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/panel/":
            html = b"<html><body><div id='addTabQoder'>Qoder</div></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or "0")
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        if self.path == "/v1/chat/completions":
            if payload.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = [
                    {"choices": [{"delta": {"content": "你好"}, "finish_reason": None}]},
                    {"choices": [{"delta": {"content": "世界"}, "finish_reason": "stop"}], "usage": {"completion_tokens": 4}},
                ]
                for c in chunks:
                    self.wfile.write(f"data: {json.dumps(c, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return
            resp = {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": f"echo:{payload['model']}"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            }
            out = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        self.send_response(404)
        self.end_headers()


class MockGatewayHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if wb_bridge.is_wb_panel_path(self.path):
            return wb_bridge.proxy_http(self, "GET", self.path, inject_panel_banner=True)
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or "0")
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        if self.path == "/v1/messages":
            return wb_bridge.proxy_anthropic_to_wb(self, payload)
        return wb_bridge.proxy_http(self, "POST", self.path, json.dumps(payload).encode("utf-8"))


class TestWBBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wb_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockWBHandler)
        cls.wb_port = cls.wb_srv.server_address[1]
        threading.Thread(target=cls.wb_srv.serve_forever, daemon=True).start()

        wb_bridge.WB_ENABLED = True
        wb_bridge.WB_BASE_URL = f"http://127.0.0.1:{cls.wb_port}"
        wb_bridge._MODELS_CACHE["at"] = 0.0

        cls.gw_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockGatewayHandler)
        cls.gw_port = cls.gw_srv.server_address[1]
        threading.Thread(target=cls.gw_srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.wb_srv.shutdown()
        cls.gw_srv.shutdown()

    def test_panel_path_routing(self):
        self.assertFalse(wb_bridge.is_wb_panel_path("/panel/status"))
        self.assertFalse(wb_bridge.is_wb_panel_path("/panel/login"))
        self.assertFalse(wb_bridge.is_wb_panel_path("/panel/logout"))
        self.assertFalse(wb_bridge.is_wb_panel_path("/panel/password"))
        self.assertTrue(wb_bridge.is_wb_panel_path("/panel/"))
        self.assertTrue(wb_bridge.is_wb_panel_path("/panel/api/overview"))

    def test_model_merge_and_detection(self):
        qoder_models = [{"id": "Qwen3.8-Max", "object": "model"}]
        merged = wb_bridge.merge_models_list(qoder_models)
        ids = [m["id"] for m in merged]
        self.assertIn("Qwen3.8-Max", ids)
        self.assertIn("cn:deepseek-v3", ids)
        self.assertIn("minimax:MiniMax-M1", ids)
        self.assertTrue(wb_bridge.is_wb_model("cn:deepseek-v3"))
        self.assertTrue(wb_bridge.is_wb_model("gemini:gemini-2.5-pro"))
        self.assertFalse(wb_bridge.is_wb_model("Qwen3.8-Max"))

    def test_panel_banner_injection(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.gw_port}/panel/") as resp:
            html = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("qoder-hub-notice", html)

    def test_anthropic_non_streaming_bridge(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.gw_port}/v1/messages",
            data=json.dumps({
                "model": "cn:deepseek-v3",
                "max_tokens": 128,
                "messages": [{"role": "user", "content": "hi"}],
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["type"], "message")
            self.assertEqual(data["content"][0]["text"], "echo:cn:deepseek-v3")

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
            with open(hub_launcher.WB_CONFIG_PATH, "r", encoding="utf-8") as fh:
                cfg = json.load(fh)
            self.assertEqual(cfg["listen"], "127.0.0.1:7863")
            self.assertFalse(cfg["schedule"]["ide_checkin_enabled"])


if __name__ == "__main__":
    unittest.main()
