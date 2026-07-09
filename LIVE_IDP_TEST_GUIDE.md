# Live IdP Test Guide — Google Workspace OIDC → QueryFloor SSO

Purpose: verify the existing OIDC flow (`backend/app/sso.py`, `/auth/sso/*` routes
in `backend/app/main.py`) end-to-end against a **real** identity provider
(Google), closing the gap noted in `PROJECT_DOCUMENTATION.md` §10 — the flow is
unit-tested with the IdP mocked, but has never been run against a live one.

No code changes are needed for this. This guide only covers Google Cloud
Console setup, a local tunnel, and manual verification steps.

All values below are placeholders (`<LIKE_THIS>`) — fill in real values only in
your own `backend/.env` (already exists — this guide does not open or edit it).

---

## 1. Google Cloud Console — create the OAuth 2.0 client

### 1.1 Project

1. Go to https://console.cloud.google.com/
2. Top-left project picker → **New Project** (or select an existing one you're
   fine using for testing). Name it something like `queryfloor-sso-test`.
3. Wait for the project to finish provisioning, then make sure it's selected
   in the top-left picker before continuing.

### 1.2 OAuth consent screen (required before you can create credentials)

1. Left sidebar → **APIs & Services** → **OAuth consent screen**.
2. **User Type**:
   - **Internal** — only selectable if your Google account belongs to a
     Google Workspace organization, and only lets accounts in *that*
     Workspace org log in. Closest to a real customer's setup.
   - **External** — works with any Google account (including personal
     `@gmail.com`), but the app stays in "Testing" mode unless you submit it
     for verification (not needed for this test).
   - For a quick test, **External** is simplest. Pick **Internal** if you
     specifically want to exercise Workspace-managed-account behavior (see
     the `hd` claim note in §5).
3. Fill required fields: **App name** (e.g. `QueryFloor SSO Test`), **User
   support email**, **Developer contact email**. Save and continue through
   Scopes (leave default) and Test users.
4. **If you chose External**: on the **Test users** step, click **Add
   users** and add the exact Google account email you'll log in with. Apps
   in "Testing" publishing status reject any account not on this list —
   this is the single most common reason a first attempt fails with an
   "access blocked" / "app hasn't completed verification" error.
5. Save and finish.

### 1.3 Create the OAuth client ID

1. Left sidebar → **APIs & Services** → **Credentials**.
2. **+ Create Credentials** → **OAuth client ID**.
3. **Application type**: **Web application**.
4. **Name**: e.g. `queryfloor-backend-local`.
5. **Authorized redirect URIs** → **+ Add URI**. Leave this tab open — you
   need the ngrok URL from §2 before you can fill this in correctly. Come
   back to this exact screen after §2.
   - The value must be **exactly**: `<NGROK_HTTPS_URL>/auth/sso/callback`
     (e.g. `https://a1b2c3d4.ngrok-free.app/auth/sso/callback`) — Google
     requires an exact match, no wildcards, no trailing-slash mismatch.
6. Click **Create**. A dialog shows **Client ID** and **Client secret** —
   copy both somewhere temporary (you'll paste them into `backend/.env` in
   §3). You can always re-view them later from the Credentials page by
   clicking the client's name.

---

## 2. ngrok tunnel

The backend needs a **publicly reachable HTTPS URL** for Google to redirect
back to — `localhost:8000` isn't reachable from Google's servers.

1. Install ngrok if you don't have it: https://ngrok.com/download
2. Sign in / create a free ngrok account, then authenticate the CLI once:
   ```bash
   ngrok config add-authtoken <YOUR_NGROK_AUTHTOKEN>
   ```
3. Start the backend first (see §4.1), **then** in a separate terminal:
   ```bash
   ngrok http 8000
   ```
4. ngrok prints a **Forwarding** URL like:
   ```
   Forwarding    https://a1b2c3d4.ngrok-free.app -> http://localhost:8000
   ```
   Copy the `https://...ngrok-free.app` part.
5. Go back to the Google Cloud Console tab from step 1.3.5 and set the
   **Authorized redirect URI** to `<that ngrok URL>/auth/sso/callback`, then
   **Save**.

**Important**: on ngrok's free tier, this URL changes every time you restart
`ngrok http`. If you stop and restart it, you must update **both** the
Google Cloud Console redirect URI **and** `OIDC_REDIRECT_URI` in
`backend/.env` to match the new URL, or the callback will fail with a
`redirect_uri_mismatch` error from Google.

---

## 3. `backend/.env` — variables to set

Edit `backend/.env` yourself (not opened by this guide). Set:

```bash
OIDC_ISSUER_URL=https://accounts.google.com
OIDC_CLIENT_ID=<CLIENT_ID_FROM_STEP_1.3>
OIDC_CLIENT_SECRET=<CLIENT_SECRET_FROM_STEP_1.3>
OIDC_REDIRECT_URI=<NGROK_HTTPS_URL>/auth/sso/callback
OIDC_PROVIDER_NAME=google
```

Where each value comes from:

| Var | Source |
|---|---|
| `OIDC_ISSUER_URL` | Fixed value for Google — always `https://accounts.google.com`. This is what Google's own discovery document (`https://accounts.google.com/.well-known/openid-configuration`) reports as `issuer`, and what `app/sso.py`'s `verify_id_token` checks the ID token's `iss` claim against. |
| `OIDC_CLIENT_ID` | Google Cloud Console → APIs & Services → Credentials → click your OAuth client name → **Client ID** field |
| `OIDC_CLIENT_SECRET` | Same page → **Client secret** field |
| `OIDC_REDIRECT_URI` | The ngrok forwarding URL from §2, with `/auth/sso/callback` appended — must byte-for-byte match what you registered in Google Cloud Console §1.3.5 |
| `OIDC_PROVIDER_NAME` | Cosmetic only (shown in the admin Users list) — any label, `google` is fine |

No other `.env` changes are required. `FRONTEND_URLS` can stay at its default
(`http://localhost:5173`) — the frontend keeps running locally; only the
*backend* needs to be tunneled, since only the backend is what Google
redirects back to. The frontend is what your own browser talks to directly.

After editing, **restart the backend** (uvicorn doesn't hot-reload `.env`
changes even with `--reload`, since `config.py` reads env vars once at import
time).

---

## 4. Start everything and trigger the login flow

### 4.1 Backend

```bash
cd backend
uvicorn app.main:app --reload --port 8000
```

### 4.2 ngrok (separate terminal, if not already running from §2)

```bash
ngrok http 8000
```

### 4.3 Frontend (separate terminal)

```bash
npm run dev
```

### 4.4 Browser

1. Open `http://localhost:5173`.
2. On the login screen, confirm a **"Continue with SSO"** button is now
   visible (it only renders when `GET /auth/config` returns
   `{"sso_enabled": true}` — if it's missing, double-check §3's four
   `OIDC_*` vars are all non-empty and the backend was restarted).
3. Click **Continue with SSO** → browser redirects to
   `accounts.google.com`.
4. Log in with the Google account you added as a test user in §1.2.4 (or any
   account if you used Internal/Workspace user type).
5. Google may show a consent screen ("QueryFloor SSO Test wants to access
   your Google Account") — approve it.
6. Google redirects to `<ngrok-url>/auth/sso/callback` → backend processes
   it → redirects the browser to `http://localhost:5173?sso_code=...` → the
   frontend immediately exchanges that code and logs you in (see
   `src/App.jsx`'s `sso_code` `useEffect`, `backend/app/main.py:335`
   `POST /auth/sso/exchange`).
7. You should land in the normal chat UI, logged in.

---

## 5. Google-specific quirks vs. plain OIDC spec

Know these going in — they're the most likely sources of "why didn't this
work" during testing:

- **`hd` claim (hosted domain)** — Google includes an `hd` claim in the ID
  token *only* for Workspace-managed accounts (e.g. `you@yourcompany.com`
  where `yourcompany.com` is a Workspace org), giving the domain name. It is
  **absent** for personal `@gmail.com` accounts. `app/sso.py` does not read
  or check this claim at all today — it's purely informational. If you
  later wanted to restrict SSO login to one customer's specific Workspace
  domain, this is the claim you'd check (not currently implemented).
- **Issuer format** — Google's discovery doc reports `issuer` as exactly
  `https://accounts.google.com` (no trailing slash, no path). This matches
  `config.py`'s `OIDC_ISSUER_URL = os.getenv(...).rstrip("/")` handling, so
  no adjustment needed — just don't add a trailing slash yourself in
  `.env`.
- **Nonce is *not* enforced by this app, and Google doesn't require it for
  the authorization-code flow either** — `nonce` is an OIDC field mainly
  meant to guard the *implicit* flow (where tokens come back directly in a
  URL fragment) against replay. This app uses the *authorization-code* flow
  (`response_type=code`), where the code is single-use and exchanged
  server-to-server over HTTPS with a client secret — replay protection here
  comes from `state` (CSRF, checked in `verify_sso_state`) and the code
  itself being one-time-use at Google's token endpoint. `build_authorize_url`
  in `app/sso.py` does not send a `nonce` param, and `verify_id_token`
  doesn't check one. Google will happily complete the flow without it. This
  is a deliberate simplification for this flow type, not a bug — but worth
  knowing so you don't go looking for a `nonce` mismatch error that will
  never occur.
- **"Testing" publishing status + Test users list** — if you used External
  user type and *didn't* add your login account under Test users (§1.2.4),
  Google blocks the login before it ever reaches your redirect URI, with an
  "app hasn't completed verification" screen. This is the #1 expected
  failure mode on a first attempt — check this first if the flow doesn't
  even get as far as your backend's callback.
- **Exact redirect URI matching** — Google does exact string matching on
  the registered redirect URI, including scheme, host, and path. A trailing
  slash mismatch (`/auth/sso/callback` vs `/auth/sso/callback/`) is a
  `redirect_uri_mismatch` error, not a silent pass-through.
- **Discovery/JWKS caching** — `app/sso.py` caches Google's discovery
  document and JWKS for 1 hour (`_CACHE_TTL_SECONDS`). If you change
  `OIDC_CLIENT_ID`/`OIDC_CLIENT_SECRET` mid-session, that's unaffected (not
  cached), but if you were experimenting with a *different issuer* in the
  same run you'd need to restart the backend to bust the cache — won't come
  up for a single Google-only test session.

---

## 6. Verification checklist

Run these in order. Each depends on the login flow in §4 having worked at
least once.

### 6.1 New user auto-provisioned
- [ ] Before first SSO login, confirm no existing QueryFloor user has your
      test Google account's email (check the admin **Users** panel, or
      `GET /users` with an admin token).
- [ ] Complete the SSO login flow (§4.4) with that account.
- [ ] Re-check the Users list — a new row should exist with that email,
      `group` = `"user"` (or `"admin"` only if this was the very first user
      ever created on this deployment — the same bootstrap rule as
      email/password signup).
- [ ] In the DB (`app_data.db` or wherever `APP_DB_URL` points), that user's
      `sso_subject` and `sso_provider` columns should now be populated
      (`sso_provider` = whatever you set `OIDC_PROVIDER_NAME` to, `google`
      per §3).

### 6.2 Existing account linked by email
- [ ] Sign up a normal email/password account first, using the **same
      email** as your Google test account (`POST /auth/signup` or the
      regular signup form).
- [ ] Then log in via **Continue with SSO** with that same Google account.
- [ ] Confirm **no duplicate user row** was created — `GET /users` should
      still show exactly one row for that email, and it should now have
      `sso_subject` populated (previously null).
- [ ] Confirm you're logged in as that *same* user (check `GET /auth/me`
      returns the same `id` as before).

### 6.3 Disabled account rejected
- [ ] As an admin, disable the test user: `PATCH /users/{id}/status` with
      `{"is_active": false}` (or the admin panel's disable toggle).
- [ ] Log out, then try **Continue with SSO** again with that same account.
- [ ] Expect the callback to fail with a **403** ("This account has been
      disabled.") — same behavior as a disabled password-login account. It
      should fail at `/auth/sso/callback`, before ever reaching the
      frontend with a `sso_code`.
- [ ] Re-enable the account afterward so you can keep testing.

### 6.4 `/auth/sso/exchange` returns a valid JWT
- [ ] After a successful SSO login, open browser dev tools → Application/
      Local Storage → find the stored token (same key the app uses for
      normal login).
- [ ] Decode it at https://jwt.io (paste only the token — it's your own
      test session, not a real secret) or via `python -c "from jose import
      jwt; print(jwt.get_unverified_claims('<token>'))"`.
- [ ] Confirm the `sub` claim matches the user's QueryFloor `id`, and there's
      a sensible `exp`.
- [ ] Call `GET /auth/me` with that token as a Bearer token — should return
      the correct `id`/`email`/`group`, same as any other session.

### 6.5 `state` tamper/replay rejected
- [ ] Start an SSO login (`GET /auth/sso/login`) and capture the redirect
      URL Google would have received — it contains `&state=<STATE>`. Copy
      that `state` value.
- [ ] Manually hit the callback with a **tampered** state, e.g.:
      `<ngrok-url>/auth/sso/callback?code=anything&state=garbage`
      → expect **400** ("Invalid or expired SSO login attempt...").
- [ ] Complete one real login normally, capturing the real `code` and
      `state` values from the network tab (dev tools → Network → the
      request to `/auth/sso/callback`). Immediately replay the exact same
      URL a second time.
      → expect failure — Google's authorization codes are single-use, so
      the *second* request's `exchange_code_for_tokens` call should fail
      with a `SsoError` → **400** from the backend. (This tests Google's
      replay protection on the code, not this app's — this app's own
      single-use protection is on the *sso_code* handed to the frontend
      afterward, covered next.)
- [ ] Separately: complete a login, capture the `sso_code` QueryFloor's
      *own* callback redirected the browser with
      (`?sso_code=...`), and call `POST /auth/sso/exchange` with it twice.
      → first call succeeds, second call should return **400** ("Invalid or
      expired SSO login code...") — this is `sso_code_store.consume()`
      being genuinely one-time-use, independent of Google.

### 6.6 ID token claims are correct
- [ ] Temporarily add a debug `print(claims)` right after
      `claims = sso.verify_id_token(tokens["id_token"])` in
      `sso_callback` (`backend/app/main.py`) — **remember to remove this
      before committing anything**, this guide's rule against touching code
      is about the *setup*, not a one-off throwaway debug line you delete
      before you're done.
- [ ] Confirm in the printed claims:
  - `email` matches your Google test account exactly
  - `sub` is a stable numeric-looking Google account identifier (same value
    on every login with the same account — log in twice and compare)
  - `aud` equals your `OIDC_CLIENT_ID`
  - `iss` equals `https://accounts.google.com`
  - `hd` present (Workspace account) or absent (personal `@gmail.com`) per
    §5's note — confirms your account type is being reported as expected

---

## 7. Cleanup

- Remove the temporary debug `print` from §6.6 if added.
- Optionally revoke/delete the Google Cloud OAuth client and project once
  done, or leave it — it's free and harmless to keep for future testing.
- Stop `ngrok`, `uvicorn`, `npm run dev` (Ctrl+C each).
- If you don't want SSO enabled going forward, blank out any one of the four
  `OIDC_*` vars in `backend/.env` — `SSO_ENABLED` (`app/config.py`) requires
  all four to be non-empty, so clearing one fully disables it again.
