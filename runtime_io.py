"""Bounded I/O for the long-running Telegram process."""
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from gzip import GzipFile
from http.client import HTTPException
from io import BytesIO
import json
from pathlib import Path
from time import monotonic
from urllib.error import HTTPError
from urllib.request import Request
from zlib import error as ZlibError

MAX_BODY = 4 * 1024**2
MAX_CACHE = 5 * 1024**2
NETWORK_ERRORS = (OSError, HTTPException, EOFError, ValueError, ZlibError)


class Traffic:
    def __init__(self):
        self.day = None
        self.received = self.sent = self.requests = 0
        self.by_source = {}

    def roll(self):
        day = datetime.now(timezone.utc).date()
        if day != self.day:
            self.day = day
            self.received = self.sent = self.requests = 0
            self.by_source.clear()

    def start(self, body, source="external"):
        self.roll()
        self.requests += 1
        self.by_source[source] = self.by_source.get(source, 0) + 1
        self.sent += len(body or b"")

    def read_json(self, response):
        body = response.read(MAX_BODY + 1)
        self.roll()
        self.received += len(body)
        if len(body) > MAX_BODY:
            raise ValueError("HTTP response exceeds size limit")
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            with GzipFile(fileobj=BytesIO(body)) as compressed:
                body = compressed.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise ValueError("Expanded response exceeds size limit")
        return json.loads(body), len(body)

    def status_lines(self):
        self.roll()
        try:
            rss = next(int(line.split()[1]) for line in Path("/proc/self/status").read_text().splitlines()
                       if line.startswith("VmRSS:"))
            memory = f"{rss / 1024:.1f} МиБ RSS"
        except (OSError, ValueError, IndexError, StopIteration):
            memory = "недоступна"
        return [
            f"Память процесса: {memory}.",
            f"HTTP этого процесса за текущие сутки UTC: {self.requests} запросов, "
            f"получено {self.received / 10**6:.2f} МБ, отправлено {self.sent / 10**6:.2f} МБ.",
            f"По источникам: Telegram {self.by_source.get('telegram', 0)}, "
            f"GitHub {self.by_source.get('github', 0)}, внешние API {self.by_source.get('external', 0)}.",
            "Счётчик тел запросов и ответов обнуляется при перезапуске. "
            "Общий трафик и лимит сверяйте в панели FadeHost.",
        ]


@dataclass
class Entry:
    data: dict
    size: int
    etag: str | None


class PublishedCache:
    def __init__(self, traffic):
        self.traffic = traffic
        self.entries = OrderedDict()
        self.next_check = {}
        self.failures = {}
        self.cooldown = 0.

    def get(self, url, opener, ttl, validate):
        now = monotonic()
        entry = self.entries.get(url)
        if entry:
            self.entries.move_to_end(url)
        if now < max(self.next_check.get(url, 0), self.cooldown):
            return entry.data if entry else None

        headers = {"Accept-Encoding": "gzip"}
        if entry and entry.etag:
            headers["If-None-Match"] = entry.etag
        self.traffic.start(None, "github")
        try:
            with opener(Request(url, headers=headers), timeout=8) as response:
                data, size = self.traffic.read_json(response)
                validate(data, entry.data if entry else None)
                etag = response.headers.get("ETag")
            self.entries[url] = Entry(data, size, etag)
            self.entries.move_to_end(url)
            while sum(item.size for item in self.entries.values()) > MAX_CACHE:
                evicted, _ = self.entries.popitem(last=False)
                self.next_check.pop(evicted, None)
        except HTTPError as error:
            try:
                if error.code != 304 or not entry:
                    delay = self.defer(url)
                    if error.code == 429:
                        retry = (error.headers or {}).get("Retry-After", "")
                        if retry.isascii() and retry.isdigit() and len(retry) <= 8:
                            delay = max(delay, min(86400, int(retry)))
                        self.cooldown = monotonic() + delay
                    return entry.data if entry else None
                data = entry.data
            finally:
                error.close()
        except NETWORK_ERRORS:
            self.defer(url)
            return entry.data if entry else None
        self.failures.pop(url, None)
        self.next_check[url] = monotonic() + ttl
        return data

    def defer(self, url):
        count = min(5, self.failures.get(url, 0) + 1)
        self.failures[url] = count
        delay = 30 * 2**(count - 1)
        self.next_check[url] = monotonic() + delay
        return delay
