"""What the browser agent may open, press and type, decided in code.

- Domains: an optional allow list and a deny list of host globs, checked on every navigation, on
  every redirect hop and new tab the backend sees, and on every tab's address after each action.
  ``*.gov.in`` matches ``gov.in`` and any subdomain; other globs match the whole host
  (``shop-*.example.com``). Deny wins. Only http, https and about:blank are opened. Loopback,
  private and link-local addresses (and ``localhost``) are refused unless ``allow_private`` is set,
  so a page cannot steer the agent into this machine's own services, the runtime's API included.
- Controls: a click (or Enter/Space on a focused control) that would submit a form, pay, buy, sign
  in, accept terms or delete is not refused outright but needs her yes: ``NeedsApproval``. The one
  form that submits without asking is a GET search form with no password field, because running a
  search only reads. Password,
  one-time-code, card and identity-number fields are never typed into: ``ToolError``.
- Secrets: the model writes ``<secret>name</secret>``; the actor swaps in the value from the
  runtime's ``SecretStore`` just before typing, and every observation is redacted so the value is
  never echoed back. Pixels in a screenshot cannot be redacted.
"""
from __future__ import annotations

import fnmatch
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Protocol
from urllib.parse import urlsplit

from ff.tools.spec import NeedsApproval, ToolError

Resolver = Callable[[str], list[str]]

_GLOB_OK = re.compile(r"^[a-z0-9*?.\-\[\]]+$")
_PRIVATE_NAMES = ("localhost", ".localhost", ".local", ".internal", ".home.arpa")


def default_resolver(host: str) -> list[str]:
    """Addresses ``host`` resolves to; an empty list when it does not resolve (the browser will fail)."""
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)})
    except (socket.gaierror, UnicodeError, OSError):
        return []


def _host_is_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


def _public(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return addr.is_global and not addr.is_multicast


@dataclass(frozen=True)
class DomainPolicy:
    allow: tuple[str, ...] | None = None
    deny: tuple[str, ...] = ()
    allow_private: bool = False
    #: Hosts are also resolved and refused when any address is private. None skips resolution
    #: (literal IPs and private names are still refused).
    resolver: Resolver | None = default_resolver

    def __post_init__(self) -> None:
        for pattern in (*(self.allow or ()), *self.deny):
            if not _GLOB_OK.match(pattern.lower()):
                raise ValueError(f"bad domain pattern {pattern!r}: use host globs like *.gov.in")
        object.__setattr__(self, "allow", None if self.allow is None else tuple(p.lower() for p in self.allow))
        object.__setattr__(self, "deny", tuple(p.lower() for p in self.deny))

    @staticmethod
    def matches(host: str, pattern: str) -> bool:
        host = host.lower().rstrip(".")
        if pattern.startswith("*.") and not any(c in pattern[2:] for c in "*?["):
            apex = pattern[2:]
            return host == apex or host.endswith("." + apex)
        return fnmatch.fnmatchcase(host, pattern)

    def check(self, url: str) -> str | None:
        """The reason ``url`` may not be opened, or None."""
        if url in ("about:blank", ""):
            return None
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return f"only http and https pages are opened, not {parts.scheme or 'this'} addresses"
        host = (parts.hostname or "").lower()
        if not host:
            return "the address has no host"
        if parts.username or parts.password:
            return "addresses with a user name or password in them are refused"
        if any(self.matches(host, p) for p in self.deny):
            return f"{host} is on the deny list"
        if self.allow is not None and not any(self.matches(host, p) for p in self.allow):
            return f"{host} is not on the allow list"
        if not self.allow_private:
            ip = _host_is_ip(host)
            if ip is not None and not _public(ip):
                return "local and private network addresses are refused"
            if host == "localhost" or host.endswith(_PRIVATE_NAMES):
                return "local and private network addresses are refused"
            if ip is None and self.resolver is not None:
                addrs = self.resolver(host)
                if any(not _public(ipaddress.ip_address(a.split("%")[0])) for a in addrs):
                    return f"{host} resolves to a local or private address"
        return None

    def require(self, url: str) -> None:
        reason = self.check(url)
        if reason:
            raise ToolError(f"Not opened: {reason}.")


# ---- controls -------------------------------------------------------------------------------------

_RISKY_NAME = re.compile(
    r"\b(submit|pay|pay now|payment|buy|buy now|purchase|place (your )?order|order now|checkout|check out|"
    r"sign ?in|log ?in|sign ?up|register|create (an )?account|accept|agree|i agree|consent|delete|"
    r"remove account|close account|send money|transfer|donate|subscribe|confirm (payment|order|purchase)|"
    r"book now|reserve|unsubscribe)\b",
    re.I,
)
_RISKY_DIALOG = re.compile(
    r"\b(delete|remove|pay|purchase|buy|order|submit|send|transfer|permanent|cannot be undone|"
    r"leave (this )?(page|site)|"
    r"discard|unsaved|sign out|log ?out|cancel (your )?(subscription|order|account)|agree|accept)\b",
    re.I,
)
_REFUSED_AUTOCOMPLETE = ("current-password", "new-password", "one-time-code", "cc-number", "cc-csc",
                         "cc-exp", "cc-exp-month", "cc-exp-year")
_REFUSED_FIELD = re.compile(
    # (?<![a-z]) and (?![a-z]) instead of \b, so that field names like otp_code and card_pin match too
    r"(passw|passcode|(?<![a-z])(pin|otp|cvv|cvc|pan|ssn)(?![a-z])|one[- ]?time|verification code|"
    r"security code|card ?number|credit card|debit card|aadhaa?r|passport|social security)",
    re.I,
)


def _label(desc: Mapping[str, Any]) -> str:
    role = desc.get("role") or desc.get("tag") or "element"
    name = desc.get("name") or desc.get("text") or ""
    return f'{role} "{name}"' if name else str(role)


def _read_only_search(desc: Mapping[str, Any]) -> bool:
    """A GET search form without a password field: submitting it only reads."""
    return bool(desc.get("form_is_search") and desc.get("form_method") == "get" and not desc.get("form_has_password"))


def control_risk(desc: Mapping[str, Any]) -> str | None:
    """Why pressing this control needs her yes, or None. ``desc`` is the indexer's describe()."""
    if desc.get("is_submit") and not _read_only_search(desc):
        return "it submits a form"
    words = " ".join(str(desc.get(k) or "") for k in ("name", "text"))
    m = _RISKY_NAME.search(words)
    if m:
        return f'it is labelled "{m.group(0)}" (sign-in, payment, terms, delete or submit controls are hers to press)'
    return None


def enter_risk(desc: Mapping[str, Any]) -> str | None:
    """Why pressing Enter (or Space) on the focused element needs her yes, or None."""
    if not desc.get("found"):
        return None
    if desc.get("editable") and desc.get("in_form") and desc.get("tag") == "input":
        return None if _read_only_search(desc) else "Enter in this field submits its form"
    if desc.get("tag") in ("button", "a", "input", "summary") or desc.get("role") in ("button", "link"):
        return control_risk(desc)
    return None


def type_refusal(desc: Mapping[str, Any]) -> str | None:
    """Why this field is never typed into by the agent, or None."""
    if desc.get("is_password"):
        return "password fields are hers to type"
    if str(desc.get("autocomplete") or "") in _REFUSED_AUTOCOMPLETE:
        return "password, one-time-code and card fields are hers to type"
    words = " ".join(str(desc.get(k) or "") for k in ("name", "label", "placeholder", "input_name", "id"))
    m = _REFUSED_FIELD.search(words)
    if m:
        return f'the field looks like a secret or identity field ("{m.group(0)}"); it is hers to type'
    return None


def dialog_risk(message: str) -> str | None:
    m = _RISKY_DIALOG.search(message or "")
    return f'the dialog mentions "{m.group(0)}"' if m else None


def approval_for_click(desc: Mapping[str, Any], host: str, reason: str) -> NeedsApproval:
    return NeedsApproval(f"Press {_label(desc)} on {host or 'this page'}?",
                         f"The browser agent wants to press {_label(desc)} on {host or 'this page'}. "
                         f"It needs your yes because {reason}.")


# ---- secrets --------------------------------------------------------------------------------------

SECRET_RE = re.compile(r"<secret>([A-Za-z0-9_.\-]{1,64})</secret>")
MIN_SECRET_LEN = 4


class SecretStore(Protocol):
    """Provided by the runtime. Values never reach the model."""

    def get(self, name: str) -> str | None: ...

    def items(self) -> Iterable[tuple[str, str]]: ...


@dataclass
class MappingSecretStore:
    values: dict[str, str] = field(default_factory=dict)

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def items(self) -> Iterable[tuple[str, str]]:
        return list(self.values.items())


def resolve_secrets(text: str, store: SecretStore | None) -> tuple[str, list[str]]:
    """``text`` with each placeholder replaced by its value, and the names used."""
    names: list[str] = []

    def swap(m: re.Match[str]) -> str:
        name = m.group(1)
        value = store.get(name) if store is not None else None
        if value is None:
            raise ToolError(f"no secret named {name!r} is available")
        if len(value) < MIN_SECRET_LEN:
            raise ToolError(f"secret {name!r} is too short to keep out of observations")
        names.append(name)
        return value

    return SECRET_RE.sub(swap, text), names


def redact(value: Any, store: SecretStore | None) -> Any:
    """``value`` (str, list, dict, nested) with every secret value replaced by its placeholder."""
    if store is None:
        return value
    pairs = sorted(((n, v) for n, v in store.items() if v and len(v) >= MIN_SECRET_LEN),
                   key=lambda p: len(p[1]), reverse=True)
    if not pairs:
        return value

    def scrub(v: Any) -> Any:
        if isinstance(v, str):
            for name, secret in pairs:
                if secret in v:
                    v = v.replace(secret, f"<secret>{name}</secret>")
            return v
        if isinstance(v, dict):
            return {k: scrub(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [scrub(x) for x in v]
        return v

    return scrub(value)

#: The dialog-risk expression as a case-insensitive pattern valid in Python and JavaScript, for
#: ``BrowserBackend.arm_dialog``.
DIALOG_RISK_PATTERN = _RISKY_DIALOG.pattern
