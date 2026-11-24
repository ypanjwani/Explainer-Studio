"""The database: SQLAlchemy models and sessions. Postgres in production, SQLite in development and tests.

Tables:
  users           an account (email; a bcrypt hash for password accounts, google_sub for Google ones); token_version invalidates every access token at once
  refresh_tokens  one row per refresh cookie, stored as a SHA-256 hash; rotated on every use (family_id links a chain)
  explainers      the reader's history: one row per ExplainerRecord, the whole record as JSON (the browser's shape)
  generations     what the server knows about a running or finished generation, so a reload can pick it up
  usage_events    every AI call a user paid for (generations, chat, edit, route, section): quotas read it
  user_preferences a reader's saved preferences (Feedback), added to the planner for that reader's pages only
  feedback        each Feedback message and what it became (a page change request and/or a preference)
  paper_cache     a paper's section filter and summaries, keyed by a hash of its text, shared by every user
  page_index      a page's map for follow-ups v2 (page_index.py), keyed by a hash of the page
  shares          a public "Share link" (/s/<id>): a copy of one explainer's spec, one per (user, record)
  page_versions   every version of a page (versions.py): the whole page gzip-compressed, its parent and a short log
  page_lines      one per page line (a page and its revisions): the next version number, never reused
  section_notes   each section's part of a main file (modes/followup/main_file.py), per user, keyed by its content
  guest_log       one row per guest (guests.py): when it was made, how it ended and how many explainers it made; kept
                  after the guest is deleted or merged, for the guest-mode numbers (server/scripts/guest_metrics.py)

Schema changes go through Alembic (server/migrations); tests build the tables with create_all.
"""

from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy import JSON, BigInteger, Boolean, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, create_engine, event, false
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    # Normalized: trimmed, lower-case. None only for a guest (guest mode, migration 0013) until it signs in with Google.
    email: Mapped[str | None] = mapped_column(String(254), unique=True, index=True, nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(100), nullable=True)  # None: a Google-only account
    # Google's stable account id ("sub"); the email can change on Google's side, this never does.
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True, index=True, nullable=True)
    email_verified_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # set when Google vouches for it
    token_version: Mapped[int] = mapped_column(Integer, default=0)
    plan: Mapped[str] = mapped_column(String(20), default="free")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    last_login_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The network the account was made from (middleware.network_of); usage is capped per network (audit F04).
    signup_net: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Guest mode (.claude/guest-mode-plan.md): a guest is an account with no email, made by POST /api/auth/guest, with
    # GUEST_EXPLAINERS explainers in all. guest_merged_at: when a guest signed in with Google and became (or moved into) this account.
    is_guest: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    guest_merged_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    family_id: Mapped[str] = mapped_column(String(32), index=True)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    expires_at: Mapped[int] = mapped_column(BigInteger)
    revoked_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    replaced_by: Mapped[str | None] = mapped_column(String(32), nullable=True)  # set when rotated: reusing it means theft
    user_agent: Mapped[str] = mapped_column(String(200), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")


class Explainer(Base):
    __tablename__ = "explainers"
    # Record ids are made in the browser, so they are only unique per user.
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200))
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    size: Mapped[int] = mapped_column(Integer, default=0)  # bytes of data, for the per-user storage cap
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)  # the record's own updatedAt (browser clock)
    saved_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)  # server clock, last write


class Generation(Base):
    __tablename__ = "generations"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    record_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(20))  # running | done | error
    steps: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    spec: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Also carries a follow-up's answer, question or new-topic reply (prefixes in history.py), so it is Text (migration 0012):
    # at String(1000) answers were cut mid-word.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    # The version this run makes (history.version_meta): {line, base, kind, number?, request}, plus "version" once saved.
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class UsageEvent(Base):
    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_user_time", "user_id", "created_at"), Index("ix_usage_time", "created_at"),
                      Index("ix_usage_net_time", "net", "created_at"), Index("ix_usage_email_time", "email_key", "created_at"))
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    # SET NULL, not CASCADE: a deleted account's spend must stay in the ledger, or deleting and
    # re-registering would erase it from the global daily cap (audit F01).
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(20))  # generate | generate-failed | chat | edit | route | section | formula | feedback
    usd: Mapped[float] = mapped_column(Float, default=0.0)
    finished: Mapped[bool] = mapped_column(Boolean, default=True)  # a generation is unfinished while it runs
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    # The user's signup_net, copied in so the per-network cap survives account deletion (audit F01/F04).
    net: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # A keyed hash of the user's email (quota.email_key), so deleting the account and registering the same
    # address again doesn't reset the daily allowance (audit F25). Not reversible without the server secret.
    email_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Spent by a guest (guest mode, migration 0015). Set once when the row is written and never changed, so the spend of
    # all guests today (GUEST_GLOBAL_DAILY_USD) still counts after a guest is deleted, pruned or signs in.
    guest: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class UserPreference(Base):
    """A short, general preference the reader saved through Feedback (feedback.py). Only this user's pages use it:
    active ones are added to the planner's hint. Deleted with the account."""
    __tablename__ = "user_preferences"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    text: Mapped[str] = mapped_column(String(200))
    topic: Mapped[str] = mapped_column(String(20))  # visuals | controls | level | length | tone | other
    status: Mapped[str] = mapped_column(String(12), default="active")  # active | off | replaced
    feedback_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class Feedback(Base):
    """One Feedback message about a page and what it became: a plan of changes for that page and/or a preference.
    Its cost is in usage_events (kind "feedback"). Deleted with the account."""
    __tablename__ = "feedback"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    record_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    text: Mapped[str] = mapped_column(String(1000))
    page_request: Mapped[str] = mapped_column(String(1000), default="")
    preference_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    # Feedback v2: what the app understood (changes, keep, pageWide, question, the page's stage ids) and what the
    # reader confirmed before running it ({targets, keep, pageWide}); None until confirmed.
    plan: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    confirmed: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class PaperCache(Base):
    __tablename__ = "paper_cache"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON)
    hits: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    used_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class PageIndex(Base):
    """Follow-ups v3 (page_index.py): a page's map, keyed by a hash of its JSON. Holds only what the page already says,
    so it is shared like paper_cache; unused entries are pruned after 30 days."""
    __tablename__ = "page_index"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    used_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class Share(Base):
    """A public link to one explainer (routes/share.py): anyone with /s/<id> can view the copied spec. Sharing the
    same explainer again updates the copy and keeps the id. Deleted with the explainer or the account."""
    __tablename__ = "shares"
    __table_args__ = (Index("ix_shares_user_record", "user_id", "record_id", unique=True),)
    id: Mapped[str] = mapped_column(String(16), primary_key=True)  # random, hard to guess (secrets.token_urlsafe)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    record_id: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(200))
    spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    size: Mapped[int] = mapped_column(Integer, default=0)  # bytes of spec
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class PageLine(Base):
    """One page line: a page (a new explainer, or a new-topic page in a conversation) and all its revisions. Its id is
    the line's first record id. next_version only grows, so a number is never reused, even after a delete."""
    __tablename__ = "page_lines"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    line: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread: Mapped[str | None] = mapped_column(String(64), nullable=True)  # the conversation it belongs to
    next_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class PageVersion(Base):
    """One version of a page (versions.py). The whole page, gzip-compressed canonical JSON. A deleted record's version
    is a tombstone: payload cleared, the row (number, parent, log, section ids) kept."""
    __tablename__ = "page_versions"
    __table_args__ = (Index("ix_page_versions_user_record", "user_id", "record_id"),)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    line: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    record_id: Mapped[str] = mapped_column(String(64))
    parent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(10))  # new | change | revert
    payload: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    main_file: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)  # follow-ups v5 phase 2
    section_ids: Mapped[list[Any]] = mapped_column(JSON, default=list)
    log: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    size: Mapped[int] = mapped_column(Integer, default=0)  # bytes of payload, for the per-user storage cap
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class SectionNote(Base):
    """Follow-ups v5 (modes/followup/main_file.py): one section's part of a main file (code part, playground readings,
    AI meaning), keyed by a hash of the section's content. Per user (deleted with the account); pruned when unused."""
    __tablename__ = "section_notes"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    note: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    used_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class GuestLog(Base):
    """Guest mode (guests.py): one row per guest, with no foreign keys, so it outlives the guest (merged into an account,
    cleared or pruned). outcome: None while live, else account_new | account_existing | cleared | pruned."""
    __tablename__ = "guest_log"
    __table_args__ = (Index("ix_guest_log_created", "created_at"),)
    guest_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    net: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ended_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)
    account_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    explainers: Mapped[int | None] = mapped_column(Integer, nullable=True)  # its explainers, counted when it ended


class Database:
    def __init__(self, url: str):
        kw: dict[str, Any] = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            kw["connect_args"] = {"check_same_thread": False}  # generations write from worker threads
            if ":memory:" in url or url in ("sqlite://", "sqlite:///"):
                kw["poolclass"] = StaticPool  # one shared in-memory database (tests)
        self.engine: Engine = create_engine(url, **kw)
        if url.startswith("sqlite"):
            @event.listens_for(self.engine, "connect")
            def _fk(conn, _record):  # SQLite enforces foreign keys (account deletion cascades) only when asked
                conn.execute("PRAGMA foreign_keys=ON")
        self._session = sessionmaker(self.engine, expire_on_commit=False)

    def create_all(self) -> None:
        Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """One unit of work: commits on success, rolls back on any error."""
        s = self._session()
        try:
            yield s
            s.commit()
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()
