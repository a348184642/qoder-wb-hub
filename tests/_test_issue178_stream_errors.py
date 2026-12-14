"""#178: an upstream failure or empty stream is never reported as a successful empty turn.

ZCode and other AI SDK clients show a 200 stream that only carries an error
object as "Model returned no text, no tool calls, and no usage". Real HTTP
server, synthetic upstream, no network.
"""
import http.client
import json
import os
import sys
import threading
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _suite_head import *          # noqa: F401,F403

P, A = bootstrap()
declare_suite(__file__, ["qoder_proxy.py"])

QUEUE_INNER = {"code": "403", "message": json.dumps({
    "code": "10605", "message": json.dumps({
        "errorCode": 0, "isQueued": True, "modelKey": "qmodel_latest", "queueCount": 1,
        "queueType": "p4", "retryAfterSeconds": 30, "serviceAvailable": True,
        "subCode": "RESOURCE_LIMIT", "waitTime": 30}), "subCode": "RESOURCE_LIMIT"})}
QUOTA_INNER = {"code": "403", "message": json.dumps({
    "code": "112", "message": "quota exhausted, upgrade your plan"})}
CHAT, RESPONSES, ANTHROPIC = "/v1/chat/completions", "/v1/responses", "/v1/messages"


def frame(inner, status=200):
    return ("data: " + json.dumps({"statusCodeValue": status, "body": json.dumps(inner)}) + "\n\n").encode()


def chunk(delta, finish=None, model="auto"):
    return {"model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


class Handler(P.Handler):
    def log_message(self, *args):
        pass


class Resp:
    def __init__(self, mode):
        self.mode, self.closed, self.close_event = mode, False, threading.Event()

    def __iter__(self):
        if self.mode == "queue":
            yield frame(QUEUE_INNER, 403)
        elif self.mode == "quota":
            yield frame(QUOTA_INNER, 403)
        elif self.mode == "ok":
            yield frame(chunk({"role": "assistant", "content": "OK"}))
            yield frame(chunk({}, "stop"))
            yield b"data: {\"statusCodeValue\": 200, \"body\": \"[DONE]\"}\n\n"

    def close(self):
        self.closed = True
        self.close_event.set()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


state = {"mode": "ok", "calls": 0, "response": None}


def open_fake(*args, **kwargs):
    state["calls"] += 1
    state["response"] = Resp(state["mode"])
    return state["response"], P.POOL.accounts[0], ""


def post(server, endpoint, stream):
    tool = {"type": "function", "function": {"name": "get_time", "parameters": {"type": "object"}}}
    payload = {"model": "Qwen3.8-Flash", "stream": stream, "messages": [{"role": "user", "content": "fixture"}], "tools": [tool]}
    if endpoint == RESPONSES:
        payload.pop("messages")
        payload.update(input="fixture", tools=[{"type": "function", "name": "get_time", "parameters": {"type": "object"}}])
    elif endpoint == ANTHROPIC:
        payload.update(max_tokens=64, tools=[{"name": "get_time", "input_schema": {"type": "object"}}])
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=15)
    try:
        conn.request("POST", endpoint, json.dumps(payload),
                     {"Authorization": "Bearer fixture-key", "Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode("utf-8", "replace")
    finally:
        conn.close()


def events(body):
    """Parse every SSE data line of any of the three protocols."""
    out = []
    for line in body.splitlines():
        if line.startswith("data: "):
            text = line[6:]
            if text != "[DONE]":
                out.append(json.loads(text))
    return out


def json_error(status, headers, body):
    try:
        return (status != 200 and "application/json" in headers.get("Content-Type", "")
                and isinstance(json.loads(body).get("error"), dict) and "data:" not in body)
    except ValueError:
        return False


def failed_event(items):
    """A protocol-native terminal failure in any protocol."""
    for item in items:
        if item.get("type") == "response.failed" and (item.get("response") or {}).get("error"):
            return True
        if item.get("type") == "error" and item.get("error"):
            return True
        if isinstance(item.get("error"), dict) and item["error"].get("message"):
            return True
    return False


with tempfile.TemporaryDirectory(prefix="q178-") as tmp:
    pool = A.AccountPool(tmp, log=lambda *a, **k: None)
    pool.accounts = [A.Account({"uid": "fixture", "realm": "cn", "accessToken": "FAKE"})]
    with mock.patch.object(P, "POOL", pool), mock.patch.object(P, "ACCOUNTS_DIR", tmp), \
         mock.patch.object(P, "API_KEY", "fixture-key"), mock.patch.object(P, "configured_keys", return_value=[]), \
         mock.patch.object(P, "open_upstream", side_effect=open_fake), \
         mock.patch.object(P.time, "sleep", lambda seconds: None), \
         mock.patch.object(P, "record_usage") as usage, mock.patch.object(P, "record_error") as errors:
        server = P.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            for endpoint in (CHAT, RESPONSES, ANTHROPIC):
                for mode in ("quota", "empty"):
                    for stream in (True, False):
                        state.update(mode=mode, calls=0)
                        usage.reset_mock()
                        errors.reset_mock()
                        status, headers, body = post(server, endpoint, stream)
                        label = "%s %s stream=%s" % (endpoint, mode, stream)
                        if endpoint == CHAT or not stream:
                            check(label + ": HTTP error with the real cause, not a 200 body",
                                  json_error(status, headers, body), (status, body[:160]))
                            message = json.loads(body)["error"]["message"]
                        else:
                            check(label + ": protocol-native terminal failure, never a success terminal",
                                  status == 200 and "text/event-stream" in headers.get("Content-Type", "")
                                  and failed_event(events(body))
                                  and "response.completed" not in body and "message_stop" not in body,
                                  (status, body[-300:]))
                            message = json.dumps(events(body), ensure_ascii=False)
                        check(label + ": the cause is readable",
                              ("quota" in message.lower() or "额度" in message) if mode == "quota"
                              else ("空流" in message or "空响应" in message or "no content" in message.lower()
                                    or "empty" in message.lower()), message[:200])
                        check(label + ": recorded as an error, never as usage", errors.called and not usage.called)
                        check(label + ": upstream response closed", state["response"].close_event.wait(3))

            state.update(mode="ok", calls=0)
            usage.reset_mock()
            errors.reset_mock()
            status, headers, body = post(server, CHAT, True)
            items = events(body)
            check("normal chat streaming still commits and streams",
                  status == 200 and "text/event-stream" in headers.get("Content-Type", "")
                  and any(i["choices"][0]["delta"].get("content") == "OK" for i in items)
                  and body.rstrip().endswith("data: [DONE]") and state["calls"] == 1, (status, body[:200]))
            check("normal streaming is usage, not an error", usage.called and not errors.called)
            for endpoint in (RESPONSES, ANTHROPIC):
                status, headers, body = post(server, endpoint, True)
                check("normal %s streaming still completes" % endpoint,
                      status == 200 and ("response.completed" in body or "message_stop" in body), body[-160:])

            with mock.patch.object(P, "QUEUE_MODE", "fast"):
                state.update(mode="queue", calls=0)
                usage.reset_mock()
                errors.reset_mock()
                status, headers, body = post(server, CHAT, True)
                parsed = json.loads(body)
                check("fast mode: in-stream queue envelope -> immediate 503 + Retry-After (same as HTTP-level queue)",
                      status == 503 and headers.get("Retry-After") == "30"
                      and parsed["error"]["type"] == "upstream_queued" and "10605" in parsed["error"]["message"]
                      and state["calls"] == 1, (status, headers.get("Retry-After"), body[:200]))
                check("fast mode failure is recorded once as an error", errors.call_count == 1 and not usage.called)

            state.update(mode="queue", calls=0)
            usage.reset_mock()
            errors.reset_mock()
            status, headers, body = post(server, CHAT, True)
            items = events(body)
            # issue #181: a queue before any output is answered with an HTTP status in
            # every mode. Holding a 200 stream open and writing the reason into it made
            # ZCode report "model returned no text" after ~190 s.
            check("visible mode: in-stream queue before output -> 503 + Retry-After",
                  status == 503 and headers.get("Retry-After") == "30"
                  and json.loads(body)["error"]["type"] == "upstream_queued"
                  and "data:" not in body and state["calls"] == 1,
                  (status, state["calls"], body[:200]))
            check("visible mode: no queue progress frame inside a stream",
                  "qoder_queue" not in body)

            state.update(mode="queue", calls=0)
            errors.reset_mock()
            limited = P.RateLimited(None, json.dumps(QUEUE_INNER), wait=60)
            with mock.patch.object(P, "aggregate_with_envelope_retry", side_effect=limited):
                for endpoint in (CHAT, RESPONSES, ANTHROPIC):
                    status, headers, body = post(server, endpoint, False)
                    parsed = json.loads(body)
                    check("non-stream %s: exhausted queue -> 429 + Retry-After + readable reason" % endpoint,
                          status == 429 and headers.get("Retry-After") == "60"
                          and parsed["error"]["type"] in ("upstream_queued", "rate_limit_error")
                          and "10605" in parsed["error"]["message"], (status, headers.get("Retry-After"), body[:200]))
        finally:
            server.shutdown()
            server.server_close()
            worker.join(3)

finish()
