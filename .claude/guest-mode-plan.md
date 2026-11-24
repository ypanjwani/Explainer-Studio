# Guest mode plan (Nov 23 2026; steps 1–5 built Nov 23 2026)

## Status

All five steps are built (`server/explainer/guests.py`, `routes/auth.py`, `quota.py`, migrations 0013–0014, `app/src/auth.ts`,
`shell/app.ts`, `shell/account.ts`; tests `server/tests/test_guest.py`). Changes from the plan below:
- **Guests at their limit are refused outright** (429 `guest_limit`), even for answers. Signed-in readers past the day's
  explainers still get answer-only replies, but those say "come back tomorrow", which is wrong for a guest, so nothing
  under `modes/` changed.
- **Merge** is in `guests.merge`; the guest id travels in the Google state cookie (the refresh cookie is Strict).
- **Cleanup:** prune deletes guests over a day old with **no live refresh token** (ended, or unused past
  `REFRESH_TOKEN_DAYS`), at most hourly from `POST /api/auth/guest`. It doesn't use a fixed 30 days of inactivity.
- **Metrics:** `server/scripts/guest_metrics.py`, from a `guest_log` table (one row per guest, kept after merges and
  deletes), since merged or pruned guests leave no `users` row. No `users.guest_merged_at`-only counting.
- **Guest account panel:** "Delete guest explainers and end session" (deletes); there is no separate "end session"
  that leaves data behind.

Still open: whether the $0.10 guest cap is enough for 2 Explorer pages on High with Thinking (check real costs); classroom
or office networks hitting the 5-guest cap; **publish the Google app (out of Testing) before turning guest mode on in production.**

## Goal

During validation, anyone who opens ClariTale can make **2 explainers without signing in**. Those 2 come out of
the normal daily 10, so after signing in the same person has **8 left today**. Once a guest has used both, the
only way on is "Continue with Google", and their guest pages move into the account.

## What the reader sees

1. **The app opens straight into the composer.** No sign-in wall and no "Guest or Sign in?" screen. The top bar
   has a "Sign in" button. The composer shows `Guest · 2 of 2 explainers left`.
2. **First send:** the app quietly creates a guest session, then builds as usual.
3. **After each finished guest explainer,** a small banner shows: "Sign in with Google to keep this page and get 8 more today."
4. **At 2 of 2,** the composer is locked: "You've used your 2 guest explainers. Continue with Google to keep going."
   Answers that make no page (intake `answer`, v5 answers) still work.
5. **Signing in** opens the account with the guest's pages already in the sidebar, and the meter shows 2 of 10 used.

## Rules

| Rule | Value (env) | Why |
|---|---|---|
| Guest mode on/off | `GUEST_MODE=1` | Turn it off without a deploy if abused |
| Explainers per guest, **in total** (not per day) | `GUEST_EXPLAINERS=2` | Stops "stay a guest forever" |
| AI spend per guest, in total | `GUEST_USD=0.50` | A safety limit only (Nov 24 2026; was 0.10, which could end a guest after one explainer): the promise is the 2 explainers whatever they cost; this stops heavy chat/questions, which aren't explainers. Guests run at Low or Medium effort (High runs as Medium, `routes/ai.py` `_policy`; greyed out in the composer) |
| New guest sessions per network per day | `GUEST_NETWORK_DAILY=5` | Clearing cookies or opening incognito makes a new guest; this is the real limit |
| All guests' spend per day, everyone together | `GUEST_GLOBAL_DAILY_USD=3` | The most guest abuse can ever cost a day (counted by `usage_events.guest`, migration 0015, so deleting a guest doesn't free it) |
| A guest's session, renewed on each visit | `GUEST_REFRESH_DAYS=2` | Nov 24 2026: with the accounts' 30 days, abandoned guests kept a live token and weren't pruned for ~a month |
| Existing caps (network $, global $, concurrent) | unchanged | Still apply to guests |

The "guest button disabled" state is display only. Every limit above is enforced on the server.

## Server

### 1. Data (Alembic migration `0013_guests`)
- `users.email` becomes **nullable** (guests have none; Postgres and SQLite both allow many NULLs in a unique column).
- Add `users.is_guest` (bool, default false) and `users.guest_merged_at` (bigint, null), used for metrics.
- `signup_net` is set for guests too (already exists).
- Check every place that assumes `user.email` is set: `public_user`, `quota._key_of` (already handles None),
  account delete (confirmation by typing the email), share pages, logs.

### 2. Making a guest: `POST /api/auth/guest`
- Refused with 403 `guest_off` unless `GUEST_MODE=1`.
- Rate limit per IP, plus `GUEST_NETWORK_DAILY` per network (same pattern as `_check_network_signups`/`_count_network_signup`,
  scope `guest-net`). Past it: 429 `guest_limit` → the app shows "Continue with Google".
- Creates `User(email=None, is_guest=True, signup_net=net)` and returns a normal session (`_issue`): same JWT, same
  refresh cookie. So `require_auth`, history, versions, follow-ups and notes all work unchanged.
- Created **on first send**, not on page load, so bots and visitors who only look don't create rows.

### 3. Quota (`quota.py`)
- `allowance()` for a guest: `{guest: true, generationsUsed: <all-time>, generationsLimit: GUEST_EXPLAINERS, usd…}`.
- `start_generation`: for a guest, count `generate` events **ever** (not today) against `GUEST_EXPLAINERS`; refuse with
  429 `guest_limit` (new code, so the app can show the sign-in prompt instead of "come back tomorrow").
- `check_spend`: a guest's all-time spend against `GUEST_USD`; all guests' spend today against `GUEST_GLOBAL_DAILY_USD`
  (join `usage_events` → `users.is_guest`); then the existing network and global checks.
- `over_daily` (v5 answer-only switch) returns true for a guest at its limit, so v5 still answers.

### 4. Merge on Google sign-in (the "8 left" part)
- **Catch:** the refresh cookie is `SameSite=Strict`, so it is **not sent** on Google's redirect back to `/google/callback`.
  So: in `/google/start` (a same-site click, so the cookie is sent), read the refresh cookie, find the guest's user id
  and put it in the **signed state cookie** (`google_auth.start`, Lax, already signed with `JWT_SECRET`). The callback reads it back.
- In the callback, after `_google_user(who)`:
  - **New Google account:** turn the guest row into the account in place (set `email`, `google_sub`,
    `email_verified_at`, `is_guest=False`, `guest_merged_at`). Nothing to move. It still counts toward the per-network sign-up cap.
  - **Existing account:** one transaction moves the guest's rows to the account: `explainers`, `generations`,
    `page_lines`, `page_versions`, `section_notes`, `shares`, and `usage_events` (setting `user_id` and the account's
    `email_key`). Then delete the guest row (its refresh tokens cascade). Record ids are random, so the composite
    keys don't collide. Today's guest usage now counts toward the account: 2 used, 8 left.
  - Merge only if the state's guest id is still a guest and still active; otherwise skip it quietly.
- Sign-in from another device has nothing to merge. Fine: at most 2 extra explainers.

### 5. What guests can't do
- **Share links:** 403 `guest_share` ("Sign in to share"), so no public pages from untracked users.
- **Delete account** becomes "Clear guest data" (no email to type) and ends the session.
- **Sign out** as a guest warns that the guest pages will be lost.

### 6. Cleanup
- Delete guest users with no activity for 30 days (on startup or on each new guest, a cheap batch). Their usage rows
  stay with `user_id = NULL` (existing `SET NULL`), so spend history is kept.

## App (frontend)

- `auth.ts`: `startGuest()` → `POST /api/auth/guest`, then the usual session handling. `User` gains `guest: boolean`.
- `app.ts` `setUser(null)`: show the app with the composer (guest view), not `authView()`. On send, without a user:
  `startGuest()`, then send. Keep `authView()` for when `GUEST_MODE` is off (the server says so: `/api/auth/guest` → 403 `guest_off`,
  or a small `GET /api/config`).
- `account.ts` `allowanceMeter`: "Guest · N of 2 left"; the account panel for guests shows "Continue with Google"
  and "Clear guest data".
- Sign-in nudge: after a guest explainer finishes, and on 429 `guest_limit` (composer locked + Google button).
- Share button hidden for guests.
- `app/public/privacy.html`: guest data and the guest cookie.

## Metrics (the validation data)

From the database, no new tracking service:
- guests created per day (`users.is_guest` + `created_at`, including merged ones via `guest_merged_at`)
- guests who made 1, and who made 2 explainers
- guests who signed in (`guest_merged_at` set)
- signed-in users who started as guests and came back on a later day

A small script, `server/scripts/guest_metrics.py`, prints these.

## Tests

- **Server:** guest creation and the per-network cap; `GUEST_MODE=0` refuses; 2 explainers then `guest_limit`; guest
  spend cap and global guest cap; v5 answer-only at the limit; merge into a new account and into an existing one
  (records moved, usage counted, "8 left"); stale or foreign guest id in state is ignored; guest share refused;
  cleanup keeps usage rows.
- **App:** composer shows for signed-out visitors; first send makes a guest; meter text; locked composer + sign-in at the limit.

## Build order

1. Migration + guest route + quota (server tests).
2. Merge on Google sign-in (server tests).
3. Frontend guest view, meter, nudges, lock.
4. Share/delete/sign-out for guests, cleanup, privacy policy.
5. Metrics script; update `CLAUDE.md` (Auth section).

## Open questions

- Guest spend cap `$0.10`: enough for 2 Explorer pages with Thinking on and High effort? Check against real costs first.
- Network guest cap `5/day` may block a whole classroom or office on one IP. Fine for validation (they can sign in), but watch it.
- Before launch, publish the Google app (out of Testing), or guests who hit the limit can't sign in.
