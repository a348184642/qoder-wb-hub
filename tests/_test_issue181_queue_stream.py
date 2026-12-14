"""#181: a queue before any output is an HTTP status, and an empty turn fails.

The reporter saw ZCode report "Model returned no text, no tool calls, and no
usage" on v1.10.6 after ~190 s. The gateway had committed a 200 stream, waited
out the queue budget and written the reason into the stream, where an AI SDK
client cannot display it. Real HTTP server, synthetic upstream, no network.
"""
import http.client
import json
import os
import sys
import threading
import time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _suite_head import *          # noqa: F401,F403

P, A = bootstrap()
declare_suite(__file__, ["qoder_proxy.py"])

CHAT, RESPONSES, ANTHROPIC = "/v1/chat/completions", "/v1/responses", "/v1/messages"
QUEUE_INNER = {"code": "403", "message": json.dumps({
    "code": "10605", "message": json.dumps({
        "errorCode": 0, "isQueued": True, "modelKey": "qmodel_latest", "queueCount": 1,
        "queueType": "p4", "retryAfterSeconds": 60, "serviceAvailable": True,
        "subCode": "RESOURCE_LIMIT", "waitTime": 60}), "subCode": "RESOURCE_LIMIT"})}


def frame(payload, status=200):
    return ("data: " + json.dumps({"statusCodeValue": status, "body": json.dumps(payload)}) + "\n\n").encode()


def chunk(delta, finish=None):
    return {"model": "auto", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


class Handler(P.Handler):
    def log_message(self, *args):
        pass


class Resp:
    def __init__(self, produce):
        self.produce = produce
        self.closed = False
        self.close_event = threading.Event()

    def __iter__(self):
        return self.produce()

    def close(self):
        self.closed = True
        self.close_event.set()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def post(server, endpoint, stream):
    payload = {"model": "DeepSeek-Flash", "stream": stream,
               "messages": [{"role": "user", "content": "fixture"}]}
    if endpoint == RESPONSES:
        payload.pop("messages")
        payload["input"] = "fixture"
    elif endpoint == ANTHROPIC:
        payload["max_tokens"] = 64
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=40)
    started = time.time()
    try:
        conn.request("POST", endpoint, json.dumps(payload),
                     {"Authorization": "Bearer fixture-key", "Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode("utf-8", "replace"), time.time() - started
    finally:
        conn.close()


def json_error(status, headers, body):
    try:
        return (status != 200 and "application/json" in headers.get("Content-Type", "")
                and isinstance(json.loads(body).get("error"), dict) and "data:" not in body)
    except ValueError:
        return False


def failed_event(body):
    for line in body.splitlines():
        if line.startswith("data: "):
            try:
                item = json.loads(line[6:])
            except ValueError:
                continue
            if item.get("type") in ("response.failed", "error") or isinstance(item.get("error"), dict):
                return True
    return False


with tempfile.TemporaryDirectory(prefix="q181-") as tmp:
    pool = A.AccountPool(tmp, log=lambda *a, **k: None)
    pool.accounts = [A.Account({"uid": "fixture", "realm": "cn", "accessToken": "FAKE"})]
    state = {"produce": None, "calls": 0, "response": None}

    def open_fake(*args, **kwargs):
        state["calls"] += 1
        state["response"] = Resp(state["produce"])
        return state["response"], P.POOL.accounts[0], ""

    def open_queue(*args, **kwargs):
        state["calls"] += 1
        raise P.UpstreamQueued(60, json.dumps(QUEUE_INNER))

    with mock.patch.object(P, "POOL", pool), mock.patch.object(P, "ACCOUNTS_DIR", tmp), \
         mock.patch.object(P, "API_KEY", "fixture-key"), mock.patch.object(P, "configured_keys", return_value=[]), \
         mock.patch.object(P, "record_usage") as usage, mock.patch.object(P, "record_error") as errors:
        server = P.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            # 1) queue on the initial request: HTTP status for every mode/protocol
            with mock.patch.object(P, "open_upstream", side_effect=open_queue):
                for endpoint in (CHAT, RESPONSES, ANTHROPIC):
                    for mode in ("visible", "fast", "wait"):
                        for stream in (True, False):
                            with mock.patch.object(P, "QUEUE_MODE", mode):
                                state["calls"] = 0
                                status, headers, body, secs = post(server, endpoint, stream)
                            label = "%s %s stream=%s" % (endpoint, mode, stream)
                            check(label + ": queue before output -> 503 + Retry-After",
                                  status == 503 and headers.get("Retry-After") == "60"
                                  and json_error(status, headers, body), (status, headers.get("Retry-After"), body[:160]))
                            check(label + ": no multi-minute hold", secs < 5, round(secs, 2))
                            check(label + ": cause is readable",
                                  "排队" in json.loads(body)["error"]["message"], body[:160])

            # 2) queue delivered inside an already opened 200 stream, no content yet
            with mock.patch.object(P, "open_upstream", side_effect=open_fake):
                for mode in ("visible", "fast", "wait"):
                    state.update(calls=0, produce=lambda: iter([frame(QUEUE_INNER, 403)]))
                    with mock.patch.object(P, "QUEUE_MODE", mode):
                        status, headers, body, secs = post(server, CHAT, True)
                    label = "in-stream queue %s" % mode
                    check(label + ": answered as 503, not a 200 error chunk",
                          status == 503 and json_error(status, headers, body), (status, body[:160]))
                    check(label + ": no long wait", secs < 5, round(secs, 2))
                    check(label + ": no queue progress frame", "qoder_queue" not in body)

                # 3) grace window: a slow first byte does not commit early
                def slow():
                    time.sleep(6.5)
                    yield frame(chunk({"role": "assistant", "content": "OK"}))
                    yield frame(chunk({}, "stop"))
                state.update(calls=0, produce=slow)
                status, headers, body, secs = post(server, CHAT, True)
                check("slow first byte still commits and streams",
                      status == 200 and "OK" in body and body.lstrip().startswith("data: "), (status, body[:120]))
                check("no heartbeat committed the stream inside the grace window",
                      ": ping" not in body, body[:120])

                # 4) empty turn without declared tools must fail, not stop silently
                empty_cases = [
                    ("empty stop", [chunk({"role": "assistant"}), chunk({}, "stop")]),
                    ("reasoning only", [chunk({"role": "assistant", "reasoning_content": "trace"}),
                                        chunk({}, "stop")]),
                ]
                for label, frames in empty_cases:
                    for endpoint in (CHAT, RESPONSES, ANTHROPIC):
                        state.update(calls=0, produce=lambda frames=frames: iter([frame(f) for f in frames]))
                        usage.reset_mock()
                        errors.reset_mock()
                        status, headers, body, secs = post(server, endpoint, True)
                        if endpoint == CHAT:
                            check(label + " chat stream: error frame instead of a stop",
                                  status == 200 and "error" in body
                                  and '"finish_reason": "stop"' not in body
                                  and body.rstrip().endswith("data: [DONE]"), body[-200:])
                        else:
                            check(label + " " + endpoint + " stream: terminal failure",
                                  failed_event(body) and "response.completed" not in body
                                  and "message_stop" not in body, body[-200:])
                        check(label + " " + endpoint + ": recorded as an error, not usage",
                              errors.called and not usage.called)
                        state.update(calls=0, produce=lambda frames=frames: iter([frame(f) for f in frames]))
                        status, headers, body, secs = post(server, endpoint, False)
                        check(label + " " + endpoint + " non-stream: HTTP 502 with the reason",
                              status == 502 and json_error(status, headers, body)
                              and "空响应" in json.loads(body)["error"]["message"], (status, body[:200]))

                # 5) a real answer without tools is untouched
                state.update(calls=0, produce=lambda: iter([
                    frame(chunk({"role": "assistant", "content": "hello"})), frame(chunk({}, "stop"))]))
                status, headers, body, secs = post(server, CHAT, True)
                check("ordinary answer without tools still succeeds",
                      status == 200 and "hello" in body and "error" not in body, body[:160])
                state.update(calls=0, produce=lambda: iter([
                    frame(chunk({"role": "assistant", "content": "hello"})), frame(chunk({}, "stop"))]))
                status, headers, body, secs = post(server, CHAT, False)
                check("ordinary non-stream answer still succeeds",
                      status == 200 and "hello" in body, (status, body[:160]))
        finally:
            server.shutdown()
            server.server_close()
            worker.join(3)

finish()
