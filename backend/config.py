import os

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./app.db")
# Render/Heroku style postgres:// -> postgresql://
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-change-me-in-production")
# Previous SECRET_KEY values (comma/newline separated), only for decrypting
# and re-encrypting saved connection secrets after a deliberate rotation.
OLD_SECRET_KEYS = os.environ.get("OLD_SECRET_KEYS", "")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "change-me")
SHOP_NAME = os.environ.get("SHOP_NAME", "KALAM FF PANEL")
# Fallback bot username for t.me links before the bot is connected/verified.
BOT_USERNAME = os.environ.get("BOT_USERNAME", "KALAMFFPANEL1BOT").lstrip("@")
# Optional env fallbacks so the bot can also be configured without the dashboard
ENV_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
ENV_ADMIN_CHAT_IDS = os.environ.get("ADMIN_CHAT_IDS", "")
# Optional env recovery for payment gateways (Render Environment only).
ENV_FAMGATEWAY_API_KEY = os.environ.get("FAMGATEWAY_API_KEY", "")
ENV_FAMGATEWAY_PUBLIC_BASE_URL = os.environ.get("FAMGATEWAY_PUBLIC_BASE_URL", "")
ENV_KALAM_PAY_BASE_URL = os.environ.get("KALAM_PAY_BASE_URL", "")
ENV_KALAM_PAY_API_KEY = os.environ.get("KALAM_PAY_API_KEY", "")
ENV_KALAM_PAY_WEBHOOK_SECRET = os.environ.get("KALAM_PAY_WEBHOOK_SECRET", "")
RENDER_EXTERNAL_URL = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip()
ENV_KALAM_PAY_PUBLIC_BASE_URL = os.environ.get("KALAM_PAY_PUBLIC_BASE_URL", "")
ENV_PRIMARY_GATEWAY = os.environ.get("PRIMARY_GATEWAY", "")
# Optional env recovery for the built-in FamPay gateway (Render only).
ENV_BUILTIN_FAMPAY_UPI_ID = os.environ.get("BUILTIN_FAMPAY_UPI_ID", "")
ENV_BUILTIN_FAMPAY_PAYEE_NAME = os.environ.get("BUILTIN_FAMPAY_PAYEE_NAME", "")
ENV_BUILTIN_FAMPAY_GMAIL = os.environ.get("BUILTIN_FAMPAY_GMAIL", "")
ENV_BUILTIN_FAMPAY_APP_PASSWORD = os.environ.get("BUILTIN_FAMPAY_APP_PASSWORD", "")
ENV_BUILTIN_FAMPAY_IMAP_HOST = os.environ.get("BUILTIN_FAMPAY_IMAP_HOST", "")
ENV_BUILTIN_FAMPAY_IMAP_PORT = os.environ.get("BUILTIN_FAMPAY_IMAP_PORT", "")
WEBHOOK_SECRET = os.environ.get("PAYMENT_WEBHOOK_SECRET", "")
TOKEN_TTL_SECONDS = int(os.environ.get("ADMIN_TOKEN_TTL_SECONDS", "86400"))

# Run a bot-polling fallback inside the web service when no separate
# worker heartbeat is fresh. Auto-enabled for every web deployment
# unless explicitly disabled with EMBEDDED_BOT_WORKER=false.
EMBEDDED_BOT_WORKER = os.environ.get("EMBEDDED_BOT_WORKER", "auto").lower()

# Optional Firebase Authentication for the WEBSITE admin login only.
# The Telegram bot, polling, payments and wallet do not use Firebase.
# ADMIN_PASSWORD login always remains as fallback/recovery.
FIREBASE_PROJECT_ID = os.environ.get("FIREBASE_PROJECT_ID", "kalam-panel-1").strip()
FIREBASE_ADMIN_EMAILS = os.environ.get("FIREBASE_ADMIN_EMAILS", "kalam172010@gmail.com").strip()
# Service-account JSON (for Firestore profile sync) is read from
# FIREBASE_SERVICE_ACCOUNT_JSON / GOOGLE_APPLICATION_CREDENTIALS by
# backend/firebase_auth.py. Never commit it or paste it in chat.
#
# Firebase Firestore permanent database backup (Kalam's chosen permanent
# data store): the whole SQL database is snapshotted, encrypted with a key
# derived from SECRET_KEY, and stored chunked in Firestore so data survives
# Render redeploys even on ephemeral SQLite. See FIREBASE_DATABASE.md.
# Requires FIREBASE_SERVICE_ACCOUNT_JSON (Render Environment only) and a
# stable, non-default SECRET_KEY that must never change afterwards.
FIRESTORE_BACKUP_ENABLED = os.environ.get(
    "FIRESTORE_BACKUP_ENABLED", "true").strip().lower() not in (
        "0", "false", "no", "off")
FIREBASE_BACKUP_COLLECTION = os.environ.get(
    "FIREBASE_BACKUP_COLLECTION", "system_backups").strip() or "system_backups"
try:
    FIRESTORE_BACKUP_INTERVAL_SECONDS = max(
        60, int(os.environ.get("FIRESTORE_BACKUP_INTERVAL_SECONDS", "300")))
except ValueError:
    FIRESTORE_BACKUP_INTERVAL_SECONDS = 300
try:
    FIRESTORE_BACKUP_DEBOUNCE_SECONDS = max(
        0.0, float(os.environ.get("FIRESTORE_BACKUP_DEBOUNCE_SECONDS", "5")))
except ValueError:
    FIRESTORE_BACKUP_DEBOUNCE_SECONDS = 5.0
