# MiMo Vision MCP Server

[![CI](https://github.com/yc5991/mimo-vision-mcp/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/yc5991/mimo-vision-mcp/actions/workflows/ci.yml)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.9+](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)

A lightweight **Model Context Protocol (MCP)** stdio server for OCR and image comparison with an OpenAI-compatible vision model. The default provider is MiMo. Configure a different endpoint and vision model through environment variables.

---

## 架构流程 (Architecture)

```text
Codex / Claude (Client)
   │ (JSON-RPC 2.0 via stdio)
   ▼
src/mimo_vision_mcp.py
   │ (curl with stream base64 payload)
   ▼
Configured /chat/completions endpoint (default: MiMo)
   │ (JSON Response)
   ▼
Recognition / Description Text returned to Client
```

> **Why `curl`?**  
> Some API gateways reject standard Python HTTP user agents / connection handshakes. Shelling out to the system `curl` keeps the connection robust — and it lets the project stay dependency-free (stdlib only). On Windows, `curl` resolves to the bundled `curl.exe`.

---

## 目录结构 (Project Structure)

```text
mimo-vision-mcp/
├── src/
│   └── mimo_vision_mcp.py    # MCP stdio 服务端核心实现（纯标准库，零三方依赖）
├── tests/
│   ├── test_protocol.py      # 离线协议测试（假 API，无需 key，CI 用）
│   └── test_mcp.py           # 端到端联调脚本（生成测试图，需要真实 MIMO_API_KEY）
├── .github/workflows/ci.yml  # CI：多 Python/多平台 + 协议测试 + 打包 + 入口冒烟
├── .env.example              # 环境变量配置模版
├── .gitignore                # Git 忽略配置
├── pyproject.toml            # Python 打包与元数据配置
├── LICENSE                   # MIT 开源协议
└── README.md                 # 项目文档
```

---

## 环境变量配置 (Environment Variables)

| 变量名 | 默认值 | 说明 |
|---|---|---|
| `MIMO_API_KEY` | *(必填)* | MiMo / OpenCode API 密钥 |
| `MIMO_API_BASE` | `https://opencode.ai/zen/go/v1/chat/completions` | Chat Completions 接口地址 |
| `MIMO_MODEL` | `mimo-v2.5` | 视觉模型名称 |
| `MIMO_DEFAULT_PROMPT` | `请详细描述这张图片的内容。` | 默认识别提示词 |
| `MIMO_CURL` | `curl` | 用于发起 HTTP 请求的 curl 可执行程序（Windows 上 `curl` 即 `curl.exe`） |

`VISION_API_URL` 接受完整的 Chat Completions 地址，使用该服务自己的 `VISION_API_KEY`。`VISION_MODEL` 选择支持图片输入的模型。已有 MiMo 配置可继续使用。

| 服务 | `VISION_API_URL` |
|---|---|
| OpenAI | [`https://api.openai.com/v1/chat/completions`](https://developers.openai.com/api/docs/guides/images-vision) |
| 硅基流动 | [`https://api.siliconflow.com/v1/chat/completions`](https://docs.siliconflow.com/en/api-reference/chat-completions/chat-completions) |
| 本机 Ollama | [`http://127.0.0.1:11434/v1/chat/completions`](https://docs.ollama.com/api/openai-compatibility)，`VISION_API_KEY` 可留空 |

---

## 工具接口 (Tool Definition)

### `mimo_vision`
向配置的模型发送图片，返回识别、描述或对比结果。

- **参数：**
  - `image_path` 或 `image_paths` 提供一张或多张本地图片。支持 `.png`、`.jpg`、`.jpeg`、`.webp`，所有本地图片合计最多 10 MB。
  - `image_urls` 提供 HTTPS 图片链接。用 `VISION_IMAGE_URL_HOSTS` 按逗号配置允许的域名。视觉服务负责下载图片，需支持 URL 输入。只配置自己信任且能控制重定向的图片域名。
  - `prompt` *(string, 可选)*: 自定义提示词，如 `"识别图中的文字"`、`"这张图里有什么物体？"`。
  - `model` 可覆盖当前模型。每次最多 4 张图，本地图在前，远程图在后。

> ⚠️ **安全提示**：`image_path` 会先做扩展名白名单（png/jpg/jpeg/webp）与 10 MB 大小上限校验，并拒绝符号链接；路径经 `realpath` 解析后会再次校验，任一检查不通过即返回 `isError: true`，不会读取或上传任何内容。仍请只在信任的模型/客户端里启用本工具。

---

## 安装与接入配置 (Setup Guide)

### 0. 安装

无需任何第三方运行时依赖（仅需系统 `curl` 与 Python ≥ 3.9）。

使用 uv 可直接从 GitHub 启动，无需预装 Python 包。

```sh
uvx --from git+https://github.com/yc5991/mimo-vision-mcp mimo-vision-mcp
```

在 Codex、Claude Code 或 Cursor 的 MCP stdio 配置里，可以把命令写为 `uvx`，依次传入 `--from`、`git+https://github.com/yc5991/mimo-vision-mcp`、`mimo-vision-mcp`，再给该服务配置环境变量。

```powershell
# 在仓库根目录执行，安装后获得 mimo-vision-mcp 命令
python -m pip install .
# 开发模式（代码改动立即生效）
python -m pip install -e .
```

> 自定义环境变量请在 MCP 客户端的 `env` 段里配置（见下），不要提交 `.env` 到仓库。

### 1. Codex 接入配置 (`~/.codex/config.toml`)

在你的 `config.toml` 中添加以下配置：

```toml
[mcp_servers.mimo_vision]
type = "stdio"
command = "mimo-vision-mcp"   # 由 pip install . 安装的入口；也可用 "python" + args 指向 src/mimo_vision_mcp.py
startup_timeout_sec = 120

[mcp_servers.mimo_vision.env]
MIMO_API_KEY = "your-api-key"
MIMO_API_BASE = "https://opencode.ai/zen/go/v1/chat/completions"
MIMO_MODEL = "mimo-v2.5"
```

### 2. Claude Desktop 接入配置 (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "mimo-vision": {
      "command": "mimo-vision-mcp",
      "env": {
        "MIMO_API_KEY": "your-api-key",
        "MIMO_API_BASE": "https://opencode.ai/zen/go/v1/chat/completions",
        "MIMO_MODEL": "mimo-v2.5"
      }
    }
  }
}
```

> 若不想安装，把 `command` 换成 `"python"`、`args` 换成 `["<仓库绝对路径>/src/mimo_vision_mcp.py"]` 即可。

---

## 运行测试 (Testing)

离线协议测试（不需要 API key，CI 使用）：

```powershell
python -m pip install pytest
python -m pytest tests/test_protocol.py -q
```

端到端联调（会真实调用 MiMo API，产生费用）：

```powershell
$env:MIMO_API_KEY="your-api-key"
python tests/test_mcp.py
```

---

## 许可协议 (License)

本项目采用 [MIT License](LICENSE) 授权。
