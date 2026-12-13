"""Admin-only System Health / Diagnostics.

Purpose: when something recurs after an update, show the exact non-secret
state (version, database, bot runner/heartbeat, gateways, IMAP, pending
payments, public URL, Firebase) so the root cause is visible instead of
guessed. This module never returns tokens, API keys, passwords, chat IDs,
Gmail addresses or any other secret — booleans, labels, counts and
sanitized safe errors only.
"""
import datetime as dt
import os
import re

from . import (config, firebase_auth, firebase_backup, models, preservation,
               services)

_TOKEN_RE = re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{20,}\b")
_LONG_SECRET_RE = re.compile(r"\b[A-Za-z0-9_-]{40,}\b")


def safe_error(value, limit=300):
    text = str(value or "").strip()
    text = _TOKEN_RE.sub("[redacted]", text)
    text = _LONG_SECRET_RE.sub("[redacted]", text)
    return text[:limit]


def app_commit():
    for name in ("RENDER_GIT_COMMIT", "GIT_COMMIT", "APP_COMMIT",
                 "SOURCE_VERSION", "APP_VERSION"):
        value = os.environ.get(name, "").strip()
        if value:
            return value[:40]
    return ""


def _aware(value):
    if not value:
        return None
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def _age_seconds(value):
    aware = _aware(value)
    if not aware:
        return None
    return max(0, int((models.now() - aware).total_seconds()))


def _runner_kind(runner_id):
    runner_id = str(runner_id or "")
    if runner_id.startswith("web-"):
        return "web_fallback"
    if runner_id.startswith("worker-"):
        return "worker"
    return "none" if not runner_id else "other"


def system_health(db):
    preservation_status = preservation.preservation_status(db)
    conn = db.get(models.BotConnection, 1)
    heartbeat_age = _age_seconds(conn.last_heartbeat) if conn else None
    bot_connected = bool(conn and conn.connected)
    bot_online = bool(bot_connected and heartbeat_age is not None
                      and heartbeat_age < 90)
    primary = services.primary_gateway(db)
    gateways = {}
    for gateway in ("famgateway", "kalam_pay", "builtin_fampay"):
        method = services.gateway_method(db, gateway)
        gateways[gateway] = {
            "configured": services.gateway_configured(db, gateway),
            "active": bool(method and method.active),
            "is_primary": primary == gateway,
        }
    builtin = (db.query(models.PaymentMethod)
               .filter_by(method_type="builtin_fampay")
               .order_by(models.PaymentMethod.active.desc(),
                         models.PaymentMethod.id.desc()).first())
    try:
        public_url = services.resolve_public_base_url(db)
    except Exception:
        public_url = ""
    account = db.get(models.AdminAccount, 1)
    admin_password_configured = bool(
        (account and account.password_hash)
        or config.ADMIN_PASSWORD not in ("", "change-me"))
    secret_key_configured = config.SECRET_KEY not in (
        "", "dev-secret-change-me-in-production")
    pending = {
        "orders": db.query(models.Order).filter(
            models.Order.status.in_(("pending", "paid_claimed"))).count(),
        "deposits": db.query(models.Deposit).filter_by(status="pending").count(),
        "payment_links": db.query(models.PaymentLink).filter_by(
            status="pending").count(),
        "supplier_review": db.query(models.Order).filter(
            models.Order.fulfilment_status.in_(
                ("unknown", "needs_review", "failed"))).count(),
    }
    on_render = bool(os.environ.get("RENDER") or config.RENDER_EXTERNAL_URL
                     or os.environ.get("RENDER_SERVICE_ID"))
    fb_backup = firebase_backup.status()
    firebase_permanent = bool(fb_backup["configured"]
                              and fb_backup["secret_key_ok"]
                              and fb_backup["generation_id"])
    warnings = []
    if preservation_status["sqlite_production_warning"] \
            and not firebase_permanent:
        warnings.append(
            "SQLite on Render without a completed Firebase backup: "
            "updates/redeploys will lose data and connections. Finish "
            "Firebase permanent database setup (FIREBASE_DATABASE.md): "
            "FIREBASE_SERVICE_ACCOUNT_JSON + permanent SECRET_KEY in "
            "Render Environment, then Backup to Firebase now.")
    if not fb_backup["configured"]:
        warnings.append(
            "Firebase permanent database backup is not configured. "
            + fb_backup["setup_needed"])
    elif not fb_backup["generation_id"]:
        warnings.append(
            "Firebase backup is configured but no snapshot exists yet. "
            "Tap Backup to Firebase now in System Health, then redeploy "
            "once to confirm data stays.")
    if fb_backup["last_error"]:
        warnings.append(
            "Firebase backup last error: "
            + safe_error(fb_backup["last_error"], 200))
    if not secret_key_configured:
        warnings.append(
            "SECRET_KEY is missing/default. Set a permanent SECRET_KEY "
            "in Render Environment settings and never change it; saved "
            "secrets and the Firebase snapshot cannot decrypt after a "
            "change unless OLD_SECRET_KEYS is set.")
    if not admin_password_configured:
        warnings.append(
            "ADMIN_PASSWORD is missing/default in the web service "
            "Environment settings.")
    if preservation_status["bot_desired_state"] == "connected" and not bot_online:
        warnings.append(
            "Bot should be connected but heartbeat is stale/missing. Check "
            "worker is deployed on the latest commit, or web fallback is "
            "enabled; check for another panel polling the same token (409).")
    if not gateways.get(primary, {}).get("configured"):
        warnings.append(
            f"Primary gateway '{primary}' is not fully configured, so new "
            "payments cannot start. Configure it in Payment Gateways or "
            "select a configured primary.")
    if not public_url:
        warnings.append(
            "Public website URL was not detected. Payment links/webhooks "
            "need the deployed HTTPS URL (Render URL or saved gateway URL).")
    elif not public_url.startswith("https://"):
        warnings.append("Public website URL is not HTTPS; webhooks may fail.")
    if builtin and builtin.imap_last_error:
        warnings.append(
            "Built-in FamPay IMAP last check failed: "
            + safe_error(builtin.imap_last_error, 160)
            + " Run Test IMAP in Payment Gateways for the exact fix.")
    if not app_commit():
        warnings.append(
            "App commit/version is not exposed by this deployment, so the "
            "live version cannot be confirmed here. Compare the Render "
            "deploy commit with GitHub main.")
    return {
        "ok": not warnings,
        "checked_at": models.now().isoformat(),
        "app": {
            "commit": app_commit(),
            "service_name": os.environ.get("RENDER_SERVICE_NAME", ""),
            "service_type": os.environ.get("RENDER_SERVICE_TYPE", "web"),
            "on_render": on_render,
            "embedded_bot_worker": config.EMBEDDED_BOT_WORKER,
            "public_base_url": public_url,
        },
        "database": {
            "type": preservation_status["database_type"],
            "persistent": bool(preservation_status["database_persistent"]
                               or firebase_permanent),
            "sqlite_production_warning":
                preservation_status["sqlite_production_warning"],
            "firebase_backup_persistent": firebase_permanent,
        },
        "firebase_backup": fb_backup,
        "security_config": {
            "secret_key_configured": secret_key_configured,
            "old_secret_keys_configured":
                preservation_status["old_secret_keys_configured"],
            "admin_password_configured": admin_password_configured,
        },
        "bot": {
            "desired_state": preservation_status["bot_desired_state"],
            "connected": bot_connected,
            "online": bot_online,
            "status": (conn.status if conn else "disconnected") or "",
            "username": (conn.bot_username if conn else "") or "",
            "runner": _runner_kind(conn.runner_id if conn else ""),
            "heartbeat_age_seconds": heartbeat_age,
            "last_heartbeat": (_aware(conn.last_heartbeat).isoformat()
                               if conn and conn.last_heartbeat else None),
            "last_error": safe_error(conn.last_error if conn else ""),
            "vault_present": preservation_status["bot_vault_present"],
            "env_recovery_present":
                preservation_status["bot_env_recovery_present"],
        },
        "payments": {
            "primary_gateway": primary,
            "gateways": gateways,
            "pending": pending,
        },
        "imap": {
            "configured": gateways["builtin_fampay"]["configured"],
            "status": (builtin.imap_status if builtin else "not_configured"),
            "last_checked_at": (_aware(builtin.imap_last_checked_at).isoformat()
                                if builtin and builtin.imap_last_checked_at
                                else None),
            "last_error": safe_error(builtin.imap_last_error if builtin else ""),
        },
        "firebase": {
            "enabled": firebase_auth.firebase_enabled(),
            "project_id": firebase_auth.project_id(),
            "admin_emails_configured": bool(firebase_auth.admin_emails()),
            "firestore_sync_enabled":
                firebase_auth.auth_config()["firestore_sync_enabled"],
            "admin_linked": bool(account and account.firebase_uid),
        },
        "connection_preservation": preservation_status,
        "warnings": warnings,
    }
