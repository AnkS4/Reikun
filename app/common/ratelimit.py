"""
Tiny in-memory, per-client rate limiter for the public API.

Why: `/explain*` spends LLM quota (shared by every visitor) and `/search` burns
CPU on embedding — on a public Cloud Run URL one script can exhaust either.
State is per process, so with N instances the effective limit is N times that —
fine as an abuse brake, not as a billing guarantee.

Client identity: behind a reverse proxy the socket peer is the proxy, so the
real client comes from `X-Forwarded-For`. Each proxy *appends* the address it
saw, so the only trustworthy entry is the one added by our own proxy — counted
from the right (`trusted_hops`). Entries further left are client-supplied and
spoofable, so they are ignored.

When traffic flows through our own edge proxy (the Cloudflare Worker), XFF
ends with the proxy's *egress* address — shared by every visitor — so that can
no longer name the caller. Our proxy instead states the client IP directly in
`X-Reikun-Client` and signs it with `X-Reikun-Proxy` (the shared
PROXY_IDENTITY_TOKEN); the header is accepted only with a matching token, so
a caller without the secret gets the XFF path as before.
"""

from __future__ import annotations

import ipaddress
import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from hmac import compare_digest

from fastapi import HTTPException, Request

from app.config import PROXY_IDENTITY_TOKEN


def _signed_client_ip(request: Request) -> str:
    """The IP our edge proxy states for this request, if it signed it and the
    secret is configured. The token check is what makes the header safe: a
    caller reaching the API directly can set any header it likes, but not ours.
    """
    stated = request.headers.get("x-reikun-client", "").strip()
    if not stated or not PROXY_IDENTITY_TOKEN:
        return ""
    # compare_digest on str requires ASCII-only text; header values are
    # attacker-controlled, so compare bytes (never raises, only ever differs).
    signed = request.headers.get("x-reikun-proxy", "").encode("utf-8", "replace")
    token = PROXY_IDENTITY_TOKEN.encode("utf-8")
    if compare_digest(signed, token):
        return stated
    return ""


class SlidingWindowLimiter:
    """At most `limit` hits per `window_s` seconds for each key."""

    def __init__(
        self,
        limit: int,
        window_s: float = 60.0,
        *,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window_s = window_s
        self.max_keys = max_keys
        self._clock = clock
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def hit(self, key: str) -> float:
        """Record a request. Returns 0.0 if allowed, else seconds until a slot frees up."""
        with self._lock:
            now = self._clock()
            cutoff = now - self.window_s
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.limit:
                return max(q[0] + self.window_s - now, 0.001)
            q.append(now)
            self._hits.move_to_end(key)
            if len(self._hits) > self.max_keys:
                self._prune(cutoff)
            return 0.0

    def _prune(self, cutoff: float) -> None:
        """Drop idle clients so a crawl from many IPs can't grow memory without bound.
        If nothing is idle, evict the least-recently-active keys instead — an
        attack whose keys never go idle must not defeat the cap."""
        while self._hits:
            oldest = next(iter(self._hits.values()))
            if len(self._hits) <= self.max_keys and oldest[-1] > cutoff:
                break
            self._hits.popitem(last=False)


def client_ip(request: Request, trusted_hops: int = 0) -> str:
    forwarded = _signed_client_ip(request)
    if forwarded:
        return forwarded
    xff = request.headers.get("x-forwarded-for")
    if xff and trusted_hops > 0:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if len(parts) >= trusted_hops:
            return parts[-trusted_hops]
        # Fewer entries than trusted hops: the header is incomplete/possibly
        # forged, so don't trust any of it — fall back to the socket peer.
    return request.client.host if request.client else "unknown"


def rate_limit_key(ip: str) -> str:
    """The identity a client is counted under: IPv4 as-is, IPv6 by its /64.

    An IPv6 end site usually gets a whole /64 (or more), so keying on the full
    address would let one client rotate through 2^64 identities. IPv4-mapped
    IPv6 (::ffff:1.2.3.4) counts as the IPv4 address. Unparseable values
    ("unknown", test hosts) are used verbatim.
    """
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return ip
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.IPv6Network((addr, 64), strict=False))
    return str(addr)


_BUCKETS: dict[str, SlidingWindowLimiter] = {}
# Every limiter a dependency created, so a test run can reset them all.
LIMITERS: list[SlidingWindowLimiter] = []


def rate_limited(per_minute: int, trusted_hops: int = 0, *, bucket: str | None = None) -> Callable[..., object]:
    """FastAPI dependency factory: 429 + Retry-After once a client exceeds `per_minute`.
    `per_minute <= 0` disables the limit. Dependencies created with the same
    `bucket` name share one limiter, so the API and both Lite editions count
    a client's searches together; without a name each dependency counts alone."""
    if per_minute <= 0:

        async def _unlimited() -> None:
            return None

        return _unlimited

    limiter = SlidingWindowLimiter(per_minute) if bucket is None else _BUCKETS.setdefault(
        bucket, SlidingWindowLimiter(per_minute))
    LIMITERS.append(limiter)

    async def _check(request: Request) -> None:
        wait = limiter.hit(rate_limit_key(client_ip(request, trusted_hops)))
        if wait:
            raise HTTPException(
                429,
                "Too many requests — please wait a few seconds and try again.",
                headers={"Retry-After": str(math.ceil(wait))},
            )

    return _check
