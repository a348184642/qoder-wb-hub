# Qoder-WB-Hub（统一多平台 AI 网关与自动签到枢纽）

基于 **[qoder2api-hub](https://github.com/shuishuipingan/qoder2api-hub)** 与 **[workbuddy2api-trae-qoder-minimax-panel](https://github.com/xu20060420fan-cell/workbuddy2api-trae-qoder-minimax-panel)** 整合的单容器多平台 AI 网关，专为绿联 NAS（`linux/arm64`）和自托管服务器打造。

## 解决的核心问题

1. **单端口、单 API Key、合并模型列表**：对外只暴露 `8790` 端口和一套网关 API Key，`/v1/models` 自动合并 Qoder（国内/国际）以及 `wb2api` 全部通道（`cn:` WorkBuddy 国服、`global:` WorkBuddy 国际版、`trae:`、`minimax:`、`gemini:` 等），客户端（WorkBuddy、Cherry Studio、Cline、Cursor、Claude Code）只需填一个 Base URL。
2. **修复 NAS/Docker 下 Qoder 无法登录问题**：Qoder 全链路原生由 `qoder-proxy` 接管（支持免客户端 OAuth 设备授权登录、COSY 签名推理、每日签到与 Pro 福利），同时自动关闭 `wb2api` 内部在容器中无效的桌面端 Qoder 自动签到，并在 `/panel/` 的 Qoder 页面注入跳转提示。
3. **补齐 `wb2api` 面板密码保护**：内置 `wb2api` 严格只监听 `127.0.0.1:7863`（局域网不可直连），通过主网关 `/panel/` 反向代理并复用 `qoder-proxy` 的面板登录密码，在主看板右上角点击 **「多平台面板 ↗」** 即可免重复登录管理 WorkBuddy / Trae / MiniMax / 豆包 / 华为云 CodeArts / Gemini。
4. **为 `wb2api` 全部模型补齐 Anthropic `/v1/messages` 协议**：通过 `wb_bridge.py` 双向协议转换，Claude Code 等 Anthropic 协议客户端也可直接调用 `cn:`、`global:`、`trae:`、`minimax:`、`gemini:` 模型（支持流式 SSE 与工具调用）。
5. **绿联 UGOS Pro 零权限踩坑**：`docker-compose.yml` 全量采用 Docker 命名卷，`hub_launcher.py` 启动时自动初始化配置与内部密钥并守护双进程自动重启。

## 部署方式

### 方式一：推送到个人 GitHub 自动构建镜像（推荐绿联 NAS）
1. 在 GitHub 新建一个仓库（例如 `qoder-wb-hub`），把本压缩包解压后的全部文件推上去。
2. 仓库自带 `.github/workflows/docker-ghcr.yml`，推送到 `main` 分支会自动构建 `linux/amd64` + `linux/arm64` 双架构镜像并发布到 `ghcr.io/<你的用户名>/qoder-wb-hub:latest`。
3. 在绿联 **Docker → 项目** 中使用 `docker-compose.yml`（把 `build: .` 换成你的 `image: ghcr.io/...`）一键启动。

### 方式二：本地直接 `docker compose up -d --build`
```bash
docker compose up -d --build
```

## 首次启动初始化

1. **设置主看板密码**（在容器终端 `/bin/sh` 执行）：
   ```sh
   python qoder_proxy.py --set-panel-password
   ```
2. **登录统一看板**：
   - 打开 `http://<NAS_IP>:8790/` 输入刚才设置的密码登录。
   - **管理 Qoder**：直接在主看板「账号」页点击 `+ 添加账号 (OAuth)` 完成免客户端授权。
   - **管理 WorkBuddy / Trae / MiniMax / 豆包 / 华为云 CodeArts / Gemini**：点击顶部导航栏 **「多平台面板 ↗」**（或直接访问 `http://<NAS_IP>:8790/panel/`）。
3. **接入客户端（WorkBuddy / Claude Code / Cherry Studio 等）**：
   - **OpenAI 兼容接口**：Base URL 填 `http://<NAS_IP或EasyTier_IP>:8790/v1`
   - **Anthropic 兼容接口**：Base URL 填 `http://<NAS_IP或EasyTier_IP>:8790`
   - **API Key**：在主看板「设置」中生成的统一网关 Key。
   - **模型名**：从 `/v1/models` 返回的列表中直接选择（Qoder 模型直接填官方名，其余平台带对应前缀如 `cn:...`、`minimax:...`、`trae:...`、`gemini:...`）。

## 致谢与许可

- 核心 Qoder 引擎与主看板源自 [shuishuipingan/qoder2api-hub](https://github.com/shuishuipingan/qoder2api-hub)（MIT License）。
- 多平台引擎与子面板源自 [xu20060420fan-cell/workbuddy2api-trae-qoder-minimax-panel](https://github.com/xu20060420fan-cell/workbuddy2api-trae-qoder-minimax-panel)（MIT License）。
