#!/usr/bin/env python3
"""wb_bridge.py — Pure-stdlib bridge between qoder-proxy and the embedded wb2api engine.

Responsibilities:
1. Merge wb2api (/v1/models) into qoder-proxy's /v1/models output.
2. Route OpenAI /v1/chat/completions & /v1/responses requests for wb2api models
   (cn:, global:, trae:, minimax:, gemini:, etc.) to 127.0.0.1:7863 with full SSE streaming.
3. Translate Anthropic /v1/messages requests for wb2api models to OpenAI Chat Completions
   and stream/return Anthropic-compatible responses.
4. Reverse-proxy wb2api's management panel (/panel/*) behind qoder-proxy's panel password
   authentication, injecting a helpful Qoder redirect banner for Docker/NAS users.
"""

import http.client
import json
import os
import threading
import time
import uuid
from urllib.parse import urlparse

WB_ENABLED = os.environ.get("WB_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
WB_BASE_URL = os.environ.get("WB_INTERNAL_URL", "http://127.0.0.1:7863").rstrip("/")
WB_CONFIG_PATH = os.environ.get("WB_CONFIG_PATH", "/app/wb_data/config.json")

# Known wb2api model prefixes; dynamic /v1/models cache supplements these.
WB_MODEL_PREFIXES = (
    "cn:",
    "global:",
    "trae:",
    "minimax:",
    "gemini:",
    "doubao:",
    "codearts:",
)

# Routes under /panel/* owned by qoder_proxy.py itself (must NOT be proxied to wb2api).
QODER_OWNED_PANEL_PATHS = frozenset({
    "/panel/status",
    "/panel/login",
    "/panel/logout",
    "/panel/password",
})

_MODELS_LOCK = threading.Lock()
_MODELS_CACHE = {"at": 0.0, "data": [], "ids": set()}
_MODELS_TTL = 30.0

_QODER_BANNER_INJECT = b"""
<script>
(function(){
  function injectQoderHubNotice(){
    var targets = [document.getElementById('addTabQoder'), document.getElementById('qoderState')];
    targets.forEach(function(el){
      if (!el || el.querySelector('.qoder-hub-notice')) return;
      var box = document.createElement('div');
      box.className = 'qoder-hub-notice';
      box.style.cssText = 'margin:8px 0 12px;padding:10px 14px;border-radius:8px;border:1px solid #3b82f6;background:rgba(59,130,246,0.12);font-size:13px;line-height:1.6;';
      box.innerHTML = '<b>Qoder \u5df2\u7531\u4e3b\u67a2\u7ebd\u539f\u751f\u63a5\u7ba1\uff1a</b>Docker/NAS \u73af\u5883\u65e0\u9700\u5728\u6b64\u767b\u5f55 Qoder \u684c\u9762\u7aef\uff0c\u8bf7\u76f4\u63a5\u524d\u5f80 <a href="/" target="_top" style="color:#60a5fa;text-decoration:underline;font-weight:600;">Qoder \u4e3b\u770b\u677f\uff08OAuth \u514d\u5ba2\u6237\u7aef\u767b\u5f55 + COSY API + \u6bcf\u65e5\u7b7e\u5230\uff09</a> \u7ba1\u7406\u3002';
      el.prepend(box);
    });
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', injectQoderHubNotice);
  } else {
    injectQoderHubNotice();
  }
  new MutationObserver(injectQoderHubNotice).observe(document.documentElement, {childList: true, subtree: true});
})();
</script>
</body>
"""


def get_wb_api_key() -> str:
    env_key = os.environ.get("WB_INTERNAL_KEY", "").strip()
    if env_key:
        return env_key
    try:
        with open(WB_CONFIG_PATH, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
            return str(cfg.get("api_key") or "").strip()
    except Exception:
        return ""


def is_wb_panel_path(path: str) -> bool:
    if not WB_ENABLED:
        return False
    if path in QODER_OWNED_PANEL_PATHS:
        return False
    return path == "/panel" or path.startswith("/panel/")


def _open_wb_conn(timeout: float = 120.0):
    parsed = urlparse(WB_BASE_URL)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if parsed.scheme == "https":
        return http.client.HTTPSConnection(host, port, timeout=timeout)
    return http.client.HTTPConnection(host, port, timeout=timeout)


def fetch_wb_models(force: bool = False):
    """Fetch and cache /v1/models from embedded wb2api."""
    if not WB_ENABLED:
        return []
    now = time.time()
    with _MODELS_LOCK:
        if not force and (now - _MODELS_CACHE["at"] < _MODELS_TTL):
            return list(_MODELS_CACHE["data"])

    headers = {"Accept": "application/json"}
    wb_key = get_wb_api_key()
    if wb_key:
        headers["Authorization"] = f"Bearer {wb_key}"

    conn = None
    try:
        conn = _open_wb_conn(timeout=4.0)
        conn.request("GET", "/v1/models", headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            return []
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        items = payload.get("data") or []
        clean = []
        ids = set()
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            mid = str(item["id"])
            entry = dict(item)
            entry.setdefault("object", "model")
            entry.setdefault("owned_by", "wb2api")
            entry["hub_backend"] = "wb2api"
            clean.append(entry)
            ids.add(mid)
        with _MODELS_LOCK:
            _MODELS_CACHE["at"] = time.time()
            _MODELS_CACHE["data"] = clean
            _MODELS_CACHE["ids"] = ids
        return list(clean)
    except Exception:
        with _MODELS_LOCK:
            return list(_MODELS_CACHE["data"])
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def merge_models_list(qoder_models: list) -> list:
    """Merge Qoder models with wb2api models without duplicating IDs."""
    wb_models = fetch_wb_models()
    if not wb_models:
        return qoder_models
    seen = {str(m.get("id")) for m in qoder_models if isinstance(m, dict) and m.get("id")}
    merged = list(qoder_models)
    for item in wb_models:
        mid = str(item.get("id") or "")
        if mid and mid not in seen:
            merged.append(item)
            seen.add(mid)
    return merged


def is_wb_model(model_id: str) -> bool:
    if not WB_ENABLED or not model_id:
        return False
    m = str(model_id).strip()
    lower = m.lower()
    if any(lower.startswith(prefix) for prefix in WB_MODEL_PREFIXES):
        return True
    with _MODELS_LOCK:
        if m in _MODELS_CACHE["ids"]:
            return True
    # Cold-cache fallback: refresh once if cache is empty
    if _MODELS_CACHE["at"] == 0.0:
        fetch_wb_models(force=True)
        with _MODELS_LOCK:
            return m in _MODELS_CACHE["ids"]
    return False


def _hop_by_hop(name: str) -> bool:
    return name.lower() in {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }


def proxy_http(handler, method: str, target_path: str, body_bytes: bytes = None,
               inject_panel_banner: bool = False):
    """Stream-capable reverse proxy from qoder-proxy RequestHandler to embedded wb2api."""
    if not WB_ENABLED:
        handler.send_response(503)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        msg = json.dumps({"error": {"message": "wb2api backend is disabled"}}).encode("utf-8")
        handler.send_header("Content-Length", str(len(msg)))
        handler.end_headers()
        handler.wfile.write(msg)
        return

    fwd_headers = {}
    for k, v in handler.headers.items():
        lk = k.lower()
        if _hop_by_hop(lk) or lk in ("authorization", "x-api-key", "accept-encoding"):
            continue
        fwd_headers[k] = v
    fwd_headers["Accept-Encoding"] = "identity"
    wb_key = get_wb_api_key()
    if wb_key:
        fwd_headers["Authorization"] = f"Bearer {wb_key}"
    if body_bytes is not None:
        fwd_headers["Content-Length"] = str(len(body_bytes))

    conn = None
    try:
        conn = _open_wb_conn(timeout=300.0)
        conn.request(method, target_path, body=body_bytes, headers=fwd_headers)
        resp = conn.getresponse()
        ctype = resp.getheader("Content-Type", "")
        is_sse = "text/event-stream" in ctype.lower()

        if is_sse:
            handler.send_response(resp.status)
            for k, v in resp.getheaders():
                if _hop_by_hop(k):
                    continue
                handler.send_header(k, v)
            handler.send_header("Cache-Control", "no-cache")
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.close_connection = True
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                handler.wfile.write(chunk)
                handler.wfile.flush()
            return

        data = resp.read()
        if inject_panel_banner and resp.status == 200 and "text/html" in ctype.lower():
            if b"</body>" in data:
                data = data.replace(b"</body>", _QODER_BANNER_INJECT, 1)

        handler.send_response(resp.status)
        for k, v in resp.getheaders():
            if _hop_by_hop(k):
                continue
            handler.send_header(k, v)
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        if method != "HEAD":
            handler.wfile.write(data)
    except Exception as exc:
        err = json.dumps({
            "error": {
                "message": f"wb2api backend unreachable: {exc}",
                "type": "upstream_error",
            }
        }).encode("utf-8")
        handler.send_response(502)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(err)))
        handler.end_headers()
        handler.wfile.write(err)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _anthropic_to_openai_request(payload: dict) -> dict:
    """Convert an Anthropic /v1/messages payload into OpenAI /v1/chat/completions."""
    oai_messages = []
    system = payload.get("system")
    if isinstance(system, str) and system:
        oai_messages.append({"role": "system", "content": system})
    elif isinstance(system, list):
        sys_parts = [b.get("text", "") for b in system if isinstance(b, dict) and b.get("type") == "text"]
        if sys_parts:
            oai_messages.append({"role": "system", "content": "\n".join(sys_parts)})

    for msg in payload.get("messages") or []:
        role = msg.get("role", "user")
        content = msg.get("content")
        if isinstance(content, str):
            oai_messages.append({"role": role, "content": content})
            continue
        if not isinstance(content, list):
            continue

        text_parts = []
        tool_calls = []
        tool_results = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                text_parts.append(block.get("text", ""))
            elif btype == "tool_use":
                tool_calls.append({
                    "id": block.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                    "type": "function",
                    "function": {
                        "name": block.get("name", ""),
                        "arguments": json.dumps(block.get("input", {}), ensure_ascii=False),
                    },
                })
            elif btype == "tool_result":
                rc = block.get("content", "")
                if isinstance(rc, list):
                    rc = "\n".join(
                        item.get("text", "") for item in rc if isinstance(item, dict) and item.get("type") == "text"
                    )
                tool_results.append({
                    "role": "tool",
                    "tool_call_id": block.get("tool_use_id", ""),
                    "content": str(rc),
                })

        if role == "assistant":
            entry = {"role": "assistant", "content": "\n".join(text_parts) if text_parts else None}
            if tool_calls:
                entry["tool_calls"] = tool_calls
            oai_messages.append(entry)
        else:
            if text_parts:
                oai_messages.append({"role": role, "content": "\n".join(text_parts)})
            oai_messages.extend(tool_results)

    oai_req = {
        "model": payload.get("model", ""),
        "messages": oai_messages,
        "stream": bool(payload.get("stream", False)),
    }
    if payload.get("max_tokens") is not None:
        oai_req["max_tokens"] = payload["max_tokens"]
    if payload.get("temperature") is not None:
        oai_req["temperature"] = payload["temperature"]
    if payload.get("top_p") is not None:
        oai_req["top_p"] = payload["top_p"]
    if payload.get("stop_sequences"):
        oai_req["stop"] = payload["stop_sequences"]
    if payload.get("tools"):
        oai_tools = []
        for tool in payload["tools"]:
            if not isinstance(tool, dict) or not tool.get("name"):
                continue
            oai_tools.append({
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("input_schema", {"type": "object", "properties": {}}),
                },
            })
        if oai_tools:
            oai_req["tools"] = oai_tools
    return oai_req


def _map_finish_reason(reason: str) -> str:
    return {
        "stop": "end_turn",
        "length": "max_tokens",
        "tool_calls": "tool_use",
        "content_filter": "end_turn",
    }.get(reason or "stop", "end_turn")


def _write_sse_event(wfile, event_name: str, data_obj: dict):
    chunk = f"event: {event_name}\ndata: {json.dumps(data_obj, ensure_ascii=False)}\n\n".encode("utf-8")
    wfile.write(chunk)
    wfile.flush()


def proxy_anthropic_to_wb(handler, payload: dict):
    """Bridge Anthropic /v1/messages for wb2api models via OpenAI /v1/chat/completions."""
    oai_req = _anthropic_to_openai_request(payload)
    want_stream = bool(oai_req["stream"])
    model = str(oai_req["model"])
    req_bytes = json.dumps(oai_req, ensure_ascii=False).encode("utf-8")

    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if want_stream else "application/json",
        "Content-Length": str(len(req_bytes)),
    }
    wb_key = get_wb_api_key()
    if wb_key:
        headers["Authorization"] = f"Bearer {wb_key}"

    conn = None
    try:
        conn = _open_wb_conn(timeout=300.0)
        conn.request("POST", "/v1/chat/completions", body=req_bytes, headers=headers)
        resp = conn.getresponse()

        if resp.status != 200:
            raw = resp.read()
            handler.send_response(resp.status)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Content-Length", str(len(raw)))
            handler.end_headers()
            handler.wfile.write(raw)
            return

        msg_id = f"msg_{uuid.uuid4().hex[:20]}"
        if not want_stream:
            oai_resp = json.loads(resp.read().decode("utf-8", errors="replace"))
            choice = (oai_resp.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            blocks = []
            if message.get("content"):
                blocks.append({"type": "text", "text": message["content"]})
            for tc in message.get("tool_calls") or []:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                blocks.append({
                    "type": "tool_use",
                    "id": tc.get("id") or f"toolu_{uuid.uuid4().hex[:12]}",
                    "name": fn.get("name", ""),
                    "input": args,
                })
            usage = oai_resp.get("usage") or {}
            anth_resp = {
                "id": msg_id,
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": blocks or [{"type": "text", "text": ""}],
                "stop_reason": _map_finish_reason(choice.get("finish_reason")),
                "stop_sequence": None,
                "usage": {
                    "input_tokens": int(usage.get("prompt_tokens") or 0),
                    "output_tokens": int(usage.get("completion_tokens") or 0),
                },
            }
            out = json.dumps(anth_resp, ensure_ascii=False).encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Content-Length", str(len(out)))
            handler.end_headers()
            handler.wfile.write(out)
            return

        # Streaming SSE conversion: OpenAI chunks -> Anthropic SSE events
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True

        _write_sse_event(handler.wfile, "message_start", {
            "type": "message_start",
            "message": {
                "id": msg_id,
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        })

        text_started = False
        stop_reason = "end_turn"
        output_tokens = 0
        buf = b""
        while True:
            chunk = resp.read(2048)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line_bytes, buf = buf.split(b"\n", 1)
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    evt = json.loads(data_str)
                except Exception:
                    continue
                usage = evt.get("usage")
                if isinstance(usage, dict) and usage.get("completion_tokens"):
                    output_tokens = int(usage["completion_tokens"])
                choice = (evt.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                if choice.get("finish_reason"):
                    stop_reason = _map_finish_reason(choice["finish_reason"])
                text_piece = delta.get("content")
                if text_piece:
                    if not text_started:
                        _write_sse_event(handler.wfile, "content_block_start", {
                            "type": "content_block_start",
                            "index": 0,
                            "content_block": {"type": "text", "text": ""},
                        })
                        text_started = True
                    _write_sse_event(handler.wfile, "content_block_delta", {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": text_piece},
                    })

        if text_started:
            _write_sse_event(handler.wfile, "content_block_stop", {
                "type": "content_block_stop",
                "index": 0,
            })
        _write_sse_event(handler.wfile, "message_delta", {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": output_tokens},
        })
        _write_sse_event(handler.wfile, "message_stop", {"type": "message_stop"})
    except Exception as exc:
        err = json.dumps({
            "type": "error",
            "error": {"type": "api_error", "message": f"wb2api anthropic bridge error: {exc}"},
        }).encode("utf-8")
        handler.send_response(502)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(err)))
        handler.end_headers()
        handler.wfile.write(err)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
