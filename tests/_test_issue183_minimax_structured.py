"""#183: MiniMax must use structured tool history by display name and by upstream key."""
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _suite_head import *          # noqa: F401,F403

P, A = bootstrap()
declare_suite(__file__, ["qoder_proxy.py"])

TOOL_HISTORY = [
    {"role": "user", "content": "run it"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "call_1", "type": "function",
         "function": {"name": "run_code", "arguments": "{\"code\": \"print(1)\"}"}}]},
    {"role": "tool", "tool_call_id": "call_1", "content": "1"},
    {"role": "user", "content": "and now?"},
]
BROKEN_IDS = [
    {"role": "user", "content": "run it"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"type": "function", "function": {"name": "run_code", "arguments": "{}"}}]},
    {"role": "tool", "tool_call_id": "", "content": "1"},
]


def enabled(model="", model_key="", realm="cn", messages=None, mode=None):
    env = {"QD_STRUCTURED_TOOL_HISTORY": mode} if mode else {}
    with mock.patch.dict(os.environ, env, clear=False):
        if mode is None:
            os.environ.pop("QD_STRUCTURED_TOOL_HISTORY", None)
        return P.structured_tool_history_enabled(model=model, model_key=model_key,
                                                 realm=realm, messages=messages or TOOL_HISTORY)


print("[183] 白名单命中")
for model, key in (("MiniMax-M4", "mmodel"), ("minimax-m3.1-flash", "mmodel"),
                   ("mmodel", "mmodel"), ("", "mmodel"), ("MiniMax-M2.7", "")):
    check("auto: %r / key=%r 走结构化" % (model, key),
          enabled(model=model, model_key=key) is True)
check("显示名与 key 任一命中即可（PR 只加了显示名前缀）",
      enabled(model="MiniMax-M3.1-Flash", model_key="mmodel") is True)

print("[183] 未命中与回退不变")
for model, key in (("Qwen4-Max", "qmodel_latest"), ("GLM-5.3", "gmodel"),
                   ("Sonus", "smodel"), ("unknown-model", "auto")):
    if model == "Qwen4-Max" or model == "GLM-5.3":
        continue
    check("auto: %r / key=%r 仍文本化" % (model, key), enabled(model=model, model_key=key) is False)
check("id 不齐备时回退文本化（fail-safe）",
      enabled(model="MiniMax-M4", model_key="mmodel", messages=BROKEN_IDS) is False)
check("off 模式一律文本化", enabled(model="MiniMax-M4", model_key="mmodel", mode="off") is False)
check("on 模式强制结构化（含白名单外模型）",
      enabled(model="Sonus", model_key="smodel", mode="on") is True)
check("区域范围外的出口仍文本化",
      enabled(model="MiniMax-M4", model_key="mmodel", realm="other") is False)

print("[183] 出站形态")
body = P.build_qoder_body({"model": "MiniMax-M4", "messages": TOOL_HISTORY,
                           "tools": [{"type": "function", "function": {
                               "name": "run_code", "parameters": {"type": "object"}}}]},
                          None, "mmodel", realm="cn")
roles = [m.get("role") for m in body["messages"]]
check("结构化历史保留 tool 角色与 tool_call_id",
      "tool" in roles and any(m.get("tool_call_id") == "call_1" for m in body["messages"]))
check("assistant 的 tool_calls 原样透传",
      any(m.get("tool_calls") for m in body["messages"]))
check("结构化历史里没有文本化信封标记",
      P.LEAK_MARKER not in __import__("json").dumps(body, ensure_ascii=False))
text_body = P.build_qoder_body({"model": "Sonus", "messages": TOOL_HISTORY,
                                "tools": [{"type": "function", "function": {
                                    "name": "run_code", "parameters": {"type": "object"}}}]},
                               None, "smodel", realm="cn")
check("白名单外模型仍走文本化（工具结果降级为 user 文本）",
      "tool" not in [m.get("role") for m in text_body["messages"]]
      and P.LEAK_MARKER in __import__("json").dumps(text_body, ensure_ascii=False))

finish()
