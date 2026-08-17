import json
import os
import struct
import subprocess
import sys
import tempfile
import zlib

SERVER = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "mimo_vision_mcp.py"))


def make_png(path):
    w = h = 64
    raw = bytearray()
    for _ in range(h):
        raw.append(0)
        for _ in range(w):
            raw += bytes([220, 30, 30, 255])

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw)))
    png += chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


def main():
    if not os.environ.get("MIMO_API_KEY"):
        print("MIMO_API_KEY env var is required")
        return 2

    png_path = os.path.join(tempfile.gettempdir(), "mimo_mcp_test_red.png")
    make_png(png_path)

    env = os.environ.copy()
    env.setdefault("MIMO_API_BASE", "https://opencode.ai/zen/go/v1/chat/completions")
    env.setdefault("MIMO_MODEL", "mimo-v2.5")

    proc = subprocess.Popen(
        [sys.executable, SERVER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )

    def req(obj):
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            err = proc.stderr.read()
            raise RuntimeError("server closed: " + err)
        return json.loads(line)

    r1 = req({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "mimo-test", "version": "1.0"},
        },
    })
    assert r1["result"]["serverInfo"]["name"] == "mimo-vision-mcp", r1

    r2 = req({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert r2["result"]["tools"][0]["name"] == "mimo_vision", r2

    r3 = req({
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {
            "name": "mimo_vision",
            "arguments": {
                "image_path": png_path,
                "prompt": "What color is this image? Answer in one short sentence.",
            },
        },
    })
    print(json.dumps(r3, ensure_ascii=False, indent=2)[:2500])
    assert r3["result"]["isError"] is False, r3
    text = r3["result"]["content"][0]["text"].lower()
    assert "red" in text, "unexpected answer: " + text
    proc.terminate()
    print("MCP TEST PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
