"""Read-only Canvas LMS REST client (stdlib only).

Every request is a GET. The bearer token is sent only to the configured
Canvas host: pagination links on another host are refused, and file
downloads carry the token as an unredirected header so a redirect to the
file store never receives it.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

USER_AGENT = "canvas-mcp/0.1 (read-only)"
LINK_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


class CanvasAuthError(Exception):
    """The token was rejected (expired, revoked or missing)."""


class CanvasHTTPError(Exception):
    def __init__(self, status: int, url: str) -> None:
        super().__init__(f"HTTP {status} for {url}")
        self.status = status
        self.url = url


def next_link(header: str | None) -> str | None:
    if not header:
        return None
    match = LINK_NEXT.search(header)
    return match.group(1) if match else None


class CanvasClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 30.0,
        opener: urllib.request.OpenerDirector | None = None,
        sleep: Any = time.sleep,
    ) -> None:
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError(f"Canvas base URL must be https: {base_url!r}")
        if parsed.username is not None:
            raise ValueError("Canvas base URL must not contain credentials")
        self.base = f"https://{parsed.netloc}"
        self.port = parsed.port if parsed.port is not None else 443
        self.host = parsed.hostname
        self.token = token
        self.timeout = timeout
        self.opener = opener or urllib.request.build_opener()
        self.sleep = sleep
        self.requests = 0

    def _url(self, path: str, params: dict[str, Any] | None) -> str:
        url = path if path.startswith("https://") else f"{self.base}/api/v1{path}"
        if params:
            pairs: list[tuple[str, str]] = []
            for key, value in params.items():
                values = value if isinstance(value, list | tuple) else [value]
                pairs.extend((key, str(item)) for item in values)
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(pairs)
        return url

    def _open(self, url: str) -> Any:
        target = urllib.parse.urlsplit(url)
        if (
            target.scheme != "https"
            or target.hostname != self.host
            or target.username is not None
            or (target.port if target.port is not None else 443) != self.port
        ):
            raise ValueError(f"refusing to send the Canvas token to {url}")
        request = urllib.request.Request(url, method="GET")
        request.add_header("User-Agent", USER_AGENT)
        request.add_header("Accept", "application/json")
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        self.requests += 1
        try:
            response = self.opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            error.close()
            if error.code == 401:
                raise CanvasAuthError(f"Canvas rejected the token ({url})") from None
            raise CanvasHTTPError(error.code, url) from None
        remaining = response.headers.get("X-Rate-Limit-Remaining")
        try:
            if remaining is not None and float(remaining) < 100:
                self.sleep(2.0)
        except ValueError:
            pass
        return response

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        with self._open(self._url(path, params)) as response:
            return json.load(response)

    def paginate(
        self, path: str, params: dict[str, Any] | None = None, *, limit: int = 2000
    ) -> Iterator[Any]:
        url: str | None = self._url(path, {"per_page": 100, **(params or {})})
        seen = 0
        while url:
            with self._open(url) as response:
                page = json.load(response)
                url = next_link(response.headers.get("Link"))
            items = page if isinstance(page, list) else [page]
            for item in items:
                yield item
                seen += 1
                if seen >= limit:
                    return

    def download(self, url: str, target: Path, max_bytes: int) -> int:
        """Stream a file download to target; returns the byte count."""
        partial = target.with_name(target.name + ".part")
        target.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        try:
            with self._open(url) as response, partial.open("wb") as out:
                while chunk := response.read(1 << 16):
                    written += len(chunk)
                    if written > max_bytes:
                        raise CanvasHTTPError(413, url)
                    out.write(chunk)
            partial.replace(target)
            return written
        finally:
            partial.unlink(missing_ok=True)
