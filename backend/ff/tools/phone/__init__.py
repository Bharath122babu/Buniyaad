"""phone.notify: a short message to the founder's own phone, for the Personal Assistant only.

The destination comes only from the server's environment, set by the founder, and the agents never see it:

- Telegram: ``FF_NOTIFY_TELEGRAM_TOKEN`` (the bot's token) and ``FF_NOTIFY_TELEGRAM_CHAT_ID`` (her chat);
- or a webhook: ``FF_NOTIFY_WEBHOOK_URL`` (https, or http to this computer for a local relay such as ntfy);
  the body is JSON ``{"topic", "title", "text", "sent_at"}``.

Rules the tool enforces whatever the agent asks:

- topics are fixed (approval_waiting, run_finished, run_failed, needs_you, daily_summary), and each sends at most
  once per 10 minutes; a held message returns ``sent: false`` with the reason and when the next is allowed;
- nothing is sent in quiet hours (``FF_NOTIFY_QUIET_HOURS``, default 22:00-08:00, in ``FF_TZ``, default
  Asia/Kolkata; ``off`` turns them off); the message is held, not queued;
- the text is cut to 1,000 characters, and secrets and identity numbers are redacted (:mod:`ff.tools.redact`),
  including the channel's own token, chat id and URL;
- the destination is never returned, logged or put in an error message; redirects are not followed.

It is T1: it only reaches the founder herself, which needs no approval (an approval waiting is exactly what it
tells her about). The rate limit lives in this process's memory.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Protocol
from urllib.parse import urlsplit

from ff.tools.redact import redact_text
from ff.tools.spec import Hints, ToolContext, ToolError, ToolSpec

TOPICS = {"approval_waiting": "Approval waiting", "run_finished": "Run finished", "run_failed": "Run failed",
          "needs_you": "Needs you", "daily_summary": "Daily summary"}
RATE_SECONDS = 600
MAX_CHARS = 1000
HTTP_TIMEOUT = 10
DEFAULT_QUIET = "22:00-08:00"
DEFAULT_TZ = "Asia/Kolkata"
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class PhoneChannel(Protocol):
    name: str

    def send(self, title: str, text: str, topic: str) -> None:
        """Deliver the message or raise ToolError (whose text never names the destination)."""
        ...

    def secrets(self) -> tuple[str, ...]:
        """Values that must never appear in a message (token, chat id, URL)."""
        ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ToolError(f"the phone channel answered with a redirect (HTTP {code}); nothing was sent")


def _post_json(url: str, payload: dict[str, Any], channel: str) -> bytes:
    host = (urlsplit(url).hostname or "").lower()
    handlers: list[Any] = [_NoRedirect()]
    if host in _LOOPBACK:
        handlers.append(urllib.request.ProxyHandler({}))   # a local relay is never reached through a proxy
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "FoundersFactory/1.01"})
    try:
        with opener.open(req, timeout=HTTP_TIMEOUT) as resp:
            return resp.read(65536)
    except urllib.error.HTTPError as e:
        raise ToolError(f"the {channel} channel refused the message (HTTP {e.code})") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise ToolError(f"the {channel} channel could not be reached ({type(reason).__name__})") from None


class TelegramChannel:
    name = "telegram"

    def __init__(self, token: str, chat_id: str, *, base_url: str = "https://api.telegram.org"):
        if not token or not chat_id:
            raise ValueError("a Telegram channel needs a bot token and a chat id")
        self._token, self._chat, self._base = token, chat_id, base_url.rstrip("/")

    def secrets(self) -> tuple[str, ...]:
        return (self._token, self._chat)

    def send(self, title: str, text: str, topic: str) -> None:
        body = _post_json(f"{self._base}/bot{self._token}/sendMessage",
                          {"chat_id": self._chat, "text": f"{title}\n{text}", "disable_web_page_preview": True},
                          self.name)
        try:
            ok = json.loads(body).get("ok") is True
        except (ValueError, AttributeError):
            ok = False
        if not ok:
            raise ToolError("Telegram did not accept the message (check the bot token and chat id in the server's "
                            "settings)")


class WebhookChannel:
    name = "webhook"

    def __init__(self, url: str, *, clock: Callable[[], float] = time.time):
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" and not (parts.scheme == "http" and host in _LOOPBACK):
            raise ValueError("FF_NOTIFY_WEBHOOK_URL must be https (or http to this computer)")
        self._url, self._clock = url, clock

    def secrets(self) -> tuple[str, ...]:
        parts = urlsplit(self._url)
        return tuple(x for x in (self._url, parts.path if len(parts.path) > 8 else "", parts.query) if x)

    def send(self, title: str, text: str, topic: str) -> None:
        _post_json(self._url, {"topic": topic, "title": title, "text": text,
                               "sent_at": datetime.fromtimestamp(self._clock(), UTC).isoformat()}, self.name)


def channel_from_env(env: Mapping[str, str] | None = None) -> PhoneChannel | None:
    """The configured channel (Telegram wins when both are set), or None when the phone is not set up."""
    e = os.environ if env is None else env
    token, chat = e.get("FF_NOTIFY_TELEGRAM_TOKEN", "").strip(), e.get("FF_NOTIFY_TELEGRAM_CHAT_ID", "").strip()
    if token and chat:
        return TelegramChannel(token, chat)
    url = e.get("FF_NOTIFY_WEBHOOK_URL", "").strip()
    if url:
        try:
            return WebhookChannel(url)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
    return None


def parse_quiet_hours(raw: str | None) -> tuple[int, int] | None:
    """(start, end) in minutes after midnight from "22:00-08:00"; None for "off" or ""."""
    raw = (raw if raw is not None else DEFAULT_QUIET).strip()
    if raw.lower() in ("", "off", "none"):
        return None
    try:
        start, end = raw.split("-")
        values = []
        for part in (start, end):
            hh, mm = part.strip().split(":")
            h, m = int(hh), int(mm)
            if not (0 <= h < 24 and 0 <= m < 60):
                raise ValueError
            values.append(h * 60 + m)
    except ValueError:
        raise ToolError(f"FF_NOTIFY_QUIET_HOURS must look like 22:00-08:00 or off (got {raw!r})") from None
    return values[0], values[1]


def zone(name: str | None):
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        return ZoneInfo(name or DEFAULT_TZ)
    except (ZoneInfoNotFoundError, ValueError):
        if (name or DEFAULT_TZ) == DEFAULT_TZ:
            return timezone(timedelta(hours=5, minutes=30), "IST")   # no tz database (Windows without tzdata)
        raise ToolError(f"FF_TZ names an unknown time zone: {name!r}") from None


class Notifier:
    def __init__(self, channel: PhoneChannel | None, *, quiet_hours: tuple[int, int] | None = (22 * 60, 8 * 60),
                 tz: Any = None, clock: Callable[[], float] = time.time, rate_seconds: int = RATE_SECONDS):
        self.channel = channel
        self.quiet = quiet_hours
        self.tz = tz if tz is not None else zone(DEFAULT_TZ)
        self.clock = clock
        self.rate_seconds = rate_seconds
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> Notifier:
        e = os.environ if env is None else env
        return cls(channel_from_env(e), quiet_hours=parse_quiet_hours(e.get("FF_NOTIFY_QUIET_HOURS")),
                   tz=zone(e.get("FF_TZ", "").strip() or None), **kwargs)

    def available(self) -> tuple[bool, str | None]:
        if self.channel is None:
            return False, ("no phone channel is set up (FF_NOTIFY_TELEGRAM_TOKEN and FF_NOTIFY_TELEGRAM_CHAT_ID, or "
                           "FF_NOTIFY_WEBHOOK_URL)")
        return True, None

    def in_quiet_hours(self, now: float | None = None) -> bool:
        if self.quiet is None:
            return False
        local = datetime.fromtimestamp(self.clock() if now is None else now, self.tz)
        minute = local.hour * 60 + local.minute
        start, end = self.quiet
        if start == end:
            return False
        return start <= minute < end if start < end else (minute >= start or minute < end)

    def notify(self, ctx: ToolContext, topic: str, text: str) -> dict[str, Any]:
        if topic not in TOPICS:
            raise ToolError(f"topic must be one of {', '.join(TOPICS)}")
        if self.channel is None:
            raise ToolError(self.available()[1])
        now = self.clock()
        if self.in_quiet_hours(now):
            return {"sent": False, "topic": topic, "reason": "quiet_hours",
                    "note": "the founder's quiet hours: nothing was sent; it shows in her inbox instead"}
        body, hidden = redact_text(text.strip(), self.channel.secrets())
        if not body:
            raise ToolError("the message is empty")
        if len(body) > MAX_CHARS:
            body = body[:MAX_CHARS - 1].rstrip() + "…"
        with self._lock:
            last = self._last.get(topic)
            if last is not None and now - last < self.rate_seconds:
                wait = int(self.rate_seconds - (now - last))
                return {"sent": False, "topic": topic, "reason": "rate_limited", "retry_after_s": wait,
                        "note": f"one {topic} message per {self.rate_seconds // 60} minutes; nothing was sent"}
            self._last[topic] = now     # taken before sending, so two calls at once cannot both send
        try:
            self.channel.send(f"Founders Factory: {TOPICS[topic]}", body, topic)
        except ToolError:
            with self._lock:
                if self._last.get(topic) == now:
                    del self._last[topic]     # a failed send does not use up the topic's slot
            raise
        ctx.emit("phone.notify", {"topic": topic, "chars": len(body), "channel": self.channel.name})
        return {"sent": True, "topic": topic, "channel": self.channel.name, "chars": len(body), "redacted": hidden}

    def specs(self) -> list[ToolSpec]:
        def handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            return self.notify(ctx, args["topic"], args["text"])

        return [ToolSpec(
            "phone.notify", "phone", "T1",
            "Send the founder a short message on her phone when she is away and something needs her: an approval "
            "waiting, a run finished or failed. One message per topic per 10 minutes, none in her quiet hours; "
            "keep it to one or two sentences that say what happened and what she should do. Never put codes, "
            "passwords or account numbers in it (they are removed).",
            {"type": "object", "additionalProperties": False, "required": ["topic", "text"], "properties": {
                "topic": {"type": "string", "enum": list(TOPICS)},
                "text": {"type": "string", "minLength": 3, "maxLength": 2000}}},
            handler, Hints(read_only=False, destructive=False, idempotent=False, open_world=True))]


def tools(notifier: Notifier | None = None) -> list[ToolSpec]:
    return (notifier if notifier is not None else Notifier.from_env()).specs()


__all__ = [
    "TOPICS",
    "Notifier",
    "PhoneChannel",
    "TelegramChannel",
    "WebhookChannel",
    "channel_from_env",
    "parse_quiet_hours",
    "tools",
]
