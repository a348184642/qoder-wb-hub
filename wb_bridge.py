#!/usr/bin/env python3
"""wb_bridge.py — Pure-stdlib bridge between qoder-proxy and the embedded wb2api engine.

Responsibilities:
1. Merge wb2api (/v1/models) into qoder-proxy's /v1/models output.
2. Route OpenAI /v1/chat/completions & /v1/responses requests for wb2api models
   (cn:, global:, trae:, minimax:, gemini:, etc.) to 127.0.0.1:7863 with full SSE streaming.
3. Translate Anthropic /v1/messages requests for wb2api models to OpenAI Chat Completions
   and stream/return Anthropic-compatible responses.
4. Provide native /hub/* JSON APIs so qoder-proxy's own dashboard.html natively manages
   WorkBuddy, MiniMax, Trae, Doubao, CodeArts, and Gemini login, accounts, and check-ins
   in one unified UI (no separate external panel needed).
"""

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import signal
import threading
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlparse

WB_ENABLED = os.environ.get("WB_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
WB_BASE_URL = os.environ.get("WB_INTERNAL_URL", "http://127.0.0.1:7863").rstrip("/")
WB_CONFIG_PATH = os.environ.get("WB_CONFIG_PATH", "/app/wb_data/config.json")
WB_GEMINI_PATH = os.environ.get("WB_GEMINI_PATH", "/app/wb_data/gemini_api_keys.json")
WB_TRAE_DATA_DIR = os.environ.get("WB_TRAE_DATA_DIR", "/app/wb_data/trae")
WB_PID_FILE = os.environ.get("WB_PID_FILE", "/tmp/wb2api.pid")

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

QODER_OWNED_PANEL_PATHS = frozenset({
    "/panel/status",
    "/panel/login",
    "/panel/logout",
    "/panel/password",
})

_MODELS_LOCK = threading.Lock()
_MODELS_CACHE = {"at": 0.0, "data": [], "ids": set()}
_MODELS_TTL = 30.0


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


def wb_json_request(method: str, path: str, body=None, timeout: float = 15.0):
    """Internal JSON helper to call embedded wb2api endpoints."""
    if not WB_ENABLED:
        return 503, {"error": "wb2api backend is disabled"}
    headers = {"Accept": "application/json"}
    wb_key = get_wb_api_key()
    if wb_key:
        headers["Authorization"] = f"Bearer {wb_key}"
    raw_body = None
    if body is not None:
        raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(raw_body))
    conn = None
    try:
        conn = _open_wb_conn(timeout=timeout)
        conn.request(method, path, body=raw_body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        try:
            data = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
        except Exception:
            data = {"raw": raw.decode("utf-8", errors="replace")}
        return resp.status, data
    except Exception as exc:
        return 502, {"error": f"wb2api unreachable: {exc}"}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def fetch_wb_models(force: bool = False):
    """Fetch and cache /v1/models from embedded wb2api."""
    if not WB_ENABLED:
        return []
    now = time.time()
    with _MODELS_LOCK:
        if not force and (now - _MODELS_CACHE["at"] < _MODELS_TTL):
            return list(_MODELS_CACHE["data"])

    status, payload = wb_json_request("GET", "/v1/models", timeout=4.0)
    if status != 200 or not isinstance(payload, dict):
        with _MODELS_LOCK:
            return list(_MODELS_CACHE["data"])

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
    if _MODELS_CACHE["at"] == 0.0:
        fetch_wb_models(force=True)
        with _MODELS_LOCK:
            return m in _MODELS_CACHE["ids"]
    return False


def _read_gemini_config() -> dict:
    try:
        with open(WB_GEMINI_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {"enabled": False, "groups": [{"id": "gemini", "name": "Gemini", "keys": [], "proxy_url": ""}]}


def _write_gemini_config(payload: dict) -> dict:
    enabled = bool(payload.get("enabled", True))
    raw_keys = payload.get("keys")
    if isinstance(raw_keys, str):
        keys = [k.strip() for k in raw_keys.replace(",", "\n").splitlines() if k.strip()]
    elif isinstance(raw_keys, list):
        keys = [str(k).strip() for k in raw_keys if str(k).strip()]
    else:
        keys = []
    proxy_url = str(payload.get("proxy_url") or "").strip()
    group = {"id": "gemini", "name": "Gemini", "keys": keys}
    if proxy_url:
        group["proxy_url"] = proxy_url
    cfg = {"enabled": enabled and bool(keys), "groups": [group]}
    os.makedirs(os.path.dirname(WB_GEMINI_PATH), exist_ok=True)
    tmp = WB_GEMINI_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, WB_GEMINI_PATH)
    return cfg


def invalidate_models_cache():
    with _MODELS_LOCK:
        _MODELS_CACHE["at"] = 0.0


def restart_wb_engine(timeout: float = 8.0) -> bool:
    """Trigger clean SIGTERM restart of embedded wb2api via hub_launcher supervisor."""
    invalidate_models_cache()
    pid = None
    try:
        with open(WB_PID_FILE, "r", encoding="utf-8") as pf:
            pid = int(pf.read().strip())
    except Exception:
        return False
    if not pid or pid <= 1:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except Exception:
        return False
    time.sleep(0.6)
    deadline = time.time() + timeout
    while time.time() < deadline:
        st, _ = wb_json_request("GET", "/healthz", timeout=1.5)
        if st == 200:
            invalidate_models_cache()
            return True
        time.sleep(0.35)
    return False


def _trae_accounts_file() -> str:
    return os.path.join(WB_TRAE_DATA_DIR, "data", "checkin_accounts.json")


def _import_trae_token(raw_input: str):
    """Complete Trae login on remote NAS by relaying callback URL or token to 127.0.0.1:17388."""
    text = (raw_input or "").strip()
    if not text:
        return 400, {"ok": False, "error": "请粘贴回调地址（http://127.0.0.1:17388/authorize?...）或 refreshToken / JWT"}

    # Ensure wb2api callback server is listening on 127.0.0.1:17388
    wb_json_request("POST", "/panel/api/trae/login/start", {}, timeout=6.0)

    if text.startswith("http://") or text.startswith("https://"):
        parsed = urlparse(text)
        query_str = parsed.query
        if not query_str:
            return 400, {"ok": False, "error": "URL 中没有查询参数（需包含 refreshToken 或 accessToken）"}
    elif "=" in text and ("refreshToken" in text or "accessToken" in text or "refresh_token" in text or "access_token" in text):
        query_str = text.lstrip("?")
    elif text.startswith("Cloud-IDE-JWT ") or text.count(".") == 2:
        query_str = urlencode({"accessToken": text})
    else:
        query_str = urlencode({"refreshToken": text})

    conn = None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", 17388, timeout=20.0)
        conn.request("GET", "/authorize?" + query_str)
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        return 502, {"ok": False, "error": f"本地回调服务 127.0.0.1:17388 连接失败: {exc}"}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    st, poll = wb_json_request("GET", "/panel/api/trae/login/poll", timeout=8.0)
    if st == 200 and isinstance(poll, dict) and poll.get("done"):
        if poll.get("ok"):
            invalidate_models_cache()
            return 200, {"ok": True, "message": poll.get("message") or "Trae 账号导入成功"}
        return 400, {"ok": False, "error": poll.get("message") or "Trae 凭证校验失败"}
    if "登录失败" in body:
        return 400, {"ok": False, "error": body.strip()}
    invalidate_models_cache()
    return 200, {"ok": True, "message": "已提交 Trae 回调，请点击刷新查看账号状态"}


def _remove_trae_account(user_id: str):
    uid = (user_id or "").strip()
    if not uid:
        return 400, {"ok": False, "error": "missing user_id"}
    fp = _trae_accounts_file()
    if not os.path.exists(fp):
        return 404, {"ok": False, "error": "Trae 账号文件不存在"}
    try:
        with open(fp, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        accts = data.get("accounts") if isinstance(data, dict) else None
        if not isinstance(accts, list):
            return 404, {"ok": False, "error": "账号列表为空"}
        new_accts = [a for a in accts if str(a.get("user_id") or "") != uid]
        if len(new_accts) == len(accts):
            return 404, {"ok": False, "error": f"未找到 Trae 账号 {uid}"}
        data["accounts"] = new_accts
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, fp)
        invalidate_models_cache()
        return 200, {"ok": True, "removed": uid}
    except Exception as exc:
        return 500, {"ok": False, "error": f"移除失败: {exc}"}



def run_multiplatform_checkin(timeout: float = 45.0) -> dict:
    """Trigger check-in across WorkBuddy, MiniMax, Trae, Doubao, and CodeArts in parallel."""
    if not WB_ENABLED:
        return {}
    targets = {
        "workbuddy": ("/panel/api/checkin_all", {}),
        "minimax": ("/panel/api/ide/minimax/checkin", {}),
        "trae": ("/panel/api/trae/checkin", {}),
        "doubao": ("/panel/api/ide/doubao/checkin", {}),
        "codearts": ("/panel/api/ide/codearts/checkin", {}),
    }
    report = {}
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {name: ex.submit(wb_json_request, "POST", ep, payload, timeout)
                for name, (ep, payload) in targets.items()}
        for name, fut in futs.items():
            st, data = fut.result()
            report[name] = {"status": st, "data": data}
    return report


def run_multiplatform_keepalive(force: bool = False, timeout: float = 35.0) -> dict:
    """Trigger token keep-alive / renewal across WorkBuddy, MiniMax, Trae, and CodeArts."""
    if not WB_ENABLED:
        return {}
    targets = {
        "workbuddy": ("/panel/api/keepalive_all", {}),
        "minimax": ("/panel/api/ide/minimax/renew", {"force": bool(force)}),
        "trae": ("/panel/api/trae/refresh", {"force": bool(force)}),
        "codearts": ("/panel/api/ide/codearts/keepalive", {}),
    }
    report = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {name: ex.submit(wb_json_request, "POST", ep, payload, timeout)
                for name, (ep, payload) in targets.items()}
        for name, fut in futs.items():
            st, data = fut.result()
            report[name] = {"status": st, "data": data}
    invalidate_models_cache()
    return report


def summarize_multiplatform_results(report: dict) -> str:
    """Format a compact one-line summary for scheduler logs."""
    if not isinstance(report, dict) or not report:
        return "无多平台任务"
    parts = []
    for name, item in report.items():
        st = item.get("status") if isinstance(item, dict) else None
        data = item.get("data") if isinstance(item, dict) else {}
        if not isinstance(data, dict):
            data = {}
        if st != 200:
            err = data.get("error") or data.get("message") or f"HTTP {st}"
            parts.append(f"{name}:失败({err})")
            continue
        msg = data.get("msg") or data.get("message")
        if msg:
            parts.append(f"{name}:{msg}")
        elif isinstance(data.get("results"), list):
            parts.append(f"{name}:处理{len(data['results'])}个")
        else:
            parts.append(f"{name}:OK")
    return " | ".join(parts)


def _send_json(handler, status: int, obj: dict):
    out = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(out)))
    handler.end_headers()
    handler.wfile.write(out)


def handle_hub_api(handler, method: str, full_path: str, raw_body: bytes = b""):
    """Unified /hub/* REST endpoints consumed natively by dashboard.html."""
    parsed = urlparse(full_path)
    path = parsed.path

    # 1. Unified summary across all wb2api-backed platforms
    if path == "/hub/platforms/summary" and method == "GET":
        if not WB_ENABLED:
            return _send_json(handler, 200, {"enabled": False, "platforms": {}})

        endpoints = {
            "workbuddy": "/panel/api/overview",
            "minimax": "/panel/api/ide/minimax/accounts",
            "trae": "/panel/api/trae/accounts",
            "doubao": "/panel/api/ide/doubao/accounts",
            "codearts": "/panel/api/ide/codearts/accounts",
        }
        results = {}
        with ThreadPoolExecutor(max_workers=5) as ex:
            futs = {name: ex.submit(wb_json_request, "GET", ep, None, 8.0)
                    for name, ep in endpoints.items()}
            for name, fut in futs.items():
                st, data = fut.result()
                results[name] = {"status": st, "data": data}
        results["gemini"] = {"status": 200, "data": _read_gemini_config()}
        wb_models = fetch_wb_models()
        return _send_json(handler, 200, {
            "enabled": True,
            "wb_models_count": len(wb_models),
            "platforms": results,
        })

    # 2. One-click check-in across all wb2api platforms
    if path == "/hub/platforms/checkin_all" and method == "POST":
        if not WB_ENABLED:
            return _send_json(handler, 503, {"ok": False, "error": "wb2api disabled"})
        report = run_multiplatform_checkin(timeout=45.0)
        return _send_json(handler, 200, {"ok": True, "results": report, "summary": summarize_multiplatform_results(report)})

    # 2b. One-click token keep-alive / renew across all wb2api platforms
    if path == "/hub/platforms/keepalive_all" and method == "POST":
        if not WB_ENABLED:
            return _send_json(handler, 503, {"ok": False, "error": "wb2api disabled"})
        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception:
            payload = {}
        report = run_multiplatform_keepalive(force=bool(payload.get("force", True)), timeout=35.0)
        return _send_json(handler, 200, {"ok": True, "results": report, "summary": summarize_multiplatform_results(report)})

    # 3. Gemini API Key management (auto hot-reload embedded wb2api)
    if path == "/hub/gemini/keys":
        if method == "GET":
            return _send_json(handler, 200, _read_gemini_config())
        if method == "POST":
            try:
                payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except Exception as exc:
                return _send_json(handler, 400, {"error": f"invalid json: {exc}"})
            cfg = _write_gemini_config(payload)
            reloaded = restart_wb_engine()
            models = fetch_wb_models(force=True) if reloaded else []
            gem_count = sum(1 for m in models if str(m.get("id", "")).lower().startswith("gemini:"))
            return _send_json(handler, 200, {
                "ok": True,
                "reloaded": reloaded,
                "gemini_models_count": gem_count,
                "config": cfg,
            })

    # 3b. Trae remote callback/token import & account removal
    if path == "/hub/trae/import" and method == "POST":
        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception as exc:
            return _send_json(handler, 400, {"ok": False, "error": f"invalid json: {exc}"})
        st, data = _import_trae_token(str(payload.get("input") or payload.get("url") or payload.get("token") or ""))
        return _send_json(handler, st, data)

    if path == "/hub/trae/remove" and method == "POST":
        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception as exc:
            return _send_json(handler, 400, {"ok": False, "error": f"invalid json: {exc}"})
        st, data = _remove_trae_account(str(payload.get("user_id") or payload.get("id") or ""))
        return _send_json(handler, st, data)

    # 4. Direct passthrough /hub/wb/<subpath> -> wb2api /panel/api/<subpath>
    if path.startswith("/hub/wb/"):
        sub = path[len("/hub/wb/"):]
        target = "/panel/api/" + sub
        if parsed.query:
            target += "?" + parsed.query
        if method != "GET" or "login/poll" in sub:
            invalidate_models_cache()
        return proxy_http(handler, method, target, body_bytes=(raw_body if method in ("POST", "PUT", "PATCH") else None))

    return _send_json(handler, 404, {"error": f"unknown hub route: {path}"})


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


def proxy_http(handler, method: str, target_path: str, body_bytes: bytes = None):
    """Stream-capable reverse proxy from qoder-proxy RequestHandler to embedded wb2api."""
    if not WB_ENABLED:
        return _send_json(handler, 503, {"error": {"message": "wb2api backend is disabled"}})

    fwd_headers = {}
    for k, v in handler.headers.items():
        lk = k.lower()
        if _hop_by_hop(lk) or lk in ("authorization", "x-api-key", "x-panel-token", "cookie", "accept-encoding"):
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
        return _send_json(handler, 502, {
            "error": {
                "message": f"wb2api backend unreachable: {exc}",
                "type": "upstream_error",
            }
        })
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
            return _send_json(handler, 200, anth_resp)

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
        return _send_json(handler, 502, {
            "type": "error",
            "error": {"type": "api_error", "message": f"wb2api anthropic bridge error: {exc}"},
        })
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
