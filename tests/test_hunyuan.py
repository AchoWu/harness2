# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The Hunyuan route: OpenCode provider wiring and the header-adding proxy."""

import json
import os
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from harness2 import config
from harness2.cli import hunyuan

ROOT = Path(__file__).resolve().parents[1]

SSE = [
    b'data: {"choices":[{"index":0,"delta":{"content":"hel"}}]}\n\n',
    b'data: {"choices":[{"index":0,"delta":{"content":"lo"}}]}\n\n',
    b"data: [DONE]\n\n",
]


class FakeGateway(BaseHTTPRequestHandler):
    """Records each request and answers with the class-level canned response."""

    seen: list = []
    status = 200
    content_type = "text/event-stream"
    chunks = SSE

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        type(self).seen.append((self.path, dict(self.headers), body))
        self.send_response(self.status)
        self.send_header("Content-Type", self.content_type)
        self.end_headers()
        for chunk in self.chunks:
            self.wfile.write(chunk)
            self.wfile.flush()

    def log_message(self, *args):
        pass


def _serve(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


class HunyuanConfigTests(unittest.TestCase):
    def test_provider_block_points_hunyuan_models_at_the_proxy(self):
        with (
            patch.object(config, "SOLVER_MODEL_OC", "hunyuan/hy4-flash"),
            patch.object(config, "IMPROVER_MODEL", "google-vertex/gemini-test"),
        ):
            models = config.hunyuan_models()
        self.assertEqual(models, ["hy4-flash"])
        provider = config.hunyuan_opencode_config(models)["provider"]["hunyuan"]
        self.assertEqual(provider["npm"], "@ai-sdk/openai-compatible")
        self.assertEqual(provider["options"]["baseURL"], config.HUNYUAN_BASE_URL)
        model = provider["models"]["hy4-flash"]
        self.assertTrue(model["tool_call"])
        self.assertEqual(
            model["limit"], {"context": config.HUNYUAN_CONTEXT, "output": config.HUNYUAN_OUTPUT}
        )

    def test_no_hunyuan_model_means_no_provider(self):
        with (
            patch.object(config, "SOLVER_MODEL_OC", "google-vertex/gemini-test"),
            patch.object(config, "IMPROVER_MODEL", "google-vertex/gemini-test"),
        ):
            self.assertEqual(config.hunyuan_models(), [])

    def test_config_import_exports_the_provider_to_child_processes(self):
        env = {k: v for k, v in os.environ.items() if k in {"PATH", "SYSTEMROOT", "TMPDIR"}}
        env.update(
            HARNESS2_SOLVER_MODEL="hunyuan/hy4-flash",
            HARNESS2_IMPROVER_MODEL="hunyuan/hy4-pro",
            HARNESS2_HUNYUAN_PORT="9911",
            PYTHONDONTWRITEBYTECODE="1",
        )
        out = subprocess.run(
            [
                sys.executable,
                "-c",
                "import os; from harness2 import config; "
                "print(os.environ['OPENCODE_CONFIG_CONTENT'])",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        provider = json.loads(out)["provider"]["hunyuan"]
        self.assertEqual(provider["options"]["baseURL"], "http://127.0.0.1:9911/v1")
        self.assertEqual(sorted(provider["models"]), ["hy4-flash", "hy4-pro"])

    def test_gateway_key_never_reaches_agents(self):
        self.assertNotIn(
            "HARNESS2_HUNYUAN_KEY", config.scrub_env({"HARNESS2_HUNYUAN_KEY": "secret"})
        )


class HunyuanProxyTests(unittest.TestCase):
    def setUp(self):
        FakeGateway.seen = []
        FakeGateway.status = 200
        FakeGateway.content_type = "text/event-stream"
        FakeGateway.chunks = SSE
        self.gateway = _serve(ThreadingHTTPServer(("127.0.0.1", 0), FakeGateway))
        self.addCleanup(self.gateway.server_close)
        self.addCleanup(self.gateway.shutdown)
        upstream = f"http://127.0.0.1:{self.gateway.server_address[1]}/api/gpt/chain/mrc"
        self.proxy = _serve(hunyuan.make_server("127.0.0.1", 0, upstream, "gateway-key"))
        self.addCleanup(self.proxy.server_close)
        self.addCleanup(self.proxy.shutdown)
        self.base = f"http://127.0.0.1:{self.proxy.server_address[1]}"

    def post(self, path, payload):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer local"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_stream_is_relayed_with_gateway_headers(self):
        payload = {"model": "hy4-flash", "stream": True, "messages": []}
        status, body = self.post("/v1/chat/completions", payload)
        self.assertEqual(status, 200)
        self.assertEqual(body, b"".join(SSE))
        path, headers, sent = FakeGateway.seen[0]
        self.assertEqual(path, "/api/gpt/chain/mrc")
        headers = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(headers["llm-prx-key"], "gateway-key")
        self.assertEqual(headers["llm-prx-model"], "hy4-flash")
        self.assertNotIn("authorization", headers)
        self.assertEqual(json.loads(sent), payload)

    def test_gateway_errors_keep_their_status_and_body(self):
        FakeGateway.status = 429
        FakeGateway.content_type = "application/json"
        FakeGateway.chunks = [b'{"error":{"message":"rate limited"}}']
        status, body = self.post("/chat/completions", {"model": "hy4-flash", "messages": []})
        self.assertEqual(status, 429)
        self.assertEqual(json.loads(body)["error"]["message"], "rate limited")

    def test_health_unknown_routes_and_unreachable_gateway(self):
        with urllib.request.urlopen(self.base + "/health", timeout=10) as r:
            self.assertEqual(json.load(r), {"ok": True})
        self.assertEqual(self.post("/v1/embeddings", {"model": "x"})[0], 404)
        self.gateway.shutdown()
        self.gateway.server_close()
        status, body = self.post("/v1/chat/completions", {"model": "hy4-flash"})
        self.assertEqual(status, 502)
        self.assertIn("unreachable", json.loads(body)["error"]["message"])


if __name__ == "__main__":
    unittest.main()
