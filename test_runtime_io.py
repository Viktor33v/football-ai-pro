from datetime import datetime, timedelta, timezone
from gzip import compress
from http.client import IncompleteRead
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

import commands
import runtime_io


class Response(BytesIO):
    def __init__(self, data, etag=None, gzip=False):
        body = json.dumps(data).encode()
        super().__init__(compress(body) if gzip else body)
        self.headers = {}
        if etag:
            self.headers["ETag"] = etag
        if gzip:
            self.headers["Content-Encoding"] = "gzip"


class RuntimeIOTests(TestCase):
    def setUp(self):
        self.traffic = runtime_io.Traffic()
        self.cache = runtime_io.PublishedCache(self.traffic)

    def test_ttl_etag_gzip_and_body_counters(self):
        url = "https://example.invalid/snapshot"
        response = Response({"valid": True}, '"abc"', gzip=True)
        size = len(response.getvalue())
        unchanged = HTTPError(url, 304, "unchanged", {}, BytesIO())
        check = lambda data, previous: None
        with (patch("runtime_io.monotonic", return_value=100) as clock,
              patch("commands.urlopen", side_effect=[response, unchanged]) as read):
            self.assertEqual(self.cache.get(url, read, 120, check), {"valid": True})
            clock.return_value = 219
            self.cache.get(url, read, 120, check)
            self.assertEqual(read.call_count, 1)
            clock.return_value = 220
            self.assertEqual(self.cache.get(url, read, 120, check), {"valid": True})
            self.assertEqual(read.call_args.args[0].get_header("If-none-match"), '"abc"')
        self.assertEqual((self.traffic.requests, self.traffic.received, self.traffic.sent), (2, size, 0))

    def test_errors_are_backed_off_and_only_rate_limit_defers_other_files(self):
        other = "https://example.invalid/other"
        url = "https://example.invalid/snapshot"
        check = lambda data, previous: None
        limited = HTTPError(other, 429, "limit", {"Retry-After": "150"}, BytesIO())
        with (patch("runtime_io.monotonic", return_value=100) as clock,
              patch("commands.urlopen", side_effect=[Response({"live": True}), IncompleteRead(b"x"),
                                                   limited, Response({"live": False})]) as read):
            self.cache.get(url, read, 120, check)
            clock.return_value = 220
            self.assertEqual(self.cache.get(url, read, 120, check), {"live": True})
            self.assertEqual(self.cache.get(url, read, 120, check), {"live": True})
            self.assertEqual(read.call_count, 2)
            self.assertIsNone(self.cache.get(other, read, 120, check))
            clock.return_value = 369
            self.cache.get(url, read, 120, check)
            self.assertEqual(read.call_count, 3)
            clock.return_value = 370
            self.assertEqual(self.cache.get(url, read, 120, check), {"live": False})

    def test_demo_and_status_share_one_download_and_local_fallback_remains_available(self):
        data = {"status": {"leagues": {}}}
        with (patch.dict("os.environ", TELEGRAM_CONTINUOUS="1"),
              patch.object(commands, "published_cache", self.cache),
              patch.object(commands, "urlopen", side_effect=[Response(data), TimeoutError()]) as read,
              patch.object(commands, "local_load", return_value={"teams": []})):
            self.assertEqual(commands.load(commands.DEMO_STATUS, {}), data["status"])
            self.assertEqual(commands.load(commands.DEMO_JOURNAL, {}), data)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(commands.load("state/form.json", {}), {"teams": []})
            self.assertEqual(commands.load("state/form.json", {}), {"teams": []})
            self.assertEqual(read.call_count, 2)

    def test_older_or_malformed_snapshot_does_not_replace_valid_publication(self):
        now = datetime.now(timezone.utc)
        good = {"created": now.isoformat(), "rows": []}
        old = {"created": (now-timedelta(days=2)).isoformat(), "rows": []}
        with (patch.dict("os.environ", TELEGRAM_CONTINUOUS="1"),
              patch("runtime_io.monotonic", return_value=100) as clock,
              patch.object(commands, "published_cache", self.cache),
              patch.object(commands, "urlopen", side_effect=[Response(good), Response(old),
                                                           Response(dict(good, rows=[0]))])):
            for instant in (100, 220, 250):
                clock.return_value = instant
                self.assertEqual(commands.load(commands.SNAPSHOT, {})["created"], good["created"])

    def test_idle_polling_uses_one_long_poll(self):
        with (patch.dict("os.environ", TELEGRAM_CHAT_ID="7", TELEGRAM_DIAGNOSTIC="0"),
              patch.object(commands, "telegram", return_value=[]) as telegram):
            commands.run(continuous=True)
        telegram.assert_called_once_with("getUpdates", timeout=20, limit=100, allowed_updates=["message"])

    def test_status_includes_local_telemetry_without_a_snapshot(self):
        with (patch.object(commands, "load", return_value={}),
              patch("runtime_io.Path.read_text", side_effect=PermissionError)):
            output = commands.status_report()
        self.assertIn("Память процесса: недоступна", output)
        self.assertIn("сутки UTC", output)
        self.assertIn("панели FadeHost", output)

    def test_compressed_response_is_bounded_after_decompression(self):
        response = Response({"data": "A" * 1024}, gzip=True)
        with patch("runtime_io.MAX_BODY", 128):
            with self.assertRaisesRegex(ValueError, "Expanded response"):
                self.traffic.read_json(response)
