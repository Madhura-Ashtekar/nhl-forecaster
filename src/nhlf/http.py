"""Polite HTTP: one request at a time per site, a minimum gap between requests, retries."""
import gzip
import logging
import os
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from . import config, util

log = logging.getLogger(__name__)
_last_request: dict[str, float] = {}
RETRY_STATUSES = {429, 500, 502, 503, 504}


class FetchError(Exception):
    def __init__(self, url: str, status: int | None = None, reason: str = ""):
        super().__init__(f"{url} -> {status or 'no response'} {reason}".strip())
        self.url = url
        self.status = status


def _wait_turn(host: str) -> None:
    gap = config.MIN_REQUEST_GAP.get(host, 1.0)
    last = _last_request.get(host)
    if last is not None:
        delay = gap - (time.monotonic() - last)
        if delay > 0:
            time.sleep(delay)
    _last_request[host] = time.monotonic()


def _open(url: str, timeout: float, compressed: bool, extra: dict | None = None):
    headers = {"User-Agent": config.USER_AGENT, **(extra or {})}
    if compressed:
        headers["Accept-Encoding"] = "gzip"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout)


def _with_retries(url: str, retries: int, action):
    host = urlparse(url).netloc
    last_error: FetchError | None = None
    for attempt in range(retries):
        _wait_turn(host)
        try:
            return action()
        except urllib.error.HTTPError as e:
            last_error = FetchError(url, e.code, str(e.reason))
            if e.code not in RETRY_STATUSES:
                raise last_error from None
            wait = e.headers.get("Retry-After") if e.headers else None
            pause = float(wait) if wait and wait.isdigit() else 2 ** (attempt + 1)
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
            last_error = FetchError(url, None, str(getattr(e, "reason", e)))
            pause = 2 ** (attempt + 1)
        if attempt < retries - 1:
            log.warning("retrying in %.0fs: %s", pause, last_error)
            time.sleep(min(pause, 60))
    assert last_error is not None
    raise last_error


def fetch(url: str, *, timeout: float = 30, retries: int = 3) -> bytes:
    """GET a URL and return the body (gzip already undone)."""
    def action():
        with _open(url, timeout, compressed=True) as resp:
            body = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            return body
    return _with_retries(url, retries, action)


def download(url: str, dest: Path, *, timeout: float = 120, retries: int = 3,
             if_modified_since: str | None = None) -> int | None:
    """Stream a URL to a file. Writes to a .part file first, so a half download never looks done.
    With if_modified_since (an HTTP date), returns None without downloading if the file on
    the server hasn't changed since then."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = util.part_path(dest)
    extra = {"If-Modified-Since": if_modified_since} if if_modified_since else {}

    def action():
        size = 0
        with _open(url, timeout, compressed=False, extra=extra) as resp, open(part, "wb") as out:
            while chunk := resp.read(1 << 20):
                out.write(chunk)
                size += len(chunk)
        return size

    try:
        size = _with_retries(url, retries, action)
        os.replace(part, dest)
    except FetchError as e:
        if e.status == 304:
            return None
        raise
    finally:
        part.unlink(missing_ok=True)
    return size
