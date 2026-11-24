"""Guest mode (.claude/guest-mode-plan.md): POST /api/auth/guest, the guest allowance in quota.py, and moving a guest into
the account it signs in to with Google (a new account takes over the guest; an existing one gets its records and usage)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import H, J, signup
from explainer import guests, quota
from explainer.app import create_app
from explainer.db import Explainer, GuestLog, RefreshToken, UsageEvent, User, now_ms
from explainer.middleware import ApiError
from test_google_auth import google, session, sign_in  # noqa: F401  (google is a fixture)

RECORD = {"id": "grec1", "title": "Dropout", "createdAt": 1000, "updatedAt": 2000, "status": "done", "prompt": {"text": "x"},
          "request": {"mode": "concept", "text": "How does dropout work?"}, "steps": {}, "progress": {"visited": [], "answers": {}},
          "chat": [], "spec": {"title": "Dropout", "stages": []}}


@pytest.fixture
def gapp(app, monkeypatch):
    monkeypatch.setenv("GUEST_MODE", "1")
    return create_app()


@pytest.fixture
def gclient(gapp):
    return gapp.test_client()


def c_of(app):
    return app.extensions["explainer"]


def new_guest(client, ip: str = "203.0.113.5") -> dict:
    r = client.post("/api/auth/guest", json={}, headers=H, environ_base={"REMOTE_ADDR": ip})
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def bearer(s: dict) -> dict:
    return {**J, "Authorization": f"Bearer {s['accessToken']}"}


def make(app, user_id: str, n: int = 1, usd: float = 0.01) -> None:
    """n finished explainers for user_id, as /api/generate counts them."""
    c = c_of(app)
    for _ in range(n):
        quota.finish_generation(c.db, quota.start_generation(c.settings, c.db, user_id), usd)


# ---------- the guest route ----------


def test_guest_mode_off_by_default(client):
    assert client.get("/api/auth/options", headers=H).get_json() == {"guest": False, "guestExplainers": 2}
    r = client.post("/api/auth/guest", json={}, headers=H)
    assert r.status_code == 403 and r.get_json()["code"] == "guest_off"


def test_a_guest_gets_a_session(gclient):
    assert gclient.get("/api/auth/options", headers=H).get_json()["guest"] is True
    s = new_guest(gclient)
    assert s["user"]["guest"] is True and s["user"]["email"] is None
    a = s["allowance"]
    assert a["guest"] is True and a["generationsUsed"] == 0 and a["generationsLimit"] == 2
    me = gclient.get("/api/auth/me", headers=bearer(s)).get_json()
    assert me["user"]["guest"] is True
    # The refresh cookie works like any account's.
    assert gclient.post("/api/auth/refresh", json={}, headers=H).get_json()["user"]["id"] == s["user"]["id"]
    # History works for a guest.
    assert gclient.put("/api/explainers/grec1", json=RECORD, headers=bearer(s)).status_code in (200, 201)


def test_new_guests_per_network_are_capped(gapp):
    client = gapp.test_client()
    for _ in range(5):
        new_guest(client, "198.51.100.7")
    r = client.post("/api/auth/guest", json={}, headers=H, environ_base={"REMOTE_ADDR": "198.51.100.8"})  # same /24
    assert r.status_code == 429 and r.get_json()["code"] == "guest_limit"
    new_guest(client, "192.0.2.1")  # another network


# ---------- the guest allowance ----------


def test_two_explainers_then_guest_limit(gapp, gclient):
    c = c_of(gapp)
    uid = new_guest(gclient)["user"]["id"]
    make(gapp, uid, 2)
    with pytest.raises(ApiError) as e:
        quota.start_generation(c.settings, c.db, uid)
    assert e.value.status == 429 and e.value.code == "guest_limit"
    # Even where a signed-in reader past the day's explainers would still get answers.
    with pytest.raises(ApiError) as e:
        quota.start_generation(c.settings, c.db, uid, allow_over=True)
    assert e.value.code == "guest_limit"
    assert quota.allowance(c.settings, c.db, uid)["generationsUsed"] == 2


def test_a_failed_explainer_doesnt_count(gapp, gclient):
    c = c_of(gapp)
    uid = new_guest(gclient)["user"]["id"]
    quota.finish_generation(c.db, quota.start_generation(c.settings, c.db, uid), 0.01, failed=True)
    make(gapp, uid, 2)


def test_two_explainers_whatever_they_cost(gapp, gclient):
    """The count is the promise: a costly first explainer doesn't take the second (GUEST_USD was 0.10 until Nov 24 2026)."""
    c = c_of(gapp)
    uid = new_guest(gclient)["user"]["id"]
    make(gapp, uid, 1, usd=0.20)
    make(gapp, uid, 1, usd=0.20)
    with pytest.raises(ApiError) as e:
        quota.start_generation(c.settings, c.db, uid)
    assert e.value.code == "guest_limit" and "guest explainers" in e.value.message


def test_guest_spend_safety_limit(gapp, gclient):
    c = c_of(gapp)
    assert c.settings.guest_usd == 0.50
    uid = new_guest(gclient)["user"]["id"]
    quota.record(c.settings, c.db, uid, "chat", 0.49)
    quota.check_spend(c.settings, c.db, uid)  # still below
    quota.record(c.settings, c.db, uid, "chat", 0.01)
    with pytest.raises(ApiError) as e:
        quota.check_spend(c.settings, c.db, uid)
    assert e.value.code == "guest_limit" and "AI allowance" in e.value.message


def test_guests_run_without_high_effort(gapp):
    """High (or no effort sent) runs as Medium for a guest; Low stays Low; an account keeps High. Thinking is untouched."""
    from types import SimpleNamespace

    from flask import g

    from explainer.routes.ai import _policy
    with gapp.test_request_context():
        g.user = SimpleNamespace(is_guest=True)
        assert _policy({}, {"effort": "high", "planThinking": True}) == {"effort": "medium", "planThinking": True}
        assert _policy({}, {})["effort"] == "medium"
        assert _policy({}, {"effort": "low"})["effort"] == "low"
        g.user = SimpleNamespace(is_guest=False)
        assert _policy({}, {"effort": "high"})["effort"] == "high"
        assert "effort" not in _policy({}, {})


def test_all_guests_spend_cap(gapp, gclient):
    c = c_of(gapp)
    object.__setattr__(c.settings, "guest_global_daily_usd", 0.05)
    first = new_guest(gclient, "203.0.113.1")["user"]["id"]
    second = new_guest(gclient, "192.0.2.9")["user"]["id"]
    quota.record(c.settings, c.db, first, "chat", 0.05)
    with pytest.raises(ApiError) as e:
        quota.check_spend(c.settings, c.db, second)
    assert e.value.code == "guest_limit" and "full today" in e.value.message


def test_all_guests_cap_survives_clearing_a_guest(gapp):
    """Deleting a guest doesn't free the all-guests cap: its spend is marked as a guest's when written."""
    c = c_of(gapp)
    object.__setattr__(c.settings, "guest_global_daily_usd", 0.05)
    first_client = gapp.test_client()
    s = new_guest(first_client, "203.0.113.1")
    quota.record(c.settings, c.db, s["user"]["id"], "chat", 0.03)
    make(gapp, s["user"]["id"], 1, usd=0.02)
    assert first_client.delete("/api/auth/me", json={}, headers=bearer(s)).status_code == 200
    second = new_guest(gapp.test_client(), "192.0.2.9")["user"]["id"]
    with pytest.raises(ApiError) as e:
        quota.check_spend(c.settings, c.db, second)
    assert e.value.code == "guest_limit" and "full today" in e.value.message


def test_all_guests_cap_survives_signing_in(gapp, google):
    """A guest that signs in keeps its spend in today's all-guests total; the account's later spend isn't a guest's."""
    c = c_of(gapp)
    client = gapp.test_client()
    uid = new_guest(client)["user"]["id"]
    quota.record(c.settings, c.db, uid, "chat", 0.04)
    sign_in(client, google)
    quota.record(c.settings, c.db, uid, "chat", 0.5)  # now an account
    assert quota._guests_usd_today(c.db) == pytest.approx(0.04)


def test_signed_in_accounts_are_unchanged(gapp):
    client = gapp.test_client()
    signup(client, "plain@example.com")
    c = c_of(gapp)
    with c.db.session() as s:
        uid = s.scalar(select(User.id).where(User.email == "plain@example.com"))
    make(gapp, uid, 3)
    a = quota.allowance(c.settings, c.db, uid)
    assert a["guest"] is False and a["generationsUsed"] == 3 and a["generationsLimit"] == 10


# ---------- Continue with Google from a guest ----------


def test_guest_becomes_a_new_google_account(gapp, gclient, google):
    c = c_of(gapp)
    s = new_guest(gclient)
    uid = s["user"]["id"]
    gclient.put("/api/explainers/grec1", json=RECORD, headers=bearer(s))
    make(gapp, uid, 2)
    assert sign_in(gclient, google).headers["Location"] == "/"
    after = session(gclient)
    assert after["user"]["id"] == uid and after["user"]["guest"] is False and after["user"]["email"] == "learner@gmail.com"
    a = after["allowance"]
    assert a["guest"] is False and a["generationsUsed"] == 2 and a["generationsLimit"] == 10
    records = gclient.get("/api/explainers", headers=bearer(after)).get_json()["records"]
    assert [r["id"] for r in records] == ["grec1"]
    with c.db.session() as db:
        user = db.get(User, uid)
        assert user.guest_merged_at is not None and user.google_sub == "google-sub-1"
        # The usage now counts toward the email, like any account's.
        keys = set(db.scalars(select(UsageEvent.email_key).where(UsageEvent.user_id == uid)))
    assert keys == {quota.email_key(c.settings, "learner@gmail.com")}


def test_a_guest_turned_account_ends_the_guest_session(gapp, gclient, google):
    """When the guest row becomes the account, the guest's tokens stop working: only the callback's new session opens it."""
    c = c_of(gapp)
    s = new_guest(gclient)
    uid = s["user"]["id"]
    sign_in(gclient, google)
    assert gclient.get("/api/auth/me", headers=bearer(s)).status_code == 401  # the guest's access token
    with c.db.session() as db:
        live = list(db.scalars(select(RefreshToken).where(RefreshToken.user_id == uid, RefreshToken.revoked_at.is_(None))))
    assert len(live) == 1  # the callback's, not the guest's
    assert session(gclient)["user"]["id"] == uid  # this browser stays signed in


def test_guest_sessions_are_short(gapp, gclient, google):
    """A guest's refresh token and cookie last GUEST_REFRESH_DAYS (2), renewed on refresh; an account's REFRESH_TOKEN_DAYS."""
    c = c_of(gapp)
    day = 86_400_000
    r = gclient.post("/api/auth/guest", json={}, headers=H, environ_base={"REMOTE_ADDR": "203.0.113.5"})
    uid = r.get_json()["user"]["id"]
    assert "Max-Age=172800" in r.headers["Set-Cookie"]

    def expiry() -> int:
        with c.db.session() as db:
            return db.scalar(select(RefreshToken.expires_at).where(RefreshToken.user_id == uid, RefreshToken.revoked_at.is_(None)))

    assert abs(expiry() - (now_ms() + 2 * day)) < 60_000
    r = gclient.post("/api/auth/refresh", json={}, headers=H)
    assert r.status_code == 200 and "Max-Age=172800" in r.headers["Set-Cookie"]
    assert abs(expiry() - (now_ms() + 2 * day)) < 60_000
    sign_in(gclient, google)  # now an account: the normal lifetime
    assert abs(expiry() - (now_ms() + c.settings.refresh_days * day)) < 60_000


def test_guest_moves_into_an_existing_account(gapp, google):
    c = c_of(gapp)
    other = gapp.test_client()
    sign_in(other, google)
    account = session(other)["user"]["id"]
    make(gapp, account, 1)

    client = gapp.test_client()
    s = new_guest(client)
    guest_id = s["user"]["id"]
    client.put("/api/explainers/grec1", json=RECORD, headers=bearer(s))
    make(gapp, guest_id, 2)
    assert sign_in(client, google).headers["Location"] == "/"
    after = session(client)
    assert after["user"]["id"] == account
    assert after["allowance"]["generationsUsed"] == 3  # 7 left today
    with c.db.session() as db:
        assert db.get(User, guest_id) is None
        assert db.scalar(select(Explainer.user_id).where(Explainer.id == "grec1")) == account
        assert db.get(User, account).guest_merged_at is not None


def test_sign_in_without_a_guest_is_unchanged(gapp, gclient, google):
    assert sign_in(gclient, google).headers["Location"] == "/"
    assert session(gclient)["user"]["guest"] is False


def test_a_signed_in_account_is_never_merged(gapp, google):
    """A browser signed in to an account (not a guest) carries no guest through Google sign-in."""
    c = c_of(gapp)
    client = gapp.test_client()
    signup(client, "pw@example.com")
    with c.db.session() as s:
        pw_id = s.scalar(select(User.id).where(User.email == "pw@example.com"))
    sign_in(client, google)
    with c.db.session() as s:
        assert s.get(User, pw_id) is not None


def test_guest_log_outcomes(gapp, google):
    c = c_of(gapp)
    new_client = gapp.test_client()
    first = new_guest(new_client)["user"]["id"]
    make(gapp, first, 2)
    sign_in(new_client, google)

    other = gapp.test_client()
    other_guest = new_guest(other, "192.0.2.4")["user"]["id"]
    make(gapp, other_guest, 1)
    sign_in(other, google)  # the same Google account: now an existing one
    with c.db.session() as s:
        a, b = s.get(GuestLog, first), s.get(GuestLog, other_guest)
        assert (a.outcome, a.account_id, a.explainers) == ("account_new", first, 2)
        assert (b.outcome, b.account_id, b.explainers) == ("account_existing", first, 1)


# ---------- step 4: share, clear, prune ----------


def test_guests_cant_share(gapp, gclient):
    s = new_guest(gclient)
    gclient.put("/api/explainers/grec1", json=RECORD, headers=bearer(s))
    r = gclient.post("/api/share", json={"recordId": "grec1"}, headers=bearer(s))
    assert r.status_code == 403 and r.get_json()["code"] == "guest_share"
    # An account still shares.
    other = gapp.test_client()
    a = signup(other, "sharer@example.com")
    other.put("/api/explainers/grec1", json=RECORD, headers=a)
    assert other.post("/api/share", json={"recordId": "grec1"}, headers=a).status_code == 200


def test_clear_guest_data(gapp, gclient):
    c = c_of(gapp)
    s = new_guest(gclient)
    uid = s["user"]["id"]
    gclient.put("/api/explainers/grec1", json=RECORD, headers=bearer(s))
    make(gapp, uid, 1)
    r = gclient.delete("/api/auth/me", json={}, headers=bearer(s))
    assert r.status_code == 200, r.get_json()
    with c.db.session() as db:
        assert db.get(User, uid) is None
        assert db.scalar(select(Explainer.id).where(Explainer.user_id == uid)) is None
        assert db.scalar(select(UsageEvent.user_id).where(UsageEvent.kind == "generate")) is None  # kept, without a user
        assert (db.get(GuestLog, uid).outcome, db.get(GuestLog, uid).explainers) == ("cleared", 1)
    # An account still has to type its email.
    other = gapp.test_client()
    a = signup(other, "keep@example.com")
    assert other.delete("/api/auth/me", json={}, headers=a).status_code == 403


def test_prune_unreachable_guests(gapp):
    c = c_of(gapp)
    ended = new_guest(gapp.test_client(), "192.0.2.1")["user"]["id"]
    kept = new_guest(gapp.test_client(), "192.0.2.2")["user"]["id"]
    young = new_guest(gapp.test_client(), "192.0.2.3")["user"]["id"]
    old = now_ms() - 2 * guests.DAY_MS
    with c.db.session() as s:
        for uid in (ended, kept):
            s.get(User, uid).created_at = old
        s.query(RefreshToken).filter(RefreshToken.user_id.in_([ended, young])).update({"revoked_at": now_ms()})
    assert guests.prune(c.db) == 1
    with c.db.session() as s:
        assert s.get(User, ended) is None and s.get(GuestLog, ended).outcome == "pruned"
        assert s.get(User, kept) is not None  # a live session
        assert s.get(User, young) is not None  # less than a day old


def test_metrics(gapp, google):
    c = c_of(gapp)
    signed = gapp.test_client()
    a = new_guest(signed, "192.0.2.1")["user"]["id"]
    make(gapp, a, 2)
    sign_in(signed, google)
    b = new_guest(gapp.test_client(), "192.0.2.2")["user"]["id"]
    make(gapp, b, 1)
    gone = new_guest(gapp.test_client(), "192.0.2.3")["user"]["id"]
    with c.db.session() as s:
        s.get(User, gone).created_at = now_ms() - 2 * guests.DAY_MS
        s.query(RefreshToken).filter(RefreshToken.user_id == gone).update({"revoked_at": now_ms()})
    guests.prune(c.db)
    m = guests.metrics(c.db, 30)
    assert (m["guests"], m["madeOne"], m["madeTwo"], m["signedIn"], m["signedInNew"], m["pruned"], m["live"]) == (3, 2, 1, 1, 1, 1, 1)
    assert m["signedInAfterTwoPct"] == 100.0 and m["cameBack"] == 0
    # The account makes one the next day: it came back.
    with c.db.session() as s:
        s.add(UsageEvent(user_id=a, kind="generate", usd=0.0, created_at=now_ms() + guests.DAY_MS))
    assert guests.metrics(c.db, 30, now=now_ms() + guests.DAY_MS)["cameBack"] == 1
