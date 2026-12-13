# Connection Preservation — Telegram Bot + FamGateway + Kalam Pay

**Rule: website updates must never disconnect the Telegram bot or FamGateway.**
Only an explicit **Disconnect** (bot) or **Delete/Disable** (FamGateway form)
by Kalam removes a connection. Code pushes/deploys do not.

This is part of the permanent update-only data-preservation rules for the
whole project — see [DATA_PRESERVATION.md](DATA_PRESERVATION.md). No update
may delete data, products, API keys, names, settings, users, orders or
payments, or reset the database; if it would, stop and ask Kalam's
explicit permission first.

> Source control note: this project currently lives on **GitHub**
> (`kalam172010-byte/Telegrambot-`). Kalam may say "GitLab" generically;
> no GitLab project is created or needed for this system.

## How preservation works (defense in depth)

1. **Connection vault (database)** — table `connection_vault` stores the
   desired state plus encrypted copies of the bot token/API key and the
   FamGateway API key/webhook secret, with non-secret metadata (admin chat
   IDs, bot username/ID; FamGateway name/type/active/public base URL).
   It is snapshotted whenever Kalam connects/reconnects the bot or saves
   the FamGateway form, and also captured automatically from a healthy
   live connection on startup.
2. **Startup + pre-use restore** — every startup (`init_db`), bot poll
   (`get_connection`) and FamGateway use (`get_famgateway_method`) repairs
   missing/blank/inactive live rows from the vault. Migrations are additive
   for connections: they never clear `bot_connection`, never deactivate
   FamGateway, and never reset the polling offset/runner except in the
   existing explicit Connect/Reconnect flow.
3. **Blank-field protection** — editing the FamGateway form with blank
   API key / webhook secret / public base URL preserves the saved values.
   Bot Connect with blank API key/admin chat IDs preserves saved values,
   and a blank bot token reuses the saved token.
4. **Explicit-removal tombstones** — Disconnect/Delete/Disable writes a
   tombstone and clears vault secrets. Restore and env recovery never
   resurrect a tombstoned connection.
5. **Environment recovery (optional, Render only)** — if the database and
   vault are blank after a redeploy but these Render Environment values
   exist, the connections are recreated automatically:
   - `TELEGRAM_BOT_TOKEN` (or legacy `BOT_TOKEN`), `ADMIN_CHAT_IDS`
   - `FAMGATEWAY_API_KEY`, `FAMGATEWAY_PUBLIC_BASE_URL`
     (`RENDER_EXTERNAL_URL` is used automatically when present)
   Env values only fill blanks; they never overwrite a different saved
   dashboard connection. Enter them **only** in Render Environment
   settings — never in GitHub, chat, or frontend code.
6. **SECRET_KEY rotation survival** — saved secrets are encrypted with
   `SECRET_KEY`. If it must change, set `OLD_SECRET_KEYS` (comma- or
   newline-separated previous values) in Render; old secrets then decrypt
   and are re-encrypted under the new key during restore.

## Permanent Render requirements (manual, one time)

Code cannot preserve database-only secrets if the hosting deletes the
database **and** no env recovery values exist. For permanent connections:

1. **Persistent PostgreSQL** — web + worker must both use the same
   `DATABASE_URL` from the Render PostgreSQL database (`telegram-bot-db`
   in `render.yaml`). A manual web-only deploy without `DATABASE_URL`
   falls back to ephemeral SQLite; the dashboard shows a red warning in
   that case. SQLite on Render can lose connections on every update.
2. **Stable `SECRET_KEY`** — the same value on `telegram-bot-dashboard`
   and `telegram-bot-worker` (Blueprint copies it automatically). Never
   change it without also setting `OLD_SECRET_KEYS` to the previous value.
3. Optional but recommended: set the env recovery values above in Render
   so even a brand-new database restores both connections automatically.
4. Deploy updates to the existing services; do not delete/recreate the
   database or services, and do not disconnect/reconnect the bot or
   delete/recreate the FamGateway form for an update.

## Status check

`GET /api/health` and the dashboard include a non-secret
`connection_preservation` status: database type/persistence, bot
desired/connected, FamGateway configured/active, vault present, and
env-recovery present (booleans only — never secret values).


## Kalam Pay Gateway preservation

Kalam Pay settings (gateway base URL, encrypted API key/webhook secret,
public bot-website URL, active state) and Kalam's explicit primary-gateway
choice are snapshotted in the same vault. Startup/pre-use restore repairs
blank/inactive/missing rows; explicit Delete/Disable writes a tombstone
and is never resurrected. Optional Render-only recovery values:
`KALAM_PAY_BASE_URL`, `KALAM_PAY_API_KEY`, `KALAM_PAY_WEBHOOK_SECRET`,
`KALAM_PAY_PUBLIC_BASE_URL`, and `PRIMARY_GATEWAY` (`famgateway` default
or `kalam_pay` / `builtin_fampay`). Never put real values in GitHub or chat.

## Built-in FamPay Gateway preservation

Built-in settings (FamPay UPI ID, payee name, Gmail address, encrypted Gmail
App Password, IMAP host/port/folder/filters, expiry, amount limits,
unique-paise and auto-check options, active state) are snapshotted in the
vault. Startup/pre-use restore repairs blank/inactive/missing rows; explicit
Disconnect IMAP/Delete/Disable writes a tombstone and is never resurrected.
Optional Render-only recovery values: `BUILTIN_FAMPAY_UPI_ID`,
`BUILTIN_FAMPAY_PAYEE_NAME`, `BUILTIN_FAMPAY_GMAIL`,
`BUILTIN_FAMPAY_APP_PASSWORD`, `BUILTIN_FAMPAY_IMAP_HOST`,
`BUILTIN_FAMPAY_IMAP_PORT`. Enter real values only in Render Environment
settings or the deployed dashboard — never GitHub or chat.
