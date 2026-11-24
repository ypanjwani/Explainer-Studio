"""Guest mode (.claude/guest-mode-plan.md): everything about guests that isn't a route or a quota.

A guest is an account with no email (users.is_guest), made by POST /api/auth/guest. Here:
  live / merge   moving a guest into the account it signs in to with Google (routes/auth.py _google_user)
  log_new / log_end   guest_log, one row per guest that outlives it, for the numbers below
  prune          deleting guests that can never be reached again (no live refresh token), run now and then
  metrics        how many guests tried, made 1 or 2 explainers, signed in, came back (server/scripts/guest_metrics.py)
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

from sqlalchemy import exists, func, select, update

from .db import Database, Explainer, Generation, GuestLog, PageLine, PageVersion, RefreshToken, SectionNote, Share, UsageEvent, User, now_ms

log = logging.getLogger("explainer")

DAY_MS = 86_400_000
PRUNE_AFTER_MS = DAY_MS  # a guest younger than this is never pruned, even signed out
PRUNE_EVERY_S = 3600  # prune runs at most this often per process (from POST /api/auth/guest)

# Every table whose rows belong to a user and move with a guest into the account it signs in to. Record ids are made at
# random in the browser, so they don't collide with the account's own.
_TABLES = (Explainer, Generation, PageLine, PageVersion, SectionNote, Share)


def live(s, guest_id: str | None) -> User | None:
    """The guest with this id, if it is still a guest and active."""
    if not guest_id:
        return None
    user = s.get(User, guest_id)
    return user if user is not None and user.is_guest and user.is_active else None


def _explainers(s, user_id: str) -> int:
    return int(s.scalar(select(func.count()).select_from(UsageEvent).where(
        UsageEvent.user_id == user_id, UsageEvent.kind == "generate")) or 0)


def log_new(s, user: User) -> None:
    s.add(GuestLog(guest_id=user.id, created_at=user.created_at or now_ms(), net=user.signup_net))


def log_end(s, guest: User, outcome: str, account_id: str | None = None) -> None:
    """Record how a guest ended. Call before its usage is moved or it is deleted (its explainers are counted now)."""
    row = s.get(GuestLog, guest.id)
    if row is None:  # a guest made before guest_log existed
        row = GuestLog(guest_id=guest.id, created_at=guest.created_at or now_ms(), net=guest.signup_net)
        s.add(row)
    row.ended_at, row.outcome, row.account_id, row.explainers = now_ms(), outcome, account_id, _explainers(s, guest.id)


def merge(s, guest: User, target: User, key: str | None) -> None:
    """Move a guest's records and usage into target (an existing account) and delete the guest (its sessions go with it).
    key: the account's quota.email_key. The usage keeps counting: today's guest explainers are the account's."""
    log_end(s, guest, "account_existing", target.id)
    for table in _TABLES:
        s.execute(update(table).where(table.user_id == guest.id).values(user_id=target.id))
    s.execute(update(UsageEvent).where(UsageEvent.user_id == guest.id).values(user_id=target.id, email_key=key))
    target.guest_merged_at = now_ms()
    s.flush()
    s.delete(guest)
    log.info("moved guest %s into account %s", guest.id, target.id)


def prune(db: Database, now: int | None = None, limit: int = 200) -> int:
    """Delete guests older than a day with no live refresh token: refresh tokens last REFRESH_TOKEN_DAYS and ending the
    session revokes them, so such a guest can never be reached again. Its records go with it; its usage rows stay
    (user_id SET NULL), so its spend still counts toward the network and global caps. Returns how many were deleted."""
    now = now_ms() if now is None else now
    live_token = exists().where(RefreshToken.user_id == User.id, RefreshToken.revoked_at.is_(None), RefreshToken.expires_at > now)
    with db.session() as s:
        gone = list(s.scalars(select(User).where(User.is_guest.is_(True), User.created_at < now - PRUNE_AFTER_MS, ~live_token).limit(limit)))
        for user in gone:
            log_end(s, user, "pruned")
            s.delete(user)
    if gone:
        log.info("pruned %d unreachable guests", len(gone))
    return len(gone)


_last_prune = 0.0
_prune_lock = threading.Lock()


def maybe_prune(db: Database) -> None:
    """prune(), at most once every PRUNE_EVERY_S per process (no scheduler: POST /api/auth/guest calls this)."""
    global _last_prune
    with _prune_lock:
        if time.time() - _last_prune < PRUNE_EVERY_S:
            return
        _last_prune = time.time()
    try:
        prune(db)
    except Exception:  # never fail a guest sign-up over housekeeping
        log.exception("pruning guests failed")


def _day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def metrics(db: Database, days: int = 30, now: int | None = None) -> dict:
    """The guest-mode numbers for guests made in the last `days` days (UTC)."""
    now = now_ms() if now is None else now
    start = now - days * DAY_MS
    with db.session() as s:
        rows = list(s.scalars(select(GuestLog).where(GuestLog.created_at >= start).order_by(GuestLog.created_at)))
        made: dict[str, int] = {}
        came_back = 0
        for r in rows:
            made[r.guest_id] = r.explainers if r.ended_at is not None and r.explainers is not None else _explainers(s, r.guest_id)
            if r.outcome in ("account_new", "account_existing") and r.account_id and r.ended_at:
                next_day = r.ended_at // DAY_MS * DAY_MS + DAY_MS
                if s.scalar(select(func.count()).select_from(UsageEvent).where(
                        UsageEvent.user_id == r.account_id, UsageEvent.kind == "generate", UsageEvent.created_at >= next_day)):
                    came_back += 1
    per_day: dict[str, int] = {}
    for r in rows:
        per_day[_day(r.created_at)] = per_day.get(_day(r.created_at), 0) + 1
    signed = [r for r in rows if r.outcome in ("account_new", "account_existing")]
    two = [r for r in rows if made[r.guest_id] >= 2]
    pct = lambda a, b: round(100 * a / b, 1) if b else 0.0  # noqa: E731
    return {
        "days": days,
        "guests": len(rows),
        "perDay": per_day,
        "madeOne": sum(1 for r in rows if made[r.guest_id] >= 1),
        "madeTwo": len(two),
        "signedIn": len(signed),
        "signedInNew": sum(1 for r in signed if r.outcome == "account_new"),
        "signedInExisting": sum(1 for r in signed if r.outcome == "account_existing"),
        "signedInPct": pct(len(signed), len(rows)),
        "signedInAfterTwoPct": pct(sum(1 for r in two if r.outcome in ("account_new", "account_existing")), len(two)),
        "cameBack": came_back,
        "cleared": sum(1 for r in rows if r.outcome == "cleared"),
        "pruned": sum(1 for r in rows if r.outcome == "pruned"),
        "live": sum(1 for r in rows if r.outcome is None),
    }
