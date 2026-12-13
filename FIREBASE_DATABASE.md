# Firebase Permanent Database — Setup Guide

Kalam chose **Firebase Firestore** as the permanent data store
(2026-12-13), after the verified root cause of "data disappears after
every update": the live Render service is a single Free web service with
no PostgreSQL, no worker, no persistent disk and no `DATABASE_URL` /
`SECRET_KEY`, so its SQLite file is wiped on every redeploy.

## How it works (honest design)

- The existing SQL app logic/transactions stay exactly as they are —
  this is **not** a native Firestore rewrite and there are no Firestore
  queries in the app.
- The **whole database** (products, plans, keys, users, wallets,
  orders, payments, deposits, payment links, settings, bot connection,
  gateways, connection vault, supplier, broadcasts, logs) is
  snapshotted, gzipped, **encrypted with a key derived from
  `SECRET_KEY`**, and stored chunked in Firestore
  `system_backups/{generation}/chunks/...` with metadata (schema
  version, created time, row counts, SHA-256 checksum, generation id)
  and a `system_backups/latest` pointer written last. Secrets inside
  the database are already encrypted; the snapshot adds a second
  encryption layer, so Firestore never holds a plaintext bot token,
  API key or password.
- **Auto-backup:** after successful changes in the dashboard/API
  (debounced a few seconds), periodically every 5 minutes when
  bot/payment background work changed data, and with the
  **Backup to Firebase now** button in Dashboard → System Health.
- **Auto-restore:** on startup, before bot polling/payments, only into
  an empty/fresh local database (the redeploy case). Meaningful local
  data is **never** overwritten automatically. The explicit
  **Restore from Firebase** button asks for confirmation and first
  snapshots current local data as a pre-restore generation.
- Old snapshot generations are kept; nothing is deleted automatically.
  An empty local database can never overwrite a meaningful Firebase
  snapshot.
- If Firebase is not configured/unreachable the app still runs;
  System Health shows the exact setup still needed. Backup failure
  never blocks payments or the bot.

## Exact setup (one time)

Firebase project: **`kalam-panel-1`** (already used for admin login).

1. **Create the Firestore database**
   Firebase Console → project `kalam-panel-1` → **Build → Firestore
   Database → Create database** → **Production mode** → region closest
   to India (for example `asia-south1` Mumbai if offered, otherwise
   `asia-southeast1` Singapore). Region cannot be changed later.
2. **Deploy the rules**
   Firestore → **Rules** → paste the included `firestore.rules` →
   **Publish**. (Clients can read only their own `users/{uid}` profile;
   `system_backups` is fully denied to clients — server Admin SDK only.)
3. **Generate the service-account key**
   Project settings (gear) → **Service accounts** → **Generate new
   private key** → download the JSON file.
   ⚠️ This JSON is a secret. **Never paste it in chat, never commit it
   to GitHub, never put it in frontend code.**
4. **Add Render Environment values**
   Render → service **Telegrambot** → **Environment** → add:
   - `FIREBASE_SERVICE_ACCOUNT_JSON` = the whole downloaded JSON
     (paste it only here)
   - `SECRET_KEY` = a new long random string (for example 40+ random
     characters). ⚠️ **Permanent: never change it after data is
     saved.** The Firebase snapshot and every saved bot/API secret are
     encrypted with it. If it is ever changed, set `OLD_SECRET_KEYS`
     to the previous value so old data can still decrypt.
   - `PUBLIC_BASE_URL` = `https://telegrambot-i3rb.onrender.com`
     (your exact Render website URL)
   - `FIREBASE_PROJECT_ID` = `kalam-panel-1` (already the default)
   - `FIRESTORE_BACKUP_ENABLED` = `true` (already the default)
   Do not disconnect/delete anything. Website login is Firebase
   email/password or Google only.
   > If you already entered bot/API secrets **before** adding
   > `SECRET_KEY`, they were encrypted with the old default key. If
   > they stop decrypting after adding `SECRET_KEY`, also set
   > `OLD_SECRET_KEYS` to the previous value so they recover and
   > re-encrypt automatically.
5. **Deploy the latest commit** (Render auto-deploys on push, or
   Manual Deploy → Deploy latest commit). Wait until **Live**.
6. **Verify in System Health**
   Open the website → login → Dashboard → **System Health /
   Diagnostics** → **Firebase permanent database** should show
   "Configured". Enter your data **once** (bot connection, gateway,
   products), then tap **Backup to Firebase now**. It must show
   "Backup saved • N rows".
7. **Redeploy test (the real proof)**
   Render → Manual Deploy → Deploy latest commit again. After it is
   Live, refresh the website: products, API keys, settings and bot
   connection must still be there, restored from Firebase. Only then
   is permanent data verified live.

## Free-plan honesty

- Firestore free (Spark) plan has daily read/write/storage quotas
  (about 1 GiB stored, 50k reads / 20k writes per day at the time of
  writing). Each snapshot writes a few chunk documents; debounced
  auto-backup keeps usage low for a small shop. Very large databases
  or constant changes may hit quotas — backup then fails safely,
  System Health shows the error, and the app keeps running.
- Snapshot generations are kept (no automatic deletion, per the
  data-preservation rule), so storage grows slowly over months.
  Deleting old generations in the Firebase Console is Kalam's manual
  choice only; keep at least the latest generation.
- Firebase does not pause the database like some free Postgres hosts,
  but Google can change free quotas. For a growing business, the
  long-term upgrade is persistent PostgreSQL (`DATABASE_URL`) — the
  Firebase snapshot keeps working as backup either way.

## Rules that must never break

- Never paste the service-account JSON/private key in chat or GitHub.
- Never change `SECRET_KEY` after data is saved (use `OLD_SECRET_KEYS`
  only for a deliberate, planned rotation).
- Updates are update-only: see [DATA_PRESERVATION.md](DATA_PRESERVATION.md).
