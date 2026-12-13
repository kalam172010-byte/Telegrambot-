import logging

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

from . import config

log = logging.getLogger(__name__)

connect_args = {"check_same_thread": False} if config.DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(config.DATABASE_URL, connect_args=connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    from . import models  # noqa: F401  (register tables)

    Base.metadata.create_all(bind=engine)
    _migrate_added_columns()
    # Firebase permanent database: on a fresh/ephemeral local DB (the
    # Render redeploy data-loss case), restore the encrypted Firestore
    # snapshot BEFORE connection preservation, bot polling and payment
    # loops. Automatic restore only fills an empty/fresh database; it
    # never overwrites meaningful local data, and failure leaves local
    # rows untouched. See FIREBASE_DATABASE.md.
    try:
        from . import firebase_backup

        firebase_backup.restore_on_startup()
    except Exception:
        log.exception(
            "Firebase database restore failed at startup; local rows "
            "untouched. Check FIREBASE_SERVICE_ACCOUNT_JSON and that "
            "SECRET_KEY is the same permanent value used for the backup.")
    # Connection preservation: additive restore only. This never clears the
    # bot connection or deactivates FamGateway; it repairs blank/missing
    # rows from the vault/env and respects explicit disconnect/delete
    # tombstones. See CONNECTION_PRESERVATION.md.
    try:
        from . import preservation

        db = SessionLocal()
        try:
            preservation.restore_connections(db)
        finally:
            db.close()
    except Exception:
        # Startup must not fail because preservation could not run; live
        # rows are untouched and restore retries on next use/startup.
        # Never fail silently: a hidden preservation error is exactly how
        # "bot disconnected after update" recurs without a root cause.
        log.exception(
            "Connection preservation restore failed at startup; live rows "
            "untouched, restore will retry on next use/startup. Check "
            "DATABASE_URL persistence and SECRET_KEY consistency.")


# Columns added after the first release. create_all() does not alter an
# existing production database, so add missing columns idempotently.
_ADDED_COLUMNS = {
    "processed_gateway_emails": {
        "payment_link_id": "INTEGER",
    },
    "admin_account": {
        "firebase_uid": "VARCHAR(200) DEFAULT ''",
        "firebase_email": "VARCHAR(200) DEFAULT ''",
    },
    "bot_connection": {
        "runner_id": "VARCHAR(80) DEFAULT ''",
    },
    "products": {
        "fulfilment_source": "VARCHAR(30) DEFAULT 'local'",
        "supplier_product_id": "VARCHAR(200) DEFAULT ''",
        "supplier_duration": "VARCHAR(200) DEFAULT ''",
        "device_types": "TEXT DEFAULT '[\"all\"]'",
        "custom_device_label": "VARCHAR(200) DEFAULT ''",
        "display_position": "INTEGER DEFAULT 0",
        "custom_emoji_id": "VARCHAR(100) DEFAULT ''",
        "channel_link": "VARCHAR(500) DEFAULT ''",
    },
    "license_keys": {
        "source": "VARCHAR(30) DEFAULT 'local'",
        "supplier_reference": "VARCHAR(300) DEFAULT ''",
        "plan_id": "INTEGER",
    },
    "bot_users": {
        "wallet_balance_paise": "INTEGER DEFAULT 0",
        "is_reseller": "BOOLEAN DEFAULT FALSE",
        "reseller_status": "VARCHAR(30) DEFAULT 'none'",
        "reseller_requested_at": "TIMESTAMP",
        "reseller_note": "TEXT DEFAULT ''",
        "banned": "BOOLEAN DEFAULT FALSE",
        "language": "VARCHAR(10) DEFAULT 'en'",
        "referred_by_telegram_id": "INTEGER",
        "referral_earnings_paise": "INTEGER DEFAULT 0",
        "referral_bonus_paid": "BOOLEAN DEFAULT FALSE",
        "last_lucky_at": "TIMESTAMP",
        "pending_action": "VARCHAR(100) DEFAULT ''",
        "pending_data": "TEXT DEFAULT ''",
    },
    "orders": {
        "payment_provider": "VARCHAR(100) DEFAULT ''",
        "provider_order_id": "VARCHAR(200)",
        "provider_checkout_url": "TEXT DEFAULT ''",
        "provider_qr_url": "TEXT DEFAULT ''",
        "provider_upi_intent": "TEXT DEFAULT ''",
        "provider_payable_amount": "FLOAT",
        "provider_status": "VARCHAR(50) DEFAULT ''",
        "provider_expires_at": "TIMESTAMP",
        "fulfilment_source": "VARCHAR(30) DEFAULT 'local'",
        "supplier_product_id": "VARCHAR(200) DEFAULT ''",
        "supplier_duration": "VARCHAR(200) DEFAULT ''",
        "fulfilment_status": "VARCHAR(40) DEFAULT 'not_required'",
        "supplier_attempt_count": "INTEGER DEFAULT 0",
        "supplier_reference": "VARCHAR(300) DEFAULT ''",
        "supplier_cost": "FLOAT",
        "supplier_balance": "FLOAT",
        "supplier_error": "TEXT DEFAULT ''",
        "supplier_response_meta_enc": "TEXT DEFAULT ''",
        "payment_confirmed_at": "TIMESTAMP",
        "plan_id": "INTEGER",
        "plan_label": "VARCHAR(200) DEFAULT ''",
        "amount_paise": "INTEGER",
        "payment_source": "VARCHAR(50) DEFAULT ''",
        "buyer_is_reseller": "BOOLEAN DEFAULT FALSE",
    },
    "payment_methods": {
        "public_base_url": "VARCHAR(500) DEFAULT ''",
        "gateway_base_url": "VARCHAR(500) DEFAULT ''",
        "payee_name": "VARCHAR(200) DEFAULT ''",
        "gmail_address": "VARCHAR(320) DEFAULT ''",
        "gmail_app_password_enc": "TEXT DEFAULT ''",
        "imap_host": "VARCHAR(200) DEFAULT 'imap.gmail.com'",
        "imap_port": "INTEGER DEFAULT 993",
        "imap_folder": "VARCHAR(200) DEFAULT 'INBOX'",
        "sender_filter": "VARCHAR(300) DEFAULT 'fampay'",
        "subject_filter": "VARCHAR(300) DEFAULT ''",
        "payment_expiry_minutes": "INTEGER DEFAULT 15",
        "min_amount_paise": "INTEGER DEFAULT 1000",
        "max_amount_paise": "INTEGER DEFAULT 10000000",
        "unique_paise_enabled": "BOOLEAN DEFAULT TRUE",
        "auto_check_interval_seconds": "INTEGER DEFAULT 15",
        "imap_status": "VARCHAR(50) DEFAULT 'not_tested'",
        "imap_last_checked_at": "TIMESTAMP",
        "imap_last_error": "TEXT DEFAULT ''",
    },
    "payments": {
        "provider_order_id": "VARCHAR(200) DEFAULT ''",
        "utr": "VARCHAR(100) DEFAULT ''",
        "sender_name": "VARCHAR(300) DEFAULT ''",
        "deposit_id": "INTEGER",
        "amount_paise": "INTEGER",
    },
}


def _migrate_added_columns():
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            if table not in existing_tables:
                continue
            existing = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
        # Best-effort uniqueness for provider order IDs on upgraded databases.
        # Fresh databases already get it from the model. If legacy duplicate
        # data prevents the index, startup must not fail; application-level
        # idempotency checks still apply.
        try:
            with conn.begin_nested():
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_provider_order_id "
                    "ON orders (provider_order_id) WHERE provider_order_id IS NOT NULL"
                ))
        except Exception:
            pass
        # Backfill integer paise from legacy float INR amounts (idempotent).
        for table in ("orders", "payments"):
            if table in existing_tables:
                try:
                    with conn.begin_nested():
                        conn.execute(text(
                            f"UPDATE {table} SET amount_paise = "
                            f"CAST(ROUND(amount * 100) AS INTEGER) "
                            f"WHERE amount_paise IS NULL AND amount IS NOT NULL"))
                except Exception:
                    pass
        # Form-only QR payment migration. Manual methods stay removed (per
        # Kalam's explicit instruction), but FamGateway, Kalam Pay AND
        # built-in FamPay connections and Kalam's explicit primary gateway
        # choice are preserved across every update/startup. This deliberately
        # does not touch bot_connection, authentication or wallet data, and
        # never clears saved values: legacy Binance/Paytm settings stay in
        # the database untouched (the feature is absent from UI/flow).
        # See DATA_PRESERVATION.md — update-only, no data deletion.
        for stmt in (
            "UPDATE payment_methods SET active = FALSE "
            "WHERE method_type NOT IN ('famgateway', 'kalam_pay', 'builtin_fampay')",
            "UPDATE store_settings SET primary_gateway = 'famgateway' "
            "WHERE primary_gateway IS NULL OR primary_gateway NOT IN "
            "('famgateway', 'kalam_pay', 'builtin_fampay')",
        ):
            table = stmt.split()[1]
            if table in existing_tables:
                try:
                    with conn.begin_nested():
                        conn.execute(text(stmt))
                except Exception:
                    pass
        # Normalise NULLs introduced by column additions on old rows.
        for stmt in (
            "UPDATE bot_users SET wallet_balance_paise = 0 WHERE wallet_balance_paise IS NULL",
            "UPDATE bot_users SET referral_earnings_paise = 0 WHERE referral_earnings_paise IS NULL",
            "UPDATE products SET device_types = '[\"all\"]' WHERE device_types IS NULL OR device_types = ''",
        ):
            table = stmt.split()[1]
            if table in existing_tables:
                try:
                    with conn.begin_nested():
                        conn.execute(text(stmt))
                except Exception:
                    pass
