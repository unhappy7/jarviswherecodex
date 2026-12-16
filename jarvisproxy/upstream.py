"""Minimal streaming HTTP client on top of urllib (no third-party deps)."""
from __future__ import annotations

import urllib.error
import urllib.request

CODEX_HEADERS = {
    "originator": "codex_cli_rs",
    "x-app": "cli",
    "user-agent": "codex_cli_rs/0.177.4 (Windows 10; x86_64)",
    "accept-language": "zh-CN,zh;q=0.9,en;q=0.8",
}


class UpstreamResponse:
    """Wrapper that keeps the socket open so SSE chunks can be relayed live."""

    def __init__(self, status: int, headers: dict, raw=None, content: bytes = b""):
        self.status = status
        self.headers = headers
        self._raw = raw
        self._content = content

    @property
    def content(self) -> bytes:
        if self._content:
            return self._content
        return b"".join(self.iter_bytes())

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def iter_bytes(self):
        if self._raw is None:
            yield self._content
            return
        read = getattr(self._raw, "read1", None) or self._raw.read
        while True:
            chunk = read(8192)
            if not chunk:
                break
            yield chunk


def request(url: str, method: str = "GET", body: bytes | None = None,
            headers: dict | None = None, timeout: int = 300) -> UpstreamResponse:
    """Perform one HTTP request. Never raises for HTTP errors, returns the status."""
    req = urllib.request.Request(url, data=body if method == "POST" else None, method=method)
    merged = dict(CODEX_HEADERS)
    merged.update(headers or {})
    for name, value in merged.items():
        req.add_header(name, value)
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        # Do not read the body here: iter_bytes() must relay the live stream.
        return UpstreamResponse(r.status, dict(r.headers), raw=r)
    except urllib.error.HTTPError as e:
        return UpstreamResponse(e.code, dict(e.headers), content=e.read())
