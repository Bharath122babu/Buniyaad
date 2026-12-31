"""Hiding secrets and identity numbers in text that leaves the factory (a phone message, a webhook body).

Replaced with ``[redacted]``: the literal values the caller names (the channel's own token, say), API keys and
tokens of well-known shapes (OpenAI/Anthropic ``sk-``, GitHub, Slack, Google, AWS, Telegram bot tokens, JWTs,
``Bearer`` headers), private-key blocks, credentials inside URLs, ``password=...``-style pairs (the name is
kept, the value hidden), long hex secrets, Aadhaar numbers, PANs and runs of 11-19 digits (card and bank
account numbers; this also hides a phone number written with its country code, which is the safe mistake).
"""
from __future__ import annotations

import re
from collections.abc import Iterable

MARK = "[redacted]"
_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),                       # Telegram bot token
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),  # JWT
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{12,}=*"),
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),                        # user:password@ in a URL
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),
    re.compile(r"\b[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}\b"),                     # Aadhaar
    re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"),                                # PAN
    re.compile(r"(?<![\d+])\d(?:[ -]?\d){10,18}(?!\d)"),                  # card / bank account
]
_PAIR = re.compile(r"(?i)\b(password|passwd|passcode|pwd|secret|token|api[_-]?key|otp|pin|cvv)(\s*[:=]\s*)(\S+)")


def redact_text(text: str, secrets: Iterable[str] = ()) -> tuple[str, int]:
    """(text with secrets hidden, how many were hidden)."""
    count = 0
    for value in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
        hits = text.count(value)
        if hits:
            text = text.replace(value, MARK)
            count += hits
    text, n = _PAIR.subn(lambda m: m.group(1) + m.group(2) + MARK, text)
    count += n
    for pattern in _PATTERNS:
        text, n = pattern.subn(MARK, text)
        count += n
    return text, count
