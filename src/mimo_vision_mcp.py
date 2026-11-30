#!/usr/bin/env python3
"""Minimal MCP stdio server: local image -> MiMo chat-completions API -> text.

Environment:
  MIMO_API_KEY          required, API key
  MIMO_API_BASE         default https://opencode.ai/zen/go/v1/chat/completions
  MIMO_MODEL            default mimo-v2.5
  MIMO_DEFAULT_PROMPT   default "请详细描述这张图片的内容。"
  MIMO_CURL             default curl (Windows resolves curl -> curl.exe)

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

try:  # single source of truth for the version: the installed package metadata
    from importlib.metadata import version as _pkg_version

    SERVER_VERSION = _pkg_version("mimo-vision-mcp")
except Exception:  # not installed (e.g. running straight from a checkout)
    SERVER_VERSION = "1.1.0"

API_BASE = os.environ.get("MIMO_API_BASE", "https://opencode.ai/zen/go/v1/chat/completions")
API_KEY = os.environ.get("MIMO_API_KEY", "")
MODEL = os.environ.get("MIMO_MODEL", "mimo-v2.5")
DEFAULT_PROMPT = os.environ.get("MIMO_DEFAULT_PROMPT", "请详细描述这张图片的内容。")
CURL = os.environ.get("MIMO_CURL", "curl")

# Image hardening: only real images may leave the machine. The extension
# whitelist and the hard size ceiling are re-checked after resolving links.
ALLOWED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB

TOOLS = [{
    "name": "mimo_vision",
    "description": "Send a local image to the MiMo vision model and return its description/recognition text.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "image_path": {
                "type": "string",
                "description": "Absolute path to a local image file (png/jpg/jpeg/webp, max 10 MB)."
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


def resolve_image_path(image_path):
    """Validate image_path and return the resolved real path.

    Rejects non-image extensions, symlinks and oversized files *before* any
    bytes are read, so a rejected path is never base64-encoded or uploaded.
    The real path is re-validated after resolution: a link (or any other
    indirection) must not smuggle a different kind of file past the checks.
    """
    if not isinstance(image_path, str) or not image_path.strip():
        raise ValueError("image_path must be a non-empty string")
    requested = os.path.abspath(os.path.expanduser(image_path))
    ext = os.path.splitext(requested)[1].lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        raise ValueError(
            f"image_path rejected: extension '{ext or '(none)'}' is not allowed "
            f"(allowed: {', '.join(sorted(ALLOWED_IMAGE_EXTS))})"
        )
    if os.path.islink(requested):
        raise ValueError("image_path rejected: symbolic links are not allowed")
    real = os.path.realpath(requested)
    real_ext = os.path.splitext(real)[1].lower()
    if real_ext not in ALLOWED_IMAGE_EXTS:
        raise ValueError(
            "image_path rejected: resolved target is not an allowed image "
            f"(resolved: {real})"
        )
    if not os.path.isfile(real):
        raise FileNotFoundError(f"image_path does not exist: {image_path}")
    size = os.path.getsize(real)
    if size > MAX_IMAGE_BYTES:
        raise ValueError(
            f"image_path rejected: file is {size} bytes, over the "
            f"{MAX_IMAGE_BYTES // (1024 * 1024)} MB limit"
        )
    return real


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
        real_path = resolve_image_path(image_path)
        prompt = args.get("prompt") or DEFAULT_PROMPT
        model = args.get("model") or MODEL
        with open(real_path, "rb") as f:
            image_b64 = base64.b64encode(f.read()).decode("ascii")
        text = call_mimo(image_b64, mime_for(real_path), prompt, model)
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
    if not API_KEY:
        # stderr is the MCP-sanctioned log channel; stdout must stay pure JSON-RPC.
        print("mimo-vision-mcp: MIMO_API_KEY is not set; tools/call will fail with 401", file=sys.stderr)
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
                "serverInfo": {"name": "mimo-vision-mcp", "version": SERVER_VERSION},
            }})
        elif method == "notifications/initialized":
            continue
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            handle_call(msg_id, msg.get("params"))
        elif msg_id is not None:
            # JSON-RPC 2.0 requires -32601 for unknown methods; staying silent
            # makes strict clients (Codex / Claude Desktop) hang until timeout.
            send_error(msg_id, -32601, f"Method not found: {method}")


if __name__ == "__main__":
    main()
