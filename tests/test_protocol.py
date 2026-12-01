"""Offline protocol tests for the MCP stdio server (no network, no API key).

These complement tests/test_mcp.py, which needs a real MIMO_API_KEY and a live
endpoint. Everything here runs against a fake MIMO_API_BASE on localhost, so CI
can verify the JSON-RPC / MCP wiring without spending API credits.
"""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SERVER = os.path.join(ROOT, "src", "mimo_vision_mcp.py")


def _version_from_pyproject():
    with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
        for line in f:
            if line.startswith("version"):
                return line.split('"')[1]
    raise AssertionError("version not found in pyproject.toml")


class _FakeAPI(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(n))
        _FakeAPI.calls.append(payload)
        body = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture()
def fake_api():
    srv = HTTPServer(("127.0.0.1", 0), _FakeAPI)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _FakeAPI.calls = []
    yield f"http://127.0.0.1:{srv.server_port}/v1/chat/completions"
    srv.shutdown()


def run_server(requests, api_base, extra_env=None):
    env = os.environ.copy()
    for key in ("VISION_API_URL", "VISION_API_KEY", "VISION_MODEL", "VISION_IMAGE_URL_HOSTS", "MIMO_MODEL"):
        env.pop(key, None)
    env.update({"MIMO_API_KEY": "sk-offline-test", "MIMO_API_BASE": api_base, "MIMO_CURL": "curl"})
    env.update(extra_env or {})
    payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n"
    proc = subprocess.run([sys.executable, SERVER], input=payload.encode("utf-8"),
                          capture_output=True, timeout=120, env=env)
    raw = proc.stdout
    lines = [json.loads(l) for l in raw.decode("utf-8").splitlines() if l.strip()]
    return proc, raw, {m.get("id"): m for m in lines if "id" in m}


def test_stdout_is_plain_utf8_json():
    proc, raw, _ = run_server([{"jsonrpc": "2.0", "id": 1, "method": "ping"}], "http://127.0.0.1:1/x")
    assert proc.returncode == 0
    assert not raw.startswith(b"\xef\xbb\xbf"), "stdout must not carry a UTF-8 BOM"
    raw.decode("utf-8")  # must not raise


def test_initialize_advertises_tools_and_matching_version():
    _, _, by_id = run_server(
        [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}],
        "http://127.0.0.1:1/x",
    )
    result = by_id[1]["result"]
    assert result["capabilities"]["tools"] == {"listChanged": False}
    assert result["serverInfo"]["name"] == "mimo-vision-mcp"
    assert result["serverInfo"]["version"] == _version_from_pyproject()


def test_tools_list_exposes_mimo_vision_schema():
    _, _, by_id = run_server([{"jsonrpc": "2.0", "id": 2, "method": "tools/list"}], "http://127.0.0.1:1/x")
    tools = by_id[2]["result"]["tools"]
    assert [t["name"] for t in tools] == ["mimo_vision"]
    assert {"image_path", "image_paths", "image_urls"} <= tools[0]["inputSchema"]["properties"].keys()


def test_unknown_method_returns_jsonrpc_error_not_silence():
    _, _, by_id = run_server([{"jsonrpc": "2.0", "id": 3, "method": "resources/list"}], "http://127.0.0.1:1/x")
    assert 3 in by_id, "server must answer every request carrying an id"
    assert by_id[3]["error"]["code"] == -32601


def test_missing_image_reports_tool_error():
    _, _, by_id = run_server([{
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "mimo_vision", "arguments": {"image_path": os.path.join(ROOT, "nope.png")}},
    }], "http://127.0.0.1:1/x")
    assert by_id[4]["result"]["isError"] is True
    assert "does not exist" in by_id[4]["result"]["content"][0]["text"]


def test_tool_call_round_trip_against_fake_api(fake_api, tmp_path):
    img = tmp_path / "tiny.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    _, _, by_id = run_server([{
        "jsonrpc": "2.0", "id": 5, "method": "tools/call",
        "params": {"name": "mimo_vision", "arguments": {"image_path": str(img), "prompt": "颜色?"}},
    }], fake_api)
    assert by_id[5]["result"]["isError"] is False
    assert by_id[5]["result"]["content"][0]["text"] == "ok"
    sent = _FakeAPI.calls[0]
    assert sent["model"] == "mimo-v2.5"
    assert sent["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_compare_local_and_remote_images_with_provider_override(fake_api, tmp_path):
    image = tmp_path / "first.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    _, _, by_id = run_server([{
        "jsonrpc": "2.0", "id": 10, "method": "tools/call",
        "params": {"name": "mimo_vision", "arguments": {
            "image_paths": [str(image)],
            "image_urls": ["https://images.example.com/second.png"],
            "prompt": "Compare the two images",
        }},
    }], "http://127.0.0.1:1/x", {
        "VISION_API_URL": fake_api, "VISION_API_KEY": "",
        "VISION_MODEL": "local-vision", "VISION_IMAGE_URL_HOSTS": "images.example.com",
    })
    assert by_id[10]["result"]["isError"] is False
    sent = _FakeAPI.calls[0]
    assert sent["model"] == "local-vision"
    content = sent["messages"][0]["content"]
    assert content[0]["text"] == "Compare the two images"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert content[2]["image_url"]["url"] == "https://images.example.com/second.png"


def test_unconfigured_image_host_is_rejected(fake_api):
    _, _, by_id = run_server([{
        "jsonrpc": "2.0", "id": 11, "method": "tools/call",
        "params": {"name": "mimo_vision", "arguments": {
            "image_urls": ["https://images.example.com/example.png"],
        }},
    }], fake_api)
    assert by_id[11]["result"]["isError"] is True
    assert _FakeAPI.calls == []


def test_rejects_disallowed_extension_without_upload(fake_api, tmp_path):
    secret = tmp_path / "probe_secret.txt"
    secret.write_text("TOPSECRET-1234567890", encoding="utf-8")
    _, _, by_id = run_server([{
        "jsonrpc": "2.0", "id": 6, "method": "tools/call",
        "params": {"name": "mimo_vision", "arguments": {"image_path": str(secret)}},
    }], fake_api)
    result = by_id[6]["result"]
    assert result["isError"] is True
    assert "not allowed" in result["content"][0]["text"]
    assert _FakeAPI.calls == [], "a rejected path must never reach the API"


def test_rejects_oversized_image_without_upload(fake_api, tmp_path):
    big = tmp_path / "huge.png"
    with open(big, "wb") as f:
        f.truncate(10 * 1024 * 1024 + 1)  # one byte past the 10 MB ceiling
    _, _, by_id = run_server([{
        "jsonrpc": "2.0", "id": 7, "method": "tools/call",
        "params": {"name": "mimo_vision", "arguments": {"image_path": str(big)}},
    }], fake_api)
    result = by_id[7]["result"]
    assert result["isError"] is True
    assert "10 MB limit" in result["content"][0]["text"]
    assert _FakeAPI.calls == [], "an oversized file must never reach the API"


def test_rejects_symlink_and_escaping_realpath(tmp_path, monkeypatch):
    """Links and resolved paths are re-checked before any upload.

    Creating a real symlink needs privileges on this Windows host (WinError
    1314), so the OS-reported link and resolution results are stubbed while the
    validation branches under test stay real.
    """
    sys.path.insert(0, os.path.join(ROOT, "src"))
    import mimo_vision_mcp as server

    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET-1234567890", encoding="utf-8")
    decoy = tmp_path / "decoy.png"
    decoy.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    sent = []
    uploaded = []
    monkeypatch.setattr(server, "send", sent.append)
    monkeypatch.setattr(server, "call_mimo", lambda *a, **k: uploaded.append(a) or "unexpected")

    def call(msg_id, path):
        sent.clear()
        server.handle_call(msg_id, {"name": "mimo_vision", "arguments": {"image_path": str(path)}})
        assert sent, "server must answer every tool call"
        return sent[-1]["result"]

    # 1) a .png symlink pointing at a non-image file is rejected as a link
    with monkeypatch.context() as m:
        real_islink = os.path.islink
        m.setattr(os.path, "islink", lambda p: os.path.abspath(p) == str(decoy) or real_islink(p))
        result = call(8, decoy)
    assert result["isError"] is True
    assert "symbolic link" in result["content"][0]["text"]
    assert uploaded == []

    # 2) even if the path is not flagged as a link, the realpath re-check
    #    rejects a target whose extension is outside the whitelist
    with monkeypatch.context() as m:
        real_realpath = os.path.realpath
        m.setattr(os.path, "realpath",
                  lambda p: str(secret) if os.path.abspath(p) == str(decoy) else real_realpath(p))
        result = call(9, decoy)
    assert result["isError"] is True
    assert "resolved target" in result["content"][0]["text"]
    assert uploaded == []
