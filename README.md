# ⚡ Bot Control Center — KALAM FF PANEL Telegram Key Shop

A complete, working system to sell digital/license keys through the
**KALAM FF PANEL** Telegram bot (`@KALAMFFPANEL1BOT` by default), managed from
a mobile-first dark-navy/cyan **Bot Control Center** web admin. The layout is
recreated in the style of the owner's reference; no third-party logos/assets
are included.

- **Frontend:** React + TypeScript + Tailwind CSS (Vite), dark theme, neon cyan/purple, glassmorphism, sidebar, mobile responsive
- **Backend:** Python + FastAPI, SQLAlchemy (PostgreSQL in production, SQLite locally)
- **Bot:** separate 24/7 worker process (`python -m backend.bot_worker`) long-polling Telegram — it does **not** depend on the dashboard being open, and restarts automatically with Docker/Render/Railway/systemd
- **Payments:** optional FamGateway automatic checkout + signed webhook, UPI (QR code + manual approve) as fallback, and generic payment-gateway webhooks with HMAC signature validation and idempotency (duplicate webhooks never deliver a key twice)
- **Supplier auto-buy:** optional adminpanels.to/BantiBhaiya fulfilment. Supplier products need no local stock; exactly one key is bought only after wallet/FamGateway payment or admin-approved manual payment
- **Wallet store:** member wallets with ledger, deposits/top-ups, reseller pricing/requests, referrals, free daily Lucky gift, broadcasts, product plans/deep links, English/Hindi/Tamil bot prompts

## How selling works

1. Customer opens the bot, taps **🎮 Buy License Key**, chooses a game.
2. For a local-stock product, an order is created and **one key is reserved**
   — it cannot be sold twice. For a supplier auto-buy product, no local stock
   is needed and **nothing is bought from the supplier yet**.
3. If FamGateway is configured, the bot sends a **Pay now** checkout button
   (and QR link) for the exact payable amount. Otherwise, the customer pays
   by manual UPI and taps **✅ I have paid**.
4. A verified FamGateway webhook confirms payment automatically. For manual
   UPI, you check the payment and **Approve** in the dashboard. Only after
   payment confirmation does the app deliver reserved local stock or buy
   **exactly one** supplier key. If automatic checkout creation fails, the
   customer is shown manual UPI details and a retry button; the order is not
   lost.
5. The bot **automatically sends the key** to the customer. Rejecting an
   unpaid local order puts its key back in stock. A paid supplier order that
   needs review stays visible for manual fulfilment/refund decision.

Bot main menu: Admin Panel (admins only) • Shop / Store Product •
Check Update • Add Balance • My Profile + All History • Referral • How To Use •
Upgrade To Reseller • Support • Lucky • Top 5 Sellers Monthly • Language,
plus any custom buttons configured in Store Settings.
Commands: `/start` (including product/referral deep links), `/shop`, `/myid`.

## Bot Control Center setup for this model

1. Deploy web + worker + database (below), set `SHOP_NAME=KALAM FF PANEL`,
   and the same long random `SECRET_KEY` on web and worker. Sign in
   with Firebase email/password or Google (allow-listed email only).
2. Log in and open **Store Settings → Bot Connection**. Connect the
   @BotFather token for `@KALAMFFPANEL1BOT` (or your own bot) and enter admin
   Telegram chat IDs. The token is entered only in the deployed dashboard.
3. In **Store Settings**, set shop name/tagline, support username, update
   channel, how-to-use link/text, **Dashboard URL** (public HTTPS URL of this
   admin; used by the bot Admin Panel button), private admin alert channel ID,
   public feedback channel ID/link, custom menu buttons, deposit min/max and
   QR expiry, referral bonus, and Lucky gift min/max + cooldown. Use
   **Send Test Alert to Both** after adding the bot to those channels.
4. In **UPI & Binance Payment**, choose the primary gateway. Configure
   FamGateway for automatic verification and/or manual UPI as fallback.
   Binance and Paytm are **manual-verification only** in this system: the bot
   shows instructions, the customer claims payment, and you approve the
   top-up/order only after checking receipt. They are never auto-verified.
5. In **Key Delivery API Setup**, first rotate any supplier API/master keys
   that were ever pasted in chat/code/screenshots. Select
   `https://adminpanels.to/api/reseller_v1.php` or
   `https://bantibhaiya.to/api/reseller_v1.php`, enter the new API key and
   optional master key only in the deployed dashboard, save, and test.
   Test checks configuration/TLS reachability without buying or sending
   secrets; supplier authentication is confirmed only on the first real order.
6. In **Manage Product**, add each product with device types, one exact
   supplier PID for all durations (for API fulfilment), display position,
   optional emoji/channel link, and plans (duration label, user price,
   reseller price, exact remote/supplier duration). For local fulfilment add
   keys under License Keys, optionally per plan. **Scan Products** imports a
   CSV/JSON list you prepare; the supplier catalog-list API is undocumented,
   so the app cannot honestly auto-scan the supplier panel. Import does not
   overwrite existing prices unless you tick update-existing.
7. Share links from **Product Links**. Approve resellers in **Resellers**;
   manage balances/bans in **Members & Wallets**; approve manual deposits in
   **Top-ups**; review deliveries in **Key History**; send announcements in
   **Broadcast** only after checking target/count (broadcasts cannot be unsent).
8. Test first with **one smallest deposit and one cheapest order**. Confirm
   wallet credit, exactly one supplier purchase (if API product), key delivery,
   dashboard totals, and admin/feedback alerts before selling publicly.


## What you need (your own accounts — nobody can create these for you)

1. **Telegram bot token** — create your bot with [@BotFather](https://t.me/BotFather):
   send `/newbot`, choose a name and username, copy the token. Keep it secret.
2. **Hosting account** — Render, Railway, or any VPS (steps below). 24/7 hosting
   usually needs a small paid plan; free tiers that sleep will stop the bot.
3. **UPI ID** — your own, for receiving payments.
4. **FamGateway account** (optional, for automatic verification). Without it,
   UPI + manual approve works fully. See the FamGateway setup section below,
   including the parent/legal-guardian consent requirement for ages 11–17.
5. Your **games and prices**, plus either local keys or a BantiBhaiya supplier
   account with funded balance and exact product PID/duration mappings.

## Deploy on Render (easiest)

1. Put this project in a GitHub repo.
2. On [render.com](https://render.com): **New → Blueprint**, connect the repo.
   `render.yaml` creates: web dashboard + bot worker + PostgreSQL.
3. Set env vars in Render when asked:
   - Firebase login: enable Email/Password + Google in Firebase Console,
     add the Render domain to Authorized domains, and keep
     `FIREBASE_ADMIN_EMAILS` set to your verified admin email. There is
     no admin-password login; verify Firebase sign-in works before
     relying on a new deployment.
   - `SECRET_KEY` is generated for the web service and copied to the worker
     automatically by the Blueprint. It encrypts your bot token in the DB.
4. Open the web service URL, log in, go to **Store Settings → Bot Connection**, paste your
   BotFather token and your admin chat ID (message your bot `/myid` after
   connecting once, or get it from @userinfobot), click **Connect Bot**.
   Connecting removes any old Telegram webhook for that bot so the worker can
   receive updates by long polling; do not run the same bot token in another
   panel at the same time.
5. Add products and keys. Under **UPI & Binance Payment**, add your manual UPI ID and, if
   using FamGateway, select **FamGateway (automatic payment)**, enter its API
   key only in this dashboard, and enter this web service's public HTTPS URL
   as the public base URL. Done — the worker
   runs 24/7 and the dashboard shows its live status/heartbeat.

## Deploy on Railway

1. New Project → Deploy from GitHub repo (uses the `Dockerfile`).
2. Add a **PostgreSQL** database; set `DATABASE_URL` from it.
3. Set `SECRET_KEY`, `SHOP_NAME` and the Firebase login settings.
4. Add a **second service** from the same repo with start command
   `python -m backend.bot_worker`, same env vars. This is the 24/7 bot.
5. Open the web URL and connect the bot as above.

## Deploy on a VPS (Docker)

```bash
cp .env.example .env   # edit SECRET_KEY, SHOP_NAME, POSTGRES_PASSWORD, Firebase settings
docker compose up -d --build
```

This starts PostgreSQL + web (port 8000) + bot worker, all with
`restart: unless-stopped`, so they survive crashes and reboots.
Put HTTPS in front (Caddy/Nginx) before using it publicly.

Without Docker (systemd): run `uvicorn backend.main:app --host 0.0.0.0 --port 8000`
and `python -m backend.bot_worker` as two services with `Restart=always`.

## Run locally (testing)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
SECRET_KEY=dev-secret .venv/bin/uvicorn backend.main:app --port 8000
# second terminal:
SECRET_KEY=dev-secret .venv/bin/python -m backend.bot_worker
# frontend dev (optional; backend serves frontend/dist if built):
cd frontend && npm install && npm run dev   # http://localhost:5173
```

## Admin dashboard

Drawer: **Dashboard** (LIVE DASHBOARD FEED for a selected Asia/Kolkata date:
resellers, users, today sold/revenue, deposits, API instant deliveries, total
wallet balance, opening balance at IST midnight, inventory/stock search with
All/API/Local filters, quick actions, bot status) • **Manage Product**
(products/plans/import + license keys) • **Key History** (masked keys,
approve/reject, FamGateway check, supplier retry/manual delivery) •
**Product Links** • **Key Delivery API Setup** • **UPI & Binance Payment**
(FamGateway/manual UPI/manual Paytm/manual Binance + payment history) •
**Store Settings** (branding/channels/custom buttons/wallet-reward settings +
bot connection) • **Members & Wallets** • **Resellers** • **Top-ups** •
**Broadcast** • **My Profile** (admin/bot status, change password, activity)
• **Sign Out**. Secrets are encrypted and shown masked only.

## FamGateway automatic payments (optional)

FamGateway is the automatic-payment provider selected for this shop. Manual
UPI + admin approval remains available if FamGateway is not configured, if
checkout creation fails, or if a payment needs manual review.

### Important age and secret rules

- FamGateway's published terms say users aged **11–17** may use it only with
  **parent/legal-guardian guidance, supervision, and affirmative consent**.
  Get that consent before creating or using the account.
- The **Google App Password goes only into FamGateway**. Never send it in
  chat, enter it in this app, or put it in code/Git. Never use your main
  Google password for this connection.
- The **FamGateway API key goes only into this app's deployed admin
  dashboard** (UPI & Binance Payment → FamGateway). Never send it in chat, put it in
  frontend code/Git/logs, or add it to a URL. This app stores it encrypted,
  shows only a masked preview, and sends it to FamGateway only in the
  `X-Api-Key` request header.

### Exact setup order

1. **Get parent/legal-guardian consent** if you are under 18.
2. **Create your FamGateway account** yourself.
3. **Connect FamPay inside FamGateway only:** enable IMAP in the
   FamPay-linked Gmail settings, then in FamGateway's Gmail/integration
   settings enter that Gmail address, a Google App Password generated for
   this purpose, and your FamPay UPI ID. Do not enter the Gmail address's
   App Password anywhere else.
4. **Deploy this system** (web dashboard + bot worker + database) and set
   `SECRET_KEY` and `SHOP_NAME` on the hosting service.
   The web service must have a public HTTPS URL so FamGateway can reach its
   webhook.
5. Log in to the deployed dashboard and connect the Telegram bot.
6. Go to **UPI & Binance Payment → Add Payment Method**, choose
   **FamGateway (automatic payment)**, enter the FamGateway API key only
   there, enter the deployed app's public HTTPS base URL (for example
   `https://your-app.onrender.com`, with no path/query), keep it active, and
   save. The dashboard shows the webhook URL:
   `https://your-app.onrender.com/api/webhooks/famgateway`.
   This app sends that webhook URL to FamGateway when creating each checkout,
   so no API key is placed in the URL.
7. Also add an active **UPI (manual verify)** payment method as fallback.
8. Add products, prices, and keys.
9. **Test with a very small amount first** using a test product/key: buy it
   in Telegram, pay the exact amount shown, and confirm the key arrives and
   the dashboard transaction shows the FamGateway provider order ID and UTR.
   Then remove/disable the test product if needed.

### How the integration behaves

- Buying reserves exactly one key, then the server calls
  `POST https://famgateway.in/api/create-order` with header authentication.
- The customer receives the FamGateway checkout/QR link and the exact
  `payable_amount`. FamGateway documents that this can be ₹0.01 above the
  product amount for concurrent same-amount orders; the bot shows the exact
  payable amount before payment.
- FamGateway sends the result to `POST /api/webhooks/famgateway`. This app
  verifies `X-FamGateway-Signature` as HMAC-SHA256 of the raw body using the
  configured API key before trusting it, then checks provider order ID and
  exact payable amount. Duplicate webhooks are idempotent and deliver once.
- Unknown orders, amount mismatches, and other review cases do **not**
  deliver a key automatically; they are recorded in payment history/activity
  and the admin is notified for manual review.
- In **Orders**, **Check FamGateway payment** performs a server-to-server
  status check if a webhook is delayed.
- The documented FamGateway payment window is about five minutes. Unpaid
  expired sessions are released back to stock after a short grace period;
  orders marked “I have paid” stay for admin review instead of auto-release.
- Automatic verification depends on the FamGateway account, its
  FamPay-linked Gmail/IMAP connection, and this app's public HTTPS webhook
  being reachable. Manual payment/admin approval is removed; fix the gateway connection instead.

### Built-in FamPay Gateway (full own gateway inside this website)

No separate gateway website is needed for basic use. Open **Payment
Gateways → Built-in FamPay Gateway** and enter: FamPay UPI ID, payee/display
name, Gmail address linked to FamPay, and the 16-character Gmail App
Password. **More options** adds IMAP host/port, mailbox/folder, sender and
subject filters, payment expiry, min/max amount, unique-paise toggle and
auto-check interval. The App Password is encrypted at rest, masked, never
returned/logged, and a blank edit preserves it.

Setup: enable Gmail IMAP, enable Google 2-Step Verification, create an App
Password for Mail, enter it only in this dashboard (never your main Gmail
password, never in chat), Save, **Test IMAP connection**, **Test QR
preview**, then explicitly select **Built-in FamPay** as Primary. Existing
Telegram bot, FamGateway and Kalam Pay connections stay connected; primary
changes only when you select it. Google shows the App Password in grouped
blocks (`xxxx xxxx xxxx xxxx`); spaces are okay and are removed automatically.

**Test IMAP connection** now shows a safe step-by-step diagnosis: DNS,
TLS, Gmail login, mailbox folder opened, and how many recent FamPay/credit
emails were found, plus the exact fix hint. It tries the configured folder,
then `INBOX` and `[Gmail]/All Mail`; filtered search falls back to recent
mail while the parser still requires FamPay sender + credit wording + exact
amount + time window + dedupe. **Check IMAP now** runs one poll immediately
and reports pending/checked/FamPay-found/matched/unmatched counts. Email
bodies and App Passwords are never returned or logged.

When primary, Add Balance and direct product payment show a generated UPI QR
photo in Telegram with a unique exact payable amount (base + 1–99 paise when
enabled). The worker/web fallback checks recent FamPay credit emails over
TLS IMAP, matches exact amount + time window, dedupes by Message-ID/UID and
UTR, and only then updates PENDING → SUCCESS with one wallet credit/key
delivery. Wrong amount, ambiguous, duplicate or expired payments never
credit automatically. No manual approval. Disconnect IMAP/Delete are explicit
only and are respected by connection preservation.

Live verification still required: the real FamPay email format can vary, so
test the smallest Add Balance amount first and confirm QR → PENDING →
SUCCESS → one wallet credit before selling. Under-18 users need
parent/guardian guidance and consent.

### Payment links

Open **Payment Gateways → Generate Payment Link**. Enter amount, purpose /
product name, optional customer name, expiry minutes and gateway (default
**Built-in FamPay**; Primary/FamGateway/Kalam Pay are also supported). The
Bot Control Center public URL is auto-detected from the saved gateway URL,
store dashboard URL, `PUBLIC_BASE_URL`, Render `RENDER_EXTERNAL_URL`, or the
current HTTPS request; it can be edited in the form. Generation creates a
secure unguessable `/pay/{token}` page with QR preview, exact unique payable
amount, UPI Pay button, countdown and live PENDING → SUCCESS/EXPIRED status.
Admin can copy/open/check/cancel recent links. Standalone Built-in links use
the same IMAP exact-amount/time/Message-ID/UTR dedupe matching and notify
admin on SUCCESS; linked Telegram order/deposit links credit/deliver once.
Telegram order/Add Balance payment messages include **Open Payment Link**
when the public URL is known. Public pages expose no admin/API/IMAP secrets
or other payments, and status checks are rate-limited by token/client.

## Supplier auto-buy — adminpanels.to / BantiBhaiya (optional)

Supplier products are bought only **after** customer payment is confirmed by
wallet debit, a verified FamGateway webhook/check, or your manual payment
approval. The app buys **quantity 1** for that one internal order. Duplicate
webhooks, duplicate approvals, and concurrent fulfilment attempts are blocked
by an atomic order-state claim, so they do not buy or deliver twice.

### Exact setup order

1. **Rotate the exposed supplier keys first.** If the supplier API key or
   master key was ever pasted in chat, code, a screenshot, or Git, regenerate
   both in the supplier panel before using auto-buy. Treat the old values as
   compromised.
2. **Deploy this system** and set a long random `SECRET_KEY` on
   the hosting service. Supplier credentials are encrypted
   with `SECRET_KEY`.
3. Log in to the deployed dashboard and go to **Key Delivery API Setup**.
   Select the allowlisted adminpanels.to or BantiBhaiya endpoint, enter the
   **new** supplier API key and optional master key only there, enable
   auto-buy, save, and run Test Connection. Blank fields later keep saved
   keys. Never paste supplier keys in chat, frontend code, Git, logs, or URLs.
4. Go to **Manage Product**. For each supplier product choose API fulfilment,
   enter the **one exact supplier product ID/PID** used for all durations,
   and for every plan enter the **exact remote duration name** (for example,
   `1 Day`) plus user/reseller selling prices **above supplier cost**.
5. Keep enough **supplier balance** funded for expected orders.
6. Configure FamGateway and/or manual UPI as described above.
7. **Test one cheapest order end-to-end first:** buy it yourself in Telegram,
   pay, confirm exactly one supplier purchase happened, the key arrived, and
   the dashboard order shows supplier reference/cost/balance if the supplier
   returned them. Only then sell supplier products to customers.

### Unknown-response and retry safety

No public supplier response documentation was available for this
integration, so response parsing is defensive. The app accepts a key only
from a recognised JSON key field. If the response is unrecognised, contains
multiple possible keys, times out, or otherwise leaves the purchase outcome
unknown, the app does **not** automatically retry and does **not** deliver an
arbitrary response as a key. The paid order is marked `unknown` or
`needs_review`, the customer is told delivery is being checked, and the admin
is notified.

Before pressing **Retry supplier buy**, always check the supplier panel to
confirm whether a key was already bought/charged for that order. The retry
button asks for that confirmation because retrying can spend supplier balance
again. If you find the bought key in the supplier panel, use **Deliver key
manually** instead. Definite failures such as insufficient balance or invalid
product/auth are marked `failed` and also stay visible for manual fulfilment
or refund decision.

The supplier request is a form-encoded POST to the selected allowlisted HTTPS endpoint with
TLS certificate/hostname verification enabled and a bounded timeout. The app
does not disable TLS verification, spoof a browser, log credentials, or log
full purchased keys. Only redacted supplier metadata is stored, encrypted.

## Generic payment gateway webhook

```
POST /api/webhooks/payment/<method_id>
Header: X-Signature: hex(HMAC-SHA256(raw_json_body, webhook_secret))
Body:   {"transaction_id": "txn123", "order_id": 12, "amount": 499, "status": "successful"}
```

- Invalid signature → rejected. Amount must match the order total.
- Same `transaction_id` twice → ignored (`"duplicate": true`), key delivered once.
- `status: "failed"` cancels the order and releases the key.
- Point your gateway's webhook (or a small adapter) at this endpoint and map
  its fields to the JSON above.

## Firebase Authentication + Firestore permanent database

Firebase provides (1) an **optional extra login for the website admin**
and (2) Kalam's chosen **permanent database backup**: the whole SQL
database is snapshotted, encrypted with a key derived from `SECRET_KEY`,
and stored chunked in Firestore `system_backups`, with auto-backup after
changes and auto-restore into a fresh/ephemeral database on startup —
so products, API keys, settings, users, orders and the bot connection
survive Render redeploys even without persistent PostgreSQL. This is a
permanent snapshot/restore around the SQL runtime, not native Firestore
queries. Full setup and honest free-plan limits:
[FIREBASE_DATABASE.md](FIREBASE_DATABASE.md). The existing
Website admin login is **Firebase email/password or Google only**
(verified allow-listed email). There is no admin-password recovery
login, so verify Firebase sign-in works on the live site before
deploying changes to login.

How it works when configured:

- The login page shows Firebase Email/Password + **Continue with Google**
  (only when the `VITE_FIREBASE_*` values were set at build time).
- The frontend sends the Firebase ID token to `POST /api/auth/firebase`.
  The backend verifies it server-side with the Firebase Admin SDK and only
  allows a **verified** email listed in `FIREBASE_ADMIN_EMAILS`. A UID/email
  from the frontend alone is never trusted. On success the same existing
  admin token is issued, so every dashboard page works unchanged.
- Firestore (only when service-account credentials are configured) stores a
  **non-secret** admin profile/setup-status document at `users/{uid}`,
  plus the **encrypted** permanent database snapshot at
  `system_backups/**` (second encryption layer from `SECRET_KEY`;
  Firestore never holds a plaintext bot token, API key or password).
  Deploy `firestore.rules` (included) so clients can read only their own
  profile document, cannot write at all, and can never access
  `system_backups` (server Admin SDK only). Dashboard → System Health
  shows backup status with **Backup to Firebase now** / **Restore from
  Firebase** buttons; automatic restore never overwrites meaningful
  local data.

### Exact setup order

1. Firebase Console → **Add project** (your own Google account; parent/
   guardian aware). Note the **Project ID**.
2. **Build → Authentication → Get started** → enable **Email/Password** and
   **Google** sign-in providers.
3. Authentication → **Settings → Authorized domains** → add your Render
   domain (for example `telegram-bot-dashboard-xxxx.onrender.com`) and any
   custom domain. `localhost` is already allowed for local testing.
4. Project settings → **Your apps → Web (`</>`)** → register the app and
   copy the web config values (`apiKey`, `authDomain`, `projectId`,
   `storageBucket`, `messagingSenderId`, `appId`). These are public
   identifiers, not secrets.
5. Optional Firestore: **Build → Firestore Database → Create database**
   (production mode), then paste/deploy the included `firestore.rules`
   (Firestore → Rules), or run `firebase deploy --only firestore:rules`.
6. Optional service account (needed only for Firestore profile sync):
   Project settings → **Service accounts → Generate new private key**.
   The downloaded JSON is a secret: paste the whole JSON **only** into
   Render Environment settings as `FIREBASE_SERVICE_ACCOUNT_JSON`. Never
   send it in chat, commit it to GitHub, or put it in frontend code.
7. In Render → **telegram-bot-dashboard → Environment** (web service only;
   the worker/bot needs no Firebase values), set:
   - `FIREBASE_PROJECT_ID` = your Firebase Project ID
   - `FIREBASE_ADMIN_EMAILS` = your admin email(s), comma-separated
   - `FIREBASE_SERVICE_ACCOUNT_JSON` = the whole service-account JSON
     (only if you did step 6)
   - `VITE_FIREBASE_API_KEY`, `VITE_FIREBASE_AUTH_DOMAIN`,
     `VITE_FIREBASE_PROJECT_ID`, `VITE_FIREBASE_STORAGE_BUCKET`,
     `VITE_FIREBASE_MESSAGING_SENDER_ID`, `VITE_FIREBASE_APP_ID`
     = the web config values from step 4
8. **Redeploy the web service** (the `VITE_FIREBASE_*` values are baked in
   at build time). Do not disconnect/reconnect the Telegram bot for this.
9. Open the dashboard login page → **Create Firebase account** with an
   allow-listed email (or use Google with that email), open the Firebase
   verification email and verify, then sign in with Firebase. Confirm the
   dashboard opens.

If Firebase login fails, the exact reason is shown on the login page
(unverified email, email not allow-listed, unauthorized domain, provider
not enabled). Fix the Firebase setting shown, then sign in again.


## Security

- Firebase email/password or Google admin login (verified allow-listed
  email only) issues a signed, expiring admin token; all admin APIs
  require it. There is no admin-password login.
- FamGateway's Google App Password is never stored in this app. The
  FamGateway API key, supplier API/master keys, bot token, other
  API keys, and webhook secrets are
  **encrypted in the database**
  with a key derived from `SECRET_KEY`, and are never sent to the frontend
  (masked previews only). Never put secrets in frontend code or Git.
- Set a long random `SECRET_KEY` in production and keep Firebase
  providers + Authorized domains configured for your admin email.
  Changing `SECRET_KEY` later makes saved secrets undecryptable (reconnect the
  bot and re-enter gateway keys if you do).
- Only sell keys you have the right to sell. Always confirm UPI payment
  actually arrived before approving an order.

## Tests

```bash
.venv/bin/pip install httpx pytest
.venv/bin/python -m pytest tests -q
cd frontend && npm install && npm run build
```

Backend tests (46) mock Telegram, FamGateway, supplier and Firebase HTTP; no real
account, credential, payment, purchase, deposit, or broadcast is used. They
cover auth/secrets, plans/import, wallet ledger/no-negative/idempotency,
deposits credited once, reseller pricing/approval, referral/Lucky, broadcast
queue/counts, bot menu/deep links/language, supplier endpoint/master-optional
rules, dashboard IST stats, key history/product links, admin-login removal,
and regressions for FamGateway/manual UPI/local stock/supplier auto-buy.

## Project layout

```
backend/
  main.py         FastAPI app: auth, dashboard, bot connection, products,
                  keys, orders, payments, webhook, QR, activity
  bot_worker.py   24/7 Telegram bot process (long polling + heartbeat)
  models.py       SQLAlchemy models
  services.py     orders, reservation, delivery, notifications, key generation
  crypto.py       secret encryption at rest + masking
  security.py     signed admin tokens
  telegram_api.py Telegram Bot API client
  famgateway.py   FamGateway server-side client (header authentication only)
  firebase_auth.py Optional Firebase admin-login verification + Firestore
                  non-secret profile sync (website only; bot untouched)
  supplier.py     Supplier client (allowlisted endpoints) (TLS verified, defensive parsing)
  config.py       environment configuration
frontend/         React + TypeScript + Tailwind dashboard (Vite)
tests/            backend tests
Dockerfile, docker-compose.yml, render.yaml, Procfile, .env.example,
firestore.rules, firebase.json
```


## Connection preservation (Telegram bot + FamGateway)

Website updates/deploys must **never** disconnect the Telegram bot or
FamGateway. A database connection vault snapshots both connections when
they are saved, startup/pre-use restore repairs blank/missing/inactive
rows, blank form fields preserve saved secrets, optional Render env
recovery values (`TELEGRAM_BOT_TOKEN`, `ADMIN_CHAT_IDS`,
`FAMGATEWAY_API_KEY`, `FAMGATEWAY_PUBLIC_BASE_URL`) restore a blank
database, and `OLD_SECRET_KEYS` survives a `SECRET_KEY` rotation. Only
explicit Disconnect/Delete/Disable removes a connection (tombstone).

Permanent requirements: same stable `SECRET_KEY` on web + worker
(never change it after data is saved), plus either persistent
PostgreSQL `DATABASE_URL` or the Firebase permanent database backup
(`FIREBASE_SERVICE_ACCOUNT_JSON` in Render Environment only). Full
details: [CONNECTION_PRESERVATION.md](CONNECTION_PRESERVATION.md) and
[FIREBASE_DATABASE.md](FIREBASE_DATABASE.md).

> **Permanent data-preservation rule:** every update is UPDATE ONLY —
> never delete data, products, API keys, names, settings, users, orders
> or payments; never reset the database; additive migrations only. If an
> update would delete/replace/reset/modify existing data, stop and ask
> Kalam's explicit permission first. See
> [DATA_PRESERVATION.md](DATA_PRESERVATION.md).
>
> **Permanent quality/root-cause rule:** no temporary fixes or repeated
> problems. Find the exact root cause, fix it permanently, test affected +
> related features, and honestly state external blockers. Start every
> recurrence check with the dashboard **System Health / Diagnostics** card.
> See [RELIABILITY.md](RELIABILITY.md).


## Premium Payment Gateways: FamGateway + Kalam Pay + Built-in FamPay

The dashboard **Payment Gateways** page is the premium QR payment centre.
Manual payment/admin approval remains removed. Add Balance and direct
product payment open the selected primary gateway's QR form directly;
payment starts **PENDING** and automatic verification updates it to
**SUCCESS** with idempotent wallet credit/key delivery.

- **FamGateway** remains the default primary gateway and its existing
  connection/settings are preserved untouched.
- **Kalam Pay Gateway** is Kalam's own separate gateway project
  (`kalam-pay-gateway`). Deploy it separately first (its own Render
  web + worker + PostgreSQL), create an account there, set the UPI ID,
  connect Gmail auto-verification inside Kalam Pay, create an API key,
  and regenerate/copy the webhook secret shown once in its settings.
- In this Bot Control Center, open **Payment Gateways → Kalam Pay
  Gateway** and enter only there: Kalam Pay website URL, API key,
  webhook secret, and this bot website's public HTTPS URL. Secrets are
  encrypted/masked; blank secret edits preserve saved values.
- Tap **Test connection**, then explicitly select **Kalam Pay Gateway**
  as Primary only when ready. Test the smallest Add Balance amount and
  confirm QR → PENDING → SUCCESS → one wallet credit before relying on it.
- Kalam Pay API used: `POST /api/create-order` with `X-Api-Key` header,
  `GET /api/orders/{order_id}` status polling, and signed webhook
  `POST /api/webhooks/kalam-pay` (`X-KalamPay-Signature: sha256=...`).
  Exact payable amount includes Kalam Pay's unique 1–99 paise suffix.
- It is **not live** until the Kalam Pay site is deployed, configured,
  selected as primary, and a real smallest-amount payment is tested.
