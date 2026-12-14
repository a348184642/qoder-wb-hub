#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""实测某个模型在网关各思考档位下的推理用量（issue #182）。

为什么需要它：目录只说明「上游声明支持哪些档位、默认是哪一档」，不说明上游
是否真的按档位执行。同一提示词逐档发一次，比较 reasoning_tokens 才能确认
`none` 是否真能关掉思考、`low` 是否真的更轻。

用法（网关需已在运行，且上游当时没有排队）：

    python scripts/probe_reasoning_effort.py --model DeepSeek-Flash
    python scripts/probe_reasoning_effort.py --base http://127.0.0.1:8790 \
        --key YOUR_API_KEY --model Qwen4-Max --realm cn

只读：发普通对话请求，不触碰账号、签到或设置。输出不含任何凭据。
退出码：0=至少一档成功；2=全部失败（上游排队 / 凭证 / 模型不可用）。
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

PROMPT = ("A farmer has 17 sheep. All but 9 run away. Then 3 more are born, and he buys "
          "twice as many as the number that ran away. How many sheep does he have now? "
          "Answer with the number only.")
LEVELS = ("absent", "none", "low", "medium", "high", "xhigh", "max")


def call(base, key, model, realm, level, max_tokens, timeout):
    body = {"model": model, "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": PROMPT}]}
    if level != "absent":
        body["reasoning_effort"] = level
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if realm:
        headers["X-Realm"] = realm
    req = urllib.request.Request(base.rstrip("/") + "/v1/chat/completions",
                                 data=json.dumps(body).encode("utf-8"), headers=headers)
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            head = dict(resp.getheaders())
            text = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status, head, text = exc.code, dict(exc.headers), exc.read().decode("utf-8", "replace")
    except Exception as exc:
        return {"level": level, "status": None, "secs": round(time.time() - started, 1),
                "error": repr(exc)[:160]}
    out = {"level": level, "status": status, "secs": round(time.time() - started, 1),
           "audit": head.get("X-Qoder-Reasoning-Effort") or ""}
    try:
        obj = json.loads(text)
    except ValueError:
        out["error"] = text[:160]
        return out
    if "error" in obj:
        out["error"] = str(obj["error"].get("message") or obj["error"])[:160]
        return out
    usage = obj.get("usage") or {}
    details = usage.get("completion_tokens_details") or {}
    message = (obj.get("choices") or [{}])[0].get("message") or {}
    out.update(completion_tokens=usage.get("completion_tokens"),
               reasoning_tokens=details.get("reasoning_tokens"),
               reply=(message.get("content") or "")[:40])
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="http://127.0.0.1:8790")
    ap.add_argument("--key", default="", help="网关 API Key（网关未开鉴权时留空）")
    ap.add_argument("--model", default="DeepSeek-Flash")
    ap.add_argument("--realm", default="", choices=("", "cn", "intl"))
    ap.add_argument("--max-tokens", type=int, default=3000)
    ap.add_argument("--timeout", type=int, default=180)
    args = ap.parse_args()

    print("model=%s realm=%s base=%s" % (args.model, args.realm or "(auto)", args.base))
    print("%-7s %-6s %-7s %-9s %-9s %s" % ("level", "status", "secs", "reasoning", "completion", "audit / error"))
    ok = 0
    for level in LEVELS:
        row = call(args.base, args.key, args.model, args.realm, level, args.max_tokens, args.timeout)
        if row.get("status") == 200:
            ok += 1
        tail = row.get("audit") or row.get("error") or ""
        print("%-7s %-6s %-7s %-9s %-9s %s" % (
            row["level"], row.get("status"), row.get("secs"),
            row.get("reasoning_tokens", "-"), row.get("completion_tokens", "-"), tail))
    if not ok:
        print("\n没有一档成功：上游排队（10605）、凭证或模型不可用时都会这样，"
              "此时 reasoning_tokens 无法比较。", file=sys.stderr)
        return 2
    print("\n解读：reasoning_tokens 随档位单调变化说明上游按档位执行；"
          "各档几乎相同说明上游忽略了档位（目录 is_reasoning=false 的模型尤其要核对）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
