# Reliability — Root Causes, Permanent Fixes, Honest Blockers

Set by Kalam on 2026-12-13: no temporary fixes, no repeated problems, no
claiming success without testing. Every fix must find the exact root cause
(frontend, backend, database, APIs, server config, integrations, previous
update regressions), fix it permanently, test affected + related features,
and preserve all data/features/connections per
[DATA_PRESERVATION.md](DATA_PRESERVATION.md) and
[CONNECTION_PRESERVATION.md](CONNECTION_PRESERVATION.md).

**First diagnostic step for any recurrence:** open the dashboard
**System Health / Diagnostics** card (or `GET /api/admin/health-diagnostics`,
admin-only). It shows app commit, database type/persistence, bot
desired/connected/runner/heartbeat age/last safe error, primary gateway and
each gateway configured/active, IMAP status/last check/error, pending
payment counts, public URL, Firebase state, and explicit warnings.
It never shows tokens, API keys, passwords or chat IDs.

## Recurring issues: root cause → permanent fix

### 1. Bot disconnected / not polling after updates
- Root causes found: (a) connection flipped to disconnected before the
  preservation vault existed; (b) SQLite on Render losing the database on
  redeploy; (c) SECRET_KEY changed/mismatched between web and worker so the
  saved token cannot decrypt; (d) webhook left by another panel causing
  Telegram 409 on long polling; (e) worker service missing/stopped while
  only the web service was deployed; (f) web fallback and worker both
  claiming polling (read-then-write race) causing 409 conflicts;
  (g) preservation restore failing silently at startup.
- Permanent fixes: encrypted connection vault + startup/pre-use restore +
  legacy auto-repair + explicit-disconnect tombstones; webhook deleted on
  connect/reconnect/worker token change and once on 409; embedded web
  polling fallback; **atomic conditional-UPDATE runner claim** (exactly one
  poller); startup preservation failures are now logged with the exact
  check to perform; diagnostics card shows desired state, runner and
  heartbeat age.
- Cannot fix in code: Render must use persistent PostgreSQL `DATABASE_URL`
  and the **same stable `SECRET_KEY`** on web + worker. If the database was
  deleted and no env recovery token exists, one final manual reconnect (or
  Render Environment `TELEGRAM_BOT_TOKEN`) is required. The same bot token
  must not be polled by another panel at the same time.

### 2. FamGateway HTTP 403 / QR not showing
- Root causes: FamGateway account/wallet restricted or its Gmail IMAP
  disconnected (403), wrong-account API key (401), provider QR URL
  missing/unfetchable by Telegram.
- Permanent fixes: header-only canonical POST create-order, safe provider
  error extraction with 401/403 fix hints, generated QR PNG fallback from
  the UPI intent, setup-needed state instead of hiding the option.
- Cannot fix in code: FamGateway account status, FamPay UPI, linked Gmail
  IMAP/App Password inside FamGateway, guardian consent (age 11–17 terms),
  and using the API key from the same account. Options: fix the FamGateway
  account, or select Built-in FamPay/Kalam Pay as primary. Recommendation:
  Built-in FamPay primary removes the external 403 dependency.

### 3. Built-in IMAP not working
- Root causes: App Password entered with grouped spaces, wrong folder,
  sender/subject filter too strict, HTML-only FamPay emails, balance lines
  parsed as amount, Gmail IMAP off / 2-Step off / main password used.
- Permanent fixes: whitespace-stripped App Password, folder fallback
  (INBOX → [Gmail]/All Mail), search fallback, multipart HTML parsing,
  balance-line exclusion, step-by-step Test IMAP diagnosis, Check IMAP now,
  exact-amount/time/dedupe matching, diagnostics IMAP status/error.
- Cannot fix in code: Gmail IMAP enabled, 2-Step Verification, a fresh
  16-character App Password for the FamPay-linked Gmail, FamPay email
  alerts/filters. Enter secrets only in the dashboard, never in chat.

### 4. Payment confirmation uncertainty
- Root causes: auto-confirm previously ran only inside the bot polling
  cycle, so a disconnected/stale bot also stopped gateway/IMAP
  confirmation; Confirm button semantics were unclear.
- Permanent fixes: **independent payment-maintenance loop** in the web
  service plus worker maintenance even while the bot is disconnected;
  signed webhooks + 15s status polling + IMAP matching; Confirm Payment
  only triggers backend verification and can never mark PAID by click;
  idempotent credit/delivery (provider order, UTR, email dedupe, wallet
  ledger, fulfilment claim); PENDING → PAID only on verified confirmation;
  expiry shows Payment Expired and keeps the record.
- Cannot fix in code: a real payment must match the exact unique payable
  amount before expiry, and the gateway/IMAP account must actually deliver
  the confirmation. Verify with the smallest real payment after deploy.

### 5. Firebase login invalid/expired
- Root cause: Admin SDK verification expected a service account that was
  not configured.
- Permanent fix: Google public JWKS verification (RS256, kid, signature,
  expiry, audience, issuer, subject) for the exact project, Admin SDK
  fallback to JWKS, forced ID-token refresh, verified-email allow-list,
  admin-password login always retained as recovery.
- Cannot fix in code: Email/Password + Google providers enabled, exact
  Render domain in Firebase Authorized domains, Firestore created/rules,
  optional service-account JSON only in Render Environment.

### 6. ADMIN_PASSWORD not showing / deployment-version confusion
- Root cause: `ADMIN_PASSWORD` is `sync:false` in the Blueprint, so Render
  does not invent or display a value; web/worker can run different commits;
  SQLite vs Postgres and SECRET_KEY were invisible.
- Permanent fixes: diagnostics shows admin-password configured (boolean),
  secret-key configured, database type/persistence, app commit (when the
  platform exposes `RENDER_GIT_COMMIT`), service name/type and warnings.
- Cannot fix in code: add `ADMIN_PASSWORD` manually in Render Environment
  for web (worker copies it), deploy the **same latest commit** to web and
  worker, and confirm the Render deploy commit matches GitHub `main`.

### 7. Mobile lag
- Root cause: many backdrop blurs + animated blurred orbs on mobile GPUs.
- Permanent fix: mobile/coarse-pointer light mode (no per-card blur/orb
  animation/heavy shadows), reduced-motion support, desktop glass retained.

### 8. Manual payment reappearing
- Root cause: legacy manual methods/values survived in old databases.
- Permanent fix: manual methods deactivated on startup (records preserved,
  never deleted), form-only QR flow, manual approve/reject endpoints
  removed, regression tests assert absence. Manual **key delivery** for a
  paid supplier-review order is not a payment method and remains.

### 9. Routing / refresh losing the page
- Root cause: single-URL SPA state.
- Permanent fix: clean URL per page, History API, backend SPA fallback that
  never swallows `/api/*` or `/pay/*`, login redirect preserving target.

## Before claiming any fix is done

1. Reproduce/identify the exact root cause; check previous-update regression.
2. Fix the cause, minimal scope, update-only, additive migrations only.
3. Run full backend tests + frontend build + route/health smoke.
4. Check System Health / Diagnostics warnings are resolved or explained.
5. State honestly what still needs deployment, external account/config, or a
   real smallest-amount live test. Never claim live-fixed without that test.
