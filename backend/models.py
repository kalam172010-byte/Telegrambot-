import datetime as dt

from sqlalchemy import (Boolean, Column, DateTime, Float, ForeignKey, Integer,
                        String, Text, UniqueConstraint)
from sqlalchemy.orm import relationship

from .database import Base


def now():
    return dt.datetime.now(dt.timezone.utc)


class BotConnection(Base):
    __tablename__ = "bot_connection"
    id = Column(Integer, primary_key=True, default=1)
    bot_token_enc = Column(Text, default="")
    api_key_enc = Column(Text, default="")
    admin_chat_ids = Column(String(500), default="")  # comma separated
    bot_username = Column(String(200), default="")
    bot_id = Column(Integer, nullable=True)
    connected = Column(Boolean, default=False)  # admin intent: worker should run
    status = Column(String(50), default="disconnected")  # disconnected|connecting|online|error
    last_heartbeat = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, default="")
    update_offset = Column(Integer, default=0)
    runner_id = Column(String(80), default="")  # web fallback or worker process currently polling
    updated_at = Column(DateTime(timezone=True), default=now, onupdate=now)


class ConnectionVault(Base):
    """Permanent desired-state snapshot for external connections.

    One row per connection kind ("telegram_bot" / "famgateway" /
    "kalam_pay" / "builtin_fampay" / "gateway_primary"). Secrets are
    stored only encrypted (same scheme as live rows); metadata_json holds
    non-secret settings. desired_state is connected/active for a connection
    Kalam saved, or disconnected/deleted/inactive only after he explicitly
    disconnects/deletes/disables it. Startup restore must never resurrect a
    tombstoned connection.
    """
    __tablename__ = "connection_vault"
    id = Column(Integer, primary_key=True)
    kind = Column(String(50), unique=True, nullable=False, index=True)
    desired_state = Column(String(30), default="none")  # connected|active|disconnected|deleted|inactive|none
    primary_secret_enc = Column(Text, default="")  # bot token / FamGateway API key
    secondary_secret_enc = Column(Text, default="")  # bot API key / webhook secret
    metadata_json = Column(Text, default="{}")
    updated_at = Column(DateTime(timezone=True), default=now, onupdate=now)


class Product(Base):
    __tablename__ = "products"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    platform = Column(String(100), default="")
    description = Column(Text, default="")
    price = Column(Float, nullable=False, default=0)  # INR
    active = Column(Boolean, default=True)
    # local = deliver from LicenseKey stock; supplier = buy one key from
    # BantiBhaiya only after the customer's payment has been confirmed.
    fulfilment_source = Column(String(30), default="local")
    # One supplier PID for every duration/plan of this product.
    supplier_product_id = Column(String(200), default="")
    supplier_duration = Column(String(200), default="")  # legacy/default plan
    # JSON list, e.g. ["all"] or ["android_non_root", "ios"].
    device_types = Column(Text, default='["all"]')
    custom_device_label = Column(String(200), default="")
    display_position = Column(Integer, default=0)
    custom_emoji_id = Column(String(100), default="")
    channel_link = Column(String(500), default="")
    created_at = Column(DateTime(timezone=True), default=now)
    keys = relationship("LicenseKey", back_populates="product")
    plans = relationship("ProductPlan", back_populates="product")


class ProductPlan(Base):
    """One duration/price option of a product. Money is integer paise."""
    __tablename__ = "product_plans"
    id = Column(Integer, primary_key=True)
    product_id = Column(ForeignKey("products.id"), nullable=False, index=True)
    duration_label = Column(String(200), nullable=False, default="Default")
    user_price_paise = Column(Integer, nullable=False, default=0)
    reseller_price_paise = Column(Integer, nullable=True)
    # Exact duration string sent to the supplier for this plan.
    remote_duration = Column(String(200), default="")
    active = Column(Boolean, default=True)
    position = Column(Integer, default=0)
    created_at = Column(DateTime(timezone=True), default=now)
    updated_at = Column(DateTime(timezone=True), default=now, onupdate=now)
    product = relationship("Product", back_populates="plans")


class LicenseKey(Base):
    __tablename__ = "license_keys"
    id = Column(Integer, primary_key=True)
    product_id = Column(ForeignKey("products.id"), nullable=False)
    # Optional plan-specific stock; NULL = legacy product-level stock.
    plan_id = Column(ForeignKey("product_plans.id"), nullable=True, index=True)
    key_value = Column(String(500), nullable=False, unique=True)
    price = Column(Float, nullable=True)  # optional per-key price override (INR)
    status = Column(String(30), default="available")  # available|reserved|sold|disabled
    source = Column(String(30), default="local")  # local|supplier|manual
    supplier_reference = Column(String(300), default="")
    is_reseller = Column(Boolean, default=False)
    reseller_name = Column(String(200), default="")
    expires_at = Column(DateTime(timezone=True), nullable=True)
    order_id = Column(Integer, nullable=True)
    sold_to_user_id = Column(Integer, nullable=True)  # telegram user id
    created_at = Column(DateTime(timezone=True), default=now)
    sold_at = Column(DateTime(timezone=True), nullable=True)
    product = relationship("Product", back_populates="keys")


class BotUser(Base):
    __tablename__ = "bot_users"
    id = Column(Integer, primary_key=True)
    telegram_id = Column(Integer, unique=True, nullable=False)
    username = Column(String(200), default="")
    first_name = Column(String(200), default="")
    # Wallet / reseller / moderation / referral state. Money is paise.
    wallet_balance_paise = Column(Integer, default=0, nullable=False)
    is_reseller = Column(Boolean, default=False)
    # none|pending|approved|rejected|disabled
    reseller_status = Column(String(30), default="none")
    reseller_requested_at = Column(DateTime(timezone=True), nullable=True)
    reseller_note = Column(Text, default="")
    banned = Column(Boolean, default=False)
    language = Column(String(10), default="en")  # en|hi|ta
    referred_by_telegram_id = Column(Integer, nullable=True, index=True)
    referral_earnings_paise = Column(Integer, default=0)
    # True once the referrer bonus for this user has been paid (exactly once).
    referral_bonus_paid = Column(Boolean, default=False)
    last_lucky_at = Column(DateTime(timezone=True), nullable=True)
    # Bot conversation state, e.g. pending_action="deposit_amount".
    pending_action = Column(String(100), default="")
    pending_data = Column(Text, default="")
    created_at = Column(DateTime(timezone=True), default=now)
    last_seen_at = Column(DateTime(timezone=True), default=now, onupdate=now)


class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True)
    telegram_user_id = Column(Integer, nullable=False)
    username = Column(String(200), default="")
    product_id = Column(ForeignKey("products.id"), nullable=False)
    plan_id = Column(ForeignKey("product_plans.id"), nullable=True, index=True)
    plan_label = Column(String(200), default="")
    license_key_id = Column(Integer, nullable=True)
    amount = Column(Float, nullable=False)  # legacy INR float, kept in sync
    amount_paise = Column(Integer, nullable=True)
    # wallet|famgateway
    payment_source = Column(String(50), default="")
    buyer_is_reseller = Column(Boolean, default=False)
    status = Column(String(30), default="pending")
    # pending|paid_claimed|delivered|rejected|failed
    # Optional automatic-payment provider session (FamGateway). The provider
    # order ID links a signed webhook back to this internal order.
    payment_provider = Column(String(100), default="")
    provider_order_id = Column(String(200), nullable=True, unique=True, index=True)
    provider_checkout_url = Column(Text, default="")
    provider_qr_url = Column(Text, default="")
    provider_upi_intent = Column(Text, default="")
    provider_payable_amount = Column(Float, nullable=True)
    provider_status = Column(String(50), default="")
    provider_expires_at = Column(DateTime(timezone=True), nullable=True)
    # Supplier fulfilment snapshot/state. The supplier is called only after a
    # confirmed payment; status transitions are used as an atomic claim so
    # duplicate webhooks/admin actions cannot buy twice.
    fulfilment_source = Column(String(30), default="local")
    supplier_product_id = Column(String(200), default="")
    supplier_duration = Column(String(200), default="")
    fulfilment_status = Column(String(40), default="not_required")
    # not_required|awaiting_payment|buying|delivered|failed|unknown|needs_review|cancelled
    supplier_attempt_count = Column(Integer, default=0)
    supplier_reference = Column(String(300), default="")
    supplier_cost = Column(Float, nullable=True)
    supplier_balance = Column(Float, nullable=True)
    supplier_error = Column(Text, default="")
    supplier_response_meta_enc = Column(Text, default="")
    payment_confirmed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=now)
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    product = relationship("Product")


class PaymentMethod(Base):
    __tablename__ = "payment_methods"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    method_type = Column(String(30), default="famgateway")
    upi_id = Column(String(200), default="")
    gateway_name = Column(String(100), default="")
    api_key_enc = Column(Text, default="")
    webhook_secret_enc = Column(Text, default="")
    instructions = Column(Text, default="")
    # Public HTTPS origin of this deployed app, used to build the FamGateway
    # webhook/redirect URLs. It never contains a secret.
    public_base_url = Column(String(500), default="")
    # Kalam Pay only: base URL of Kalam's own deployed gateway site.
    gateway_base_url = Column(String(500), default="")
    # Built-in FamPay gateway only (IMAP auto-verification inside this site).
    payee_name = Column(String(200), default="")
    gmail_address = Column(String(320), default="")
    gmail_app_password_enc = Column(Text, default="")
    imap_host = Column(String(200), default="imap.gmail.com")
    imap_port = Column(Integer, default=993)
    imap_folder = Column(String(200), default="INBOX")
    sender_filter = Column(String(300), default="fampay")
    subject_filter = Column(String(300), default="")
    payment_expiry_minutes = Column(Integer, default=15)
    min_amount_paise = Column(Integer, default=1000)
    max_amount_paise = Column(Integer, default=10000000)
    unique_paise_enabled = Column(Boolean, default=True)
    auto_check_interval_seconds = Column(Integer, default=15)
    imap_status = Column(String(50), default="not_tested")
    imap_last_checked_at = Column(DateTime(timezone=True), nullable=True)
    imap_last_error = Column(Text, default="")
    active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), default=now)


class PaymentLink(Base):
    """Secure public payment page. Token is the only public identifier."""
    __tablename__ = "payment_links"

    id = Column(Integer, primary_key=True)
    token = Column(String(100), unique=True, index=True, nullable=False)
    gateway_type = Column(String(40), default="builtin_fampay", index=True)
    method_id = Column(Integer, ForeignKey("payment_methods.id"), nullable=True)
    purpose = Column(String(300), default="Payment")
    customer_name = Column(String(200), default="")
    amount_paise = Column(Integer, default=0)
    payable_amount_paise = Column(Integer, default=0)
    currency = Column(String(10), default="INR")
    status = Column(String(30), default="pending", index=True)  # pending/success/expired/cancelled/failed
    provider = Column(String(100), default="")
    provider_order_id = Column(String(200), default="", index=True)
    provider_checkout_url = Column(String(1000), default="")
    provider_qr_url = Column(String(1000), default="")
    provider_upi_intent = Column(String(1000), default="")
    provider_status = Column(String(50), default="pending")
    public_base_url = Column(String(500), default="")
    telegram_user_id = Column(Integer, ForeignKey("bot_users.id"), nullable=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=True, index=True)
    deposit_id = Column(Integer, ForeignKey("deposits.id"), nullable=True, index=True)
    utr = Column(String(100), default="")
    payer_name = Column(String(300), default="")
    expires_at = Column(DateTime(timezone=True), nullable=True)
    paid_at = Column(DateTime(timezone=True), nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)
    last_checked_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=now)
    updated_at = Column(DateTime(timezone=True), default=now, onupdate=now)


class ProcessedGatewayEmail(Base):
    """Dedupe ledger for built-in IMAP payment emails. No body is stored."""
    __tablename__ = "processed_gateway_emails"
    id = Column(Integer, primary_key=True)
    dedupe_key = Column(String(300), unique=True, nullable=False, index=True)
    utr = Column(String(100), default="", index=True)
    amount_paise = Column(Integer, nullable=True)
    result = Column(String(50), default="no_match")
    deposit_id = Column(Integer, nullable=True)
    order_id = Column(Integer, nullable=True)
    payment_link_id = Column(Integer, nullable=True, index=True)
    email_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=now)


class Payment(Base):
    __tablename__ = "payments"
    id = Column(Integer, primary_key=True)
    order_id = Column(ForeignKey("orders.id"), nullable=True)
    deposit_id = Column(ForeignKey("deposits.id"), nullable=True, index=True)
    payment_link_id = Column(ForeignKey("payment_links.id"), nullable=True, index=True)
    method_id = Column(Integer, nullable=True)
    transaction_id = Column(String(300), unique=True, nullable=False)
    amount = Column(Float, nullable=False, default=0)
    amount_paise = Column(Integer, nullable=True)
    status = Column(String(30), default="pending")  # successful|pending|failed
    provider = Column(String(100), default="")
    provider_order_id = Column(String(200), default="", index=True)
    utr = Column(String(100), default="", index=True)
    sender_name = Column(String(300), default="")
    raw_payload = Column(Text, default="")
    created_at = Column(DateTime(timezone=True), default=now)


class ActivityLog(Base):
    __tablename__ = "activity_logs"
    id = Column(Integer, primary_key=True)
    event = Column(String(100), nullable=False)
    detail = Column(Text, default="")
    created_at = Column(DateTime(timezone=True), default=now)


class SupplierSettings(Base):
    """Singleton BantiBhaiya supplier configuration.

    Credentials are write-only from the dashboard's perspective: they are
    encrypted at rest and only masked previews are ever returned.
    """
    __tablename__ = "supplier_settings"
    id = Column(Integer, primary_key=True, default=1)
    enabled = Column(Boolean, default=False)
    api_key_enc = Column(Text, default="")
    master_key_enc = Column(Text, default="")
    endpoint = Column(String(500), default="https://bantibhaiya.to/api/reseller_v1.php")
    updated_at = Column(DateTime(timezone=True), default=now, onupdate=now)


class WalletLedger(Base):
    """Append-only wallet movements. idempotency_key is unique so a retried
    credit/debit can never apply twice."""
    __tablename__ = "wallet_ledger"
    id = Column(Integer, primary_key=True)
    telegram_user_id = Column(Integer, nullable=False, index=True)
    delta_paise = Column(Integer, nullable=False)
    balance_after_paise = Column(Integer, nullable=False)
    type = Column(String(50), default="adjustment")
    # deposit|purchase|admin_adjust|referral|lucky|refund|...
    reason = Column(Text, default="")
    ref_type = Column(String(50), default="")  # order|deposit|broadcast|...
    ref_id = Column(String(100), default="")
    idempotency_key = Column(String(300), unique=True, nullable=False)
    created_at = Column(DateTime(timezone=True), default=now, index=True)


class Deposit(Base):
    """Wallet top-up. FamGateway deposits may auto-credit on a verified
    webhook; manual UPI / Binance / Paytm-manual deposits credit only after
    admin approval (never fake auto-verification)."""
    __tablename__ = "deposits"
    id = Column(Integer, primary_key=True)
    telegram_user_id = Column(Integer, nullable=False, index=True)
    username = Column(String(200), default="")
    amount_paise = Column(Integer, nullable=False)
    amount = Column(Float, nullable=False, default=0)  # legacy INR mirror
    method = Column(String(50), default="famgateway")
    # famgateway only
    status = Column(String(30), default="pending", index=True)
    # pending|approved|rejected|expired
    reference = Column(String(300), default="")  # UTR / Binance tx / note
    provider_order_id = Column(String(200), nullable=True, unique=True, index=True)
    provider_checkout_url = Column(Text, default="")
    provider_qr_url = Column(Text, default="")
    provider_upi_intent = Column(Text, default="")
    provider_payable_amount = Column(Float, nullable=True)
    provider_status = Column(String(50), default="")
    expires_at = Column(DateTime(timezone=True), nullable=True)
    reviewed_by = Column(String(100), default="")
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    credited_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=now)


class StoreSettings(Base):
    """Singleton Bot Control Center store/payment settings."""
    __tablename__ = "store_settings"
    id = Column(Integer, primary_key=True, default=1)
    shop_name = Column(String(200), default="KALAM FF PANEL")
    tagline = Column(String(500), default="")
    support_username = Column(String(200), default="")
    update_channel_link = Column(String(500), default="")
    how_to_use_link = Column(String(500), default="")
    how_to_use_text = Column(Text, default="")
    dashboard_url = Column(String(500), default="")
    private_admin_channel_id = Column(String(100), default="")
    public_feedback_channel_id = Column(String(100), default="")
    public_feedback_channel_link = Column(String(500), default="")
    custom_buttons = Column(Text, default="[]")  # JSON list
    min_deposit_paise = Column(Integer, default=1000)
    max_deposit_paise = Column(Integer, default=10000000)
    deposit_qr_expiry_minutes = Column(Integer, default=15)
    referral_bonus_paise = Column(Integer, default=0)
    daily_gift_min_paise = Column(Integer, default=100)
    daily_gift_max_paise = Column(Integer, default=500)
    spin_cooldown_hours = Column(Integer, default=24)
    primary_gateway = Column(String(50), default="famgateway")
    # famgateway only
    binance_enabled = Column(Boolean, default=False)
    binance_pay_id = Column(String(200), default="")
    binance_usdt_rate = Column(Float, nullable=True)  # INR per USDT
    binance_support = Column(String(500), default="")
    # Paytm here is MANUAL only (admin verifies, then approves).
    paytm_upi_id = Column(String(200), default="")
    paytm_instructions = Column(Text, default="")
    updated_at = Column(DateTime(timezone=True), default=now, onupdate=now)


class Broadcast(Base):
    __tablename__ = "broadcasts"
    id = Column(Integer, primary_key=True)
    message = Column(Text, nullable=False)
    button_label = Column(String(200), default="")
    button_url = Column(String(500), default="")
    target = Column(String(50), default="all")  # all|resellers|non_resellers
    client_request_id = Column(String(200), nullable=True, unique=True)
    status = Column(String(30), default="queued")  # queued|sending|completed
    total_count = Column(Integer, default=0)
    sent_count = Column(Integer, default=0)
    failed_count = Column(Integer, default=0)
    created_by = Column(String(100), default="admin")
    created_at = Column(DateTime(timezone=True), default=now)
    completed_at = Column(DateTime(timezone=True), nullable=True)


class BroadcastDelivery(Base):
    __tablename__ = "broadcast_deliveries"
    __table_args__ = (UniqueConstraint("broadcast_id", "telegram_user_id",
                                       name="uq_broadcast_delivery_user"),)
    id = Column(Integer, primary_key=True)
    broadcast_id = Column(ForeignKey("broadcasts.id"), nullable=False, index=True)
    telegram_user_id = Column(Integer, nullable=False)
    status = Column(String(30), default="queued", index=True)  # queued|sent|failed
    error = Column(Text, default="")
    sent_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=now)


class AdminAccount(Base):
    """Singleton admin profile. Password stored only as a salted hash;
    token_version bump invalidates previously issued admin tokens."""
    __tablename__ = "admin_account"
    id = Column(Integer, primary_key=True, default=1)
    password_hash = Column(Text, default="")
    password_salt = Column(String(100), default="")
    token_version = Column(Integer, default=0)
    # Optional Firebase admin-login mapping (website only). The existing
    # password login is unchanged and remains the recovery path.
    firebase_uid = Column(String(200), default="")
    firebase_email = Column(String(200), default="")
    updated_at = Column(DateTime(timezone=True), default=now, onupdate=now)
