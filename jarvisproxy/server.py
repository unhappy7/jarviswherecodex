"""HTTP server: OpenAI-compatible proxy in front of jarvisai.to.

Routes:
  GET  /                     -> redirect to the web UI
  GET  /ui                   -> web UI (keys management)
  GET  /health               -> liveness
  GET  /v1/models            -> model list from upstream
  GET  /api/stats            -> pool stats for the UI
  GET  /api/keys             -> keys list (masked)
  GET  /api/logs             -> recent request log
  POST /api/keys             -> {"keys": ["sk-...", ...], "label": ""}
  POST /api/keys/{id}/toggle
  POST /api/keys/{id}/clear-cooldown
  POST /api/keys/{id}/delete
  POST /v1/chat/completions   -> converted to /v1/responses upstream
  POST /v1/responses         -> relayed as-is
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .convert import ChatStream, aggregate_stream, chat_to_responses, iter_events
from .pool import KeyPool
from .upstream import request as upstream_request

log = logging.getLogger("jarvisproxy")

RETRYABLE = {401, 402, 403, 408, 425, 429, 500, 502, 503, 504, 520, 522, 524}
DEFAULT_UPSTREAM = "https://jarvisai.to/v1"
UI_FILE = Path(__file__).resolve().parent / "static" / "index.html"


def mask(key: str) -> str:
    return key[:8] + "…" + key[-4:] if len(key) > 14 else key[:6] + "…"


class Settings:
    upstream: str = DEFAULT_UPSTREAM
    max_attempts: int = 5
    pool: KeyPool
    version: str = "1.0.0"


def _headers(api_key: str, stream: bool) -> dict:
    return {
        "authorization": f"Bearer {api_key}",
        "content-type": "application/json",
        "accept": "text/event-stream" if stream else "application/json",
    }


def _open(settings: Settings, body: bytes, path: str = "/responses"):
    """Try pool keys until one returns a non-retryable status."""
    errors: list[str] = []
    for _ in range(settings.max_attempts):
        row = settings.pool.next_key()
        if row is None:
            return None, None, errors
        resp = upstream_request(settings.upstream + path, "POST", body, _headers(row["key"], True))
        settings.pool.mark_status(row["id"], resp.status)
        if resp.status in RETRYABLE:
            cooldown = 120 if resp.status == 429 else 45
            settings.pool.penalize(row["id"], cooldown, resp.status)
            errors.append(f"key#{row['id']}: HTTP {resp.status}")
            continue
        return resp, row, errors
    return None, None, errors


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    settings: Settings

    def log_message(self, fmt, *args):
        log.debug("%s - %s", self.address_string(), fmt % args)

    # ------------------------------------------------------------------ utils
    def _json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> bytes:
        n = int(self.headers.get("content-length") or 0)
        return self.rfile.read(n) if n else b""

    def _json_body(self) -> dict:
        try:
            return json.loads(self._body() or b"{}")
        except json.JSONDecodeError:
            return {}

    # ------------------------------------------------------------------ GET
    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        pool = self.settings.pool
        if path in ("/", "/ui"):
            html = UI_FILE.read_bytes()
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        if path in ("/health", "/healthz"):
            self._json(200, {"ok": True, "version": self.settings.version, **pool.stats()})
            return
        if path == "/api/stats":
            self._json(200, {**pool.stats(), "upstream": self.settings.upstream})
            return
        if path == "/api/keys":
            rows = [{"id": r["id"], "key": mask(r["key"]), "label": r["label"],
                     "enabled": bool(r["enabled"]), "cooling": r["cooldown_until"] > time.time(),
                     "requests": r["requests"], "last_status": r["last_status"]} for r in pool.all()]
            self._json(200, {"keys": rows})
            return
        if path == "/api/logs":
            rows = [{"ts": r["ts"], "path": r["path"], "model": r["model"],
                     "key": mask(r["key_value"] or ""), "status": r["status"], "ms": r["ms"]}
                    for r in pool.recent_logs()]
            self._json(200, {"logs": rows})
            return
        if path.rstrip("/").endswith("/models"):
            row = pool.next_key()
            if row is None:
                self._json(503, {"error": {"message": "key pool is empty", "type": "pool_exhausted"}})
                return
            resp = upstream_request(self.settings.upstream + "/models", "GET", None, _headers(row["key"], False))
            self.send_response(resp.status)
            self.send_header("content-type", resp.headers.get("content-type", "application/json"))
            data = resp.content
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._json(404, {"error": {"message": "not found", "type": "not_found"}})

    # ------------------------------------------------------------------ POST
    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        pool = self.settings.pool
        m = re.fullmatch(r"/api/keys/(\d+)/(toggle|clear-cooldown|delete)", path)
        if m:
            key_id, action = int(m.group(1)), m.group(2)
            if action == "toggle":
                pool.toggle(key_id)
            elif action == "clear-cooldown":
                pool.clear_cooldown(key_id)
            else:
                pool.delete(key_id)
            self._json(200, {"ok": True})
            return
        if path == "/api/keys":
            body = self._json_body()
            raw = body.get("keys")
            if isinstance(raw, str):
                raw = re.split(r"[\s,;]+", raw)
            added = pool.add([k for k in (raw or []) if isinstance(k, str)], body.get("label") or "")
            self._json(200, {"added": added})
            return

        raw = self._body()
        if path == "/v1/chat/completions":
            self._chat(raw)
        elif path == "/v1/responses":
            self._responses(raw)
        else:
            self._json(404, {"error": {"message": f"unsupported path {path}", "type": "not_found"}})

    # ------------------------------------------------------------------ proxy
    def _responses(self, raw: bytes) -> None:
        t0 = time.time()
        resp, row, errors = _open(self.settings, raw)
        if resp is None:
            self.settings.pool.log_request("/v1/responses", "", None, 503, int((time.time() - t0) * 1000))
            self._json(503, {"error": {"message": "all keys failed: " + " | ".join(errors[-3:]),
                                      "type": "upstream_failed"}})
            return
        self.send_response(resp.status)
        self.send_header("content-type", resp.headers.get("content-type", "text/event-stream"))
        self.send_header("connection", "close")
        self.end_headers()
        try:
            for chunk in resp.iter_bytes():
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            self.settings.pool.log_request("/v1/responses", "", row["id"], resp.status,
                                           int((time.time() - t0) * 1000))

    def _chat(self, raw: bytes) -> None:
        t0 = time.time()
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._json(400, {"error": {"message": "invalid JSON", "type": "invalid_request_error"}})
            return
        model = body.get("model") or "gpt-6.1-sol"
        want_stream = bool(body.get("stream"))
        upstream_body = json.dumps(chat_to_responses(body), ensure_ascii=False).encode()
        resp, row, errors = _open(self.settings, upstream_body)
        if resp is None:
            self.settings.pool.log_request("/v1/chat/completions", model, None, 503,
                                           int((time.time() - t0) * 1000))
            self._json(503, {"error": {"message": "all keys failed: " + " | ".join(errors[-3:]),
                                      "type": "upstream_failed"}})
            return
        if resp.status >= 400:
            data = resp.content
            self.settings.pool.log_request("/v1/chat/completions", model, row["id"], resp.status,
                                           int((time.time() - t0) * 1000))
            self.send_response(resp.status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if not want_stream:
            result = aggregate_stream(resp.iter_bytes(), model)
            self.settings.pool.log_request("/v1/chat/completions", model, row["id"], resp.status,
                                           int((time.time() - t0) * 1000))
            self._json(200, result)
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("connection", "close")
        self.end_headers()
        conv = ChatStream(model)
        try:
            for evt in iter_events(resp.iter_bytes()):
                for chunk in conv.handle_event(evt):
                    self.wfile.write(chunk.encode())
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            self.settings.pool.log_request("/v1/chat/completions", model, row["id"], resp.status,
                                           int((time.time() - t0) * 1000))


def build_server(host: str, port: int, db: Path, upstream: str) -> ThreadingHTTPServer:
    settings = Settings()
    settings.pool = KeyPool(db)
    settings.upstream = upstream.rstrip("/")
    Handler.settings = settings
    return ThreadingHTTPServer((host, port), Handler)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Jarvis Proxy: OpenAI-compatible gateway for jarvisai.to")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8799)
    ap.add_argument("--db", default=str(Path(__file__).resolve().parents[1] / "data" / "keys.sqlite3"))
    ap.add_argument("--upstream", default=DEFAULT_UPSTREAM, help="jarvisai.to OpenAI base URL")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    srv = build_server(args.host, args.port, Path(args.db), args.upstream)
    stats = Handler.settings.pool.stats()
    log.info("Jarvis Proxy v%s on http://%s:%d  upstream=%s  keys=%d",
             Settings.version, args.host, args.port, args.upstream, stats["total"])
    log.info("web UI: http://%s:%d/ui", args.host, args.port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
