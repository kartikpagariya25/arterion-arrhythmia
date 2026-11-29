"""An append-only record of security-relevant events: who signed in, who looked at which patient's data.

Never stores passwords, tokens or analysis contents. Writing to it can never make a request fail.
"""
import logging
from typing import List, Optional

from . import db
from .history import now_iso

log = logging.getLogger("arterion.audit")


def record(action: str, actor_id: Optional[int] = None, target: Optional[str] = None, ip: Optional[str] = None) -> None:
    try:
        with db.connect() as conn:
            conn.execute("INSERT INTO audit_log (ts, actor_id, action, target, ip) VALUES (?, ?, ?, ?, ?)",
                         (now_iso(), actor_id, action[:40], (target or "")[:200] or None, (ip or "")[:64] or None))
    except Exception:
        log.exception("could not write the audit log")


def recent(limit: int = 50) -> List[dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT id, ts, actor_id, action, target, ip FROM audit_log ORDER BY id DESC LIMIT ?",
                            (max(1, min(int(limit), 1000)),)).fetchall()
    return [dict(r) for r in rows]


def purge(days: int = 365) -> int:
    """Delete entries older than the retention period. Returns how many were removed."""
    from datetime import datetime, timedelta, timezone

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    with db.connect() as conn:
        return conn.execute("DELETE FROM audit_log WHERE ts < ?", (cutoff,)).rowcount
