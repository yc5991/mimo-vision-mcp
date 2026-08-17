#!/usr/bin/env python3
"""Minimal MCP stdio server: local image -> MiMo chat-completions API -> text.

Environment:
  MIMO_API_KEY          required, API key
  MIMO_API_BASE         default https://opencode.ai/zen/go/v1/chat/completions
  MIMO_MODEL            default mimo-v2.5
  MIMO_DEFAULT_PROMPT   default "请详细描述这张图片的内容。"
  MIMO_CURL             default curl.exe

Encoding notes (Windows):
  - The MCP client writes UTF-8 (or ANSI/GBK) JSON to stdin. We read raw bytes
    and decode UTF-8 first, then GBK, so Chinese arguments never become mojibake.
  - All stdout responses are written as UTF-8 bytes, as required by the MCP
    stdio protocol, regardless of the system locale code page.
"""

import base64
import json
import mimetypes
import os
import subprocess
import sys

API_BASE = os.environ.get("MIMO_API_BASE", "https://opencode.ai/zen/go/v1/chat/completions")
API_KEY = os.environ.get("MIMO_API_KEY", "")
MODEL = os.environ.get("MIMO_MODEL", "mimo-v2.5")
DEFAULT_PROMPT = os.environ.get("MIMO_DEFAULT_PROMPT", "请详细描述这张图片的内容。")
CURL = os.environ.get("MIMO_CURL", "curl.exe")

TOOLS = [{
    "name": "mimo_vision",
    "description": "Send a local image to the MiMo vision model and return its description/recognition text.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "image_path": {
                "type": "string",
                "description": "Absolute path to a local image file (png/jpg/webp/gif/bmp)."
            },
            "prompt": {
                "type": "string",
                "description": "Optional instruction; defaults to describing the image."
            },
            "model": {
                "type": "string",
                "description": "Optional model override; defaults to mimo-v2.5."
            }
        },
        "required": ["image_path"]
    }
}]


def send(obj):
    sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def send_error(msg_id, code, message):
    send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


def mime_for(path):
    m = mimetypes.guess_type(path)[0]
    return m or "image/png"


def call_mimo(image_b64, mime, prompt, model):
    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
            ],
        }],
        "max_tokens": 2048,
    }
    body = json.dumps(payload, ensure_ascii=False)
    cmd = [
        CURL, "-sS", "-m", "180",
        "-H", f"Authorization: Bearer {API_KEY}",
        "-H", "Content-Type: application/json",
        "--data-binary", "@-", API_BASE,
    ]
    proc = subprocess.run(cmd, input=body.encode("utf-8", errors="replace"), capture_output=True, timeout=190)
    stdout = proc.stdout.decode("utf-8", "replace")
    if proc.returncode != 0:
        raise RuntimeError(f"curl failed ({proc.returncode}): {proc.stderr.decode('utf-8', 'replace')[:500]}")
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"API returned non-JSON: {stdout[:500]}")
    if isinstance(data, dict) and "error" in data:
        raise RuntimeError(f"API error: {json.dumps(data['error'], ensure_ascii=False)[:500]}")
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError(f"Unexpected API response: {stdout[:500]}")
    return str(text).strip()


def handle_call(msg_id, params):
    name = (params or {}).get("name")
    args = (params or {}).get("arguments") or {}
    if name != "mimo_vision":
        send_error(msg_id, -32602, f"Unknown tool: {name}")
        return
    try:
        image_path = args.get("image_path")
        if not image_path or not os.path.isfile(image_path):
            raise FileNotFoundError(f"image_path does not exist: {image_path}")
        prompt = args.get("prompt") or DEFAULT_PROMPT
        model = args.get("model") or MODEL
        with open(image_path, "rb") as f:
            image_b64 = base64.b64encode(f.read()).decode("ascii")
        text = call_mimo(image_b64, mime_for(image_path), prompt, model)
        send({"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": text}], "isError": False}})
    except Exception as exc:
        send({"jsonrpc": "2.0", "id": msg_id, "result": {
            "content": [{"type": "text", "text": f"MiMo vision failed: {exc}"}],
            "isError": True,
        }})


def decode_line(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("gbk")
        except UnicodeDecodeError:
            return raw.decode("utf-8", errors="replace")


def main():
    for raw in sys.stdin.buffer:
        line = decode_line(raw).strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg_id = msg.get("id")
        method = msg.get("method")
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": msg_id, "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "mimo-vision-mcp", "version": "1.1.0"},
            }})
        elif method == "notifications/initialized":
            continue
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            handle_call(msg_id, msg.get("params"))


if __name__ == "__main__":
    main()
