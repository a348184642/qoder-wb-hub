"""#182: thinking-level audit must say what was requested, sent and what the catalog says.

The reporter could not tell whether a level took effect: the gateway silently
normalised it, the upstream silently ignores unsupported levels, and the panel
showed nothing when the client asked for no level at all. Pure functions plus
one real HTTP round trip through the real open_upstream; no network.
"""
import io
import json
import os
import sys
import tempfile
import threading
import types
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _suite_head import *          # noqa: F401,F403

P, A = bootstrap()
declare_suite(__file__, ["qoder_proxy.py", "dashboard.html", "scripts/probe_reasoning_effort.py"])

DFMETA = {"key": "dfmodel", "is_reasoning": False,
          "thinking_config": {"disabled": {"description": "Disable thinking"},
                              "enabled": {"efforts": {"high": {"is_default": True},
                                                      "max": {}, "low": {}},
                                          "is_default": True}}}
QMETA = {"key": "qmodel_latest", "is_reasoning": True,
         "thinking_config": {"disabled": {}, "enabled": {"efforts": {"high": {"is_default": True},
                                                                     "low": {}, "xhigh": {}}}}}

print("[182] 归一化与目录口径")
check("目录默认档取 is_default 标注", P.default_effort(DFMETA) == "high")
check("目录支持档位按官方词表排序", P.supported_efforts(DFMETA) == ["low", "high", "max"])
for requested, sent in (("low", "low"), ("high", "high"), ("max", "max"), ("none", "none"),
                        ("medium", "high"), ("xhigh", "high"), ("bogus", "high")):
    value, note = P.normalize_reasoning_effort(requested, DFMETA)
    check("dfmodel %s -> %s" % (requested, sent), value == sent, (value, note))
check("没有思考配置的模型原样透传",
      P.normalize_reasoning_effort("medium", {"key": "auto"}) == ("medium", ""))
check("只有开关的模型除 none 外不下发",
      P.normalize_reasoning_effort("high", {"thinking_config": {"enabled": {}}})[0] is None)

print("[182] 审计头")
head = P.effort_audit_header("low", "low", DFMETA)
check("头包含请求/下发/默认/支持/目录标记",
      head == "requested=low; sent=low; default=high; supported=low,high,max; catalog_is_reasoning=false", head)
check("缺省请求与缺省下发都标 absent",
      P.effort_audit_header(None, None, DFMETA).startswith("requested=absent; sent=absent;"))
check("头只含安全字符（客户端输入不能注入换行）",
      "\n" not in P.effort_audit_header("low\r\nX-Evil: 1", "low", DFMETA)
      and "evil" in P.effort_audit_header("low\r\nX-Evil: 1", "low", DFMETA).lower())
check("目录标记为思考模型时为 true",
      "catalog_is_reasoning=true" in P.effort_audit_header("low", "low", QMETA))

print("[182] open_upstream 回填审计")
_sess = types.SimpleNamespace(headers=lambda *a, **k: {"Content-Type": "application/json"})
_calls = {"n": 0}


class _Resp(object):
    def __iter__(self):
        yield b'data: {"statusCodeValue": 200, "body": "{}"}\n\n'
        yield b'data: {"body": "[DONE]"}\n\n'

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _urlopen(*args, **kwargs):
    _calls["n"] += 1
    return _Resp()


def _pool():
    tmp = tempfile.mkdtemp(prefix="q182-")
    pool = A.AccountPool(tmp, log=lambda *a, **k: None)
    acc = A.Account({"uid": "q182", "realm": "cn", "accessToken": "dt-x"})
    acc.enabled = True
    acc.expires_at = 0
    acc.credits = {"remain": 5000, "remain_effective": 5000}
    pool.accounts.append(acc)
    return pool


_real_urllib, _real_sessions = P.urllib, P.SESSIONS
P.urllib = types.SimpleNamespace(
    request=types.SimpleNamespace(Request=_real_urllib.request.Request, urlopen=_urlopen),
    error=_real_urllib.error, parse=_real_urllib.parse)
P.SESSIONS = types.SimpleNamespace(get=lambda a: _sess)
try:
    for requested, expect_sent in (("medium", "high"), (None, None)):
        ctx = {}
        with mock.patch.object(P, "POOL", _pool()), \
             mock.patch.object(P, "catalog_meta_for", return_value=dict(DFMETA)), \
             mock.patch.object(P, "log") as log:
            payload = {"model": "DeepSeek-Flash",
                       "messages": [{"role": "user", "content": "hi"}]}
            if requested:
                payload["reasoning_effort"] = requested
            P.open_upstream(payload, session_key="q182", target_realm="cn", usage_ctx=ctx)
        label = requested or "absent"
        check("open_upstream %s: 实际下发档位" % label, ctx.get("effort") == expect_sent, ctx.get("effort"))
        check("open_upstream %s: 目录默认档/支持档位/思考标记" % label,
              ctx.get("effort_default") == "high" and ctx.get("effort_supported") == "low,high,max"
              and ctx.get("model_is_reasoning") is False, ctx)
        check("open_upstream %s: 目录口径可还原审计头" % label,
              P.effort_audit_header(ctx.get("effort_requested"), ctx.get("effort"),
                                    ctx.get("_effort_meta")) .startswith(
                  "requested=%s; sent=%s; default=high" % (requested or "absent", expect_sent or "absent")))
        if requested:
            warned = any("is_reasoning=false" in str(c.args[0]) for c in log.call_args_list)
            check("对未标记思考模型转发档位时打印一次 WARN", warned)
finally:
    P.urllib, P.SESSIONS = _real_urllib, _real_sessions

print("[182] 用量行")
with mock.patch.object(P, "_persist_usage") as persist:
    row = P.record_usage("DeepSeek-Flash", {"prompt_tokens": 1, "completion_tokens": 2},
                         stream=False, session_trace={
                             "requested_model": "DeepSeek-Flash", "upstream_model_key": "dfmodel",
                             "effort_default": "high", "effort_supported": "low,high,max",
                             "model_is_reasoning": False},
                         effort_requested="medium", effort="high")
    check("行里带目录默认档/支持档位/思考标记",
          row.get("reasoning_effort_default") == "high"
          and row.get("reasoning_effort_supported") == "low,high,max"
          and row.get("reasoning_model_is_reasoning") is False, row)
    check("请求与实际下发档位仍在",
          row.get("reasoning_effort_requested") == "medium" and row.get("reasoning_effort") == "high")
    plain = P.record_usage("DeepSeek-Flash", {"prompt_tokens": 1, "completion_tokens": 2},
                           stream=False)
    check("不传目录口径时一个键都不写（旧行格式不变）",
          not any(k.startswith("reasoning_effort_") for k in plain)
          and "reasoning_model_is_reasoning" not in plain, sorted(plain))

print("[182] HTTP 响应头")
_state = {"calls": 0}


class _Handler(P.Handler):
    def log_message(self, *args):
        pass


def _open_fake(payload, **kwargs):
    _state["calls"] += 1
    ctx = kwargs.get("usage_ctx")
    if ctx is not None:
        ctx.update(effort_requested="medium", effort="high", effort_default="high",
                   effort_supported="low,high,max", model_is_reasoning=False,
                   _effort_meta=dict(DFMETA), realm="cn")
    return _Resp(), P.POOL.accounts[0], ""


import http.client
with tempfile.TemporaryDirectory(prefix="q182-http-") as tmp:
    pool = A.AccountPool(tmp, log=lambda *a, **k: None)
    pool.accounts = [A.Account({"uid": "fixture", "realm": "cn", "accessToken": "FAKE"})]
    with mock.patch.object(P, "POOL", pool), mock.patch.object(P, "ACCOUNTS_DIR", tmp), \
         mock.patch.object(P, "API_KEY", "fixture-key"), mock.patch.object(P, "configured_keys", return_value=[]), \
         mock.patch.object(P, "open_upstream", side_effect=_open_fake), \
         mock.patch.object(P, "record_usage"), mock.patch.object(P, "record_error"):
        srv = P.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            for stream in (False, True):
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
                conn.request("POST", "/v1/chat/completions",
                             json.dumps({"model": "DeepSeek-Flash", "stream": stream,
                                         "messages": [{"role": "user", "content": "fixture"}]}),
                             {"Authorization": "Bearer fixture-key", "Content-Type": "application/json"})
                resp = conn.getresponse()
                resp.read()
                got = resp.getheader("X-Qoder-Reasoning-Effort")
                conn.close()
                check("stream=%s 响应带思考档位审计头" % stream,
                      got == "requested=medium; sent=high; default=high; supported=low,high,max; "
                             "catalog_is_reasoning=false", got)
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(3)

print("[182] 实测脚本")
_src = io.open(os.path.join(ROOT, "scripts", "probe_reasoning_effort.py"), encoding="utf-8").read()
check("脚本逐档发送且包含缺省档", '"absent"' in _src and '"none"' in _src and '"max"' in _src)
check("脚本读取审计头与 reasoning_tokens",
      "X-Qoder-Reasoning-Effort" in _src and "reasoning_tokens" in _src)
check("脚本不打印凭据", "Authorization" in _src and "print(key" not in _src)

finish()
