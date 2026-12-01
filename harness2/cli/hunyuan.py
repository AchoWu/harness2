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

"""Serve an OpenAI-compatible endpoint for a Hunyuan gateway on 127.0.0.1.

The gateway answers chat completions at one fixed URL and authenticates by header, while
OpenCode and the JobBench judge append /chat/completions to a base URL. This proxy accepts
POST <base>/v1/chat/completions, adds `llm-prx-key` and `llm-prx-model` (the request's own
model), and relays the response unchanged, streamed or not. GET /health reports readiness.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from harness2 import config

PATHS = ("/v1/chat/completions", "/chat/completions")
UPSTREAM_TIMEOUT = 900
CHUNK = 65536


def make_server(host: str, port: int, upstream: str, key: str) -> ThreadingHTTPServer:
    """A threaded proxy server bound to (host, port); the caller runs serve_forever()."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.rstrip("/") in ("/health", "/v1/health"):
                self._json(200, {"ok": True})
            else:
                self._json(404, {"error": {"message": f"no route for GET {self.path}"}})

        def do_POST(self):
            if self.path.split("?", 1)[0].rstrip("/") not in PATHS:
                self._json(404, {"error": {"message": f"no route for POST {self.path}"}})
                return
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                model = str(json.loads(body).get("model") or "")
            except (ValueError, AttributeError):
                self._json(400, {"error": {"message": "request body must be a JSON object"}})
                return
            req = urllib.request.Request(
                upstream,
                data=body,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "llm-prx-key": key,
                    "llm-prx-model": model,
                },
            )
            try:
                resp = urllib.request.urlopen(req, timeout=UPSTREAM_TIMEOUT)
            except urllib.error.HTTPError as exc:
                resp = exc
            except (urllib.error.URLError, OSError) as exc:
                self.log_error("gateway unreachable: %s", exc)
                self._json(502, {"error": {"message": f"Hunyuan gateway unreachable: {exc}"}})
                return
            with resp:
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.headers.get("Content-Type", "text/plain"))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    while chunk := resp.read1(CHUNK):
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def _json(self, status: int, payload: dict) -> None:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="127.0.0.1", help="interface to bind")
    p.add_argument("--port", type=int, default=config.HUNYUAN_PORT)
    args = p.parse_args(argv)
    missing = [
        name
        for name, value in (
            ("HARNESS2_HUNYUAN_URL", config.HUNYUAN_URL),
            ("HARNESS2_HUNYUAN_KEY", config.HUNYUAN_KEY),
        )
        if not value
    ]
    if missing:
        p.exit(1, f"Set {' and '.join(missing)} in .env (see docs/HUNYUAN.md)\n")
    server = make_server(args.host, args.port, config.HUNYUAN_URL, config.HUNYUAN_KEY)
    print(
        f"Hunyuan proxy on http://{args.host}:{args.port}/v1 -> {config.HUNYUAN_URL}",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
