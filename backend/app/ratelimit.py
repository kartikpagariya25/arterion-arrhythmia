"""Per-address rate limiting for the endpoints that can be abused, and how the caller's address is found."""
import math
import os
import threading
import time
from typing import Optional

WINDOW_SECONDS = 60.0
MAX_KEYS = 20000
# requests per address per minute, overridable with RATE_LIMIT_<BUCKET>_PER_MIN
DEFAULT_LIMITS = {"login": 20, "register": 10, "upload": 30, "predict": 30}

_hits: dict = {}
_lock = threading.Lock()


def enabled() -> bool:
    return os.environ.get("RATE_LIMIT_DISABLED", "").lower() not in ("1", "true", "yes")


def trust_proxy() -> bool:
    return os.environ.get("TRUST_PROXY", "").lower() in ("1", "true", "yes")


def client_ip(request) -> str:
    """The caller's address. X-Forwarded-For is believed only when TRUST_PROXY is set, and then only the
    entry added by our own proxy (TRUSTED_PROXY_HOPS from the right), never what the client claims."""
    peer = request.client.host if request.client else "unknown"
    if not trust_proxy():
        return peer
    try:
        hops = max(1, int(os.environ.get("TRUSTED_PROXY_HOPS", "1")))
    except ValueError:
        hops = 1
    parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    return parts[-hops] if len(parts) >= hops else peer


def bucket_for(method: str, path: str) -> Optional[str]:
    if method != "POST":
        return None
    if path in ("/auth/login", "/auth/password"):
        return "login"
    if path == "/auth/register":
        return "register"
    if path == "/uploads":
        return "upload"
    if path.endswith(("/predict", "/report", "/predict-video")):
        return "predict"
    return None


def limit_for(bucket: str) -> int:
    try:
        return max(1, int(os.environ.get(f"RATE_LIMIT_{bucket.upper()}_PER_MIN", DEFAULT_LIMITS[bucket])))
    except ValueError:
        return DEFAULT_LIMITS[bucket]


def hit(ip: str, bucket: str, now: Optional[float] = None) -> Optional[int]:
    """Count one request. Returns None when allowed, or the seconds to wait when the address is over its limit."""
    now = time.time() if now is None else now
    limit = limit_for(bucket)
    with _lock:
        if len(_hits) >= MAX_KEYS:
            _prune(now)
        start, count = _hits.get((ip, bucket), (now, 0))
        if now - start >= WINDOW_SECONDS:
            start, count = now, 0
        count += 1
        _hits[(ip, bucket)] = (start, count)
        if count > limit:
            return max(1, math.ceil(start + WINDOW_SECONDS - now))
    return None


def _prune(now: float) -> None:
    for key in [k for k, (start, _) in _hits.items() if now - start >= WINDOW_SECONDS]:
        del _hits[key]
    if len(_hits) >= MAX_KEYS:  # still full of live entries: drop the oldest half
        for key in sorted(_hits, key=lambda k: _hits[k][0])[: len(_hits) // 2]:
            del _hits[key]


def reset() -> None:
    with _lock:
        _hits.clear()
