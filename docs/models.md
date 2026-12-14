# 模型

- [模型来源](#模型来源)
- [模型命名](#模型命名)
- [双区路由](#双区路由)
- [峰谷价](#峰谷价)
- [思考档位](#思考档位)

![模型清单](img/models.png)

## 活动模型补充

当官方限时活动模型尚未出现在动态模型清单、但上游已可直接调用时，网关会按活动截止时间临时保留目录条目；截止后自动隐藏，不再覆盖官方动态清单。HungerG 为国际版个人账号活动模型，团队版/企业版账号是否可见以官方清单为准。

## 模型解析错误

若上游返回 `upstream_model_rejected`（`Cannot find model`），请核对 `/v1/models` 的模型 ID、实际出口区域及客户端请求配置。网关对明确的 HTTP 400/404 `provider_error` 模型解析拒绝不自动重发，也不因此冷却账号。该错误不能单独说明模型下线或上游规则的具体触发原因。

## 模型来源

`/v1/models` 和看板「模型库」的数据按以下优先级获取，目的是和官方桌面客户端此刻显示的清单保持一致：

1. **官方动态接口** `/algo/api/v2/model/list`：需要账号，返回官方当前的清单。每次获取成功都会写入磁盘缓存
2. **磁盘缓存** `accounts/models-cache-<区域>.json`：上次从动态接口获取成功的结果，7 天内有效。容器重启或上游暂时不可用时先用它，不必退回到可能已经过时的内置快照
3. **本机官方客户端的模型目录缓存** `~/.qoder*/.models/<uid>/catalog-v7`（官方 1.1.81+ 写 v7，老客户端的 catalog-v6 兜底）：离线也能用
4. **仓库内置的快照** `qoder_catalog_cn.json` / `qoder_catalog_intl.json`：可以用 `python _refresh_catalog.py` 从本机客户端更新

官方改**显示名**（如 kmodel_latest 从 Kimi-K3 改为 Kimi-K3.1-Pro）而快照还没跟上时，动态清单里的新名字也能被解析成上游 key——动态清单一到手就会把「显示名 -> key」注册进解析器；改名窗口期内请求路径会用离线源兜底补注册（不出网、不碰账号池）。

清单在内存中缓存 5 分钟。想立即重新获取，调用 `GET /models/refresh`（需要 API Key）。

- 清单以动态接口返回的为准，国内版和国际版各不相同
- 对话目录取 `chat` 并补充 `app` 中独有的条目；同 key 以 `chat` 的价格、权限和元数据为准。不合并 inline/补全、quest 或 BYOK 私有场景。QoDuck 当前仅在 `app` 场景出现，上游 key 为 `lmodel`，双区均有；在线、本机缓存、离线快照和名称解析已统一。
- QoDuck 的 `0x` / Free 是当前官方返回的活动状态，不代表永久免费或无排队；最小实测国内返回 OK，国际可能返回10605资源排队，按官方资源状态处理。
- 官方标记为不可用（`enable=false`）的模型也会列出来，并附上官方给出的原因（`disabled_reason`）
- 官方没有提供的字段（例如最大输出长度）不会填写，网关不编造数据
- 当前使用的是哪个快照，可以通过 `/v1/models` 的 `catalog_source` 字段查看

每个模型的主要字段：

| 字段 | 含义 |
|---|---|
| `id` | 官方模型名，客户端里填这个 |
| `upstream_key` / `aliases` | 内部 key 及其他可用写法 |
| `name_local` / `description` | 本地化名称和官方介绍 |
| `context_windows` / `context_window_default` | 可选的上下文窗口（如 200K / 400K / 1M）及默认值 |
| `reasoning_efforts` / `reasoning_default_effort` | 合法的思考档位及默认档位 |
| `price_factor` / `price_factor_peak` / `price_factor_valley` / `off_peak` / `off_peak_active_now` | 计费倍率和峰谷时段 |
| `enabled` / `disabled_reason` | 是否可用；不可用时附官方原因 |
| `realm` / `realm_exclusive` | 所属区域；是否只在这个区域提供 |

## 模型命名

以下写法都能识别为同一个模型：

| 写法 | 示例 |
|---|---|
| 官方模型名（推荐） | `Qwen3.8-Max` |
| 内部 key | `qmodel_38max` |
| 展示 id | `qmodel_38max (Qwen3.8-Max)` |
| 小写别名 | `qwen3.8-max` |

注意：同一个 key 在两个区域可能对应不同的模型。例如 `mmodel` 在国内版是 MiniMax-M2.7，在国际版是 MiniMax-M3。

## 双区路由

一次请求走哪个区域，按以下优先级决定：

1. 请求里显式指定：`?realm=` 查询参数、Key 绑定的出口、`X-Realm` 请求头
2. 自动选区（`QD_AUTO_REALM=1`，默认开启）：
   - 模型只在某一个区域提供时，走那个区域。只在国内版提供的有 `q37fmodel`、`gm51model`；只在国际版提供的有 `ultimate`、`performance`、`efficient`、`smodel`、`cmodel`
   - 当前区域没有可用账号时，改走另一个区域
3. 看板顶部的全局出口

- 自动选区只在能明确判断时才切换区域：两个区域都有的同名模型，始终留在当前区域
- 实际走的区域会写进响应头 `X-Qoder-Realm`，切换原因写进 `X-Qoder-Realm-Reason`（取值为 `model_missing` 或 `no_account`）
- 看板「最近请求」里每条请求都会显示实际出口
- 想同时查看两个区域的模型：`GET /v1/models?merge_realms=1`

## 峰谷价

部分模型在低谷时段（22:00–08:00，UTC+8）有折扣，例如：

| 模型 | 峰价 | 折扣 |
|---|---|---|
| Qwen3.8-Max | 0.50x | 错峰 4 折 |
| Qwen3.7-Max | 0.50x | 错峰 2 折 |
| Qwen3.7-Plus | 0.10x | 错峰 4 折 |

具体价格以 `/v1/models` 为准。`off_peak_active_now` 表示当前是否处于低谷时段。看板在低谷时段会把价格高亮显示。

## 思考档位

官方上游的思考参数是 `parameters.reasoning_effort`，但每个模型支持的档位不同。**上游收到不支持的档位时不会报错，而是悄悄改用默认档位。** 所以网关会先按官方目录把档位归一化：

- 档位合法：原样透传
- 档位不合法：改为最接近的合法档位；距离相同时偏向模型的默认档位。日志里会记录这次调整
- 模型只支持开关思考、没有档位表时：不下发档位，只保留 `none`（关闭思考）
- 模型完全没有思考配置（例如 `auto`）：原样透传

归一化示例（**内置快照**里的取值，动态目录可能已经不同，以 `/v1/models` 的 `reasoning_efforts` / `reasoning_default_effort` 为准）：

| 模型 | 支持的档位 | 默认 | 归一化示例 |
|---|---|---|---|
| Qwen3.8-Max / Qwen3.8-Flash | `low` / `medium` / `xhigh` | `medium` | `high` → `medium`，`max` → `xhigh` |
| DeepSeek-Flash | `low` / `high` / `max` | 快照 `max`，动态目录 `high` | `medium` → `high`，`xhigh` → 偏向默认档 |
| Qwen3.7-Plus | 只能开或关 | — | 只有 `none` 生效 |

请求里的写法支持 `reasoning_effort`、`reasoning.effort`、`thinking.effort` 或 `thinking.level`。

**OpenAI 四档在只有 low/high/max 的模型上会被挪档**：`medium` → `high`，`xhigh` → 距离相同时偏向目录默认档。客户端作者容易以为档位生效了——面板「最近请求」的档位列会显示 `medium → high`（黄），响应头 `X-Qoder-Reasoning-Effort` 也会同时给出请求值与实际下发值。

### 官方客户端怎么发（静态分析结论）

依据：官方发行包 `@qodercn-ai/qoderclicn` 1.1.111（国内版）与 `@qoder-ai/qodercli` 1.1.89（国际版），公开 npm tarball，只读分析压缩后的 JavaScript，未绕过认证。

- 目录条目的 `is_reasoning` 决定模型是否「支持思考」：`capabilities.reasoning.supported = is_reasoning === true`；为 false 时连档位选择器都不显示。
- 构造出站参数时先判断 `if (!model.capabilities.reasoning.supported) return;` —— **这类模型完全不下发 `reasoning_effort`，连 `none` 也不发**，由上游按自己的默认档思考。
- 支持思考的模型：配置为关闭时发 `none`；否则用户选了档位就发该档位，没选就发目录默认档。

因此国内版 DeepSeek-Flash（目录 `is_reasoning=false`，但 `thinking_config` 里声明了 low/high/max）在官方客户端里**没有任何档位可控**，只能吃上游默认档。

### 网关怎么发，以及怎么查

- 客户端没请求档位：不下发，与官方客户端一样由上游默认档决定（目录默认档会写进审计行）。
- 客户端请求了档位：按目录归一化后下发，**包括 `is_reasoning=false` 的模型**。这是与官方客户端的已知差异：网关无法确认上游对这类模型是否采纳该字段，所以不替上游做决定，只把事实写进审计，并对每个模型打印一次 WARN。
- 想确认「`none` 是否真能关思考」「`low` 是否真的更轻」，用同一提示词逐档实测：

  `python scripts/probe_reasoning_effort.py --model DeepSeek-Flash`

  脚本只发普通对话请求，输出每档的 `reasoning_tokens` 与审计头；各档几乎相同说明上游忽略了档位。**维护者 2026-12-14 复测时上游对所有推理请求返回 10605 排队（queueType p4），无法取得 reasoning_tokens**，上游恢复后需要重跑才能给出实测结论；在此之前不要把「档位有效」当成已知事实。

可诊断信号（v1.10.8 起）：

| 位置 | 内容 |
|---|---|
| 响应头 `X-Qoder-Reasoning-Effort` | `requested=…; sent=…; default=…; supported=…; catalog_is_reasoning=…` |
| 用量行 | `reasoning_effort_requested`（请求）、`reasoning_effort`（实际下发，空串=请求了但未下发）、`reasoning_effort_default`（目录默认档）、`reasoning_effort_supported`、`reasoning_model_is_reasoning` |
| 看板「最近请求」档位列 | 未指定 → 上游默认 X；请求 → 实际（挪档黄 / 未下发红）；目录未标记思考模型时追加提示 |
| 运行日志 | 对 `is_reasoning=false` 的模型转发档位时，每个模型一条 WARN |

实测结论（DeepSeek-Flash，`reasoning_effort=high`）：

- OpenAI 端点：非流式返回 `choices[0].message.reasoning_content`，流式返回逐片 `delta.reasoning_content`；用量在 `usage.completion_tokens_details.reasoning_tokens` 计量（实测非流式 155 字符 / 57 tokens，流式同样有增量）
- Anthropic 端点：每次推理的思考兼容块排在正文之前，`signature` 为空且不可验签；用量见网关扩展 `usage.output_tokens_details.thinking_tokens`，并保留 `reasoning_tokens` 旧字段

Anthropic 入口的额外规则：

- 档位按 `thinking.effort` → `thinking.level` → `output_config.effort` → `thinking.budget_tokens` 的顺序取第一个有效值。预算须为正整数。Claude Code 对第三方模型名发送的是 `thinking={"type":"adaptive"}` 加 `output_config.effort`，因此按后者处理
- `thinking.budget_tokens` 按区间映射：≤1024 为 `minimal`，≤4096 为 `low`，≤16384 为 `medium`，≤32768 为 `high`，更大为 `max`
- `thinking.type=disabled` 优先于所有档位；它和选中的 `none` 都向上游发送 `reasoning_effort=none`，不参与档位映射。在未显式请求档位时才让上游按模型默认处理。
- `QD_ANTHROPIC_THINKING` 及 Key/面板设置只控制输出，不改变上游档位。普通 SSE 开始输出正文或工具块后会丢弃迟到的思考增量，以保持块顺序。
