"""The caller's IP address, for rate limiting."""

from __future__ import annotations

import ipaddress

from starlette.requests import Request

from backend.utils.config import get_settings


def client_ip(request: Request) -> str:
    """The address to rate-limit by.

    Behind a proxy the socket peer is the proxy, so all visitors would share one
    limit. `CLIENT_IP_HEADER` names the header the hosting proxy sets (Railway:
    `X-Real-IP`). It is off by default because a header no proxy overwrites can
    be forged by the client to get a fresh limit on every request.

    If a proxy appended to a list, only the last entry is its own. IPv6 is
    reduced to its /64, which is what a single customer normally controls.
    """
    peer = request.client.host if request.client else "unknown"
    header = get_settings().CLIENT_IP_HEADER
    candidate = request.headers.get(header, "").rsplit(",", 1)[-1].strip() if header else ""
    try:
        ip = ipaddress.ip_address(candidate or peer)
    except ValueError:
        return peer
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)
