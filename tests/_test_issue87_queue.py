"""#87：排队可见/快速失败 + Responses 回读与兼容 + 质量指标 + 测试隔离。

    python tests/_test_issue87_queue.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _suite_head import *          # noqa: F401,F403

P, A = bootstrap()
declare_suite(__file__, ["qoder_proxy.py", "dashboard.html"])

# ---------------------------------------------------------------- 排队模式
print("[87] 排队模式与中文原因")
check("#87 默认 visible（流内可见）", P.queue_mode() == "visible", P.queue_mode())
check("#87 QD_QUEUE_WAIT_MODE=fast 可切快速失败",
      "QD_QUEUE_WAIT_MODE" in open(os.path.join(ROOT, "qoder_proxy.py"),
                                   encoding="utf-8").read())
_exc = P.UpstreamQueued(30, '{"code":"10605","isQueued":true}', waited=12)
check("#87 UpstreamQueued 映射为 503（暂时不可用，可重试）", _exc.status == 503)
check("#87 携带 Retry-After 秒数", _exc.retry_after == 30)
_msg, _et = P.friendly_upstream_error(503, '{"code":"10605","isQueued":true}')
check("#87 fast 模式给中文原因", "排队" in _msg and _et == "upstream_queued")
check("#158 排队原因保留未知，不排除账号/出口因素",
      "原因未确认" in _msg and "不是你的 Key" not in _msg, _msg[:120])

# ---------------------------------------------------------------- 建流前排队
print("[87/#181] 建流前的排队不再挂起")
_src_q = open(os.path.join(ROOT, "qoder_proxy.py"), encoding="utf-8").read()
check("#181 流内等待队列的辅助已移除（失败一律走 HTTP 状态）",
      "def visible_queue_acquire(" not in _src_q
      and "_queue_error_frame(" not in _src_q)
check("#181 首帧前有静默窗口，窗口内不提交响应头",
      "PRESTREAM_GRACE_SECS" in _src_q
      and "(time.time() - t_start) < PRESTREAM_GRACE_SECS" in _src_q)
check("#181 建流前排队三处入口都是直接 503",
      _src_q.count("retry_after=exc.retry_after)") >= 3,
      _src_q.count("retry_after=exc.retry_after)"))
check("#87 排队仍映射为 503 而不是 403/429",
      P.UpstreamQueued(30, "10605").status == 503)

# ---------------------------------------------------------------- Responses 回读
print("[87] Responses 路径与兼容字段")
_src = open(os.path.join(ROOT, "qoder_proxy.py"), encoding="utf-8").read()
_i = _src.index("def _handle_responses")
_resp_block = _src[_i:_i + 20000]
check("#87 Responses 流式接入回读链（与 chat 一致）",
      "recover_leaked_tool_calls(" in _resp_block)
_chat = P.responses_to_chat({"model": "m", "input": "hi",
                            "stream_options": {"include_usage": True}})
check("#87 stream_options 透传", _chat.get("stream_options") == {"include_usage": True})
check("#87 parallel_tool_calls 默认 True",
      _chat.get("parallel_tool_calls") is True)
_chat2 = P.responses_to_chat({"model": "m", "input": "hi",
                             "parallel_tool_calls": False})
check("#87 显式 parallel_tool_calls 保留", _chat2.get("parallel_tool_calls") is False)
check("#87 未实现字段会显式告警（store/previous_response_id）",
      "_note_ignored_responses" in _src and "not implemented" in _src)

# ---------------------------------------------------------------- 质量指标
print("[87] 质量指标 quality_snapshot")
_q = P.quality_snapshot()
check("#87 质量指标字段齐全",
      set(["requests", "ttft_p50_ms", "ttft_p90_ms", "tps_p50",
           "queue_rate", "recovery", "queue_mode"]) <= set(_q), sorted(_q))
check("#87 跳过无 account 的测试夹具行", isinstance(_q.get("requests"), int))
check("#87 /health 暴露 quality", '"quality": quality_snapshot()' in _src)
_dash = open(os.path.join(ROOT, "dashboard.html"), encoding="utf-8").read()
check("#87 面板展示首字延迟与排队率",
      "kpiTTFT" in _dash and "loadQuality" in _dash)

# ---------------------------------------------------------------- 测试隔离
print("[87] 测试不写真实 usage 日志")
check("#87 bootstrap 把用量目录隔离到 _acc/usage",
      os.environ.get("QD_PROXY_USAGE_DIR", "").replace("\\", "/")
      .endswith("_acc/usage"), os.environ.get("QD_PROXY_USAGE_DIR"))
_legacy = open(os.path.join(ROOT, "_test_qoder.py"), encoding="utf-8").read()
check("#87 遗留套件同样隔离 QD_PROXY_USAGE_DIR",
      "QD_PROXY_USAGE_DIR" in _legacy)

finish()
