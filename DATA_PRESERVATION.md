# Data Preservation — Permanent Update-Only Rules

**Mandatory for every update to this project. Set by Kalam on 2026-12-13.**
Updates may happen 10, 20, 50 or 100 times. Every update is **UPDATE ONLY**.

## Absolute rules

1. **Never delete existing data** — products, product details, prices,
   images, users, accounts, orders, payment records, transaction history,
   licence keys, wallet balances/ledger, broadcasts, or any other record.
2. **Never delete or overwrite** previously added API keys, API
   configurations, names, credentials or settings (Telegram bot,
   FamGateway, Kalam Pay, Built-in FamPay/IMAP, supplier, Firebase,
   store settings, primary-gateway choice).
3. **Never remove** existing features, functions, integrations or
   configurations unless Kalam explicitly asks for that exact removal.
4. **Never reset, overwrite, clear or replace the database.**
5. **Never disconnect or disable** the Telegram bot or any working
   integration. See [CONNECTION_PRESERVATION.md](CONNECTION_PRESERVATION.md).
6. Every update preserves all previously saved data and configurations.

## Update-only policy

- Modify **only** the specific feature/component Kalam mentions.
- Keep everything else exactly as it is.
- Add new features without affecting existing features.
- Update existing features without deleting their stored data.
- Repeated updates must never cause data loss.
- Blank edit fields preserve saved secrets/settings (never blank a working
  API key, token, URL, name or credential because a form field was empty).
- Defaults/seed values only fill **new/empty** installs; they never
  overwrite saved names, prices or settings.

## Database safety

- Migrations are **additive only**: `CREATE TABLE IF NOT EXISTS`
  (`create_all`), `ADD COLUMN` for missing columns, new indexes.
- Never `DROP TABLE` / `DROP COLUMN`, never `TRUNCATE`, never
  `drop_all` / `delete_all` / bulk delete in runtime code.
- Never delete records automatically at startup, migration or update time.
- Preserve all existing IDs and relationships; no cascade deletes.
- Backfills only fill `NULL`/missing values; they never overwrite a saved
  value.
- Use non-destructive updates and upserts where appropriate.
- Verify existing data **before** a database change and **after** it.

## Explicit admin actions (the only deletes allowed)

Deletion happens only when Kalam himself clicks an explicit
Delete/Disconnect/Disable action in the dashboard, and even then history
is protected:

- Product with orders → soft-disabled (product + plans), never deleted.
- Product plan delete → soft-disable; orders/keys keep their history.
- Plans omitted from a product edit → soft-disabled, never deleted.
- Payment-method delete / bot disconnect → tombstone, so preservation
  never resurrects it against Kalam's explicit action.
- Payment expiry only changes status and releases a reserved key; the
  order/payment record is always kept.

## Before every update — checklist

1. Inspect the existing project and database.
2. Identify exactly what needs to change; touch only that component.
3. Preserve all existing data and functionality.
4. Make only the requested changes (additive migrations only).
5. Verify products, API keys, names, settings and integrations are intact
   (guardrail tests in `tests/test_backend.py` must pass).
6. Test the updated functionality (full backend tests + frontend build).

## Stop rule — explicit permission required

If an update would require **deleting, replacing, resetting or modifying
existing data**, STOP and ask Kalam for explicit permission first.
Do not proceed on assumption.

**NO DATA DELETION. NO PRODUCT DELETION. NO API KEY DELETION.
NO NAME REMOVAL. NO DATABASE RESET. NO CONFIGURATION LOSS.
NO UNREQUESTED CHANGES. KALAM'S DATA MUST ALWAYS BE PRESERVED.**
