"""24/7 Telegram bot worker — KALAM FF PANEL Bot Control Center.

Run as its own process/service (separate from the web dashboard):
    python -m backend.bot_worker

Reads the bot token + admin chat IDs from the database (set in the
dashboard), long-polls Telegram, writes a heartbeat, expires unpaid
FamGateway sessions/deposits, and drains the broadcast queue in small
rate-limited batches.
"""
import contextvars
import datetime as dt
import html
import io
import logging
import time
import uuid

from . import config, crypto, famgateway, models, services, telegram_api
from .database import SessionLocal, init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot_worker")

# Core prompts in English / Hindi / Tamil. Menu labels stay as the
# reference Bot Control Center rows; welcome/prompts follow the language.
TEXTS = {
    "en": {
        "welcome": "Welcome to",
        "balance": "Wallet balance",
        "choose": "Choose an option:",
        "banned": "🚫 Your account is banned. Contact support.",
        "insufficient": "Insufficient wallet balance.",
        "add_balance_first": "Please add balance first, or pay directly.",
        "language_set": "🌐 Language set to English.",
        "choose_language": "🌐 Choose your language:",
    },
    "hi": {
        "welcome": "में आपका स्वागत है",
        "balance": "वॉलेट बैलेंस",
        "choose": "एक विकल्प चुनें:",
        "banned": "🚫 आपका खाता प्रतिबंधित है। सपोर्ट से संपर्क करें।",
        "insufficient": "वॉलेट बैलेंस पर्याप्त नहीं है।",
        "add_balance_first": "पहले बैलेंस जोड़ें, या सीधे भुगतान करें।",
        "language_set": "🌐 भाषा हिंदी में सेट हो गई।",
        "choose_language": "🌐 अपनी भाषा चुनें:",
    },
    "ta": {
        "welcome": "உங்களை வரவேற்கிறது",
        "balance": "வாலட் இருப்பு",
        "choose": "ஒரு விருப்பத்தைத் தேர்ந்தெடுக்கவும்:",
        "banned": "🚫 உங்கள் கணக்கு தடை செய்யப்பட்டுள்ளது. ஆதரவைத் தொடர்பு கொள்ளவும்.",
        "insufficient": "வாலட் இருப்பு போதுமானதாக இல்லை.",
        "add_balance_first": "முதலில் இருப்பைச் சேர்க்கவும், அல்லது நேரடியாகச் செலுத்தவும்.",
        "language_set": "🌐 மொழி தமிழில் அமைக்கப்பட்டது.",
        "choose_language": "🌐 உங்கள் மொழியைத் தேர்ந்தெடுக்கவும்:",
    },
}

# In-memory rate limiting for sensitive actions: (telegram_id, action) -> ts
_RATE_LIMITS = {}


def _rate_limited(telegram_id, action, seconds=3):
    key = (telegram_id, action)
    now = time.time()
    last = _RATE_LIMITS.get(key, 0)
    if now - last < seconds:
        return True
    _RATE_LIMITS[key] = now
    return False


def btn(text, data):
    return {"text": text, "callback_data": data}


def url_btn(text, url):
    return {"text": text, "url": url}


def esc(value):
    return html.escape(str(value or ""))


# When a user taps an inline button, edit that same message instead of
# sending a new message every time (menu -> shop -> back stays one message).
_EDIT_TARGET = contextvars.ContextVar("telegram_edit_target", default=None)


def _send(token, chat_id, text, buttons=None):
    target = _EDIT_TARGET.get()
    if target and target[0] == chat_id and target[1]:
        try:
            return telegram_api.edit_message_text(
                token, chat_id, target[1], text, buttons)
        except telegram_api.TelegramError as exc:
            if "message is not modified" in str(exc).lower():
                return True
            log.warning("Could not edit Telegram message; sending new one: %s", exc)
    return telegram_api.send_message(token, chat_id, text, buttons)


def _user(db, telegram_id):
    return db.query(models.BotUser).filter_by(telegram_id=telegram_id).first()


def _texts(db, telegram_id):
    user = _user(db, telegram_id)
    return TEXTS.get((user.language if user else "en") or "en", TEXTS["en"])


def _is_admin(db, conn, telegram_id):
    return telegram_id in services.admin_chat_ids(conn)


def _dashboard_url(db):
    settings = services.get_store_settings(db)
    if settings.dashboard_url:
        return settings.dashboard_url
    method = services.get_famgateway_method(db)
    if method and method.public_base_url:
        return method.public_base_url
    return ""


def main_menu(db=None, conn=None, telegram_id=None):
    """Reference Bot Control Center menu rows, exactly in order.
    Admin Panel (web_app) only for admin IDs; custom buttons appended."""
    rows = []
    if db is not None and conn is not None and telegram_id is not None \
            and _is_admin(db, conn, telegram_id):
        url = _dashboard_url(db)
        if url:
            rows.append([{"text": "🛠️ Admin Panel", "web_app": {"url": url}}])
    rows += [
        [btn("🛍️ Shop / Store Product", "shop")],
        [btn("🔄 Check Update", "check_update"), btn("💰 Add Balance", "add_balance")],
        [btn("👤 My Profile", "profile"), btn("📜 All History", "history")],
        [btn("👥 Referral", "referral"), btn("❓ How To Use", "how_to_use")],
        [btn("⭐ Upgrade To Reseller", "reseller"), btn("💬 Support", "support")],
        [btn("🍀 Lucky", "lucky")],
        [btn("🏆 Top 5 Sellers Monthly", "top5")],
        [btn("🌐 Language", "language")],
    ]
    if db is not None:
        for button in services.custom_buttons(services.get_store_settings(db)):
            if button["enabled"]:
                label = f"{button['emoji']} {button['label']}".strip()
                rows.append([url_btn(label, button["url"])])
    return rows


def welcome_text(db, telegram_id):
    settings = services.get_store_settings(db)
    texts = _texts(db, telegram_id)
    balance = services.wallet_balance(db, telegram_id)
    lines = [
        f"🎮 <b>{esc(services.shop_name(db))}</b>",
    ]
    if settings.tagline:
        lines.append(esc(settings.tagline))
    lines.append(f"{texts['welcome']} <b>{esc(services.shop_name(db))}</b> 🎮")
    lines.append(f"💰 {texts['balance']}: <b>{services.rupees(balance)}</b>")
    if settings.support_username:
        lines.append(f"💬 Support: @{esc(settings.support_username.lstrip('@'))}")
    if settings.update_channel_link:
        lines.append(f"🔄 Updates: {esc(settings.update_channel_link)}")
    if settings.how_to_use_link:
        lines.append(f"❓ How to use: {esc(settings.how_to_use_link)}")
    lines.append(texts["choose"])
    return "\n".join(lines)


def send_main_menu(token, db, conn, chat_id, telegram_id):
    _send(
        token, chat_id, welcome_text(db, telegram_id),
        main_menu(db, conn, telegram_id))


def payment_text(db, order=None):
    methods = db.query(models.PaymentMethod).filter_by(active=True).all()
    settings = services.get_store_settings(db)
    lines = []
    for m in methods:
        if m.method_type == "upi" and m.upi_id:
            lines.append(f"💳 <b>{esc(m.name)}</b>\nPay by UPI to: <code>{esc(m.upi_id)}</code>")
        elif m.method_type == "famgateway":
            if services.famgateway_configured(m):
                lines.append("💳 <b>FamGateway</b>\nWhen you buy, the bot creates a secure payment link for automatic verification.")
            else:
                continue
        else:
            lines.append(f"💳 <b>{esc(m.name)}</b>")
        if m.instructions:
            lines.append(esc(m.instructions))
    if settings.paytm_upi_id:
        lines.append(
            f"💳 <b>Paytm (Manual)</b>\nPay by UPI to: <code>{esc(settings.paytm_upi_id)}</code>\n"
            "Manual verification by admin — tap “✅ I have paid” after paying.")
        if settings.paytm_instructions:
            lines.append(esc(settings.paytm_instructions))
    if not lines:
        lines.append("Payment details will be shared by the admin.")
    if order is not None:
        payable = order.provider_payable_amount if order.provider_payable_amount is not None else order.amount
        lines.append(f"\nAmount: <b>₹{payable:.2f}</b>  •  Order: <b>#{order.id}</b>")
        lines.append("After paying, tap “✅ I have paid”. Your key is sent here after payment is verified.")
    return "\n".join(lines)


def order_created_intro(order):
    plan = f" ({esc(order.plan_label)})" if order.plan_label else ""
    if (order.fulfilment_source or "local") == "supplier":
        return (f"🧾 Order <b>#{order.id}</b>{plan} created.\n\n"
                "Your key will be delivered here after payment is confirmed.")
    return f"🧾 Order <b>#{order.id}</b>{plan} created. One key is reserved for you."


def send_payment_options(token, db, chat_id, order, customer_name=""):
    """FamGateway checkout when configured; otherwise manual UPI/Paytm.
    A FamGateway failure never cancels the order or releases the key."""
    method = services.get_famgateway_method(db)
    if services.famgateway_configured(method):
        try:
            order = services.start_famgateway_payment(db, order, customer_name=customer_name)
        except Exception as exc:
            safe_error = str(exc) if isinstance(exc, famgateway.FamGatewayError) else type(exc).__name__
            services.log(db, "famgateway_order_failed", f"Order #{order.id}: {safe_error}")
            db.commit()
            services.notify_admin_alert(
                db,
                f"⚠️ FamGateway checkout could not be created for order #{order.id}. "
                "The customer was shown manual payment details and a retry button.")
            _send(
                token, chat_id,
                f"{order_created_intro(order)}\n\n"
                "Automatic checkout could not be created right now. You can retry, "
                f"or pay manually:\n\n{payment_text(db, order)}",
                [[btn("🔄 Retry automatic payment", f"retry:{order.id}")],
                 [btn("✅ I have paid", f"paid:{order.id}")]],
            )
            return
        payable = order.provider_payable_amount if order.provider_payable_amount is not None else order.amount
        buttons = [[{"text": f"💳 Pay ₹{payable:.2f} now", "url": order.provider_checkout_url}]]
        if order.provider_qr_url:
            buttons.append([{"text": "📷 Open payment QR", "url": order.provider_qr_url}])
        buttons.append([btn("✅ I have paid", f"paid:{order.id}")])
        _send(
            token, chat_id,
            f"{order_created_intro(order)}\n\n"
            f"Please pay exactly <b>₹{payable:.2f}</b> using the button below. "
            "The payment link is valid for about 5 minutes.\n"
            "After successful payment, your key is sent here automatically. "
            "If it does not arrive in a few minutes, tap “✅ I have paid”.",
            buttons,
        )
        return
    _send(
        token, chat_id,
        f"{order_created_intro(order)}\n\n{payment_text(db, order)}",
        [[btn("✅ I have paid", f"paid:{order.id}")]],
    )


# ---------- shop ----------

def _is_reseller(db, telegram_id):
    user = _user(db, telegram_id)
    return bool(user and user.is_reseller and user.reseller_status == "approved")


def show_device_menu(token, db, chat_id):
    buttons = []
    for device in services.DEVICE_TYPES:
        buttons.append([btn(f"📱 {services.DEVICE_LABELS[device]}", f"dev:{device}")])
    buttons.append([btn("🏠 Main Menu", "menu")])
    _send(token, chat_id, "🛍️ Choose your device type:", buttons)


def show_shop(tg_token, db, chat_id, telegram_id=None, device=None):
    """Device-filtered product list. Legacy callers without device get the
    full product list (buy: callbacks create a direct-payment order)."""
    products = (db.query(models.Product).filter_by(active=True)
                .order_by(models.Product.display_position, models.Product.name).all())
    if device and device != "all":
        products = [p for p in products
                    if device in services.product_device_types(p)
                    or "all" in services.product_device_types(p)]
    if not products:
        _send(
            tg_token, chat_id,
            "No products available for this device right now. Please check again later.",
            [[btn("🏠 Main Menu", "menu")]])
        return
    is_reseller = _is_reseller(db, telegram_id) if telegram_id else False
    buttons = []
    for p in products:
        plans = services.active_plans(db, p.id)
        plan = plans[0] if plans else services.default_plan(db, p)
        price = services.plan_price_paise(plan, is_reseller)
        if (p.fulfilment_source or "local") == "supplier":
            available = services.product_supplier_ready(db, p, plan)
            suffix = " — ⚡ API Auto" if available else " — Unavailable"
        else:
            stock = sum(services.plan_stock(db, p, pl) for pl in plans) \
                if plans else services.available_stock(db, p.id)
            available = stock > 0
            suffix = f" — Stock: {stock}" if available else " — Out of stock"
        label = f"{p.name} — {services.rupees(price)}"
        if len(plans) > 1:
            label += f" ({len(plans)} plans)"
        buttons.append([btn(f"🎮 {label}{suffix}" if available else f"❌ {label}{suffix}",
                            f"prod:{p.id}" if available else "noop")])
    buttons.append([btn("🏠 Main Menu", "menu")])
    _send(tg_token, chat_id, "🛍️ Choose a product:", buttons)


def show_product(token, db, chat_id, telegram_id, product_id):
    product = db.get(models.Product, product_id)
    if product is None or not product.active:
        _send(token, chat_id, "This product is not available.")
        return
    is_reseller = _is_reseller(db, telegram_id)
    plans = services.active_plans(db, product.id) or [services.default_plan(db, product)]
    lines = [f"🎮 <b>{esc(product.name)}</b>"]
    if product.description:
        lines.append(esc(product.description))
    devices = ", ".join(
        (product.custom_device_label if d == "custom" and product.custom_device_label
         else services.DEVICE_LABELS.get(d, d))
        for d in services.product_device_types(product))
    lines.append(f"📱 Device: {esc(devices)}")
    lines.append(f"💰 Your balance: <b>{services.rupees(services.wallet_balance(db, telegram_id))}</b>"
                 + (" ⭐ Reseller prices" if is_reseller else ""))
    lines.append("\nChoose a plan:")
    buttons = []
    for plan in plans:
        price = services.plan_price_paise(plan, is_reseller)
        if (product.fulfilment_source or "local") == "supplier":
            available = services.product_supplier_ready(db, product, plan)
            badge = "⚡ API" if available else "Unavailable"
        else:
            stock = services.plan_stock(db, product, plan)
            available = stock > 0
            badge = f"Stock {stock}" if available else "Out of stock"
        label = f"{plan.duration_label} — {services.rupees(price)} ({badge})"
        buttons.append([btn(label if available else f"❌ {label}",
                            f"plan:{product.id}:{plan.id}" if available else "noop")])
    if product.channel_link:
        buttons.append([url_btn("📢 Product Channel", product.channel_link)])
    buttons.append([btn("⬅️ Back to Shop", "shop"), btn("🏠 Main Menu", "menu")])
    _send(token, chat_id, "\n".join(lines), buttons)


def show_plan_options(token, db, chat_id, telegram_id, product_id, plan_id):
    product = db.get(models.Product, product_id)
    plan = db.get(models.ProductPlan, plan_id)
    if product is None or plan is None or plan.product_id != product_id or not plan.active:
        _send(token, chat_id, "This plan is not available.")
        return
    is_reseller = _is_reseller(db, telegram_id)
    price = services.plan_price_paise(plan, is_reseller)
    balance = services.wallet_balance(db, telegram_id)
    text = (f"🎮 <b>{esc(product.name)}</b> — {esc(plan.duration_label)}\n"
            f"Price: <b>{services.rupees(price)}</b>"
            + (" ⭐ reseller price" if is_reseller and plan.reseller_price_paise is not None else "")
            + f"\n💰 Wallet balance: <b>{services.rupees(balance)}</b>\n\n"
            "Pay from wallet for instant delivery, or pay directly:")
    buttons = [
        [btn(f"👛 Pay from Wallet ({services.rupees(price)})",
             f"paywallet:{product_id}:{plan_id}")],
        [btn("💳 Pay Directly (UPI/Gateway)", f"paydirect:{product_id}:{plan_id}")],
        [btn("💰 Add Balance", "add_balance")],
        [btn("⬅️ Back", f"prod:{product_id}"), btn("🏠 Main Menu", "menu")],
    ]
    _send(token, chat_id, text, buttons)


# ---------- deposits in bot ----------

def show_add_balance(token, db, chat_id, telegram_id):
    settings = services.get_store_settings(db)
    balance = services.wallet_balance(db, telegram_id)
    amounts = [50, 100, 200, 500, 1000]
    buttons = []
    row = []
    for amount in amounts:
        row.append(btn(f"₹{amount}", f"dep_amt:{amount * 100}"))
        if len(row) == 3:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([btn("✏️ Custom Amount", "dep_custom")])
    buttons.append([btn("🏠 Main Menu", "menu")])
    _send(
        token, chat_id,
        f"💰 <b>Add Balance</b>\nCurrent balance: <b>{services.rupees(balance)}</b>\n"
        f"Minimum: {services.rupees(settings.min_deposit_paise)} • "
        f"Maximum: {services.rupees(settings.max_deposit_paise)}\n\nChoose an amount:",
        buttons)


def show_deposit_methods(token, db, chat_id, amount_paise):
    settings = services.get_store_settings(db)
    buttons = []
    method = services.get_famgateway_method(db)
    options = []
    if services.famgateway_configured(method):
        options.append(("famgateway",
                        btn("⚡ FamPay QR (Auto Verify)", f"dep_method:famgateway:{amount_paise}")))
    else:
        options.append(("famgateway",
                        btn("⚡ FamPay QR (Setup Needed)", "fam_not_setup")))
    options.append(("manual_upi",
                    btn("💳 Manual UPI", f"dep_method:manual_upi:{amount_paise}")))
    if settings.paytm_upi_id:
        options.append(("paytm_manual",
                        btn("💳 Paytm (Manual)", f"dep_method:paytm_manual:{amount_paise}")))
    primary = settings.primary_gateway or "famgateway"
    options.sort(key=lambda item: 0 if item[0] == primary else 1)
    buttons += [[button] for _, button in options]
    if settings.binance_enabled:
        buttons.append([btn("🪙 Binance (Manual)", f"dep_method:binance:{amount_paise}")])
    buttons.append([btn("🏠 Main Menu", "menu")])
    _send(
        token, chat_id,
        f"💰 Deposit <b>{services.rupees(amount_paise)}</b>\nChoose payment method:",
        buttons)


def start_deposit_flow(token, db, chat_id, telegram_id, username, amount_paise, method):
    settings = services.get_store_settings(db)
    try:
        deposit = services.create_deposit(db, telegram_id, username,
                                          amount_paise, method=method)
    except ValueError as exc:
        _send(token, chat_id, f"⚠️ {esc(exc)}")
        return
    expiry = int(settings.deposit_qr_expiry_minutes or 15)
    if method == "famgateway":
        try:
            deposit = services.start_famgateway_deposit(
                db, deposit, customer_name=username)
        except Exception as exc:
            safe = str(exc) if isinstance(exc, famgateway.FamGatewayError) else type(exc).__name__
            services.log(db, "famgateway_deposit_failed", f"Deposit #{deposit.id}: {safe}")
            db.commit()
            _send(
                token, chat_id,
                "⚠️ FamPay QR could not be created right now.\n"
                f"Reason: {esc(safe)}\n\n"
                "Admin: check FamGateway API key, public website URL and "
                "FamGateway account setup in the dashboard. "
                "Please try Manual UPI from Add Balance.",
                [[btn("💰 Add Balance", "add_balance")],
                 [btn("🏠 Main Menu", "menu")]])
            return
        payable = deposit.provider_payable_amount or deposit.amount
        buttons = [[{"text": f"💳 Pay ₹{payable:.2f} now",
                     "url": deposit.provider_checkout_url}]]
        buttons.append([btn("🔄 Check payment status", f"dep_paid:{deposit.id}")])
        buttons.append([btn("🏠 Main Menu", "menu")])
        caption = (
            f"💰 <b>Add Balance #{deposit.id}</b>\n"
            f"Scan this FamPay/FamGateway QR and pay exactly <b>₹{payable:.2f}</b> "
            f"within about {expiry} minutes.\n\n"
            "✅ After payment, balance is confirmed and credited automatically. "
            "No need to tap I have paid.")
        if deposit.provider_qr_url:
            try:
                telegram_api.send_photo(
                    token, chat_id, deposit.provider_qr_url, caption, buttons)
                return
            except Exception as exc:
                log.warning("Could not send FamGateway QR URL photo: %s", exc)
        # FamGateway sometimes returns only a UPI intent, or Telegram cannot
        # fetch its QR URL. Generate the same QR ourselves and upload it.
        if deposit.provider_upi_intent:
            try:
                import segno
                buf = io.BytesIO()
                segno.make(deposit.provider_upi_intent, error="m").save(
                    buf, kind="png", scale=8, border=2)
                telegram_api.send_photo_bytes(
                    token, chat_id, buf.getvalue(), caption, buttons,
                    filename=f"fampay-qr-{deposit.id}.png")
                return
            except Exception as exc:
                log.warning("Could not generate/send FamPay QR PNG: %s", exc)
        if deposit.provider_qr_url:
            buttons.insert(1, [{"text": "📷 Open payment QR",
                                "url": deposit.provider_qr_url}])
        _send(token, chat_id, caption, buttons)
        return
    if method == "binance":
        lines = [f"🪙 <b>Binance Deposit #{deposit.id}</b>",
                 f"Amount: <b>{services.rupees(amount_paise)}</b>"]
        if settings.binance_usdt_rate:
            usdt = (amount_paise / 100) / settings.binance_usdt_rate
            lines.append(f"Pay approx: <b>{usdt:.2f} USDT</b> "
                         f"(rate ₹{settings.binance_usdt_rate}/USDT)")
        if settings.binance_pay_id:
            lines.append(f"Binance Pay ID: <code>{esc(settings.binance_pay_id)}</code>")
        if settings.binance_support:
            lines.append(esc(settings.binance_support))
        lines.append(f"⏰ Complete within {expiry} minutes, then tap “✅ I have paid”.")
        lines.append("Manual verification by admin — balance credits after approval.")
    elif method == "paytm_manual":
        lines = [f"💳 <b>Paytm (Manual) Deposit #{deposit.id}</b>",
                 f"Amount: <b>{services.rupees(amount_paise)}</b>",
                 f"Pay by UPI to: <code>{esc(settings.paytm_upi_id)}</code>"]
        if settings.paytm_instructions:
            lines.append(esc(settings.paytm_instructions))
        lines.append(f"⏰ Complete within {expiry} minutes, then tap “✅ I have paid”.")
        lines.append("Manual verification by admin — balance credits after approval.")
    else:
        upi_method = (db.query(models.PaymentMethod)
                      .filter_by(method_type="upi", active=True)
                      .order_by(models.PaymentMethod.id.desc()).first())
        lines = [f"💳 <b>Manual UPI Deposit #{deposit.id}</b>",
                 f"Amount: <b>{services.rupees(amount_paise)}</b>"]
        if upi_method and upi_method.upi_id:
            lines.append(f"Pay by UPI to: <code>{esc(upi_method.upi_id)}</code>")
            if upi_method.instructions:
                lines.append(esc(upi_method.instructions))
        else:
            lines.append("Payment details will be shared by the admin.")
        lines.append(f"⏰ Complete within {expiry} minutes, then tap “✅ I have paid”.")
        lines.append("Manual verification by admin — balance credits after approval.")
    _send(
        token, chat_id, "\n".join(lines),
        [[btn("✅ I have paid", f"dep_paid:{deposit.id}")],
         [btn("🏠 Main Menu", "menu")]])


# ---------- profile / history / referral / etc ----------

def show_profile(token, db, chat_id, telegram_id):
    user = _user(db, telegram_id)
    balance = services.wallet_balance(db, telegram_id)
    referral_count = db.query(models.BotUser).filter_by(
        referred_by_telegram_id=telegram_id).count()
    orders = db.query(models.Order).filter_by(telegram_user_id=telegram_id).count()
    status = "⭐ Reseller" if _is_reseller(db, telegram_id) else "👤 Member"
    if user and user.reseller_status == "pending":
        status += " (reseller request pending)"
    _send(
        token, chat_id,
        f"👤 <b>My Profile</b>\n"
        f"Name: {esc(user.first_name if user else '')}\n"
        f"Username: @{esc(user.username if user else '')}\n"
        f"Telegram ID: <code>{telegram_id}</code>\n"
        f"Status: {status}\n"
        f"💰 Wallet balance: <b>{services.rupees(balance)}</b>\n"
        f"🧾 Total orders: {orders}\n"
        f"👥 Referrals: {referral_count}\n"
        f"🌐 Language: {(user.language if user else 'en')}",
        [[btn("💰 Add Balance", "add_balance"), btn("📜 All History", "history")],
         [btn("🏠 Main Menu", "menu")]])


def show_history(token, db, chat_id, telegram_id):
    orders = (db.query(models.Order).filter_by(telegram_user_id=telegram_id)
              .order_by(models.Order.id.desc()).limit(10).all())
    deposits = (db.query(models.Deposit).filter_by(telegram_user_id=telegram_id)
                .order_by(models.Deposit.id.desc()).limit(5).all())
    ledger = (db.query(models.WalletLedger).filter_by(telegram_user_id=telegram_id)
              .order_by(models.WalletLedger.id.desc()).limit(5).all())
    keys = (db.query(models.LicenseKey)
            .filter_by(sold_to_user_id=telegram_id, status="sold")
            .order_by(models.LicenseKey.id.desc()).limit(10).all())
    lines = ["📜 <b>All History</b>", "", "🧾 <b>Orders</b>"]
    lines += [f"#{o.id} {esc(o.product.name if o.product else '')} "
              f"{esc(o.plan_label)} — {services.rupees(o.amount_paise or services.to_paise(o.amount))} — {o.status}"
              for o in orders] or ["No orders yet."]
    lines += ["", "💰 <b>Deposits</b>"]
    lines += [f"#{d.id} {services.rupees(d.amount_paise)} via {d.method} — {d.status}"
              for d in deposits] or ["No deposits yet."]
    lines += ["", "👛 <b>Wallet</b>"]
    lines += [f"{'+' if e.delta_paise > 0 else ''}{services.rupees(e.delta_paise)} "
              f"({esc(e.type)}) → {services.rupees(e.balance_after_paise)}"
              for e in ledger] or ["No wallet activity yet."]
    if keys:
        lines += ["", "🔑 <b>My Keys</b>"]
        lines += [f"🎮 {esc(k.product.name if k.product else '')}\n<code>{esc(k.key_value)}</code>"
                  for k in keys]
    _send(token, chat_id, "\n".join(lines),
                              [[btn("🏠 Main Menu", "menu")]])


def show_referral(token, db, chat_id, telegram_id):
    settings = services.get_store_settings(db)
    user = _user(db, telegram_id)
    count = db.query(models.BotUser).filter_by(
        referred_by_telegram_id=telegram_id).count()
    link = services.bot_link(db, f"ref_{telegram_id}")
    _send(
        token, chat_id,
        f"👥 <b>Referral</b>\n\nYour referral link:\n<code>{esc(link)}</code>\n\n"
        f"Total referrals: <b>{count}</b>\n"
        f"Referral earnings: <b>{services.rupees(user.referral_earnings_paise if user else 0)}</b>\n"
        f"Bonus per referral: <b>{services.rupees(settings.referral_bonus_paise)}</b> "
        "(credited after their first deposit/purchase)",
        [[{"text": "📤 Share Referral Link",
           "url": f"https://t.me/share/url?url={link}"}],
         [btn("🏠 Main Menu", "menu")]])


def show_top5(token, db, chat_id):
    rows = services.top_sellers_monthly(db, limit=5)
    if not rows:
        text = "🏆 <b>Top 5 Sellers Monthly</b>\n\nNo sales yet this month."
    else:
        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
        lines = ["🏆 <b>Top 5 Sellers Monthly</b>", ""]
        for i, row in enumerate(rows):
            lines.append(f"{medals[i]} {esc(row['masked_name'])} "
                         f"({esc(row['masked_id'])}) — {row['orders']} orders — "
                         f"{services.rupees(row['amount_paise'])}")
        text = "\n".join(lines)
    _send(token, chat_id, text, [[btn("🏠 Main Menu", "menu")]])


def show_language(token, db, chat_id, telegram_id):
    _send(
        token, chat_id, _texts(db, telegram_id)["choose_language"],
        [[btn("🇬🇧 English", "lang:en")],
         [btn("🇮🇳 हिन्दी", "lang:hi")],
         [btn("🇮🇳 தமிழ்", "lang:ta")],
         [btn("🏠 Main Menu", "menu")]])


# ---------- update handlers ----------

def _banned(db, telegram_id):
    user = _user(db, telegram_id)
    return bool(user and user.banned)


def _block_if_banned(token, db, chat_id, telegram_id):
    if _banned(db, telegram_id):
        _send(token, chat_id, _texts(db, telegram_id)["banned"])
        return True
    return False


def handle_start_payload(token, db, conn, chat_id, telegram_id, username, payload):
    """Deep links: ref_<id>, product_<id>, product_<id>_<planid>."""
    payload = (payload or "").strip()
    if payload.startswith("ref_"):
        try:
            referrer_id = int(payload[4:])
        except ValueError:
            referrer_id = 0
        if referrer_id and services.apply_referral(db, telegram_id, referrer_id):
            _send(
                token, chat_id, "🎉 Referral recorded! Welcome to the store.")
        send_main_menu(token, db, conn, chat_id, telegram_id)
        return
    if payload.startswith("product_"):
        parts = payload.split("_")
        try:
            product_id = int(parts[1])
            plan_id = int(parts[2]) if len(parts) > 2 else None
        except (ValueError, IndexError):
            send_main_menu(token, db, conn, chat_id, telegram_id)
            return
        if plan_id:
            show_plan_options(token, db, chat_id, telegram_id, product_id, plan_id)
        else:
            show_product(token, db, chat_id, telegram_id, product_id)
        return
    send_main_menu(token, db, conn, chat_id, telegram_id)


def handle_message(token, db, conn, msg):
    chat_id = msg["chat"]["id"]
    user = msg.get("from", {})
    telegram_id = user.get("id")
    username = user.get("username", "")
    services.upsert_bot_user(db, telegram_id, username, user.get("first_name", ""))
    text = (msg.get("text") or "").strip()

    # Pending conversation state (custom deposit amount).
    bot_user = _user(db, telegram_id)
    if bot_user and bot_user.pending_action == "deposit_amount" \
            and not text.startswith("/"):
        bot_user.pending_action = ""
        db.commit()
        if _block_if_banned(token, db, chat_id, telegram_id):
            return
        try:
            amount_paise = services.to_paise(text.replace("₹", "").replace(",", ""))
            if amount_paise <= 0:
                raise ValueError
        except Exception:
            _send(
                token, chat_id, "⚠️ Please send a valid amount, for example 200.")
            return
        settings = services.get_store_settings(db)
        if amount_paise < int(settings.min_deposit_paise or 0) or (
                settings.max_deposit_paise
                and amount_paise > int(settings.max_deposit_paise)):
            _send(
                token, chat_id,
                f"⚠️ Amount must be between {services.rupees(settings.min_deposit_paise)} "
                f"and {services.rupees(settings.max_deposit_paise)}.")
            return
        show_deposit_methods(token, db, chat_id, amount_paise)
        return

    if text.startswith("/start"):
        payload = text.split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else ""
        handle_start_payload(token, db, conn, chat_id, telegram_id, username, payload)
    elif text.startswith("/menu"):
        send_main_menu(token, db, conn, chat_id, telegram_id)
    elif text.startswith("/shop"):
        show_device_menu(token, db, chat_id)
    elif text.startswith("/balance"):
        show_profile(token, db, chat_id, telegram_id)
    elif text.startswith("/myid"):
        _send(token, chat_id, f"Your Telegram user ID: <code>{telegram_id}</code>")
    else:
        _send(token, chat_id, "Please use the menu 👇",
                                  main_menu(db, conn, telegram_id))


def _direct_order(token, db, chat_id, telegram_id, username, first_name,
                  product_id, plan_id=None):
    if _block_if_banned(token, db, chat_id, telegram_id):
        return
    order = services.create_order(db, telegram_id, username, product_id,
                                  plan_id=plan_id)
    if order is None:
        _send(token, chat_id, "Sorry, that product/plan is not available right now.")
        return
    send_payment_options(token, db, chat_id, order,
                         customer_name=first_name or username or "")
    services.notify_admin_alert(
        db, f"🧾 New order #{order.id} — ₹{order.amount} — user {telegram_id} @{username}")


def _handle_callback_inner(token, db, conn, cb):
    chat_id = cb["message"]["chat"]["id"]
    user = cb.get("from", {})
    telegram_id = user.get("id")
    username = user.get("username", "")
    first_name = user.get("first_name", "")
    data = cb.get("data", "")
    services.upsert_bot_user(db, telegram_id, username, first_name)
    try:
        telegram_api.call(token, "answerCallbackQuery", http_timeout=15, callback_query_id=cb["id"])
    except Exception:
        pass

    settings = services.get_store_settings(db)

    if data == "noop":
        return
    if data == "menu":
        send_main_menu(token, db, conn, chat_id, telegram_id)
    elif data == "shop":
        show_device_menu(token, db, chat_id)
    elif data.startswith("dev:"):
        show_shop(token, db, chat_id, telegram_id=telegram_id,
                  device=data.split(":", 1)[1])
    elif data.startswith("prod:"):
        show_product(token, db, chat_id, telegram_id, int(data.split(":", 1)[1]))
    elif data.startswith("plan:"):
        _, product_id, plan_id = data.split(":")
        show_plan_options(token, db, chat_id, telegram_id,
                          int(product_id), int(plan_id))
    elif data.startswith("paywallet:"):
        if _block_if_banned(token, db, chat_id, telegram_id):
            return
        if _rate_limited(telegram_id, "buy", 2):
            _send(token, chat_id, "⏳ Please wait a moment and try again.")
            return
        _, product_id, plan_id = data.split(":")
        outcome = services.buy_with_wallet(
            db, telegram_id, username, int(product_id), plan_id=int(plan_id))
        if outcome.get("reason") == "insufficient_balance":
            texts = _texts(db, telegram_id)
            _send(
                token, chat_id,
                f"⚠️ {texts['insufficient']}\n"
                f"Needed: <b>{services.rupees(outcome.get('needed_paise'))}</b> • "
                f"Balance: <b>{services.rupees(outcome.get('balance_paise'))}</b>\n"
                f"{texts['add_balance_first']}",
                [[btn("💰 Add Balance", "add_balance")],
                 [btn("💳 Pay Directly", f"paydirect:{product_id}:{plan_id}")],
                 [btn("🏠 Main Menu", "menu")]])
        elif outcome.get("delivered"):
            _send(
                token, chat_id,
                f"✅ Paid from wallet. New balance: "
                f"<b>{services.rupees(services.wallet_balance(db, telegram_id))}</b>",
                [[btn("🏠 Main Menu", "menu")]])
        elif outcome.get("review"):
            _send(
                token, chat_id,
                "✅ Paid from wallet. Delivery is being checked by the admin "
                "and your key will arrive here soon.",
                [[btn("🏠 Main Menu", "menu")]])
        else:
            _send(token, chat_id, "Sorry, that plan is not available right now.")
    elif data.startswith("paydirect:"):
        if _rate_limited(telegram_id, "buy", 2):
            _send(token, chat_id, "⏳ Please wait a moment and try again.")
            return
        _, product_id, plan_id = data.split(":")
        _direct_order(token, db, chat_id, telegram_id, username, first_name,
                      int(product_id), plan_id=int(plan_id))
    elif data.startswith("buy:"):  # legacy direct-buy callback
        _direct_order(token, db, chat_id, telegram_id, username, first_name,
                      int(data.split(":", 1)[1]))
    elif data == "check_update":
        if settings.update_channel_link:
            _send(
                token, chat_id, "🔄 <b>Check Update</b>\nJoin our update channel for latest stock & offers:",
                [[url_btn("📢 Update Channel", settings.update_channel_link)],
                 [btn("🏠 Main Menu", "menu")]])
        else:
            _send(token, chat_id, "🔄 No update channel configured yet.",
                                      [[btn("🏠 Main Menu", "menu")]])
    elif data == "add_balance":
        if not _block_if_banned(token, db, chat_id, telegram_id):
            show_add_balance(token, db, chat_id, telegram_id)
    elif data.startswith("dep_amt:"):
        if not _block_if_banned(token, db, chat_id, telegram_id):
            show_deposit_methods(token, db, chat_id, int(data.split(":", 1)[1]))
    elif data == "dep_custom":
        if _block_if_banned(token, db, chat_id, telegram_id):
            return
        bot_user = _user(db, telegram_id)
        bot_user.pending_action = "deposit_amount"
        db.commit()
        _send(
            token, chat_id,
            f"✏️ Send the deposit amount in ₹ (for example 200).\n"
            f"Minimum {services.rupees(settings.min_deposit_paise)}, "
            f"maximum {services.rupees(settings.max_deposit_paise)}.")
    elif data == "fam_not_setup":
        _send(
            token, chat_id,
            "⚠️ <b>FamPay QR is not set up yet.</b>\n\n"
            "Admin must open the website dashboard → "
            "<b>UPI & Binance Payment / FamGateway</b>, enter the FamGateway "
            "API key and the public Render website URL, save, then try "
            "Add Balance again.\n\n"
            "Do not send the API key in Telegram or chat.",
            [[btn("💰 Add Balance", "add_balance")],
             [btn("🏠 Main Menu", "menu")]])
    elif data.startswith("dep_method:"):
        if _block_if_banned(token, db, chat_id, telegram_id):
            return
        if _rate_limited(telegram_id, "deposit", 3):
            _send(token, chat_id, "⏳ Please wait a moment and try again.")
            return
        _, method, amount_paise = data.split(":")
        start_deposit_flow(token, db, chat_id, telegram_id, username,
                           int(amount_paise), method)
    elif data.startswith("dep_paid:"):
        deposit_id = int(data.split(":", 1)[1])
        deposit = db.get(models.Deposit, deposit_id)
        if deposit is None or deposit.telegram_user_id != telegram_id:
            _send(token, chat_id, "Deposit not found.")
            return
        if deposit.status == "approved":
            _send(
                token, chat_id,
                f"✅ Deposit #{deposit.id} already credited. Balance: "
                f"<b>{services.rupees(services.wallet_balance(db, telegram_id))}</b>")
            return
        if deposit.method == "famgateway" and deposit.provider_order_id:
            try:
                outcome = services.check_famgateway_deposit(db, deposit)
                if outcome.get("credited") or outcome.get("duplicate"):
                    return
            except Exception:
                pass
        if not deposit.reference:
            deposit.reference = "customer_claimed_paid"
            db.commit()
        _send(
            token, chat_id,
            "Thanks! Payment checking is in progress. Your wallet will be "
            "credited here after verification/approval.")
        services.notify_admin_alert(
            db, f"💸 Deposit #{deposit.id} ({services.rupees(deposit.amount_paise)} "
                f"via {deposit.method}): customer says paid. Verify, then approve "
                f"deposit #{deposit.id} in the dashboard.")
    elif data == "profile":
        show_profile(token, db, chat_id, telegram_id)
    elif data == "history":
        show_history(token, db, chat_id, telegram_id)
    elif data == "referral":
        show_referral(token, db, chat_id, telegram_id)
    elif data == "how_to_use":
        lines = ["❓ <b>How To Use</b>"]
        if settings.how_to_use_text:
            lines.append(esc(settings.how_to_use_text))
        else:
            lines.append("1. Tap Shop / Store Product\n2. Choose device, product and plan\n"
                         "3. Pay from wallet or directly\n4. Your key arrives here instantly.")
        buttons = []
        if settings.how_to_use_link:
            buttons.append([url_btn("📖 How To Use Guide", settings.how_to_use_link)])
        buttons.append([btn("🏠 Main Menu", "menu")])
        _send(token, chat_id, "\n".join(lines), buttons)
    elif data == "reseller":
        bot_user = _user(db, telegram_id)
        if _is_reseller(db, telegram_id):
            _send(
                token, chat_id,
                "⭐ You are an approved reseller. Reseller prices are active in the shop.",
                [[btn("🛍️ Shop / Store Product", "shop")], [btn("🏠 Main Menu", "menu")]])
        elif bot_user and bot_user.reseller_status == "pending":
            _send(
                token, chat_id, "⏳ Your reseller request is pending admin approval.",
                [[btn("🏠 Main Menu", "menu")]])
        else:
            _send(
                token, chat_id,
                "⭐ <b>Upgrade To Reseller</b>\nGet special reseller prices on all plans. "
                "Send a request and admin will review it.",
                [[btn("⭐ Request Reseller Access", "reseller_request")],
                 [btn("🏠 Main Menu", "menu")]])
    elif data == "reseller_request":
        if _block_if_banned(token, db, chat_id, telegram_id):
            return
        if _rate_limited(telegram_id, "reseller", 10):
            _send(token, chat_id, "⏳ Please wait a moment and try again.")
            return
        try:
            result = services.request_reseller(db, telegram_id, username, first_name)
            _send(
                token, chat_id,
                "⭐ Reseller request sent! Admin will review and notify you here."
                if result["status"] == "pending" else "⭐ You are already a reseller.",
                [[btn("🏠 Main Menu", "menu")]])
        except ValueError as exc:
            _send(token, chat_id, f"⚠️ {esc(exc)}")
    elif data == "support":
        buttons = []
        if settings.support_username:
            buttons.append([url_btn(
                f"💬 @{settings.support_username.lstrip('@')}",
                f"https://t.me/{settings.support_username.lstrip('@')}")])
        buttons.append([btn("🏠 Main Menu", "menu")])
        _send(
            token, chat_id,
            "💬 <b>Support</b>\nMessage support with your order/deposit number and we will help you."
            if settings.support_username else "Support is not configured yet.",
            buttons)
        if not _rate_limited(telegram_id, "support", 30):
            services.notify_admin_alert(
                db, f"💬 Support request from user {telegram_id} @{username}")
    elif data == "lucky":
        if _block_if_banned(token, db, chat_id, telegram_id):
            return
        if _rate_limited(telegram_id, "lucky", 2):
            _send(token, chat_id, "⏳ Please wait a moment and try again.")
            return
        try:
            result = services.claim_lucky(db, telegram_id)
            _send(
                token, chat_id,
                f"🍀 <b>Lucky Gift!</b>\nYou won <b>{services.rupees(result['amount_paise'])}</b>\n"
                f"New balance: <b>{services.rupees(result['balance_paise'])}</b>",
                [[btn("🏠 Main Menu", "menu")]])
        except ValueError as exc:
            _send(token, chat_id, esc(exc),
                                      [[btn("🏠 Main Menu", "menu")]])
    elif data == "top5":
        show_top5(token, db, chat_id)
    elif data == "language":
        show_language(token, db, chat_id, telegram_id)
    elif data.startswith("lang:"):
        language = data.split(":", 1)[1]
        if language not in TEXTS:
            language = "en"
        bot_user = _user(db, telegram_id)
        bot_user.language = language
        db.commit()
        _send(token, chat_id, TEXTS[language]["language_set"],
                                  main_menu(db, conn, telegram_id))
    elif data == "payinfo":
        _send(token, chat_id, payment_text(db))
    elif data == "myorders":
        rows = (db.query(models.Order).filter_by(telegram_user_id=telegram_id)
                .order_by(models.Order.id.desc()).limit(10).all())
        _send(token, chat_id, "\n".join(
            f"Order #{o.id}: {o.product.name if o.product else ''} — ₹{o.amount} — "
            f"{o.status}" + (f" / {o.fulfilment_status}" if o.fulfilment_status in
                             ("failed", "unknown", "needs_review", "buying") else "")
            for o in rows) or "You have no orders yet.")
    elif data == "mykeys":
        rows = (db.query(models.LicenseKey).filter_by(sold_to_user_id=telegram_id, status="sold")
                .order_by(models.LicenseKey.id.desc()).limit(20).all())
        _send(token, chat_id, "\n".join(
            f"🎮 {k.product.name if k.product else ''}\n<code>{k.key_value}</code>" for k in rows
        ) or "You have no keys yet. Tap Shop / Store Product to get one.")
    elif data.startswith("retry:"):
        order_id = int(data.split(":", 1)[1])
        order = db.get(models.Order, order_id)
        if order and order.telegram_user_id == telegram_id and order.status in ("pending", "paid_claimed"):
            if order.status == "paid_claimed":
                order.status = "pending"
                db.commit()
            send_payment_options(token, db, chat_id, order,
                                 customer_name=first_name or username or "")
        else:
            _send(token, chat_id, "This order is already finished. Please start a new order if needed.")
    elif data.startswith("paid:"):
        order_id = int(data.split(":", 1)[1])
        order = db.get(models.Order, order_id)
        if order and order.telegram_user_id == telegram_id and order.status == "pending":
            if order.payment_provider == "FamGateway" and order.provider_order_id:
                try:
                    outcome = services.check_famgateway_payment(db, order)
                    if outcome.get("delivered") or outcome.get("duplicate") or outcome.get("review"):
                        return
                except Exception:
                    pass  # fall through to manual/admin checking
            order.status = "paid_claimed"
            services.log(db, "payment_claimed", f"Order #{order_id} user {telegram_id}")
            db.commit()
            _send(token, chat_id,
                                      "Thanks! Payment checking is in progress. Your key will arrive here soon.")
            services.notify_admin_alert(
                db,
                f"💸 Order #{order_id} (₹{order.amount}): customer says paid. "
                f"Check the payment, then approve order #{order_id} in the dashboard if it arrived.",
            )
        else:
            _send(token, chat_id, "This order is already being checked or finished.")



def handle_callback(token, db, conn, cb):
    message = cb.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    message_id = message.get("message_id")
    token_ctx = _EDIT_TARGET.set((chat_id, message_id) if chat_id and message_id else None)
    try:
        return _handle_callback_inner(token, db, conn, cb)
    finally:
        _EDIT_TARGET.reset(token_ctx)

def _poll_updates(token, offset, prepared_token):
    """Long-poll Telegram, self-healing an old webhook conflict.

    The dashboard already deletes any webhook on connect/reconnect, but the
    worker must also do it on startup/token change. Otherwise a webhook left
    by another panel makes every getUpdates call fail with 409 Conflict and
    the bot looks dead even though the worker is running.
    Returns (updates, prepared_token).
    """
    if prepared_token != token:
        telegram_api.delete_webhook(token)
        prepared_token = token
        log.info("Telegram webhook cleared; worker long polling is active")
    try:
        return telegram_api.get_updates(token, offset=offset), prepared_token
    except telegram_api.TelegramError as exc:
        message = str(exc).lower()
        if "409" not in message and "webhook" not in message and "conflict" not in message:
            raise
        log.warning("Telegram polling conflict; clearing webhook and retrying once")
        telegram_api.delete_webhook(token)
        return telegram_api.get_updates(token, offset=offset), token



_RUNNER_ID = f"worker-{uuid.uuid4().hex}"
_LAST_FAMGATEWAY_AUTO_CHECK = 0.0


def _heartbeat_age_seconds(conn):
    heartbeat = conn.last_heartbeat
    if not heartbeat:
        return None
    if heartbeat.tzinfo is None:
        heartbeat = heartbeat.replace(tzinfo=dt.timezone.utc)
    return (models.now() - heartbeat).total_seconds()


def poll_once(db, prepared_token="", runner_id=None, claim_stale_seconds=75):
    """Run one bot polling cycle.

    Only one runner polls at a time: the separate worker when it is alive,
    otherwise the web service's embedded fallback. This is the fix for
    "website connected the bot but no Telegram message arrives" when only
    the Render web service was deployed and the worker service is missing
    or stopped. Returns (prepared_token, sleep_seconds).
    """
    runner_id = runner_id or _RUNNER_ID
    try:
        conn = services.get_connection(db)
        try:
            token = crypto.decrypt(conn.bot_token_enc) if conn.bot_token_enc else ""
        except Exception:
            conn.last_heartbeat = models.now()
            conn.runner_id = runner_id
            conn.status = "error"
            conn.last_error = (
                "Saved bot token could not be decrypted. "
                "Check that web and worker use the same SECRET_KEY, "
                "then reconnect the bot in Store Settings."
            )
            db.commit()
            log.error("Saved bot token could not be decrypted; check SECRET_KEY matches web service")
            return "", 10

        if not conn.connected or not token:
            conn.last_heartbeat = models.now()
            conn.runner_id = ""
            conn.status = "disconnected"
            conn.last_error = "" if not conn.connected else "No bot token saved. Connect the bot in Store Settings."
            db.commit()
            return "", 10

        age = _heartbeat_age_seconds(conn)
        if conn.runner_id and conn.runner_id != runner_id and age is not None and age < claim_stale_seconds:
            # Another runner (worker or web fallback) is actively polling.
            return prepared_token, 2

        # Claim polling for this runner before the long poll.
        conn.runner_id = runner_id
        conn.last_heartbeat = models.now()
        conn.status = "online"
        db.commit()

        global _LAST_FAMGATEWAY_AUTO_CHECK
        if time.time() - _LAST_FAMGATEWAY_AUTO_CHECK >= 15:
            _LAST_FAMGATEWAY_AUTO_CHECK = time.time()
            try:
                services.auto_confirm_famgateway_payments(db, limit=10)
            except Exception:
                log.exception("FamGateway auto-confirm check failed")
        try:
            services.expire_famgateway_orders(db)
        except Exception:
            log.exception("FamGateway expiry check failed")
        try:
            services.process_broadcast_queue(db, limit=20)
        except Exception:
            log.exception("Broadcast queue processing failed")

        resp, prepared_token = _poll_updates(
            token, conn.update_offset or 0, prepared_token)
        for update in resp or []:
            conn.update_offset = update["update_id"] + 1
            db.commit()
            try:
                if "message" in update:
                    handle_message(token, db, conn, update["message"])
                elif "callback_query" in update:
                    handle_callback(token, db, conn, update["callback_query"])
            except Exception as exc:
                log.exception("Update handling failed: %s", exc)
        conn.last_heartbeat = models.now()
        conn.last_error = ""
        conn.status = "online"
        db.commit()
        return prepared_token, 0
    except Exception as exc:
        log.exception("Bot worker error: %s", exc)
        try:
            conn = services.get_connection(db)
            # Do not steal/overwrite a fresh claim from another runner on error.
            age = _heartbeat_age_seconds(conn)
            if not conn.runner_id or conn.runner_id == runner_id or age is None or age >= claim_stale_seconds:
                conn.runner_id = runner_id
                conn.status = "error"
                conn.last_error = str(exc)[:500]
                conn.last_heartbeat = models.now()
                db.commit()
        except Exception:
            pass
        return prepared_token, 5


def run():
    init_db()
    log.info("Bot worker starting")
    prepared_token = ""
    while True:
        db = SessionLocal()
        try:
            prepared_token, sleep_seconds = poll_once(db, prepared_token)
        finally:
            db.close()
        if sleep_seconds:
            time.sleep(sleep_seconds)


if __name__ == "__main__":
    run()
