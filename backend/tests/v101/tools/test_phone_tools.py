"""phone.notify against a local fake HTTP server only: Telegram and webhook shapes, rate limit, quiet hours,
redaction, and that the destination never appears in a result or an error."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

import pytest

from ff.tools.phone import Notifier, TelegramChannel, WebhookChannel, channel_from_env, parse_quiet_hours
from ff.tools.redact import redact_text
from ff.tools.spec import ToolError

TOKEN = "123456789:AAH-fake_token_for_tests_only_abcdefghij"
CHAT = "987654321"
IST = ZoneInfo("Asia/Kolkata")


class FakeServer:
    def __init__(self, status: int = 200, body: bytes = b'{"ok": true}'):
        self.requests = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                server.requests.append({"path": self.path, "body": json.loads(self.rfile.read(length))})
                self.send_response(server.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(server.body)

            def log_message(self, *args):
                pass

        self.status, self.body = status, body
        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = FakeServer()
    yield s
    s.close()


def at(hour: int, minute: int = 0) -> float:
    return datetime(2026, 12, 29, hour, minute, tzinfo=IST).timestamp()


class Clock:
    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_telegram_message_and_result_has_no_destination(server, ctx):
    clock = Clock(at(12))
    n = Notifier(TelegramChannel(TOKEN, CHAT, base_url=server.url), clock=clock)
    out = n.notify(ctx, "approval_waiting", "The Backend Builder wants to push to GitHub; approve it in the inbox.")
    assert out == {"sent": True, "topic": "approval_waiting", "channel": "telegram", "chars": 69, "redacted": 0}
    req = server.requests[0]
    assert req["path"] == f"/bot{TOKEN}/sendMessage"
    assert req["body"]["chat_id"] == CHAT and req["body"]["text"].startswith("Founders Factory: Approval waiting\n")
    assert TOKEN not in json.dumps(out) and CHAT not in json.dumps(out)


def test_rate_limit_per_topic(server, ctx):
    clock = Clock(at(12))
    n = Notifier(TelegramChannel(TOKEN, CHAT, base_url=server.url), clock=clock)
    assert n.notify(ctx, "run_finished", "Run one finished.")["sent"]
    held = n.notify(ctx, "run_finished", "Run two finished.")
    assert held["sent"] is False and held["reason"] == "rate_limited" and held["retry_after_s"] == 600
    assert n.notify(ctx, "run_failed", "Run three failed.")["sent"]       # another topic has its own slot
    clock.t += 601
    assert n.notify(ctx, "run_finished", "Run four finished.")["sent"]
    assert len(server.requests) == 3


def test_quiet_hours(server, ctx):
    clock = Clock(at(23, 30))
    n = Notifier(TelegramChannel(TOKEN, CHAT, base_url=server.url), clock=clock)
    out = n.notify(ctx, "needs_you", "Please look at the inbox.")
    assert out["sent"] is False and out["reason"] == "quiet_hours" and server.requests == []
    clock.t = at(7, 59)
    assert n.in_quiet_hours()
    clock.t = at(8, 0)
    assert not n.in_quiet_hours() and n.notify(ctx, "needs_you", "Please look at the inbox.")["sent"]
    day = Notifier(None, quiet_hours=parse_quiet_hours("13:00-14:00"), clock=Clock(at(13, 30)))
    assert day.in_quiet_hours()
    assert parse_quiet_hours("off") is None and parse_quiet_hours(None) == (22 * 60, 8 * 60)
    with pytest.raises(ToolError, match="must look like"):
        parse_quiet_hours("10pm-8am")


def test_redaction_and_cap(server, ctx):
    n = Notifier(TelegramChannel(TOKEN, CHAT, base_url=server.url), clock=Clock(at(12)))
    text = (f"Token {TOKEN} chat {CHAT} key sk-abcdefghijklmnopqrstu password=hunter22 aadhaar 2345 6789 0123 "
            "PAN ABCDE1234F card 4111 1111 1111 1111 ok. " + "x" * 2000)
    out = n.notify(ctx, "daily_summary", text)
    sent = server.requests[0]["body"]["text"]
    for secret in (TOKEN, CHAT, "sk-abcdefghijklmnopqrstu", "hunter22", "2345 6789 0123", "ABCDE1234F",
                   "4111 1111 1111 1111"):
        assert secret not in sent
    assert "password=[redacted]" in sent and out["redacted"] >= 7
    assert len(sent.split("\n", 1)[1]) == 1000 and sent.endswith("…")


def test_webhook_channel(server, ctx):
    n = Notifier(WebhookChannel(f"{server.url}/hooks/founder-secret-path", clock=lambda: at(12)), clock=Clock(at(12)))
    out = n.notify(ctx, "run_failed", "The deploy health check failed on localhost:8000.")
    assert out["channel"] == "webhook" and out["sent"]
    body = server.requests[0]["body"]
    assert body["topic"] == "run_failed" and body["title"] == "Founders Factory: Run failed"
    assert body["text"] == "The deploy health check failed on localhost:8000." and body["sent_at"].startswith("2026")
    with pytest.raises(ValueError, match="must be https"):
        WebhookChannel("http://example.com/hook")


def test_errors_never_name_the_destination(ctx):
    bad = FakeServer(status=403, body=b'{"ok": false}')
    try:
        n = Notifier(TelegramChannel(TOKEN, CHAT, base_url=bad.url), clock=Clock(at(12)))
        with pytest.raises(ToolError) as err:
            n.notify(ctx, "run_finished", "done")
        assert "HTTP 403" in str(err.value) and TOKEN not in str(err.value) and bad.url not in str(err.value)
        bad.status, bad.body = 200, b'{"ok": true}'
        assert n.notify(ctx, "run_finished", "done now")["sent"]     # the failed send did not use up the slot
    finally:
        bad.close()
    dead = Notifier(WebhookChannel("http://127.0.0.1:9/hook"), clock=Clock(at(12)))
    with pytest.raises(ToolError, match="could not be reached") as err:
        dead.notify(ctx, "run_finished", "done")
    assert "127.0.0.1" not in str(err.value)


def test_telegram_refusal_frees_the_slot(ctx):
    srv = FakeServer(body=b'{"ok": false, "description": "chat not found"}')
    try:
        n = Notifier(TelegramChannel(TOKEN, CHAT, base_url=srv.url), clock=Clock(at(12)))
        with pytest.raises(ToolError, match="did not accept"):
            n.notify(ctx, "run_finished", "done")
        srv.body = b'{"ok": true}'
        assert n.notify(ctx, "run_finished", "done")["sent"]
    finally:
        srv.close()


def test_config_from_env_and_unconfigured(ctx):
    assert channel_from_env({}) is None
    n = Notifier.from_env({})
    assert n.available()[0] is False
    with pytest.raises(ToolError, match="no phone channel"):
        n.notify(ctx, "run_finished", "done")
    tg = channel_from_env({"FF_NOTIFY_TELEGRAM_TOKEN": TOKEN, "FF_NOTIFY_TELEGRAM_CHAT_ID": CHAT,
                           "FF_NOTIFY_WEBHOOK_URL": "https://hooks.example/x"})
    assert tg.name == "telegram"
    assert channel_from_env({"FF_NOTIFY_WEBHOOK_URL": "https://hooks.example/x"}).name == "webhook"
    with pytest.raises(ToolError, match="must be https"):
        channel_from_env({"FF_NOTIFY_WEBHOOK_URL": "ftp://x"})
    utc = Notifier.from_env({"FF_TZ": "UTC", "FF_NOTIFY_QUIET_HOURS": "off"})
    assert utc.quiet is None
    with pytest.raises(ToolError, match="unknown time zone"):
        Notifier.from_env({"FF_TZ": "Mars/Base"})
    with pytest.raises(ToolError, match="topic must be"):
        Notifier(None).notify(ctx, "gossip", "x")


def test_spec():
    spec = Notifier(None).specs()[0]
    assert spec.name == "phone.notify" and spec.tier == "T1" and spec.hints.open_world
    assert spec.input_schema["properties"]["topic"]["enum"][0] == "approval_waiting"


def test_redact_text_leaves_ordinary_text():
    text = "Sold 412 plates for ₹33,000 on 2026-03-31; call 98765 43210."
    assert redact_text(text) == (text, 0)
