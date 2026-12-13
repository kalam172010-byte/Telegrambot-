import csv
import html
import datetime as dt
import hashlib
import inspect
import io
import json
import ipaddress
import random
import re
import secrets
import string
import time
import uuid
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from urllib.parse import urlparse

from sqlalchemy import func, or_, update
from sqlalchemy.exc import IntegrityError

from . import (config, crypto, famgateway, kalam_pay, models, preservation,
               supplier, telegram_api)


def log(db, event: str, detail: str = ""):
    db.add(models.ActivityLog(event=event, detail=detail[:1000]))


def get_connection(db) -> models.BotConnection:
    conn = db.get(models.BotConnection, 1)
    if conn is None:
        conn = models.BotConnection(id=1)
        db.add(conn)
        db.commit()
        db.refresh(conn)
    # Preservation: repair a blank/disconnected-by-update row from the
    # vault or Render env recovery values. Explicit disconnect tombstones
    # are respected; a healthy saved connection is never overwritten.
    try:
        if preservation.restore_bot(db):
            db.commit()
            db.refresh(conn)
    except Exception:
        db.rollback()
    return conn


def admin_chat_ids(conn) -> list[int]:
    return [int(x) for x in (conn.admin_chat_ids or "").replace(" ", "").split(",") if x.lstrip("-").isdigit()]


def notify_admins(db, text: str):
    conn = get_connection(db)
    token = crypto.decrypt(conn.bot_token_enc) if conn.bot_token_enc else ""
    if not token:
        return
    for chat_id in admin_chat_ids(conn):
        try:
            telegram_api.send_message(token, chat_id, text)
        except Exception:
            pass


def notify_user(db, telegram_user_id: int, text: str):
    conn = get_connection(db)
    token = crypto.decrypt(conn.bot_token_enc) if conn.bot_token_enc else ""
    if not token:
        return False
    try:
        telegram_api.send_message(token, telegram_user_id, text)
        return True
    except Exception:
        return False


def get_supplier_settings(db) -> models.SupplierSettings:
    settings = db.get(models.SupplierSettings, 1)
    if settings is None:
        settings = models.SupplierSettings(id=1, enabled=False, endpoint=supplier.ENDPOINT)
        db.add(settings)
        db.commit()
        db.refresh(settings)
    return settings


def _decrypt_or_empty(value):
    if not value:
        return ""
    try:
        return crypto.decrypt(value)
    except Exception:
        return ""


def supplier_credentials(settings):
    if not settings:
        return "", ""
    return _decrypt_or_empty(settings.api_key_enc), _decrypt_or_empty(settings.master_key_enc)


def supplier_configured(settings) -> bool:
    """API key required; master key optional; endpoint must be allowlisted."""
    api_key, _master_key = supplier_credentials(settings)
    return bool(settings and settings.enabled and api_key
                and (settings.endpoint or supplier.ENDPOINT) in supplier.ALLOWED_ENDPOINTS)


def product_supplier_ready(db, product, plan=None) -> bool:
    if not product or (product.fulfilment_source or "local") != "supplier":
        return False
    if not (product.supplier_product_id or "").strip():
        return False
    duration = ""
    if plan is not None:
        duration = (plan.remote_duration or plan.duration_label or "").strip()
    if not duration:
        duration = (product.supplier_duration or "").strip()
    if not duration:
        duration = next(
            ((p.remote_duration or "").strip() for p in active_plans(db, product.id)
             if (p.remote_duration or "").strip()), "")
    return bool(duration and supplier_configured(get_supplier_settings(db)))


def upsert_bot_user(db, telegram_id: int, username: str = "", first_name: str = ""):
    user = db.query(models.BotUser).filter_by(telegram_id=telegram_id).first()
    if user is None:
        user = models.BotUser(telegram_id=telegram_id, username=username, first_name=first_name)
        db.add(user)
        log(db, "new_user", f"Telegram user {telegram_id} @{username}")
    else:
        user.username = username or user.username
        user.first_name = first_name or user.first_name
        user.last_seen_at = models.now()
    db.commit()
    return user


def generate_key_value(prefix: str = "KEY") -> str:
    alphabet = string.ascii_uppercase + string.digits
    groups = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(4)]
    return f"{prefix}-" + "-".join(groups) if prefix else "-".join(groups)


def available_stock(db, product_id: int, plan_id: int | None = None) -> int:
    q = db.query(func.count(models.LicenseKey.id)).filter_by(
        product_id=product_id, status="available")
    if plan_id is not None:
        q = q.filter_by(plan_id=plan_id)
    return q.scalar() or 0


def plan_stock(db, product, plan) -> int:
    """Stock usable for a plan: plan-specific keys, plus legacy product-level
    keys only for the default (earliest active) plan so legacy stock is not
    promised to every duration at once."""
    count = available_stock(db, product.id, plan_id=plan.id)
    plans = active_plans(db, product.id)
    if plans and plans[0].id == plan.id:
        count += (db.query(func.count(models.LicenseKey.id))
                  .filter_by(product_id=product.id, status="available", plan_id=None)
                  .scalar() or 0)
    return count


def _reserve_key(db, product, plan):
    key = (db.query(models.LicenseKey)
           .filter_by(product_id=product.id, status="available", plan_id=plan.id)
           .order_by(models.LicenseKey.id)
           .with_for_update(skip_locked=True).first())
    if key is not None:
        return key
    plans = active_plans(db, product.id)
    if plans and plans[0].id == plan.id:
        return (db.query(models.LicenseKey)
                .filter_by(product_id=product.id, status="available", plan_id=None)
                .order_by(models.LicenseKey.id)
                .with_for_update(skip_locked=True).first())
    return None


def create_order(db, telegram_user_id: int, username: str, product_id: int,
                 plan_id: int | None = None, payment_source: str = ""):
    """Create an unpaid order, optionally for a specific product plan.

    Local products reserve exactly one stock key (plan-specific first, then
    legacy stock for the default plan). Supplier products need no local
    stock and do not call the supplier here: the buy happens only after
    payment confirmation in fulfil_paid_order(), using the plan's remote
    duration and the product's single supplier PID.
    Price is the plan's reseller price for approved resellers, else the
    user price. Returns Order or None if unavailable/out of stock/banned.
    """
    product = db.get(models.Product, product_id)
    if product is None or not product.active:
        return None
    user = db.query(models.BotUser).filter_by(telegram_id=telegram_user_id).first()
    if user is not None and user.banned:
        return None
    is_reseller = bool(user and user.is_reseller and user.reseller_status == "approved")
    explicit_plan = plan_id is not None
    if explicit_plan:
        plan = db.get(models.ProductPlan, plan_id)
        if plan is None or plan.product_id != product_id or not plan.active:
            return None
    else:
        plan = default_plan(db, product)
    amount_paise = plan_price_paise(plan, is_reseller)
    source = (product.fulfilment_source or "local").strip().lower()
    if source == "supplier":
        if not product_supplier_ready(db, product, plan):
            return None
        order = models.Order(
            telegram_user_id=telegram_user_id,
            username=username or "",
            product_id=product_id,
            plan_id=plan.id,
            plan_label=plan.duration_label or "",
            license_key_id=None,
            amount=amount_paise / 100,
            amount_paise=amount_paise,
            payment_source=payment_source or "",
            buyer_is_reseller=is_reseller,
            status="pending",
            fulfilment_source="supplier",
            supplier_product_id=(product.supplier_product_id or "").strip(),
            supplier_duration=(plan.remote_duration or product.supplier_duration
                               or plan.duration_label or "").strip(),
            fulfilment_status="awaiting_payment",
        )
        db.add(order)
        db.flush()
        log(db, "order_created",
            f"Order #{order.id} {product.name} {plan.duration_label} "
            f"₹{amount_paise / 100:.2f} user {telegram_user_id} "
            "supplier fulfilment awaiting payment")
        db.commit()
        db.refresh(order)
        return order
    if source != "local":
        return None
    key = _reserve_key(db, product, plan)
    if key is None:
        return None
    # Legacy per-key price override applies only to legacy (no explicit
    # plan) non-reseller orders, preserving the original behaviour.
    if not explicit_plan and not is_reseller and key.price is not None:
        amount_paise = to_paise(key.price)
    order = models.Order(
        telegram_user_id=telegram_user_id,
        username=username or "",
        product_id=product_id,
        plan_id=plan.id,
        plan_label=plan.duration_label or "",
        license_key_id=key.id,
        amount=amount_paise / 100,
        amount_paise=amount_paise,
        payment_source=payment_source or "",
        buyer_is_reseller=is_reseller,
        status="pending",
        fulfilment_source="local",
        fulfilment_status="not_required",
    )
    db.add(order)
    db.flush()
    key.status = "reserved"
    key.order_id = order.id
    log(db, "order_created",
        f"Order #{order.id} {product.name} {plan.duration_label} "
        f"₹{amount_paise / 100:.2f} user {telegram_user_id}")
    db.commit()
    db.refresh(order)
    return order


def _successful_payment_exists(db, order_id: int) -> bool:
    return db.query(models.Payment.id).filter_by(
        order_id=order_id, status="successful").first() is not None


def _send_delivered_key(db, order, key):
    product = db.get(models.Product, order.product_id)
    plan_text = f" ({order.plan_label})" if order.plan_label else ""
    notify_user(
        db,
        order.telegram_user_id,
        f"✅ Payment confirmed!\n\n🎮 <b>{product.name if product else 'License Key'}{plan_text}</b>\n"
        f"Your key:\n<code>{key.key_value}</code>\n\n"
        f"Thank you for buying from {shop_name(db)}!",
    )
    notify_admin_alert(db, f"✅ Order #{order.id} delivered (₹{order.amount}).")
    # Masked public feedback; failures never break fulfilment.
    notify_public_feedback(
        db,
        f"✅ <b>{product.name if product else 'License Key'}{plan_text}</b> delivered "
        f"to user {mask_telegram_id(order.telegram_user_id)} • "
        f"₹{(order.amount_paise or to_paise(order.amount)) / 100:.2f} • {shop_name(db)}")
    try:
        maybe_referral_bonus(db, order.telegram_user_id, trigger=f"order:{order.id}")
    except Exception:
        db.rollback()


def deliver_order(db, order_id: int, notify: bool = True):
    """Deliver a reserved local-stock key exactly once.

    Kept for compatibility; new payment paths should call fulfil_paid_order().
    Returns (order, key) or None.
    """
    order = db.get(models.Order, order_id)
    if order is None or order.status == "delivered":
        return None
    if order.status not in ("pending", "paid_claimed"):
        return None
    if (order.fulfilment_source or "local") == "supplier":
        return None
    key = db.get(models.LicenseKey, order.license_key_id) if order.license_key_id else None
    if key is None or key.status != "reserved":
        return None
    # Atomic status transition prevents two concurrent approvals/webhooks
    # from both delivering. The key row is then marked sold in the same txn.
    claimed = db.execute(
        update(models.Order)
        .where(models.Order.id == order_id,
               models.Order.status.in_(("pending", "paid_claimed")))
        .values(status="delivered", delivered_at=models.now(),
                fulfilment_status="delivered")
    ).rowcount
    if claimed != 1:
        db.rollback()
        return None
    key.status = "sold"
    key.sold_to_user_id = order.telegram_user_id
    key.sold_at = models.now()
    product = db.get(models.Product, order.product_id)
    log(db, "key_delivered", f"Order #{order.id} {product.name if product else ''} to user {order.telegram_user_id}")
    db.commit()
    db.refresh(order)
    db.refresh(key)
    if notify:
        _send_delivered_key(db, order, key)
    else:
        try:
            maybe_referral_bonus(db, order.telegram_user_id,
                                 trigger=f"order:{order.id}")
        except Exception:
            db.rollback()
    return order, key


def _claim_supplier_fulfilment(db, order_id: int, allow_retry: bool = False) -> bool:
    allowed = ["awaiting_payment"]
    if allow_retry:
        allowed += ["failed", "unknown", "needs_review"]
    claimed = db.execute(
        update(models.Order)
        .where(
            models.Order.id == order_id,
            models.Order.fulfilment_source == "supplier",
            models.Order.status.in_(("pending", "paid_claimed")),
            models.Order.fulfilment_status.in_(allowed),
        )
        .values(
            fulfilment_status="buying",
            supplier_attempt_count=func.coalesce(models.Order.supplier_attempt_count, 0) + 1,
            supplier_error="",
        )
    ).rowcount
    if claimed != 1:
        db.rollback()
        return False
    db.commit()
    return True


def _finish_supplier_review(db, order_id: int, status: str, error: str,
                            notify: bool = True):
    order = db.get(models.Order, order_id)
    if order is None:
        return {"ok": False, "delivered": False, "review": True, "reason": "order_not_found"}
    order.fulfilment_status = status
    order.supplier_error = str(error or "")[:500]
    log(db, "supplier_fulfilment_review",
        f"Order #{order.id} supplier status {status}: {order.supplier_error}")
    db.commit()
    db.refresh(order)
    if notify:
        notify_user(
            db, order.telegram_user_id,
            f"✅ Payment received for order #{order.id}. "
            "Your key delivery is being checked by the admin and will arrive here soon.",
        )
        notify_admin_alert(
            db,
            f"⚠️ Supplier fulfilment needs review for paid order #{order.id} "
            f"(₹{order.amount}, status: {status}). {order.supplier_error} "
            "Check the supplier panel before any manual retry.",
        )
    return {"ok": True, "delivered": False, "review": True,
            "reason": status, "order": order}


def _deliver_supplier_key(db, order_id: int, key_value: str, source: str,
                          reference: str = "", cost=None, balance=None,
                          metadata=None, notify: bool = True):
    """Persist and deliver one bought/manual key for a claimed order."""
    order = db.get(models.Order, order_id)
    if order is None:
        return {"ok": False, "delivered": False, "review": True, "reason": "order_not_found"}
    existing = db.query(models.LicenseKey).filter_by(key_value=key_value).first()
    if existing is not None and existing.order_id != order.id:
        # Never deliver the same key to two customers. The bought key may be
        # visible in the supplier panel for admin handling.
        return _finish_supplier_review(
            db, order.id, "needs_review",
            "Supplier returned a key that already exists in this shop; "
            "check the supplier panel before retrying", notify=notify)
    # Manual fallback on a local order: release the originally reserved
    # stock key if the admin is delivering a different key.
    if source == "manual" and order.license_key_id and (
            existing is None or existing.id != order.license_key_id):
        reserved = db.get(models.LicenseKey, order.license_key_id)
        if reserved is not None and reserved.status == "reserved":
            reserved.status = "available"
            reserved.order_id = None
    if existing is None:
        existing = models.LicenseKey(
            product_id=order.product_id,
            plan_id=order.plan_id,
            key_value=key_value,
            price=order.amount,
            status="sold",
            source=source,
            supplier_reference=reference or "",
            order_id=order.id,
            sold_to_user_id=order.telegram_user_id,
            sold_at=models.now(),
        )
        db.add(existing)
        db.flush()
    else:
        existing.status = "sold"
        existing.source = source
        existing.supplier_reference = reference or existing.supplier_reference or ""
        existing.order_id = order.id
        existing.sold_to_user_id = order.telegram_user_id
        existing.sold_at = models.now()
    order.license_key_id = existing.id
    order.status = "delivered"
    order.delivered_at = models.now()
    order.fulfilment_status = "delivered"
    order.supplier_reference = reference or order.supplier_reference or ""
    if cost is not None:
        order.supplier_cost = cost
    if balance is not None:
        order.supplier_balance = balance
    order.supplier_error = ""
    if metadata is not None:
        # Only redacted metadata (never the key/credentials), encrypted anyway.
        order.supplier_response_meta_enc = crypto.encrypt(json.dumps(metadata, default=str))
    product = db.get(models.Product, order.product_id)
    log(db, "key_delivered",
        f"Order #{order.id} {product.name if product else ''} to user "
        f"{order.telegram_user_id} via {source} fulfilment")
    db.commit()
    db.refresh(order)
    db.refresh(existing)
    if notify:
        _send_delivered_key(db, order, existing)
    else:
        try:
            maybe_referral_bonus(db, order.telegram_user_id,
                                 trigger=f"order:{order.id}")
        except Exception:
            db.rollback()
    return {"ok": True, "delivered": True, "review": False,
            "reason": "delivered", "order": order, "key": existing}


def fulfil_paid_order(db, order_id: int, notify: bool = True,
                      allow_supplier_retry: bool = False):
    """Fulfil an order whose payment has already been confirmed.

    Local orders deliver reserved stock. Supplier orders atomically claim
    fulfilment, then buy exactly one key. Duplicate calls cannot re-buy:
    only awaiting_payment (or an explicit admin retry from a review state)
    can transition to buying.
    """
    order = db.get(models.Order, order_id)
    if order is None:
        return {"ok": False, "delivered": False, "review": True, "reason": "order_not_found"}
    if order.status == "delivered":
        return {"ok": True, "delivered": False, "duplicate": True,
                "review": False, "reason": "already_delivered", "order": order}
    if order.status not in ("pending", "paid_claimed"):
        return {"ok": False, "delivered": False, "review": True,
                "reason": "order_not_awaiting_fulfilment", "order": order}
    if not _successful_payment_exists(db, order_id):
        return {"ok": False, "delivered": False, "review": True,
                "reason": "payment_not_confirmed", "order": order}
    if order.payment_confirmed_at is None:
        order.payment_confirmed_at = models.now()
        db.commit()

    if (order.fulfilment_source or "local") != "supplier":
        result = deliver_order(db, order_id, notify=notify)
        if result is None:
            db.refresh(order)
            if order.status == "delivered":
                return {"ok": True, "delivered": False, "duplicate": True,
                        "review": False, "reason": "already_delivered", "order": order}
            return {"ok": False, "delivered": False, "review": True,
                    "reason": "local_delivery_failed", "order": order}
        return {"ok": True, "delivered": True, "review": False,
                "reason": "delivered", "order": result[0], "key": result[1]}

    if not _claim_supplier_fulfilment(db, order_id, allow_retry=allow_supplier_retry):
        db.refresh(order)
        return {"ok": True, "delivered": False, "duplicate": True,
                "review": order.fulfilment_status in ("failed", "unknown", "needs_review"),
                "reason": f"fulfilment_{order.fulfilment_status}", "order": order}

    db.refresh(order)
    settings = get_supplier_settings(db)
    api_key, master_key = supplier_credentials(settings)
    if not supplier_configured(settings):
        return _finish_supplier_review(
            db, order.id, "needs_review",
            "Supplier auto-buy is disabled or credentials are missing; "
            "payment is recorded for manual fulfilment", notify=notify)
    try:
        endpoint = settings.endpoint or supplier.ENDPOINT
        if "endpoint" in inspect.signature(supplier.buy_one).parameters:
            result = supplier.buy_one(
                api_key, master_key, order.supplier_product_id,
                order.supplier_duration, endpoint=endpoint)
        else:  # compatibility with older/mocked 4-arg callables
            result = supplier.buy_one(
                api_key, master_key, order.supplier_product_id, order.supplier_duration)
    except supplier.SupplierDefiniteError as exc:
        return _finish_supplier_review(db, order.id, "failed", str(exc), notify=notify)
    except supplier.SupplierUnknownError as exc:
        return _finish_supplier_review(db, order.id, "unknown", str(exc), notify=notify)
    except Exception as exc:  # defensive: unknown outcome, no auto-retry
        return _finish_supplier_review(
            db, order.id, "unknown",
            f"Supplier purchase outcome is unknown ({type(exc).__name__}); "
            "check the supplier panel before retrying", notify=notify)
    return _deliver_supplier_key(
        db, order.id, result["key"], source="supplier",
        reference=result.get("reference", ""), cost=result.get("cost"),
        balance=result.get("balance"), metadata=result.get("metadata"),
        notify=notify)


def retry_supplier_fulfilment(db, order_id: int, notify: bool = True):
    """Explicit admin retry after checking the supplier panel."""
    return fulfil_paid_order(db, order_id, notify=notify, allow_supplier_retry=True)


def manual_deliver_key(db, order_id: int, key_value: str, notify: bool = True):
    """Admin fallback: deliver a manually obtained key for a paid order."""
    key_value = (key_value or "").strip()
    if len(key_value) < 4 or len(key_value) > 500:
        raise ValueError("Enter a valid key")
    order = db.get(models.Order, order_id)
    if order is None:
        raise ValueError("Order not found")
    if order.status == "delivered":
        return {"ok": True, "delivered": False, "duplicate": True,
                "review": False, "reason": "already_delivered", "order": order}
    if not _successful_payment_exists(db, order_id):
        raise ValueError("Payment is not confirmed for this order yet")
    # Claim from any non-delivered supplier/local review state. For local
    # orders this also prevents racing the reserved-stock delivery path.
    claimed = db.execute(
        update(models.Order)
        .where(models.Order.id == order_id,
               models.Order.status.in_(("pending", "paid_claimed")),
               models.Order.fulfilment_status.in_(
                   ("awaiting_payment", "failed", "unknown", "needs_review", "not_required")))
        .values(fulfilment_status="buying")
    ).rowcount
    if claimed != 1:
        db.rollback()
        db.refresh(order)
        return {"ok": True, "delivered": False, "duplicate": True,
                "review": True, "reason": f"fulfilment_{order.fulfilment_status}",
                "order": order}
    db.commit()
    return _deliver_supplier_key(db, order_id, key_value, source="manual", notify=notify)


def reject_order(db, order_id: int, notify: bool = True):
    order = db.get(models.Order, order_id)
    if order is None or order.status not in ("pending", "paid_claimed"):
        return None
    # A paid order must never be silently rejected/lost. Supplier review
    # states in particular need manual fulfilment or a refund decision.
    if _successful_payment_exists(db, order_id):
        return None
    if order.fulfilment_status in ("buying", "failed", "unknown", "needs_review", "delivered"):
        return None
    key = db.get(models.LicenseKey, order.license_key_id) if order.license_key_id else None
    if key is not None and key.status == "reserved":
        key.status = "available"
        key.order_id = None
    order.status = "rejected"
    if (order.fulfilment_source or "local") == "supplier":
        order.fulfilment_status = "cancelled"
    log(db, "order_rejected", f"Order #{order.id} rejected before payment confirmation")
    db.commit()
    if notify:
        notify_user(db, order.telegram_user_id,
                    f"❌ Your order #{order.id} was cancelled. Contact admin if you already paid.")
    return order

def parse_expiry(value):
    if not value:
        return None
    if isinstance(value, dt.datetime):
        return value
    return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))


# ---------- FamGateway (optional automatic payment provider) ----------

def validate_public_base_url(value: str) -> str:
    """Return a normalized public HTTPS base URL or raise ValueError."""
    value = (value or "").strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Public base URL must start with https://")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Public base URL must not contain credentials, a query, or a fragment")
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith(".local"):
        raise ValueError("Public base URL must be reachable from the internet, not localhost")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and not ip.is_global:
        raise ValueError("Public base URL must use a public internet address")
    return value


def get_famgateway_method(db):
    """Latest active FamGateway method, whether or not setup is complete."""
    # Preservation: restore an inactive/blank/missing form from the vault
    # or env recovery before payment use. Explicit delete/disable wins.
    try:
        if preservation.restore_famgateway(db):
            db.commit()
    except Exception:
        db.rollback()
    return (
        db.query(models.PaymentMethod)
        .filter_by(method_type="famgateway", active=True)
        .order_by(models.PaymentMethod.id.desc())
        .first()
    )


def famgateway_api_key(method) -> str:
    if not method or not method.api_key_enc:
        return ""
    try:
        return crypto.decrypt(method.api_key_enc)
    except Exception:
        return ""


def famgateway_configured(method) -> bool:
    if not method or not famgateway_api_key(method):
        return False
    try:
        validate_public_base_url(method.public_base_url or "")
    except ValueError:
        return False
    return True


GATEWAY_TYPES = ("famgateway", "kalam_pay", "builtin_fampay")
GATEWAY_LABELS = {"famgateway": "FamPay QR", "kalam_pay": "Kalam Pay QR",
                  "builtin_fampay": "Own FamPay QR"}


def get_kalam_pay_method(db):
    """Latest active Kalam Pay method; preservation restore before use."""
    try:
        if preservation.restore_kalam_pay(db):
            db.commit()
    except Exception:
        db.rollback()
    return (db.query(models.PaymentMethod)
            .filter_by(method_type="kalam_pay", active=True)
            .order_by(models.PaymentMethod.id.desc()).first())


def kalam_pay_api_key(method) -> str:
    return famgateway_api_key(method)  # same encrypted-column decrypt


def kalam_pay_webhook_secret(method) -> str:
    if not method or not method.webhook_secret_enc:
        return ""
    try:
        return crypto.decrypt(method.webhook_secret_enc)
    except Exception:
        return ""


def kalam_pay_configured(method) -> bool:
    if not method or not kalam_pay_api_key(method):
        return False
    try:
        validate_public_base_url(getattr(method, "gateway_base_url", "") or "")
        validate_public_base_url(method.public_base_url or "")
    except ValueError:
        return False
    return True


def primary_gateway(db) -> str:
    """Kalam's explicit primary choice; FamGateway remains the default."""
    try:
        if preservation.restore_primary_gateway(db):
            db.commit()
    except Exception:
        db.rollback()
    settings = db.get(models.StoreSettings, 1)
    value = ((settings.primary_gateway if settings else "") or "").strip().lower()
    return value if value in GATEWAY_TYPES else "famgateway"


def gateway_method(db, gateway):
    if gateway == "builtin_fampay":
        return get_builtin_method(db)
    return (get_kalam_pay_method(db) if gateway == "kalam_pay"
            else get_famgateway_method(db))


def gateway_configured(db, gateway) -> bool:
    method = gateway_method(db, gateway)
    if gateway == "builtin_fampay":
        return builtin_configured(method)
    return (kalam_pay_configured(method) if gateway == "kalam_pay"
            else famgateway_configured(method))


def _paise(value) -> int | None:
    try:
        return int((Decimal(str(value)) * 100).quantize(Decimal("1")))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _parse_provider_expiry(data: dict):
    raw = data.get("expires_at_ist") or data.get("expires_at") or data.get("expiry")
    if raw:
        text = str(raw).strip()
        for fmt in ("%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                parsed = dt.datetime.strptime(text, fmt)
                # FamGateway documents this field as IST (UTC+05:30).
                return parsed.replace(tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
            except ValueError:
                pass
        try:
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)
        except ValueError:
            pass
    # Documented payment window is five minutes.
    return models.now() + dt.timedelta(minutes=5)


def _provider_url(value: str) -> str:
    value = str(value or "").strip()
    parsed = urlparse(value)
    if parsed.scheme == "https" and (parsed.hostname or "").lower().endswith("famgateway.in"):
        return value
    return ""


def start_famgateway_payment(db, order, customer_name: str = ""):
    """Create/reuse a FamGateway checkout for an already-reserved order.

    Raises famgateway.FamGatewayError or ValueError on failure; the internal
    order and reserved key are left untouched so manual UPI remains usable.
    """
    method = get_famgateway_method(db)
    if not famgateway_configured(method):
        raise famgateway.FamGatewayError("FamGateway is not fully configured")
    if order is None or order.status not in ("pending", "paid_claimed"):
        raise ValueError("Order is not awaiting payment")
    if _paise(order.amount) is None or _paise(order.amount) <= 0:
        raise ValueError("Order amount must be greater than zero")

    now = models.now()
    expires = order.provider_expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=dt.timezone.utc)
    if (
        order.payment_provider == "FamGateway"
        and order.provider_order_id
        and order.provider_checkout_url
        and expires is not None
        and expires > now
    ):
        return order

    base_url = validate_public_base_url(method.public_base_url)
    old_provider_order_id = order.provider_order_id or ""
    data = famgateway.create_order(
        famgateway_api_key(method),
        amount=order.amount,
        customer_name=customer_name or order.username or "",
        webhook_url=f"{base_url}/api/webhooks/famgateway",
        redirect_url=f"{base_url}/",
    )
    provider_order_id = str(data.get("order_id") or "").strip()
    checkout_url = _provider_url(data.get("checkout_url") or "")
    if not provider_order_id or not checkout_url:
        raise famgateway.FamGatewayError("FamGateway returned an incomplete checkout session")
    payable_paise = _paise(data.get("payable_amount", order.amount))
    amount_paise = _paise(order.amount)
    # Documented payable_amount is the exact amount to transfer. It may be
    # one paisa above the base amount for concurrent same-amount orders.
    # Refuse any other difference rather than asking the customer to pay an
    # unexpected amount.
    if payable_paise is None or payable_paise - amount_paise not in (0, 1):
        raise famgateway.FamGatewayError("FamGateway returned an unexpected payable amount")

    if old_provider_order_id and old_provider_order_id != provider_order_id:
        old_payment = (
            db.query(models.Payment)
            .filter_by(provider="FamGateway", provider_order_id=old_provider_order_id, status="pending")
            .first()
        )
        if old_payment:
            old_payment.status = "failed"

    order.payment_provider = "FamGateway"
    order.provider_order_id = provider_order_id
    order.provider_checkout_url = checkout_url
    order.provider_qr_url = _provider_url(data.get("qr_url") or "")
    upi_intent = str(data.get("upi_intent") or "").strip()
    order.provider_upi_intent = upi_intent if upi_intent.startswith("upi://") else ""
    order.provider_payable_amount = payable_paise / 100
    order.provider_status = "pending"
    order.provider_expires_at = _parse_provider_expiry(data)

    txn_id = f"famgateway:{provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.order_id = order.id
    payment.method_id = method.id
    payment.amount = order.provider_payable_amount
    payment.amount_paise = payable_paise
    payment.status = "pending"
    payment.provider = "FamGateway"
    payment.provider_order_id = provider_order_id
    log(db, "famgateway_order_created",
        f"Order #{order.id} provider order {provider_order_id} payable ₹{order.provider_payable_amount:.2f}")
    db.commit()
    db.refresh(order)
    return order


def _record_famgateway_review(db, method, payload, raw_payload, reason, order=None):
    provider_order_id = str(payload.get("order_id") or "").strip()
    txn = str(payload.get("transaction_id") or "").strip()
    utr = str(payload.get("utr") or "").strip()
    amount = payload.get("amount") or 0
    fingerprint = hashlib.sha256(
        f"{provider_order_id}|{txn}|{utr}|{amount}|{reason}".encode()
    ).hexdigest()[:16]
    txn_id = f"famgateway-review:{fingerprint}"
    existing = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if existing:
        return {"ok": True, "duplicate": True, "delivered": False,
                "review": True, "reason": reason, "payment": existing}
    try:
        amount_value = float(amount)
    except (TypeError, ValueError):
        amount_value = 0
    payment = models.Payment(
        order_id=order.id if order else None,
        method_id=method.id if method else None,
        transaction_id=txn_id,
        amount=amount_value,
        status="failed",
        provider="FamGateway",
        provider_order_id=provider_order_id,
        utr=utr,
        sender_name=str(payload.get("sender_name") or "")[:300],
        raw_payload=(raw_payload or "")[:4000],
    )
    db.add(payment)
    log(db, "famgateway_payment_review",
        f"{reason}: provider order {provider_order_id or '-'} UTR {utr or '-'} amount ₹{amount_value}")
    db.commit()
    db.refresh(payment)
    notify_admin_alert(
        db,
        "⚠️ FamGateway payment needs manual review "
        f"({reason}). Provider order: {provider_order_id or '-'}; "
        f"UTR: {utr or '-'}; amount: ₹{amount_value}. No key was delivered automatically.",
    )
    return {"ok": True, "duplicate": False, "delivered": False,
            "review": True, "reason": reason, "payment": payment}


def process_famgateway_payment(db, method, payload: dict, raw_payload: str = ""):
    """Fulfil a FamGateway success payload after signature/verify checks.

    The caller must already have authenticated the payload (webhook HMAC or
    server-to-server verify call). This function still checks provider order,
    exact payable amount, order state, and idempotency before delivery.
    """
    status = str(payload.get("status") or "").strip().lower()
    event = str(payload.get("event") or "").strip().lower()
    if status != "success" or (event and event != "payment.success"):
        return {"ok": True, "duplicate": False, "delivered": False,
                "ignored": True, "reason": "not_a_success_event", "payment": None}

    provider_order_id = str(payload.get("order_id") or "").strip()
    txn = str(payload.get("transaction_id") or "").strip()
    utr = str(payload.get("utr") or "").strip()
    if not provider_order_id:
        return _record_famgateway_review(db, method, payload, raw_payload, "missing_provider_order_id")

    # Idempotency by provider order, provider transaction, or bank UTR.
    successful = db.query(models.Payment).filter_by(provider="FamGateway", status="successful")
    duplicate = successful.filter_by(provider_order_id=provider_order_id).first()
    if duplicate is None and utr:
        duplicate = successful.filter_by(utr=utr).first()
    if duplicate is None and txn:
        duplicate = successful.filter_by(transaction_id=txn).first()
    if duplicate is not None:
        # Deposit crash-recovery: payment recorded but wallet not credited.
        if duplicate.deposit_id:
            dep = db.get(models.Deposit, duplicate.deposit_id)
            credited = False
            if dep is not None and dep.status == "pending":
                credited = bool(approve_deposit(db, dep.id, reviewer="famgateway")
                                .get("credited"))
            return {"ok": True, "duplicate": True, "delivered": False,
                    "credited": credited, "review": False,
                    "reason": "already_processed", "payment": duplicate,
                    "deposit": dep}
        # If the first webhook recorded payment but crashed before claiming
        # fulfilment, this duplicate may safely claim it. If fulfilment is
        # buying/review/delivered, fulfil_paid_order will not re-buy.
        dup_order = db.get(models.Order, duplicate.order_id) if duplicate.order_id else None
        if dup_order is not None and dup_order.status != "delivered" \
                and dup_order.fulfilment_status == "awaiting_payment":
            outcome = fulfil_paid_order(db, dup_order.id)
            return {"ok": True, "duplicate": True,
                    "delivered": bool(outcome.get("delivered")),
                    "review": bool(outcome.get("review")),
                    "reason": outcome.get("reason", "already_processed"),
                    "payment": duplicate}
        return {"ok": True, "duplicate": True, "delivered": False,
                "review": bool(dup_order and dup_order.fulfilment_status in
                               ("failed", "unknown", "needs_review")),
                "reason": "already_processed", "payment": duplicate}

    # Wallet deposit checkout? Credit the wallet exactly once instead of
    # fulfilling an order.
    deposit = db.query(models.Deposit).filter_by(
        provider_order_id=provider_order_id).first()
    if deposit is not None:
        return _process_famgateway_deposit(db, method, deposit, payload, raw_payload)

    link = db.query(models.PaymentLink).filter_by(
        gateway_type="famgateway", provider_order_id=provider_order_id).first()
    if link is not None and not link.order_id and not link.deposit_id:
        return _process_external_payment_link(db, method, link, payload, raw_payload)

    order = db.query(models.Order).filter_by(provider_order_id=provider_order_id).first()
    if order is None:
        return _record_famgateway_review(db, method, payload, raw_payload, "unknown_provider_order")
    if order.payment_provider != "FamGateway":
        return _record_famgateway_review(db, method, payload, raw_payload, "provider_mismatch", order)

    expected_paise = _paise(
        order.provider_payable_amount if order.provider_payable_amount is not None else order.amount
    )
    paid_paise = _paise(payload.get("amount"))
    if paid_paise is None or expected_paise is None or paid_paise != expected_paise:
        return _record_famgateway_review(db, method, payload, raw_payload, "amount_mismatch", order)
    if order.status not in ("pending", "paid_claimed", "delivered"):
        return _record_famgateway_review(db, method, payload, raw_payload, "order_not_awaiting_payment", order)

    txn_id = f"famgateway:{provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.order_id = order.id
    payment.method_id = method.id if method else payment.method_id
    payment.amount = paid_paise / 100
    payment.amount_paise = paid_paise
    payment.status = "successful"
    order.payment_source = order.payment_source or "famgateway"
    payment.provider = "FamGateway"
    payment.provider_order_id = provider_order_id
    payment.utr = utr
    payment.sender_name = str(payload.get("sender_name") or "")[:300]
    payment.raw_payload = (raw_payload or "")[:4000]
    order.provider_status = "success"
    order.payment_confirmed_at = order.payment_confirmed_at or models.now()
    log(db, "famgateway_payment_success",
        f"Order #{order.id} provider order {provider_order_id} UTR {utr or '-'} ₹{payment.amount:.2f}")
    db.commit()
    db.refresh(payment)

    if order.status == "delivered":
        return {"ok": True, "duplicate": True, "delivered": False,
                "review": False, "reason": "order_already_delivered", "payment": payment}
    outcome = fulfil_paid_order(db, order.id)
    if not outcome.get("delivered"):
        if outcome.get("reason") == "already_delivered":
            return {"ok": True, "duplicate": True, "delivered": False,
                    "review": False, "reason": "order_already_delivered", "payment": payment}
        # Supplier/local fulfilment failures have already notified admin and
        # customer where applicable; keep the paid order for review.
        return {"ok": True, "duplicate": bool(outcome.get("duplicate")),
                "delivered": False, "review": True,
                "reason": outcome.get("reason", "delivery_failed"), "payment": payment}
    return {"ok": True, "duplicate": False, "delivered": True,
            "review": False, "reason": "delivered", "payment": payment}


def check_famgateway_payment(db, order):
    """Admin-triggered server-to-server status check for one order."""
    method = get_famgateway_method(db)
    if not famgateway_configured(method):
        raise famgateway.FamGatewayError("FamGateway is not fully configured")
    if not order or not order.provider_order_id:
        raise ValueError("This order has no FamGateway payment session")
    result = famgateway.verify_order(famgateway_api_key(method), order.provider_order_id)
    status = str(result.get("status") or "").strip().lower()
    if status == "success":
        payload = dict(result)
        payload.setdefault("order_id", order.provider_order_id)
        payload.setdefault("event", "payment.success")
        outcome = process_famgateway_payment(db, method, payload)
        outcome["provider_status"] = status
        return outcome
    order.provider_status = status or "unknown"
    log(db, "famgateway_status_checked", f"Order #{order.id} provider status {order.provider_status}")
    db.commit()
    return {"ok": True, "duplicate": False, "delivered": False, "review": False,
            "reason": status or "unknown", "provider_status": order.provider_status,
            "payment": None}


def auto_confirm_famgateway_payments(db, limit: int = 10) -> dict:
    """Poll FamGateway for pending deposits/orders and auto-confirm paid ones.

    Webhook is still supported, but Add Balance must credit automatically
    even if the public webhook URL is wrong/unreachable. The bot worker
    calls this regularly; each check is idempotent, so wallet credit/key
    delivery happens exactly once.
    """
    result = {"checked_deposits": 0, "checked_orders": 0,
              "credited": 0, "delivered": 0}
    method = get_famgateway_method(db)
    if not famgateway_configured(method):
        return result
    now = models.now()
    cutoff = now - dt.timedelta(minutes=30)

    deposits = (
        db.query(models.Deposit)
        .filter(models.Deposit.method == "famgateway",
                models.Deposit.status == "pending",
                models.Deposit.provider_order_id.isnot(None),
                models.Deposit.created_at >= cutoff)
        .order_by(models.Deposit.id.asc())
        .limit(limit)
        .all()
    )
    for deposit in deposits:
        result["checked_deposits"] += 1
        try:
            outcome = check_famgateway_deposit(db, deposit)
            if outcome.get("credited"):
                result["credited"] += 1
        except Exception as exc:
            db.rollback()
            log(db, "famgateway_auto_check_failed",
                f"Deposit #{deposit.id}: {type(exc).__name__}")
            db.commit()

    orders = (
        db.query(models.Order)
        .filter(models.Order.payment_provider == "FamGateway",
                models.Order.status.in_(("pending", "paid_claimed")),
                models.Order.provider_order_id.isnot(None),
                models.Order.created_at >= cutoff)
        .order_by(models.Order.id.asc())
        .limit(limit)
        .all()
    )
    for order in orders:
        result["checked_orders"] += 1
        try:
            outcome = check_famgateway_payment(db, order)
            if outcome.get("delivered"):
                result["delivered"] += 1
        except Exception as exc:
            db.rollback()
            log(db, "famgateway_auto_check_failed",
                f"Order #{order.id}: {type(exc).__name__}")
            db.commit()
    links = (db.query(models.PaymentLink)
             .filter(models.PaymentLink.gateway_type == "famgateway",
                     models.PaymentLink.status == "pending",
                     models.PaymentLink.created_at >= cutoff)
             .order_by(models.PaymentLink.id.asc()).limit(limit).all())
    result["checked_payment_links"] = 0
    for link in links:
        result["checked_payment_links"] += 1
        try:
            check_payment_link(db, link, force=True)
        except Exception:
            db.rollback()
    return result


def expire_famgateway_orders(db, now=None, grace_minutes: int = 2) -> int:
    """Release reserved keys for unpaid, expired FamGateway sessions.

    Orders the customer marked as paid (paid_claimed) are never auto-released;
    those stay for admin/manual review.
    """
    now = now or models.now()
    cutoff = now - dt.timedelta(minutes=grace_minutes)
    rows = (
        db.query(models.Order)
        .filter(
            models.Order.payment_provider == "FamGateway",
            models.Order.status == "pending",
            models.Order.provider_expires_at.isnot(None),
            models.Order.provider_expires_at < cutoff,
        )
        .all()
    )
    released = 0
    for order in rows:
        order.provider_status = "expired"
        payment = (
            db.query(models.Payment)
            .filter_by(provider="FamGateway", provider_order_id=order.provider_order_id, status="pending")
            .first()
        )
        if payment:
            payment.status = "failed"
        log(db, "famgateway_order_expired", f"Order #{order.id} payment session expired; key released")
        db.commit()
        if reject_order(db, order.id, notify=True):
            released += 1
    try:
        expire_deposits(db, now=now)
    except Exception:
        db.rollback()
    return released



# ---------- Kalam Pay Gateway (Kalam's own gateway) ----------

def _kalam_url(value, gateway_base=""):
    value = str(value or "").strip()
    if value.startswith("/") and gateway_base:
        value = gateway_base.rstrip("/") + value
    parsed = urlparse(value)
    return value if parsed.scheme == "https" and parsed.hostname else ""


def start_kalam_pay_payment(db, order, customer_name=""):
    """Create/reuse a Kalam Pay checkout for an already-reserved order."""
    method = get_kalam_pay_method(db)
    if not kalam_pay_configured(method):
        raise kalam_pay.KalamPayError("Kalam Pay is not fully configured")
    if order is None or order.status not in ("pending", "paid_claimed"):
        raise ValueError("Order is not awaiting payment")
    amount_paise = _paise(order.amount)
    if amount_paise is None or amount_paise <= 0:
        raise ValueError("Order amount must be greater than zero")
    now = models.now()
    expires = order.provider_expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=dt.timezone.utc)
    if (order.payment_provider == "Kalam Pay Gateway" and order.provider_order_id
            and order.provider_checkout_url and expires is not None and expires > now):
        return order
    gateway_base = validate_public_base_url(method.gateway_base_url)
    base_url = validate_public_base_url(method.public_base_url)
    old_provider_order_id = order.provider_order_id or ""
    data = kalam_pay.create_order(
        gateway_base, kalam_pay_api_key(method), amount=order.amount,
        customer_name=customer_name or order.username or "",
        webhook_url=f"{base_url}/api/webhooks/kalam-pay",
        redirect_url=f"{base_url}/",
        reference=f"order:{order.id}",
        idempotency_key=f"bot-order:{order.id}:{old_provider_order_id or 'new'}")
    provider_order_id = str(data.get("order_id") or "").strip()
    checkout_url = _kalam_url(data.get("payment_url"), gateway_base)
    if not provider_order_id or not checkout_url:
        raise kalam_pay.KalamPayError("Kalam Pay returned an incomplete checkout session")
    payable_paise = _paise(data.get("payable_amount"))
    # Kalam Pay adds a unique 1-99 paise suffix for exact-amount matching.
    if payable_paise is None or not (1 <= payable_paise - amount_paise <= 99):
        raise kalam_pay.KalamPayError("Kalam Pay returned an unexpected payable amount")
    if old_provider_order_id and old_provider_order_id != provider_order_id:
        old_payment = db.query(models.Payment).filter_by(
            provider="Kalam Pay Gateway", provider_order_id=old_provider_order_id,
            status="pending").first()
        if old_payment:
            old_payment.status = "failed"
    order.payment_provider = "Kalam Pay Gateway"
    order.provider_order_id = provider_order_id
    order.provider_checkout_url = checkout_url
    order.provider_qr_url = _kalam_url(data.get("qr_code_url"), gateway_base)
    upi_intent = str(data.get("upi_intent") or "").strip()
    order.provider_upi_intent = upi_intent if upi_intent.startswith("upi://") else ""
    order.provider_payable_amount = payable_paise / 100
    order.provider_status = "pending"
    order.provider_expires_at = _parse_provider_expiry(data)
    txn_id = f"kalam_pay:{provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.order_id = order.id
    payment.method_id = method.id
    payment.amount = order.provider_payable_amount
    payment.amount_paise = payable_paise
    payment.status = "pending"
    payment.provider = "Kalam Pay Gateway"
    payment.provider_order_id = provider_order_id
    log(db, "kalam_pay_order_created",
        f"Order #{order.id} provider order {provider_order_id} payable ₹{order.provider_payable_amount:.2f}")
    db.commit()
    db.refresh(order)
    return order


def _record_kalam_pay_review(db, method, payload, raw_payload, reason, order=None):
    provider_order_id = str(payload.get("order_id") or "").strip()
    utr = str(payload.get("utr") or "").strip()
    amount = payload.get("payable_amount", payload.get("amount", 0))
    fingerprint = hashlib.sha256(
        f"{provider_order_id}|{utr}|{amount}|{reason}".encode()).hexdigest()[:16]
    txn_id = f"kalam_pay-review:{fingerprint}"
    existing = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if existing:
        return {"ok": True, "duplicate": True, "delivered": False,
                "review": True, "reason": reason, "payment": existing}
    try:
        amount_value = float(amount)
    except (TypeError, ValueError):
        amount_value = 0
    payment = models.Payment(
        order_id=order.id if order else None,
        method_id=method.id if method else None,
        transaction_id=txn_id, amount=amount_value, status="failed",
        provider="Kalam Pay Gateway", provider_order_id=provider_order_id,
        utr=utr, raw_payload=(raw_payload or "")[:4000])
    db.add(payment)
    log(db, "kalam_pay_payment_review",
        f"{reason}: provider order {provider_order_id or '-'} UTR {utr or '-'} amount ₹{amount_value}")
    db.commit()
    db.refresh(payment)
    notify_admin_alert(
        db, "⚠️ Kalam Pay payment needs review "
        f"({reason}). Provider order: {provider_order_id or '-'}; "
        f"UTR: {utr or '-'}; amount: ₹{amount_value}. No key was delivered automatically.")
    return {"ok": True, "duplicate": False, "delivered": False,
            "review": True, "reason": reason, "payment": payment}


def process_kalam_pay_payment(db, method, payload, raw_payload=""):
    """Fulfil an authenticated Kalam Pay SUCCESS (webhook HMAC or status API).

    Checks provider order, exact payable amount, state and idempotency
    before wallet credit / key delivery. No admin approval.
    """
    status = str(payload.get("status") or "").strip().lower()
    event = str(payload.get("event") or "").strip().lower()
    if status != "success" or (event and event != "payment.success"):
        return {"ok": True, "duplicate": False, "delivered": False,
                "ignored": True, "reason": "not_a_success_event", "payment": None}
    provider_order_id = str(payload.get("order_id") or "").strip()
    utr = str(payload.get("utr") or "").strip()
    if not provider_order_id:
        return _record_kalam_pay_review(db, method, payload, raw_payload,
                                        "missing_provider_order_id")
    successful = db.query(models.Payment).filter_by(
        provider="Kalam Pay Gateway", status="successful")
    duplicate = successful.filter_by(provider_order_id=provider_order_id).first()
    if duplicate is None and utr:
        duplicate = successful.filter_by(utr=utr).first()
    if duplicate is not None:
        if duplicate.deposit_id:
            dep = db.get(models.Deposit, duplicate.deposit_id)
            credited = False
            if dep is not None and dep.status == "pending":
                credited = bool(approve_deposit(db, dep.id, reviewer="kalam_pay")
                                .get("credited"))
            return {"ok": True, "duplicate": True, "delivered": False,
                    "credited": credited, "review": False,
                    "reason": "already_processed", "payment": duplicate,
                    "deposit": dep}
        dup_order = db.get(models.Order, duplicate.order_id) if duplicate.order_id else None
        if (dup_order is not None and dup_order.status != "delivered"
                and dup_order.fulfilment_status == "awaiting_payment"):
            outcome = fulfil_paid_order(db, dup_order.id)
            return {"ok": True, "duplicate": True,
                    "delivered": bool(outcome.get("delivered")),
                    "review": bool(outcome.get("review")),
                    "reason": outcome.get("reason", "already_processed"),
                    "payment": duplicate}
        return {"ok": True, "duplicate": True, "delivered": False,
                "review": bool(dup_order and dup_order.fulfilment_status in
                               ("failed", "unknown", "needs_review")),
                "reason": "already_processed", "payment": duplicate}
    deposit = db.query(models.Deposit).filter_by(
        provider_order_id=provider_order_id, method="kalam_pay").first()
    if deposit is not None:
        return _process_kalam_pay_deposit(db, method, deposit, payload, raw_payload)
    link = db.query(models.PaymentLink).filter_by(
        gateway_type="kalam_pay", provider_order_id=provider_order_id).first()
    if link is not None and not link.order_id and not link.deposit_id:
        return _process_external_payment_link(db, method, link, payload, raw_payload)
    order = db.query(models.Order).filter_by(provider_order_id=provider_order_id).first()
    if order is None:
        return _record_kalam_pay_review(db, method, payload, raw_payload,
                                        "unknown_provider_order")
    if order.payment_provider != "Kalam Pay Gateway":
        return _record_kalam_pay_review(db, method, payload, raw_payload,
                                        "provider_mismatch", order)
    expected_paise = _paise(order.provider_payable_amount
                            if order.provider_payable_amount is not None else order.amount)
    paid_paise = _paise(payload.get("payable_amount", payload.get("amount")))
    if paid_paise is None or expected_paise is None or paid_paise != expected_paise:
        return _record_kalam_pay_review(db, method, payload, raw_payload,
                                        "amount_mismatch", order)
    if order.status not in ("pending", "paid_claimed", "delivered"):
        return _record_kalam_pay_review(db, method, payload, raw_payload,
                                        "order_not_awaiting_payment", order)
    txn_id = f"kalam_pay:{provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.order_id = order.id
    payment.method_id = method.id if method else payment.method_id
    payment.amount = paid_paise / 100
    payment.amount_paise = paid_paise
    payment.status = "successful"
    payment.provider = "Kalam Pay Gateway"
    payment.provider_order_id = provider_order_id
    payment.utr = utr
    payment.raw_payload = (raw_payload or "")[:4000]
    order.payment_source = order.payment_source or "kalam_pay"
    order.provider_status = "success"
    order.payment_confirmed_at = order.payment_confirmed_at or models.now()
    log(db, "kalam_pay_payment_success",
        f"Order #{order.id} provider order {provider_order_id} UTR {utr or '-'} ₹{payment.amount:.2f}")
    db.commit()
    db.refresh(payment)
    if order.status == "delivered":
        return {"ok": True, "duplicate": True, "delivered": False,
                "review": False, "reason": "order_already_delivered", "payment": payment}
    outcome = fulfil_paid_order(db, order.id)
    if not outcome.get("delivered"):
        if outcome.get("reason") == "already_delivered":
            return {"ok": True, "duplicate": True, "delivered": False,
                    "review": False, "reason": "order_already_delivered", "payment": payment}
        return {"ok": True, "duplicate": bool(outcome.get("duplicate")),
                "delivered": False, "review": True,
                "reason": outcome.get("reason", "delivery_failed"), "payment": payment}
    return {"ok": True, "duplicate": False, "delivered": True,
            "review": False, "reason": "delivered", "payment": payment}


def check_kalam_pay_payment(db, order):
    method = get_kalam_pay_method(db)
    if not kalam_pay_configured(method):
        raise kalam_pay.KalamPayError("Kalam Pay is not fully configured")
    if not order or not order.provider_order_id:
        raise ValueError("This order has no Kalam Pay payment session")
    result = kalam_pay.get_order(validate_public_base_url(method.gateway_base_url),
                                 kalam_pay_api_key(method), order.provider_order_id)
    status = str(result.get("status") or "").strip().lower()
    if status == "success":
        payload = dict(result)
        payload.setdefault("order_id", order.provider_order_id)
        payload.setdefault("event", "payment.success")
        outcome = process_kalam_pay_payment(db, method, payload)
        outcome["provider_status"] = status
        return outcome
    order.provider_status = status or "unknown"
    log(db, "kalam_pay_status_checked",
        f"Order #{order.id} provider status {order.provider_status}")
    db.commit()
    return {"ok": True, "duplicate": False, "delivered": False, "review": False,
            "reason": status or "unknown", "provider_status": order.provider_status,
            "payment": None}


def auto_confirm_kalam_pay_payments(db, limit=10):
    result = {"checked_deposits": 0, "checked_orders": 0,
              "credited": 0, "delivered": 0}
    if not kalam_pay_configured(get_kalam_pay_method(db)):
        return result
    cutoff = models.now() - dt.timedelta(minutes=30)
    deposits = (db.query(models.Deposit)
                .filter(models.Deposit.method == "kalam_pay",
                        models.Deposit.status == "pending",
                        models.Deposit.provider_order_id.isnot(None),
                        models.Deposit.created_at >= cutoff)
                .order_by(models.Deposit.id.asc()).limit(limit).all())
    for deposit in deposits:
        result["checked_deposits"] += 1
        try:
            if check_kalam_pay_deposit(db, deposit).get("credited"):
                result["credited"] += 1
        except Exception as exc:
            db.rollback()
            log(db, "kalam_pay_auto_check_failed",
                f"Deposit #{deposit.id}: {type(exc).__name__}")
            db.commit()
    orders = (db.query(models.Order)
              .filter(models.Order.payment_provider == "Kalam Pay Gateway",
                      models.Order.status.in_(("pending", "paid_claimed")),
                      models.Order.provider_order_id.isnot(None),
                      models.Order.created_at >= cutoff)
              .order_by(models.Order.id.asc()).limit(limit).all())
    for order in orders:
        result["checked_orders"] += 1
        try:
            if check_kalam_pay_payment(db, order).get("delivered"):
                result["delivered"] += 1
        except Exception as exc:
            db.rollback()
            log(db, "kalam_pay_auto_check_failed",
                f"Order #{order.id}: {type(exc).__name__}")
            db.commit()
    links = (db.query(models.PaymentLink)
             .filter(models.PaymentLink.gateway_type == "kalam_pay",
                     models.PaymentLink.status == "pending",
                     models.PaymentLink.created_at >= cutoff)
             .order_by(models.PaymentLink.id.asc()).limit(limit).all())
    result["checked_payment_links"] = 0
    for link in links:
        result["checked_payment_links"] += 1
        try:
            check_payment_link(db, link, force=True)
        except Exception:
            db.rollback()
    return result


def expire_kalam_pay_orders(db, now=None, grace_minutes=2):
    now = now or models.now()
    cutoff = now - dt.timedelta(minutes=grace_minutes)
    rows = (db.query(models.Order)
            .filter(models.Order.payment_provider == "Kalam Pay Gateway",
                    models.Order.status == "pending",
                    models.Order.provider_expires_at.isnot(None),
                    models.Order.provider_expires_at < cutoff).all())
    released = 0
    for order in rows:
        order.provider_status = "expired"
        payment = db.query(models.Payment).filter_by(
            provider="Kalam Pay Gateway", provider_order_id=order.provider_order_id,
            status="pending").first()
        if payment:
            payment.status = "failed"
        log(db, "kalam_pay_order_expired",
            f"Order #{order.id} payment session expired; key released")
        db.commit()
        if reject_order(db, order.id, notify=True):
            released += 1
    try:
        expire_deposits(db, now=now)
    except Exception:
        db.rollback()
    return released



# ---------- Built-in FamPay gateway (own gateway inside this website) ----------
BUILTIN_PROVIDER = "Built-in FamPay Gateway"
_UPI_RE = re.compile(r"^[A-Za-z0-9._-]{2,}@[A-Za-z0-9.-]{2,}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CREDIT_WORDS = ("credited", "credit alert", "received", "added to your",
                 "added to account", "payment received", "money received",
                 "deposit successful", "successfully received",
                 "amount received", "upi credit", "credited to", "inward",
                 "received in your", "received into", "payment successful",
                 "successfully credited", "has been credited",
                 "has been received", "got paid", "you received")
_AMOUNT_RE = re.compile(
    r"(?:₹|rs\.?|inr|rupees?)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)"
    r"|([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(?:₹|rs\.?|inr|rupees?)", re.I)
_FAMPAY_SENDER_WORDS = ("fampay", "fam pay", "famx", "fam pay technologies",
                        "fampay.in", "alerts@fam", "no-reply@fam",
                        "noreply@fam", "support@fam")
_UTR_RE = re.compile(
    r"(?:utr|rrn|reference(?:\s*(?:no|number|id))?|transaction(?:\s*(?:id|no|number))?)"
    r"[^A-Za-z0-9]{0,12}([A-Za-z0-9]{8,30})", re.I)


class BuiltinGatewayError(ValueError):
    pass


def get_builtin_method(db):
    try:
        if preservation.restore_builtin_fampay(db):
            db.commit()
    except Exception:
        db.rollback()
    return (db.query(models.PaymentMethod)
            .filter_by(method_type="builtin_fampay", active=True)
            .order_by(models.PaymentMethod.id.desc()).first())


def normalize_app_password(value) -> str:
    """Google shows App Passwords in grouped blocks; whitespace is not part
    of the password. Remove every whitespace character before save/test."""
    return "".join(str(value or "").split())


def normalize_imap_folder(value) -> str:
    folder = str(value or "INBOX").strip().strip('"').strip()
    aliases = {
        "inbox": "INBOX",
        "all mail": "[Gmail]/All Mail",
        "gmail/all mail": "[Gmail]/All Mail",
        "[gmail]/allmail": "[Gmail]/All Mail",
        "[google mail]/all mail": "[Gmail]/All Mail",
    }
    return aliases.get(folder.lower(), folder or "INBOX")[:200]


def builtin_app_password(method) -> str:
    if not method or not getattr(method, "gmail_app_password_enc", ""):
        return ""
    try:
        return normalize_app_password(crypto.decrypt(method.gmail_app_password_enc))
    except Exception:
        return ""


def builtin_configured(method) -> bool:
    return bool(method and method.active
                and _UPI_RE.fullmatch((method.upi_id or "").strip())
                and _EMAIL_RE.fullmatch((method.gmail_address or "").strip().lower())
                and builtin_app_password(method)
                and (method.imap_host or "").strip()
                and 1 <= int(method.imap_port or 0) <= 65535)


def validate_builtin_settings(data: dict, existing=None) -> dict:
    """Validate/normalise built-in form. Blank App Password preserves saved."""
    def pick(field, default=""):
        if data.get(field) is not None:
            return data[field]
        return getattr(existing, field, default) if existing else default

    upi = str(pick("upi_id") or "").strip()
    if upi and not _UPI_RE.fullmatch(upi):
        raise ValueError("Enter a valid FamPay UPI ID (example: name@fam)")
    gmail = str(pick("gmail_address") or "").strip().lower()
    if gmail and not _EMAIL_RE.fullmatch(gmail):
        raise ValueError("Enter the Gmail address linked to FamPay")
    host = str(pick("imap_host", "imap.gmail.com") or "imap.gmail.com").strip().lower()
    host = host.removeprefix("imaps://").removeprefix("imap://").split("/")[0].split(":")[0].strip() or "imap.gmail.com"
    if not re.fullmatch(r"[a-z0-9.-]{3,200}", host) or ".." in host:
        raise ValueError("IMAP host must be a valid hostname")
    def _int(field, default, low, high):
        raw = pick(field, default)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{field} must be a whole number")
        if value < low or value > high:
            raise ValueError(f"{field} must be between {low} and {high}")
        return value
    out = {
        "upi_id": upi,
        "payee_name": str(pick("payee_name") or "").strip()[:200],
        "gmail_address": gmail,
        "imap_host": host,
        "imap_port": _int("imap_port", 993, 1, 65535),
        "imap_folder": normalize_imap_folder(pick("imap_folder", "INBOX")),
        "sender_filter": " ".join(str(pick("sender_filter", "fampay") or "").split())[:300],
        "subject_filter": " ".join(str(pick("subject_filter") or "").split())[:300],
        "payment_expiry_minutes": _int("payment_expiry_minutes", 15, 1, 1440),
        "min_amount_paise": _int("min_amount_paise", 1000, 1, 100_000_000),
        "max_amount_paise": _int("max_amount_paise", 10000000, 1, 100_000_000),
        "unique_paise_enabled": bool(pick("unique_paise_enabled", True)),
        "auto_check_interval_seconds": _int("auto_check_interval_seconds", 15, 5, 3600),
    }
    if out["min_amount_paise"] > out["max_amount_paise"]:
        raise ValueError("Minimum amount cannot exceed maximum amount")
    active = bool(data.get("active", True))
    password = normalize_app_password(data.get("gmail_app_password") or "")
    if password and len(password) < 8:
        raise ValueError("Gmail App Password looks too short; use the 16-character App Password, not your main Gmail password")
    if active:
        if not upi:
            raise ValueError("Enter your FamPay UPI ID before activating the built-in gateway")
        if not gmail:
            raise ValueError("Enter the Gmail address linked to FamPay")
        if not password and not (existing and builtin_app_password(existing)):
            raise ValueError("Enter the Gmail App Password (16 characters) before activating")
    out["_active"] = active
    out["_password"] = password
    return out


def builtin_upi_intent(method, amount_paise: int, note: str = "") -> str:
    from urllib.parse import quote
    amount = f"{int(amount_paise) / 100:.2f}"
    payee = (method.payee_name or "FamPay").strip() or "FamPay"
    intent = (f"upi://pay?pa={quote((method.upi_id or '').strip())}"
              f"&pn={quote(payee)}&am={amount}&cu=INR")
    if note:
        intent += f"&tn={quote(note[:80])}"
    return intent


def builtin_qr_preview(method, amount_paise: int = 1000) -> dict:
    if not method or not _UPI_RE.fullmatch((method.upi_id or "").strip()):
        raise BuiltinGatewayError("Save your FamPay UPI ID first")
    amount_paise = max(1, min(int(amount_paise or 1000), 100_000_000))
    intent = builtin_upi_intent(method, amount_paise, "QR preview")
    import base64
    import segno
    buf = io.BytesIO()
    segno.make(intent, error="m").save(buf, kind="png", scale=8, border=2)
    return {"upi_intent": intent, "amount_paise": amount_paise,
            "qr_png_base64": base64.b64encode(buf.getvalue()).decode()}


def _builtin_pending_payables(db):
    used = set()
    for dep in db.query(models.Deposit).filter(
            models.Deposit.method == "builtin_fampay",
            models.Deposit.status == "pending").all():
        if dep.provider_payable_amount is not None:
            used.add(_paise(dep.provider_payable_amount))
    for order in db.query(models.Order).filter(
            models.Order.payment_provider == BUILTIN_PROVIDER,
            models.Order.status.in_(("pending", "paid_claimed"))).all():
        if order.provider_payable_amount is not None:
            used.add(_paise(order.provider_payable_amount))
    for link in db.query(models.PaymentLink).filter(
            models.PaymentLink.gateway_type == "builtin_fampay",
            models.PaymentLink.status == "pending").all():
        if link.payable_amount_paise:
            used.add(int(link.payable_amount_paise))
    used.discard(None)
    return used


def _builtin_payable_paise(db, method, base_paise: int) -> int:
    base_paise = int(base_paise)
    if base_paise < int(method.min_amount_paise or 1):
        raise BuiltinGatewayError(f"Minimum payment is {rupees(method.min_amount_paise)}")
    if method.max_amount_paise and base_paise > int(method.max_amount_paise):
        raise BuiltinGatewayError(f"Maximum payment is {rupees(method.max_amount_paise)}")
    if not method.unique_paise_enabled:
        return base_paise
    used = _builtin_pending_payables(db)
    # Deterministic spread first, then scan: base+1..99 paise, no collision.
    start = secrets.randbelow(99) + 1
    for offset in [(start + i - 1) % 99 + 1 for i in range(99)]:
        if base_paise + offset not in used:
            return base_paise + offset
    raise BuiltinGatewayError("Too many pending payments for this amount; try again in a few minutes")


def _builtin_expiry(method):
    return models.now() + dt.timedelta(
        minutes=int(method.payment_expiry_minutes or 15))


def start_builtin_payment(db, order, customer_name=""):
    method = get_builtin_method(db)
    if not builtin_configured(method):
        raise BuiltinGatewayError("Built-in FamPay Gateway is not fully configured")
    if order is None or order.status not in ("pending", "paid_claimed"):
        raise ValueError("Order is not awaiting payment")
    now = models.now()
    expires = order.provider_expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=dt.timezone.utc)
    if (order.payment_provider == BUILTIN_PROVIDER and order.provider_order_id
            and order.provider_upi_intent and expires is not None and expires > now):
        return order
    base_paise = int(order.amount_paise or to_paise(order.amount))
    payable = _builtin_payable_paise(db, method, base_paise)
    provider_order_id = f"builtin-order-{order.id}-{uuid.uuid4().hex[:12]}"
    order.payment_provider = BUILTIN_PROVIDER
    order.provider_order_id = provider_order_id
    order.provider_checkout_url = ""
    order.provider_qr_url = ""
    order.provider_upi_intent = builtin_upi_intent(
        method, payable, f"Order {order.id}")
    order.provider_payable_amount = payable / 100
    order.provider_status = "pending"
    order.provider_expires_at = _builtin_expiry(method)
    order.payment_source = order.payment_source or "builtin_fampay"
    txn_id = f"builtin_fampay:{provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.order_id = order.id
    payment.deposit_id = None
    payment.method_id = method.id
    payment.amount = payable / 100
    payment.amount_paise = payable
    payment.status = "pending"
    payment.provider = BUILTIN_PROVIDER
    payment.provider_order_id = provider_order_id
    log(db, "builtin_gateway_order_created",
        f"Order #{order.id} payable ₹{payable / 100:.2f}")
    db.commit()
    db.refresh(order)
    return order


def start_builtin_deposit(db, deposit, customer_name=""):
    method = get_builtin_method(db)
    if not builtin_configured(method):
        raise BuiltinGatewayError("Built-in FamPay Gateway is not fully configured")
    if deposit is None or deposit.status != "pending":
        raise ValueError("Deposit is not awaiting payment")
    now = models.now()
    expires = deposit.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=dt.timezone.utc)
    if (deposit.method == "builtin_fampay" and deposit.provider_order_id
            and deposit.provider_upi_intent and expires is not None and expires > now):
        return deposit
    payable = _builtin_payable_paise(db, method, int(deposit.amount_paise))
    provider_order_id = f"builtin-deposit-{deposit.id}-{uuid.uuid4().hex[:12]}"
    deposit.method = "builtin_fampay"
    deposit.provider_order_id = provider_order_id
    deposit.provider_checkout_url = ""
    deposit.provider_qr_url = ""
    deposit.provider_upi_intent = builtin_upi_intent(
        method, payable, f"Deposit {deposit.id}")
    deposit.provider_payable_amount = payable / 100
    deposit.provider_status = "pending"
    deposit.expires_at = _builtin_expiry(method)
    txn_id = f"builtin_fampay:{provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.deposit_id = deposit.id
    payment.order_id = None
    payment.method_id = method.id
    payment.amount = payable / 100
    payment.amount_paise = payable
    payment.status = "pending"
    payment.provider = BUILTIN_PROVIDER
    payment.provider_order_id = provider_order_id
    log(db, "builtin_gateway_deposit_created",
        f"Deposit #{deposit.id} payable ₹{payable / 100:.2f}")
    db.commit()
    db.refresh(deposit)
    return deposit


def _strip_html(value: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", value or "")
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return html.unescape(text)


def _sender_matches(sender, sender_filter) -> bool:
    sender_low = " ".join(str(sender or "").lower().split())
    wanted = " ".join(str(sender_filter or "").lower().split())
    if not wanted:
        return True
    if wanted in sender_low:
        return True
    if wanted in ("fampay", "fam pay", "famx") or "fampay" in wanted:
        return any(word in sender_low for word in _FAMPAY_SENDER_WORDS)
    return False


def parse_builtin_payment_email(subject, body, sender="",
                                sender_filter="fampay", subject_filter=""):
    """Conservative FamPay credit parser. Returns dict or None; never guesses."""
    subject = _strip_html(subject or "")
    body = _strip_html(body or "")
    if not _sender_matches(sender, sender_filter):
        return None
    text = f"{subject}\n{body}"
    low = " ".join(text.lower().split())
    strong_credit = any(word in low for word in (
        "credited", "received", "added to your", "added to account",
        "amount received", "upi credit", "inward", "you received",
        "successfully credited", "has been credited", "has been received"))
    if not any(word in low for word in _CREDIT_WORDS):
        return None
    if any(word in low for word in (
            "debited", "withdrawn", "you paid", "sent to", "payment sent",
            "money sent", "paid to")) and not strong_credit:
        return None
    _ = subject_filter  # search hint only; exact amount/time/dedupe decide
    candidates, credit_candidates = set(), set()
    for match in _AMOUNT_RE.finditer(text):
        raw = match.group(1) or match.group(2)
        try:
            paise = int((Decimal(raw.replace(",", "")) * 100).to_integral_value())
        except (InvalidOperation, AttributeError):
            continue
        if paise <= 0:
            continue
        start, end = match.span()
        seg_start = max(text.rfind("\n", 0, start), text.rfind(";", 0, start),
                        text.rfind("|", 0, start), text.rfind(". ", 0, start)) + 1
        ends = [pos for pos in (text.find("\n", end), text.find(";", end),
                                text.find("|", end), text.find(". ", end))
                if pos != -1]
        seg_end = min(ends) if ends else len(text)
        context = text[seg_start:seg_end].lower()
        is_balance = any(word in context for word in (
            "balance", "available bal", "wallet balance", "account balance",
            "limit", "cashback", "reward"))
        has_credit_context = any(word in context for word in (
            "credited", "received", "added", "amount", "payment", "upi",
            "deposit", "inward"))
        if is_balance and not any(word in context for word in (
                "credited", "received", "added")):
            continue
        candidates.add(paise)
        if has_credit_context:
            credit_candidates.add(paise)
    amounts = credit_candidates if len(credit_candidates) == 1 else candidates
    if len(amounts) != 1:
        return None
    utr_match = _UTR_RE.search(text)
    payer_match = re.search(
        r"\bfrom\s+([A-Za-z][A-Za-z .]{1,60}?)(?:\s+via|\s+on|\s+using|\.|,|\n|$)",
        text)
    return {"amount_paise": amounts.pop(),
            "utr": utr_match.group(1).strip() if utr_match else "",
            "payer_name": payer_match.group(1).strip() if payer_match else ""}



def _aware(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def process_builtin_email(db, method, parsed, dedupe_key, email_at=None):
    """Match one parsed credit email to exactly one pending payment."""
    email_at = _aware(email_at) or models.now()
    dedupe_key = str(dedupe_key or "")[:300]
    if not dedupe_key:
        return {"ok": True, "result": "no_dedupe_key", "credited": False,
                "delivered": False}
    if db.query(models.ProcessedGatewayEmail).filter_by(
            dedupe_key=dedupe_key).first():
        return {"ok": True, "result": "duplicate_email", "duplicate": True,
                "credited": False, "delivered": False}
    utr = (parsed.get("utr") or "").strip()
    amount_paise = int(parsed.get("amount_paise") or 0)
    result, deposit, order, link = "no_match", None, None, None
    if utr and db.query(models.Payment).filter_by(
            provider=BUILTIN_PROVIDER, status="successful", utr=utr).first():
        result = "duplicate_utr"
    else:
        deposits, orders = [], []
        for dep in db.query(models.Deposit).filter_by(
                method="builtin_fampay", status="pending").all():
            if _paise(dep.provider_payable_amount) != amount_paise:
                continue
            created, expires = _aware(dep.created_at), _aware(dep.expires_at)
            if created and expires and created - dt.timedelta(minutes=2) <= email_at <= expires + dt.timedelta(minutes=15):
                deposits.append(dep)
        for row in db.query(models.Order).filter(
                models.Order.payment_provider == BUILTIN_PROVIDER,
                models.Order.status.in_(("pending", "paid_claimed"))).all():
            if _paise(row.provider_payable_amount) != amount_paise:
                continue
            created, expires = _aware(row.created_at), _aware(row.provider_expires_at)
            if created and expires and created - dt.timedelta(minutes=2) <= email_at <= expires + dt.timedelta(minutes=15):
                orders.append(row)
        links = []
        deposit_ids = {d.id for d in deposits}
        order_ids = {o.id for o in orders}
        provider_ids = {d.provider_order_id for d in deposits} | {o.provider_order_id for o in orders}
        for row in db.query(models.PaymentLink).filter(
                models.PaymentLink.gateway_type == "builtin_fampay",
                models.PaymentLink.status == "pending").all():
            if int(row.payable_amount_paise or 0) != amount_paise:
                continue
            # A view-link for a bot deposit/order is the same payment, not
            # a second ambiguous candidate.
            if row.deposit_id in deposit_ids or row.order_id in order_ids \
                    or row.provider_order_id in provider_ids:
                continue
            created, expires = _aware(row.created_at), _aware(row.expires_at)
            if created and expires and created - dt.timedelta(minutes=2) <= email_at <= expires + dt.timedelta(minutes=15):
                links.append(row)
        total = len(deposits) + len(orders) + len(links)
        if total == 1:
            deposit = deposits[0] if deposits else None
            order = orders[0] if orders else None
            link = links[0] if links else None
            result = "matched"
        elif total > 1:
            result = "ambiguous"
    record = models.ProcessedGatewayEmail(
        dedupe_key=dedupe_key, utr=utr, amount_paise=amount_paise,
        result=result, deposit_id=deposit.id if deposit else None,
        order_id=order.id if order else None,
        payment_link_id=link.id if link else None, email_at=email_at)
    db.add(record)
    db.flush()
    if result != "matched":
        db.commit()
        return {"ok": True, "result": result, "credited": False,
                "delivered": False, "duplicate": result.startswith("duplicate")}
    if link is not None:
        db.commit()  # dedupe ledger first; SUCCESS below is idempotent
        outcome = _mark_payment_link_success(
            db, link, amount_paise, utr=utr,
            payer_name=str(parsed.get("payer_name") or ""))
        outcome.update({"result": "matched", "payment_link": link})
        return outcome
    # Mark the pending Payment successful first (idempotent by provider id).
    target = deposit or order
    provider_order_id = target.provider_order_id
    txn_id = f"builtin_fampay:{provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.deposit_id = deposit.id if deposit else None
    payment.order_id = order.id if order else None
    view_link = db.query(models.PaymentLink).filter_by(
        gateway_type="builtin_fampay", provider_order_id=provider_order_id).first()
    if view_link:
        payment.payment_link_id = view_link.id
    payment.method_id = method.id if method else payment.method_id
    payment.amount = amount_paise / 100
    payment.amount_paise = amount_paise
    payment.status = "successful"
    payment.provider = BUILTIN_PROVIDER
    payment.provider_order_id = provider_order_id
    payment.utr = utr
    payment.sender_name = str(parsed.get("payer_name") or "")[:300]
    payment.raw_payload = ""  # never store email body
    if deposit:
        deposit.provider_status = "success"
        if utr:
            deposit.reference = utr
    else:
        order.provider_status = "success"
        order.payment_confirmed_at = order.payment_confirmed_at or models.now()
        order.payment_source = order.payment_source or "builtin_fampay"
    log(db, "builtin_gateway_payment_success",
        f"{'Deposit' if deposit else 'Order'} #{target.id} "
        f"UTR {utr or '-'} ₹{amount_paise / 100:.2f}")
    db.commit()
    db.refresh(payment)
    if deposit:
        outcome = approve_deposit(db, deposit.id, reviewer="builtin_fampay")
        notify_admin_alert(
            db, f"✅ Built-in FamPay SUCCESS: Deposit #{deposit.id} "
                f"₹{amount_paise / 100:.2f} credited.")
        return {"ok": True, "result": "matched", "credited": bool(outcome.get("credited")),
                "duplicate": bool(outcome.get("duplicate")), "delivered": False,
                "payment": payment, "deposit": deposit}
    outcome = fulfil_paid_order(db, order.id)
    notify_admin_alert(
        db, f"✅ Built-in FamPay SUCCESS: Order #{order.id} "
            f"₹{amount_paise / 100:.2f}.")
    return {"ok": True, "result": "matched", "credited": False,
            "delivered": bool(outcome.get("delivered")),
            "duplicate": bool(outcome.get("duplicate")),
            "review": bool(outcome.get("review")), "payment": payment,
            "order": order}


def _email_text(msg):
    """Plain + HTML text (FamPay alerts are often HTML-only)."""
    plain, rich = [], []
    parts = list(msg.walk()) if msg.is_multipart() else [msg]
    for part in parts:
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        if str(part.get("Content-Disposition") or "").lower().startswith("attachment"):
            continue
        try:
            payload = part.get_payload(decode=True)
            if not payload:
                raw = part.get_payload()
                payload = raw.encode() if isinstance(raw, str) else None
            if not payload:
                continue
            decoded = payload.decode(part.get_content_charset() or "utf-8", "ignore")
        except Exception:
            continue
        (plain if ctype == "text/plain" else rich).append(
            decoded if ctype == "text/plain" else _strip_html(decoded))
    return "\n".join(plain + rich)[:30000]


def _decode_header(value) -> str:
    from email.header import decode_header, make_header
    try:
        return str(make_header(decode_header(str(value or ""))))
    except Exception:
        return str(value or "")


class ImapDiagnosisError(BuiltinGatewayError):
    def __init__(self, message, steps=None, stage="", fix_hint=""):
        super().__init__(message)
        self.steps = steps or []
        self.stage = stage
        self.fix_hint = fix_hint


def _imap_step(steps, name, ok, detail=""):
    steps.append({"name": name, "ok": bool(ok), "detail": str(detail or "")[:300]})


def _imap_fix_hint(stage, exc=None) -> str:
    text = f"{stage} {type(exc).__name__ if exc else ''} {exc or ''}".lower()
    if stage == "config":
        return ("Save the FamPay-linked Gmail address and the 16-character "
                "Google App Password first. Spaces in the App Password are okay.")
    if "auth" in text or "login" in text or "credential" in text or "password" in text:
        return ("Login was rejected. In Gmail: turn IMAP ON (Settings → See all "
                "settings → Forwarding and POP/IMAP), turn 2-Step Verification ON, "
                "create a new App Password, and paste that 16-character App "
                "Password here — not your main Gmail password. Check it is the "
                "same Gmail linked to FamPay.")
    if stage in ("dns", "connect", "tls"):
        return ("Could not reach Gmail IMAP. Keep host imap.gmail.com and port 993, "
                "check the server internet connection, then test again.")
    if stage == "folder":
        return ("Mailbox folder could not be opened. Use INBOX, or [Gmail]/All Mail "
                "if FamPay emails are filtered/archived. Also check Gmail filters "
                "do not skip/delete FamPay emails.")
    if stage == "search":
        return ("Mailbox opened but search failed. Try folder INBOX or "
                "[Gmail]/All Mail and sender filter fampay.")
    return ("Check Gmail IMAP is ON, 2-Step Verification is ON, the App Password "
            "is correct, and the Gmail is the one linked to FamPay.")


def _imap_connect(method, timeout=20):
    """Connect + TLS + login with normalized settings and safe diagnosis."""
    import imaplib
    import socket
    import ssl
    steps = []
    host = str(getattr(method, "imap_host", "") or "imap.gmail.com").strip().lower()
    host = host.removeprefix("imaps://").removeprefix("imap://").split("/")[0].split(":")[0] or "imap.gmail.com"
    try:
        port = int(getattr(method, "imap_port", 993) or 993)
    except (TypeError, ValueError):
        port = 993
    email_address = str(getattr(method, "gmail_address", "") or "").strip().lower()
    password = builtin_app_password(method)
    if not email_address or not password:
        _imap_step(steps, "Saved Gmail + App Password", False, "Missing")
        raise ImapDiagnosisError(
            "Save Gmail address + App Password first.", steps, "config",
            _imap_fix_hint("config"))
    _imap_step(steps, "Saved Gmail + App Password", True,
               "App Password spaces removed automatically")
    stage = "dns"
    try:
        socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        _imap_step(steps, "DNS / server found", True, f"{host}:{port}")
        stage = "tls"
        context = ssl.create_default_context()
        conn = imaplib.IMAP4_SSL(host, port, ssl_context=context, timeout=timeout)
        _imap_step(steps, "Secure TLS connection", True, f"{host}:{port}")
        stage = "login"
        conn.login(email_address, password)
        _imap_step(steps, "Gmail login", True, "Login accepted")
        conn._muse_imap_steps = steps
        return conn
    except Exception as exc:
        label = {"dns": "DNS / server found", "tls": "Secure TLS connection",
                 "login": "Gmail login"}.get(stage, stage)
        _imap_step(steps, label, False,
                   "Login rejected" if stage == "login" else type(exc).__name__)
        hint = _imap_fix_hint(stage, exc)
        raise ImapDiagnosisError(
            "Gmail login was rejected." if stage == "login"
            else "Could not connect to Gmail IMAP.",
            steps, stage, hint) from None


def _imap_folder_candidates(method):
    configured = normalize_imap_folder(getattr(method, "imap_folder", "INBOX"))
    out = []
    for folder in (configured, "INBOX", "[Gmail]/All Mail",
                   "[Google Mail]/All Mail", "All Mail"):
        if folder and folder not in out:
            out.append(folder)
    return out


def _quote_imap_folder(folder: str) -> str:
    return '"' + str(folder).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _select_imap_folder(conn, method):
    """Try configured folder, then INBOX / All Mail fallbacks (readonly)."""
    errors = []
    for folder in _imap_folder_candidates(method):
        try:
            status, _data = conn.select(_quote_imap_folder(folder), readonly=True)
            if str(status).upper() == "OK":
                return folder
            errors.append(folder)
        except Exception:
            errors.append(folder)
            continue
    raise ImapDiagnosisError(
        "Mailbox folder could not be opened.", [], "folder",
        _imap_fix_hint("folder"))


def _imap_search_value(value) -> str:
    return " ".join(str(value or "").replace('"', " ").replace("\\", " ").split())[:120]


def _imap_search_uids(conn, method, days=3):
    """Filtered search first; if it finds nothing, recent-mail fallback.

    The parser still requires FamPay sender + credit wording + exact amount,
    so the fallback cannot credit a wrong email.
    """
    since = (models.now() - dt.timedelta(days=days)).strftime("%d-%b-%Y")
    sender = _imap_search_value(getattr(method, "sender_filter", "") or "fampay")
    subject = _imap_search_value(getattr(method, "subject_filter", "") or "")
    attempts = []
    if sender and subject:
        attempts.append((f'(SINCE "{since}" FROM "{sender}" SUBJECT "{subject}")',
                         "sender+subject"))
    if sender:
        attempts.append((f'(SINCE "{since}" FROM "{sender}")', "sender"))
    attempts.append((f'(SINCE "{since}")', "recent"))
    attempts.append(("(ALL)", "all"))
    last_error = None
    for criteria, mode in attempts:
        try:
            status, data = conn.uid("search", None, criteria)
        except Exception as exc:
            last_error = exc
            continue
        if str(status).upper() != "OK":
            continue
        uids = data[0].split() if data and data[0] else []
        if uids:
            return uids[-50:], mode
    if last_error is not None:
        raise ImapDiagnosisError("IMAP search failed.", [], "search",
                                 _imap_fix_hint("search", last_error)) from None
    return [], "recent"


def _fetch_imap_messages(conn, method, uids, limit=50):
    from email import message_from_bytes
    from email.utils import parsedate_to_datetime
    rows = []
    for uid in list(uids)[-limit:]:
        try:
            status, fetched = conn.uid("fetch", uid, "(BODY.PEEK[])")
        except Exception:
            continue
        if str(status).upper() != "OK" or not fetched \
                or not isinstance(fetched[0], tuple) or len(fetched[0]) < 2:
            continue
        try:
            msg = message_from_bytes(fetched[0][1])
        except Exception:
            continue
        subject = _decode_header(msg.get("Subject", ""))
        sender = _decode_header(msg.get("From", ""))
        body = _email_text(msg)
        parsed = parse_builtin_payment_email(
            subject, body, sender=sender,
            sender_filter=getattr(method, "sender_filter", "") or "",
            subject_filter=getattr(method, "subject_filter", "") or "")
        try:
            email_at = parsedate_to_datetime(msg.get("Date"))
            if email_at.tzinfo:
                email_at = email_at.astimezone(dt.timezone.utc)
            else:
                email_at = email_at.replace(tzinfo=dt.timezone.utc)
        except Exception:
            email_at = models.now()
        uid_text = uid.decode() if isinstance(uid, bytes) else str(uid)
        is_fampay = bool(_sender_matches(sender, "fampay")
                         or "fampay" in f"{subject} {body}".lower()
                         or "fam pay" in f"{subject} {body}".lower())
        rows.append({"uid": uid_text, "subject": subject, "sender": sender,
                     "body": body, "parsed": parsed, "email_at": email_at,
                     "message_id": (msg.get("Message-ID") or "").strip(),
                     "is_fampay": is_fampay})
    return rows


def diagnose_builtin_imap(db, method):
    """Step-by-step safe IMAP diagnosis. Never returns password/email body."""
    steps, folder, checked, fampay_found, credit_found = [], "", 0, 0, 0
    ok, last_error, fix_hint = False, "", ""
    if not method or not (method.gmail_address or "").strip() \
            or not builtin_app_password(method):
        _imap_step(steps, "Saved Gmail + App Password", False, "Missing")
        last_error = "Save Gmail address + App Password first."
        fix_hint = _imap_fix_hint("config")
    else:
        conn = None
        try:
            conn = _imap_connect(method, timeout=15)
            steps = list(getattr(conn, "_muse_imap_steps", []) or [
                {"name": "DNS / server found", "ok": True, "detail": ""},
                {"name": "Secure TLS connection", "ok": True, "detail": ""},
                {"name": "Gmail login", "ok": True, "detail": "Login accepted"}])
            folder = _select_imap_folder(conn, method)
            configured = normalize_imap_folder(method.imap_folder)
            _imap_step(steps, "Mailbox opened", True,
                       folder if folder == configured
                       else f"{folder} (fallback; configured {configured} failed)")
            if folder != configured:
                # Repair only the folder that proved wrong; all connection
                # secrets/settings stay exactly as saved.
                method.imap_folder = folder
                preservation.snapshot_builtin_fampay(
                    db, method, desired_state="active" if method.active else "inactive")
            uids, mode = _imap_search_uids(conn, method, days=7)
            rows = _fetch_imap_messages(conn, method, uids, limit=20)
            checked = len(rows)
            fampay_found = sum(1 for row in rows if row["is_fampay"])
            credit_found = sum(1 for row in rows if row["parsed"])
            _imap_step(steps, "Recent FamPay emails", fampay_found > 0,
                       f"{fampay_found} FamPay email(s), {credit_found} credit "
                       f"email(s) in last {checked} checked ({mode} search)")
            ok = True
            if fampay_found == 0:
                fix_hint = ("IMAP login works, but no recent FamPay email was found. "
                            "Check the Gmail is linked to FamPay, FamPay email alerts "
                            "are ON, and Gmail filters do not skip/archive/delete them. "
                            "Try folder [Gmail]/All Mail, then make a smallest test payment.")
            elif credit_found == 0:
                fix_hint = ("FamPay emails were found, but none looked like a credit "
                            "alert with one clear amount. Make a smallest test payment "
                            "and check again; exact payable amount must match.")
        except ImapDiagnosisError as exc:
            steps = exc.steps or steps
            if exc.stage == "folder":
                _imap_step(steps, "Mailbox opened", False, "Folder failed")
            last_error = str(exc)
            fix_hint = exc.fix_hint or _imap_fix_hint(exc.stage, exc)
        except Exception as exc:
            last_error = "IMAP test failed safely."
            fix_hint = _imap_fix_hint("login", exc)
            if not steps:
                _imap_step(steps, "Gmail login", False, "Login rejected or connection failed")
        finally:
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass
    if method is not None:
        method.imap_status = "connected" if ok else "error"
        method.imap_last_checked_at = models.now()
        method.imap_last_error = "" if ok else (last_error or "IMAP test failed")
        db.commit()
    lines = [("✅ IMAP connected successfully." if ok else "❌ IMAP test failed.")]
    for step in steps:
        lines.append(f"{'✓' if step['ok'] else '✗'} {step['name']}"
                     + (f" — {step['detail']}" if step.get("detail") else ""))
    if fix_hint:
        lines.append(f"Fix: {fix_hint}")
    return {"ok": ok, "message": "\n".join(lines), "steps": steps,
            "folder": folder, "recent_checked": checked,
            "fampay_emails_found": fampay_found,
            "credit_emails_found": credit_found,
            "last_error": last_error, "fix_hint": fix_hint}


def test_builtin_imap(db, method):
    """Safe IMAP login test. Returns (ok, safe step-by-step message)."""
    diagnosis = diagnose_builtin_imap(db, method)
    return diagnosis["ok"], diagnosis["message"]


def _builtin_pending_count(db) -> int:
    return (db.query(models.Deposit).filter_by(
        method="builtin_fampay", status="pending").count()
        + db.query(models.Order).filter(
            models.Order.payment_provider == BUILTIN_PROVIDER,
            models.Order.status.in_(("pending", "paid_claimed"))).count()
        + db.query(models.PaymentLink).filter_by(
            gateway_type="builtin_fampay", status="pending").count())


def poll_builtin_imap(db, method=None, force=False):
    """Check recent FamPay emails once. Single-runner callers only."""
    method = method or get_builtin_method(db)
    result = {"ok": True, "checked": 0, "pending": 0, "matched": 0,
              "credited": 0, "delivered": 0, "unmatched": 0, "ambiguous": 0,
              "duplicates": 0, "fampay_found": 0, "folder": "",
              "search_mode": "", "error": "", "fix_hint": "", "message": ""}
    if not builtin_configured(method):
        result.update({"ok": False, "error": "Built-in FamPay is not fully configured",
                       "fix_hint": _imap_fix_hint("config")})
        result["message"] = result["error"] + ". " + result["fix_hint"]
        return result
    result["pending"] = _builtin_pending_count(db)
    interval = max(5, int(method.auto_check_interval_seconds or 15))
    last = _aware(method.imap_last_checked_at)
    if not force and last and (models.now() - last).total_seconds() < interval:
        result["message"] = "IMAP check skipped: auto-check interval not reached."
        return result
    if not result["pending"] and not force:
        result["message"] = "No pending Built-in FamPay payment to match."
        return result
    conn = None
    try:
        conn = _imap_connect(method, timeout=20)
        folder = _select_imap_folder(conn, method)
        result["folder"] = folder
        if folder != normalize_imap_folder(method.imap_folder):
            method.imap_folder = folder
            preservation.snapshot_builtin_fampay(
                db, method, desired_state="active" if method.active else "inactive")
            db.commit()
        uids, mode = _imap_search_uids(conn, method, days=3)
        result["search_mode"] = mode
        rows = _fetch_imap_messages(conn, method, uids, limit=50)
        result["checked"] = len(rows)
        result["fampay_found"] = sum(1 for row in rows if row["is_fampay"])
        for row in rows:
            parsed = row["parsed"]
            if not parsed:
                continue
            dedupe = row["message_id"] or hashlib.sha256(
                f"{method.gmail_address}|{folder}|{row['uid']}|"
                f"{row['email_at']}|{parsed['amount_paise']}|{parsed['utr']}".encode()
            ).hexdigest()
            outcome = process_builtin_email(
                db, method, parsed, dedupe[:300], row["email_at"])
            outcome_result = outcome.get("result") or ""
            if outcome_result == "matched":
                result["matched"] += 1
                result["credited"] += 1 if outcome.get("credited") else 0
                result["delivered"] += 1 if outcome.get("delivered") else 0
            elif outcome_result == "ambiguous":
                result["ambiguous"] += 1
                result["unmatched"] += 1
            elif outcome_result.startswith("duplicate"):
                result["duplicates"] += 1
            else:
                result["unmatched"] += 1
    except ImapDiagnosisError as exc:
        db.rollback()
        method = db.get(models.PaymentMethod, method.id) if method else None
        result.update({"ok": False, "error": str(exc),
                       "fix_hint": exc.fix_hint or _imap_fix_hint(exc.stage, exc)})
        if method:
            method.imap_status = "error"
            method.imap_last_checked_at = models.now()
            method.imap_last_error = result["error"]
            db.commit()
        log(db, "builtin_gateway_imap_failed", exc.stage or type(exc).__name__)
        db.commit()
        result["message"] = f"{result['error']} Fix: {result['fix_hint']}"
        return result
    except Exception as exc:
        db.rollback()
        method = db.get(models.PaymentMethod, method.id) if method else None
        result.update({"ok": False, "error": "IMAP check failed safely.",
                       "fix_hint": _imap_fix_hint("login", exc)})
        if method:
            method.imap_status = "error"
            method.imap_last_checked_at = models.now()
            method.imap_last_error = result["error"]
            db.commit()
        log(db, "builtin_gateway_imap_failed", type(exc).__name__)
        db.commit()
        result["message"] = f"{result['error']} Fix: {result['fix_hint']}"
        return result
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass
    method.imap_status = "connected"
    method.imap_last_checked_at = models.now()
    method.imap_last_error = ""
    db.commit()
    result["pending_after"] = _builtin_pending_count(db)
    if result["matched"]:
        result["message"] = (f"IMAP check complete: {result['matched']} payment(s) "
                             "matched and marked SUCCESS.")
    elif result["fampay_found"] == 0:
        result["fix_hint"] = ("No recent FamPay email found. Check FamPay-linked Gmail, "
                              "email alerts, Gmail filters, and folder INBOX / "
                              "[Gmail]/All Mail.")
        result["message"] = "IMAP connected, but no recent FamPay email was found. " + result["fix_hint"]
    elif result["unmatched"]:
        result["fix_hint"] = ("FamPay credit email found but exact payable amount/time "
                              "did not match one pending payment. Pay the exact unique "
                              "amount shown and generate a fresh link if expired.")
        result["message"] = "IMAP connected; credit email did not match a pending payment. " + result["fix_hint"]
    else:
        result["message"] = "IMAP connected. No new matching FamPay credit email yet."
    return result


def check_builtin_imap_now(db, method=None):
    method = method or get_builtin_method(db)
    pending_before = _builtin_pending_count(db)
    result = poll_builtin_imap(db, method=method, force=True)
    result["pending_before"] = pending_before
    result["pending_after"] = _builtin_pending_count(db)
    result["pending"] = pending_before
    return result



def check_builtin_payment(db, order):
    outcome = poll_builtin_imap(db, force=True)
    db.refresh(order)
    delivered = order.status == "delivered"
    return {"ok": True, "delivered": delivered, "duplicate": delivered,
            "review": False, "reason": "success" if delivered else "pending",
            "provider_status": order.provider_status or "pending",
            "payment": None, "poll": outcome}


def check_builtin_deposit(db, deposit):
    outcome = poll_builtin_imap(db, force=True)
    db.refresh(deposit)
    credited = deposit.status == "approved"
    return {"ok": True, "credited": credited, "duplicate": credited,
            "review": False, "reason": "success" if credited else "pending",
            "provider_status": deposit.provider_status or "pending",
            "payment": None, "deposit": deposit, "poll": outcome}


def auto_confirm_builtin_payments(db, limit=10):
    outcome = poll_builtin_imap(db)
    return {"checked_deposits": outcome["checked"], "checked_orders": 0,
            "checked_payment_links": outcome.get("pending", 0),
            "credited": outcome["credited"], "delivered": outcome["delivered"]}


def expire_builtin_orders(db, now=None, grace_minutes=15):
    now = now or models.now()
    cutoff = now - dt.timedelta(minutes=grace_minutes)
    rows = (db.query(models.Order)
            .filter(models.Order.payment_provider == BUILTIN_PROVIDER,
                    models.Order.status == "pending",
                    models.Order.provider_expires_at.isnot(None),
                    models.Order.provider_expires_at < cutoff).all())
    released = 0
    for order in rows:
        order.provider_status = "expired"
        payment = db.query(models.Payment).filter_by(
            provider=BUILTIN_PROVIDER, provider_order_id=order.provider_order_id,
            status="pending").first()
        if payment:
            payment.status = "failed"
        log(db, "builtin_gateway_order_expired",
            f"Order #{order.id} payment expired; key released")
        db.commit()
        if reject_order(db, order.id, notify=True):
            released += 1
    try:
        expire_deposits(db, now=now)
    except Exception:
        db.rollback()
    return released


# ---------- Payment links (public /pay/{token} pages) ----------

def resolve_public_base_url(db, explicit="", method=None, request_base="") -> str:
    """Admin value > gateway saved value > store dashboard > Render/env >
    current HTTPS request origin. Invalid saved candidates are skipped;
    an explicitly typed invalid value is reported to admin."""
    explicit = str(explicit or "").strip()
    if explicit:
        parsed = urlparse(validate_public_base_url(explicit))
        return f"{parsed.scheme}://{parsed.netloc}"
    candidates = []
    if method is not None:
        candidates.append(getattr(method, "public_base_url", "") or "")
    try:
        settings = db.get(models.StoreSettings, 1)
        if settings:
            candidates.append(settings.dashboard_url or "")
    except Exception:
        pass
    candidates += [config.PUBLIC_BASE_URL, config.RENDER_EXTERNAL_URL,
                   config.ENV_FAMGATEWAY_PUBLIC_BASE_URL,
                   config.ENV_KALAM_PAY_PUBLIC_BASE_URL, request_base or ""]
    # Also reuse any saved gateway public URL (same Bot Control Center domain).
    try:
        for row in db.query(models.PaymentMethod).filter(
                models.PaymentMethod.method_type.in_(GATEWAY_TYPES)).all():
            candidates.append(row.public_base_url or "")
    except Exception:
        pass
    for candidate in candidates:
        candidate = str(candidate or "").strip()
        if not candidate:
            continue
        try:
            parsed = urlparse(validate_public_base_url(candidate))
            return f"{parsed.scheme}://{parsed.netloc}"
        except ValueError:
            continue
    return ""


def payment_link_url(link) -> str:
    base = (getattr(link, "public_base_url", "") or "").rstrip("/")
    return f"{base}/pay/{link.token}" if base and link.token else f"/pay/{link.token}"


def _gateway_provider_name(gateway_type: str) -> str:
    return {"famgateway": "FamGateway", "kalam_pay": "Kalam Pay Gateway",
            "builtin_fampay": BUILTIN_PROVIDER}.get(gateway_type, gateway_type)


def _link_display_status(link, now=None) -> str:
    now = now or models.now()
    if link.status == "pending" and link.expires_at and _aware(link.expires_at) <= now:
        return "expired"
    return link.status or "pending"


def _sync_payment_link_from_linked(db, link):
    """View-links for bot orders/deposits mirror the linked payment."""
    if not link or link.status == "success":
        return link
    paid = False
    if link.deposit_id:
        dep = db.get(models.Deposit, link.deposit_id)
        paid = bool(dep and dep.status == "approved")
    if not paid and link.order_id:
        order = db.get(models.Order, link.order_id)
        paid = bool(order and (order.status == "delivered"
                               or order.provider_status == "success"
                               or order.payment_confirmed_at))
    if not paid and link.provider_order_id:
        paid = bool(db.query(models.Payment).filter_by(
            provider_order_id=link.provider_order_id, status="successful").first())
    if paid:
        link.status = "success"
        link.provider_status = "success"
        link.paid_at = link.paid_at or models.now()
        payment = db.query(models.Payment).filter_by(
            provider_order_id=link.provider_order_id, status="successful").first()
        if payment and not payment.payment_link_id:
            payment.payment_link_id = link.id
        if payment:
            link.utr = link.utr or payment.utr or ""
            link.payer_name = link.payer_name or payment.sender_name or ""
        db.commit()
        db.refresh(link)
    return link


def _fulfil_linked_payment_link(db, link):
    credited = delivered = review = False
    duplicate = False
    if link.deposit_id:
        dep = db.get(models.Deposit, link.deposit_id)
        if dep is not None and dep.status == "pending":
            outcome = approve_deposit(db, dep.id, reviewer=link.gateway_type)
            credited = bool(outcome.get("credited"))
            duplicate = bool(outcome.get("duplicate"))
        elif dep is not None:
            duplicate = dep.status == "approved"
    if link.order_id:
        order = db.get(models.Order, link.order_id)
        if order is not None and order.status != "delivered" \
                and order.fulfilment_status == "awaiting_payment":
            outcome = fulfil_paid_order(db, order.id)
            delivered = bool(outcome.get("delivered"))
            review = bool(outcome.get("review"))
            duplicate = duplicate or bool(outcome.get("duplicate"))
        elif order is not None:
            duplicate = order.status == "delivered"
    return credited, delivered, review, duplicate


def _mark_payment_link_success(db, link, paid_paise, utr="", payer_name="",
                               raw_payload="", notify=True):
    """Idempotent SUCCESS once; linked wallet/order fulfilment also once."""
    if link is None:
        return {"ok": True, "duplicate": False, "credited": False,
                "delivered": False, "review": True, "reason": "link_not_found"}
    if int(paid_paise or 0) != int(link.payable_amount_paise or 0):
        return {"ok": True, "duplicate": False, "credited": False,
                "delivered": False, "review": True, "reason": "amount_mismatch",
                "payment_link": link}
    if link.status == "cancelled":
        return {"ok": True, "duplicate": False, "credited": False,
                "delivered": False, "review": True, "reason": "link_cancelled",
                "payment_link": link}
    already = link.status == "success"
    provider = link.provider or _gateway_provider_name(link.gateway_type)
    txn_id = f"{link.gateway_type}:{link.provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None and link.provider_order_id:
        payment = db.query(models.Payment).filter_by(
            provider=provider, provider_order_id=link.provider_order_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.payment_link_id = link.id
    payment.order_id = link.order_id or payment.order_id
    payment.deposit_id = link.deposit_id or payment.deposit_id
    payment.method_id = link.method_id or payment.method_id
    payment.amount = int(paid_paise) / 100
    payment.amount_paise = int(paid_paise)
    payment.status = "successful"
    payment.provider = provider
    payment.provider_order_id = link.provider_order_id
    payment.utr = (utr or link.utr or "")[:100]
    payment.sender_name = str(payer_name or link.payer_name or "")[:300]
    if raw_payload:
        payment.raw_payload = raw_payload[:4000]
    link.status = "success"
    link.provider_status = "success"
    link.utr = payment.utr
    link.payer_name = payment.sender_name
    link.paid_at = link.paid_at or models.now()
    if link.deposit_id:
        dep = db.get(models.Deposit, link.deposit_id)
        if dep:
            dep.provider_status = "success"
            if payment.utr:
                dep.reference = payment.utr
    if link.order_id:
        order = db.get(models.Order, link.order_id)
        if order:
            order.provider_status = "success"
            order.payment_confirmed_at = order.payment_confirmed_at or models.now()
            order.payment_source = order.payment_source or link.gateway_type
    if not already:
        log(db, "payment_link_success",
            f"Payment link #{link.id} {link.purpose or 'Payment'} "
            f"₹{int(paid_paise)/100:.2f} UTR {payment.utr or '-'}")
    db.commit()
    db.refresh(link)
    db.refresh(payment)
    credited, delivered, review, fulfil_duplicate = _fulfil_linked_payment_link(db, link)
    if notify and not already:
        notify_admin_alert(
            db, f"✅ Payment Link SUCCESS: {link.purpose or 'Payment'} "
                f"₹{int(paid_paise)/100:.2f}"
                + (f" from {link.customer_name}" if link.customer_name else "")
                + ".")
        if link.telegram_user_id and not link.order_id and not link.deposit_id:
            user = db.get(models.BotUser, link.telegram_user_id)
            if user:
                notify_user(db, user.telegram_id,
                            f"✅ Payment SUCCESS: {link.purpose or 'Payment'} "
                            f"₹{int(paid_paise)/100:.2f}. Thank you!")
    return {"ok": True, "duplicate": bool(already or fulfil_duplicate),
            "credited": credited, "delivered": delivered, "review": review,
            "reason": "already_processed" if already else "success",
            "payment": payment, "payment_link": link}


def _process_external_payment_link(db, method, link, payload, raw_payload=""):
    if link.gateway_type == "kalam_pay":
        paid_paise = _paise(payload.get("payable_amount", payload.get("amount")))
    else:
        paid_paise = _paise(payload.get("amount"))
    if paid_paise is None or paid_paise != int(link.payable_amount_paise or 0):
        return {"ok": True, "duplicate": False, "credited": False,
                "delivered": False, "review": True, "reason": "amount_mismatch",
                "payment_link": link}
    return _mark_payment_link_success(
        db, link, paid_paise, utr=str(payload.get("utr") or "").strip(),
        payer_name=str(payload.get("sender_name") or payload.get("payer_name") or ""),
        raw_payload=raw_payload)


def create_payment_link(db, amount_paise, purpose="Payment", customer_name="",
                        expiry_minutes=15, gateway_type="builtin_fampay",
                        public_base_url="", request_base="",
                        telegram_user_id=None, telegram_id=None,
                        order_id=None, deposit_id=None):
    gateway_type = str(gateway_type or "builtin_fampay").strip().lower()
    if gateway_type in ("primary", "selected", "default"):
        gateway_type = primary_gateway(db)
    if gateway_type not in GATEWAY_TYPES:
        raise ValueError("Choose Built-in FamPay, FamGateway, or Kalam Pay")
    amount_paise = int(amount_paise or 0)
    if amount_paise <= 0:
        raise ValueError("Amount must be greater than zero")
    expiry_minutes = max(1, min(int(expiry_minutes or 15), 1440))
    purpose = " ".join(str(purpose or "Payment").split())[:300] or "Payment"
    customer_name = " ".join(str(customer_name or "").split())[:200]
    order = db.get(models.Order, order_id) if order_id else None
    deposit = db.get(models.Deposit, deposit_id) if deposit_id else None
    if order_id and order is None:
        raise ValueError("Linked order not found")
    if deposit_id and deposit is None:
        raise ValueError("Linked deposit not found")
    bot_user = None
    if telegram_user_id:
        bot_user = db.get(models.BotUser, int(telegram_user_id))
    if bot_user is None and telegram_id:
        bot_user = db.query(models.BotUser).filter_by(
            telegram_id=int(telegram_id)).first()
    if order is not None and bot_user is None:
        bot_user = db.query(models.BotUser).filter_by(
            telegram_id=order.telegram_user_id).first()
    if deposit is not None and bot_user is None:
        bot_user = db.query(models.BotUser).filter_by(
            telegram_id=deposit.telegram_user_id).first()
    method = gateway_method(db, gateway_type)
    configured = (builtin_configured(method) if gateway_type == "builtin_fampay"
                  else kalam_pay_configured(method) if gateway_type == "kalam_pay"
                  else famgateway_configured(method))
    if not configured:
        labels = {"builtin_fampay": "Built-in FamPay Gateway",
                  "famgateway": "FamGateway", "kalam_pay": "Kalam Pay"}
        raise ValueError(f"{labels[gateway_type]} is not fully configured yet")
    base_url = resolve_public_base_url(db, public_base_url, method, request_base)
    if not base_url:
        raise ValueError(
            "Public Base URL is not known yet. Enter your Bot Control Center "
            "HTTPS URL in the payment-link form (example: https://your-app.onrender.com)")
    if public_base_url and method is not None \
            and (method.public_base_url or "") != base_url:
        # Admin explicitly edited the public URL: save it additively and
        # refresh preservation snapshot; secrets/settings are untouched.
        method.public_base_url = base_url
        if gateway_type == "builtin_fampay":
            preservation.snapshot_builtin_fampay(db, method, desired_state="active")
        elif gateway_type == "kalam_pay":
            preservation.snapshot_kalam_pay(db, method, desired_state="active")
        else:
            preservation.snapshot_famgateway(db, method, desired_state="active")
        db.commit()
    token = secrets.token_urlsafe(32)
    now = models.now()
    link = models.PaymentLink(
        token=token, gateway_type=gateway_type, method_id=method.id,
        purpose=purpose, customer_name=customer_name,
        amount_paise=amount_paise, payable_amount_paise=amount_paise,
        status="pending", provider=_gateway_provider_name(gateway_type),
        provider_status="pending", public_base_url=base_url,
        telegram_user_id=bot_user.id if bot_user else None,
        order_id=order.id if order else None,
        deposit_id=deposit.id if deposit else None,
        expires_at=now + dt.timedelta(minutes=expiry_minutes))
    db.add(link)
    db.flush()
    try:
        if gateway_type == "builtin_fampay":
            payable = _builtin_payable_paise(db, method, amount_paise)
            link.payable_amount_paise = payable
            link.provider_order_id = f"builtin-link-{link.id}-{uuid.uuid4().hex[:12]}"
            link.provider_upi_intent = builtin_upi_intent(method, payable, purpose)
        elif gateway_type == "famgateway":
            data = famgateway.create_order(
                famgateway_api_key(method), amount=amount_paise / 100,
                customer_name=customer_name,
                webhook_url=f"{base_url}/api/webhooks/famgateway",
                redirect_url=f"{base_url}/pay/{token}")
            provider_order_id = str(data.get("order_id") or "").strip()
            checkout_url = _provider_url(data.get("checkout_url") or "")
            if not provider_order_id or not checkout_url:
                raise famgateway.FamGatewayError(
                    "FamGateway returned an incomplete checkout session")
            payable = _paise(data.get("payable_amount", amount_paise / 100))
            if payable is None or payable - amount_paise not in (0, 1):
                raise famgateway.FamGatewayError(
                    "FamGateway returned an unexpected payable amount")
            link.provider_order_id = provider_order_id
            link.provider_checkout_url = checkout_url
            link.provider_qr_url = _provider_url(data.get("qr_url") or "")
            upi_intent = str(data.get("upi_intent") or "").strip()
            link.provider_upi_intent = upi_intent if upi_intent.startswith("upi://") else ""
            link.payable_amount_paise = payable
            provider_expiry = _parse_provider_expiry(data)
            if provider_expiry and _aware(provider_expiry) < _aware(link.expires_at):
                link.expires_at = provider_expiry
        else:
            gateway_base = validate_public_base_url(method.gateway_base_url)
            data = kalam_pay.create_order(
                gateway_base, kalam_pay_api_key(method),
                amount=amount_paise / 100, customer_name=customer_name,
                webhook_url=f"{base_url}/api/webhooks/kalam-pay",
                redirect_url=f"{base_url}/pay/{token}",
                reference=f"payment-link:{link.id}",
                idempotency_key=f"payment-link:{link.id}")
            provider_order_id = str(data.get("order_id") or "").strip()
            checkout_url = _kalam_url(data.get("payment_url"), gateway_base)
            if not provider_order_id or not checkout_url:
                raise kalam_pay.KalamPayError(
                    "Kalam Pay returned an incomplete checkout session")
            payable = _paise(data.get("payable_amount"))
            if payable is None or not (1 <= payable - amount_paise <= 99):
                raise kalam_pay.KalamPayError(
                    "Kalam Pay returned an unexpected payable amount")
            link.provider_order_id = provider_order_id
            link.provider_checkout_url = checkout_url
            link.provider_qr_url = _kalam_url(data.get("qr_code_url"), gateway_base)
            upi_intent = str(data.get("upi_intent") or "").strip()
            link.provider_upi_intent = upi_intent if upi_intent.startswith("upi://") else ""
            link.payable_amount_paise = payable
            provider_expiry = _parse_provider_expiry(data)
            if provider_expiry and _aware(provider_expiry) < _aware(link.expires_at):
                link.expires_at = provider_expiry
        payment = models.Payment(
            transaction_id=f"{gateway_type}:{link.provider_order_id}",
            payment_link_id=link.id, order_id=link.order_id,
            deposit_id=link.deposit_id, method_id=method.id,
            amount=link.payable_amount_paise / 100,
            amount_paise=link.payable_amount_paise, status="pending",
            provider=link.provider, provider_order_id=link.provider_order_id)
        db.add(payment)
        log(db, "payment_link_created",
            f"Payment link #{link.id} {purpose} ₹{amount_paise/100:.2f} "
            f"via {gateway_type}")
        db.commit()
        db.refresh(link)
        return link
    except Exception:
        db.rollback()
        raise


def ensure_payment_link_for_order(db, order, public_base_url="", request_base=""):
    if order is None or not order.provider_order_id:
        return None
    provider_gateway = {"FamGateway": "famgateway",
                        "Kalam Pay Gateway": "kalam_pay",
                        BUILTIN_PROVIDER: "builtin_fampay"}
    gateway_type = provider_gateway.get(order.payment_provider or "")
    if not gateway_type:
        return None
    method = gateway_method(db, gateway_type)
    base_url = resolve_public_base_url(db, public_base_url, method, request_base)
    if not base_url:
        return None
    existing = (db.query(models.PaymentLink)
                .filter_by(order_id=order.id,
                           provider_order_id=order.provider_order_id)
                .order_by(models.PaymentLink.id.desc()).first())
    if existing:
        if not existing.public_base_url:
            existing.public_base_url = base_url
            db.commit()
        return _sync_payment_link_from_linked(db, existing)
    bot_user = db.query(models.BotUser).filter_by(
        telegram_id=order.telegram_user_id).first()
    payable = _paise(order.provider_payable_amount) or int(
        order.amount_paise or to_paise(order.amount))
    link = models.PaymentLink(
        token=secrets.token_urlsafe(32), gateway_type=gateway_type,
        method_id=method.id if method else None,
        purpose=f"Order #{order.id}", customer_name=order.username or "",
        amount_paise=int(order.amount_paise or to_paise(order.amount)),
        payable_amount_paise=payable, status="pending",
        provider=order.payment_provider, provider_order_id=order.provider_order_id,
        provider_checkout_url=order.provider_checkout_url or "",
        provider_qr_url=order.provider_qr_url or "",
        provider_upi_intent=order.provider_upi_intent or "",
        provider_status=order.provider_status or "pending",
        public_base_url=base_url,
        telegram_user_id=bot_user.id if bot_user else None,
        order_id=order.id, expires_at=order.provider_expires_at)
    db.add(link)
    db.flush()
    payment = db.query(models.Payment).filter_by(
        provider_order_id=order.provider_order_id).first()
    if payment and not payment.payment_link_id:
        payment.payment_link_id = link.id
    db.commit()
    db.refresh(link)
    return link


def ensure_payment_link_for_deposit(db, deposit, public_base_url="", request_base=""):
    if deposit is None or not deposit.provider_order_id:
        return None
    gateway_type = deposit.method if deposit.method in GATEWAY_TYPES else ""
    if not gateway_type:
        return None
    method = gateway_method(db, gateway_type)
    base_url = resolve_public_base_url(db, public_base_url, method, request_base)
    if not base_url:
        return None
    existing = (db.query(models.PaymentLink)
                .filter_by(deposit_id=deposit.id,
                           provider_order_id=deposit.provider_order_id)
                .order_by(models.PaymentLink.id.desc()).first())
    if existing:
        if not existing.public_base_url:
            existing.public_base_url = base_url
            db.commit()
        return _sync_payment_link_from_linked(db, existing)
    bot_user = db.query(models.BotUser).filter_by(
        telegram_id=deposit.telegram_user_id).first()
    payable = _paise(deposit.provider_payable_amount) or int(deposit.amount_paise)
    link = models.PaymentLink(
        token=secrets.token_urlsafe(32), gateway_type=gateway_type,
        method_id=method.id if method else None,
        purpose="Add Balance", customer_name=deposit.username or "",
        amount_paise=int(deposit.amount_paise), payable_amount_paise=payable,
        status="pending", provider=_gateway_provider_name(gateway_type),
        provider_order_id=deposit.provider_order_id,
        provider_checkout_url=deposit.provider_checkout_url or "",
        provider_qr_url=deposit.provider_qr_url or "",
        provider_upi_intent=deposit.provider_upi_intent or "",
        provider_status=deposit.provider_status or "pending",
        public_base_url=base_url,
        telegram_user_id=bot_user.id if bot_user else None,
        deposit_id=deposit.id, expires_at=deposit.expires_at)
    db.add(link)
    db.flush()
    payment = db.query(models.Payment).filter_by(
        provider_order_id=deposit.provider_order_id).first()
    if payment and not payment.payment_link_id:
        payment.payment_link_id = link.id
    db.commit()
    db.refresh(link)
    return link


def expire_payment_links(db, now=None, grace_minutes=15) -> int:
    now = now or models.now()
    cutoff = now - dt.timedelta(minutes=grace_minutes)
    rows = (db.query(models.PaymentLink)
            .filter(models.PaymentLink.status == "pending",
                    models.PaymentLink.expires_at.isnot(None),
                    models.PaymentLink.expires_at < cutoff).all())
    for link in rows:
        _sync_payment_link_from_linked(db, link)
        if link.status != "pending":
            continue
        link.status = "expired"
        link.provider_status = "expired"
        payment = db.query(models.Payment).filter_by(
            payment_link_id=link.id, status="pending").first()
        if payment:
            payment.status = "failed"
        log(db, "payment_link_expired", f"Payment link #{link.id} expired")
    if rows:
        db.commit()
    return len(rows)


def cancel_payment_link(db, link):
    _sync_payment_link_from_linked(db, link)
    if link.status != "pending":
        raise ValueError(f"Only a pending payment link can be cancelled (current: {link.status})")
    link.status = "cancelled"
    link.provider_status = "cancelled"
    link.cancelled_at = models.now()
    payment = db.query(models.Payment).filter_by(
        payment_link_id=link.id, status="pending").first()
    if payment:
        payment.status = "failed"
    log(db, "payment_link_cancelled", f"Payment link #{link.id} cancelled by admin")
    db.commit()
    db.refresh(link)
    return link


def check_payment_link(db, link, force=False):
    """Safe status check. Public polling is throttled inside here too."""
    _sync_payment_link_from_linked(db, link)
    if link.status != "pending":
        return {"ok": True, "status": _link_display_status(link),
                "payment_link": link}
    now = models.now()
    last = _aware(link.last_checked_at)
    if not force and last and (now - last).total_seconds() < 12:
        return {"ok": True, "status": _link_display_status(link),
                "payment_link": link, "throttled": True}
    link.last_checked_at = now
    db.commit()
    try:
        if link.gateway_type == "builtin_fampay":
            poll_builtin_imap(db, force=True)
            db.refresh(link)
            _sync_payment_link_from_linked(db, link)
        elif link.gateway_type == "famgateway":
            method = get_famgateway_method(db)
            if famgateway_configured(method) and link.provider_order_id:
                result = famgateway.verify_order(
                    famgateway_api_key(method), link.provider_order_id)
                status = str(result.get("status") or "").strip().lower()
                link.provider_status = status or link.provider_status
                db.commit()
                if status == "success":
                    payload = dict(result)
                    payload.setdefault("order_id", link.provider_order_id)
                    payload.setdefault("event", "payment.success")
                    process_famgateway_payment(db, method, payload)
                    db.refresh(link)
        elif link.gateway_type == "kalam_pay":
            method = get_kalam_pay_method(db)
            if kalam_pay_configured(method) and link.provider_order_id:
                result = kalam_pay.get_order(
                    validate_public_base_url(method.gateway_base_url),
                    kalam_pay_api_key(method), link.provider_order_id)
                status = str(result.get("status") or "").strip().lower()
                link.provider_status = status or link.provider_status
                db.commit()
                if status == "success":
                    payload = dict(result)
                    payload.setdefault("order_id", link.provider_order_id)
                    payload.setdefault("event", "payment.success")
                    process_kalam_pay_payment(db, method, payload)
                    db.refresh(link)
    except Exception as exc:
        db.rollback()
        link = db.get(models.PaymentLink, link.id)
        return {"ok": False, "status": _link_display_status(link),
                "payment_link": link, "check_error": type(exc).__name__}
    return {"ok": True, "status": _link_display_status(link),
            "payment_link": link}


def payment_link_out(db, link, admin=False) -> dict:
    _sync_payment_link_from_linked(db, link)
    status = _link_display_status(link)
    expires = _aware(link.expires_at)
    seconds = max(0, int((expires - models.now()).total_seconds())) if expires else 0
    qr_url = link.provider_qr_url or ""
    if status == "pending" and not qr_url and link.provider_upi_intent:
        try:
            import base64
            import segno
            buf = io.BytesIO()
            segno.make(link.provider_upi_intent, error="m").save(
                buf, kind="png", scale=8, border=2)
            qr_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        except Exception:
            qr_url = ""
    out = {
        "purpose": link.purpose or "Payment",
        "customer_name": link.customer_name or "",
        "amount_paise": int(link.amount_paise or 0),
        "payable_amount_paise": int(link.payable_amount_paise or 0),
        "amount": int(link.amount_paise or 0) / 100,
        "payable_amount": int(link.payable_amount_paise or 0) / 100,
        "currency": link.currency or "INR",
        "status": status,
        # Internal status stays "success" for compatibility; customers
        # see the clear PAID state on the payment page.
        "status_label": "PAID" if status == "success" else status.upper(),
        "display_status": "paid" if status == "success" else status,
        "reference": "GW-" + str(link.token or "")[-8:].upper(),
        "gateway_type": link.gateway_type,
        "gateway_label": GATEWAY_LABELS.get(link.gateway_type, link.gateway_type),
        "qr_url": qr_url if status == "pending" else "",
        "pay_url": (link.provider_checkout_url or link.provider_upi_intent or "")
                   if status == "pending" else "",
        "upi_intent": link.provider_upi_intent or "" if status == "pending" else "",
        "expires_at": expires.isoformat() if expires else None,
        "seconds_remaining": seconds if status == "pending" else 0,
        "created_at": _aware(link.created_at).isoformat() if link.created_at else None,
        "paid_at": _aware(link.paid_at).isoformat() if link.paid_at else None,
    }
    if admin:
        out.update({
            "id": link.id, "token": link.token, "url": payment_link_url(link),
            "public_base_url": link.public_base_url or "",
            "provider_order_id": link.provider_order_id or "",
            "provider_status": link.provider_status or "",
            "order_id": link.order_id, "deposit_id": link.deposit_id,
            "telegram_user_id": link.telegram_user_id,
            "utr": link.utr or "", "payer_name": link.payer_name or "",
        })
    return out


# ---------- gateway dispatch (primary choice) ----------

def start_gateway_payment(db, order, customer_name=""):
    if primary_gateway(db) == "builtin_fampay":
        return start_builtin_payment(db, order, customer_name=customer_name)
    if primary_gateway(db) == "kalam_pay":
        return start_kalam_pay_payment(db, order, customer_name=customer_name)
    return start_famgateway_payment(db, order, customer_name=customer_name)


def check_gateway_payment(db, order):
    if order is not None and order.payment_provider == BUILTIN_PROVIDER:
        return check_builtin_payment(db, order)
    if order is not None and order.payment_provider == "Kalam Pay Gateway":
        return check_kalam_pay_payment(db, order)
    return check_famgateway_payment(db, order)


def auto_confirm_gateway_payments(db, limit=10):
    fam = auto_confirm_famgateway_payments(db, limit=limit)
    kalam = auto_confirm_kalam_pay_payments(db, limit=limit)
    builtin = auto_confirm_builtin_payments(db, limit=limit)
    return {k: fam.get(k, 0) + kalam.get(k, 0) + builtin.get(k, 0) for k in fam}


def expire_gateway_orders(db, now=None):
    total = (expire_famgateway_orders(db, now=now)
             + expire_kalam_pay_orders(db, now=now)
             + expire_builtin_orders(db, now=now))
    try:
        expire_payment_links(db, now=now)
    except Exception:
        db.rollback()
    return total


# ---------- Bot Control Center: money, settings, plans, wallet ----------
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DEVICE_TYPES = ("all", "android_non_root", "android_root", "ios", "custom")
DEVICE_LABELS = {
    "all": "All Devices",
    "android_non_root": "Android Non-Root",
    "android_root": "Android Root",
    "ios": "iOS",
    "custom": "Custom",
}


def to_paise(value) -> int:
    """INR (float/str/Decimal) -> integer paise, half-up."""
    try:
        return int((Decimal(str(value)) * 100).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError, TypeError):
        return 0


def rupees(paise) -> str:
    return f"₹{(int(paise or 0)) / 100:.2f}"


def mask_telegram_id(telegram_id) -> str:
    text = str(telegram_id or "")
    if len(text) <= 4:
        return "••" + text[-2:] if text else "••"
    return f"{text[:2]}•••{text[-2:]}"


def mask_key_preview(key_value: str) -> str:
    value = (key_value or "").strip()
    if not value:
        return ""
    if len(value) <= 8:
        return "••••"
    return f"{value[:4]}••••{value[-4:]}"


def get_store_settings(db) -> models.StoreSettings:
    settings = db.get(models.StoreSettings, 1)
    if settings is None:
        settings = models.StoreSettings(id=1, shop_name=config.SHOP_NAME)
        db.add(settings)
        db.commit()
        db.refresh(settings)
    return settings


def shop_name(db) -> str:
    try:
        return (get_store_settings(db).shop_name or config.SHOP_NAME).strip() \
            or config.SHOP_NAME
    except Exception:
        return config.SHOP_NAME


def bot_username(db) -> str:
    conn = get_connection(db)
    return (conn.bot_username or "").lstrip("@") or config.BOT_USERNAME


def bot_link(db, payload: str = "") -> str:
    base = f"https://t.me/{bot_username(db)}"
    return f"{base}?start={payload}" if payload else base


def custom_buttons(settings) -> list:
    try:
        rows = json.loads(settings.custom_buttons or "[]")
    except Exception:
        rows = []
    if not isinstance(rows, list):
        return []
    cleaned = []
    for row in rows:
        if isinstance(row, dict) and row.get("label") and row.get("url"):
            cleaned.append({
                "label": str(row["label"])[:100],
                "url": str(row["url"])[:500],
                "emoji": str(row.get("emoji") or "")[:20],
                "order": int(row.get("order") or 0),
                "enabled": bool(row.get("enabled", True)),
            })
    return sorted(cleaned, key=lambda r: (r["order"], r["label"]))


def store_settings_dict(db, settings=None) -> dict:
    s = settings or get_store_settings(db)
    return {
        "shop_name": s.shop_name or config.SHOP_NAME,
        "tagline": s.tagline or "",
        "support_username": s.support_username or "",
        "update_channel_link": s.update_channel_link or "",
        "how_to_use_link": s.how_to_use_link or "",
        "how_to_use_text": s.how_to_use_text or "",
        "dashboard_url": s.dashboard_url or "",
        "private_admin_channel_id": s.private_admin_channel_id or "",
        "public_feedback_channel_id": s.public_feedback_channel_id or "",
        "public_feedback_channel_link": s.public_feedback_channel_link or "",
        "custom_buttons": custom_buttons(s),
        "min_deposit_paise": int(s.min_deposit_paise or 0),
        "max_deposit_paise": int(s.max_deposit_paise or 0),
        "deposit_qr_expiry_minutes": int(s.deposit_qr_expiry_minutes or 15),
        "referral_bonus_paise": int(s.referral_bonus_paise or 0),
        "daily_gift_min_paise": int(s.daily_gift_min_paise or 0),
        "daily_gift_max_paise": int(s.daily_gift_max_paise or 0),
        "spin_cooldown_hours": int(s.spin_cooldown_hours or 24),
        "primary_gateway": (s.primary_gateway if s.primary_gateway in GATEWAY_TYPES else "famgateway"),
        "bot_username": bot_username(db),
    }


def _validate_url(value, field, allow_tme=True):
    value = (value or "").strip()
    if not value:
        return ""
    parsed = urlparse(value)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise ValueError(f"{field} must be a valid http(s) URL")
    if parsed.username or parsed.password:
        raise ValueError(f"{field} must not contain credentials")
    return value


def _validate_channel_id(value, field):
    value = str(value or "").strip()
    if not value:
        return ""
    if re.fullmatch(r"-?\d{5,20}", value) or re.fullmatch(r"@[A-Za-z0-9_]{5,32}", value):
        return value
    raise ValueError(f"{field} must be a numeric Telegram chat/channel ID or @username")


def validate_store_settings(data: dict) -> dict:
    """Validate/normalise a partial store-settings update. Raises ValueError."""
    out = {}
    for field in ("shop_name", "tagline", "how_to_use_text"):
        if data.get(field) is not None:
            out[field] = str(data[field]).strip()[:2000]
    if "shop_name" in out and not out["shop_name"]:
        raise ValueError("Shop name is required")
    if data.get("support_username") is not None:
        username = str(data["support_username"]).strip().lstrip("@")
        if username and not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
            raise ValueError("Support username must be a valid Telegram username")
        out["support_username"] = username
    for field in ("update_channel_link", "how_to_use_link", "dashboard_url",
                  "public_feedback_channel_link"):
        if data.get(field) is not None:
            out[field] = _validate_url(data[field], field)
    for field in ("private_admin_channel_id", "public_feedback_channel_id"):
        if data.get(field) is not None:
            out[field] = _validate_channel_id(data[field], field)
    if data.get("custom_buttons") is not None:
        buttons = data["custom_buttons"]
        if not isinstance(buttons, list) or len(buttons) > 20:
            raise ValueError("Custom buttons must be a list of at most 20 buttons")
        cleaned = []
        for i, row in enumerate(buttons):
            if not isinstance(row, dict):
                raise ValueError("Each custom button must be an object")
            label = str(row.get("label") or "").strip()
            url = _validate_url(row.get("url") or "", "custom button URL")
            if not label or not url:
                raise ValueError("Each custom button needs a label and a URL")
            cleaned.append({
                "label": label[:100], "url": url,
                "emoji": str(row.get("emoji") or "")[:20],
                "order": int(row.get("order") if row.get("order") is not None else i),
                "enabled": bool(row.get("enabled", True)),
            })
        out["custom_buttons"] = json.dumps(cleaned)
    int_fields = {
        "min_deposit_paise": (0, 100_000_000),
        "max_deposit_paise": (0, 100_000_000),
        "deposit_qr_expiry_minutes": (1, 1440),
        "referral_bonus_paise": (0, 10_000_000),
        "daily_gift_min_paise": (0, 10_000_000),
        "daily_gift_max_paise": (0, 10_000_000),
        "spin_cooldown_hours": (1, 24 * 30),
    }
    for field, (low, high) in int_fields.items():
        if data.get(field) is not None:
            try:
                value = int(data[field])
            except (TypeError, ValueError):
                raise ValueError(f"{field} must be a whole number")
            if value < low or value > high:
                raise ValueError(f"{field} must be between {low} and {high}")
            out[field] = value
    # Form-only QR payment: manual gateways are removed. Primary is
    # FamGateway by default and changes only when Kalam explicitly
    # selects Kalam Pay / Built-in FamPay; omitting preserves the choice.
    if data.get("primary_gateway") is not None:
        primary = str(data["primary_gateway"]).strip().lower()
        if primary not in GATEWAY_TYPES:
            raise ValueError("Primary gateway must be FamGateway, Kalam Pay or Built-in FamPay")
        out["primary_gateway"] = primary
    out["binance_enabled"] = False
    out["binance_pay_id"] = ""
    out["binance_usdt_rate"] = None
    out["binance_support"] = ""
    out["paytm_upi_id"] = ""
    out["paytm_instructions"] = ""
    # Cross-field ranges are checked by the caller against merged values.
    return out


def update_store_settings(db, data: dict) -> models.StoreSettings:
    settings = get_store_settings(db)
    cleaned = validate_store_settings(data)
    merged = {**store_settings_dict(db, settings),
              **{k: v for k, v in cleaned.items() if k != "custom_buttons"}}
    if merged["max_deposit_paise"] and \
            merged["min_deposit_paise"] > merged["max_deposit_paise"]:
        raise ValueError("Minimum deposit cannot exceed maximum deposit")
    if merged["daily_gift_min_paise"] > merged["daily_gift_max_paise"]:
        raise ValueError("Daily gift minimum cannot exceed maximum")
    for field, value in cleaned.items():
        setattr(settings, field, value)
    if "primary_gateway" in cleaned:
        preservation.snapshot_primary_gateway(db, cleaned["primary_gateway"])
    log(db, "store_settings_updated", "Store settings updated")
    db.commit()
    db.refresh(settings)
    return settings


def _send_to_chat(db, chat_id, text) -> dict:
    conn = get_connection(db)
    token = _decrypt_or_empty(conn.bot_token_enc)
    if not token:
        return {"ok": False, "error": "Bot token is not configured"}
    try:
        telegram_api.send_message(token, chat_id, text)
        return {"ok": True, "error": ""}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


def notify_admin_alert(db, text: str):
    """Admin chat IDs + optional private admin channel. Never raises."""
    try:
        notify_admins(db, text)
    except Exception:
        pass
    try:
        channel = (get_store_settings(db).private_admin_channel_id or "").strip()
        if channel:
            _send_to_chat(db, channel, text)
    except Exception:
        pass


def notify_public_feedback(db, text: str):
    """Masked public feedback post when configured. Never raises."""
    try:
        channel = (get_store_settings(db).public_feedback_channel_id or "").strip()
        if channel:
            _send_to_chat(db, channel, text)
    except Exception:
        pass


def send_test_alert(db) -> dict:
    settings = get_store_settings(db)
    targets = []
    for name, chat_id in (
            ("private_admin_channel", settings.private_admin_channel_id),
            ("public_feedback_channel", settings.public_feedback_channel_id)):
        chat_id = (chat_id or "").strip()
        if not chat_id:
            targets.append({"target": name, "configured": False, "ok": False,
                            "error": "Not configured"})
        else:
            result = _send_to_chat(
                db, chat_id, f"🔔 Test alert from {shop_name(db)} Bot Control Center.")
            targets.append({"target": name, "configured": True,
                            "ok": result["ok"], "error": result["error"]})
    log(db, "store_test_alert",
        "; ".join(f"{t['target']}={'ok' if t['ok'] else t['error']}" for t in targets))
    db.commit()
    return {"ok": any(t["ok"] for t in targets), "targets": targets}


# ---------- product plans ----------

def parse_device_types(value) -> list:
    if value is None:
        return ["all"]
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                value = json.loads(text)
            except Exception:
                value = re.split(r"[,;|]", text)
        else:
            value = re.split(r"[,;|]", text)
    result = []
    for item in value or []:
        item = str(item).strip().lower().replace(" ", "_").replace("-", "_")
        aliases = {"android": "android_non_root", "non_root": "android_non_root",
                   "root": "android_root", "iphone": "ios"}
        item = aliases.get(item, item)
        if item and item not in DEVICE_TYPES:
            raise ValueError(
                "Device type must be one of: " + ", ".join(DEVICE_TYPES))
        if item and item not in result:
            result.append(item)
    return result or ["all"]


def product_device_types(product) -> list:
    try:
        return parse_device_types(product.device_types or '["all"]')
    except Exception:
        return ["all"]


def active_plans(db, product_id: int) -> list:
    return (db.query(models.ProductPlan)
            .filter_by(product_id=product_id, active=True)
            .order_by(models.ProductPlan.position, models.ProductPlan.id).all())


def all_plans(db, product_id: int) -> list:
    return (db.query(models.ProductPlan)
            .filter_by(product_id=product_id)
            .order_by(models.ProductPlan.position, models.ProductPlan.id).all())


def default_plan(db, product) -> models.ProductPlan:
    """Earliest active plan; auto-create/sync one from legacy fields."""
    plans = active_plans(db, product.id)
    if plans:
        return plans[0]
    plan = models.ProductPlan(
        product_id=product.id,
        duration_label=(product.supplier_duration or "").strip() or "Default",
        user_price_paise=to_paise(product.price or 0),
        remote_duration=(product.supplier_duration or "").strip(),
        active=True, position=0)
    db.add(plan)
    db.commit()
    db.refresh(plan)
    return plan


def plan_price_paise(plan, is_reseller: bool) -> int:
    if is_reseller and plan.reseller_price_paise is not None:
        return int(plan.reseller_price_paise)
    return int(plan.user_price_paise or 0)


def validate_plan_data(raw: dict, position: int = 0) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Each plan must be an object")
    label = str(raw.get("duration_label") or raw.get("duration")
                or raw.get("label") or "").strip()
    if not label:
        raise ValueError("Plan duration_label is required")
    if raw.get("user_price_paise") is not None:
        user_paise = int(raw["user_price_paise"])
    elif raw.get("price") is not None:
        user_paise = to_paise(raw["price"])
    elif raw.get("user_price") is not None:
        user_paise = to_paise(raw["user_price"])
    else:
        raise ValueError(f"Plan '{label}' needs user_price_paise or price")
    if user_paise < 0:
        raise ValueError("Plan price cannot be negative")
    reseller_paise = None
    if raw.get("reseller_price_paise") is not None:
        reseller_paise = int(raw["reseller_price_paise"])
    elif raw.get("reseller_price") is not None:
        reseller_paise = to_paise(raw["reseller_price"])
    if reseller_paise is not None and reseller_paise < 0:
        raise ValueError("Reseller price cannot be negative")
    return {
        "id": raw.get("id"),
        "duration_label": label[:200],
        "user_price_paise": user_paise,
        "reseller_price_paise": reseller_paise,
        "remote_duration": str(raw.get("remote_duration")
                               or raw.get("supplier_duration") or label).strip()[:200],
        "active": bool(raw.get("active", True)),
        "position": int(raw.get("position") if raw.get("position") is not None
                        else position),
    }


def sync_product_plans(db, product, plans_data, legacy_price=None,
                       legacy_duration=None):
    """Create/update plans from plans[]; or sync a default plan from legacy
    price/duration when plans_data is None. Plans omitted from an explicit
    plans[] update are soft-disabled, never deleted (orders keep history).
    Caller commits."""
    if plans_data is None:
        plans = all_plans(db, product.id)
        if not plans:
            plan = models.ProductPlan(
                product_id=product.id,
                duration_label=(legacy_duration or product.supplier_duration
                                or "").strip() or "Default",
                user_price_paise=to_paise(
                    legacy_price if legacy_price is not None else product.price or 0),
                remote_duration=(legacy_duration
                                 or product.supplier_duration or "").strip(),
                active=True, position=0)
            db.add(plan)
            db.flush()
            return [plan]
        plan = next((p for p in plans if p.active), plans[0])
        if legacy_price is not None:
            plan.user_price_paise = to_paise(legacy_price)
        if legacy_duration:
            plan.remote_duration = legacy_duration.strip()
            if plan.duration_label in ("", "Default"):
                plan.duration_label = legacy_duration.strip()
        plan.active = True
        db.flush()
        return all_plans(db, product.id)

    if not isinstance(plans_data, list) or not plans_data:
        raise ValueError("plans must be a non-empty list when provided")
    validated = [validate_plan_data(raw, i) for i, raw in enumerate(plans_data)]
    existing = {p.id: p for p in all_plans(db, product.id)}
    by_label = {p.duration_label.lower(): p for p in existing.values()}
    kept_ids = set()
    for data in validated:
        plan = None
        if data["id"] and int(data["id"]) in existing:
            plan = existing[int(data["id"])]
        elif data["duration_label"].lower() in by_label:
            plan = by_label[data["duration_label"].lower()]
        if plan is None:
            plan = models.ProductPlan(product_id=product.id)
            db.add(plan)
        for field in ("duration_label", "user_price_paise", "reseller_price_paise",
                      "remote_duration", "active", "position"):
            setattr(plan, field, data[field])
        db.flush()
        kept_ids.add(plan.id)
    for plan in existing.values():
        if plan.id not in kept_ids:
            plan.active = False  # soft-disable; order history stays intact
    db.flush()
    plans = active_plans(db, product.id)
    if plans:
        product.price = plans[0].user_price_paise / 100
        if plans[0].remote_duration:
            product.supplier_duration = plans[0].remote_duration
    return all_plans(db, product.id)


# ---------- wallet ledger ----------

class InsufficientBalance(ValueError):
    pass


def _get_or_create_user(db, telegram_id: int, username: str = "",
                        first_name: str = ""):
    user = db.query(models.BotUser).filter_by(telegram_id=telegram_id).first()
    if user is None:
        user = models.BotUser(telegram_id=telegram_id, username=username or "",
                              first_name=first_name or "",
                              wallet_balance_paise=0, referral_earnings_paise=0)
        db.add(user)
        db.flush()
    return user


def wallet_balance(db, telegram_id: int) -> int:
    user = db.query(models.BotUser).filter_by(telegram_id=telegram_id).first()
    return int(user.wallet_balance_paise or 0) if user else 0


def apply_wallet_delta(db, telegram_id: int, delta_paise: int, type: str = "adjustment",
                       reason: str = "", ref_type: str = "", ref_id="",
                       idempotency_key: str = "", commit: bool = True):
    """Transactional credit/debit. Never negative; idempotency_key unique.
    Returns (ledger, created). Duplicate key returns the original ledger."""
    delta_paise = int(delta_paise)
    if delta_paise == 0:
        raise ValueError("Wallet amount cannot be zero")
    idempotency_key = idempotency_key or f"wallet:{uuid.uuid4().hex}"
    existing = db.query(models.WalletLedger).filter_by(
        idempotency_key=idempotency_key).first()
    if existing is not None:
        return existing, False
    _get_or_create_user(db, telegram_id)
    db.flush()
    query = update(models.BotUser).where(
        models.BotUser.telegram_id == telegram_id)
    if delta_paise < 0:
        query = query.where(
            models.BotUser.wallet_balance_paise >= -delta_paise)
    claimed = db.execute(query.values(
        wallet_balance_paise=models.BotUser.wallet_balance_paise + delta_paise)
        .execution_options(synchronize_session=False)).rowcount
    if claimed != 1:
        db.rollback()
        raise InsufficientBalance("Insufficient wallet balance")
    db.expire_all()
    balance_after = wallet_balance(db, telegram_id)
    ledger = models.WalletLedger(
        telegram_user_id=telegram_id, delta_paise=delta_paise,
        balance_after_paise=balance_after, type=type, reason=(reason or "")[:500],
        ref_type=ref_type or "", ref_id=str(ref_id or ""),
        idempotency_key=idempotency_key)
    db.add(ledger)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.query(models.WalletLedger).filter_by(
            idempotency_key=idempotency_key).first()
        if existing is not None:
            return existing, False
        raise
    if commit:
        db.commit()
        db.refresh(ledger)
    return ledger, True


def credit_wallet(db, telegram_id, amount_paise, **kwargs):
    if int(amount_paise) <= 0:
        raise ValueError("Credit amount must be greater than zero")
    return apply_wallet_delta(db, telegram_id, int(amount_paise), **kwargs)


def debit_wallet(db, telegram_id, amount_paise, **kwargs):
    if int(amount_paise) <= 0:
        raise ValueError("Debit amount must be greater than zero")
    return apply_wallet_delta(db, telegram_id, -int(amount_paise), **kwargs)


# ---------- referral / lucky ----------

def apply_referral(db, telegram_id: int, referrer_telegram_id: int) -> bool:
    """Record referral once; anti-self. Returns True if newly recorded."""
    try:
        referrer_telegram_id = int(referrer_telegram_id)
    except (TypeError, ValueError):
        return False
    if not referrer_telegram_id or referrer_telegram_id == telegram_id:
        return False
    user = _get_or_create_user(db, telegram_id)
    if user.referred_by_telegram_id:
        return False
    _get_or_create_user(db, referrer_telegram_id)
    user.referred_by_telegram_id = referrer_telegram_id
    log(db, "referral_recorded",
        f"User {telegram_id} referred by {referrer_telegram_id}")
    db.commit()
    return True


def maybe_referral_bonus(db, referred_telegram_id: int, trigger: str = "") -> bool:
    """Pay the referrer bonus exactly once after the referred user's first
    qualifying deposit/purchase."""
    user = db.query(models.BotUser).filter_by(
        telegram_id=referred_telegram_id).first()
    if user is None or not user.referred_by_telegram_id:
        return False
    bonus = int(get_store_settings(db).referral_bonus_paise or 0)
    if bonus <= 0:
        return False
    referrer_id = user.referred_by_telegram_id
    if user.referral_bonus_paid:
        # Already paid, unless a crash hit between claim and credit.
        existing = db.query(models.WalletLedger).filter_by(
            idempotency_key=f"referral-bonus:{referred_telegram_id}").first()
        if existing is not None:
            return False
    else:
        # Claim first so concurrent triggers cannot double-pay.
        claimed = db.execute(
            update(models.BotUser)
            .where(models.BotUser.telegram_id == referred_telegram_id,
                   models.BotUser.referral_bonus_paid.is_(False))
            .values(referral_bonus_paid=True)
            .execution_options(synchronize_session=False)).rowcount
        if claimed != 1:
            db.rollback()
            return False
        db.commit()
    ledger, created = credit_wallet(
        db, referrer_id, bonus, type="referral",
        reason=f"Referral bonus for user {referred_telegram_id} ({trigger})",
        ref_type="referral", ref_id=referred_telegram_id,
        idempotency_key=f"referral-bonus:{referred_telegram_id}")
    if created:
        referrer = _get_or_create_user(db, referrer_id)
        referrer.referral_earnings_paise = int(
            referrer.referral_earnings_paise or 0) + bonus
        log(db, "referral_bonus_paid",
            f"{rupees(bonus)} to {referrer_id} for user {referred_telegram_id}")
        db.commit()
        notify_user(db, referrer_id,
                    f"🎉 Referral bonus credited: <b>{rupees(bonus)}</b>\n"
                    f"New balance: <b>{rupees(ledger.balance_after_paise)}</b>")
    return created


def claim_lucky(db, telegram_id: int, rng=None) -> dict:
    """Free gift with atomic cooldown claim. Raises ValueError with a
    user-facing message when banned or still cooling down."""
    user = _get_or_create_user(db, telegram_id)
    db.commit()
    if user.banned:
        raise ValueError("Your account is banned. Contact support.")
    settings = get_store_settings(db)
    cooldown = dt.timedelta(hours=int(settings.spin_cooldown_hours or 24))
    now = models.now()
    cutoff = now - cooldown
    claimed = db.execute(
        update(models.BotUser)
        .where(models.BotUser.telegram_id == telegram_id,
               or_(models.BotUser.last_lucky_at.is_(None),
                   models.BotUser.last_lucky_at <= cutoff))
        .values(last_lucky_at=now)
        .execution_options(synchronize_session=False)).rowcount
    if claimed != 1:
        db.rollback()
        db.refresh(user)
        last = user.last_lucky_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=dt.timezone.utc)
        remaining = (last + cooldown - now) if last else cooldown
        hours = max(1, int(remaining.total_seconds() // 3600) + 1)
        raise ValueError(f"🍀 Lucky gift already claimed. Try again in about {hours} hour(s).")
    db.commit()
    low = int(settings.daily_gift_min_paise or 0)
    high = max(low, int(settings.daily_gift_max_paise or 0))
    amount = (rng or random).randint(low, high) if high > 0 else 0
    if amount <= 0:
        return {"amount_paise": 0, "balance_paise": wallet_balance(db, telegram_id)}
    ledger, _ = credit_wallet(
        db, telegram_id, amount, type="lucky", reason="Lucky free gift",
        ref_type="lucky", ref_id=now.date().isoformat(),
        idempotency_key=f"lucky:{telegram_id}:{now.isoformat()}")
    log(db, "lucky_claimed", f"User {telegram_id} won {rupees(amount)}")
    db.commit()
    return {"amount_paise": amount, "balance_paise": ledger.balance_after_paise}


# ---------- deposits / top-ups ----------
DEPOSIT_METHODS = GATEWAY_TYPES


def create_deposit(db, telegram_id: int, username: str, amount_paise: int,
                   method: str = "famgateway", reference: str = "",
                   notify: bool = True):
    method = (method or "famgateway").strip().lower()
    if method not in DEPOSIT_METHODS:
        raise ValueError("Only FamPay QR / Kalam Pay QR / Own FamPay QR automatic payment is available")
    amount_paise = int(amount_paise)
    settings = get_store_settings(db)
    if amount_paise < int(settings.min_deposit_paise or 0):
        raise ValueError(f"Minimum deposit is {rupees(settings.min_deposit_paise)}")
    if settings.max_deposit_paise and amount_paise > int(settings.max_deposit_paise):
        raise ValueError(f"Maximum deposit is {rupees(settings.max_deposit_paise)}")
    user = _get_or_create_user(db, telegram_id, username)
    if user.banned:
        raise ValueError("Your account is banned. Contact support.")
    deposit = models.Deposit(
        telegram_user_id=telegram_id, username=username or "",
        amount_paise=amount_paise, amount=amount_paise / 100, method=method,
        status="pending", reference=(reference or "")[:300],
        expires_at=models.now() + dt.timedelta(
            minutes=int(settings.deposit_qr_expiry_minutes or 15)))
    db.add(deposit)
    db.flush()
    log(db, "deposit_created",
        f"Deposit #{deposit.id} {rupees(amount_paise)} via {method} user {telegram_id}")
    db.commit()
    db.refresh(deposit)
    if notify:
        notify_admin_alert(
            db, f"💰 New deposit #{deposit.id}: {rupees(amount_paise)} via {method} "
                f"from user {telegram_id} @{username or ''}. "
                + f"Automatic {GATEWAY_LABELS.get(method, method)} verification.")
    return deposit


def approve_deposit(db, deposit_id: int, reviewer: str = "famgateway",
                    notify: bool = True) -> dict:
    """Approve + credit exactly once (atomic status claim + ledger key)."""
    if reviewer not in GATEWAY_TYPES:
        raise ValueError("Manual payment approval was removed")
    deposit = db.get(models.Deposit, deposit_id)
    if deposit is None:
        raise ValueError("Deposit not found")
    if deposit.status == "approved":
        existing = db.query(models.WalletLedger).filter_by(
            idempotency_key=f"deposit:{deposit.id}").first()
        if existing is not None:
            return {"ok": True, "credited": False, "duplicate": True, "deposit": deposit}
        # Crash recovery: approved but never credited.
        ledger, created = credit_wallet(
            db, deposit.telegram_user_id, deposit.amount_paise, type="deposit",
            reason=f"Deposit #{deposit.id} via {deposit.method}",
            ref_type="deposit", ref_id=deposit.id,
            idempotency_key=f"deposit:{deposit.id}")
        return {"ok": True, "credited": created, "duplicate": not created,
                "deposit": deposit, "ledger": ledger}
    if deposit.status != "pending":
        raise ValueError(f"Deposit is {deposit.status} and cannot be approved")
    claimed = db.execute(
        update(models.Deposit)
        .where(models.Deposit.id == deposit_id, models.Deposit.status == "pending")
        .values(status="approved", reviewed_by=reviewer,
                reviewed_at=models.now(), credited_at=models.now())).rowcount
    if claimed != 1:
        db.rollback()
        db.refresh(deposit)
        return {"ok": True, "credited": False, "duplicate": True, "deposit": deposit}
    db.commit()
    db.refresh(deposit)
    ledger, created = credit_wallet(
        db, deposit.telegram_user_id, deposit.amount_paise, type="deposit",
        reason=f"Deposit #{deposit.id} via {deposit.method}",
        ref_type="deposit", ref_id=deposit.id,
        idempotency_key=f"deposit:{deposit.id}")
    log(db, "deposit_approved",
        f"Deposit #{deposit.id} {rupees(deposit.amount_paise)} credited to "
        f"{deposit.telegram_user_id} by {reviewer}")
    db.commit()
    if notify:
        notify_user(
            db, deposit.telegram_user_id,
            f"✅ Deposit approved!\n{rupees(deposit.amount_paise)} added to your wallet.\n"
            f"New balance: <b>{rupees(ledger.balance_after_paise)}</b>")
        notify_admin_alert(
            db, f"✅ Deposit #{deposit.id} approved ({rupees(deposit.amount_paise)}) "
                f"for user {deposit.telegram_user_id}.")
        notify_public_feedback(
            db, f"💰 Wallet top-up {rupees(deposit.amount_paise)} credited to user "
                f"{mask_telegram_id(deposit.telegram_user_id)} • {shop_name(db)}")
    try:
        maybe_referral_bonus(db, deposit.telegram_user_id,
                             trigger=f"deposit:{deposit.id}")
    except Exception:
        db.rollback()
    return {"ok": True, "credited": created, "duplicate": not created,
            "deposit": deposit, "ledger": ledger}


def reject_deposit(db, deposit_id: int, reviewer: str = "admin",
                   notify: bool = True) -> dict:
    raise ValueError("Manual payment rejection was removed")
    deposit = db.get(models.Deposit, deposit_id)
    if deposit is None:
        raise ValueError("Deposit not found")
    if deposit.status == "rejected":
        return {"ok": True, "duplicate": True, "deposit": deposit}
    if deposit.status != "pending":
        raise ValueError(f"Deposit is {deposit.status} and cannot be rejected")
    claimed = db.execute(
        update(models.Deposit)
        .where(models.Deposit.id == deposit_id, models.Deposit.status == "pending")
        .values(status="rejected", reviewed_by=reviewer,
                reviewed_at=models.now())).rowcount
    if claimed != 1:
        db.rollback()
        db.refresh(deposit)
        return {"ok": True, "duplicate": True, "deposit": deposit}
    log(db, "deposit_rejected", f"Deposit #{deposit.id} rejected by {reviewer}")
    db.commit()
    db.refresh(deposit)
    if notify:
        notify_user(db, deposit.telegram_user_id,
                    f"❌ Deposit #{deposit.id} ({rupees(deposit.amount_paise)}) was "
                    "rejected. Contact support if you already paid.")
    return {"ok": True, "duplicate": False, "deposit": deposit}


def start_famgateway_deposit(db, deposit, customer_name: str = ""):
    """Create/reuse a FamGateway checkout for a wallet deposit."""
    method = get_famgateway_method(db)
    if not famgateway_configured(method):
        raise famgateway.FamGatewayError("FamGateway is not fully configured")
    if deposit is None or deposit.status != "pending":
        raise ValueError("Deposit is not awaiting payment")
    now = models.now()
    expires = deposit.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=dt.timezone.utc)
    if deposit.provider_order_id and deposit.provider_checkout_url \
            and expires is not None and expires > now:
        return deposit
    base_url = validate_public_base_url(method.public_base_url)
    old_provider_order_id = deposit.provider_order_id or ""
    data = famgateway.create_order(
        famgateway_api_key(method), amount=deposit.amount_paise / 100,
        customer_name=customer_name or deposit.username or "",
        webhook_url=f"{base_url}/api/webhooks/famgateway",
        redirect_url=f"{base_url}/")
    provider_order_id = str(data.get("order_id") or "").strip()
    checkout_url = _provider_url(data.get("checkout_url") or "")
    if not provider_order_id or not checkout_url:
        raise famgateway.FamGatewayError("FamGateway returned an incomplete checkout session")
    payable_paise = _paise(data.get("payable_amount", deposit.amount_paise / 100))
    if payable_paise is None or payable_paise - deposit.amount_paise not in (0, 1):
        raise famgateway.FamGatewayError("FamGateway returned an unexpected payable amount")
    if old_provider_order_id and old_provider_order_id != provider_order_id:
        old_payment = db.query(models.Payment).filter_by(
            provider="FamGateway", provider_order_id=old_provider_order_id,
            status="pending").first()
        if old_payment:
            old_payment.status = "failed"
    deposit.provider_order_id = provider_order_id
    deposit.provider_checkout_url = checkout_url
    deposit.provider_qr_url = _provider_url(data.get("qr_url") or "")
    upi_intent = str(data.get("upi_intent") or "").strip()
    deposit.provider_upi_intent = upi_intent if upi_intent.startswith("upi://") else ""
    deposit.provider_payable_amount = payable_paise / 100
    deposit.provider_status = "pending"
    deposit.expires_at = _parse_provider_expiry(data)
    txn_id = f"famgateway:{provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.deposit_id = deposit.id
    payment.order_id = None
    payment.method_id = method.id
    payment.amount = deposit.provider_payable_amount
    payment.amount_paise = payable_paise
    payment.status = "pending"
    payment.provider = "FamGateway"
    payment.provider_order_id = provider_order_id
    log(db, "famgateway_deposit_created",
        f"Deposit #{deposit.id} provider order {provider_order_id} "
        f"payable ₹{deposit.provider_payable_amount:.2f}")
    db.commit()
    db.refresh(deposit)
    return deposit


def _process_famgateway_deposit(db, method, deposit, payload, raw_payload=""):
    provider_order_id = deposit.provider_order_id
    expected_paise = _paise(deposit.provider_payable_amount
                            if deposit.provider_payable_amount is not None
                            else deposit.amount_paise / 100)
    paid_paise = _paise(payload.get("amount"))
    if paid_paise is None or expected_paise is None or paid_paise != expected_paise:
        result = _record_famgateway_review(
            db, method, payload, raw_payload, "deposit_amount_mismatch")
        result["deposit"] = deposit
        return result
    if deposit.status == "approved":
        return {"ok": True, "duplicate": True, "delivered": False, "credited": False,
                "review": False, "reason": "already_processed", "deposit": deposit,
                "payment": db.query(models.Payment).filter_by(
                    deposit_id=deposit.id, status="successful").first()}
    if deposit.status != "pending":
        result = _record_famgateway_review(
            db, method, payload, raw_payload, "deposit_not_pending")
        result["deposit"] = deposit
        return result
    txn_id = f"famgateway:{provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.deposit_id = deposit.id
    payment.method_id = method.id if method else payment.method_id
    payment.amount = paid_paise / 100
    payment.amount_paise = paid_paise
    payment.status = "successful"
    payment.provider = "FamGateway"
    payment.provider_order_id = provider_order_id
    payment.utr = str(payload.get("utr") or "").strip()
    payment.sender_name = str(payload.get("sender_name") or "")[:300]
    payment.raw_payload = (raw_payload or "")[:4000]
    deposit.provider_status = "success"
    log(db, "famgateway_deposit_success",
        f"Deposit #{deposit.id} provider order {provider_order_id} "
        f"UTR {payment.utr or '-'} ₹{payment.amount:.2f}")
    db.commit()
    db.refresh(payment)
    outcome = approve_deposit(db, deposit.id, reviewer="famgateway")
    return {"ok": True, "duplicate": bool(outcome.get("duplicate")),
            "delivered": False, "credited": bool(outcome.get("credited")),
            "review": False, "reason": "credited", "payment": payment,
            "deposit": deposit}


def check_famgateway_deposit(db, deposit):
    method = get_famgateway_method(db)
    if not famgateway_configured(method):
        raise famgateway.FamGatewayError("FamGateway is not fully configured")
    if not deposit or not deposit.provider_order_id:
        raise ValueError("This deposit has no FamGateway payment session")
    result = famgateway.verify_order(famgateway_api_key(method),
                                     deposit.provider_order_id)
    status = str(result.get("status") or "").strip().lower()
    if status == "success":
        payload = dict(result)
        payload.setdefault("order_id", deposit.provider_order_id)
        payload.setdefault("event", "payment.success")
        outcome = process_famgateway_payment(db, method, payload)
        outcome["provider_status"] = status
        return outcome
    deposit.provider_status = status or "unknown"
    db.commit()
    return {"ok": True, "duplicate": False, "credited": False, "review": False,
            "reason": status or "unknown", "provider_status": status,
            "payment": None, "deposit": deposit}



def start_kalam_pay_deposit(db, deposit, customer_name=""):
    """Create/reuse a Kalam Pay checkout for a wallet deposit."""
    method = get_kalam_pay_method(db)
    if not kalam_pay_configured(method):
        raise kalam_pay.KalamPayError("Kalam Pay is not fully configured")
    if deposit is None or deposit.status != "pending":
        raise ValueError("Deposit is not awaiting payment")
    now = models.now()
    expires = deposit.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=dt.timezone.utc)
    if (deposit.method == "kalam_pay" and deposit.provider_order_id
            and deposit.provider_checkout_url and expires is not None and expires > now):
        return deposit
    gateway_base = validate_public_base_url(method.gateway_base_url)
    base_url = validate_public_base_url(method.public_base_url)
    old_provider_order_id = deposit.provider_order_id or ""
    data = kalam_pay.create_order(
        gateway_base, kalam_pay_api_key(method),
        amount=deposit.amount_paise / 100,
        customer_name=customer_name or deposit.username or "",
        webhook_url=f"{base_url}/api/webhooks/kalam-pay",
        redirect_url=f"{base_url}/",
        reference=f"deposit:{deposit.id}",
        idempotency_key=f"bot-deposit:{deposit.id}:{old_provider_order_id or 'new'}")
    provider_order_id = str(data.get("order_id") or "").strip()
    checkout_url = _kalam_url(data.get("payment_url"), gateway_base)
    if not provider_order_id or not checkout_url:
        raise kalam_pay.KalamPayError("Kalam Pay returned an incomplete checkout session")
    payable_paise = _paise(data.get("payable_amount"))
    if payable_paise is None or not (1 <= payable_paise - deposit.amount_paise <= 99):
        raise kalam_pay.KalamPayError("Kalam Pay returned an unexpected payable amount")
    if old_provider_order_id and old_provider_order_id != provider_order_id:
        old_payment = db.query(models.Payment).filter_by(
            provider="Kalam Pay Gateway", provider_order_id=old_provider_order_id,
            status="pending").first()
        if old_payment:
            old_payment.status = "failed"
    deposit.method = "kalam_pay"
    deposit.provider_order_id = provider_order_id
    deposit.provider_checkout_url = checkout_url
    deposit.provider_qr_url = _kalam_url(data.get("qr_code_url"), gateway_base)
    upi_intent = str(data.get("upi_intent") or "").strip()
    deposit.provider_upi_intent = upi_intent if upi_intent.startswith("upi://") else ""
    deposit.provider_payable_amount = payable_paise / 100
    deposit.provider_status = "pending"
    deposit.expires_at = _parse_provider_expiry(data)
    txn_id = f"kalam_pay:{provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.deposit_id = deposit.id
    payment.order_id = None
    payment.method_id = method.id
    payment.amount = deposit.provider_payable_amount
    payment.amount_paise = payable_paise
    payment.status = "pending"
    payment.provider = "Kalam Pay Gateway"
    payment.provider_order_id = provider_order_id
    log(db, "kalam_pay_deposit_created",
        f"Deposit #{deposit.id} provider order {provider_order_id} payable ₹{deposit.provider_payable_amount:.2f}")
    db.commit()
    db.refresh(deposit)
    return deposit


def _process_kalam_pay_deposit(db, method, deposit, payload, raw_payload=""):
    provider_order_id = deposit.provider_order_id
    expected_paise = _paise(deposit.provider_payable_amount
                            if deposit.provider_payable_amount is not None
                            else deposit.amount_paise / 100)
    paid_paise = _paise(payload.get("payable_amount", payload.get("amount")))
    if paid_paise is None or expected_paise is None or paid_paise != expected_paise:
        result = _record_kalam_pay_review(db, method, payload, raw_payload,
                                          "deposit_amount_mismatch")
        result["deposit"] = deposit
        return result
    if deposit.status == "approved":
        return {"ok": True, "duplicate": True, "delivered": False, "credited": False,
                "review": False, "reason": "already_processed", "deposit": deposit,
                "payment": db.query(models.Payment).filter_by(
                    deposit_id=deposit.id, status="successful").first()}
    if deposit.status != "pending":
        result = _record_kalam_pay_review(db, method, payload, raw_payload,
                                          "deposit_not_pending")
        result["deposit"] = deposit
        return result
    txn_id = f"kalam_pay:{provider_order_id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(transaction_id=txn_id)
        db.add(payment)
    payment.deposit_id = deposit.id
    payment.method_id = method.id if method else payment.method_id
    payment.amount = paid_paise / 100
    payment.amount_paise = paid_paise
    payment.status = "successful"
    payment.provider = "Kalam Pay Gateway"
    payment.provider_order_id = provider_order_id
    payment.utr = str(payload.get("utr") or "").strip()
    payment.raw_payload = (raw_payload or "")[:4000]
    deposit.provider_status = "success"
    log(db, "kalam_pay_deposit_success",
        f"Deposit #{deposit.id} provider order {provider_order_id} UTR {payment.utr or '-'} ₹{payment.amount:.2f}")
    db.commit()
    db.refresh(payment)
    outcome = approve_deposit(db, deposit.id, reviewer="kalam_pay")
    return {"ok": True, "duplicate": bool(outcome.get("duplicate")),
            "delivered": False, "credited": bool(outcome.get("credited")),
            "review": False, "reason": "credited", "payment": payment,
            "deposit": deposit}


def check_kalam_pay_deposit(db, deposit):
    method = get_kalam_pay_method(db)
    if not kalam_pay_configured(method):
        raise kalam_pay.KalamPayError("Kalam Pay is not fully configured")
    if not deposit or not deposit.provider_order_id:
        raise ValueError("This deposit has no Kalam Pay payment session")
    result = kalam_pay.get_order(validate_public_base_url(method.gateway_base_url),
                                 kalam_pay_api_key(method), deposit.provider_order_id)
    status = str(result.get("status") or "").strip().lower()
    if status == "success":
        payload = dict(result)
        payload.setdefault("order_id", deposit.provider_order_id)
        payload.setdefault("event", "payment.success")
        outcome = process_kalam_pay_payment(db, method, payload)
        outcome["provider_status"] = status
        return outcome
    deposit.provider_status = status or "unknown"
    db.commit()
    return {"ok": True, "duplicate": False, "credited": False, "review": False,
            "reason": status or "unknown", "provider_status": status,
            "payment": None, "deposit": deposit}


def start_gateway_deposit(db, deposit, customer_name=""):
    if primary_gateway(db) == "builtin_fampay":
        return start_builtin_deposit(db, deposit, customer_name=customer_name)
    if primary_gateway(db) == "kalam_pay":
        return start_kalam_pay_deposit(db, deposit, customer_name=customer_name)
    return start_famgateway_deposit(db, deposit, customer_name=customer_name)


def check_gateway_deposit(db, deposit):
    if deposit is not None and deposit.method == "builtin_fampay":
        return check_builtin_deposit(db, deposit)
    if deposit is not None and deposit.method == "kalam_pay":
        return check_kalam_pay_deposit(db, deposit)
    return check_famgateway_deposit(db, deposit)


def expire_deposits(db, now=None) -> int:
    """Expire unpaid pending deposits past their QR/session expiry.
    FamGateway deposits the customer claims to have paid stay pending only
    via reference; manual deposits with a reference are kept for review."""
    now = now or models.now()
    rows = (db.query(models.Deposit)
            .filter(models.Deposit.status == "pending",
                    models.Deposit.expires_at.isnot(None),
                    models.Deposit.expires_at < now).all())
    expired = 0
    for deposit in rows:
        if (deposit.reference or "").strip():
            continue  # claimed payment: admin review, never auto-expire
        if deposit.method == "builtin_fampay":
            expires = deposit.expires_at
            if expires is not None and expires.tzinfo is None:
                expires = expires.replace(tzinfo=dt.timezone.utc)
            # 15-minute IMAP grace: an email sent before expiry may arrive late.
            if expires is not None and now < expires + dt.timedelta(minutes=15):
                continue
        claimed = db.execute(
            update(models.Deposit)
            .where(models.Deposit.id == deposit.id,
                   models.Deposit.status == "pending")
            .values(status="expired", provider_status="expired")).rowcount
        if claimed == 1:
            payment = db.query(models.Payment).filter_by(
                deposit_id=deposit.id, status="pending").first()
            if payment:
                payment.status = "failed"
            log(db, "deposit_expired", f"Deposit #{deposit.id} expired unpaid")
            expired += 1
    if expired:
        db.commit()
    return expired


# ---------- wallet purchase ----------

def pay_order_with_wallet(db, order_id: int, notify: bool = True) -> dict:
    """Debit wallet exactly once, record wallet Payment, then fulfil."""
    order = db.get(models.Order, order_id)
    if order is None:
        raise ValueError("Order not found")
    if order.status == "delivered":
        return {"ok": True, "delivered": False, "duplicate": True,
                "review": False, "reason": "already_delivered", "order": order}
    if order.status not in ("pending", "paid_claimed"):
        raise ValueError("Order is not awaiting payment")
    amount_paise = int(order.amount_paise or to_paise(order.amount))
    ledger, created = debit_wallet(
        db, order.telegram_user_id, amount_paise, type="purchase",
        reason=f"Order #{order.id} {order.plan_label or ''}".strip(),
        ref_type="order", ref_id=order.id,
        idempotency_key=f"wallet-order:{order.id}")
    txn_id = f"wallet:{order.id}"
    payment = db.query(models.Payment).filter_by(transaction_id=txn_id).first()
    if payment is None:
        payment = models.Payment(
            order_id=order.id, transaction_id=txn_id, amount=amount_paise / 100,
            amount_paise=amount_paise, status="successful", provider="wallet")
        db.add(payment)
    else:
        payment.status = "successful"
        payment.amount_paise = amount_paise
    order.payment_source = "wallet"
    order.payment_provider = order.payment_provider or "wallet"
    order.payment_confirmed_at = order.payment_confirmed_at or models.now()
    log(db, "wallet_payment", f"Order #{order.id} paid {rupees(amount_paise)} from wallet")
    db.commit()
    outcome = fulfil_paid_order(db, order.id, notify=notify)
    outcome["ledger"] = ledger
    outcome["debited"] = created
    return outcome


def buy_with_wallet(db, telegram_id: int, username: str, product_id: int,
                    plan_id: int | None = None, notify: bool = True) -> dict:
    order = create_order(db, telegram_id, username, product_id,
                         plan_id=plan_id, payment_source="wallet")
    if order is None:
        return {"ok": False, "delivered": False, "review": False,
                "reason": "unavailable", "order": None}
    try:
        return pay_order_with_wallet(db, order.id, notify=notify)
    except InsufficientBalance:
        reject_order(db, order.id, notify=False)  # release reserved stock
        return {"ok": False, "delivered": False, "review": False,
                "reason": "insufficient_balance", "order": order,
                "balance_paise": wallet_balance(db, telegram_id),
                "needed_paise": int(order.amount_paise or to_paise(order.amount))}


# ---------- resellers / members ----------

def request_reseller(db, telegram_id: int, username: str = "",
                     first_name: str = "") -> dict:
    user = _get_or_create_user(db, telegram_id, username, first_name)
    if user.banned:
        raise ValueError("Your account is banned. Contact support.")
    if user.is_reseller and user.reseller_status == "approved":
        return {"ok": True, "status": "approved", "duplicate": True, "user": user}
    if user.reseller_status == "pending":
        db.commit()
        return {"ok": True, "status": "pending", "duplicate": True, "user": user}
    user.reseller_status = "pending"
    user.reseller_requested_at = models.now()
    log(db, "reseller_requested", f"User {telegram_id} @{username or ''}")
    db.commit()
    db.refresh(user)
    notify_admin_alert(
        db, f"⭐ Reseller request from user {telegram_id} @{username or ''}. "
            "Approve or reject in the dashboard.")
    return {"ok": True, "status": "pending", "duplicate": False, "user": user}


def set_reseller_status(db, telegram_id: int, action: str,
                        notify: bool = True):
    """action: approve|reject|enable|disable."""
    user = db.query(models.BotUser).filter_by(telegram_id=telegram_id).first()
    if user is None:
        raise ValueError("Member not found")
    if action in ("approve", "enable"):
        user.is_reseller = True
        user.reseller_status = "approved"
        message = "⭐ You are now an approved reseller! Reseller prices are active."
    elif action == "reject":
        user.is_reseller = False
        user.reseller_status = "rejected"
        message = "Your reseller request was not approved. Contact support for details."
    elif action == "disable":
        user.is_reseller = False
        user.reseller_status = "disabled"
        message = "Your reseller access has been disabled. Contact support."
    else:
        raise ValueError("Action must be approve, reject, enable or disable")
    log(db, f"reseller_{action}", f"User {telegram_id} reseller {action}")
    db.commit()
    db.refresh(user)
    if notify:
        notify_user(db, telegram_id, message)
    return user


def set_banned(db, telegram_id: int, banned: bool, notify: bool = True):
    user = db.query(models.BotUser).filter_by(telegram_id=telegram_id).first()
    if user is None:
        raise ValueError("Member not found")
    user.banned = bool(banned)
    log(db, "member_banned" if banned else "member_unbanned",
        f"User {telegram_id} {'banned' if banned else 'unbanned'}")
    db.commit()
    db.refresh(user)
    if notify:
        notify_user(db, telegram_id,
                    "🚫 Your account has been banned. Contact support."
                    if banned else "✅ Your account has been unbanned.")
    return user


# ---------- broadcast ----------

def create_broadcast(db, message: str, button_label: str = "",
                     button_url: str = "", target: str = "all",
                     client_request_id: str = "", created_by: str = "admin"):
    message = (message or "").strip()
    if not message or len(message) > 4000:
        raise ValueError("Broadcast message is required (max 4000 characters)")
    target = (target or "all").strip().lower()
    if target not in ("all", "resellers", "non_resellers"):
        raise ValueError("Target must be all, resellers or non_resellers")
    button_label = (button_label or "").strip()
    button_url = _validate_url(button_url, "button URL") if button_url else ""
    if bool(button_label) != bool(button_url):
        raise ValueError("Broadcast button needs both a label and a URL")
    client_request_id = (client_request_id or "").strip() or None
    if client_request_id:
        existing = db.query(models.Broadcast).filter_by(
            client_request_id=client_request_id).first()
        if existing is not None:
            return existing, False
    query = db.query(models.BotUser).filter(
        or_(models.BotUser.banned.is_(False), models.BotUser.banned.is_(None)))
    if target == "resellers":
        query = query.filter(models.BotUser.is_reseller.is_(True),
                             models.BotUser.reseller_status == "approved")
    elif target == "non_resellers":
        query = query.filter(or_(models.BotUser.is_reseller.is_(False),
                                 models.BotUser.is_reseller.is_(None)))
    recipients = [u.telegram_id for u in query.order_by(models.BotUser.id).all()]
    broadcast = models.Broadcast(
        message=message, button_label=button_label, button_url=button_url,
        target=target, client_request_id=client_request_id, status="queued",
        total_count=len(recipients), sent_count=0, failed_count=0,
        created_by=created_by)
    db.add(broadcast)
    try:
        db.flush()
        for telegram_id in recipients:
            db.add(models.BroadcastDelivery(
                broadcast_id=broadcast.id, telegram_user_id=telegram_id,
                status="queued"))
        log(db, "broadcast_created",
            f"Broadcast #{broadcast.id} to {len(recipients)} {target} users")
        db.commit()
    except IntegrityError:
        db.rollback()
        if client_request_id:
            existing = db.query(models.Broadcast).filter_by(
                client_request_id=client_request_id).first()
            if existing is not None:
                return existing, False
        raise
    db.refresh(broadcast)
    return broadcast, True


def process_broadcast_queue(db, limit: int = 50, delay_seconds: float = 0.04) -> dict:
    """Send queued broadcast deliveries in a rate-limited batch.
    Tests mock telegram_api.send_message; no real send happens there."""
    conn = get_connection(db)
    token = _decrypt_or_empty(conn.bot_token_enc)
    if not token:
        return {"sent": 0, "failed": 0, "remaining": db.query(
            func.count(models.BroadcastDelivery.id)).filter_by(
            status="queued").scalar() or 0, "error": "Bot token is not configured"}
    deliveries = (db.query(models.BroadcastDelivery)
                  .filter_by(status="queued")
                  .order_by(models.BroadcastDelivery.id)
                  .limit(max(1, int(limit))).all())
    sent = failed = 0
    touched = set()
    for index, delivery in enumerate(deliveries):
        broadcast = db.get(models.Broadcast, delivery.broadcast_id)
        if broadcast is None:
            delivery.status = "failed"
            delivery.error = "Broadcast missing"
            failed += 1
            continue
        touched.add(broadcast.id)
        buttons = None
        if broadcast.button_label and broadcast.button_url:
            buttons = [[{"text": broadcast.button_label, "url": broadcast.button_url}]]
        try:
            telegram_api.send_message(token, delivery.telegram_user_id,
                                      broadcast.message, buttons)
            delivery.status = "sent"
            delivery.sent_at = models.now()
            delivery.error = ""
            sent += 1
        except Exception as exc:
            delivery.status = "failed"
            delivery.error = str(exc)[:300]
            failed += 1
        db.commit()
        if delay_seconds and index < len(deliveries) - 1:
            time.sleep(delay_seconds)
    for broadcast_id in touched:
        broadcast = db.get(models.Broadcast, broadcast_id)
        if broadcast is None:
            continue
        broadcast.sent_count = db.query(func.count(models.BroadcastDelivery.id)).filter_by(
            broadcast_id=broadcast_id, status="sent").scalar() or 0
        broadcast.failed_count = db.query(func.count(models.BroadcastDelivery.id)).filter_by(
            broadcast_id=broadcast_id, status="failed").scalar() or 0
        remaining = db.query(func.count(models.BroadcastDelivery.id)).filter_by(
            broadcast_id=broadcast_id, status="queued").scalar() or 0
        broadcast.status = "completed" if remaining == 0 else "sending"
        if remaining == 0:
            broadcast.completed_at = models.now()
    if touched:
        log(db, "broadcast_queue_processed", f"sent={sent} failed={failed}")
        db.commit()
    remaining_total = db.query(func.count(models.BroadcastDelivery.id)).filter_by(
        status="queued").scalar() or 0
    return {"sent": sent, "failed": failed, "remaining": remaining_total, "error": ""}


# ---------- product import ----------

def _split_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    text = str(value).strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return parsed
        except Exception:
            pass
    return [part.strip() for part in re.split(r"[;|]", text) if part.strip()]


def _import_row_plans(row: dict) -> list:
    plans = row.get("plans")
    if plans:
        if isinstance(plans, str):
            plans = json.loads(plans)
        return [validate_plan_data(p, i) for i, p in enumerate(plans)]
    durations = _split_list(row.get("durations") or row.get("duration_labels")
                            or row.get("duration") or row.get("supplier_duration"))
    prices = _split_list(row.get("prices") or row.get("user_prices")
                         or row.get("price") or row.get("user_price"))
    reseller_prices = _split_list(row.get("reseller_prices")
                                  or row.get("reseller_price"))
    remote = _split_list(row.get("remote_durations") or row.get("remote_duration"))
    if not durations and prices:
        durations = ["Default"]
    if not prices:
        raise ValueError("Row needs plans or price(s)")
    result = []
    for i, duration in enumerate(durations):
        price = prices[i] if i < len(prices) else prices[-1]
        raw = {"duration_label": duration, "price": price,
               "remote_duration": remote[i] if i < len(remote) else duration,
               "position": i}
        if i < len(reseller_prices) and str(reseller_prices[i]).strip():
            raw["reseller_price"] = reseller_prices[i]
        result.append(validate_plan_data(raw, i))
    return result


def import_products(db, format: str, content: str,
                    update_existing: bool = False) -> dict:
    """Import products from pasted CSV/JSON. Existing products (matched by
    name, or supplier PID when given) are skipped untouched unless
    update_existing is true, so prices are never overwritten by accident."""
    fmt = (format or "").strip().lower()
    content = content or ""
    if fmt not in ("csv", "json"):
        raise ValueError("Import format must be csv or json")
    if not content.strip() or len(content) > 2_000_000:
        raise ValueError("Import content is empty or too large")
    rows = []
    if fmt == "json":
        try:
            parsed = json.loads(content)
        except Exception as exc:
            raise ValueError("Invalid JSON content") from exc
        if isinstance(parsed, dict):
            parsed = parsed.get("products") or parsed.get("rows") or []
        if not isinstance(parsed, list):
            raise ValueError("JSON import must be a list of products")
        rows = parsed
    else:
        reader = csv.DictReader(io.StringIO(content))
        if not reader.fieldnames:
            raise ValueError("CSV import needs a header row")
        rows = [{(k or "").strip().lower(): (v or "").strip()
                 for k, v in row.items() if k} for row in reader]
    if len(rows) > 1000:
        raise ValueError("Import at most 1000 products at a time")

    created = updated = skipped = 0
    errors = []
    for index, row in enumerate(rows, start=1):
        try:
            if not isinstance(row, dict):
                raise ValueError("Row must be an object")
            row = {(str(k).strip().lower()): v for k, v in row.items()}
            name = str(row.get("name") or "").strip()
            if not name:
                raise ValueError("name is required")
            supplier_pid = str(row.get("supplier_product_id") or row.get("pid")
                               or row.get("supplier_pid") or "").strip()
            source = str(row.get("fulfilment_source") or row.get("source")
                         or ("supplier" if supplier_pid else "local")).strip().lower()
            if source not in ("local", "supplier"):
                raise ValueError("fulfilment_source must be local or supplier")
            if source == "supplier" and not supplier_pid:
                raise ValueError("supplier_product_id/PID is required for supplier products")
            device_types = parse_device_types(
                row.get("device_types") or row.get("devices") or ["all"])
            plans = _import_row_plans(row)
            if source == "supplier" and any(
                    not p["remote_duration"] for p in plans):
                raise ValueError("Supplier plans need a remote duration")

            existing = None
            if supplier_pid:
                existing = db.query(models.Product).filter_by(
                    supplier_product_id=supplier_pid).first()
            if existing is None:
                existing = (db.query(models.Product)
                            .filter(func.lower(models.Product.name) == name.lower())
                            .first())
            if existing is not None and not update_existing:
                skipped += 1
                continue
            product = existing or models.Product()
            product.name = name
            product.platform = str(row.get("platform") or product.platform or "")
            product.description = str(row.get("description")
                                      or product.description or "")
            product.fulfilment_source = source
            product.supplier_product_id = supplier_pid
            product.device_types = json.dumps(device_types)
            product.custom_device_label = str(
                row.get("custom_device_label") or product.custom_device_label or "")
            product.channel_link = _validate_url(
                row.get("channel_link") or product.channel_link or "", "channel_link")
            if row.get("display_position") is not None:
                product.display_position = int(row["display_position"] or 0)
            if row.get("active") is not None:
                product.active = str(row["active"]).strip().lower() not in (
                    "false", "0", "no", "")
            elif existing is None:
                product.active = True
            product.price = plans[0]["user_price_paise"] / 100
            product.supplier_duration = plans[0]["remote_duration"]
            if existing is None:
                db.add(product)
            db.flush()
            sync_product_plans(db, product, plans)
            db.commit()
            if existing is None:
                created += 1
            else:
                updated += 1
        except Exception as exc:
            db.rollback()
            errors.append({"row": index, "error": str(exc)[:300]})
    log(db, "products_imported",
        f"created={created} updated={updated} skipped={skipped} errors={len(errors)}")
    db.commit()
    return {"created": created, "updated": updated, "skipped": skipped,
            "errors": errors, "total_rows": len(rows)}


# ---------- supplier settings test ----------

def check_supplier_reachability(endpoint: str) -> dict:
    """Mockable wrapper; sends no secrets and buys nothing."""
    return supplier.check_endpoint_reachable(endpoint)


def test_supplier_settings(db) -> dict:
    settings = get_supplier_settings(db)
    endpoint = settings.endpoint or supplier.ENDPOINT
    api_key, master_key = supplier_credentials(settings)
    result = {
        "endpoint": endpoint,
        "enabled": bool(settings.enabled),
        "api_key_set": bool(api_key),
        "master_key_set": bool(master_key),
        "master_key_required": False,
        "auth_verified": False,
        "message": "Configuration checked. Supplier auth is verified on the "
                   "first real order; no purchase was made and no secret was sent.",
    }
    try:
        supplier.validate_endpoint(endpoint)
    except ValueError as exc:
        result.update({"ok": False, "reachable": False, "error": str(exc)})
        return result
    if not api_key:
        result.update({"ok": False, "reachable": False,
                       "error": "Supplier API key is not configured"})
        return result
    reach = check_supplier_reachability(endpoint)
    result.update({"ok": bool(reach.get("reachable")),
                   "reachable": bool(reach.get("reachable")),
                   "host": reach.get("host", ""),
                   "http_status": reach.get("http_status"),
                   "error": reach.get("error", "")})
    log(db, "supplier_settings_tested",
        f"endpoint host {result.get('host')} reachable={result['reachable']}")
    db.commit()
    return result


# ---------- dashboard / top sellers ----------

def _aware(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def dashboard_stats(db, date_str: str = "") -> dict:
    if date_str:
        try:
            selected = dt.date.fromisoformat(str(date_str).strip())
        except ValueError:
            raise ValueError("date must be YYYY-MM-DD")
    else:
        selected = models.now().astimezone(IST).date()
    day_start_ist = dt.datetime.combine(selected, dt.time.min, tzinfo=IST)
    day_end_ist = day_start_ist + dt.timedelta(days=1)
    start_utc = day_start_ist.astimezone(dt.timezone.utc)
    end_utc = day_end_ist.astimezone(dt.timezone.utc)

    delivered_today = (db.query(models.Order)
                       .filter(models.Order.status == "delivered")
                       .all())
    delivered_today = [o for o in delivered_today
                       if _aware(o.delivered_at or o.payment_confirmed_at
                                 or o.created_at)
                       and start_utc <= _aware(o.delivered_at
                                               or o.payment_confirmed_at
                                               or o.created_at) < end_utc]
    today_revenue_paise = sum(int(o.amount_paise or to_paise(o.amount))
                              for o in delivered_today)
    deposits_today = [d for d in db.query(models.Deposit).all()
                      if _aware(d.credited_at)
                      and start_utc <= _aware(d.credited_at) < end_utc]
    total_wallet = int(db.query(func.coalesce(
        func.sum(models.BotUser.wallet_balance_paise), 0)).scalar() or 0)
    ledger_since = [entry for entry in db.query(models.WalletLedger).all()
                    if _aware(entry.created_at)
                    and _aware(entry.created_at) >= start_utc]
    opening_balance = total_wallet - sum(e.delta_paise for e in ledger_since)

    inventory = []
    products = (db.query(models.Product)
                .order_by(models.Product.display_position, models.Product.id).all())
    for product in products:
        plans = active_plans(db, product.id) or [default_plan(db, product)]
        for plan in plans:
            is_supplier = (product.fulfilment_source or "local") == "supplier"
            inventory.append({
                "product_id": product.id,
                "product_name": product.name,
                "plan_id": plan.id,
                "plan_label": plan.duration_label,
                "duration_label": plan.duration_label,
                "source": product.fulfilment_source or "local",
                "fulfilment_source": product.fulfilment_source or "local",
                "stock": None if is_supplier else plan_stock(db, product, plan),
                "api_badge": bool(is_supplier),
                "supplier_ready": product_supplier_ready(db, product, plan)
                if is_supplier else False,
                "user_price_paise": plan.user_price_paise,
                "reseller_price_paise": plan.reseller_price_paise,
                "device_types": product_device_types(product),
                "active": bool(product.active and plan.active),
            })

    revenue_total = db.query(func.coalesce(
        func.sum(models.Order.amount), 0)).filter_by(status="delivered").scalar()
    return {
        "date": selected.isoformat(),
        "timezone": "Asia/Kolkata",
        "shop_name": shop_name(db),
        "resellers": db.query(func.count(models.BotUser.id)).filter(
            models.BotUser.is_reseller.is_(True),
            models.BotUser.reseller_status == "approved").scalar() or 0,
        "pending_resellers": db.query(func.count(models.BotUser.id)).filter_by(
            reseller_status="pending").scalar() or 0,
        "users": db.query(func.count(models.BotUser.id)).scalar() or 0,
        "today_sold": len(delivered_today),
        "today_revenue_paise": today_revenue_paise,
        "today_revenue": today_revenue_paise / 100,
        "deposits_count": len(deposits_today),
        "deposits_amount_paise": sum(d.amount_paise for d in deposits_today),
        "pending_deposits": db.query(func.count(models.Deposit.id)).filter_by(
            status="pending").scalar() or 0,
        "api_instant_deliveries": sum(
            1 for o in delivered_today
            if (o.fulfilment_source or "local") == "supplier"),
        "total_wallet_balance_paise": total_wallet,
        "opening_balance_paise": opening_balance,
        "inventory": inventory,
        # Legacy fields preserved for the existing dashboard.
        "total_users": db.query(func.count(models.BotUser.id)).scalar() or 0,
        "total_orders": db.query(func.count(models.Order.id)).scalar() or 0,
        "total_revenue": float(revenue_total or 0),
        "available_keys": db.query(func.count(models.LicenseKey.id)).filter_by(
            status="available").scalar() or 0,
        "sold_keys": db.query(func.count(models.LicenseKey.id)).filter_by(
            status="sold").scalar() or 0,
        "reserved_keys": db.query(func.count(models.LicenseKey.id)).filter_by(
            status="reserved").scalar() or 0,
        "supplier_review_orders": db.query(func.count(models.Order.id)).filter(
            models.Order.fulfilment_status.in_(
                ("failed", "unknown", "needs_review"))).scalar() or 0,
    }


def top_sellers_monthly(db, limit: int = 5) -> list:
    now_ist = models.now().astimezone(IST)
    month_start = dt.datetime(now_ist.year, now_ist.month, 1, tzinfo=IST)
    start_utc = month_start.astimezone(dt.timezone.utc)
    totals = {}
    for order in db.query(models.Order).filter_by(status="delivered").all():
        when = _aware(order.delivered_at or order.created_at)
        if when is None or when < start_utc:
            continue
        entry = totals.setdefault(order.telegram_user_id, {
            "telegram_user_id": order.telegram_user_id,
            "username": order.username or "",
            "orders": 0, "amount_paise": 0})
        entry["orders"] += 1
        entry["amount_paise"] += int(order.amount_paise or to_paise(order.amount))
        if order.username:
            entry["username"] = order.username
    ranked = sorted(totals.values(),
                    key=lambda e: (-e["amount_paise"], -e["orders"]))[:limit]
    for entry in ranked:
        user = db.query(models.BotUser).filter_by(
            telegram_id=entry["telegram_user_id"]).first()
        name = (user.first_name if user and user.first_name else "") \
            or entry["username"] or "User"
        entry["masked_name"] = (name[:2] + "•••") if len(name) > 2 else "•••"
        entry["masked_id"] = mask_telegram_id(entry["telegram_user_id"])
    return ranked
