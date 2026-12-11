"""Unit tests for shared webhook validation, HMAC signing, delivery retries, history, and logging."""
from __future__ import annotations

import http.client
import io
import json
import stat
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import UUID

from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import configure_logging
from telegram_user_mcp.infrastructure.webhooks import (
    append_delivery_record,
    deliver_webhook,
    parse_allow_hosts,
    read_delivery_history,
    sign_payload,
    validate_webhook_url,
    verify_signature,
)


class TestAllowlistAndUrlValidation(unittest.TestCase):
    def test_parse_allow_hosts_normalizes_and_deduplicates(self) -> None:
        self.assertEqual(parse_allow_hosts(""), ())
        self.assertEqual(parse_allow_hosts("   ,  "), ())
        parsed = parse_allow_hosts("Hooks.Example.COM, *.Internal.Net  hooks.example.com. [::1]")
        self.assertEqual(parsed, ("hooks.example.com", "*.internal.net", "::1"))

    def test_validate_webhook_url_fails_closed_when_allowlist_empty(self) -> None:
        with self.assertRaises(UserError) as ctx:
            validate_webhook_url("https://hooks.example.com/ingest", ())
        self.assertEqual(ctx.exception.code, "WEBHOOK_HOST_NOT_ALLOWED")

    def test_validate_webhook_url_exact_and_wildcard_matching(self) -> None:
        allow = ("hooks.example.com", "*.svc.internal", "::1")
        self.assertEqual(
            validate_webhook_url("https://Hooks.Example.COM:8443/path?k=v", allow),
            "https://Hooks.Example.COM:8443/path?k=v",
        )
        self.assertEqual(
            validate_webhook_url("https://api.svc.internal/hook", allow),
            "https://api.svc.internal/hook",
        )
        self.assertEqual(
            validate_webhook_url("https://a.b.svc.internal/hook", allow),
            "https://a.b.svc.internal/hook",
        )
        self.assertEqual(
            validate_webhook_url("http://[::1]:9000/hook", allow),
            "http://[::1]:9000/hook",
        )

        # Base domain is not matched by *.svc.internal unless explicitly listed.
        for bad_host_url in (
            "https://svc.internal/hook",
            "https://evilsvc.internal/hook",
            "https://other.example.com/hook",
        ):
            with self.subTest(url=bad_host_url):
                with self.assertRaises(UserError) as ctx:
                    validate_webhook_url(bad_host_url, allow)
                self.assertEqual(ctx.exception.code, "WEBHOOK_HOST_NOT_ALLOWED")

    def test_validate_webhook_url_rejects_bad_wildcards_schemes_userinfo_and_host(self) -> None:
        for bad_url in (
            "",
            " https://hooks.example.com/hook",
            "https://hooks.example.com/hook\n",
            "ftp://hooks.example.com/hook",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "https://user:pass@hooks.example.com/hook",
            "https://user@hooks.example.com/hook",
            "https:///hook",
            "https://hooks.example.com:99999/hook",
        ):
            with self.subTest(url=bad_url):
                with self.assertRaises(UserError) as ctx:
                    validate_webhook_url(bad_url, ("hooks.example.com",))
                self.assertEqual(ctx.exception.code, "WEBHOOK_INVALID_URL")

        # Degenerate wildcards must never match.
        with self.assertRaises(UserError) as ctx:
            validate_webhook_url("https://anything.example.com/hook", ("*", "*.", "*foo.com"))
        self.assertEqual(ctx.exception.code, "WEBHOOK_HOST_NOT_ALLOWED")


    def test_only_unambiguous_ascii_urls_and_valid_host_labels(self) -> None:
        for char in (" ", "\t", "\\", "\x01", "\x7f", "é"):
            for part in ("hooks{c}.example.com/path", "hooks.example.com/a{c}b",
                         "hooks.example.com/?q=a{c}b"):
                with self.subTest(char=char, part=part), self.assertRaises(UserError) as ctx:
                    validate_webhook_url("https://" + part.format(c=char), ("*.example.com",))
                self.assertEqual(ctx.exception.code, "WEBHOOK_INVALID_URL")
        for host in ("bad_.example.com", "a..example.com", "-bad.example.com",
                     "x" * 64 + ".example.com", "[::1]suffix", "[::1"):
            with self.subTest(host=host), self.assertRaises(UserError) as ctx:
                validate_webhook_url(f"https://{host}/", ("*.example.com", "::1"))
            self.assertEqual(ctx.exception.code, "WEBHOOK_INVALID_URL")


class TestHmacSigning(unittest.TestCase):
    def test_sign_and_verify_signature(self) -> None:
        body = b'{"event":"message.new","chat_id":123}'
        secret = "super-secret-signing-key"
        sig = sign_payload(body, secret)
        self.assertTrue(sig.startswith("sha256="))
        self.assertEqual(len(sig), len("sha256=") + 64)
        self.assertTrue(verify_signature(body, secret, sig))
        self.assertFalse(verify_signature(body + b" ", secret, sig))
        self.assertFalse(verify_signature(body, "wrong-secret", sig))
        self.assertFalse(verify_signature(body, "", sig))
        self.assertFalse(verify_signature(body, secret, ""))


class TestDeliverWebhook(unittest.TestCase):
    def test_success_headers_signature_and_metadata(self) -> None:
        captured: dict[str, object] = {}

        def fake_transport(url: str, body: bytes, headers: dict[str, str], timeout: int) -> tuple[int, bytes]:
            captured["url"] = url
            captured["body"] = body
            captured["headers"] = dict(headers)
            captured["timeout"] = timeout
            return 204, b""

        with tempfile.TemporaryDirectory() as tmp:
            history_path = Path(tmp) / "webhook-deliveries.jsonl"
            sleeps: list[float] = []
            result = deliver_webhook(
                "https://hooks.example.com/ingest?token=query-secret",
                "message.new",
                {"chat_id": 42, "text": "secret message body"},
                allow_hosts=("hooks.example.com",),
                secret="hmac-secret-value",
                headers={
                    "X-Custom": "1",
                    "X-Telegram-MCP-Event": "spoofed",
                    "Content-Type": "text/plain",
                },
                timeout=12,
                retries=3,
                history_path=history_path,
                history_limit=50,
                rule_name="notify-rule",
                transport=fake_transport,
                sleep_fn=sleeps.append,
            )

            self.assertEqual(sleeps, [])
            self.assertEqual(captured["url"], "https://hooks.example.com/ingest?token=query-secret")
            self.assertEqual(captured["timeout"], 12)
            sent_body = captured["body"]
            self.assertEqual(sent_body, b'{"chat_id":42,"text":"secret message body"}')

            sent_headers = captured["headers"]
            assert isinstance(sent_headers, dict)
            self.assertEqual(sent_headers["Content-Type"], "application/json")
            self.assertEqual(sent_headers["Host"], "hooks.example.com")
            self.assertEqual(sent_headers["X-Telegram-MCP-Event"], "message.new")
            self.assertEqual(sent_headers["X-Custom"], "1")
            UUID(sent_headers["X-Telegram-MCP-Delivery"])
            self.assertTrue(
                verify_signature(
                    sent_body,  # type: ignore[arg-type]
                    "hmac-secret-value",
                    sent_headers["X-Telegram-MCP-Signature-256"],
                )
            )

            self.assertTrue(result["ok"])
            self.assertEqual(result["status_code"], 204)
            self.assertEqual(result["attempts"], 1)
            self.assertEqual(result["rule"], "notify-rule")
            self.assertEqual(result["event"], "message.new")
            self.assertEqual(result["target_host"], "hooks.example.com")
            self.assertNotIn("/ingest", json.dumps(result))
            self.assertEqual(result["target_scheme"], "https")
            self.assertIsNone(result["error"])

            history_text = history_path.read_text(encoding="utf-8")
            self.assertNotIn("query-secret", history_text)
            self.assertNotIn("hmac-secret-value", history_text)
            self.assertNotIn("secret message body", history_text)

    def test_retries_on_5xx_429_and_network_errors_with_exponential_backoff(self) -> None:
        responses: list[object] = [
            (502, b"bad gateway"),
            (429, b"slow down"),
            (200, b"ok"),
        ]
        sleeps: list[float] = []

        def fake_transport(url: str, body: bytes, headers: dict[str, str], timeout: int) -> object:
            return responses.pop(0)

        res = deliver_webhook(
            "https://hooks.example.com/hook",
            "export.done",
            {"job": "abc"},
            allow_hosts=("hooks.example.com",),
            retries=3,
            transport=fake_transport,
            sleep_fn=sleeps.append,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status_code"], 200)
        self.assertEqual(res["attempts"], 3)
        self.assertEqual(sleeps, [0.5, 1.0])

        # Exhausted retries on network errors
        net_sleeps: list[float] = []

        def failing_transport(url: str, body: bytes, headers: dict[str, str], timeout: int) -> tuple[int, bytes]:
            raise urllib.error.URLError("connection refused")

        failed = deliver_webhook(
            "https://hooks.example.com/hook",
            "export.done",
            {"job": "abc"},
            allow_hosts=("hooks.example.com",),
            retries=3,
            transport=failing_transport,
            sleep_fn=net_sleeps.append,
        )
        self.assertFalse(failed["ok"])
        self.assertIsNone(failed["status_code"])
        self.assertEqual(failed["attempts"], 3)
        self.assertEqual(failed["error"], "URLError")
        self.assertEqual(net_sleeps, [0.5, 1.0])

    def test_http_protocol_failure_is_recorded_without_response_text(self) -> None:
        def malformed(*_args):
            raise http.client.BadStatusLine("private response text")

        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "history.jsonl"
            result = deliver_webhook("https://example.com/", "test", {}, allow_hosts=("example.com",),
                                     history_path=history, retries=2, transport=malformed, sleep_fn=lambda _: None)
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "BadStatusLine")
            self.assertEqual(result["attempts"], 2)
            self.assertEqual(read_delivery_history(history), [result])
            self.assertNotIn("private response text", history.read_text())

    def test_no_retry_on_client_4xx_errors(self) -> None:
        for transport_case in (
            lambda u, b, h, t: (400, b"bad request"),
            lambda u, b, h, t: (_ for _ in ()).throw(
                urllib.error.HTTPError(u, 404, "Not Found", {}, None)  # type: ignore[arg-type]
            ),
        ):
            sleeps: list[float] = []
            res = deliver_webhook(
                "https://hooks.example.com/hook",
                "webhook.test",
                {"ping": True},
                allow_hosts=("hooks.example.com",),
                retries=3,
                transport=transport_case,
                sleep_fn=sleeps.append,
            )
            self.assertFalse(res["ok"])
            self.assertIn(res["status_code"], (400, 404))
            self.assertEqual(res["attempts"], 1)
            self.assertEqual(sleeps, [])

    def test_default_transport_does_not_follow_redirects(self) -> None:
        received_paths: list[str] = []

        class RedirectHandler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def do_POST(self) -> None:
                received_paths.append(self.path)
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/secret-internal")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()

        server = HTTPServer(("127.0.0.1", 0), RedirectHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            res = deliver_webhook(
                f"http://127.0.0.1:{port}/redirect",
                "webhook.test",
                {"ok": True},
                allow_hosts=("127.0.0.1",),
                retries=3,
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["status_code"], 302)
            self.assertEqual(res["attempts"], 1)
            self.assertEqual(received_paths, ["/redirect"])
        finally:
            server.shutdown()
            server.server_close()

    def test_host_and_framing_headers_cannot_be_overridden_and_crlf_rejected(self) -> None:
        received_hosts: list[list[str]] = []

        class HostCaptureHandler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def do_POST(self) -> None:
                received_hosts.append(self.headers.get_all("Host") or [])
                self.send_response(200)
                self.end_headers()

        server = HTTPServer(("127.0.0.1", 0), HostCaptureHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            res = deliver_webhook(
                f"http://127.0.0.1:{port}/hook",
                "webhook.test",
                {"ok": True},
                allow_hosts=("127.0.0.1",),
                headers={
                    "Host": "internal-admin.corp",
                    "Transfer-Encoding": "chunked",
                    "Content-Length": "999",
                    "Connection": "close",
                    "X-Safe": "ok",
                },
                retries=1,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(received_hosts, [[f"127.0.0.1:{port}"]])
        finally:
            server.shutdown()
            server.server_close()

        for bad_headers in (
            {"": "empty-name"},
            {"Bad Name": "space"},
            {"X-Test": "line1\r\nInjected: yes"},
            {"X-Test": "null\x00byte"},
            {"X-Test": "not latin-1: ☀"},
            {"X-Test": "tab\tvalue"},
        ):
            with self.subTest(bad_headers=bad_headers):
                with self.assertRaises(UserError) as ctx:
                    deliver_webhook(
                        "https://hooks.example.com/hook",
                        "webhook.test",
                        {"ok": True},
                        allow_hosts=("hooks.example.com",),
                        headers=bad_headers,
                        transport=lambda u, b, h, t: (200, b""),
                    )
                self.assertEqual(ctx.exception.code, "WEBHOOK_INVALID_HEADER")

    def test_logging_never_leaks_secrets_query_or_payload_body(self) -> None:
        buf = io.StringIO()
        configure_logging(default_level="DEBUG", stream=buf, environ={"TG_LOG_LEVEL": "DEBUG"})

        deliver_webhook(
            "https://hooks.example.com/ingest?token=TOP_SECRET_QUERY",
            "message.new",
            {"text": "PRIVATE_PAYLOAD_TEXT"},
            allow_hosts=("hooks.example.com",),
            secret="TOP_SECRET_HMAC",
            headers={"Authorization": "Bearer TOP_SECRET_HEADER"},
            transport=lambda u, b, h, t: (200, b"ok"),
        )
        deliver_webhook(
            "https://hooks.example.com/ingest?token=TOP_SECRET_QUERY",
            "message.new",
            {"text": "PRIVATE_PAYLOAD_TEXT"},
            allow_hosts=("hooks.example.com",),
            secret="TOP_SECRET_HMAC",
            retries=2,
            transport=lambda u, b, h, t: (503, b"unavailable"),
            sleep_fn=lambda _: None,
        )
        with self.assertRaises(UserError):
            deliver_webhook(
                "https://blocked.example.com/ingest?token=TOP_SECRET_QUERY",
                "message.new",
                {"text": "PRIVATE_PAYLOAD_TEXT"},
                allow_hosts=("hooks.example.com",),
            )

        logs = buf.getvalue()
        self.assertIn("DEBUG telegram_user_mcp.infrastructure.webhooks:", logs)
        self.assertIn("INFO telegram_user_mcp.infrastructure.webhooks:", logs)
        self.assertIn("WARNING telegram_user_mcp.infrastructure.webhooks:", logs)
        for sensitive in (
            "TOP_SECRET_QUERY",
            "TOP_SECRET_HMAC",
            "TOP_SECRET_HEADER",
            "PRIVATE_PAYLOAD_TEXT",
        ):
            self.assertNotIn(sensitive, logs)


class TestDeliveryHistory(unittest.TestCase):
    def test_append_mode_0600_sanitization_rotation_and_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history_path = Path(tmp) / "nested" / "webhook-deliveries.jsonl"
            for idx in range(5):
                append_delivery_record(
                    history_path,
                    {
                        "delivery_id": f"id-{idx}",
                        "timestamp": f"2026-12-10T00:00:0{idx}+00:00",
                        "rule": "rule-a" if idx % 2 == 0 else "rule-b",
                        "event": "message.new",
                        "target_host": "hooks.example.com",
                        "target_path": "/ingest?token=leaky",
                        "ok": True,
                        "status_code": 200,
                        "attempts": 1,
                        "duration_ms": 10 + idx,
                        "error": None,
                        "secret": "must-be-dropped",
                        "body": "must-be-dropped",
                        "headers": {"Authorization": "must-be-dropped"},
                    },
                    limit=3,
                )

            self.assertEqual(stat.S_IMODE(history_path.stat().st_mode), 0o600)
            lines = history_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 3)
            for line in lines:
                parsed = json.loads(line)
                self.assertNotIn("target_path", parsed)
                self.assertNotIn("secret", parsed)
                self.assertNotIn("body", parsed)
                self.assertNotIn("headers", parsed)

            recent = read_delivery_history(history_path, limit=10)
            self.assertEqual([item["delivery_id"] for item in recent], ["id-4", "id-3", "id-2"])

            filtered = read_delivery_history(history_path, limit=10, rule="rule-a")
            self.assertEqual([item["delivery_id"] for item in filtered], ["id-4", "id-2"])

            limited = read_delivery_history(history_path, limit=1)
            self.assertEqual([item["delivery_id"] for item in limited], ["id-4"])

    def test_read_delivery_history_missing_or_corrupt_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.jsonl"
            self.assertEqual(read_delivery_history(missing), [])

            corrupt = Path(tmp) / "corrupt.jsonl"
            corrupt.write_text('not-json\n{"delivery_id":"d1","rule":"r1","target_path":"/short/key"}\n[1,2]\n', encoding="utf-8")
            items = read_delivery_history(corrupt)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["delivery_id"], "d1")
            self.assertNotIn("/short/key", json.dumps(items))


if __name__ == "__main__":
    unittest.main()
