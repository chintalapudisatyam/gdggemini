"""Session authentication, rate limiting, and HTTP security header helpers."""

from __future__ import annotations

from collections import defaultdict, deque
import secrets
import time
from typing import Optional

from fastapi import HTTPException, Request, Response

from app.config import APP_ENV
from app.models import Member, Trip

SESSION_COOKIE_PREFIX = "tripsplit_member_"

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' https://unpkg.com; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://unpkg.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data: https://*.tile.openstreetmap.org https://unpkg.com; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


class SlidingWindowRateLimiter:
    """In-memory per-client sliding-window rate limiter for public/sensitive endpoints."""

    def __init__(self, max_requests: int = 120, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        bucket = self._hits[key]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= self.max_requests:
            raise HTTPException(
                status_code=429,
                detail="Too many requests. Please wait a moment and try again.",
            )
        bucket.append(now)

    def reset(self) -> None:
        self._hits.clear()


join_rate_limiter = SlidingWindowRateLimiter(max_requests=60, window_seconds=60)
write_rate_limiter = SlidingWindowRateLimiter(max_requests=120, window_seconds=60)


def client_key(request: Request, scope: str) -> str:
    """Derive a rate-limit key from forwarded or direct client IP and endpoint scope."""
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    host = forwarded or (request.client.host if request.client else "unknown")
    return f"{scope}:{host}"


def is_https_request(request: Request) -> bool:
    """Return True when the request arrived over HTTPS (directly or via reverse proxy)."""
    return (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
        or APP_ENV == "production"
    )


def apply_security_headers(request: Request, response: Response) -> None:
    """Attach defensive HTTP security and cache headers to every response."""
    path = request.url.path
    if path.startswith("/api/trips"):
        response.headers["Cache-Control"] = "private, no-store"
    elif path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "public, max-age=3600")

    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    if is_https_request(request):
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"


def session_cookie_name(trip_id: int) -> str:
    """Return the per-trip HttpOnly session cookie name."""
    return f"{SESSION_COOKIE_PREFIX}{trip_id}"


def set_session_cookie(response: Response, request: Request, trip_id: int, token: str) -> None:
    """Set an HttpOnly, SameSite=Strict session cookie scoped to /api/trips."""
    response.set_cookie(
        session_cookie_name(trip_id),
        token,
        httponly=True,
        secure=is_https_request(request),
        samesite="strict",
        path="/api/trips",
        max_age=60 * 60 * 24 * 90,
    )


def resolve_actor(trip: Trip, request: Request) -> Optional[Member]:
    """Resolve the authenticated trip member from demo header, session header, or cookie."""
    if trip.is_demo and (demo_member_id := request.headers.get("X-Member-Id")):
        return next((member for member in trip.members if str(member.id) == demo_member_id), None)
    token = request.headers.get("X-Session-Token") or request.cookies.get(session_cookie_name(trip.id))
    if token and token.isascii():
        for member in trip.members:
            if member.session_token and secrets.compare_digest(member.session_token, token):
                return member
    return None


def require_actor(trip: Trip, request: Request) -> Member:
    """Require an authenticated member of the trip, else raise HTTP 401."""
    actor = resolve_actor(trip, request)
    if actor is None:
        raise HTTPException(status_code=401, detail="Join the trip using its invite link or code first.")
    return actor


def require_admin(trip: Trip, request: Request) -> Member:
    """Require an authenticated trip admin, else raise HTTP 403."""
    actor = require_actor(trip, request)
    if actor.role != "admin":
        raise HTTPException(status_code=403, detail="Only a Trip Admin can perform this action.")
    return actor
