import datetime as dt
import hashlib
import hmac
import io
import json
import os
import threading
import time
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from . import (config, crypto, diagnostics, famgateway, firebase_auth,
               firebase_backup, kalam_pay, models, preservation, security,
               services, supplier, telegram_api)
from .database import SessionLocal, get_db, init_db

app = FastAPI(title="Telegram Bot Management System")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)


_EMBEDDED_RUNNER_STARTED = False
_PAYMENT_MAINTENANCE_STARTED = False
_BUILTIN_IMAP_TEST_AT = {}
_BUILTIN_IMAP_CHECK_AT = {}
_PUBLIC_PAY_HITS = {}
_PUBLIC_PAY_CONFIRM_HITS = {}


def _embedded_bot_loop():
    """Fallback Telegram polling inside the web service.

    If the separate Render worker is missing/stopped, connecting the bot in
    the website still makes Telegram messages arrive. poll_once() claims
    polling only when no fresh worker heartbeat exists, so the worker and
    web fallback do not poll at the same time.
    """
    from . import bot_worker

    runner_id = f"web-{uuid.uuid4().hex}"
    prepared_token = ""
    time.sleep(0.5)
    while True:
        db = SessionLocal()
        try:
            prepared_token, sleep_seconds = bot_worker.poll_once(
                db, prepared_token, runner_id=runner_id)
        except Exception as exc:  # poll_once handles most errors; keep thread alive
            print(f"Embedded bot fallback error: {diagnostics.safe_error(exc)}")
            sleep_seconds = 5
        finally:
            db.close()
        time.sleep(sleep_seconds or 0.2)


def _start_embedded_bot_fallback():
    global _EMBEDDED_RUNNER_STARTED
    if _EMBEDDED_RUNNER_STARTED:
        return
    mode = config.EMBEDDED_BOT_WORKER
    # Auto = always on. A manual Render web deploy may use SQLite or miss
    # DATABASE_URL; polling must still start after website Connect.
    enabled = mode not in ("0", "false", "no", "off")
    if not enabled:
        return
    _EMBEDDED_RUNNER_STARTED = True
    threading.Thread(target=_embedded_bot_loop, name="embedded-bot-fallback", daemon=True).start()
    print("Embedded Telegram bot fallback started (activates if worker heartbeat is stale)")


def _payment_maintenance_loop():
    """Verify pending gateway payments independently of Telegram polling.

    Root-cause fix: auto-confirm previously ran only inside the bot polling
    cycle, so a disconnected/stale bot also stopped FamGateway/Kalam Pay/
    IMAP payment confirmation. Verification is idempotent (provider order,
    UTR/email dedupe, wallet-ledger and fulfilment claims), so running it
    in the web service as well as the worker cannot credit/deliver twice.
    """
    interval = max(10, int(os.environ.get("PAYMENT_MAINTENANCE_SECONDS", "15")))
    time.sleep(3)
    while True:
        db = SessionLocal()
        try:
            services.auto_confirm_gateway_payments(db, limit=10)
            services.expire_gateway_orders(db)
            # Periodic Firebase snapshot when bot/payment background work
            # changed data (internally throttled + change-checked; a
            # backup failure never blocks payment verification).
            firebase_backup.maybe_periodic_backup(db)
        except Exception as exc:
            print(f"Payment maintenance error: {diagnostics.safe_error(exc)}")
        finally:
            db.close()
        time.sleep(interval)


def _start_payment_maintenance():
    global _PAYMENT_MAINTENANCE_STARTED
    if _PAYMENT_MAINTENANCE_STARTED:
        return
    mode = os.environ.get("PAYMENT_MAINTENANCE", "auto").lower()
    if mode in ("0", "false", "no", "off"):
        return
    _PAYMENT_MAINTENANCE_STARTED = True
    threading.Thread(target=_payment_maintenance_loop,
                     name="payment-maintenance", daemon=True).start()
    print("Payment maintenance started (gateway auto-confirm + expiry)")


@app.middleware("http")
async def _firebase_auto_backup(request: Request, call_next):
    """After a successful mutating API request, schedule a debounced
    Firebase snapshot so entered data becomes permanent within seconds.
    Backup/restore/health endpoints are excluded to avoid backup loops;
    scheduling is a no-op until Firebase backup is configured and can
    never block or fail the request itself."""
    response = await call_next(request)
    try:
        path = request.url.path or ""
        if (request.method in ("POST", "PUT", "PATCH", "DELETE")
                and response.status_code < 400
                and path.startswith("/api/")
                and not path.startswith("/api/admin/firebase-")
                and path != "/api/admin/health-diagnostics"):
            firebase_backup.schedule_backup(reason=f"{request.method} {path}")
    except Exception:
        pass
    return response


@app.on_event("startup")
def startup():
    init_db()
    # Capture any pre-existing local data into Firebase shortly after
    # startup (debounced, change-checked, empty-DB overwrite guard inside).
    firebase_backup.schedule_backup(reason="startup")
    _start_embedded_bot_fallback()
    _start_payment_maintenance()
    if config.ADMIN_PASSWORD == "change-me":
        print("WARNING: ADMIN_PASSWORD is still the default. Set it in environment variables!")
    if config.SECRET_KEY == "dev-secret-change-me-in-production":
        print("WARNING: SECRET_KEY is still the default. Set it in environment variables!")


# ---------- schemas ----------
class LoginIn(BaseModel):
    password: str


class BotConnectIn(BaseModel):
    bot_token: str = ""
    api_key: str = ""
    admin_chat_ids: str = ""


class PlanIn(BaseModel):
    id: int | None = None
    duration_label: str
    user_price_paise: int | None = None
    price: float | None = None
    reseller_price_paise: int | None = None
    reseller_price: float | None = None
    remote_duration: str = ""
    active: bool = True
    position: int | None = None


class ProductIn(BaseModel):
    name: str
    platform: str = ""
    description: str = ""
    price: float = 0
    active: bool = True
    fulfilment_source: str = "local"  # local|supplier
    supplier_product_id: str = ""
    supplier_duration: str = ""
    device_types: list[str] = ["all"]
    custom_device_label: str = ""
    display_position: int = 0
    custom_emoji_id: str = ""
    channel_link: str = ""
    plans: list[PlanIn] | None = None


class ProductImportIn(BaseModel):
    format: str  # csv|json
    content: str
    update_existing: bool = False


class KeyIn(BaseModel):
    product_id: int
    plan_id: int | None = None
    key_value: str
    price: float | None = None
    is_reseller: bool = False
    reseller_name: str = ""
    expires_at: str | None = None


class KeyBulkIn(BaseModel):
    product_id: int
    plan_id: int | None = None
    keys_text: str  # one key per line, or CSV (first column used)
    price: float | None = None
    is_reseller: bool = False
    reseller_name: str = ""
    expires_at: str | None = None


class KeyGenerateIn(BaseModel):
    product_id: int
    plan_id: int | None = None
    count: int = 10
    prefix: str = "KEY"
    price: float | None = None
    is_reseller: bool = False
    reseller_name: str = ""
    expires_at: str | None = None


class KeyEditIn(BaseModel):
    plan_id: int | None = None
    key_value: str | None = None
    price: float | None = None
    status: str | None = None
    is_reseller: bool | None = None
    reseller_name: str | None = None
    expires_at: str | None = None


class SupplierSettingsIn(BaseModel):
    enabled: bool = False
    api_key: str = ""       # blank preserves existing; never returned
    master_key: str = ""    # optional; blank preserves existing
    clear_master_key: bool = False
    endpoint: str = ""      # blank keeps current; allowlist only


class WalletAdjustIn(BaseModel):
    amount_paise: int  # signed: positive credit, negative debit
    reason: str = ""
    idempotency_key: str = ""


class DepositCreateIn(BaseModel):
    telegram_user_id: int
    username: str = ""
    amount_paise: int
    method: str = "famgateway"
    reference: str = ""
    start_checkout: bool = False


class StoreSettingsIn(BaseModel):
    shop_name: str | None = None
    tagline: str | None = None
    support_username: str | None = None
    update_channel_link: str | None = None
    how_to_use_link: str | None = None
    how_to_use_text: str | None = None
    dashboard_url: str | None = None
    private_admin_channel_id: str | None = None
    public_feedback_channel_id: str | None = None
    public_feedback_channel_link: str | None = None
    custom_buttons: list[dict] | None = None
    min_deposit_paise: int | None = None
    max_deposit_paise: int | None = None
    deposit_qr_expiry_minutes: int | None = None
    referral_bonus_paise: int | None = None
    daily_gift_min_paise: int | None = None
    daily_gift_max_paise: int | None = None
    spin_cooldown_hours: int | None = None
    primary_gateway: str | None = None
    binance_enabled: bool | None = None
    binance_pay_id: str | None = None
    binance_usdt_rate: float | None = None
    binance_support: str | None = None
    paytm_upi_id: str | None = None
    paytm_instructions: str | None = None


class BroadcastIn(BaseModel):
    message: str
    button_label: str = ""
    button_url: str = ""
    target: str = "all"
    client_request_id: str = ""


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str


class SupplierRetryIn(BaseModel):
    confirmed_checked_supplier_panel: bool = False


class ManualKeyIn(BaseModel):
    key_value: str


class PaymentMethodIn(BaseModel):
    name: str
    method_type: str = "famgateway"
    upi_id: str = ""
    gateway_name: str = ""
    api_key: str = ""
    webhook_secret: str = ""
    instructions: str = ""
    public_base_url: str = ""
    gateway_base_url: str = ""  # Kalam Pay only
    # Built-in FamPay gateway only
    payee_name: str = ""
    gmail_address: str = ""
    gmail_app_password: str = ""  # blank preserves saved; never returned
    imap_host: str = "imap.gmail.com"
    imap_port: int = 993
    imap_folder: str = "INBOX"
    sender_filter: str = "fampay"
    subject_filter: str = ""
    payment_expiry_minutes: int = 15
    min_amount_paise: int = 1000
    max_amount_paise: int = 10000000
    unique_paise_enabled: bool = True
    auto_check_interval_seconds: int = 15
    active: bool = True


# ---------- serializers (never include secrets) ----------
def plan_out(db, product, plan):
    is_supplier = (product.fulfilment_source or "local") == "supplier"
    return {
        "id": plan.id, "product_id": product.id,
        "duration_label": plan.duration_label,
        "user_price_paise": int(plan.user_price_paise or 0),
        "user_price": int(plan.user_price_paise or 0) / 100,
        "reseller_price_paise": plan.reseller_price_paise,
        "reseller_price": (plan.reseller_price_paise / 100
                           if plan.reseller_price_paise is not None else None),
        "remote_duration": plan.remote_duration or "",
        "active": bool(plan.active), "position": int(plan.position or 0),
        "stock": None if is_supplier else services.plan_stock(db, product, plan),
        "api_badge": bool(is_supplier),
        "supplier_ready": services.product_supplier_ready(db, product, plan)
        if is_supplier else False,
    }


def product_out(db, p):
    plans = services.all_plans(db, p.id)
    if not plans:
        plans = [services.default_plan(db, p)]
    return {
        "id": p.id, "name": p.name, "platform": p.platform, "description": p.description,
        "price": p.price, "price_paise": services.to_paise(p.price or 0),
        "active": p.active,
        "fulfilment_source": p.fulfilment_source or "local",
        "supplier_product_id": p.supplier_product_id or "",
        "supplier_duration": p.supplier_duration or "",
        "device_types": services.product_device_types(p),
        "custom_device_label": p.custom_device_label or "",
        "display_position": int(p.display_position or 0),
        "custom_emoji_id": p.custom_emoji_id or "",
        "channel_link": p.channel_link or "",
        "plans": [plan_out(db, p, plan) for plan in plans],
        "supplier_ready": services.product_supplier_ready(db, p),
        "available": services.available_stock(db, p.id),
        "sold": db.query(func.count(models.LicenseKey.id)).filter_by(product_id=p.id, status="sold").scalar() or 0,
    }


def member_out(db, u):
    return {
        "id": u.id, "telegram_id": u.telegram_id,
        "telegram_user_id": u.telegram_id,
        "username": u.username or "", "first_name": u.first_name or "",
        "wallet_balance_paise": int(u.wallet_balance_paise or 0),
        "wallet_balance": int(u.wallet_balance_paise or 0) / 100,
        "total_deposited_paise": int(db.query(func.coalesce(func.sum(models.Deposit.amount_paise), 0)).filter_by(telegram_user_id=u.telegram_id, status="approved").scalar() or 0),
        "total_spent_paise": int(db.query(func.coalesce(func.sum(models.Order.amount_paise), 0)).filter_by(telegram_user_id=u.telegram_id, status="delivered").scalar() or 0),
        "is_reseller": bool(u.is_reseller),
        "reseller_status": u.reseller_status or "none",
        "reseller_requested_at": u.reseller_requested_at.isoformat()
        if u.reseller_requested_at else None,
        "banned": bool(u.banned), "language": u.language or "en",
        "referred_by_telegram_id": u.referred_by_telegram_id,
        "referral_count": db.query(func.count(models.BotUser.id)).filter_by(
            referred_by_telegram_id=u.telegram_id).scalar() or 0,
        "referral_earnings_paise": int(u.referral_earnings_paise or 0),
        "last_lucky_at": u.last_lucky_at.isoformat() if u.last_lucky_at else None,
        "orders_count": db.query(func.count(models.Order.id)).filter_by(
            telegram_user_id=u.telegram_id).scalar() or 0,
        "created_at": u.created_at.isoformat() if u.created_at else None,
        "last_seen_at": u.last_seen_at.isoformat() if u.last_seen_at else None,
    }


def deposit_out(d):
    return {
        "id": d.id, "telegram_user_id": d.telegram_user_id,
        "username": d.username or "",
        "amount_paise": int(d.amount_paise or 0),
        "amount": int(d.amount_paise or 0) / 100,
        "method": d.method, "status": d.status,
        "reference": d.reference or "",
        "provider_order_id": d.provider_order_id or "",
        "provider_checkout_url": d.provider_checkout_url or "",
        "provider_qr_url": d.provider_qr_url or "",
        "provider_payable_amount": d.provider_payable_amount,
        "provider_status": d.provider_status or "",
        "expires_at": d.expires_at.isoformat() if d.expires_at else None,
        "reviewed_by": d.reviewed_by or "",
        "reviewed_at": d.reviewed_at.isoformat() if d.reviewed_at else None,
        "credited_at": d.credited_at.isoformat() if d.credited_at else None,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "manual_approval_required": False,
    }


def broadcast_out(db, b, include_deliveries=False):
    data = {
        "id": b.id, "message": b.message,
        "button_label": b.button_label or "", "button_url": b.button_url or "",
        "target": b.target, "client_request_id": b.client_request_id or "",
        "status": b.status, "total_count": int(b.total_count or 0),
        "sent_count": int(b.sent_count or 0),
        "failed_count": int(b.failed_count or 0),
        "queued_count": db.query(func.count(models.BroadcastDelivery.id)).filter_by(
            broadcast_id=b.id, status="queued").scalar() or 0,
        "created_by": b.created_by or "",
        "created_at": b.created_at.isoformat() if b.created_at else None,
        "completed_at": b.completed_at.isoformat() if b.completed_at else None,
    }
    if include_deliveries:
        data["deliveries"] = [{
            "id": d.id, "telegram_user_id": d.telegram_user_id,
            "status": d.status, "error": d.error or "",
            "sent_at": d.sent_at.isoformat() if d.sent_at else None,
        } for d in db.query(models.BroadcastDelivery).filter_by(
            broadcast_id=b.id).order_by(models.BroadcastDelivery.id).limit(500)]
    return data


def key_out(db, k):
    product = db.get(models.Product, k.product_id)
    return {
        "id": k.id, "product_id": k.product_id, "plan_id": k.plan_id,
        "source": k.source or "local",
        "product_name": product.name if product else "",
        "key_value": k.key_value, "price": k.price, "status": k.status,
        "is_reseller": k.is_reseller, "reseller_name": k.reseller_name,
        "expires_at": k.expires_at.isoformat() if k.expires_at else None,
        "order_id": k.order_id, "sold_to_user_id": k.sold_to_user_id,
        "created_at": k.created_at.isoformat() if k.created_at else None,
    }


def order_out(db, o):
    product = db.get(models.Product, o.product_id)
    return {
        "id": o.id, "telegram_user_id": o.telegram_user_id, "username": o.username,
        "product_id": o.product_id, "product_name": product.name if product else "",
        "plan_id": o.plan_id, "plan_label": o.plan_label or "",
        "license_key_id": o.license_key_id,
        "amount": o.amount,
        "amount_paise": int(o.amount_paise or services.to_paise(o.amount)),
        "payment_source": o.payment_source or o.payment_provider or "",
        "buyer_is_reseller": bool(o.buyer_is_reseller),
        "status": o.status,
        "payment_provider": o.payment_provider or "",
        "provider_order_id": o.provider_order_id or "",
        "provider_checkout_url": o.provider_checkout_url or "",
        "provider_qr_url": o.provider_qr_url or "",
        "provider_payable_amount": o.provider_payable_amount,
        "provider_status": o.provider_status or "",
        "provider_expires_at": o.provider_expires_at.isoformat() if o.provider_expires_at else None,
        "fulfilment_source": o.fulfilment_source or "local",
        "supplier_product_id": o.supplier_product_id or "",
        "supplier_duration": o.supplier_duration or "",
        "fulfilment_status": o.fulfilment_status or "not_required",
        "supplier_attempt_count": o.supplier_attempt_count or 0,
        "supplier_reference": o.supplier_reference or "",
        "supplier_cost": o.supplier_cost,
        "supplier_balance": o.supplier_balance,
        "supplier_error": o.supplier_error or "",
        "payment_confirmed_at": o.payment_confirmed_at.isoformat() if o.payment_confirmed_at else None,
        "created_at": o.created_at.isoformat() if o.created_at else None,
        "delivered_at": o.delivered_at.isoformat() if o.delivered_at else None,
    }


def payment_out(p):
    return {
        "id": p.id, "order_id": p.order_id, "deposit_id": p.deposit_id,
        "method_id": p.method_id,
        "transaction_id": p.transaction_id, "amount": p.amount,
        "amount_paise": int(p.amount_paise or services.to_paise(p.amount)),
        "status": p.status,
        "provider": p.provider, "provider_order_id": p.provider_order_id or "",
        "utr": p.utr or "", "sender_name": p.sender_name or "",
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


def _masked(enc):
    return crypto.mask(crypto.decrypt_or_empty(enc)) if enc else ""


def _builtin_stats(db):
    if db is None:
        return None
    deposits = db.query(models.Deposit).filter_by(method="builtin_fampay")
    orders = db.query(models.Order).filter_by(
        payment_provider=services.BUILTIN_PROVIDER)
    return {
        "pending": deposits.filter_by(status="pending").count()
        + orders.filter(models.Order.status.in_(("pending", "paid_claimed"))).count()
        + db.query(models.PaymentLink).filter_by(
            gateway_type="builtin_fampay", status="pending").count(),
        "success": deposits.filter_by(status="approved").count()
        + orders.filter_by(status="delivered").count(),
        "expired": deposits.filter_by(status="expired").count()
        + orders.filter_by(provider_status="expired").count(),
    }


def method_out(m, db=None):
    return {
        "id": m.id, "name": m.name, "method_type": m.method_type, "upi_id": m.upi_id,
        "gateway_name": m.gateway_name,
        "api_key_masked": _masked(m.api_key_enc),
        "webhook_secret_set": bool(m.webhook_secret_enc),
        "instructions": m.instructions, "public_base_url": m.public_base_url or "",
        "gateway_base_url": getattr(m, "gateway_base_url", "") or "",
        "famgateway_webhook_url": (
            f"{m.public_base_url.rstrip('/')}/api/webhooks/famgateway"
            if m.method_type == "famgateway" and m.public_base_url else ""
        ),
        "kalam_pay_webhook_url": (
            f"{m.public_base_url.rstrip('/')}/api/webhooks/kalam-pay"
            if m.method_type == "kalam_pay" and m.public_base_url else ""
        ),
        "configured": bool(
            services.builtin_configured(m) if m.method_type == "builtin_fampay"
            else services.kalam_pay_configured(m) if m.method_type == "kalam_pay"
            else services.famgateway_configured(m)),
        "active": m.active,
        # Built-in FamPay fields (App Password itself is never returned)
        "payee_name": getattr(m, "payee_name", "") or "",
        "gmail_address": getattr(m, "gmail_address", "") or "",
        "gmail_app_password_set": bool(getattr(m, "gmail_app_password_enc", "")),
        "gmail_app_password_masked": _masked(getattr(m, "gmail_app_password_enc", "")),
        "imap_host": getattr(m, "imap_host", "") or "imap.gmail.com",
        "imap_port": int(getattr(m, "imap_port", 993) or 993),
        "imap_folder": getattr(m, "imap_folder", "") or "INBOX",
        "sender_filter": getattr(m, "sender_filter", "") or "",
        "subject_filter": getattr(m, "subject_filter", "") or "",
        "payment_expiry_minutes": int(getattr(m, "payment_expiry_minutes", 15) or 15),
        "min_amount_paise": int(getattr(m, "min_amount_paise", 1000) or 1000),
        "max_amount_paise": int(getattr(m, "max_amount_paise", 10000000) or 10000000),
        "unique_paise_enabled": bool(getattr(m, "unique_paise_enabled", True)),
        "auto_check_interval_seconds": int(getattr(m, "auto_check_interval_seconds", 15) or 15),
        "imap_status": getattr(m, "imap_status", "") or "not_tested",
        "imap_connected": (getattr(m, "imap_status", "") == "connected"),
        "imap_last_checked_at": (m.imap_last_checked_at.isoformat()
                                 if getattr(m, "imap_last_checked_at", None) else None),
        "imap_last_error": getattr(m, "imap_last_error", "") or "",
        "builtin_stats": _builtin_stats(db) if (db is not None and m.method_type == "builtin_fampay") else None,
    }


def supplier_settings_out(db, settings):
    api_key, master_key = services.supplier_credentials(settings)
    return {
        "enabled": bool(settings.enabled),
        "configured": services.supplier_configured(settings),
        "endpoint": settings.endpoint or supplier.ENDPOINT,
        "allowed_endpoints": list(supplier.ALLOWED_ENDPOINTS),
        "master_key_required": False,
        "api_key_masked": crypto.mask(api_key) if api_key else "",
        "master_key_masked": crypto.mask(master_key) if master_key else "",
        "api_key_set": bool(api_key),
        "master_key_set": bool(master_key),
    }


def connection_out(conn):
    heartbeat = conn.last_heartbeat
    online = bool(
        conn.connected and heartbeat
        and (models.now() - (heartbeat if heartbeat.tzinfo else heartbeat.replace(tzinfo=dt.timezone.utc))).total_seconds() < 90
    )
    return {
        "connected": conn.connected,
        "status": "online" if online else ("connecting" if conn.connected else "disconnected"),
        "bot_username": conn.bot_username,
        "bot_id": conn.bot_id,
        "admin_chat_ids": conn.admin_chat_ids,
        "bot_token_masked": _masked(conn.bot_token_enc),
        "api_key_masked": _masked(conn.api_key_enc),
        "last_heartbeat": heartbeat.isoformat() if heartbeat else None,
        "last_error": conn.last_error,
    }


# ---------- auth ----------
# Two website-admin login methods:
# 1. Existing admin password (ADMIN_PASSWORD / dashboard-changed password).
#    Always available as fallback/recovery.
# 2. Optional Firebase Authentication (Email/Password or Google), only when
#    FIREBASE_PROJECT_ID + FIREBASE_ADMIN_EMAILS are configured. The ID token
#    is verified server-side; only a verified allow-listed email becomes
#    admin, and the same existing admin token is issued afterwards.
# Neither method touches the Telegram bot connection/settings or polling.
@app.get("/api/auth/config")
def auth_config():
    return firebase_auth.auth_config()


@app.post("/api/auth/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    if not security.check_password(body.password, db):
        raise HTTPException(401, "Wrong admin password")
    return {"token": security.make_token(db)}


class FirebaseLoginIn(BaseModel):
    id_token: str = ""


@app.post("/api/auth/firebase")
def firebase_login(body: FirebaseLoginIn, db: Session = Depends(get_db)):
    try:
        claims = firebase_auth.verify_id_token(body.id_token)
        uid, email = firebase_auth.check_admin_claims(claims)
    except firebase_auth.FirebaseAuthError as exc:
        raise HTTPException(exc.status_code, str(exc))
    account = db.get(models.AdminAccount, 1)
    if account is None:
        account = models.AdminAccount(id=1, token_version=0)
        db.add(account)
    # Map the verified Firebase identity onto the existing singleton admin.
    # The allow-listed verified email is the authority; password fields and
    # token_version are deliberately left unchanged.
    account.firebase_uid = uid
    account.firebase_email = email
    services.log(db, "admin_firebase_login", f"Firebase admin login: {email}")
    db.commit()
    # Non-secret Firestore profile/setup-status sync (best-effort; login
    # never fails because Firestore is unavailable). No bot token, API keys,
    # chat IDs, wallet or payment data is included.
    try:
        conn = services.get_connection(db)
        famgateway_configured = db.query(models.PaymentMethod).filter(
            models.PaymentMethod.method_type == "famgateway",
            models.PaymentMethod.active == True,  # noqa: E712
            models.PaymentMethod.api_key_enc != "",
        ).count() > 0
        supplier_row = db.get(models.SupplierSettings, 1)
        firebase_auth.sync_admin_profile(uid, {
            "email": email,
            "display_name": str(claims.get("name") or ""),
            "auth_provider": "firebase",
            "shop_name": services.shop_name(db),
            "bot_username": services.bot_username(db),
            "bot_connected": bool(conn.connected),
            "fampay_qr_configured": bool(famgateway_configured),
            "supplier_configured": bool(
                supplier_row and supplier_row.enabled and supplier_row.api_key_enc),
            "last_login_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        })
    except Exception:
        pass
    return {"token": security.make_token(db), "email": email}


@app.get("/api/admin/profile", dependencies=[Depends(security.require_admin)])
def admin_profile(db: Session = Depends(get_db)):
    account = db.get(models.AdminAccount, 1)
    conn = services.get_connection(db)
    return {
        "shop_name": services.shop_name(db),
        "bot_username": services.bot_username(db),
        "admin_chat_ids": conn.admin_chat_ids or "",
        "password_source": "database" if account and account.password_hash else "environment",
        "token_version": int(account.token_version or 0) if account else 0,
        "firebase_enabled": firebase_auth.firebase_enabled(),
        "firebase_linked": bool(account and account.firebase_uid),
        "firebase_email": (account.firebase_email or "") if account else "",
        "firestore_sync_enabled": firebase_auth.auth_config()["firestore_sync_enabled"],
    }


@app.post("/api/admin/change-password", dependencies=[Depends(security.require_admin)])
def change_admin_password(body: ChangePasswordIn, db: Session = Depends(get_db)):
    if not security.check_password(body.current_password, db):
        raise HTTPException(401, "Current password is wrong")
    if len(body.new_password or "") < 8:
        raise HTTPException(400, "New password must be at least 8 characters")
    account = db.get(models.AdminAccount, 1)
    if account is None:
        account = models.AdminAccount(id=1, token_version=0)
        db.add(account)
    salt, digest = security.hash_password(body.new_password)
    account.password_salt = salt
    account.password_hash = digest
    account.token_version = int(account.token_version or 0) + 1
    services.log(db, "admin_password_changed", "Admin password changed; old tokens invalidated")
    db.commit()
    return {"ok": True, "token": security.make_token(db),
            "token_version": account.token_version}


@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    return {"ok": True, "shop": services.shop_name(db),
            "bot_username": services.bot_username(db),
            "commit": diagnostics.app_commit(),
            "connection_preservation": preservation.preservation_status(db)}


@app.get("/api/admin/health-diagnostics",
         dependencies=[Depends(security.require_admin)])
def health_diagnostics(db: Session = Depends(get_db)):
    """Admin-only root-cause diagnostics. Non-secret status only."""
    return diagnostics.system_health(db)


@app.get("/api/admin/firebase-backup/status",
         dependencies=[Depends(security.require_admin)])
def firebase_backup_status():
    """Firebase permanent-database backup status. Non-secret only."""
    return firebase_backup.status()


@app.post("/api/admin/firebase-backup",
          dependencies=[Depends(security.require_admin)])
def firebase_backup_now(db: Session = Depends(get_db)):
    """Admin: snapshot the whole database to Firebase Firestore now."""
    result = firebase_backup.backup_now(db=db, reason="admin", force=True)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error")
                            or "Firebase backup failed")
    return result


class FirebaseRestoreIn(BaseModel):
    confirm: bool = False


@app.post("/api/admin/firebase-restore",
          dependencies=[Depends(security.require_admin)])
def firebase_restore(body: FirebaseRestoreIn,
                     db: Session = Depends(get_db)):
    """Admin explicit restore from Firebase. Requires confirm=true; a
    pre-restore snapshot generation is taken first, and automatic
    startup restore never overwrites meaningful local data."""
    if not body.confirm:
        raise HTTPException(
            400, "Confirm restore from Firebase first. Current local data "
                 "is snapshotted to Firebase before anything is replaced.")
    result = firebase_backup.restore_latest(db=db, explicit=True)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error")
                            or "Firebase restore failed; local data untouched")
    # Re-apply connection preservation on the restored rows.
    try:
        preservation.restore_connections(db)
        db.commit()
    except Exception:
        db.rollback()
    return result


# ---------- dashboard ----------
@app.get("/api/dashboard", dependencies=[Depends(security.require_admin)])
def dashboard(date: str = "", db: Session = Depends(get_db)):
    try:
        stats = services.dashboard_stats(db, date)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    conn = services.get_connection(db)
    stats.update({
        "primary_gateway": services.primary_gateway(db),
        "famgateway_configured": services.gateway_configured(db, "famgateway"),
        "kalam_pay_configured": services.gateway_configured(db, "kalam_pay"),
        "builtin_fampay_configured": services.gateway_configured(db, "builtin_fampay"),
        "connection_preservation": preservation.preservation_status(db),
        "bot": connection_out(conn),
        "recent_payments": [payment_out(p) for p in db.query(models.Payment).order_by(models.Payment.id.desc()).limit(10)],
        "recent_orders": [order_out(db, o) for o in db.query(models.Order).order_by(models.Order.id.desc()).limit(10)],
        "recent_deposits": [deposit_out(d) for d in db.query(models.Deposit).order_by(models.Deposit.id.desc()).limit(10)],
        "recent_activity": [
            {"id": a.id, "event": a.event, "detail": a.detail,
             "created_at": a.created_at.isoformat() if a.created_at else None}
            for a in db.query(models.ActivityLog).order_by(models.ActivityLog.id.desc()).limit(20)
        ],
    })
    return stats


# ---------- bot connection ----------
@app.get("/api/bot/connection", dependencies=[Depends(security.require_admin)])
def get_connection(db: Session = Depends(get_db)):
    return connection_out(services.get_connection(db))


@app.post("/api/bot/connect", dependencies=[Depends(security.require_admin)])
def connect_bot(body: BotConnectIn, db: Session = Depends(get_db)):
    conn = services.get_connection(db)
    token = body.bot_token.strip() or crypto.decrypt_or_empty(conn.bot_token_enc)
    if not token:
        raise HTTPException(400, "Enter the Telegram bot token from @BotFather")
    try:
        me = telegram_api.get_me(token)
        # This system receives updates by long polling in the worker. Remove
        # any webhook left by another panel, otherwise Telegram returns 409
        # Conflict and the bot appears not to respond.
        telegram_api.delete_webhook(token)
    except telegram_api.TelegramError as e:
        conn.status = "error"
        conn.last_error = str(e)
        db.commit()
        raise HTTPException(400, f"Telegram rejected this token: {e}")
    conn.bot_token_enc = crypto.encrypt(token)
    if body.api_key.strip():
        conn.api_key_enc = crypto.encrypt(body.api_key.strip())
    if body.admin_chat_ids.strip():
        conn.admin_chat_ids = body.admin_chat_ids.strip()
    if me.get("id") != conn.bot_id:
        # A different bot has its own update_id sequence; an old offset can
        # make Telegram return no new messages for a long time.
        conn.update_offset = 0
    # Force the web fallback/worker to claim and poll immediately.
    conn.runner_id = ""
    conn.last_heartbeat = None
    conn.bot_username = me.get("username", "")
    conn.bot_id = me.get("id")
    conn.connected = True
    conn.status = "connecting"
    conn.last_error = ""
    preservation.snapshot_bot(db, conn, desired_state="connected")
    services.log(db, "bot_connected", f"@{conn.bot_username}")
    db.commit()
    return connection_out(conn)


@app.post("/api/bot/disconnect", dependencies=[Depends(security.require_admin)])
def disconnect_bot(db: Session = Depends(get_db)):
    conn = services.get_connection(db)
    conn.connected = False
    conn.runner_id = ""
    conn.status = "disconnected"
    # Explicit disconnect: tombstone so preservation/env never resurrects it.
    preservation.tombstone_bot(db, conn)
    services.log(db, "bot_disconnected", f"@{conn.bot_username}")
    db.commit()
    return connection_out(conn)


@app.post("/api/bot/reconnect", dependencies=[Depends(security.require_admin)])
def reconnect_bot(db: Session = Depends(get_db)):
    conn = services.get_connection(db)
    token = crypto.decrypt_or_empty(conn.bot_token_enc)
    if not token:
        raise HTTPException(400, "No bot token saved yet. Connect the bot first.")
    try:
        me = telegram_api.get_me(token)
        telegram_api.delete_webhook(token)
    except telegram_api.TelegramError as e:
        conn.status = "error"
        conn.last_error = str(e)
        db.commit()
        raise HTTPException(400, str(e))
    if me.get("id") != conn.bot_id:
        conn.update_offset = 0
    conn.runner_id = ""
    conn.last_heartbeat = None
    conn.bot_username = me.get("username", "")
    conn.bot_id = me.get("id")
    conn.connected = True
    conn.status = "connecting"
    conn.last_error = ""
    preservation.snapshot_bot(db, conn, desired_state="connected")
    services.log(db, "bot_reconnected", f"@{conn.bot_username}")
    db.commit()
    return connection_out(conn)


# ---------- products ----------
@app.get("/api/products", dependencies=[Depends(security.require_admin)])
def list_products(db: Session = Depends(get_db)):
    return [product_out(db, p) for p in db.query(models.Product).order_by(
        models.Product.display_position, models.Product.id.desc())]


@app.post("/api/products/import", dependencies=[Depends(security.require_admin)])
def import_products(body: ProductImportIn, db: Session = Depends(get_db)):
    try:
        return services.import_products(db, body.format, body.content,
                                        body.update_existing)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/product-links", dependencies=[Depends(security.require_admin)])
def product_links(db: Session = Depends(get_db)):
    username = services.bot_username(db)
    links = []
    for product in db.query(models.Product).order_by(
            models.Product.display_position, models.Product.id):
        plans = services.active_plans(db, product.id) or [services.default_plan(db, product)]
        links.append({
            "product_id": product.id, "product_name": product.name,
            "link": f"https://t.me/{username}?start=product_{product.id}",
            "plans": [{
                "plan_id": plan.id, "duration_label": plan.duration_label,
                "link": f"https://t.me/{username}?start=product_{product.id}_{plan.id}",
            } for plan in plans],
        })
    flat = []
    for item in links:
        flat.append({"product_id": item["product_id"],
                     "product_name": item["product_name"], "plan_id": None,
                     "plan_label": "", "link": item["link"]})
        for plan in item["plans"]:
            flat.append({"product_id": item["product_id"],
                         "product_name": item["product_name"],
                         "plan_id": plan["plan_id"],
                         "plan_label": plan["duration_label"],
                         "link": plan["link"]})
    return {"bot_username": username, "products": links, "links": flat}


def _validated_product(body: ProductIn):
    """Returns (product_fields, plans_data_or_None). Legacy price/duration
    fields keep working and sync a default plan when plans[] is absent."""
    data = body.model_dump()
    plans_data = data.pop("plans", None)
    if plans_data is not None:
        plans_data = [plan if isinstance(plan, dict) else plan
                      for plan in plans_data]
    data["name"] = data["name"].strip()
    if not data["name"]:
        raise HTTPException(400, "Product name is required")
    source = (data.get("fulfilment_source") or "local").strip().lower()
    if source not in ("local", "supplier"):
        raise HTTPException(400, "Fulfilment source must be local or supplier")
    data["fulfilment_source"] = source
    data["supplier_product_id"] = (data.get("supplier_product_id") or "").strip()
    data["supplier_duration"] = (data.get("supplier_duration") or "").strip()
    try:
        data["device_types"] = json.dumps(
            services.parse_device_types(data.get("device_types")))
        data["channel_link"] = services._validate_url(
            data.get("channel_link") or "", "channel_link")
        if plans_data is not None:
            validated = [services.validate_plan_data(plan, i)
                         for i, plan in enumerate(plans_data)]
            if not validated:
                raise ValueError("plans must be a non-empty list when provided")
            plans_data = validated
            data["price"] = validated[0]["user_price_paise"] / 100
            if validated[0]["remote_duration"]:
                data["supplier_duration"] = validated[0]["remote_duration"]
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if source == "supplier":
        if not data["supplier_product_id"]:
            raise HTTPException(400, "Enter the exact supplier product ID/PID for supplier auto-buy")
        if not data["supplier_duration"]:
            raise HTTPException(400, "Enter the exact supplier duration (for example, 1 Day), or add a plan with remote_duration")
        if data["price"] <= 0:
            raise HTTPException(400, "Selling price must be greater than zero for supplier auto-buy")
    if data["price"] < 0:
        raise HTTPException(400, "Price cannot be negative")
    return data, plans_data


@app.post("/api/products", dependencies=[Depends(security.require_admin)])
def create_product(body: ProductIn, db: Session = Depends(get_db)):
    data, plans_data = _validated_product(body)
    p = models.Product(**data)
    db.add(p)
    db.flush()
    services.sync_product_plans(db, p, plans_data, legacy_price=data["price"],
                                legacy_duration=data["supplier_duration"])
    services.log(db, "product_created", body.name)
    db.commit()
    db.refresh(p)
    return product_out(db, p)


@app.put("/api/products/{product_id}", dependencies=[Depends(security.require_admin)])
def update_product(product_id: int, body: ProductIn, db: Session = Depends(get_db)):
    p = db.get(models.Product, product_id)
    if not p:
        raise HTTPException(404, "Product not found")
    data, plans_data = _validated_product(body)
    for field, value in data.items():
        setattr(p, field, value)
    db.flush()
    services.sync_product_plans(db, p, plans_data, legacy_price=data["price"],
                                legacy_duration=data["supplier_duration"])
    services.log(db, "product_updated", p.name)
    db.commit()
    db.refresh(p)
    return product_out(db, p)


@app.delete("/api/products/{product_id}", dependencies=[Depends(security.require_admin)])
def delete_product(product_id: int, db: Session = Depends(get_db)):
    p = db.get(models.Product, product_id)
    if not p:
        raise HTTPException(404, "Product not found")
    has_orders = db.query(models.Order.id).filter_by(product_id=product_id).first()
    if has_orders:
        # Never break order history: disable product + plans instead.
        p.active = False
        for plan in services.all_plans(db, product_id):
            plan.active = False
        services.log(db, "product_disabled", f"{p.name} disabled (has orders)")
        db.commit()
        return {"ok": True, "deleted": False, "disabled": True,
                "reason": "Product has orders, so it was disabled instead of deleted"}
    db.query(models.LicenseKey).filter_by(product_id=product_id).delete()
    db.query(models.ProductPlan).filter_by(product_id=product_id).delete()
    name = p.name
    db.delete(p)
    services.log(db, "product_deleted", name)
    db.commit()
    return {"ok": True, "deleted": True, "disabled": False}


@app.delete("/api/products/{product_id}/plans/{plan_id}",
            dependencies=[Depends(security.require_admin)])
def disable_plan(product_id: int, plan_id: int, db: Session = Depends(get_db)):
    plan = db.get(models.ProductPlan, plan_id)
    product = db.get(models.Product, product_id)
    if not product or not plan or plan.product_id != product_id:
        raise HTTPException(404, "Plan not found")
    plan.active = False  # soft-disable; orders/keys keep their history
    services.log(db, "plan_disabled", f"{product.name} {plan.duration_label}")
    db.commit()
    return {"ok": True, "disabled": True, "plan": plan_out(db, product, plan)}


# ---------- supplier auto-buy settings ----------
@app.get("/api/supplier-settings", dependencies=[Depends(security.require_admin)])
def get_supplier_settings(db: Session = Depends(get_db)):
    return supplier_settings_out(db, services.get_supplier_settings(db))


@app.put("/api/supplier-settings", dependencies=[Depends(security.require_admin)])
def update_supplier_settings(body: SupplierSettingsIn, db: Session = Depends(get_db)):
    settings = services.get_supplier_settings(db)
    api_key = body.api_key.strip()
    master_key = body.master_key.strip()
    existing_api, existing_master = services.supplier_credentials(settings)
    endpoint = (body.endpoint or "").strip() or settings.endpoint or supplier.ENDPOINT
    try:
        endpoint = supplier.validate_endpoint(endpoint)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if body.enabled and not (api_key or existing_api):
        raise HTTPException(400, "Enter the supplier API key in this dashboard before enabling auto-buy")
    # Master key is optional.
    settings.enabled = bool(body.enabled)
    settings.endpoint = endpoint
    if api_key:
        settings.api_key_enc = crypto.encrypt(api_key)
    if body.clear_master_key:
        settings.master_key_enc = ""
    elif master_key:
        settings.master_key_enc = crypto.encrypt(master_key)
    services.log(db, "supplier_settings_updated",
                 f"Supplier auto-buy {'enabled' if settings.enabled else 'disabled'} "
                 f"endpoint host {endpoint.split('/')[2]}")
    db.commit()
    db.refresh(settings)
    return supplier_settings_out(db, settings)


@app.post("/api/supplier-settings/test", dependencies=[Depends(security.require_admin)])
def test_supplier_settings(db: Session = Depends(get_db)):
    return services.test_supplier_settings(db)


# ---------- license keys ----------
@app.get("/api/keys", dependencies=[Depends(security.require_admin)])
def list_keys(status: str = "", product_id: int = 0, db: Session = Depends(get_db)):
    q = db.query(models.LicenseKey)
    if status:
        q = q.filter_by(status=status)
    if product_id:
        q = q.filter_by(product_id=product_id)
    return [key_out(db, k) for k in q.order_by(models.LicenseKey.id.desc()).limit(500)]


def _insert_key(db, product_id, key_value, price, is_reseller, reseller_name, expires_at,
                plan_id=None):
    if db.query(models.LicenseKey).filter_by(key_value=key_value).first():
        return False
    if plan_id is not None:
        plan = db.get(models.ProductPlan, plan_id)
        if plan is None or plan.product_id != product_id:
            raise HTTPException(400, "Plan does not belong to this product")
    db.add(models.LicenseKey(
        product_id=product_id, plan_id=plan_id, key_value=key_value, price=price,
        is_reseller=is_reseller, reseller_name=reseller_name,
        expires_at=services.parse_expiry(expires_at),
    ))
    db.flush()  # make pending inserts visible so duplicates in one batch are caught
    return True


@app.post("/api/keys", dependencies=[Depends(security.require_admin)])
def add_key(body: KeyIn, db: Session = Depends(get_db)):
    if not db.get(models.Product, body.product_id):
        raise HTTPException(404, "Product not found")
    if not _insert_key(db, body.product_id, body.key_value.strip(), body.price,
                       body.is_reseller, body.reseller_name, body.expires_at,
                       plan_id=body.plan_id):
        raise HTTPException(409, "That key already exists")
    services.log(db, "key_added", f"Product {body.product_id}")
    db.commit()
    return {"ok": True}


@app.post("/api/keys/bulk", dependencies=[Depends(security.require_admin)])
def bulk_keys(body: KeyBulkIn, db: Session = Depends(get_db)):
    if not db.get(models.Product, body.product_id):
        raise HTTPException(404, "Product not found")
    added = skipped = 0
    for line in body.keys_text.splitlines():
        value = line.split(",")[0].strip().strip('"')
        if not value or value.lower() in ("key", "key_value", "license_key"):
            continue
        if _insert_key(db, body.product_id, value, body.price, body.is_reseller,
                       body.reseller_name, body.expires_at, plan_id=body.plan_id):
            added += 1
        else:
            skipped += 1
    services.log(db, "keys_bulk_added", f"{added} keys, {skipped} duplicates skipped")
    db.commit()
    return {"added": added, "skipped_duplicates": skipped}


@app.post("/api/keys/generate", dependencies=[Depends(security.require_admin)])
def generate_keys(body: KeyGenerateIn, db: Session = Depends(get_db)):
    if not db.get(models.Product, body.product_id):
        raise HTTPException(404, "Product not found")
    if body.count < 1 or body.count > 1000:
        raise HTTPException(400, "Count must be between 1 and 1000")
    added = 0
    while added < body.count:
        if _insert_key(db, body.product_id, services.generate_key_value(body.prefix.strip()),
                       body.price, body.is_reseller, body.reseller_name, body.expires_at,
                       plan_id=body.plan_id):
            added += 1
    services.log(db, "keys_generated", f"{added} keys for product {body.product_id}")
    db.commit()
    return {"generated": added}


@app.put("/api/keys/{key_id}", dependencies=[Depends(security.require_admin)])
def edit_key(key_id: int, body: KeyEditIn, db: Session = Depends(get_db)):
    k = db.get(models.LicenseKey, key_id)
    if not k:
        raise HTTPException(404, "Key not found")
    data = body.model_dump(exclude_unset=True)
    if "expires_at" in data:
        data["expires_at"] = services.parse_expiry(data["expires_at"])
    if data.get("status") and data["status"] not in ("available", "reserved", "sold", "disabled"):
        raise HTTPException(400, "Invalid status")
    if data.get("plan_id") is not None:
        plan = db.get(models.ProductPlan, data["plan_id"])
        if plan is None or plan.product_id != k.product_id:
            raise HTTPException(400, "Plan does not belong to this product")
    for field, value in data.items():
        setattr(k, field, value)
    db.commit()
    return key_out(db, k)


@app.delete("/api/keys/{key_id}", dependencies=[Depends(security.require_admin)])
def delete_key(key_id: int, db: Session = Depends(get_db)):
    k = db.get(models.LicenseKey, key_id)
    if not k:
        raise HTTPException(404, "Key not found")
    db.delete(k)
    db.commit()
    return {"ok": True}


# ---------- orders ----------
@app.get("/api/orders", dependencies=[Depends(security.require_admin)])
def list_orders(status: str = "", db: Session = Depends(get_db)):
    q = db.query(models.Order)
    if status:
        q = q.filter_by(status=status)
    return [order_out(db, o) for o in q.order_by(models.Order.id.desc()).limit(200)]


@app.post("/api/orders/{order_id}/check-famgateway-payment",
          dependencies=[Depends(security.require_admin)])
def check_famgateway_payment(order_id: int, db: Session = Depends(get_db)):
    order = db.get(models.Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found")
    try:
        outcome = services.check_gateway_payment(db, order)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (famgateway.FamGatewayError, kalam_pay.KalamPayError, services.BuiltinGatewayError) as exc:
        services.log(db, "gateway_status_check_failed", f"Order #{order_id}: {exc}")
        db.commit()
        raise HTTPException(502, str(exc)) from exc
    payment = outcome.get("payment")
    return {
        "ok": True,
        "delivered": bool(outcome.get("delivered")),
        "duplicate": bool(outcome.get("duplicate")),
        "review": bool(outcome.get("review")),
        "provider_status": outcome.get("provider_status") or order.provider_status,
        "reason": outcome.get("reason", ""),
        "order": order_out(db, order),
        "payment": payment_out(payment) if payment else None,
    }


@app.post("/api/orders/{order_id}/retry-supplier",
          dependencies=[Depends(security.require_admin)])
def retry_supplier(order_id: int, body: SupplierRetryIn,
                   db: Session = Depends(get_db)):
    order = db.get(models.Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found")
    if (order.fulfilment_source or "local") != "supplier":
        raise HTTPException(400, "This is not a supplier auto-buy order")
    if order.fulfilment_status not in ("failed", "unknown", "needs_review"):
        raise HTTPException(409, "Supplier retry is only available for a failed/unknown/review order")
    if not body.confirmed_checked_supplier_panel:
        raise HTTPException(
            400,
            "First check the supplier panel to confirm no key was already bought, "
            "then confirm the retry")
    outcome = services.retry_supplier_fulfilment(db, order_id)
    db.refresh(order)
    return {"ok": True, "delivered": bool(outcome.get("delivered")),
            "review": bool(outcome.get("review")),
            "reason": outcome.get("reason", ""), "order": order_out(db, order)}


@app.post("/api/orders/{order_id}/manual-key",
          dependencies=[Depends(security.require_admin)])
def manual_key(order_id: int, body: ManualKeyIn, db: Session = Depends(get_db)):
    order = db.get(models.Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found")
    try:
        outcome = services.manual_deliver_key(db, order_id, body.key_value)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.refresh(order)
    return {"ok": True, "delivered": bool(outcome.get("delivered")),
            "duplicate": bool(outcome.get("duplicate")),
            "review": bool(outcome.get("review")),
            "reason": outcome.get("reason", ""), "order": order_out(db, order)}


# ---------- payment methods & payments ----------
def _validated_method_fields(body: PaymentMethodIn, existing=None):
    """Validate/normalize gateway fields without exposing secrets.

    Blank URL/secret edit fields preserve saved values, so an update can
    never blank a working FamGateway or Kalam Pay connection.
    """
    method_type = (body.method_type or "famgateway").strip().lower()
    if method_type not in services.GATEWAY_TYPES:
        raise HTTPException(400, "Only FamPay QR / Kalam Pay QR / Own FamPay QR automatic payment is available")
    if existing is not None and existing.method_type != method_type:
        raise HTTPException(400, "Payment gateway type cannot be changed; create the other gateway separately")
    name = body.name.strip()
    public_base_url = (body.public_base_url or "").strip()
    if not public_base_url and existing is not None:
        public_base_url = (existing.public_base_url or "").strip()
    gateway_base_url = (body.gateway_base_url or "").strip()
    if not gateway_base_url and existing is not None:
        gateway_base_url = (getattr(existing, "gateway_base_url", "") or "").strip()
    builtin = None
    try:
        if method_type == "builtin_fampay":
            builtin = services.validate_builtin_settings(
                body.model_dump(), existing=existing)
            public_base_url = (services.validate_public_base_url(public_base_url)
                               if public_base_url else "")
            gateway_base_url = ""
        else:
            public_base_url = services.validate_public_base_url(public_base_url)
            if method_type == "kalam_pay":
                gateway_base_url = services.validate_public_base_url(gateway_base_url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    has_key = bool(body.api_key.strip()) or bool(existing and existing.api_key_enc)
    if method_type == "famgateway":
        name = name or "FamGateway"
        gateway_name = "FamGateway"
        gateway_base_url = ""
        if body.active and not has_key:
            raise HTTPException(400, "Enter the FamGateway API key in this dashboard before activating FamGateway")
    elif method_type == "builtin_fampay":
        name = name or "Built-in FamPay Gateway"
        gateway_name = "Built-in FamPay Gateway"
    else:
        name = name or "Kalam Pay Gateway"
        gateway_name = "Kalam Pay Gateway"
        if body.active and not has_key:
            raise HTTPException(400, "Enter the Kalam Pay API key in this dashboard before activating Kalam Pay")
    if not name:
        raise HTTPException(400, "Payment method name is required")
    return name, method_type, gateway_name, public_base_url, gateway_base_url, builtin


@app.get("/api/payment-methods", dependencies=[Depends(security.require_admin)])
def list_methods(db: Session = Depends(get_db)):
    services.get_famgateway_method(db)  # preservation restore before listing
    services.get_kalam_pay_method(db)
    services.get_builtin_method(db)
    return [method_out(m, db) for m in db.query(models.PaymentMethod)
            .filter(models.PaymentMethod.method_type.in_(services.GATEWAY_TYPES))
            .order_by(models.PaymentMethod.id.desc())]


@app.post("/api/payment-methods", dependencies=[Depends(security.require_admin)])
def create_method(body: PaymentMethodIn, db: Session = Depends(get_db)):
    name, method_type, gateway_name, public_base_url, gateway_base_url, builtin = _validated_method_fields(body)
    m = models.PaymentMethod(
        name=name, method_type=method_type,
        upi_id=(builtin or {}).get("upi_id", ""),
        gateway_name=gateway_name, instructions="",
        public_base_url=public_base_url, gateway_base_url=gateway_base_url,
        active=body.active,
        api_key_enc=crypto.encrypt(body.api_key) if body.api_key else "",
        webhook_secret_enc=crypto.encrypt(body.webhook_secret) if body.webhook_secret else "",
    )
    if builtin:
        for field, value in builtin.items():
            if not field.startswith("_"):
                setattr(m, field, value)
        if builtin.get("_password"):
            m.gmail_app_password_enc = crypto.encrypt(builtin["_password"])
    db.add(m)
    db.flush()
    if m.active:
        if method_type == "builtin_fampay":
            preservation.snapshot_builtin_fampay(db, m, desired_state="active")
        elif method_type == "kalam_pay":
            preservation.snapshot_kalam_pay(db, m, desired_state="active")
        else:
            preservation.snapshot_famgateway(db, m, desired_state="active")
    services.log(db, "payment_method_created", name)
    db.commit()
    db.refresh(m)
    return method_out(m, db)


@app.put("/api/payment-methods/{method_id}", dependencies=[Depends(security.require_admin)])
def update_method(method_id: int, body: PaymentMethodIn, db: Session = Depends(get_db)):
    m = db.get(models.PaymentMethod, method_id)
    if not m:
        raise HTTPException(404, "Payment method not found")
    was_active = bool(m.active)
    name, method_type, gateway_name, public_base_url, gateway_base_url, builtin = _validated_method_fields(body, existing=m)
    m.name, m.method_type = name, method_type
    m.upi_id = (builtin or {}).get("upi_id", "") if builtin else ""
    m.gateway_name, m.instructions, m.active = gateway_name, "", body.active
    m.public_base_url = public_base_url
    m.gateway_base_url = gateway_base_url
    if builtin:
        for field, value in builtin.items():
            if not field.startswith("_"):
                setattr(m, field, value)
        if builtin.get("_password"):
            m.gmail_app_password_enc = crypto.encrypt(builtin["_password"])
            m.imap_status = "not_tested"
            m.imap_last_error = ""
    if body.api_key:
        m.api_key_enc = crypto.encrypt(body.api_key)
    if body.webhook_secret:
        m.webhook_secret_enc = crypto.encrypt(body.webhook_secret)
    # Blank api_key/webhook_secret/public_base_url above preserve saved
    # values. Snapshot active saves; only an explicit disable of the
    # previously active form tombstones preservation.
    if m.active:
        if method_type == "builtin_fampay":
            preservation.snapshot_builtin_fampay(db, m, desired_state="active")
        elif method_type == "kalam_pay":
            preservation.snapshot_kalam_pay(db, m, desired_state="active")
        else:
            preservation.snapshot_famgateway(db, m, desired_state="active")
    elif was_active:
        if method_type == "builtin_fampay":
            preservation.snapshot_builtin_fampay(db, m, desired_state="inactive")
        elif method_type == "kalam_pay":
            preservation.snapshot_kalam_pay(db, m, desired_state="inactive")
        else:
            preservation.snapshot_famgateway(db, m, desired_state="inactive")
    db.commit()
    return method_out(m, db)


@app.delete("/api/payment-methods/{method_id}", dependencies=[Depends(security.require_admin)])
def delete_method(method_id: int, db: Session = Depends(get_db)):
    m = db.get(models.PaymentMethod, method_id)
    if not m:
        raise HTTPException(404, "Payment method not found")
    was_active = bool(m.active)
    db.delete(m)
    db.flush()
    other_active = db.query(models.PaymentMethod).filter_by(
        method_type=m.method_type, active=True).first()
    if was_active and other_active is None:
        # Explicit delete: tombstone so preservation/env never resurrects it.
        if m.method_type == "builtin_fampay":
            preservation.tombstone_builtin_fampay(db)
        elif m.method_type == "kalam_pay":
            preservation.tombstone_kalam_pay(db)
        else:
            preservation.tombstone_famgateway(db)
    elif other_active is not None:
        if m.method_type == "builtin_fampay":
            preservation.snapshot_builtin_fampay(db, other_active, desired_state="active")
        elif m.method_type == "kalam_pay":
            preservation.snapshot_kalam_pay(db, other_active, desired_state="active")
        else:
            preservation.snapshot_famgateway(db, other_active, desired_state="active")
    db.commit()
    return {"ok": True}


@app.get("/api/payments", dependencies=[Depends(security.require_admin)])
def list_payments(status: str = "", db: Session = Depends(get_db)):
    q = db.query(models.Payment)
    if status:
        q = q.filter_by(status=status)
    return [payment_out(p) for p in q.order_by(models.Payment.id.desc()).limit(200)]


@app.post("/api/webhooks/famgateway")
async def famgateway_webhook(
    request: Request,
    x_famgateway_signature: str = Header(default=""),
    db: Session = Depends(get_db),
):
    """FamGateway webhook: HMAC-SHA256(raw body, FamGateway API key).

    The signature is verified before the JSON is trusted. Amount, provider
    order, order state, and idempotency are checked in services before any
    key is delivered.
    """
    raw = await request.body()
    method = services.get_famgateway_method(db)
    api_key = services.famgateway_api_key(method) if method else ""
    if not method or not api_key:
        raise HTTPException(503, "FamGateway is not configured")
    expected = hmac.new(api_key.encode(), raw, hashlib.sha256).hexdigest()
    signature = (x_famgateway_signature or "").strip().lower()
    if not signature or not hmac.compare_digest(signature, expected):
        raise HTTPException(401, "Invalid FamGateway webhook signature")
    try:
        payload = json.loads(raw.decode())
    except Exception:
        raise HTTPException(400, "Invalid JSON body")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid JSON body")
    outcome = services.process_famgateway_payment(
        db, method, payload, raw_payload=raw.decode(errors="replace")
    )
    payment = outcome.get("payment")
    deposit = outcome.get("deposit")
    return {
        "ok": True,
        "duplicate": bool(outcome.get("duplicate")),
        "delivered": bool(outcome.get("delivered")),
        "credited": bool(outcome.get("credited")),
        "review": bool(outcome.get("review")),
        "ignored": bool(outcome.get("ignored")),
        "reason": outcome.get("reason", ""),
        "payment": payment_out(payment) if payment else None,
        "deposit": deposit_out(deposit) if deposit else None,
    }


@app.post("/api/payment-methods/{method_id}/test-connection",
          dependencies=[Depends(security.require_admin)])
def test_method_connection(method_id: int, db: Session = Depends(get_db)):
    m = db.get(models.PaymentMethod, method_id)
    if not m:
        raise HTTPException(404, "Payment method not found")
    if m.method_type == "builtin_fampay":
        now = time.time()
        last = _BUILTIN_IMAP_TEST_AT.get(m.id, 0)
        if now - last < 10:
            raise HTTPException(429, "Please wait a few seconds before testing IMAP again")
        _BUILTIN_IMAP_TEST_AT[m.id] = now
        diagnosis = services.diagnose_builtin_imap(db, m)
        db.refresh(m)
        return {"ok": diagnosis["ok"], "message": diagnosis["message"],
                "diagnosis": diagnosis, "method": method_out(m, db)}
    if m.method_type != "kalam_pay":
        return {"ok": services.famgateway_configured(m),
                "message": "FamGateway has no safe non-payment test; configuration saved."}
    if not services.kalam_pay_configured(m):
        raise HTTPException(400, "Kalam Pay is not fully configured")
    try:
        ok = kalam_pay.test_connection(
            services.validate_public_base_url(m.gateway_base_url),
            services.kalam_pay_api_key(m))
    except kalam_pay.KalamPayError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"ok": bool(ok),
            "message": "Kalam Pay gateway reachable and API key accepted." if ok
            else "Kalam Pay gateway did not confirm the connection."}


@app.post("/api/webhooks/kalam-pay")
async def kalam_pay_webhook(
    request: Request,
    x_kalampay_signature: str = Header(default=""),
    db: Session = Depends(get_db),
):
    """Kalam Pay webhook: X-KalamPay-Signature sha256=HMAC(webhook secret)."""
    raw = await request.body()
    method = services.get_kalam_pay_method(db)
    secret = services.kalam_pay_webhook_secret(method) if method else ""
    if not method or not secret:
        raise HTTPException(503, "Kalam Pay webhook secret is not configured")
    expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    signature = (x_kalampay_signature or "").strip().lower()
    if not signature or not hmac.compare_digest(signature, expected):
        raise HTTPException(401, "Invalid Kalam Pay webhook signature")
    try:
        payload = json.loads(raw.decode())
    except Exception:
        raise HTTPException(400, "Invalid JSON body")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid JSON body")
    outcome = services.process_kalam_pay_payment(
        db, method, payload, raw_payload=raw.decode(errors="replace"))
    payment = outcome.get("payment")
    deposit = outcome.get("deposit")
    return {
        "ok": True,
        "duplicate": bool(outcome.get("duplicate")),
        "delivered": bool(outcome.get("delivered")),
        "credited": bool(outcome.get("credited")),
        "review": bool(outcome.get("review")),
        "ignored": bool(outcome.get("ignored")),
        "reason": outcome.get("reason", ""),
        "payment": payment_out(payment) if payment else None,
        "deposit": deposit_out(deposit) if deposit else None,
    }


@app.get("/api/activity", dependencies=[Depends(security.require_admin)])
def activity(db: Session = Depends(get_db)):
    return [
        {"id": a.id, "event": a.event, "detail": a.detail,
         "created_at": a.created_at.isoformat() if a.created_at else None}
        for a in db.query(models.ActivityLog).order_by(models.ActivityLog.id.desc()).limit(100)
    ]




# ---------- Bot Control Center: members / resellers ----------
@app.get("/api/members", dependencies=[Depends(security.require_admin)])
def list_members(search: str = "", filter: str = "",
                 db: Session = Depends(get_db)):
    query = db.query(models.BotUser)
    if search:
        like = f"%{search.strip()}%"
        query = query.filter(
            (models.BotUser.username.ilike(like))
            | (models.BotUser.first_name.ilike(like))
            | (models.BotUser.telegram_id == int(search))
            if search.strip().isdigit() else
            (models.BotUser.username.ilike(like))
            | (models.BotUser.first_name.ilike(like)))
    if filter == "resellers":
        query = query.filter(models.BotUser.is_reseller.is_(True),
                             models.BotUser.reseller_status == "approved")
    elif filter == "pending_resellers":
        query = query.filter_by(reseller_status="pending")
    elif filter == "banned":
        query = query.filter(models.BotUser.banned.is_(True))
    return [member_out(db, u) for u in query.order_by(
        models.BotUser.id.desc()).limit(500)]


@app.get("/api/members/{telegram_id}", dependencies=[Depends(security.require_admin)])
def get_member(telegram_id: int, db: Session = Depends(get_db)):
    user = db.query(models.BotUser).filter_by(telegram_id=telegram_id).first()
    if not user:
        raise HTTPException(404, "Member not found")
    data = member_out(db, user)
    data["ledger"] = [{
        "id": e.id, "delta_paise": e.delta_paise,
        "balance_after_paise": e.balance_after_paise, "type": e.type,
        "reason": e.reason, "ref_type": e.ref_type, "ref_id": e.ref_id,
        "created_at": e.created_at.isoformat() if e.created_at else None,
    } for e in db.query(models.WalletLedger).filter_by(
        telegram_user_id=telegram_id).order_by(models.WalletLedger.id.desc()).limit(100)]
    data["recent_orders"] = [order_out(db, o) for o in db.query(models.Order)
                             .filter_by(telegram_user_id=telegram_id)
                             .order_by(models.Order.id.desc()).limit(20)]
    data["recent_deposits"] = [deposit_out(d) for d in db.query(models.Deposit)
                               .filter_by(telegram_user_id=telegram_id)
                               .order_by(models.Deposit.id.desc()).limit(20)]
    return data


@app.post("/api/members/{telegram_id}/wallet-adjust",
          dependencies=[Depends(security.require_admin)])
def wallet_adjust(telegram_id: int, body: WalletAdjustIn,
                  db: Session = Depends(get_db)):
    if not body.reason.strip():
        raise HTTPException(400, "A reason is required for wallet adjustment")
    services._get_or_create_user(db, telegram_id)
    db.commit()
    try:
        ledger, created = services.apply_wallet_delta(
            db, telegram_id, body.amount_paise, type="admin_adjust",
            reason=body.reason.strip(), ref_type="admin", ref_id="dashboard",
            idempotency_key=body.idempotency_key.strip() or "")
    except services.InsufficientBalance as exc:
        raise HTTPException(400, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if created:
        services.log(db, "wallet_adjusted",
                     f"User {telegram_id} {body.amount_paise:+d} paise: {body.reason}")
        db.commit()
        services.notify_user(
            db, telegram_id,
            f"💰 Wallet {'credited' if body.amount_paise > 0 else 'debited'}: "
            f"<b>{services.rupees(abs(body.amount_paise))}</b>\n"
            f"Reason: {body.reason.strip()}\n"
            f"New balance: <b>{services.rupees(ledger.balance_after_paise)}</b>")
    user = db.query(models.BotUser).filter_by(telegram_id=telegram_id).first()
    return {"ok": True, "duplicate": not created,
            "balance_paise": ledger.balance_after_paise,
            "ledger_id": ledger.id, "member": member_out(db, user)}


@app.post("/api/members/{telegram_id}/ban", dependencies=[Depends(security.require_admin)])
def ban_member(telegram_id: int, db: Session = Depends(get_db)):
    try:
        user = services.set_banned(db, telegram_id, True)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, "member": member_out(db, user)}


@app.post("/api/members/{telegram_id}/unban", dependencies=[Depends(security.require_admin)])
def unban_member(telegram_id: int, db: Session = Depends(get_db)):
    try:
        user = services.set_banned(db, telegram_id, False)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, "member": member_out(db, user)}


@app.get("/api/resellers", dependencies=[Depends(security.require_admin)])
def list_resellers(status: str = "", db: Session = Depends(get_db)):
    query = db.query(models.BotUser)
    if status:
        query = query.filter_by(reseller_status=status)
    else:
        query = query.filter(models.BotUser.reseller_status.in_(
            ("pending", "approved", "rejected", "disabled")))
    return [member_out(db, u) for u in query.order_by(
        models.BotUser.reseller_requested_at.desc(), models.BotUser.id.desc()).limit(500)]


def _reseller_action(telegram_id: int, action: str, db):
    try:
        user = services.set_reseller_status(db, telegram_id, action)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, "member": member_out(db, user)}


@app.post("/api/resellers/{telegram_id}/approve", dependencies=[Depends(security.require_admin)])
def approve_reseller(telegram_id: int, db: Session = Depends(get_db)):
    return _reseller_action(telegram_id, "approve", db)


@app.post("/api/resellers/{telegram_id}/reject", dependencies=[Depends(security.require_admin)])
def reject_reseller(telegram_id: int, db: Session = Depends(get_db)):
    return _reseller_action(telegram_id, "reject", db)


@app.post("/api/resellers/{telegram_id}/enable", dependencies=[Depends(security.require_admin)])
def enable_reseller(telegram_id: int, db: Session = Depends(get_db)):
    return _reseller_action(telegram_id, "enable", db)


@app.post("/api/resellers/{telegram_id}/disable", dependencies=[Depends(security.require_admin)])
def disable_reseller(telegram_id: int, db: Session = Depends(get_db)):
    return _reseller_action(telegram_id, "disable", db)


# ---------- deposits ----------
@app.get("/api/deposits", dependencies=[Depends(security.require_admin)])
def list_deposits(status: str = "", method: str = "",
                  db: Session = Depends(get_db)):
    query = db.query(models.Deposit)
    if status:
        query = query.filter_by(status=status)
    if method:
        query = query.filter_by(method=method)
    return [deposit_out(d) for d in query.order_by(
        models.Deposit.id.desc()).limit(300)]


@app.post("/api/deposits", dependencies=[Depends(security.require_admin)])
def create_deposit(body: DepositCreateIn, db: Session = Depends(get_db)):
    try:
        deposit = services.create_deposit(
            db, body.telegram_user_id, body.username, body.amount_paise,
            method=body.method, reference=body.reference)
        if body.start_checkout:
            if body.method == "kalam_pay":
                deposit = services.start_kalam_pay_deposit(
                    db, deposit, customer_name=body.username)
            elif body.method == "famgateway":
                deposit = services.start_famgateway_deposit(
                    db, deposit, customer_name=body.username)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (famgateway.FamGatewayError, kalam_pay.KalamPayError, services.BuiltinGatewayError) as exc:
        raise HTTPException(502, str(exc)) from exc
    return deposit_out(deposit)


@app.post("/api/deposits/{deposit_id}/check-famgateway-payment",
          dependencies=[Depends(security.require_admin)])
def check_deposit_famgateway(deposit_id: int, db: Session = Depends(get_db)):
    deposit = db.get(models.Deposit, deposit_id)
    if not deposit:
        raise HTTPException(404, "Deposit not found")
    try:
        outcome = services.check_gateway_deposit(db, deposit)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (famgateway.FamGatewayError, kalam_pay.KalamPayError, services.BuiltinGatewayError) as exc:
        raise HTTPException(502, str(exc)) from exc
    payment = outcome.get("payment")
    return {"ok": True, "credited": bool(outcome.get("credited")),
            "duplicate": bool(outcome.get("duplicate")),
            "provider_status": outcome.get("provider_status") or deposit.provider_status,
            "reason": outcome.get("reason", ""),
            "deposit": deposit_out(deposit),
            "payment": payment_out(payment) if payment else None}


# ---------- store settings ----------
@app.get("/api/store-settings", dependencies=[Depends(security.require_admin)])
def get_store_settings(db: Session = Depends(get_db)):
    return services.store_settings_dict(db)


@app.put("/api/store-settings", dependencies=[Depends(security.require_admin)])
def update_store_settings(body: StoreSettingsIn, db: Session = Depends(get_db)):
    try:
        settings = services.update_store_settings(
            db, body.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return services.store_settings_dict(db, settings)


@app.post("/api/store-settings/test-alert", dependencies=[Depends(security.require_admin)])
def store_settings_test_alert(db: Session = Depends(get_db)):
    return services.send_test_alert(db)


# ---------- key history ----------
@app.get("/api/key-history", dependencies=[Depends(security.require_admin)])
def key_history(search: str = "", status: str = "", source: str = "",
                db: Session = Depends(get_db)):
    query = db.query(models.Order)
    if status:
        query = query.filter_by(status=status)
    if source:
        query = query.filter(
            (models.Order.fulfilment_source == source)
            | (models.Order.payment_source == source)
            | (models.Order.payment_provider == source))
    rows = []
    needle = search.strip().lower()
    for order in query.order_by(models.Order.id.desc()).limit(500):
        product = db.get(models.Product, order.product_id)
        key = db.get(models.LicenseKey, order.license_key_id) \
            if order.license_key_id else None
        haystack = " ".join([
            str(order.id), str(order.telegram_user_id), order.username or "",
            product.name if product else "", order.plan_label or "",
            order.supplier_product_id or "", order.supplier_reference or "",
        ]).lower()
        if needle and needle not in haystack:
            continue
        rows.append({
            "order_id": order.id,
            "telegram_user_id": order.telegram_user_id,
            "username": order.username or "",
            "product_id": order.product_id,
            "product_name": product.name if product else "",
            "plan_id": order.plan_id, "plan_label": order.plan_label or "",
            "source": order.fulfilment_source or "local",
            "payment_source": order.payment_source or order.payment_provider or "",
            "status": order.status,
            "fulfilment_status": order.fulfilment_status or "not_required",
            "amount_paise": int(order.amount_paise or services.to_paise(order.amount)),
            "masked_key_preview": services.mask_key_preview(
                key.key_value if key else ""),
            "supplier_reference": order.supplier_reference or "",
            "buyer_is_reseller": bool(order.buyer_is_reseller),
            "created_at": order.created_at.isoformat() if order.created_at else None,
            "delivered_at": order.delivered_at.isoformat()
            if order.delivered_at else None,
            "can_retry_supplier": (order.fulfilment_source or "local") == "supplier"
            and order.fulfilment_status in ("failed", "unknown", "needs_review"),
            "can_manual_key": order.status in ("pending", "paid_claimed")
            and order.fulfilment_status in (
                "awaiting_payment", "failed", "unknown", "needs_review",
                "not_required"),
        })
        if len(rows) >= 300:
            break
    return rows


# ---------- broadcast ----------
@app.post("/api/broadcasts", dependencies=[Depends(security.require_admin)])
def create_broadcast(body: BroadcastIn, db: Session = Depends(get_db)):
    try:
        broadcast, created = services.create_broadcast(
            db, body.message, body.button_label, body.button_url,
            body.target, body.client_request_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    data = broadcast_out(db, broadcast)
    data["duplicate"] = not created
    return data


@app.get("/api/broadcasts", dependencies=[Depends(security.require_admin)])
def list_broadcasts(db: Session = Depends(get_db)):
    return [broadcast_out(db, b) for b in db.query(models.Broadcast)
            .order_by(models.Broadcast.id.desc()).limit(100)]


@app.get("/api/broadcasts/{broadcast_id}", dependencies=[Depends(security.require_admin)])
def get_broadcast(broadcast_id: int, db: Session = Depends(get_db)):
    broadcast = db.get(models.Broadcast, broadcast_id)
    if not broadcast:
        raise HTTPException(404, "Broadcast not found")
    return broadcast_out(db, broadcast, include_deliveries=True)


@app.post("/api/broadcasts/process-queue", dependencies=[Depends(security.require_admin)])
def process_broadcast_queue(limit: int = 50, db: Session = Depends(get_db)):
    return services.process_broadcast_queue(db, limit=min(max(limit, 1), 500))


class BuiltinQrPreviewIn(BaseModel):
    amount_paise: int = 1000


@app.post("/api/payment-methods/{method_id}/test-qr-preview",
          dependencies=[Depends(security.require_admin)])
def test_builtin_qr_preview(method_id: int, body: BuiltinQrPreviewIn,
                            db: Session = Depends(get_db)):
    m = db.get(models.PaymentMethod, method_id)
    if not m or m.method_type != "builtin_fampay":
        raise HTTPException(404, "Built-in FamPay Gateway not found")
    try:
        return services.builtin_qr_preview(m, body.amount_paise)
    except services.BuiltinGatewayError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/payment-methods/{method_id}/disconnect-imap",
          dependencies=[Depends(security.require_admin)])
def disconnect_builtin_imap(method_id: int, db: Session = Depends(get_db)):
    """Explicit disconnect only: clear App Password + tombstone preservation."""
    m = db.get(models.PaymentMethod, method_id)
    if not m or m.method_type != "builtin_fampay":
        raise HTTPException(404, "Built-in FamPay Gateway not found")
    m.gmail_app_password_enc = ""
    m.active = False
    m.imap_status = "disconnected"
    m.imap_last_error = ""
    preservation.snapshot_builtin_fampay(db, m, desired_state="disconnected")
    services.log(db, "builtin_gateway_imap_disconnected",
                 "Built-in FamPay IMAP disconnected by admin")
    db.commit()
    return {"ok": True, "method": method_out(m, db)}


# ---------- payment links + public payment page ----------
class PaymentLinkIn(BaseModel):
    amount_paise: int = 0
    amount: float = 0
    purpose: str = "Payment"
    customer_name: str = ""
    expiry_minutes: int = 15
    gateway_type: str = "builtin_fampay"
    public_base_url: str = ""
    telegram_user_id: int | None = None
    telegram_id: int | None = None
    order_id: int | None = None
    deposit_id: int | None = None


def _request_base_url(request: Request) -> str:
    # Render terminates TLS and forwards the public host. Only HTTPS origins
    # are accepted later by validate_public_base_url.
    forwarded_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    if forwarded_host and forwarded_proto == "https":
        return f"https://{forwarded_host}"
    return str(request.base_url).rstrip("/")


@app.get("/api/payment-links", dependencies=[Depends(security.require_admin)])
def list_payment_links(limit: int = 50, db: Session = Depends(get_db)):
    rows = (db.query(models.PaymentLink)
            .order_by(models.PaymentLink.id.desc())
            .limit(min(max(limit, 1), 200)).all())
    return [services.payment_link_out(db, row, admin=True) for row in rows]


@app.post("/api/payment-links", dependencies=[Depends(security.require_admin)])
def create_payment_link(body: PaymentLinkIn, request: Request,
                        db: Session = Depends(get_db)):
    amount_paise = int(body.amount_paise or 0)
    if amount_paise <= 0 and body.amount:
        amount_paise = services.to_paise(body.amount)
    try:
        link = services.create_payment_link(
            db, amount_paise, purpose=body.purpose,
            customer_name=body.customer_name,
            expiry_minutes=body.expiry_minutes,
            gateway_type=body.gateway_type,
            public_base_url=body.public_base_url,
            request_base=_request_base_url(request),
            telegram_user_id=body.telegram_user_id,
            telegram_id=body.telegram_id,
            order_id=body.order_id, deposit_id=body.deposit_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (famgateway.FamGatewayError, kalam_pay.KalamPayError,
            services.BuiltinGatewayError) as exc:
        raise HTTPException(502, str(exc)) from exc
    return services.payment_link_out(db, link, admin=True)


@app.post("/api/payment-links/{link_id}/cancel",
          dependencies=[Depends(security.require_admin)])
def cancel_payment_link(link_id: int, db: Session = Depends(get_db)):
    link = db.get(models.PaymentLink, link_id)
    if not link:
        raise HTTPException(404, "Payment link not found")
    try:
        services.cancel_payment_link(db, link)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return services.payment_link_out(db, link, admin=True)


@app.post("/api/payment-links/{link_id}/check",
          dependencies=[Depends(security.require_admin)])
def check_payment_link(link_id: int, db: Session = Depends(get_db)):
    link = db.get(models.PaymentLink, link_id)
    if not link:
        raise HTTPException(404, "Payment link not found")
    outcome = services.check_payment_link(db, link, force=True)
    link = outcome.get("payment_link") or link
    return {"ok": bool(outcome.get("ok")), "status": outcome.get("status"),
            "check_error": outcome.get("check_error", ""),
            "payment_link": services.payment_link_out(db, link, admin=True)}


@app.post("/api/payment-methods/{method_id}/check-imap-now",
          dependencies=[Depends(security.require_admin)])
def check_builtin_imap_now(method_id: int, db: Session = Depends(get_db)):
    m = db.get(models.PaymentMethod, method_id)
    if not m or m.method_type != "builtin_fampay":
        raise HTTPException(404, "Built-in FamPay Gateway not found")
    now = time.time()
    last = _BUILTIN_IMAP_CHECK_AT.get(m.id, 0)
    if now - last < 5:
        raise HTTPException(429, "Please wait a few seconds before checking IMAP again")
    _BUILTIN_IMAP_CHECK_AT[m.id] = now
    result = services.check_builtin_imap_now(db, m)
    db.refresh(m)
    return {**result, "method": method_out(m, db)}


def _public_pay_rate_limit(request: Request, token: str):
    client = request.client.host if request.client else "unknown"
    key = hashlib.sha256(f"{client}|{token}".encode()).hexdigest()
    now = time.time()
    hits = [t for t in _PUBLIC_PAY_HITS.get(key, []) if now - t < 60]
    if len(hits) >= 60:
        raise HTTPException(429, "Too many status checks; please wait a moment")
    hits.append(now)
    _PUBLIC_PAY_HITS[key] = hits
    if len(_PUBLIC_PAY_HITS) > 5000:
        _PUBLIC_PAY_HITS.clear()


@app.get("/api/pay/{token}")
def public_payment_status(token: str, request: Request,
                          db: Session = Depends(get_db)):
    _public_pay_rate_limit(request, token)
    link = db.query(models.PaymentLink).filter_by(token=token).first()
    if not link:
        raise HTTPException(404, "Payment link not found")
    services.check_payment_link(db, link, force=False)
    db.refresh(link)
    return services.payment_link_out(db, link, admin=False)


@app.post("/api/pay/{token}/confirm")
def public_payment_confirm(token: str, request: Request,
                           db: Session = Depends(get_db)):
    """Confirm Payment button: trigger backend verification ONLY.

    This never marks a payment paid by itself. Status changes to PAID
    only when Built-in IMAP, FamGateway verify, or Kalam Pay status
    proves the exact payment through the real gateway/backend.
    """
    client = request.client.host if request.client else "unknown"
    key = hashlib.sha256(f"confirm|{client}|{token}".encode()).hexdigest()
    now = time.time()
    hits = [t for t in _PUBLIC_PAY_CONFIRM_HITS.get(key, []) if now - t < 60]
    if len(hits) >= 10:
        raise HTTPException(429, "Too many confirmation checks; please wait a moment")
    hits.append(now)
    _PUBLIC_PAY_CONFIRM_HITS[key] = hits
    if len(_PUBLIC_PAY_CONFIRM_HITS) > 5000:
        _PUBLIC_PAY_CONFIRM_HITS.clear()
    link = db.query(models.PaymentLink).filter_by(token=token).first()
    if not link:
        raise HTTPException(404, "Payment link not found")
    outcome = services.check_payment_link(db, link, force=True)
    link = outcome.get("payment_link") or link
    db.refresh(link)
    data = services.payment_link_out(db, link, admin=False)
    data["verified"] = data["status"] == "success"
    data["message"] = (
        "Payment verified. Thank you!" if data["verified"]
        else "Payment not verified yet. If you just paid, wait a few "
             "seconds and tap Confirm Payment again.")
    return data


@app.get("/pay/{token}", response_class=HTMLResponse)
def public_payment_page(token: str, db: Session = Depends(get_db)):
    link = db.query(models.PaymentLink).filter_by(token=token).first()
    if not link:
        raise HTTPException(404, "Payment link not found")
    token_json = json.dumps(token)
    page = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>Get.Wind — Secure Payment</title>
<style>
:root{color-scheme:dark;--ink:#f4f8ff;--muted:#a9bdd6;--line:rgba(148,197,255,.22);--cyan:#38e1ff;--teal:#2ee6c8;--gold:#ffc94d;--green:#34e39a;--red:#ff7a90}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;min-height:100dvh;font-family:Inter,ui-sans-system,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--ink);background:radial-gradient(900px 560px at 12% -10%,rgba(56,225,255,.28),transparent 60%),radial-gradient(820px 560px at 105% 0%,rgba(255,201,77,.20),transparent 58%),radial-gradient(760px 640px at 50% 115%,rgba(46,230,200,.16),transparent 62%),linear-gradient(165deg,#071426,#02060f 72%);display:flex;flex-direction:column;align-items:center;padding:28px 16px 36px;-webkit-font-smoothing:antialiased}
.brand{display:flex;align-items:center;gap:12px;margin:6px 0 22px;animation:rise .55s cubic-bezier(.22,1,.36,1) both}
.logo{width:46px;height:46px;border-radius:14px;display:grid;place-items:center;background:linear-gradient(140deg,#38e1ff,#2ee6c8 55%,#ffc94d);box-shadow:0 14px 34px rgba(56,225,255,.35),inset 0 1px 0 rgba(255,255,255,.65)}
.logo svg{width:27px;height:27px}
.brand-name{font-size:30px;font-weight:900;letter-spacing:-.03em;line-height:1}
.brand-name span{background:linear-gradient(90deg,var(--cyan),var(--teal),var(--gold));-webkit-background-clip:text;background-clip:text;color:transparent}
.brand-sub{font-size:11px;letter-spacing:.24em;font-weight:800;color:var(--muted);margin-top:4px}
.card{width:min(480px,100%);border:1px solid var(--line);border-radius:24px;padding:28px 26px 24px;background:linear-gradient(155deg,rgba(255,255,255,.13),rgba(255,255,255,.035) 55%);box-shadow:0 34px 90px rgba(0,0,0,.55),inset 0 1px 0 rgba(255,255,255,.28);backdrop-filter:blur(20px) saturate(150%);animation:rise .65s .06s cubic-bezier(.22,1,.36,1) both}
@keyframes rise{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:none}}
.purpose{font-size:25px;font-weight:900;letter-spacing:-.02em;text-align:center;margin:0}
.customer{text-align:center;color:var(--muted);margin-top:5px;font-size:14px;min-height:18px}
.ref{text-align:center;color:#7f96b5;font-size:12px;letter-spacing:.08em;margin-top:3px}
.qr-wrap{position:relative;width:min(292px,84vw);margin:22px auto 4px;padding:14px;border-radius:26px;background:linear-gradient(160deg,#ffffff,#eef6ff);box-shadow:0 22px 50px rgba(0,0,0,.45),0 0 0 1px rgba(255,255,255,.5),0 0 44px rgba(56,225,255,.22)}
.qr-wrap::before,.qr-wrap::after{content:"";position:absolute;width:34px;height:34px;border:3px solid var(--cyan);filter:drop-shadow(0 0 8px rgba(56,225,255,.8))}
.qr-wrap::before{top:-7px;left:-7px;border-right:0;border-bottom:0;border-radius:16px 0 0 0}
.qr-wrap::after{bottom:-7px;right:-7px;border-left:0;border-top:0;border-radius:0 0 16px 0}
.qr{display:block;width:100%;aspect-ratio:1;object-fit:contain}
.scan-note{text-align:center;color:var(--muted);font-size:13px;margin:12px 0 0}
.amount{text-align:center;font-size:44px;font-variant-numeric:tabular-nums;font-weight:950;letter-spacing:-.03em;margin:10px 0 0;text-shadow:0 0 30px rgba(56,225,255,.35)}
.exact{text-align:center;color:var(--gold);font-weight:800;font-size:13.5px;margin-top:2px}
.meta{display:flex;gap:10px;margin:20px 0 4px}
.meta-box{flex:1;border:1px solid var(--line);border-radius:16px;padding:11px 8px;text-align:center;background:rgba(4,18,36,.55)}
.meta-label{font-size:10.5px;letter-spacing:.16em;font-weight:800;color:#7f96b5}
.meta-value{font-size:17px;font-weight:900;margin-top:3px;font-variant-numeric:tabular-nums}
.status{display:inline-flex;align-items:center;gap:8px;padding:7px 14px;border-radius:999px;font-weight:900;font-size:13px;letter-spacing:.06em;border:1px solid var(--line);background:rgba(4,18,36,.65)}
.dot{width:9px;height:9px;border-radius:50%;background:var(--gold);box-shadow:0 0 12px var(--gold);animation:pulse 1.6s ease-in-out infinite}
.status.paid{color:var(--green);border-color:rgba(52,227,154,.5)}.status.paid .dot{background:var(--green);box-shadow:0 0 12px var(--green);animation:none}
.status.expired,.status.cancelled,.status.failed{color:var(--red);border-color:rgba(255,122,144,.45)}.status.expired .dot,.status.cancelled .dot,.status.failed .dot{background:var(--red);box-shadow:0 0 12px var(--red);animation:none}
@keyframes pulse{50%{opacity:.35;transform:scale(.8)}}
.btn{display:flex;align-items:center;justify-content:center;gap:9px;width:100%;padding:16px;border-radius:17px;font-size:16.5px;font-weight:900;text-decoration:none;border:0;cursor:pointer;transition:transform .18s,box-shadow .18s,opacity .18s;font-family:inherit}
.btn:active{transform:scale(.985)}.btn:focus-visible{outline:3px solid rgba(56,225,255,.75);outline-offset:2px}
.btn-pay{margin-top:16px;background:linear-gradient(92deg,#ffb02e,#ffd94d);color:#1a1200;box-shadow:0 16px 36px rgba(255,176,46,.32),inset 0 1px 0 rgba(255,255,255,.7)}
.btn-confirm{margin-top:11px;background:linear-gradient(92deg,#0ea5c6,#2ee6c8);color:#01222b;box-shadow:0 16px 36px rgba(46,230,200,.28),inset 0 1px 0 rgba(255,255,255,.65)}
.btn[disabled]{opacity:.55;cursor:wait}
.secure{display:flex;gap:8px;justify-content:center;align-items:center;color:#7f96b5;font-size:12.5px;margin-top:16px;text-align:center;line-height:1.45}
.note{text-align:center;color:var(--muted);font-size:13.5px;line-height:1.55;margin-top:12px;min-height:20px}
.done{text-align:center;padding:10px 0 2px}
.done-icon{width:92px;height:92px;margin:14px auto 16px;border-radius:50%;display:grid;place-items:center;font-size:46px;font-weight:950;background:radial-gradient(circle at 35% 30%,rgba(52,227,154,.4),rgba(52,227,154,.12));border:2px solid rgba(52,227,154,.65);color:var(--green);box-shadow:0 0 54px rgba(52,227,154,.35);animation:pop .5s cubic-bezier(.22,1.4,.36,1) both}
.done-icon.bad{background:radial-gradient(circle at 35% 30%,rgba(255,122,144,.35),rgba(255,122,144,.1));border-color:rgba(255,122,144,.6);color:var(--red);box-shadow:0 0 54px rgba(255,122,144,.3)}
@keyframes pop{from{opacity:0;transform:scale(.6)}to{opacity:1;transform:scale(1)}}
.done-title{font-size:29px;font-weight:950;letter-spacing:-.02em;margin:0}
.done-amount{font-size:38px;font-weight:950;margin-top:10px}
.receipt{margin:18px 0 4px;border:1px solid var(--line);border-radius:16px;padding:13px 16px;background:rgba(4,18,36,.55);text-align:left;font-size:13.5px}
.receipt div{display:flex;justify-content:space-between;gap:14px;padding:4px 0}
.receipt span{color:#7f96b5}.receipt b{text-align:right;word-break:break-word}
.hidden{display:none!important}
.steps{display:flex;align-items:center;justify-content:center;gap:8px;margin-top:16px;color:#7f96b5;font-size:11.5px;font-weight:750;letter-spacing:.02em}.steps i{width:22px;height:1px;background:rgba(148,197,255,.35)}.steps .on{color:#a5f3fc}footer{color:#5f7694;font-size:12px;margin-top:20px;text-align:center}
@media(max-width:640px){body{padding:20px 12px 28px}.card{backdrop-filter:none;padding:23px 19px 20px;border-radius:25px}.amount{font-size:40px}.brand-name{font-size:27px}}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style></head><body>
<header class="brand">
 <span class="logo" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="#04222b" stroke-width="2.4" stroke-linecap="round"><path d="M3 8h9a3 3 0 1 0-3-3M2 12h14a3 3 0 1 1-3 3M4 16h6a2.5 2.5 0 1 1-2.5 2.5"/></svg></span>
 <span><span class="brand-name">Get<span>.Wind</span></span><span class="brand-sub" style="display:block">SECURE PAYMENTS</span></span>
</header>
<main class="card" aria-live="polite">
 <h1 id="purpose" class="purpose">Payment</h1>
 <div id="customer" class="customer"></div>
 <div id="reference" class="ref"></div>
 <section id="pendingBox">
  <div class="qr-wrap"><img id="qr" class="qr hidden" alt="Payment QR code — scan with any UPI app"></div>
  <p class="scan-note">Scan with any UPI app, then confirm below</p><div class="steps" aria-hidden="true"><span class="on">1 · Scan</span><i></i><span>2 · Pay exact amount</span><i></i><span>3 · Confirm</span></div>
  <div class="amount" id="amount">₹0.00</div>
  <div class="exact">Pay this exact amount only</div>
  <div class="meta">
   <div class="meta-box"><div class="meta-label">EXPIRES IN</div><div class="meta-value" id="count">--:--</div></div>
   <div class="meta-box"><div class="meta-label">STATUS</div><div class="meta-value"><span id="status" class="status"><span class="dot"></span><span id="statusText">PENDING</span></span></div></div>
  </div>
  <a id="pay" class="btn btn-pay hidden" href="#">Pay with UPI App</a>
  <button id="confirm" class="btn btn-confirm" type="button">Confirm Payment</button>
  <p class="note" id="note">After paying, tap Confirm Payment. We verify with the payment gateway automatically — status becomes PAID only after real verification.</p>
 </section>
 <section id="doneBox" class="done hidden">
  <div id="doneIcon" class="done-icon">✓</div>
  <h2 id="doneTitle" class="done-title">Payment Successful</h2>
  <div id="doneAmount" class="done-amount"></div>
  <div class="receipt">
   <div><span>Status</span><b id="rStatus">PAID</b></div>
   <div><span>Reference</span><b id="rRef">—</b></div>
   <div><span>Purpose</span><b id="rPurpose">—</b></div>
   <div><span>Paid at</span><b id="rTime">—</b></div>
  </div>
  <p class="note" id="doneSub"></p>
 </section>
 <p class="secure"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg><span id="gateway">Secure payment · Verified automatically by the payment gateway</span></p>
</main>
<footer>Powered by Get.Wind · Do not share this payment link</footer>
<script>
const token=__TOKEN__;let expiresAt=null,stopped=false;
const $=id=>document.getElementById(id);
function money(v){return '₹'+Number(v||0).toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2})}
function tick(){if(!expiresAt)return;let s=Math.max(0,Math.floor((expiresAt-Date.now())/1000));$('count').textContent=String(Math.floor(s/60)).padStart(2,'0')+':'+String(s%60).padStart(2,'0');if(s===0&&!stopped)load()}
function render(d){
 $('purpose').textContent=d.purpose||'Payment';
 $('customer').textContent=d.customer_name?('For '+d.customer_name):'';
 $('reference').textContent=d.reference?('Reference '+d.reference):'';
 $('amount').textContent=money(d.payable_amount);
 if(d.gateway_label)$('gateway').textContent='Secure payment via '+d.gateway_label+' · Verified automatically';
 const st=(d.display_status||d.status||'pending').toLowerCase();
 const label=d.status_label||st.toUpperCase();
 $('statusText').textContent=label;$('status').className='status '+st;
 if(st==='pending'){
  $('pendingBox').classList.remove('hidden');$('doneBox').classList.add('hidden');
  if(d.qr_url){$('qr').src=d.qr_url;$('qr').classList.remove('hidden')}
  if(d.pay_url){$('pay').href=d.pay_url;$('pay').classList.remove('hidden')}
  expiresAt=d.expires_at?Date.parse(d.expires_at):null;tick();
 }else{
  stopped=true;$('pendingBox').classList.add('hidden');$('doneBox').classList.remove('hidden');
  const paid=st==='paid'||st==='success';
  $('doneIcon').textContent=paid?'✓':'✕';$('doneIcon').className='done-icon'+(paid?'':' bad');
  $('doneTitle').textContent=paid?'Payment Successful':(st==='expired'?'Payment Expired':label);
  $('doneAmount').textContent=paid?money(d.payable_amount):'';
  $('rStatus').textContent=label;$('rRef').textContent=d.reference||'—';
  $('rPurpose').textContent=d.purpose||'Payment';
  $('rTime').textContent=d.paid_at?new Date(d.paid_at).toLocaleString('en-IN'):'—';
  $('doneSub').textContent=paid?'Your payment is verified and complete. Thank you!':'This payment link is no longer active. Please ask for a new payment link.';
 }
}
async function load(){if(stopped)return;try{const r=await fetch('/api/pay/'+encodeURIComponent(token),{headers:{Accept:'application/json'}});if(!r.ok)throw new Error('nf');render(await r.json());if(!stopped)setTimeout(load,3000)}catch(e){$('statusText').textContent='CHECKING…';setTimeout(load,4000)}}
$('confirm').addEventListener('click',async()=>{
 const btn=$('confirm');btn.disabled=true;btn.textContent='Verifying with gateway…';
 try{const r=await fetch('/api/pay/'+encodeURIComponent(token)+'/confirm',{method:'POST',headers:{Accept:'application/json'}});
  const d=await r.json().catch(()=>({}));
  if(r.ok){render(d);if(!d.verified)$('note').textContent=d.message||'Payment not verified yet. Wait a few seconds and try again.'}
  else $('note').textContent=d.detail||'Verification is busy. Please wait a moment and try again.';
 }catch(e){$('note').textContent='Network problem while verifying. Please try again.'}
 btn.disabled=false;btn.textContent='Confirm Payment';
});
setInterval(tick,1000);load();
</script></body></html>""".replace("__TOKEN__", token_json)
    return HTMLResponse(page, headers={
        "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow",
        "Referrer-Policy": "no-referrer"})


# ---------- SPA serving + clean URL routing ----------
# Every admin page has its own URL. The frontend router owns these paths;
# the backend serves the SPA shell for them (refresh / direct link /
# back-forward) while /api/* and /pay/* keep their real handlers above.
SPA_ROUTES = [
    "/", "/login", "/dashboard", "/products", "/key-history",
    "/product-links", "/key-delivery-api", "/payment-gateways",
    "/store-settings", "/members", "/resellers", "/top-ups",
    "/broadcast", "/profile",
]
_dist = os.path.join(os.path.dirname(__file__), "..", "frontend", "dist")
_assets = os.path.join(_dist, "assets")
if os.path.isdir(_assets):
    app.mount("/assets", StaticFiles(directory=_assets), name="assets")


@app.get("/{full_path:path}", include_in_schema=False)
def spa_fallback(full_path: str):
    path = "/" + full_path.strip("/")
    # Never swallow API or payment routes: unknown ones stay real 404s.
    if path == "/api" or path.startswith("/api/") or path.startswith("/pay/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    # Real static files at the dist root (favicon, robots, manifest).
    if "." in os.path.basename(path):
        candidate = os.path.normpath(os.path.join(_dist, full_path))
        if candidate.startswith(os.path.normpath(_dist)) and os.path.isfile(candidate):
            return FileResponse(candidate)
        return JSONResponse({"detail": "Not found"}, status_code=404)
    index = os.path.join(_dist, "index.html")
    if os.path.isfile(index):
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    # Frontend not built yet (local API-only run): still answer page URLs
    # so routing behaviour is testable; production builds replace this.
    return HTMLResponse(
        "<!doctype html><html><head><title>Bot Control Center</title></head>"
        "<body><div id=\"root\"></div></body></html>")


