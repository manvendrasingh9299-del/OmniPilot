"""Which URLs the browser may visit.

Rules (all enforced on every navigation, including redirects, by the request interceptor):
* only ``http`` and ``https``: never ``file:``, ``javascript:``, ``data:`` or ``chrome:``;
* no credentials embedded in the URL;
* if ``allowed_domains`` is set, only those domains and their subdomains;
* unless ``allow_private`` is set, no private, loopback, link-local or otherwise internal address,
  including numeric tricks (``0x7f.1``, ``2130706433``) and names that *resolve* to such addresses.
  (A DNS answer that changes between this check and the connection can still slip through.)
"""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from typing import Callable, Iterable
from urllib.parse import urlsplit

from core.errors import PermissionDeniedError

Resolver = Callable[[str], Iterable[str]]

#: Element kinds the operator never fills in (the user must type secrets themselves).
SECRET_KINDS = frozenset({"password", "payment"})


def _system_resolver(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


def _is_internal_ip(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(text.split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    # Anything that is not a globally routable address: private, loopback, link-local, carrier-grade
    # NAT (100.64/10, where Tailscale-style networks live), reserved, unspecified; plus multicast.
    return (not ip.is_global) or ip.is_multicast


def _numeric_host_target(host: str) -> str | None:
    """Decode shorthand/hex/decimal IPv4 spellings that browsers accept (``0x7f.1``, ``2130706433``)."""
    if not re.fullmatch(r"[0-9a-fA-Fx.]+", host):
        return None
    try:
        return socket.inet_ntoa(socket.inet_aton(host))
    except OSError:
        return None


@dataclass
class UrlPolicy:
    """Immutable-by-convention URL rules; build once from settings."""

    allowed_domains: tuple[str, ...] = ()
    allow_private: bool = False
    resolver: Resolver = _system_resolver

    def __post_init__(self) -> None:
        self._dns_cache: dict[str, bool] = {}

    def check(self, url: str) -> None:
        """Raise :class:`PermissionDeniedError` unless ``url`` may be visited."""
        try:
            parts = urlsplit(url.strip())
            host = (parts.hostname or "").lower().rstrip(".")
            parts.port  # noqa: B018 - raises ValueError for an invalid port
        except ValueError:
            raise PermissionDeniedError(f"Not a valid URL: {url[:100]!r}") from None
        if parts.scheme not in {"http", "https"}:
            raise PermissionDeniedError(f"Only http and https URLs are allowed, not {parts.scheme or 'a bare path'!r}")
        if not host:
            raise PermissionDeniedError("The URL has no host name")
        if parts.username or parts.password:
            raise PermissionDeniedError("URLs containing a user name or password are not allowed")
        if self.allowed_domains and not any(host == d or host.endswith("." + d) for d in self.allowed_domains):
            raise PermissionDeniedError(f"{host} is not on the allowed domain list")
        self._check_private(host)

    def check_private_only(self, url: str) -> None:
        """For sub-resources (images, scripts): apply only the private-network rule."""
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
        if host:
            self._check_private(host)

    def _check_private(self, host: str) -> None:
        if self.allow_private:
            return
        shown = f"{host} is a private or local address"
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
            raise PermissionDeniedError(shown + " (set browser_allow_private_hosts to allow)")
        literal = host.strip("[]")
        decoded = _numeric_host_target(literal)
        if _is_internal_ip(literal) or (decoded is not None and _is_internal_ip(decoded)):
            raise PermissionDeniedError(shown + " (set browser_allow_private_hosts to allow)")
        if ":" in literal or decoded is not None:
            return                                              # a public IP literal: nothing to resolve
        if host not in self._dns_cache:
            try:
                self._dns_cache[host] = any(_is_internal_ip(a) for a in self.resolver(host))
            except OSError:
                self._dns_cache[host] = False                   # cannot resolve: the browser cannot connect either
        if self._dns_cache[host]:
            raise PermissionDeniedError(f"{host} resolves to a private address (set browser_allow_private_hosts to allow)")
