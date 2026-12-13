import hashlib
import hmac
import json
import os
import sys
import tempfile
import urllib.parse

# Configure env BEFORE importing backend
_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["ADMIN_PASSWORD"] = "test-admin-pass"
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["EMBEDDED_BOT_WORKER"] = "false"  # tests call poll_once directly
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient  # noqa: E402

from backend import bot_worker, crypto, famgateway, firebase_auth, kalam_pay, models, preservation, services, supplier, telegram_api  # noqa: E402
from backend.database import SessionLocal, init_db  # noqa: E402
from backend.main import app  # noqa: E402

init_db()
client = TestClient(app)


def auth_headers():
    r = client.post("/api/auth/login", json={"password": "test-admin-pass"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_auth_protection():
    assert client.get("/api/dashboard").status_code == 401
    assert client.get("/api/keys").status_code == 401
    assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
    assert client.get("/api/dashboard", headers=auth_headers()).status_code == 200


def test_crypto_roundtrip_and_mask():
    secret = "123456:ABC-telegram-token-value"
    stored = crypto.encrypt(secret)
    assert secret not in stored
    assert crypto.decrypt(stored) == secret
    assert crypto.mask(secret).startswith("1234") and secret not in crypto.mask(secret)


def test_bot_connect_validates_and_masks(monkeypatch=None):
    # monkeypatch getMe so no real Telegram call happens
    original = telegram_api.get_me
    original_delete_webhook = telegram_api.delete_webhook
    deleted_webhooks = []
    telegram_api.get_me = lambda token: {"id": 999, "username": "kalam_keys_bot"}
    telegram_api.delete_webhook = lambda token: deleted_webhooks.append(token) or True
    try:
        r = client.post(
            "/api/bot/connect",
            json={"bot_token": "123456:FAKE-TOKEN-FOR-TEST", "api_key": "api-secret-123",
                  "admin_chat_ids": "111,222"},
            headers=auth_headers(),
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["bot_username"] == "kalam_keys_bot"
        assert deleted_webhooks == ["123456:FAKE-TOKEN-FOR-TEST"]
        assert "FAKE-TOKEN" not in json.dumps(data)  # token never exposed
        assert "api-secret" not in json.dumps(data)
        r = client.post("/api/bot/disconnect", headers=auth_headers())
        assert r.json()["connected"] is False
    finally:
        telegram_api.get_me = original
        telegram_api.delete_webhook = original_delete_webhook


def test_telegram_get_updates_uses_long_poll_timeout():
    original_call = telegram_api.call
    captured = {}

    def fake_call(token, method, http_timeout=65, **params):
        captured.update(token=token, method=method, http_timeout=http_timeout, params=params)
        return []

    telegram_api.call = fake_call
    try:
        assert telegram_api.get_updates("fake-token", offset=42) == []
    finally:
        telegram_api.call = original_call
    assert captured["method"] == "getUpdates"
    assert captured["http_timeout"] == 60
    assert captured["params"]["offset"] == 42
    assert captured["params"]["timeout"] == 50


def test_worker_polling_clears_webhook_and_retries_conflict():
    original_delete = telegram_api.delete_webhook
    original_updates = telegram_api.get_updates
    deleted = []
    calls = []

    def fake_updates(token, offset=0):
        calls.append((token, offset))
        if len(calls) == 1:
            raise telegram_api.TelegramError(
                "Telegram getUpdates failed: 409 Conflict: webhook is active")
        return [{"update_id": 7}]

    telegram_api.delete_webhook = lambda token: deleted.append(token) or True
    telegram_api.get_updates = fake_updates
    try:
        updates, prepared = bot_worker._poll_updates("fake-token", 3, "")
        assert updates == [{"update_id": 7}]
        assert prepared == "fake-token"
        # Startup clear + conflict clear, then one successful retry.
        assert deleted == ["fake-token", "fake-token"]
        assert calls == [("fake-token", 3), ("fake-token", 3)]
        # Same prepared token does not delete the webhook every poll.
        updates, prepared = bot_worker._poll_updates("fake-token", 8, prepared)
        assert updates == [{"update_id": 7}]
        assert deleted == ["fake-token", "fake-token"]
    finally:
        telegram_api.delete_webhook = original_delete
        telegram_api.get_updates = original_updates


def test_poll_once_web_fallback_claims_only_when_worker_stale():
    import datetime as dt

    db = SessionLocal()
    conn = services.get_connection(db)
    conn.bot_token_enc = crypto.encrypt("123456:FAKE-TOKEN-FOR-TEST")
    conn.bot_id = 999
    conn.connected = True
    conn.status = "connecting"
    conn.update_offset = 0
    conn.runner_id = "worker-alive"
    conn.last_heartbeat = models.now()
    db.commit()

    original_delete = telegram_api.delete_webhook
    original_updates = telegram_api.get_updates
    original_send = telegram_api.send_message
    sent = []
    telegram_api.delete_webhook = lambda token: True
    telegram_api.get_updates = lambda token, offset=0: [{
        "update_id": 41,
        "message": {
            "chat": {"id": 7001},
            "from": {"id": 7001, "username": "fallbackuser", "first_name": "Fallback"},
            "text": "/myid",
        },
    }]
    telegram_api.send_message = lambda token, chat_id, text, buttons=None: sent.append((chat_id, text))
    try:
        # Fresh worker heartbeat: web fallback must not steal polling.
        prepared, sleep_seconds = bot_worker.poll_once(
            db, "", runner_id="web-test")
        assert sleep_seconds == 2
        assert sent == []
        db.refresh(conn)
        assert conn.runner_id == "worker-alive"

        # Stale/missing worker: web fallback claims and replies to /myid.
        conn.last_heartbeat = models.now() - dt.timedelta(seconds=300)
        db.commit()
        prepared, sleep_seconds = bot_worker.poll_once(
            db, prepared, runner_id="web-test")
        assert sleep_seconds == 0
        assert sent and sent[0][0] == 7001 and "7001" in sent[0][1]
        db.refresh(conn)
        assert conn.runner_id == "web-test"
        assert conn.status == "online"
        assert conn.update_offset == 42
    finally:
        telegram_api.delete_webhook = original_delete
        telegram_api.get_updates = original_updates
        telegram_api.send_message = original_send
        conn.connected = False
        conn.runner_id = ""
        conn.status = "disconnected"
        db.commit()
        db.close()


def test_inline_buttons_are_coloured_and_back_edits_same_message():
    buttons = telegram_api.coloured_buttons([
        [{"text": "🛍️ Shop / Store Product", "callback_data": "shop"}],
        [{"text": "💰 Add Balance", "callback_data": "add_balance"},
         {"text": "👤 My Profile", "callback_data": "profile"}],
        [{"text": "🏠 Main Menu", "callback_data": "menu"},
         {"text": "❌ Cancel", "callback_data": "cancel"}],
    ])
    styles = [b["style"] for row in buttons for b in row]
    assert styles == ["success", "success", "primary", "primary", "danger"]

    db = SessionLocal()
    conn = services.get_connection(db)
    original_send = telegram_api.send_message
    original_edit = telegram_api.edit_message_text
    original_call = telegram_api.call
    sent, edited = [], []
    telegram_api.send_message = lambda token, chat_id, text, buttons=None: sent.append((chat_id, text, buttons))
    telegram_api.edit_message_text = lambda token, chat_id, message_id, text, buttons=None: edited.append((chat_id, message_id, text, buttons))
    telegram_api.call = lambda token, method, http_timeout=15, **kw: True
    try:
        # Tap Shop, then Back/Main Menu: both edit message 555, no new messages.
        for data in ("shop", "menu"):
            bot_worker.handle_callback("fake-token", db, conn, {
                "id": f"cb-{data}",
                "data": data,
                "from": {"id": 7002, "username": "colouruser", "first_name": "Colour"},
                "message": {"message_id": 555, "chat": {"id": 7002}},
            })
        assert sent == []
        assert [e[1] for e in edited] == [555, 555]
        assert edited[-1][3]  # main menu buttons present on edited message
    finally:
        telegram_api.send_message = original_send
        telegram_api.edit_message_text = original_edit
        telegram_api.call = original_call
        db.close()


def test_add_balance_fampay_qr_photo_and_auto_confirm():
    _configure_famgateway()
    db = SessionLocal()
    services.upsert_bot_user(db, 7003, "qruser", "QR")
    before = services.wallet_balance(db, 7003)
    deposit = services.create_deposit(
        db, 7003, "qruser", 10000, method="famgateway", notify=False)
    deposit.provider_order_id = "fg_QR_AUTO_1"
    deposit.provider_checkout_url = "https://famgateway.in/pay/fg_QR_AUTO_1"
    deposit.provider_qr_url = "https://famgateway.in/qr/fg_QR_AUTO_1.png"
    deposit.provider_payable_amount = 100.01
    deposit.provider_status = "pending"
    db.commit()
    deposit_id = deposit.id
    db.close()

    original_verify = famgateway.verify_order
    originals = _silence_notifications()
    famgateway.verify_order = lambda api_key, provider_order_id: {
        "status": "success", "order_id": provider_order_id,
        "amount": "100.01", "utr": "UTRQR123", "sender_name": "QR User",
    }
    try:
        db = SessionLocal()
        result = services.auto_confirm_famgateway_payments(db, limit=10)
        assert result["credited"] >= 1
        assert services.wallet_balance(db, 7003) == before + 10000
        # Second auto-check must not credit again.
        result2 = services.auto_confirm_famgateway_payments(db, limit=10)
        assert services.wallet_balance(db, 7003) == before + 10000
        db.close()
    finally:
        famgateway.verify_order = original_verify
        _restore_notifications(originals)

    # Add Balance FamGateway flow sends the QR as a photo in Telegram.
    db = SessionLocal()
    original_start = services.start_famgateway_deposit
    original_photo = telegram_api.send_photo
    photos = []

    def fake_start(db_, deposit_, customer_name=""):
        deposit_.provider_order_id = "fg_QR_PHOTO_1"
        deposit_.provider_checkout_url = "https://famgateway.in/pay/fg_QR_PHOTO_1"
        deposit_.provider_qr_url = "https://famgateway.in/qr/fg_QR_PHOTO_1.png"
        deposit_.provider_payable_amount = 50.0
        db_.commit()
        return deposit_

    services.start_famgateway_deposit = fake_start
    telegram_api.send_photo = lambda token, chat_id, photo, caption="", buttons=None: photos.append((chat_id, photo, caption, buttons))
    try:
        bot_worker.start_deposit_flow(
            "fake-token", db, 7003, 7003, "qruser", 5000, "famgateway")
        assert photos and photos[0][1].endswith("fg_QR_PHOTO_1.png")
        assert "automatically" in photos[0][2]
        assert photos[0][3]
    finally:
        services.start_famgateway_deposit = original_start
        telegram_api.send_photo = original_photo
        db.close()


def test_fampay_qr_generated_from_upi_intent_when_qr_url_missing():
    db = SessionLocal()
    services.upsert_bot_user(db, 7004, "qrfallback", "QR")
    original_start = services.start_famgateway_deposit
    original_photo_bytes = telegram_api.send_photo_bytes
    uploads = []

    def fake_start(db_, deposit_, customer_name=""):
        deposit_.provider_order_id = "fg_QR_FALLBACK_1"
        deposit_.provider_checkout_url = "https://famgateway.in/pay/fg_QR_FALLBACK_1"
        deposit_.provider_qr_url = ""
        deposit_.provider_upi_intent = "upi://pay?pa=test@fam&pn=KALAM&am=50.00&cu=INR"
        deposit_.provider_payable_amount = 50.0
        db_.commit()
        return deposit_

    services.start_famgateway_deposit = fake_start
    telegram_api.send_photo_bytes = (
        lambda token, chat_id, photo_bytes, caption="", buttons=None, filename="qr.png":
        uploads.append((chat_id, photo_bytes, caption, buttons, filename)))
    try:
        bot_worker.start_deposit_flow(
            "fake-token", db, 7004, 7004, "qrfallback", 5000, "famgateway")
        assert uploads
        assert uploads[0][1].startswith(b"\x89PNG")
        assert "automatically" in uploads[0][2]
    finally:
        services.start_famgateway_deposit = original_start
        telegram_api.send_photo_bytes = original_photo_bytes
        db.close()


def _make_product_with_keys(n=2):
    h = auth_headers()
    r = client.post("/api/products", json={"name": "Test Game", "platform": "Steam", "price": 499}, headers=h)
    pid = r.json()["id"]
    r = client.post("/api/keys/generate", json={"product_id": pid, "count": n, "prefix": "GAME"}, headers=h)
    assert r.json()["generated"] == n
    return pid


def test_key_reservation_no_double_sell_and_delivery():
    pid = _make_product_with_keys(2)
    db = SessionLocal()
    o1 = services.create_order(db, 1001, "buyer1", pid)
    o2 = services.create_order(db, 1002, "buyer2", pid)
    assert o1 and o2 and o1.license_key_id != o2.license_key_id
    assert services.create_order(db, 1003, "buyer3", pid) is None  # out of stock
    # reject releases the key
    services.reject_order(db, o2.id, notify=False)
    assert services.available_stock(db, pid) == 1
    # deliver once only
    result = services.deliver_order(db, o1.id, notify=False)
    assert result and result[1].status == "sold"
    assert services.deliver_order(db, o1.id, notify=False) is None
    db.close()


def test_bulk_upload_dedupes():
    h = auth_headers()
    pid = _make_product_with_keys(0) if False else client.post(
        "/api/products", json={"name": "Bulk Game", "platform": "PC", "price": 299}, headers=h).json()["id"]
    r = client.post("/api/keys/bulk",
                    json={"product_id": pid, "keys_text": "key_value\nAAAA-1111\nBBBB-2222\nAAAA-1111\n"},
                    headers=h)
    assert r.json() == {"added": 2, "skipped_duplicates": 1}


def test_manual_payment_methods_and_generic_webhook_removed():
    h = auth_headers()
    for method_type in ("upi", "gateway", "manual"):
        r = client.post("/api/payment-methods", json={
            "name": "Removed", "method_type": method_type,
            "upi_id": "kalam@okhdfcbank"}, headers=h)
        assert r.status_code == 400
    assert client.post("/api/webhooks/payment/1", json={}).status_code in (404, 405)
    methods = client.get("/api/payment-methods", headers=h).json()
    assert all(m["method_type"] == "famgateway" for m in methods)


def test_manual_approve_removed_and_dashboard_stats():
    h = auth_headers()
    pid = _make_product_with_keys(1)
    db = SessionLocal()
    order = services.create_order(db, 3001, "qr-buyer", pid)
    db.close()
    assert client.post(f"/api/orders/{order.id}/approve", headers=h).status_code == 405
    assert client.post(f"/api/orders/{order.id}/reject", headers=h).status_code == 405
    dash = client.get("/api/dashboard", headers=h).json()
    assert dash["total_orders"] >= 1


def test_manual_upi_qr_removed():
    h = auth_headers()
    r = client.post("/api/payment-methods", json={
        "name": "UPI", "method_type": "upi", "upi_id": "kalam@okhdfcbank"}, headers=h)
    assert r.status_code == 400
    assert client.get("/api/payments/qr?amount=499&order_id=1").status_code == 404


# ---------- FamGateway (mocked; no real account/key/payment) ----------

def _silence_notifications():
    originals = (services.notify_admins, services.notify_user)
    services.notify_admins = lambda db, text: None
    services.notify_user = lambda db, telegram_user_id, text: True
    return originals


def _restore_notifications(originals):
    services.notify_admins, services.notify_user = originals


def _configure_famgateway(api_key="fg-test-key-123456"):
    h = auth_headers()
    r = client.post(
        "/api/payment-methods",
        json={
            "name": "FamGateway", "method_type": "famgateway",
            "api_key": api_key,
            "public_base_url": "https://shop.example.com/",
            "active": True,
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert api_key not in json.dumps(data)
    assert data["public_base_url"] == "https://shop.example.com"
    assert data["famgateway_webhook_url"] == "https://shop.example.com/api/webhooks/famgateway"
    return data["id"], api_key


def _mock_famgateway_create(provider_order_id, payable="499.01", captured=None):
    def fake_create(api_key, amount, customer_name="", webhook_url="", redirect_url=""):
        if captured is not None:
            captured.update({
                "api_key": api_key, "amount": amount,
                "customer_name": customer_name, "webhook_url": webhook_url,
                "redirect_url": redirect_url,
            })
        return {
            "order_id": provider_order_id,
            "amount": str(amount),
            "payable_amount": payable,
            "checkout_url": f"https://famgateway.in/pay.php?order_id={provider_order_id}",
            "qr_url": f"https://famgateway.in/api/qr-image.php?order_id={provider_order_id}",
            "upi_intent": f"upi://pay?pa=merchant%40fam&am={payable}&cu=INR",
            # Dynamic future expiry: a hardcoded date time-bombs the suite
            # and makes send_payment_options call the real provider.
            "expires_at": (models.now() + models.dt.timedelta(minutes=15)).isoformat(),
        }
    return fake_create


def _famgateway_order(provider_order_id, payable="499.01", user_id=4001):
    _configure_famgateway()
    pid = _make_product_with_keys(1)
    db = SessionLocal()
    order = services.create_order(db, user_id, "fam-buyer", pid)
    captured = {}
    original = famgateway.create_order
    famgateway.create_order = _mock_famgateway_create(provider_order_id, payable, captured)
    try:
        order = services.start_famgateway_payment(db, order, customer_name="Fam Buyer")
    finally:
        famgateway.create_order = original
    order_id = order.id
    db.close()
    return order_id, captured


def test_famgateway_config_validation_and_masking():
    h = auth_headers()
    r = client.post("/api/payment-methods", json={
        "name": "FamGateway", "method_type": "famgateway",
        "api_key": "fg-test-key-abcdef", "public_base_url": "http://shop.example.com",
        "active": True,
    }, headers=h)
    assert r.status_code == 400
    r = client.post("/api/payment-methods", json={
        "name": "FamGateway", "method_type": "famgateway",
        "public_base_url": "https://shop.example.com", "active": True,
    }, headers=h)
    assert r.status_code == 400
    _configure_famgateway("fg-test-key-masked99")


def test_famgateway_create_order_uses_header_not_url():
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return json.dumps({"status": "success", "data": {"order_id": "fg_HEADER1"}}).encode()

    def fake_urlopen(req, timeout=20):
        captured["url"] = req.full_url
        captured["headers"] = dict(req.header_items())
        captured["body"] = json.loads(req.data.decode())
        captured["method"] = req.get_method()
        return FakeResponse()

    original = famgateway.urllib.request.urlopen
    famgateway.urllib.request.urlopen = fake_urlopen
    try:
        data = famgateway.create_order(
            "fg-secret-header-key", amount=499, customer_name="Fam Buyer",
            webhook_url="https://shop.example.com/api/webhooks/famgateway",
            redirect_url="https://shop.example.com/",
        )
    finally:
        famgateway.urllib.request.urlopen = original
    assert data["order_id"] == "fg_HEADER1"
    assert captured["method"] == "POST"
    assert captured["url"] == "https://famgateway.in/api/create-order"
    assert "fg-secret-header-key" not in captured["url"]
    assert captured["headers"].get("X-api-key") == "fg-secret-header-key"
    assert captured["body"] == {
        "amount": 499.0, "customer_name": "Fam Buyer",
        "webhook_url": "https://shop.example.com/api/webhooks/famgateway",
        "redirect_url": "https://shop.example.com/",
    }
    assert "api_key" not in captured["body"]


def test_famgateway_403_shows_safe_setup_reason():
    import io
    import urllib.error

    def fake_urlopen(req, timeout=20):
        raise urllib.error.HTTPError(
            req.full_url, 403, "Forbidden", {},
            io.BytesIO(json.dumps({
                "status": "suspended",
                "message": "Receiving wallet IMAP disconnected",
            }).encode()),
        )

    original = famgateway.urllib.request.urlopen
    famgateway.urllib.request.urlopen = fake_urlopen
    try:
        try:
            famgateway.create_order(" fg-secret-403-key ", amount=100)
            raise AssertionError("403 should fail")
        except famgateway.FamGatewayError as exc:
            text = str(exc)
    finally:
        famgateway.urllib.request.urlopen = original
    assert "HTTP 403" in text
    assert "Receiving wallet IMAP disconnected" in text
    assert "Gmail IMAP/App Password" in text
    assert "fg-secret-403-key" not in text


def test_famgateway_checkout_stores_details_and_bot_pay_button():
    order_id, captured = _famgateway_order("fg_CHECKOUT1")
    assert captured["amount"] == 499
    assert captured["customer_name"] == "Fam Buyer"
    assert captured["webhook_url"] == "https://shop.example.com/api/webhooks/famgateway"
    db = SessionLocal()
    order = db.get(models.Order, order_id)
    assert order.payment_provider == "FamGateway"
    assert order.provider_order_id == "fg_CHECKOUT1"
    assert order.provider_payable_amount == 499.01
    assert order.provider_checkout_url.endswith("fg_CHECKOUT1")
    assert order.provider_qr_url.endswith("fg_CHECKOUT1")
    assert order.provider_upi_intent.startswith("upi://")
    payment = db.query(models.Payment).filter_by(provider_order_id="fg_CHECKOUT1").one()
    assert payment.status == "pending" and payment.provider == "FamGateway"

    sent = []
    original_send = bot_worker.telegram_api.send_message
    bot_worker.telegram_api.send_message = lambda token, chat_id, text, buttons=None: sent.append((text, buttons))
    try:
        bot_worker.send_payment_options("fake-token", db, 4001, order, customer_name="Fam Buyer")
    finally:
        bot_worker.telegram_api.send_message = original_send
    assert "499.01" in sent[0][0]
    assert sent[0][1][0][0]["url"] == order.provider_checkout_url
    db.close()


def test_famgateway_api_failure_keeps_retry_form_and_reservation():
    _configure_famgateway()
    h = auth_headers()
    pid = _make_product_with_keys(1)
    sent = []
    original_create = famgateway.create_order
    original_send = bot_worker.telegram_api.send_message
    originals = _silence_notifications()
    famgateway.create_order = lambda *a, **kw: (_ for _ in ()).throw(
        famgateway.FamGatewayError("FamGateway request failed with HTTP 503"))
    bot_worker.telegram_api.send_message = lambda token, chat_id, text, buttons=None: sent.append((text, buttons))
    db = SessionLocal()
    try:
        bot_worker.handle_callback("fake-token", db, services.get_connection(db), {
            "id": "cb1", "data": f"buy:{pid}",
            "message": {"chat": {"id": 5001}},
            "from": {"id": 5001, "username": "fallback-buyer", "first_name": "Fallback"},
        })
        order = db.query(models.Order).filter_by(telegram_user_id=5001).order_by(models.Order.id.desc()).first()
        assert order is not None and order.status == "pending"
        key = db.get(models.LicenseKey, order.license_key_id)
        assert key.status == "reserved"
        assert "FamPay QR payment form could not be created" in sent[-1][0]
        assert "manual" not in sent[-1][0].lower()
        callbacks = [b.get("callback_data", "") for row in sent[-1][1] for b in row]
        assert f"retry:{order.id}" in callbacks
        assert f"paid:{order.id}" not in callbacks
    finally:
        famgateway.create_order = original_create
        bot_worker.telegram_api.send_message = original_send
        _restore_notifications(originals)
        db.close()


def _post_famgateway_webhook(payload, api_key, signature=None):
    raw = json.dumps(payload).encode()
    sig = signature if signature is not None else hmac.new(
        api_key.encode(), raw, hashlib.sha256).hexdigest()
    return client.post(
        "/api/webhooks/famgateway", content=raw,
        headers={"X-FamGateway-Signature": sig, "Content-Type": "application/json"},
    )


def test_famgateway_webhook_valid_duplicate_and_bad_signature():
    order_id, _ = _famgateway_order("fg_WEBHOOK1", user_id=4002)
    _, api_key = _configure_famgateway()  # same key as checkout helper used
    payload = {
        "event": "payment.success", "status": "success",
        "order_id": "fg_WEBHOOK1", "transaction_id": "fg-txn-1",
        "amount": "499.01", "utr": "123456789012", "sender_name": "Fam Buyer",
    }
    originals = _silence_notifications()
    try:
        r = _post_famgateway_webhook(payload, api_key, signature="bad")
        assert r.status_code == 401
        db = SessionLocal()
        assert db.get(models.Order, order_id).status == "pending"
        db.close()

        r = _post_famgateway_webhook(payload, api_key)
        assert r.status_code == 200, r.text
        assert r.json()["delivered"] is True
        assert r.json()["payment"]["provider"] == "FamGateway"
        assert r.json()["payment"]["utr"] == "123456789012"

        r = _post_famgateway_webhook(payload, api_key)
        assert r.status_code == 200 and r.json()["duplicate"] is True
        assert r.json()["delivered"] is False
        db = SessionLocal()
        assert db.get(models.Order, order_id).status == "delivered"
        assert db.query(models.LicenseKey).filter_by(status="sold", order_id=order_id).count() == 1
        assert db.query(models.Payment).filter_by(
            provider="FamGateway", provider_order_id="fg_WEBHOOK1", status="successful").count() == 1
        db.close()
    finally:
        _restore_notifications(originals)


def test_famgateway_webhook_amount_mismatch_and_unknown_do_not_deliver():
    order_id, _ = _famgateway_order("fg_MISMATCH1", user_id=4003)
    _, api_key = _configure_famgateway()
    originals = _silence_notifications()
    try:
        r = _post_famgateway_webhook({
            "event": "payment.success", "status": "success",
            "order_id": "fg_MISMATCH1", "transaction_id": "fg-txn-bad-amount",
            "amount": "499.00", "utr": "222222222222",
        }, api_key)
        assert r.status_code == 200 and r.json()["review"] is True
        assert r.json()["delivered"] is False

        r = _post_famgateway_webhook({
            "event": "payment.success", "status": "success",
            "order_id": "fg_UNKNOWN99", "transaction_id": "fg-txn-unknown",
            "amount": "499.01", "utr": "333333333333",
        }, api_key)
        assert r.status_code == 200 and r.json()["review"] is True
        assert r.json()["delivered"] is False

        db = SessionLocal()
        order = db.get(models.Order, order_id)
        assert order.status == "pending"
        assert db.get(models.LicenseKey, order.license_key_id).status == "reserved"
        reviews = db.query(models.Payment).filter(
            models.Payment.provider == "FamGateway",
            models.Payment.status == "failed",
            models.Payment.utr.in_(["222222222222", "333333333333"]),
        ).count()
        assert reviews == 2
        db.close()
    finally:
        _restore_notifications(originals)


def test_famgateway_verify_fallback_and_expiry_release():
    order_id, _ = _famgateway_order("fg_VERIFY1", payable="499.00", user_id=4004)
    _configure_famgateway()
    original_verify = famgateway.verify_order
    originals = _silence_notifications()
    famgateway.verify_order = lambda api_key, provider_order_id: {
        "status": "success", "order_id": provider_order_id,
        "amount": "499.00", "utr": "444444444444", "sender_name": "Fam Buyer",
    }
    try:
        r = client.post(f"/api/orders/{order_id}/check-famgateway-payment", headers=auth_headers())
        assert r.status_code == 200, r.text
        assert r.json()["delivered"] is True
        assert r.json()["payment"]["utr"] == "444444444444"
    finally:
        famgateway.verify_order = original_verify
        _restore_notifications(originals)

    expired_order_id, _ = _famgateway_order("fg_EXPIRED1", payable="499.00", user_id=4005)
    db = SessionLocal()
    order = db.get(models.Order, expired_order_id)
    import datetime as dt
    order.provider_expires_at = models.now() - dt.timedelta(minutes=10)
    db.commit()
    originals = _silence_notifications()
    try:
        assert services.expire_famgateway_orders(db) >= 1
    finally:
        _restore_notifications(originals)
    order = db.get(models.Order, expired_order_id)
    assert order.status == "rejected" and order.provider_status == "expired"
    assert services.available_stock(db, order.product_id) == 1
    db.close()


# ---------- BantiBhaiya supplier auto-buy (mocked; no real purchase) ----------

def _configure_supplier(api_key="supplier-api-test-123456",
                        master_key="supplier-master-test-654321", enabled=True):
    h = auth_headers()
    r = client.put("/api/supplier-settings", json={
        "enabled": enabled, "api_key": api_key, "master_key": master_key,
    }, headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    assert api_key not in json.dumps(data)
    assert master_key not in json.dumps(data)
    assert data["endpoint"] == "https://bantibhaiya.to/api/reseller_v1.php"
    return data


def _disable_supplier():
    r = client.put("/api/supplier-settings", json={
        "enabled": False, "api_key": "", "master_key": "",
    }, headers=auth_headers())
    assert r.status_code == 200, r.text


def _make_supplier_product(pid="SUPPLIER-PID-123", duration="1 Day", price=499):
    r = client.post("/api/products", json={
        "name": "Supplier Game", "platform": "PC", "price": price,
        "fulfilment_source": "supplier",
        "supplier_product_id": pid,
        "supplier_duration": duration,
    }, headers=auth_headers())
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["available"] == 0
    assert data["supplier_product_id"] == pid
    assert data["supplier_duration"] == duration
    return data["id"]


def test_supplier_settings_secrets_and_product_mapping_validation():
    data = _configure_supplier()
    assert data["configured"] is True
    assert data["api_key_set"] is True and data["master_key_set"] is True
    db = SessionLocal()
    settings = services.get_supplier_settings(db)
    assert "supplier-api-test" not in settings.api_key_enc
    assert "supplier-master-test" not in settings.master_key_enc
    assert crypto.decrypt(settings.api_key_enc) == "supplier-api-test-123456"
    db.close()
    # Blank secret fields preserve existing encrypted credentials.
    r = client.put("/api/supplier-settings", json={
        "enabled": True, "api_key": "", "master_key": "",
    }, headers=auth_headers())
    assert r.status_code == 200 and r.json()["configured"] is True
    assert "supplier-api-test" not in json.dumps(r.json())

    h = auth_headers()
    for body in (
        {"name": "Bad Supplier", "price": 100, "fulfilment_source": "supplier",
         "supplier_duration": "1 Day"},
        {"name": "Bad Supplier", "price": 100, "fulfilment_source": "supplier",
         "supplier_product_id": "PID-X"},
        {"name": "Bad Supplier", "price": 0, "fulfilment_source": "supplier",
         "supplier_product_id": "PID-X", "supplier_duration": "1 Day"},
    ):
        assert client.post("/api/products", json=body, headers=h).status_code == 400
    _disable_supplier()


def test_supplier_client_form_headers_tls_and_response_parsing():
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, limit=-1):
            return json.dumps({
                "status": "success",
                "data": {
                    "license_keys": ["SUP-KEY-1111-2222"],
                    "order_id": "supplier-ref-1",
                    "cost": "120.50",
                    "remaining_balance": "879.50",
                },
            }).encode()

    def fake_opener(req, timeout=20, context=None):
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["headers"] = {k.lower(): v for k, v in req.header_items()}
        captured["form"] = urllib.parse.parse_qs(req.data.decode())
        captured["timeout"] = timeout
        captured["context"] = context
        return FakeResponse()

    result = supplier.buy_one(
        "api-secret-for-test", "master-secret-for-test",
        "PID-EXACT-9", "7 Days", opener=fake_opener)
    assert result["key"] == "SUP-KEY-1111-2222"
    assert result["reference"] == "supplier-ref-1"
    assert result["cost"] == 120.50 and result["balance"] == 879.50
    assert captured["url"] == "https://bantibhaiya.to/api/reseller_v1.php"
    assert captured["method"] == "POST"
    assert captured["headers"]["content-type"] == "application/x-www-form-urlencoded"
    assert captured["headers"]["x-master-key"] == "master-secret-for-test"
    assert captured["headers"]["user-agent"] == "TelegramBotManagementSystem/1.0"
    assert captured["form"] == {
        "api_key": ["api-secret-for-test"], "action": ["buy"],
        "product_id": ["PID-EXACT-9"], "duration": ["7 Days"],
        "quantity": ["1"],
    }
    assert captured["timeout"] == supplier.TIMEOUT_SECONDS
    assert captured["context"].check_hostname is True
    assert captured["context"].verify_mode.name == "CERT_REQUIRED"

    # Recognised variants parse; ambiguous/unrecognised responses do not.
    assert supplier.parse_buy_response(
        b'{"success":true,"key":"ABCD-1234"}')["key"] == "ABCD-1234"
    assert supplier.parse_buy_response(
        b'{"data":{"license_key":"EFGH-5678"}}')["key"] == "EFGH-5678"
    for body in (b'OK', b'{"status":"success","message":"done"}',
                 b'{"keys":["AAAA-1111","BBBB-2222"]}'):
        try:
            supplier.parse_buy_response(body)
            raise AssertionError(f"should reject ambiguous response {body!r}")
        except supplier.SupplierUnknownError:
            pass
    try:
        supplier.parse_buy_response(
            b'{"status":"error","message":"Insufficient balance"}')
        raise AssertionError("definite supplier error should raise")
    except supplier.SupplierDefiniteError as exc:
        assert "Insufficient balance" in str(exc)

    def timeout_opener(req, timeout=20, context=None):
        raise TimeoutError("timed out")
    try:
        supplier.buy_one("a", "m", "PID", "1 Day", opener=timeout_opener)
        raise AssertionError("timeout should be unknown")
    except supplier.SupplierUnknownError:
        pass


def _confirm_famgateway_payment_and_fulfil(order_id):
    db = SessionLocal()
    try:
        order = db.get(models.Order, order_id)
        order.payment_source = "famgateway"
        order.payment_provider = "FamGateway"
        order.provider_status = "success"
        order.payment_confirmed_at = models.now()
        txn = f"famgateway:test-{order_id}"
        if not db.query(models.Payment).filter_by(transaction_id=txn).first():
            db.add(models.Payment(
                order_id=order_id, transaction_id=txn, amount=order.amount,
                amount_paise=int(order.amount_paise or services.to_paise(order.amount)),
                status="successful", provider="FamGateway"))
        db.commit()
        return services.fulfil_paid_order(db, order_id)
    finally:
        db.close()


def test_supplier_order_zero_stock_buys_once_after_automatic_payment():
    _configure_supplier()
    pid = _make_supplier_product()
    calls = []
    original_buy = supplier.buy_one
    originals = _silence_notifications()

    def fake_buy(api_key, master_key, product_id, duration):
        calls.append((api_key, master_key, product_id, duration))
        return {"key": "SUP-MANUAL-AAAA-1111", "reference": "ref-manual-1",
                "cost": 100.0, "balance": 900.0,
                "metadata": {"status": "success", "reference": "ref-manual-1"}}
    supplier.buy_one = fake_buy
    db = SessionLocal()
    try:
        order = services.create_order(db, 6001, "supplier-buyer", pid)
        assert order is not None
        assert order.license_key_id is None
        assert order.fulfilment_status == "awaiting_payment"
        assert calls == []  # never buy before payment
        outcome = services.fulfil_paid_order(db, order.id, notify=False)
        assert outcome["reason"] == "payment_not_confirmed"
        assert calls == []
        order_id = order.id
        db.close()

        outcome = _confirm_famgateway_payment_and_fulfil(order_id)
        assert outcome["delivered"] is True
        db = SessionLocal()
        order = db.get(models.Order, order_id)
        assert order.fulfilment_status == "delivered"
        assert order.supplier_reference == "ref-manual-1"
        db.close()
        assert calls == [("supplier-api-test-123456", "supplier-master-test-654321",
                          "SUPPLIER-PID-123", "1 Day")]

        outcome = _confirm_famgateway_payment_and_fulfil(order_id)
        assert outcome["delivered"] is False
        assert len(calls) == 1  # duplicate confirmation does not re-buy

        db = SessionLocal()
        order = db.get(models.Order, order_id)
        key = db.get(models.LicenseKey, order.license_key_id)
        assert order.status == "delivered" and order.supplier_attempt_count == 1
        assert key.status == "sold" and key.source == "supplier"
        assert key.sold_to_user_id == 6001
        assert "SUP-MANUAL" not in (order.supplier_response_meta_enc or "")
        db.close()
    finally:
        supplier.buy_one = original_buy
        _restore_notifications(originals)
        _disable_supplier()


def test_supplier_famgateway_payment_buys_once_duplicate_webhook_no_rebuy():
    _configure_supplier()
    _, fg_key = _configure_famgateway()
    pid = _make_supplier_product(pid="SUPPLIER-PID-FG", duration="3 Days")
    calls = []
    original_buy = supplier.buy_one
    original_create = famgateway.create_order
    originals = _silence_notifications()
    supplier.buy_one = lambda *args: (
        calls.append(args) or
        {"key": "SUP-FG-BBBB-2222", "reference": "ref-fg-1",
         "cost": 110.0, "balance": 890.0, "metadata": {"status": "success"}})
    famgateway.create_order = _mock_famgateway_create("fg_SUPPLIER1", payable="499.00")
    db = SessionLocal()
    try:
        order = services.create_order(db, 6002, "fg-supplier-buyer", pid)
        assert order is not None and calls == []
        order = services.start_famgateway_payment(db, order, customer_name="FG Buyer")
        order_id = order.id
        db.close()

        payload = {
            "event": "payment.success", "status": "success",
            "order_id": "fg_SUPPLIER1", "transaction_id": "fg-supplier-txn-1",
            "amount": "499.00", "utr": "555555555555", "sender_name": "FG Buyer",
        }
        r = _post_famgateway_webhook(payload, fg_key)
        assert r.status_code == 200, r.text
        assert r.json()["delivered"] is True
        assert len(calls) == 1
        assert calls[0][2:] == ("SUPPLIER-PID-FG", "3 Days")

        r = _post_famgateway_webhook(payload, fg_key)
        assert r.status_code == 200 and r.json()["duplicate"] is True
        assert r.json()["delivered"] is False
        assert len(calls) == 1
        db = SessionLocal()
        assert db.get(models.Order, order_id).status == "delivered"
        assert db.query(models.LicenseKey).filter_by(
            status="sold", order_id=order_id, source="supplier").count() == 1
        db.close()
    finally:
        supplier.buy_one = original_buy
        famgateway.create_order = original_create
        _restore_notifications(originals)
        _disable_supplier()


def test_supplier_definite_error_review_then_confirmed_manual_retry():
    _configure_supplier()
    pid = _make_supplier_product(pid="SUPPLIER-PID-RETRY")
    calls = []
    original_buy = supplier.buy_one
    originals = _silence_notifications()

    def fake_buy(*args):
        calls.append(args)
        if len(calls) == 1:
            raise supplier.SupplierDefiniteError(
                "Supplier rejected the purchase: Insufficient balance")
        return {"key": "SUP-RETRY-CCCC-3333", "reference": "ref-retry-1",
                "cost": 90.0, "balance": 10.0, "metadata": {"status": "success"}}
    supplier.buy_one = fake_buy
    db = SessionLocal()
    try:
        order = services.create_order(db, 6003, "retry-buyer", pid)
        order_id = order.id
        db.close()
        outcome = _confirm_famgateway_payment_and_fulfil(order_id)
        assert outcome["delivered"] is False and outcome["review"] is True
        db = SessionLocal()
        order = db.get(models.Order, order_id)
        assert order.fulfilment_status == "failed"
        assert "Insufficient balance" in order.supplier_error
        db.close()
        assert len(calls) == 1

        # Retry requires explicit confirmation that supplier panel was checked.
        r = client.post(f"/api/orders/{order_id}/retry-supplier",
                        json={"confirmed_checked_supplier_panel": False},
                        headers=auth_headers())
        assert r.status_code == 400
        assert len(calls) == 1

        r = client.post(f"/api/orders/{order_id}/retry-supplier",
                        json={"confirmed_checked_supplier_panel": True},
                        headers=auth_headers())
        assert r.status_code == 200, r.text
        assert r.json()["delivered"] is True
        assert len(calls) == 2
        db = SessionLocal()
        order = db.get(models.Order, order_id)
        assert order.status == "delivered" and order.supplier_attempt_count == 2
        db.close()
    finally:
        supplier.buy_one = original_buy
        _restore_notifications(originals)
        _disable_supplier()


def test_supplier_unknown_no_auto_retry_then_manual_key_fallback():
    _configure_supplier()
    pid = _make_supplier_product(pid="SUPPLIER-PID-UNKNOWN")
    calls = []
    original_buy = supplier.buy_one
    sent_users = []
    sent_admins = []
    originals = (services.notify_admins, services.notify_user)
    services.notify_admins = lambda db, text: sent_admins.append(text)
    services.notify_user = lambda db, user_id, text: sent_users.append((user_id, text)) or True

    def fake_buy(*args):
        calls.append(args)
        raise supplier.SupplierUnknownError(
            "Supplier purchase outcome is unknown; check the supplier panel before retrying")
    supplier.buy_one = fake_buy
    db = SessionLocal()
    try:
        order = services.create_order(db, 6004, "unknown-buyer", pid)
        order_id = order.id
        db.close()
        outcome = _confirm_famgateway_payment_and_fulfil(order_id)
        assert outcome["delivered"] is False and outcome["review"] is True
        db = SessionLocal()
        order = db.get(models.Order, order_id)
        assert order.fulfilment_status == "unknown"
        db.close()
        assert len(calls) == 1
        assert any("being checked" in text for _, text in sent_users)
        assert any("needs review" in text for text in sent_admins)

        # Confirming again must not automatically buy again.
        outcome = _confirm_famgateway_payment_and_fulfil(order_id)
        assert outcome["review"] is True
        assert len(calls) == 1
        assert client.post(f"/api/orders/{order_id}/reject", headers=auth_headers()).status_code == 405

        r = client.post(f"/api/orders/{order_id}/manual-key",
                        json={"key_value": "MANUAL-FALLBACK-DDDD-4444"},
                        headers=auth_headers())
        assert r.status_code == 200, r.text
        assert r.json()["delivered"] is True
        assert len(calls) == 1
        db = SessionLocal()
        order = db.get(models.Order, order_id)
        key = db.get(models.LicenseKey, order.license_key_id)
        assert order.status == "delivered"
        assert key.source == "manual" and key.status == "sold"
        db.close()
    finally:
        supplier.buy_one = original_buy
        services.notify_admins, services.notify_user = originals
        _disable_supplier()


def test_supplier_migration_idempotent():
    init_db()
    init_db()
    db = SessionLocal()
    settings = services.get_supplier_settings(db)
    assert settings.endpoint == supplier.ENDPOINT
    db.close()




# ---------- Bot Control Center upgrade (mocked; no real external calls) ----------

def _capture_telegram():
    sent = []
    original_send = telegram_api.send_message
    original_call = telegram_api.call

    def fake_send(token, chat_id, text, buttons=None):
        sent.append({"chat_id": chat_id, "text": text, "buttons": buttons})
        return {"message_id": len(sent)}

    telegram_api.send_message = fake_send
    telegram_api.call = lambda token, method, http_timeout=15, **kw: True
    db = SessionLocal()
    conn = services.get_connection(db)
    if not conn.bot_token_enc:
        conn.bot_token_enc = crypto.encrypt("123456:FAKE-TOKEN-FOR-TEST")
        db.commit()
    db.close()
    return sent, (original_send, original_call)


def _restore_telegram(originals):
    telegram_api.send_message, telegram_api.call = originals


def _callback(db, telegram_id, data, username="tester"):
    bot_worker._RATE_LIMITS.clear()
    bot_worker.handle_callback("fake-token", db, services.get_connection(db), {
        "id": "cb-test", "data": data,
        "message": {"chat": {"id": telegram_id}},
        "from": {"id": telegram_id, "username": username, "first_name": "Test"},
    })


def test_product_plans_legacy_sync_stock_and_soft_disable():
    h = auth_headers()
    # Legacy create auto-creates a default plan.
    r = client.post("/api/products", json={
        "name": "Legacy Plan Game", "price": 149, "device_types": ["ios", "all"],
    }, headers=h)
    assert r.status_code == 200, r.text
    legacy = r.json()
    assert legacy["device_types"] == ["ios", "all"]
    assert len(legacy["plans"]) == 1
    assert legacy["plans"][0]["user_price_paise"] == 14900
    # Legacy update syncs default plan price.
    r = client.put(f"/api/products/{legacy['id']}", json={
        "name": "Legacy Plan Game", "price": 199, "device_types": ["ios"],
    }, headers=h)
    assert r.json()["plans"][0]["user_price_paise"] == 19900

    # Multi-plan product, one supplier PID for all durations.
    r = client.post("/api/products", json={
        "name": "Multi Plan Game", "price": 0, "fulfilment_source": "local",
        "device_types": ["android_non_root", "android_root"],
        "custom_device_label": "", "display_position": 5,
        "plans": [
            {"duration_label": "1 Day", "user_price_paise": 9900,
             "reseller_price_paise": 7900, "remote_duration": "1 Day", "position": 0},
            {"duration_label": "7 Days", "price": 399, "reseller_price": 299,
             "remote_duration": "7 Days", "position": 1},
        ],
    }, headers=h)
    assert r.status_code == 200, r.text
    product = r.json()
    assert [p["duration_label"] for p in product["plans"]] == ["1 Day", "7 Days"]
    assert product["plans"][1]["user_price_paise"] == 39900
    assert product["price"] == 99
    plan_1d, plan_7d = product["plans"]

    # Plan-specific stock: 7-day key must not serve a 1-day order.
    r = client.post("/api/keys", json={
        "product_id": product["id"], "plan_id": plan_7d["id"],
        "key_value": "PLAN7-AAAA-1111"}, headers=h)
    assert r.status_code == 200, r.text
    db = SessionLocal()
    assert services.create_order(db, 900001, "u1", product["id"],
                                 plan_id=plan_1d["id"]) is None
    order = services.create_order(db, 900001, "u1", product["id"],
                                  plan_id=plan_7d["id"])
    assert order is not None and order.plan_label == "7 Days"
    assert order.amount_paise == 39900 and order.amount == 399
    db.close()

    # Product with orders: delete disables instead of breaking history.
    r = client.delete(f"/api/products/{product['id']}", headers=h)
    assert r.json()["disabled"] is True and r.json()["deleted"] is False
    # Plan soft-disable endpoint.
    r = client.delete(f"/api/products/{legacy['id']}/plans/{legacy['plans'][0]['id']}",
                      headers=h)
    assert r.json()["disabled"] is True and r.json()["plan"]["active"] is False


def test_product_import_csv_json_no_price_overwrite():
    h = auth_headers()
    csv_content = (
        "name,supplier_product_id,device_types,fulfilment_source,durations,prices,reseller_prices\n"
        "Imported Game,PID-IMP-1,android_non_root;ios,supplier,1 Day;7 Days,99;399,79;299\n"
        "Bad Row,,all,supplier,1 Day,99,\n"
    )
    r = client.post("/api/products/import", json={
        "format": "csv", "content": csv_content, "update_existing": False}, headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["created"] == 1 and len(data["errors"]) == 1
    products = client.get("/api/products", headers=h).json()
    imported = next(p for p in products if p["name"] == "Imported Game")
    assert imported["supplier_product_id"] == "PID-IMP-1"
    assert [p["user_price_paise"] for p in imported["plans"]] == [9900, 39900]
    assert imported["plans"][0]["reseller_price_paise"] == 7900

    # Re-import with different prices, update_existing=false: skipped, no overwrite.
    r = client.post("/api/products/import", json={
        "format": "json", "update_existing": False,
        "content": json.dumps([{
            "name": "Imported Game", "supplier_product_id": "PID-IMP-1",
            "fulfilment_source": "supplier", "device_types": ["all"],
            "plans": [{"duration_label": "1 Day", "user_price_paise": 11100,
                       "remote_duration": "1 Day"}]}])}, headers=h)
    assert r.json()["skipped"] == 1
    products = client.get("/api/products", headers=h).json()
    imported = next(p for p in products if p["name"] == "Imported Game")
    assert imported["plans"][0]["user_price_paise"] == 9900

    # update_existing=true updates prices/plans.
    r = client.post("/api/products/import", json={
        "format": "json", "update_existing": True,
        "content": json.dumps([{
            "name": "Imported Game", "supplier_product_id": "PID-IMP-1",
            "fulfilment_source": "supplier", "device_types": ["all"],
            "plans": [{"duration_label": "1 Day", "user_price_paise": 11100,
                       "remote_duration": "1 Day"}]}])}, headers=h)
    assert r.json()["updated"] == 1
    products = client.get("/api/products", headers=h).json()
    imported = next(p for p in products if p["name"] == "Imported Game")
    active = [p for p in imported["plans"] if p["active"]]
    assert len(active) == 1 and active[0]["user_price_paise"] == 11100
    assert client.post("/api/products/import", json={
        "format": "xml", "content": "x"}, headers=h).status_code == 400


def test_wallet_ledger_idempotency_no_negative_and_members_api():
    h = auth_headers()
    db = SessionLocal()
    services.upsert_bot_user(db, 900010, "wallet-user", "Wallet")
    ledger, created = services.credit_wallet(
        db, 900010, 50000, type="admin_adjust", reason="test credit",
        idempotency_key="test-credit-900010")
    assert created and ledger.balance_after_paise == 50000
    ledger2, created2 = services.credit_wallet(
        db, 900010, 50000, type="admin_adjust", reason="retry",
        idempotency_key="test-credit-900010")
    assert not created2 and ledger2.id == ledger.id
    assert services.wallet_balance(db, 900010) == 50000
    try:
        services.debit_wallet(db, 900010, 50001, type="purchase",
                              idempotency_key="test-overdraw-900010")
        raise AssertionError("overdraw should fail")
    except services.InsufficientBalance:
        pass
    assert services.wallet_balance(db, 900010) == 50000
    db.close()

    sent, originals = _capture_telegram()
    try:
        r = client.post("/api/members/900010/wallet-adjust", json={
            "amount_paise": 10000, "reason": "bonus",
            "idempotency_key": "api-adjust-900010"}, headers=h)
        assert r.status_code == 200 and r.json()["balance_paise"] == 60000
        r = client.post("/api/members/900010/wallet-adjust", json={
            "amount_paise": 10000, "reason": "bonus retry",
            "idempotency_key": "api-adjust-900010"}, headers=h)
        assert r.json()["duplicate"] is True and r.json()["balance_paise"] == 60000
        r = client.post("/api/members/900010/wallet-adjust", json={
            "amount_paise": -999999, "reason": "too much"}, headers=h)
        assert r.status_code == 400
        members = client.get("/api/members?search=wallet-user", headers=h).json()
        assert any(m["telegram_id"] == 900010 for m in members)
        r = client.post("/api/members/900010/ban", headers=h)
        assert r.json()["member"]["banned"] is True
        r = client.post("/api/members/900010/unban", headers=h)
        assert r.json()["member"]["banned"] is False
    finally:
        _restore_telegram(originals)


def test_manual_deposit_methods_and_approval_removed():
    h = auth_headers()
    for method in ("manual_upi", "binance", "paytm_manual"):
        r = client.post("/api/deposits", json={
            "telegram_user_id": 900020, "username": "dep-user",
            "amount_paise": 20000, "method": method}, headers=h)
        assert r.status_code == 400
    assert client.post("/api/deposits/1/approve", headers=h).status_code == 405
    assert client.post("/api/deposits/1/reject", headers=h).status_code == 405


def test_famgateway_deposit_webhook_credits_once():
    _, api_key = _configure_famgateway()
    h = auth_headers()
    original_create = famgateway.create_order
    famgateway.create_order = _mock_famgateway_create("fg_DEPOSIT1", payable="200.00")
    sent, originals = _capture_telegram()
    try:
        r = client.post("/api/deposits", json={
            "telegram_user_id": 900030, "username": "fg-dep",
            "amount_paise": 20000, "method": "famgateway",
            "start_checkout": True}, headers=h)
        assert r.status_code == 200, r.text
        deposit = r.json()
        assert deposit["provider_order_id"] == "fg_DEPOSIT1"
        payload = {
            "event": "payment.success", "status": "success",
            "order_id": "fg_DEPOSIT1", "transaction_id": "fg-dep-txn-1",
            "amount": "200.00", "utr": "999999999999", "sender_name": "FG Dep",
        }
        r = _post_famgateway_webhook(payload, api_key)
        assert r.status_code == 200, r.text
        assert r.json()["credited"] is True
        assert r.json()["deposit"]["status"] == "approved"
        r = _post_famgateway_webhook(payload, api_key)
        assert r.json()["duplicate"] is True and r.json()["credited"] is False
        db = SessionLocal()
        assert services.wallet_balance(db, 900030) == 20000
        db.close()
    finally:
        famgateway.create_order = original_create
        _restore_telegram(originals)


def test_reseller_approval_pricing_and_wallet_purchase_once():
    h = auth_headers()
    r = client.post("/api/products", json={
        "name": "Reseller Game", "price": 0,
        "plans": [{"duration_label": "1 Day", "user_price_paise": 10000,
                   "reseller_price_paise": 6000, "remote_duration": "1 Day"}],
    }, headers=h)
    product = r.json()
    plan_id = product["plans"][0]["id"]
    client.post("/api/keys/generate", json={
        "product_id": product["id"], "plan_id": plan_id, "count": 2,
        "prefix": "RSL"}, headers=h)

    sent, originals = _capture_telegram()
    db = SessionLocal()
    try:
        services.upsert_bot_user(db, 900040, "reseller-user", "Reseller")
        result = services.request_reseller(db, 900040, "reseller-user")
        assert result["status"] == "pending"
        pending = client.get("/api/resellers?status=pending", headers=h).json()
        assert any(m["telegram_id"] == 900040 for m in pending)
        # Not yet approved: user price applies.
        order = services.create_order(db, 900040, "reseller-user",
                                      product["id"], plan_id=plan_id)
        assert order.amount_paise == 10000 and order.buyer_is_reseller is False
        services.reject_order(db, order.id, notify=False)

        r = client.post("/api/resellers/900040/approve", headers=h)
        assert r.json()["member"]["is_reseller"] is True
        services.credit_wallet(db, 900040, 20000, type="admin_adjust",
                               reason="fund", idempotency_key="fund-900040")
        outcome = services.buy_with_wallet(db, 900040, "reseller-user",
                                           product["id"], plan_id=plan_id)
        assert outcome["delivered"] is True
        order = outcome["order"]
        assert order.amount_paise == 6000 and order.buyer_is_reseller is True
        assert order.payment_source == "wallet"
        assert services.wallet_balance(db, 900040) == 14000
        # Paying again does not debit twice.
        again = services.pay_order_with_wallet(db, order.id, notify=False)
        assert again["duplicate"] is True
        assert services.wallet_balance(db, 900040) == 14000
        assert db.query(models.Payment).filter_by(
            transaction_id=f"wallet:{order.id}").count() == 1

        r = client.post("/api/resellers/900040/disable", headers=h)
        assert r.json()["member"]["reseller_status"] == "disabled"
        r = client.post("/api/resellers/900040/enable", headers=h)
        assert r.json()["member"]["reseller_status"] == "approved"
    finally:
        _restore_telegram(originals)
        db.close()


def test_referral_once_bonus_and_lucky_cooldown():
    h = auth_headers()
    client.put("/api/store-settings", json={
        "referral_bonus_paise": 5000, "daily_gift_min_paise": 100,
        "daily_gift_max_paise": 100, "spin_cooldown_hours": 24}, headers=h)
    sent, originals = _capture_telegram()
    db = SessionLocal()
    try:
        services.upsert_bot_user(db, 900050, "referrer", "Referrer")
        services.upsert_bot_user(db, 900051, "referred", "Referred")
        assert services.apply_referral(db, 900051, 900051) is False  # anti-self
        assert services.apply_referral(db, 900051, 900050) is True
        assert services.apply_referral(db, 900051, 900050) is False  # once
        deposit = services.create_deposit(db, 900051, "referred", 10000,
                                          method="famgateway", notify=False)
        services.approve_deposit(db, deposit.id, notify=False)
        assert services.wallet_balance(db, 900050) == 5000
        # Second deposit: no second bonus.
        deposit2 = services.create_deposit(db, 900051, "referred", 10000,
                                           method="famgateway", notify=False)
        services.approve_deposit(db, deposit2.id, notify=False)
        assert services.wallet_balance(db, 900050) == 5000
        referrer = db.query(models.BotUser).filter_by(telegram_id=900050).one()
        assert referrer.referral_earnings_paise == 5000

        result = services.claim_lucky(db, 900050)
        assert result["amount_paise"] == 100
        assert services.wallet_balance(db, 900050) == 5100
        try:
            services.claim_lucky(db, 900050)
            raise AssertionError("second lucky claim should be blocked")
        except ValueError as exc:
            assert "already claimed" in str(exc)
        assert services.wallet_balance(db, 900050) == 5100
    finally:
        _restore_telegram(originals)
        db.close()
        client.put("/api/store-settings", json={"referral_bonus_paise": 0},
                   headers=h)


def test_broadcast_idempotent_queue_counts():
    h = auth_headers()
    db = SessionLocal()
    for telegram_id in (900060, 900061, 900062):
        services.upsert_bot_user(db, telegram_id, f"bc{telegram_id}", "BC")
    db.close()
    sent, originals = _capture_telegram()
    try:
        r = client.post("/api/broadcasts", json={
            "message": "Hello store!", "button_label": "Open",
            "button_url": "https://t.me/KALAMFFPANEL1BOT",
            "target": "all", "client_request_id": "bc-test-1"}, headers=h)
        assert r.status_code == 200, r.text
        broadcast = r.json()
        assert broadcast["total_count"] >= 3 and broadcast["duplicate"] is False
        r = client.post("/api/broadcasts", json={
            "message": "Hello store!", "target": "all",
            "client_request_id": "bc-test-1"}, headers=h)
        assert r.json()["id"] == broadcast["id"] and r.json()["duplicate"] is True

        # Fail delivery to one user; queue processing counts both outcomes.
        real_fake = telegram_api.send_message
        def flaky(token, chat_id, text, buttons=None):
            if chat_id == 900061:
                raise telegram_api.TelegramError("blocked")
            return real_fake(token, chat_id, text, buttons)
        telegram_api.send_message = flaky
        db = SessionLocal()
        result = services.process_broadcast_queue(db, limit=1000, delay_seconds=0)
        db.close()
        assert result["failed"] >= 1 and result["sent"] >= 2
        assert result["remaining"] == 0
        detail = client.get(f"/api/broadcasts/{broadcast['id']}", headers=h).json()
        assert detail["status"] == "completed"
        assert detail["sent_count"] + detail["failed_count"] == detail["total_count"]
        assert detail["failed_count"] >= 1
        assert any("Hello store!" in s["text"] for s in sent)
    finally:
        _restore_telegram(originals)


def test_bot_menu_rows_admin_custom_deep_links_and_language():
    h = auth_headers()
    r = client.post("/api/products", json={
        "name": "Deep Link Game", "price": 0,
        "plans": [{"duration_label": "3 Days", "user_price_paise": 25000,
                   "remote_duration": "3 Days"}]}, headers=h)
    product = r.json()
    plan_id = product["plans"][0]["id"]
    client.post("/api/keys/generate", json={
        "product_id": product["id"], "plan_id": plan_id, "count": 1,
        "prefix": "DEEP"}, headers=h)
    client.put("/api/store-settings", json={
        "dashboard_url": "https://shop.example.com/admin",
        "support_username": "kalam_support",
        "custom_buttons": [{"label": "Offers", "url": "https://t.me/KALAMFFPANEL1BOT",
                            "emoji": "🎁", "order": 0, "enabled": True}]}, headers=h)
    db = SessionLocal()
    conn = services.get_connection(db)
    conn.admin_chat_ids = "900070"
    db.commit()
    try:
        admin_menu = bot_worker.main_menu(db, conn, 900070)
        labels = [[b["text"] for b in row] for row in admin_menu]
        assert labels[0] == ["🛠️ Admin Panel"]
        assert admin_menu[0][0]["web_app"]["url"] == "https://shop.example.com/admin"
        assert labels[1] == ["🛍️ Shop / Store Product"]
        assert labels[2] == ["🔄 Check Update", "💰 Add Balance"]
        assert labels[3] == ["👤 My Profile", "📜 All History"]
        assert labels[4] == ["👥 Referral", "❓ How To Use"]
        assert labels[5] == ["⭐ Upgrade To Reseller", "💬 Support"]
        assert labels[6] == ["🍀 Lucky"]
        assert labels[7] == ["🏆 Top 5 Sellers Monthly"]
        assert labels[8] == ["🌐 Language"]
        assert labels[9] == ["🎁 Offers"]
        user_menu = bot_worker.main_menu(db, conn, 900071)
        assert all("Admin Panel" not in b["text"] for row in user_menu for b in row)

        sent, originals = _capture_telegram()
        try:
            # Product+plan deep link opens plan payment options.
            bot_worker.handle_message("fake-token", db, conn, {
                "chat": {"id": 900071}, "text": f"/start product_{product['id']}_{plan_id}",
                "from": {"id": 900071, "username": "deeplink", "first_name": "Deep"}})
            assert "Deep Link Game" in sent[-1]["text"]
            callbacks = [b.get("callback_data", "") for row in sent[-1]["buttons"] for b in row]
            assert f"paywallet:{product['id']}:{plan_id}" in callbacks
            # Wallet purchase with no balance prompts to add balance.
            _callback(db, 900071, f"paywallet:{product['id']}:{plan_id}", "deeplink")
            assert "Insufficient wallet balance" in sent[-1]["text"]
            # Shop -> device -> product flow.
            _callback(db, 900071, "shop", "deeplink")
            assert "device" in sent[-1]["text"].lower()
            _callback(db, 900071, "dev:all", "deeplink")
            assert "Deep Link Game" in json.dumps(sent[-1]["buttons"])
            # Language switch stored + Tamil prompt.
            _callback(db, 900071, "lang:ta", "deeplink")
            db.expire_all()
            user = db.query(models.BotUser).filter_by(telegram_id=900071).one()
            assert user.language == "ta"
            assert "மொழி" in sent[-1]["text"]
            # Referral deep link records once.
            bot_worker.handle_message("fake-token", db, conn, {
                "chat": {"id": 900072}, "text": "/start ref_900071",
                "from": {"id": 900072, "username": "newref", "first_name": "New"}})
            db.expire_all()
            referred = db.query(models.BotUser).filter_by(telegram_id=900072).one()
            assert referred.referred_by_telegram_id == 900071
            # Add-balance custom amount state.
            _callback(db, 900072, "dep_custom", "newref")
            bot_worker.handle_message("fake-token", db, conn, {
                "chat": {"id": 900072}, "text": "200",
                "from": {"id": 900072, "username": "newref", "first_name": "New"}})
            callbacks = [b.get("callback_data", "") for row in sent[-1]["buttons"] for b in row]
            assert "dep_method:manual_upi:20000" not in callbacks
            assert "FamPay QR" in sent[-1]["text"]
            # Top 5 + profile + history render.
            _callback(db, 900072, "top5", "newref")
            assert "Top 5" in sent[-1]["text"]
            _callback(db, 900072, "profile", "newref")
            assert "My Profile" in sent[-1]["text"]
        finally:
            _restore_telegram(originals)
    finally:
        db.close()
        client.put("/api/store-settings", json={
            "dashboard_url": "", "custom_buttons": []}, headers=h)


def test_supplier_endpoint_allowlist_master_optional_and_test_no_secret():
    h = auth_headers()
    # Invalid endpoint rejected.
    r = client.put("/api/supplier-settings", json={
        "enabled": True, "api_key": "supplier-api-test-xyz",
        "endpoint": "https://evil.example.com/api/reseller_v1.php"}, headers=h)
    assert r.status_code == 400
    # AdminPanels endpoint, API key only (master optional/cleared).
    r = client.put("/api/supplier-settings", json={
        "enabled": True, "api_key": "supplier-api-test-xyz",
        "clear_master_key": True,
        "endpoint": "https://adminpanels.to/api/reseller_v1.php"}, headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["endpoint"] == "https://adminpanels.to/api/reseller_v1.php"
    assert data["configured"] is True
    assert data["master_key_set"] is False
    assert data["master_key_required"] is False
    assert "supplier-api-test-xyz" not in json.dumps(data)

    captured = {}
    original_reach = services.check_supplier_reachability
    services.check_supplier_reachability = lambda endpoint: (
        captured.update({"endpoint": endpoint}) or
        {"reachable": True, "host": "adminpanels.to", "http_status": 200})
    try:
        r = client.post("/api/supplier-settings/test", headers=h)
        assert r.status_code == 200, r.text
        result = r.json()
        assert captured["endpoint"] == "https://adminpanels.to/api/reseller_v1.php"
        assert result["reachable"] is True
        assert result["auth_verified"] is False
        assert "first real order" in result["message"]
        assert "supplier-api-test-xyz" not in json.dumps(result)
    finally:
        services.check_supplier_reachability = original_reach

    # buy_one: selected endpoint, no master header when master absent.
    captured_buy = {}
    class FakeResponse:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, limit=-1):
            return json.dumps({"status": "success", "key": "AP-KEY-1111-2222"}).encode()
    def fake_opener(req, timeout=20, context=None):
        captured_buy["url"] = req.full_url
        captured_buy["headers"] = {k.lower(): v for k, v in req.header_items()}
        captured_buy["form"] = urllib.parse.parse_qs(req.data.decode())
        return FakeResponse()
    result = supplier.buy_one(
        "api-only-key", "", "PID-AP-1", "1 Day", opener=fake_opener,
        endpoint="https://adminpanels.to/api/reseller_v1.php")
    assert result["key"] == "AP-KEY-1111-2222"
    assert captured_buy["url"] == "https://adminpanels.to/api/reseller_v1.php"
    assert "x-master-key" not in captured_buy["headers"]
    assert captured_buy["form"]["quantity"] == ["1"]
    try:
        supplier.buy_one("k", "", "PID", "1 Day", opener=fake_opener,
                         endpoint="https://evil.example.com/x.php")
        raise AssertionError("non-allowlisted endpoint should be rejected")
    except supplier.SupplierDefiniteError:
        pass
    # Restore default endpoint + disabled for other tests/reruns.
    client.put("/api/supplier-settings", json={
        "enabled": False, "api_key": "", "master_key": "",
        "endpoint": "https://bantibhaiya.to/api/reseller_v1.php"}, headers=h)


def test_store_settings_defaults_validation_and_test_alert():
    h = auth_headers()
    data = client.get("/api/store-settings", headers=h).json()
    assert data["shop_name"] == "KALAM FF PANEL"
    assert data["primary_gateway"] == "famgateway"
    for body in (
        {"min_deposit_paise": 50000, "max_deposit_paise": 1000},
        {"private_admin_channel_id": "not-a-channel!!"},
        {"custom_buttons": [{"label": "X", "url": "notaurl"}]},
        {"dashboard_url": "ftp://example.com"},
        {"support_username": "bad name!"},
        {"daily_gift_min_paise": 1000, "daily_gift_max_paise": 100},
    ):
        r = client.put("/api/store-settings", json=body, headers=h)
        assert r.status_code == 400, (body, r.text)

    # Unconfigured channels: no fake success.
    client.put("/api/store-settings", json={
        "private_admin_channel_id": "", "public_feedback_channel_id": ""}, headers=h)
    r = client.post("/api/store-settings/test-alert", headers=h)
    assert r.json()["ok"] is False
    assert all(t["configured"] is False for t in r.json()["targets"])

    sent, originals = _capture_telegram()
    try:
        client.put("/api/store-settings", json={
            "private_admin_channel_id": "-1001234567890",
            "binance_enabled": True, "binance_pay_id": "123456789",
            "binance_usdt_rate": 90.5,
            "paytm_upi_id": "kalam@paytm",
            "paytm_instructions": "Manual verify"}, headers=h)
        r = client.post("/api/store-settings/test-alert", headers=h)
        targets = {t["target"]: t for t in r.json()["targets"]}
        assert targets["private_admin_channel"]["ok"] is True
        assert targets["public_feedback_channel"]["ok"] is False
        assert any(str(s["chat_id"]) == "-1001234567890" for s in sent)
        data = client.get("/api/store-settings", headers=h).json()
        assert data["primary_gateway"] == "famgateway"
        assert "binance_enabled" not in data
        assert "paytm_upi_id" not in data
    finally:
        _restore_telegram(originals)
        client.put("/api/store-settings", json={
            "private_admin_channel_id": "", "binance_enabled": False,
            "paytm_upi_id": ""}, headers=h)


def test_dashboard_ist_stats_key_history_and_product_links():
    h = auth_headers()
    import datetime as dt
    today_ist = models.now().astimezone(services.IST).date()
    db = SessionLocal()
    conn = services.get_connection(db)
    conn.bot_username = ""
    db.commit()
    db.close()
    try:
        links = client.get("/api/product-links", headers=h).json()
        assert links["bot_username"] == "KALAMFFPANEL1BOT"
        assert links["products"]
        first = links["products"][0]
        assert first["link"] == f"https://t.me/KALAMFFPANEL1BOT?start=product_{first['product_id']}"
        assert "_start=product_" not in first["link"]
        plan_link = first["plans"][0]["link"]
        assert plan_link.endswith(f"product_{first['product_id']}_{first['plans'][0]['plan_id']}")
    finally:
        db = SessionLocal()
        conn = services.get_connection(db)
        conn.bot_username = "kalam_keys_bot"
        db.commit()
        db.close()

    dash = client.get(f"/api/dashboard?date={today_ist.isoformat()}", headers=h).json()
    assert dash["date"] == today_ist.isoformat()
    assert dash["timezone"] == "Asia/Kolkata"
    assert dash["today_sold"] >= 1
    assert dash["today_revenue_paise"] > 0
    assert dash["users"] >= 1 and dash["resellers"] >= 1
    assert dash["total_wallet_balance_paise"] >= 0
    # Opening balance = current total minus ledger deltas since IST midnight.
    db = SessionLocal()
    midnight_utc = dt.datetime.combine(
        today_ist, dt.time.min, tzinfo=services.IST).astimezone(dt.timezone.utc)
    deltas = sum(
        e.delta_paise for e in db.query(models.WalletLedger).all()
        if services._aware(e.created_at) >= midnight_utc)
    assert dash["opening_balance_paise"] == \
        dash["total_wallet_balance_paise"] - deltas
    db.close()
    assert dash["inventory"]
    assert {"product_name", "plan_label", "source", "stock", "api_badge"} <= \
        set(dash["inventory"][0])
    for legacy_field in ("total_users", "total_orders", "total_revenue",
                         "available_keys", "sold_keys", "reserved_keys",
                         "supplier_review_orders", "bot", "recent_orders",
                         "recent_payments", "recent_activity"):
        assert legacy_field in dash
    past = client.get("/api/dashboard?date=2020-01-01", headers=h).json()
    assert past["today_sold"] == 0 and past["today_revenue_paise"] == 0
    assert client.get("/api/dashboard?date=not-a-date", headers=h).status_code == 400

    history = client.get("/api/key-history?status=delivered", headers=h).json()
    assert history
    row = history[0]
    assert row["masked_key_preview"]
    assert "••••" in row["masked_key_preview"]
    db = SessionLocal()
    order = db.get(models.Order, row["order_id"])
    key = db.get(models.LicenseKey, order.license_key_id)
    if key:
        assert key.key_value not in json.dumps(history)
    db.close()
    searched = client.get(
        f"/api/key-history?search={row['product_name']}", headers=h).json()
    assert any(r["order_id"] == row["order_id"] for r in searched)


def test_admin_password_change_hash_and_token_invalidation():
    h = auth_headers()
    old_token = h["Authorization"].split()[1]
    profile = client.get("/api/admin/profile", headers=h).json()
    assert profile["shop_name"] == "KALAM FF PANEL"
    assert client.post("/api/admin/change-password", json={
        "current_password": "wrong", "new_password": "new-admin-pass-1"},
        headers=h).status_code == 401
    assert client.post("/api/admin/change-password", json={
        "current_password": "test-admin-pass", "new_password": "short"},
        headers=h).status_code == 400
    r = client.post("/api/admin/change-password", json={
        "current_password": "test-admin-pass",
        "new_password": "new-admin-pass-1"}, headers=h)
    assert r.status_code == 200, r.text
    new_token = r.json()["token"]
    # Old token invalidated; env password no longer works; DB hash stored.
    assert client.get("/api/dashboard", headers={
        "Authorization": f"Bearer {old_token}"}).status_code == 401
    assert client.post("/api/auth/login", json={
        "password": "test-admin-pass"}).status_code == 401
    db = SessionLocal()
    account = db.get(models.AdminAccount, 1)
    assert account.password_hash and "new-admin-pass-1" not in account.password_hash
    assert account.password_salt
    db.close()
    # Change back so the suite/reruns keep using the test password.
    r = client.post("/api/admin/change-password", json={
        "current_password": "new-admin-pass-1",
        "new_password": "test-admin-pass"},
        headers={"Authorization": f"Bearer {new_token}"})
    assert r.status_code == 200, r.text
    assert client.get("/api/dashboard", headers=auth_headers()).status_code == 200


# ---- optional Firebase website-admin login (bot untouched) ----
def _firebase_env(monkeypatch, emails="admin@example.com"):
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "test-project")
    monkeypatch.setenv("FIREBASE_ADMIN_EMAILS", emails)


def test_firebase_login_allowed_admin_and_password_fallback(monkeypatch):
    _firebase_env(monkeypatch)
    synced = {}
    monkeypatch.setattr(firebase_auth, "verify_id_token", lambda token: {
        "uid": "uid-admin-1", "email": "Admin@Example.com",
        "email_verified": True, "name": "Kalam"})
    monkeypatch.setattr(firebase_auth, "sync_admin_profile",
                        lambda uid, profile: synced.update(uid=uid, profile=profile) or True)
    cfg = client.get("/api/auth/config").json()
    assert cfg["firebase_enabled"] is True and cfg["admin_password_login"] is True
    r = client.post("/api/auth/firebase", json={"id_token": "mocked-token"})
    assert r.status_code == 200, r.text
    h = {"Authorization": f"Bearer {r.json()['token']}"}
    assert client.get("/api/dashboard", headers=h).status_code == 200
    profile = client.get("/api/admin/profile", headers=h).json()
    assert profile["firebase_linked"] is True
    assert profile["firebase_email"] == "admin@example.com"
    # Firestore sync payload is non-secret setup status only.
    assert synced["uid"] == "uid-admin-1"
    blob = json.dumps(synced["profile"]).lower()
    for bad in ("token", "secret", "password", "api_key", "chat_id", "wallet"):
        assert bad not in blob
    assert synced["profile"]["bot_connected"] in (True, False)
    # Existing admin-password login still works as fallback/recovery.
    assert client.post("/api/auth/login",
                       json={"password": "test-admin-pass"}).status_code == 200


def test_firebase_login_rejects_invalid_unverified_and_non_admin(monkeypatch):
    _firebase_env(monkeypatch)
    def invalid(token):
        raise firebase_auth.FirebaseAuthError("Invalid or expired Firebase login")
    monkeypatch.setattr(firebase_auth, "verify_id_token", invalid)
    assert client.post("/api/auth/firebase",
                       json={"id_token": "bad"}).status_code == 401
    monkeypatch.setattr(firebase_auth, "verify_id_token", lambda token: {
        "uid": "uid-2", "email": "admin@example.com", "email_verified": False})
    assert client.post("/api/auth/firebase",
                       json={"id_token": "unverified"}).status_code == 403
    monkeypatch.setattr(firebase_auth, "verify_id_token", lambda token: {
        "uid": "uid-3", "email": "stranger@example.com", "email_verified": True})
    assert client.post("/api/auth/firebase",
                       json={"id_token": "stranger"}).status_code == 403
    # Frontend-supplied uid/email without a verified token is never enough.
    assert client.post("/api/auth/firebase", json={
        "id_token": "", "uid": "uid-admin-1",
        "email": "admin@example.com"}).status_code in (401, 403, 422)
    # Password fallback is unaffected by Firebase failures.
    assert client.post("/api/auth/login",
                       json={"password": "test-admin-pass"}).status_code == 200


def test_firebase_not_configured_keeps_password_only(monkeypatch):
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "")
    monkeypatch.setenv("FIREBASE_ADMIN_EMAILS", "")
    cfg = client.get("/api/auth/config").json()
    assert cfg["firebase_enabled"] is False and cfg["admin_password_login"] is True
    assert client.post("/api/auth/firebase",
                       json={"id_token": "anything"}).status_code == 503
    assert client.post("/api/auth/login",
                       json={"password": "test-admin-pass"}).status_code == 200


def test_firestore_profile_sync_filters_secrets(monkeypatch):
    written = {}
    class FakeDoc:
        def set(self, data, merge=False):
            written.update(data)
    class FakeCollection:
        def document(self, uid):
            written["__uid__"] = uid
            return FakeDoc()
    class FakeClient:
        def collection(self, name):
            written["__collection__"] = name
            return FakeCollection()
    monkeypatch.setattr(firebase_auth, "_firestore_client", lambda: FakeClient())
    ok = firebase_auth.sync_admin_profile("uid-9", {
        "email": "admin@example.com", "shop_name": "KALAM FF PANEL",
        "bot_token": "should-not-write", "api_key": "should-not-write",
        "gmail_app_password": "should-not-write", "wallet_balance": 500,
        "bot_connected": True})
    assert ok is True
    assert written["__collection__"] == "users" and written["__uid__"] == "uid-9"
    assert written["email"] == "admin@example.com"
    for bad in ("bot_token", "api_key", "gmail_app_password", "wallet_balance"):
        assert bad not in written
    # No credentials configured -> sync is a safe no-op.
    monkeypatch.setattr(firebase_auth, "_firestore_client", lambda: None)
    assert firebase_auth.sync_admin_profile("uid-9", {"email": "a@b.c"}) is False



def test_firebase_jwks_verification_without_service_account(monkeypatch):
    import time as _time
    import jwt as _jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jwt.algorithms import RSAAlgorithm

    _firebase_env(monkeypatch)
    monkeypatch.delenv("FIREBASE_SERVICE_ACCOUNT_JSON", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk.update(kid="test-kid", alg="RS256", use="sig")
    monkeypatch.setattr(firebase_auth, "_fetch_jwks", lambda force=False: [public_jwk])
    now = int(_time.time())
    token = _jwt.encode({
        "sub": "uid-jwks-1", "email": "admin@example.com",
        "email_verified": True, "aud": "test-project",
        "iss": "https://securetoken.google.com/test-project",
        "iat": now, "exp": now + 3600, "auth_time": now,
    }, private_key, algorithm="RS256", headers={"kid": "test-kid"})
    claims = firebase_auth.verify_id_token(token)
    assert claims["uid"] == "uid-jwks-1"
    assert firebase_auth.check_admin_claims(claims) == ("uid-jwks-1", "admin@example.com")


# ---- connection preservation (updates must never disconnect) ----
def _save_healthy_connections():
    db = SessionLocal()
    conn = services.get_connection(db)
    conn.bot_token_enc = crypto.encrypt("123456:PRESERVE-BOT-TOKEN")
    conn.api_key_enc = crypto.encrypt("preserve-bot-api-key")
    conn.admin_chat_ids = "111,222"
    conn.bot_username = "kalam_keys_bot"
    conn.bot_id = 999
    conn.connected = True
    conn.status = "connecting"
    preservation.snapshot_bot(db, conn, desired_state="connected")
    # Single-form setup like Kalam's dashboard: remove older test forms so
    # restore/tombstone assertions target the one saved connection.
    db.query(models.PaymentMethod).filter_by(method_type="famgateway").delete()
    method = models.PaymentMethod(
        name="FamGateway", method_type="famgateway", gateway_name="FamGateway",
        api_key_enc=crypto.encrypt("preserve-fam-api-key"),
        webhook_secret_enc=crypto.encrypt("preserve-webhook-secret"),
        public_base_url="https://shop.example.com", active=True)
    db.add(method)
    db.flush()
    preservation.snapshot_famgateway(db, method, desired_state="active")
    db.commit()
    method_id = method.id
    db.close()
    return method_id


def test_preservation_restores_blanked_connections_on_restart(monkeypatch):
    for name in ("TELEGRAM_BOT_TOKEN", "BOT_TOKEN", "FAMGATEWAY_API_KEY",
                 "FAMGATEWAY_PUBLIC_BASE_URL", "RENDER_EXTERNAL_URL"):
        monkeypatch.delenv(name, raising=False)
    method_id = _save_healthy_connections()
    # Simulate an update/redeploy blanking + deactivating live rows.
    db = SessionLocal()
    conn = db.get(models.BotConnection, 1)
    conn.bot_token_enc = ""
    conn.api_key_enc = ""
    conn.admin_chat_ids = ""
    conn.connected = False
    conn.status = "disconnected"
    method = db.get(models.PaymentMethod, method_id)
    method.api_key_enc = ""
    method.webhook_secret_enc = ""
    method.public_base_url = ""
    method.active = False
    db.commit()
    db.close()
    init_db()  # startup preservation pass
    db = SessionLocal()
    conn = db.get(models.BotConnection, 1)
    assert conn.connected is True
    assert crypto.decrypt(conn.bot_token_enc) == "123456:PRESERVE-BOT-TOKEN"
    assert crypto.decrypt(conn.api_key_enc) == "preserve-bot-api-key"
    assert conn.admin_chat_ids == "111,222" and conn.bot_username == "kalam_keys_bot"
    method = db.get(models.PaymentMethod, method_id)
    assert method.active is True
    assert crypto.decrypt(method.api_key_enc) == "preserve-fam-api-key"
    assert crypto.decrypt(method.webhook_secret_enc) == "preserve-webhook-secret"
    assert method.public_base_url == "https://shop.example.com"
    status = preservation.preservation_status(db)
    assert status["bot_connected"] and status["famgateway_configured"]
    assert status["bot_vault_present"] and status["famgateway_vault_present"]
    assert "PRESERVE" not in json.dumps(status)
    db.close()


def test_preservation_tombstones_are_never_resurrected(monkeypatch):
    _save_healthy_connections()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "999999:ENV-TOKEN")
    monkeypatch.setenv("FAMGATEWAY_API_KEY", "env-fam-key")
    monkeypatch.setenv("FAMGATEWAY_PUBLIC_BASE_URL", "https://shop.example.com")
    h = auth_headers()
    assert client.post("/api/bot/disconnect", headers=h).json()["connected"] is False
    db = SessionLocal()
    method = services.get_famgateway_method(db)
    method_id = method.id
    db.close()
    assert client.delete(f"/api/payment-methods/{method_id}", headers=h).status_code == 200
    init_db()
    db = SessionLocal()
    conn = db.get(models.BotConnection, 1)
    assert conn.connected is False  # env/vault must not resurrect explicit disconnect
    assert services.get_famgateway_method(db) is None
    db.close()
    # Restore healthy state for later tests / reruns.
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("FAMGATEWAY_API_KEY", raising=False)
    monkeypatch.delenv("FAMGATEWAY_PUBLIC_BASE_URL", raising=False)
    _save_healthy_connections()


def test_preservation_env_recovery_restores_blank_database(monkeypatch):
    # Blank DB + no vault (fresh database after redeploy), env values exist.
    db = SessionLocal()
    db.query(models.ConnectionVault).delete()
    db.query(models.PaymentMethod).filter_by(method_type="famgateway").delete()
    conn = db.get(models.BotConnection, 1)
    conn.bot_token_enc = ""
    conn.api_key_enc = ""
    conn.admin_chat_ids = ""
    conn.connected = False
    conn.status = "disconnected"
    db.commit()
    db.close()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "777777:ENV-RECOVERY-TOKEN")
    monkeypatch.setenv("ADMIN_CHAT_IDS", "333,444")
    monkeypatch.setenv("FAMGATEWAY_API_KEY", "env-recovery-fam-key")
    monkeypatch.setenv("FAMGATEWAY_PUBLIC_BASE_URL", "https://recovered.example.com")
    init_db()
    db = SessionLocal()
    conn = db.get(models.BotConnection, 1)
    assert conn.connected is True
    assert crypto.decrypt(conn.bot_token_enc) == "777777:ENV-RECOVERY-TOKEN"
    assert conn.admin_chat_ids == "333,444"
    method = services.get_famgateway_method(db)
    assert method is not None and method.active is True
    assert crypto.decrypt(method.api_key_enc) == "env-recovery-fam-key"
    assert method.public_base_url == "https://recovered.example.com"
    db.close()
    for name in ("TELEGRAM_BOT_TOKEN", "ADMIN_CHAT_IDS", "FAMGATEWAY_API_KEY",
                 "FAMGATEWAY_PUBLIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    _save_healthy_connections()


def test_preservation_old_secret_key_decrypt_and_reencrypt(monkeypatch):
    from backend import config as backend_config
    current = backend_config.SECRET_KEY
    backend_config.SECRET_KEY = "old-secret-key-for-test"
    try:
        stored = crypto.encrypt("rotate-me-secret")
    finally:
        backend_config.SECRET_KEY = current
    monkeypatch.setenv("OLD_SECRET_KEYS", "another-old,old-secret-key-for-test")
    plain, used_old = crypto.decrypt_with_info(stored)
    assert plain == "rotate-me-secret" and used_old is True
    assert crypto.decrypt(stored) == "rotate-me-secret"
    # Restore pass re-encrypts vault/live secrets under the current key.
    _save_healthy_connections()
    db = SessionLocal()
    conn = db.get(models.BotConnection, 1)
    backend_config.SECRET_KEY = "old-secret-key-for-test"
    try:
        conn.bot_token_enc = crypto.encrypt("123456:PRESERVE-BOT-TOKEN")
    finally:
        backend_config.SECRET_KEY = current
    db.commit()
    assert preservation.restore_bot(db) is True
    db.commit()
    monkeypatch.delenv("OLD_SECRET_KEYS", raising=False)
    assert crypto.decrypt(conn.bot_token_enc) == "123456:PRESERVE-BOT-TOKEN"
    db.close()


def test_preservation_blank_famgateway_edit_preserves_secrets():
    h = auth_headers()
    r = client.post("/api/payment-methods", json={
        "name": "FamGateway", "method_type": "famgateway",
        "api_key": "blank-edit-fam-key", "webhook_secret": "blank-edit-webhook",
        "public_base_url": "https://shop.example.com", "active": True,
    }, headers=h)
    assert r.status_code == 200, r.text
    method_id = r.json()["id"]
    r = client.put(f"/api/payment-methods/{method_id}", json={
        "name": "FamGateway", "method_type": "famgateway",
        "api_key": "", "webhook_secret": "", "public_base_url": "",
        "active": True,
    }, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["public_base_url"] == "https://shop.example.com"
    db = SessionLocal()
    method = db.get(models.PaymentMethod, method_id)
    assert crypto.decrypt(method.api_key_enc) == "blank-edit-fam-key"
    assert crypto.decrypt(method.webhook_secret_enc) == "blank-edit-webhook"
    assert method.active is True
    db.close()
    _save_healthy_connections()


def test_preservation_reactivates_legacy_disconnected_saved_connections():
    from backend import preservation
    db = SessionLocal()
    try:
        # Simulate pre-preservation update damage: secrets/settings saved,
        # flags flipped off, and no vault/tombstone exists yet.
        db.query(models.ConnectionVault).delete()
        conn = db.get(models.BotConnection, 1) or models.BotConnection(id=1)
        conn.bot_token_enc = crypto.encrypt("123456:legacy-bot-token")
        conn.admin_chat_ids = "111222333"
        conn.bot_username = "KALAMFFPANEL1BOT"
        conn.connected = False
        conn.status = "disconnected"
        db.add(conn)
        method = db.query(models.PaymentMethod).filter_by(
            method_type="famgateway").order_by(models.PaymentMethod.id.desc()).first()
        if method is None:
            method = models.PaymentMethod(name="FamGateway", method_type="famgateway")
            db.add(method)
        method.api_key_enc = crypto.encrypt("legacy-famgateway-key")
        method.public_base_url = "https://shop.example.com"
        method.active = False
        db.commit()
        assert preservation.restore_connections(db) is True
        db.refresh(conn); db.refresh(method)
        assert conn.connected is True and conn.status == "connecting"
        assert crypto.decrypt(conn.bot_token_enc) == "123456:legacy-bot-token"
        assert method.active is True
        assert crypto.decrypt(method.api_key_enc) == "legacy-famgateway-key"
    finally:
        db.close()


# ---- Kalam Pay Gateway (own gateway; mocked HTTP, no real payment) ----

def _configure_kalam_pay(api_key="kalam-pay-test-key", secret="whsec-kalam-test"):
    h = auth_headers()
    r = client.post("/api/payment-methods", json={
        "name": "Kalam Pay Gateway", "method_type": "kalam_pay",
        "api_key": api_key, "webhook_secret": secret,
        "gateway_base_url": "https://kalam-pay.example.com/",
        "public_base_url": "https://shop.example.com/", "active": True,
    }, headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    assert api_key not in json.dumps(data) and secret not in json.dumps(data)
    assert data["gateway_base_url"] == "https://kalam-pay.example.com"
    assert data["kalam_pay_webhook_url"] == "https://shop.example.com/api/webhooks/kalam-pay"
    assert data["configured"] is True
    return data["id"], api_key, secret


def _mock_kalam_create(provider_order_id, payable, captured=None):
    def fake_create(base_url, api_key, amount, customer_name="",
                    webhook_url="", redirect_url="", reference="",
                    idempotency_key=""):
        if captured is not None:
            captured.update({"base_url": base_url, "api_key": api_key,
                             "amount": amount, "webhook_url": webhook_url,
                             "reference": reference,
                             "idempotency_key": idempotency_key})
        return {"success": True, "order_id": provider_order_id,
                "amount": float(amount), "payable_amount": float(payable),
                "status": "PENDING",
                "payment_url": f"https://kalam-pay.example.com/pay/{provider_order_id}",
                "qr_code_url": f"https://kalam-pay.example.com/api/pay/{provider_order_id}/qr.png",
                "upi_intent": f"upi://pay?pa=kalam%40okbank&am={payable}&cu=INR",
                "expires_at": "2999-01-01T00:00:00+00:00"}
    return fake_create


def test_kalam_pay_primary_selector_and_blank_secret_preservation():
    h = auth_headers()
    # Default remains FamGateway until Kalam explicitly switches.
    r = client.put("/api/store-settings", json={"primary_gateway": "famgateway"}, headers=h)
    assert r.json()["primary_gateway"] == "famgateway"
    method_id, api_key, secret = _configure_kalam_pay()
    r = client.put(f"/api/payment-methods/{method_id}", json={
        "name": "Kalam Pay Gateway", "method_type": "kalam_pay",
        "api_key": "", "webhook_secret": "", "gateway_base_url": "",
        "public_base_url": "", "active": True}, headers=h)
    assert r.status_code == 200, r.text
    db = SessionLocal()
    method = db.get(models.PaymentMethod, method_id)
    assert crypto.decrypt(method.api_key_enc) == api_key
    assert crypto.decrypt(method.webhook_secret_enc) == secret
    assert method.gateway_base_url == "https://kalam-pay.example.com"
    assert services.primary_gateway(db) == "famgateway"
    db.close()
    r = client.put("/api/store-settings", json={"primary_gateway": "kalam_pay"}, headers=h)
    assert r.json()["primary_gateway"] == "kalam_pay"
    db = SessionLocal()
    settings = services.get_store_settings(db)
    settings.primary_gateway = "famgateway"  # simulated update damage
    db.commit()
    assert services.primary_gateway(db) == "kalam_pay"  # vault restores choice
    db.close()
    client.put("/api/store-settings", json={"primary_gateway": "famgateway"}, headers=h)


def test_kalam_pay_deposit_polling_success_credits_once():
    _configure_kalam_pay()
    h = auth_headers()
    client.put("/api/store-settings", json={"primary_gateway": "kalam_pay"}, headers=h)
    captured = {}
    original_create, original_get = kalam_pay.create_order, kalam_pay.get_order
    originals = _silence_notifications()
    kalam_pay.create_order = _mock_kalam_create("ord_KALAMDEP1", "100.37", captured)
    kalam_pay.get_order = lambda base, key, oid: {
        "order_id": oid, "status": "SUCCESS", "amount": 100,
        "payable_amount": 100.37, "utr": "555555555555"}
    db = SessionLocal()
    try:
        deposit = services.create_deposit(db, 9101, "kalam-buyer", 10000,
                                          method="kalam_pay", notify=False)
        deposit = services.start_gateway_deposit(db, deposit, customer_name="Kalam Buyer")
        assert captured["base_url"] == "https://kalam-pay.example.com"
        assert captured["webhook_url"] == "https://shop.example.com/api/webhooks/kalam-pay"
        assert deposit.provider_payable_amount == 100.37
        assert deposit.provider_qr_url.endswith("/qr.png")
        outcome = services.check_gateway_deposit(db, deposit)
        assert outcome["credited"] is True
        assert services.wallet_balance(db, 9101) == 10000
        outcome = services.check_gateway_deposit(db, deposit)
        assert outcome["duplicate"] is True and outcome["credited"] is False
        assert services.wallet_balance(db, 9101) == 10000
    finally:
        kalam_pay.create_order, kalam_pay.get_order = original_create, original_get
        _restore_notifications(originals)
        db.close()
        client.put("/api/store-settings", json={"primary_gateway": "famgateway"}, headers=h)


def test_kalam_pay_order_webhook_signed_duplicate_delivers_once():
    _, _, secret = _configure_kalam_pay()
    pid = _make_product_with_keys(1)
    original_create = kalam_pay.create_order
    originals = _silence_notifications()
    kalam_pay.create_order = _mock_kalam_create("ord_KALAMORD1", "499.37")
    db = SessionLocal()
    try:
        order = services.create_order(db, 9102, "kalam-order-buyer", pid)
        order = services.start_kalam_pay_payment(db, order, customer_name="Buyer")
        order_id = order.id
        assert order.payment_provider == "Kalam Pay Gateway"
        assert order.provider_payable_amount == 499.37
    finally:
        kalam_pay.create_order = original_create
        db.close()
    payload = {"event": "payment.success", "status": "SUCCESS",
               "order_id": "ord_KALAMORD1", "amount": 499,
               "payable_amount": 499.37, "utr": "666666666666",
               "reference": f"order:{order_id}"}
    raw = json.dumps(payload).encode()
    try:
        r = client.post("/api/webhooks/kalam-pay", content=raw, headers={
            "X-KalamPay-Signature": "sha256=bad", "Content-Type": "application/json"})
        assert r.status_code == 401
        sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        r = client.post("/api/webhooks/kalam-pay", content=raw, headers={
            "X-KalamPay-Signature": sig, "Content-Type": "application/json"})
        assert r.status_code == 200, r.text
        assert r.json()["delivered"] is True
        assert r.json()["payment"]["provider"] == "Kalam Pay Gateway"
        r = client.post("/api/webhooks/kalam-pay", content=raw, headers={
            "X-KalamPay-Signature": sig, "Content-Type": "application/json"})
        assert r.json()["duplicate"] is True and r.json()["delivered"] is False
        db = SessionLocal()
        assert db.get(models.Order, order_id).status == "delivered"
        assert db.query(models.Payment).filter_by(
            provider="Kalam Pay Gateway", provider_order_id="ord_KALAMORD1",
            status="successful").count() == 1
        db.close()
    finally:
        _restore_notifications(originals)


def test_kalam_pay_vault_restore_and_tombstone(monkeypatch):
    method_id, api_key, secret = _configure_kalam_pay()
    db = SessionLocal()
    method = db.get(models.PaymentMethod, method_id)
    preservation.snapshot_kalam_pay(db, method, desired_state="active")
    db.commit()
    # Simulate update damage: every live Kalam Pay row blanked/deactivated.
    for row in db.query(models.PaymentMethod).filter_by(method_type="kalam_pay").all():
        row.api_key_enc = ""
        row.webhook_secret_enc = ""
        row.gateway_base_url = ""
        row.public_base_url = ""
        row.active = False
    db.commit()
    assert preservation.restore_kalam_pay(db) is True
    db.commit(); db.refresh(method)
    assert method.active is True
    assert crypto.decrypt(method.api_key_enc) == api_key
    assert crypto.decrypt(method.webhook_secret_enc) == secret
    assert method.gateway_base_url == "https://kalam-pay.example.com"
    db.close()
    # Explicit delete tombstones: env recovery must not resurrect it.
    monkeypatch.setenv("KALAM_PAY_BASE_URL", "https://kalam-pay.example.com")
    monkeypatch.setenv("KALAM_PAY_API_KEY", "env-kalam-key")
    monkeypatch.setenv("KALAM_PAY_PUBLIC_BASE_URL", "https://shop.example.com")
    h = auth_headers()
    # Delete every active Kalam Pay form so the tombstone is written.
    rows = client.get("/api/payment-methods", headers=h).json()
    for row in rows:
        if row["method_type"] == "kalam_pay":
            assert client.delete(f"/api/payment-methods/{row['id']}", headers=h).status_code == 200
    db = SessionLocal()
    assert preservation.restore_kalam_pay(db) is False
    assert services.get_kalam_pay_method(db) is None
    db.close()
    # Restore a configured Kalam Pay form for any later manual checks.
    _configure_kalam_pay()



# ---- Built-in FamPay gateway (IMAP mocked; no real Gmail/payment) ----

def _configure_builtin(password="abcd efgh ijkl mnop"):
    h = auth_headers()
    r = client.post("/api/payment-methods", json={
        "name": "Built-in FamPay Gateway", "method_type": "builtin_fampay",
        "upi_id": "kalam@fam", "payee_name": "KALAM FF PANEL",
        "gmail_address": "kalam.fampay@gmail.com",
        "gmail_app_password": password,
        "imap_host": "imap.gmail.com", "imap_port": 993,
        "imap_folder": "INBOX", "sender_filter": "fampay",
        "subject_filter": "", "payment_expiry_minutes": 15,
        "min_amount_paise": 1000, "max_amount_paise": 10000000,
        "unique_paise_enabled": True, "auto_check_interval_seconds": 15,
        "active": True}, headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    assert "abcdefghijklmnop" not in json.dumps(data)
    assert data["configured"] is True and data["gmail_app_password_set"] is True
    assert data["upi_id"] == "kalam@fam"
    return data["id"], password.replace(" ", "")


def _builtin_email(amount_text, utr, message_id):
    from email.utils import format_datetime
    from backend import models as _m
    raw = (f"From: FamPay <alerts@fampay.in>\r\n"
           f"Subject: Money received in your FamPay account\r\n"
           f"Message-ID: <{message_id}>\r\n"
           f"Date: {format_datetime(_m.now())}\r\n"
           f"Content-Type: text/plain; charset=utf-8\r\n\r\n"
           f"₹{amount_text} credited to your FamPay account from Test Buyer. "
           f"UTR: {utr}\r\n").encode()
    return raw


def test_builtin_save_blank_secret_primary_and_qr_preview():
    h = auth_headers()
    client.put("/api/store-settings", json={"primary_gateway": "famgateway"}, headers=h)
    method_id, password = _configure_builtin()
    # Blank App Password edit preserves saved secret + settings.
    r = client.put(f"/api/payment-methods/{method_id}", json={
        "name": "Built-in FamPay Gateway", "method_type": "builtin_fampay",
        "upi_id": "kalam@fam", "payee_name": "KALAM FF PANEL",
        "gmail_address": "kalam.fampay@gmail.com", "gmail_app_password": "",
        "imap_host": "imap.gmail.com", "imap_port": 993, "active": True}, headers=h)
    assert r.status_code == 200, r.text
    db = SessionLocal()
    method = db.get(models.PaymentMethod, method_id)
    assert crypto.decrypt(method.gmail_app_password_enc) == password
    assert services.primary_gateway(db) == "famgateway"  # unchanged until explicit
    db.close()
    # QR preview: exact UPI intent + PNG, no payment created.
    r = client.post(f"/api/payment-methods/{method_id}/test-qr-preview",
                    json={"amount_paise": 1000}, headers=h)
    assert r.status_code == 200, r.text
    assert "pa=kalam%40fam" in r.json()["upi_intent"]
    assert "am=10.00" in r.json()["upi_intent"]
    assert len(r.json()["qr_png_base64"]) > 100
    # Explicit primary selection works and survives simulated update damage.
    r = client.put("/api/store-settings",
                   json={"primary_gateway": "builtin_fampay"}, headers=h)
    assert r.json()["primary_gateway"] == "builtin_fampay"
    db = SessionLocal()
    settings = services.get_store_settings(db)
    settings.primary_gateway = "famgateway"
    db.commit()
    assert services.primary_gateway(db) == "builtin_fampay"
    db.close()
    client.put("/api/store-settings", json={"primary_gateway": "famgateway"}, headers=h)


def test_builtin_imap_test_connection_mocked():
    import imaplib
    method_id, _ = _configure_builtin()
    h = auth_headers()
    original = imaplib.IMAP4_SSL

    class FakeIMAP:
        def __init__(self, host, port, ssl_context=None, timeout=20):
            assert host == "imap.gmail.com" and port == 993
        def login(self, user, password):
            assert user == "kalam.fampay@gmail.com"
            assert password == "abcdefghijklmnop"
            return "OK", [b"logged in"]
        def select(self, folder, readonly=False):
            assert folder == '"INBOX"' and readonly is True
            return "OK", [b"1"]
        def uid(self, command, *args):
            if command == "search":
                return "OK", [b""]
            return "OK", []
        def logout(self):
            return "BYE", [b"bye"]

    import socket as _socket
    _orig_dns = _socket.getaddrinfo
    _socket.getaddrinfo = lambda *a, **kw: [(2, 1, 6, "", ("127.0.0.1", 993))]
    imaplib.IMAP4_SSL = FakeIMAP
    try:
        r = client.post(f"/api/payment-methods/{method_id}/test-connection",
                        json={}, headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is True
        assert r.json()["method"]["imap_connected"] is True
    finally:
        imaplib.IMAP4_SSL = original
        _socket.getaddrinfo = _orig_dns

    class BadIMAP(FakeIMAP):
        def login(self, user, password):
            raise imaplib.IMAP4.error("bad credentials secret-detail")

    # Bypass the 10-second endpoint rate limit for the failure case by
    # calling the service directly (still mocked, no real Gmail).
    imaplib.IMAP4_SSL = BadIMAP
    _socket.getaddrinfo = lambda *a, **kw: [(2, 1, 6, "", ("127.0.0.1", 993))]
    db = SessionLocal()
    try:
        method = db.get(models.PaymentMethod, method_id)
        ok, message = services.test_builtin_imap(db, method)
        assert ok is False and "App Password" in message
        assert "secret-detail" not in message
        assert method.imap_status == "error"
    finally:
        imaplib.IMAP4_SSL = original
        _socket.getaddrinfo = _orig_dns
        db.close()


def test_builtin_deposit_email_success_credits_once_and_rejects_wrong():
    _configure_builtin()
    h = auth_headers()
    client.put("/api/store-settings",
               json={"primary_gateway": "builtin_fampay"}, headers=h)
    originals = _silence_notifications()
    db = SessionLocal()
    try:
        deposit = services.create_deposit(
            db, 9201, "builtin-buyer", 10000,
            method="builtin_fampay", notify=False)
        deposit = services.start_gateway_deposit(db, deposit)
        payable = deposit.provider_payable_amount
        assert 100.01 <= payable <= 100.99
        assert deposit.provider_upi_intent.startswith("upi://pay?pa=kalam%40fam")
        assert f"am={payable:.2f}" in deposit.provider_upi_intent
        method = services.get_builtin_method(db)
        # Wrong amount never credits.
        wrong = services.parse_builtin_payment_email(
            "Money received", "₹99.00 credited. UTR: 111111111111",
            sender="alerts@fampay.in", sender_filter="fampay")
        outcome = services.process_builtin_email(
            db, method, wrong, "builtin-wrong-1", models.now())
        assert outcome["result"] == "no_match" and outcome["credited"] is False
        assert services.wallet_balance(db, 9201) == 0
        # Exact unique amount credits base amount exactly once.
        parsed = services.parse_builtin_payment_email(
            "Money received",
            f"₹{payable:.2f} credited from Test Buyer. UTR: 222222222222",
            sender="alerts@fampay.in", sender_filter="fampay")
        outcome = services.process_builtin_email(
            db, method, parsed, "builtin-good-1", models.now())
        assert outcome["result"] == "matched" and outcome["credited"] is True
        assert services.wallet_balance(db, 9201) == 10000
        # Same email again: duplicate, no double credit.
        outcome = services.process_builtin_email(
            db, method, parsed, "builtin-good-1", models.now())
        assert outcome["result"] == "duplicate_email"
        assert services.wallet_balance(db, 9201) == 10000
        # Same UTR in a different email: duplicate UTR, no double credit.
        outcome = services.process_builtin_email(
            db, method, parsed, "builtin-good-2", models.now())
        assert outcome["result"] == "duplicate_utr"
        assert services.wallet_balance(db, 9201) == 10000
    finally:
        _restore_notifications(originals)
        db.close()
        client.put("/api/store-settings",
                   json={"primary_gateway": "famgateway"}, headers=h)


def test_builtin_order_email_delivers_once_and_expired_no_credit():
    _configure_builtin()
    pid = _make_product_with_keys(1)
    originals = _silence_notifications()
    db = SessionLocal()
    try:
        order = services.create_order(db, 9202, "builtin-order-buyer", pid)
        order = services.start_builtin_payment(db, order)
        payable = order.provider_payable_amount
        assert order.payment_provider == services.BUILTIN_PROVIDER
        method = services.get_builtin_method(db)
        parsed = services.parse_builtin_payment_email(
            "Money received",
            f"₹{payable:.2f} received. UTR: 333333333333",
            sender="alerts@fampay.in", sender_filter="fampay")
        outcome = services.process_builtin_email(
            db, method, parsed, "builtin-order-1", models.now())
        assert outcome["result"] == "matched" and outcome["delivered"] is True
        db.refresh(order)
        assert order.status == "delivered"
        outcome = services.process_builtin_email(
            db, method, parsed, "builtin-order-1", models.now())
        assert outcome["result"] == "duplicate_email"
        # Expired deposit: exact email after expiry must not credit.
        deposit = services.create_deposit(
            db, 9203, "builtin-expired", 5000,
            method="builtin_fampay", notify=False)
        deposit = services.start_builtin_deposit(db, deposit)
        expired_payable = deposit.provider_payable_amount
        deposit.status = "expired"
        deposit.provider_status = "expired"
        db.commit()
        parsed = services.parse_builtin_payment_email(
            "Money received",
            f"₹{expired_payable:.2f} credited. UTR: 444444444444",
            sender="alerts@fampay.in", sender_filter="fampay")
        outcome = services.process_builtin_email(
            db, method, parsed, "builtin-expired-1", models.now())
        assert outcome["credited"] is False
        assert services.wallet_balance(db, 9203) == 0
    finally:
        _restore_notifications(originals)
        db.close()


def test_builtin_imap_poll_mocked_matches_email():
    import imaplib
    _configure_builtin()
    originals = _silence_notifications()
    original = imaplib.IMAP4_SSL
    db = SessionLocal()
    try:
        deposit = services.create_deposit(
            db, 9204, "builtin-poll", 20000,
            method="builtin_fampay", notify=False)
        deposit = services.start_builtin_deposit(db, deposit)
        payable = deposit.provider_payable_amount
        raw = _builtin_email(f"{payable:.2f}", "555555555555", "poll-1@example")

        class FakeIMAP:
            def __init__(self, host, port, ssl_context=None, timeout=20):
                pass
            def login(self, user, password):
                return "OK", [b"ok"]
            def select(self, folder, readonly=False):
                return "OK", [b"1"]
            def uid(self, command, *args):
                if command == "search":
                    return "OK", [b"101"]
                return "OK", [(b"101 (BODY[] {123})", raw)]
            def logout(self):
                return "BYE", [b"bye"]

        import socket as _socket
        _orig_dns = _socket.getaddrinfo
        _socket.getaddrinfo = lambda *a, **kw: [(2, 1, 6, "", ("127.0.0.1", 993))]
        imaplib.IMAP4_SSL = FakeIMAP
        method = services.get_builtin_method(db)
        method.imap_last_checked_at = None
        db.commit()
        outcome = services.poll_builtin_imap(db, method, force=True)
        assert outcome["matched"] == 1 and outcome["credited"] == 1
        assert services.wallet_balance(db, 9204) == 20000
        # Polling the same mailbox again dedupes by Message-ID.
        outcome = services.poll_builtin_imap(db, method, force=True)
        assert outcome["matched"] == 0
        assert services.wallet_balance(db, 9204) == 20000
    finally:
        imaplib.IMAP4_SSL = original
        try:
            _socket.getaddrinfo = _orig_dns
        except Exception:
            pass
        _restore_notifications(originals)
        db.close()

def test_builtin_imap_diagnosis_folder_sender_fallback_and_html_parse():
    import imaplib
    import socket
    from email.utils import format_datetime
    method_id, _ = _configure_builtin(password="abcd efgh ijkl mnop")
    db = SessionLocal()
    method = db.get(models.PaymentMethod, method_id)
    method.imap_folder = "Wrong Folder"
    method.sender_filter = "fampay"
    method.subject_filter = "old subject that does not match"
    db.commit()
    raw = (f"From: Fam Pay <no-reply@famx.in>\r\n"
           f"Subject: UPI credit alert\r\n"
           f"Message-ID: <html-credit-1@example>\r\n"
           f"Date: {format_datetime(models.now())}\r\n"
           f"Content-Type: text/html; charset=utf-8\r\n\r\n"
           f"<html><body><p>Rs. 1,234.56 credited to your account "
           f"from Test Buyer.</p><p>Wallet balance ₹9,999.00</p>"
           f"<p>UTR: 666666666666</p></body></html>").encode()
    original_imap, original_dns = imaplib.IMAP4_SSL, socket.getaddrinfo
    searches, selects = [], []

    class FakeIMAP:
        def __init__(self, host, port, ssl_context=None, timeout=20):
            assert host == "imap.gmail.com" and port == 993
            assert ssl_context is not None
        def login(self, user, password):
            assert user == "kalam.fampay@gmail.com"
            assert password == "abcdefghijklmnop"  # grouped spaces stripped
            return "OK", [b"ok"]
        def select(self, folder, readonly=False):
            selects.append(folder)
            assert readonly is True
            if "Wrong Folder" in folder:
                return "NO", [b"no such folder"]
            return "OK", [b"1"]
        def uid(self, command, *args):
            if command == "search":
                searches.append(args[-1])
                if "FROM" in args[-1] or "SUBJECT" in args[-1]:
                    return "OK", [b""]
                return "OK", [b"201"]
            assert args[-1] == "(BODY.PEEK[])"
            return "OK", [(b"201 (BODY[] {123})", raw)]
        def logout(self):
            return "BYE", [b"bye"]

    imaplib.IMAP4_SSL = FakeIMAP
    socket.getaddrinfo = lambda *a, **kw: [(2, 1, 6, "", ("127.0.0.1", 993))]
    try:
        diagnosis = services.diagnose_builtin_imap(db, method)
        assert diagnosis["ok"] is True, diagnosis
        assert diagnosis["folder"] == "INBOX"
        assert diagnosis["fampay_emails_found"] == 1
        assert diagnosis["credit_emails_found"] == 1
        assert any(step["name"] == "Gmail login" and step["ok"]
                   for step in diagnosis["steps"])
        assert "abcdefghijklmnop" not in json.dumps(diagnosis)
        assert "Wallet balance" not in json.dumps(diagnosis)
        assert selects[0] == '"Wrong Folder"' and '"INBOX"' in selects
        assert any("FROM" in item for item in searches)
        assert any("FROM" not in item and "SINCE" in item for item in searches)
        db.refresh(method)
        assert method.imap_folder == "INBOX"  # working fallback repaired
        parsed = services.parse_builtin_payment_email(
            "UPI credit alert",
            "<p>INR 10.37 received</p><p>Balance ₹500.00</p>",
            sender="FamPay <alerts@fampay.in>", sender_filter="fampay")
        assert parsed["amount_paise"] == 1037
    finally:
        imaplib.IMAP4_SSL = original_imap
        socket.getaddrinfo = original_dns
        db.close()


def test_payment_link_builtin_create_public_success_once_cancel_expire():
    import datetime as dt
    _configure_builtin()
    h = auth_headers()
    originals = _silence_notifications()
    try:
        r = client.post("/api/payment-links", json={
            "amount": 10, "purpose": "FF Panel Test",
            "customer_name": "Test Customer", "expiry_minutes": 15,
            "gateway_type": "builtin_fampay",
            "public_base_url": "https://shop.example.com"}, headers=h)
        assert r.status_code == 200, r.text
        link = r.json()
        assert link["url"].startswith("https://shop.example.com/pay/")
        assert len(link["token"]) >= 32
        assert 10.01 <= link["payable_amount"] <= 10.99
        assert link["qr_url"].startswith("data:image/png;base64,")
        assert link["pay_url"].startswith("upi://pay?")
        assert "abcdefghijklmnop" not in json.dumps(link)
        public = client.get(f"/api/pay/{link['token']}")
        assert public.status_code == 200, public.text
        pdata = public.json()
        assert pdata["status"] == "pending" and pdata["status_label"] == "PENDING"
        assert pdata["payable_amount"] == link["payable_amount"]
        for forbidden in ("id", "token", "utr", "gmail", "api_key", "password"):
            assert forbidden not in pdata
        page = client.get(f"/pay/{link['token']}")
        assert page.status_code == 200
        assert "Get" in page.text and ".Wind" in page.text
        assert "Confirm Payment" in page.text
        assert "kalam.fampay@gmail.com" not in page.text
        assert "abcdefghijklmnop" not in page.text
        db = SessionLocal()
        try:
            method = services.get_builtin_method(db)
            parsed = services.parse_builtin_payment_email(
                "Money received",
                f"₹{link['payable_amount']:.2f} credited from Test Customer. "
                "UTR: 777777777777",
                sender="alerts@fampay.in", sender_filter="fampay")
            outcome = services.process_builtin_email(
                db, method, parsed, "payment-link-good-1", models.now())
            assert outcome["result"] == "matched"
            assert outcome["payment_link"].status == "success"
            outcome = services.process_builtin_email(
                db, method, parsed, "payment-link-good-1", models.now())
            assert outcome["result"] == "duplicate_email"
            assert db.query(models.Payment).filter_by(
                payment_link_id=link["id"], status="successful").count() == 1
        finally:
            db.close()
        public = client.get(f"/api/pay/{link['token']}")
        assert public.json()["status"] == "success"
        assert public.json()["qr_url"] == "" and public.json()["pay_url"] == ""
        # Cancel pending link.
        r = client.post("/api/payment-links", json={
            "amount": 20, "purpose": "Cancel Test", "expiry_minutes": 15,
            "gateway_type": "builtin_fampay",
            "public_base_url": "https://shop.example.com"}, headers=h)
        cancel_link = r.json()
        r = client.post(f"/api/payment-links/{cancel_link['id']}/cancel",
                        json={}, headers=h)
        assert r.status_code == 200 and r.json()["status"] == "cancelled"
        assert client.get(f"/api/pay/{cancel_link['token']}").json()["status"] == "cancelled"
        # Expired display/status.
        r = client.post("/api/payment-links", json={
            "amount": 30, "purpose": "Expire Test", "expiry_minutes": 15,
            "gateway_type": "builtin_fampay",
            "public_base_url": "https://shop.example.com"}, headers=h)
        expire_link = r.json()
        db = SessionLocal()
        row = db.get(models.PaymentLink, expire_link["id"])
        row.expires_at = models.now() - dt.timedelta(minutes=1)
        db.commit(); db.close()
        assert client.get(f"/api/pay/{expire_link['token']}").json()["status"] == "expired"
        rows = client.get("/api/payment-links", headers=h).json()
        assert any(row["id"] == link["id"] and row["status"] == "success"
                   for row in rows)
    finally:
        _restore_notifications(originals)


def test_payment_link_famgateway_mocked_success_once():
    _configure_famgateway()
    h = auth_headers()
    original_create = famgateway.create_order
    originals = _silence_notifications()
    famgateway.create_order = _mock_famgateway_create(
        "fg_LINK1", payable="50.01")
    try:
        r = client.post("/api/payment-links", json={
            "amount": 50, "purpose": "FamGateway Link", "expiry_minutes": 15,
            "gateway_type": "famgateway",
            "public_base_url": "https://shop.example.com"}, headers=h)
        assert r.status_code == 200, r.text
        link = r.json()
        assert link["payable_amount"] == 50.01
        assert link["url"].startswith("https://shop.example.com/pay/")
        db = SessionLocal()
        try:
            import datetime as dt
            row = db.get(models.PaymentLink, link["id"])
            row.expires_at = models.now() + dt.timedelta(minutes=15)
            db.commit()
            method = services.get_famgateway_method(db)
            payload = {"event": "payment.success", "status": "success",
                       "order_id": "fg_LINK1", "amount": "50.01",
                       "utr": "888888888888", "sender_name": "Buyer"}
            outcome = services.process_famgateway_payment(db, method, payload)
            assert outcome["payment_link"].status == "success"
            outcome = services.process_famgateway_payment(db, method, payload)
            assert outcome["duplicate"] is True
            assert db.query(models.Payment).filter_by(
                payment_link_id=link["id"], status="successful").count() == 1
        finally:
            db.close()
    finally:
        famgateway.create_order = original_create
        _restore_notifications(originals)



def test_builtin_vault_restore_and_tombstone(monkeypatch):
    method_id, password = _configure_builtin()
    db = SessionLocal()
    method = db.get(models.PaymentMethod, method_id)
    preservation.snapshot_builtin_fampay(db, method, desired_state="active")
    db.commit()
    for row in db.query(models.PaymentMethod).filter_by(
            method_type="builtin_fampay").all():
        row.upi_id = ""
        row.gmail_address = ""
        row.gmail_app_password_enc = ""
        row.active = False
    db.commit()
    assert preservation.restore_builtin_fampay(db) is True
    db.commit(); db.refresh(method)
    assert method.active is True and method.upi_id == "kalam@fam"
    assert method.gmail_address == "kalam.fampay@gmail.com"
    assert crypto.decrypt(method.gmail_app_password_enc) == password
    db.close()
    # Explicit disconnect tombstones: env recovery must not resurrect IMAP.
    monkeypatch.setenv("BUILTIN_FAMPAY_UPI_ID", "kalam@fam")
    monkeypatch.setenv("BUILTIN_FAMPAY_GMAIL", "kalam.fampay@gmail.com")
    monkeypatch.setenv("BUILTIN_FAMPAY_APP_PASSWORD", "env-app-password")
    h = auth_headers()
    r = client.post(f"/api/payment-methods/{method_id}/disconnect-imap",
                    json={}, headers=h)
    assert r.status_code == 200, r.text
    db = SessionLocal()
    assert preservation.restore_builtin_fampay(db) is False
    assert services.get_builtin_method(db) is None
    db.close()
    # Restore a configured built-in form for later checks.
    _configure_builtin()


if __name__ == "__main__":
    # allow running without pytest
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"PASS {name}")
    print("All backend tests passed.")


def test_spa_clean_url_routes_and_fallback():
    from backend.main import SPA_ROUTES
    expected = {"/", "/login", "/dashboard", "/products", "/key-history",
                "/product-links", "/key-delivery-api", "/payment-gateways",
                "/store-settings", "/members", "/resellers", "/top-ups",
                "/broadcast", "/profile"}
    assert expected.issubset(set(SPA_ROUTES))
    for route in sorted(expected):
        r = client.get(route)
        assert r.status_code == 200, (route, r.status_code)
        assert "text/html" in r.headers.get("content-type", "")
    # Unknown page route still serves the SPA shell (frontend 404 view),
    # while unknown API/payment routes stay real JSON 404s.
    assert client.get("/no-such-page").status_code == 200
    assert client.get("/api/no-such-endpoint").status_code == 404
    assert client.get("/pay/not-a-real-token").status_code == 404
    assert client.get("/api/pay/not-a-real-token").status_code == 404


def test_pay_confirm_never_marks_paid_without_verification(monkeypatch):
    _configure_builtin()
    h = auth_headers()
    originals = _silence_notifications()
    # IMAP finds nothing: clicking Confirm must NOT mark the link paid.
    monkeypatch.setattr(services, "poll_builtin_imap",
                        lambda db, force=False: {"matched": 0})
    try:
        r = client.post("/api/payment-links", json={
            "amount": 15, "purpose": "Confirm Test", "expiry_minutes": 15,
            "gateway_type": "builtin_fampay",
            "public_base_url": "https://shop.example.com"}, headers=h)
        assert r.status_code == 200, r.text
        link = r.json()
        page = client.get(f"/pay/{link['token']}")
        assert page.status_code == 200
        assert "Get" in page.text and ".Wind" in page.text
        assert "Confirm Payment" in page.text
        assert "Pay with UPI" in page.text
        confirm = client.post(f"/api/pay/{link['token']}/confirm")
        assert confirm.status_code == 200, confirm.text
        data = confirm.json()
        assert data["status"] == "pending" and data["verified"] is False
        assert data["status_label"] == "PENDING"
        assert data["reference"].startswith("GW-")
        # Verified gateway email -> PAID display, internal success kept.
        db = SessionLocal()
        try:
            method = services.get_builtin_method(db)
            parsed = services.parse_builtin_payment_email(
                "Money received",
                f"₹{link['payable_amount']:.2f} credited from Buyer. "
                "UTR: 999999999999",
                sender="alerts@fampay.in", sender_filter="fampay")
            outcome = services.process_builtin_email(
                db, method, parsed, "confirm-verified-1", models.now())
            assert outcome["result"] == "matched"
        finally:
            db.close()
        confirm = client.post(f"/api/pay/{link['token']}/confirm")
        data = confirm.json()
        assert data["status"] == "success" and data["verified"] is True
        assert data["status_label"] == "PAID"
        assert data["display_status"] == "paid"
        assert data["paid_at"]
        assert data["qr_url"] == "" and data["pay_url"] == ""
    finally:
        _restore_notifications(originals)


# ---- permanent data preservation / update-only guardrails ----
# See DATA_PRESERVATION.md. Updates must never delete existing data,
# products, API keys, names, settings, users, orders or payments, and
# never reset the database. These tests fail if a future change adds
# destructive runtime code or makes startup/migrations destructive.
def test_no_destructive_sql_or_bulk_delete_in_backend_runtime():
    import pathlib
    import re

    backend_dir = pathlib.Path(__file__).resolve().parent.parent / "backend"
    forbidden = [
        r"\bDROP\s+TABLE\b", r"\bDROP\s+COLUMN\b", r"\bTRUNCATE\b",
        r"\bdrop_all\s*\(", r"\bdelete_all\s*\(", r"\bDELETE\s+FROM\b",
        r"ondelete\s*=\s*[\"']CASCADE", r"cascade\s*=\s*[\"'][^\"']*delete",
    ]
    offenders = []
    for path in sorted(backend_dir.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        for pattern in forbidden:
            if re.search(pattern, source, re.IGNORECASE):
                offenders.append(f"{path.name}: {pattern}")
    assert offenders == [], f"Destructive runtime code found: {offenders}"


def test_startup_migrations_preserve_existing_data_repeatedly():
    # Seed representative live data: product+plan+key, user with wallet,
    # paid order, payment record, gateway API key, store settings
    # (incl. legacy Binance/Paytm values) and bot connection.
    db = SessionLocal()
    product = models.Product(name="PRESERVE Product", price=499.0, active=True,
                             description="keep me", platform="android")
    db.add(product)
    db.flush()
    plan = models.ProductPlan(product_id=product.id, duration_label="30 Days",
                              user_price_paise=49900, active=True)
    key = models.LicenseKey(product_id=product.id,
                            key_value="PRESERVE-KEY-0001", status="sold")
    user = models.BotUser(telegram_id=987654321, username="preserve_user",
                          first_name="Preserve", wallet_balance_paise=12345)
    db.add_all([plan, key, user])
    db.flush()
    order = models.Order(telegram_user_id=987654321, username="preserve_user",
                         product_id=product.id, plan_id=plan.id,
                         plan_label="30 Days", license_key_id=key.id,
                         amount=499.0, amount_paise=49900, status="delivered",
                         payment_provider="famgateway",
                         provider_order_id="preserve-order-1")
    db.add(order)
    db.flush()
    payment = models.Payment(order_id=order.id, amount=499.0,
                             transaction_id="preserve-txn-1",
                             amount_paise=49900, status="success",
                             provider_order_id="preserve-order-1",
                             utr="PRESERVEUTR1")
    method = models.PaymentMethod(
        name="PRESERVE Gateway", method_type="famgateway",
        gateway_name="FamGateway",
        api_key_enc=crypto.encrypt("preserve-gateway-api-key"),
        webhook_secret_enc=crypto.encrypt("preserve-gateway-secret"),
        public_base_url="https://preserve.example.com", active=True)
    db.add_all([payment, method])
    settings = services.get_store_settings(db)
    settings.shop_name = "PRESERVE SHOP NAME"
    settings.primary_gateway = "famgateway"
    settings.binance_pay_id = "preserve-binance-id"
    settings.paytm_upi_id = "preserve@paytm"
    conn = services.get_connection(db)
    conn.bot_token_enc = crypto.encrypt("123456:PRESERVE-DATA-TOKEN")
    conn.admin_chat_ids = "111,222"
    conn.bot_username = "preserve_bot"
    conn.connected = True
    conn.status = "connecting"
    preservation.snapshot_bot(db, conn, desired_state="connected")
    db.commit()
    ids = {"product": product.id, "plan": plan.id, "key": key.id,
           "user": user.id, "order": order.id, "payment": payment.id,
           "method": method.id}
    counts = {m.__tablename__: db.query(m).count() for m in (
        models.Product, models.ProductPlan, models.LicenseKey,
        models.BotUser, models.Order, models.Payment,
        models.PaymentMethod)}
    db.close()

    # Repeated update/startup cycles must be pure no-ops for saved data.
    for _ in range(3):
        init_db()

    db = SessionLocal()
    try:
        for model in (models.Product, models.ProductPlan, models.LicenseKey,
                      models.BotUser, models.Order, models.Payment,
                      models.PaymentMethod):
            assert db.query(model).count() == counts[model.__tablename__]
        product = db.get(models.Product, ids["product"])
        assert product.name == "PRESERVE Product" and product.price == 499.0
        assert product.active is True and product.description == "keep me"
        plan = db.get(models.ProductPlan, ids["plan"])
        assert plan.user_price_paise == 49900 and plan.active is True
        key = db.get(models.LicenseKey, ids["key"])
        assert key.key_value == "PRESERVE-KEY-0001" and key.status == "sold"
        user = db.get(models.BotUser, ids["user"])
        assert user.wallet_balance_paise == 12345
        assert user.username == "preserve_user"
        order = db.get(models.Order, ids["order"])
        assert order.status == "delivered" and order.amount_paise == 49900
        assert order.provider_order_id == "preserve-order-1"
        payment = db.get(models.Payment, ids["payment"])
        assert payment.status == "success" and payment.utr == "PRESERVEUTR1"
        method = db.get(models.PaymentMethod, ids["method"])
        assert method.active is True and method.name == "PRESERVE Gateway"
        assert crypto.decrypt(method.api_key_enc) == "preserve-gateway-api-key"
        assert crypto.decrypt(method.webhook_secret_enc) == \
            "preserve-gateway-secret"
        assert method.public_base_url == "https://preserve.example.com"
        settings = services.get_store_settings(db)
        assert settings.shop_name == "PRESERVE SHOP NAME"
        assert settings.primary_gateway == "famgateway"
        # Legacy values are never cleared by startup migrations.
        assert settings.binance_pay_id == "preserve-binance-id"
        assert settings.paytm_upi_id == "preserve@paytm"
        conn = db.get(models.BotConnection, 1)
        assert conn.connected is True and conn.bot_username == "preserve_bot"
        assert crypto.decrypt(conn.bot_token_enc) == \
            "123456:PRESERVE-DATA-TOKEN"
    finally:
        db.close()


def test_blank_gateway_edit_preserves_saved_api_key_and_name():
    db = SessionLocal()
    method = models.PaymentMethod(
        name="PRESERVE Blank Edit", method_type="famgateway",
        gateway_name="FamGateway",
        api_key_enc=crypto.encrypt("preserve-blank-edit-key"),
        webhook_secret_enc=crypto.encrypt("preserve-blank-edit-secret"),
        public_base_url="https://blank-edit.example.com", active=True)
    db.add(method)
    db.commit()
    method_id = method.id
    db.close()
    # Admin saves the form with blank secret/URL fields (masked values).
    r = client.put(f"/api/payment-methods/{method_id}", json={
        "name": "PRESERVE Blank Edit", "method_type": "famgateway",
        "api_key": "", "webhook_secret": "", "public_base_url": "",
        "active": True}, headers=auth_headers())
    assert r.status_code == 200, r.text
    db = SessionLocal()
    try:
        method = db.get(models.PaymentMethod, method_id)
        assert crypto.decrypt(method.api_key_enc) == "preserve-blank-edit-key"
        assert crypto.decrypt(method.webhook_secret_enc) == \
            "preserve-blank-edit-secret"
        assert method.public_base_url == "https://blank-edit.example.com"
        assert method.name == "PRESERVE Blank Edit" and method.active is True
    finally:
        db.close()


def test_health_diagnostics_admin_only_and_no_secrets():
    assert client.get("/api/admin/health-diagnostics").status_code == 401
    r = client.get("/api/admin/health-diagnostics", headers=auth_headers())
    assert r.status_code == 200, r.text
    data = r.json()
    for key in ("app", "database", "security_config", "bot", "payments",
                "imap", "firebase", "warnings"):
        assert key in data
    assert data["database"]["type"] in ("sqlite", "postgres", "other")
    assert "heartbeat_age_seconds" in data["bot"]
    assert "primary_gateway" in data["payments"]
    assert set(data["payments"]["gateways"]) == {
        "famgateway", "kalam_pay", "builtin_fampay"}
    blob = json.dumps(data)
    for secret in ("preserve-gateway-api-key", "preserve-gateway-secret",
                   "PRESERVE-DATA-TOKEN", "test-secret-key",
                   "test-admin-pass"):
        assert secret not in blob


def test_atomic_runner_claim_single_poller():
    db = SessionLocal()
    try:
        conn = services.get_connection(db)
        conn.runner_id = "worker-a"
        conn.last_heartbeat = models.now()
        db.commit()
        # Fresh claim by another runner must lose (no double polling / 409).
        assert bot_worker._claim_runner(db, "worker-b") is False
        # The owning runner may renew its own claim.
        assert bot_worker._claim_runner(db, "worker-a") is True
        # Once stale, exactly the next claimant wins.
        conn = services.get_connection(db)
        conn.last_heartbeat = models.now() - __import__("datetime").timedelta(seconds=300)
        db.commit()
        assert bot_worker._claim_runner(db, "worker-b") is True
        assert bot_worker._claim_runner(db, "worker-a") is False
    finally:
        db.close()


def test_telegram_error_never_echoes_bot_token(monkeypatch):
    token = "123456:SECRET-TOKEN-VALUE-1234567890"

    def boom(req, timeout=None):
        raise RuntimeError(f"failed https://api.telegram.org/bot{token}/getMe")

    monkeypatch.setattr(telegram_api.urllib.request, "urlopen", boom)
    try:
        telegram_api.get_me(token)
        raise AssertionError("expected TelegramError")
    except telegram_api.TelegramError as exc:
        assert token not in str(exc)
        assert "[redacted]" in str(exc)


def test_payment_maintenance_runs_while_bot_disconnected(monkeypatch):
    calls = []
    monkeypatch.setattr(
        services, "auto_confirm_gateway_payments",
        lambda db, limit=10: calls.append("confirm") or {})
    monkeypatch.setattr(
        services, "expire_gateway_orders",
        lambda db: calls.append("expire") or 0)
    bot_worker._LAST_FAMGATEWAY_AUTO_CHECK = 0.0
    db = SessionLocal()
    try:
        conn = services.get_connection(db)
        conn.connected = False
        # Explicit-disconnect tombstone, otherwise preservation correctly
        # reactivates a saved connection (that is the desired behaviour).
        preservation.tombstone_bot(db, conn)
        db.commit()
        _, sleep_seconds = bot_worker.poll_once(db, "", runner_id="worker-test")
        assert sleep_seconds == 10
        # Root-cause regression: payment verification must not stop just
        # because Telegram polling is disconnected.
        assert calls == ["confirm", "expire"]
    finally:
        db.close()


# ---- Firebase Firestore permanent database snapshot/restore ----
# Kalam chose Firebase as permanent data store after verified root cause:
# Render Free web service, no Postgres/disk/DATABASE_URL, ephemeral SQLite
# wiped on redeploy. Snapshot must be encrypted, chunked, checksummed,
# restore only into empty DB automatically, never overwrite meaningful
# local data, and never expose secrets. See FIREBASE_DATABASE.md.
class _FakeFirestoreDoc:
    def __init__(self, store, path):
        self._store = store
        self._path = path

    @property
    def exists(self):
        return self._path in self._store

    def get(self):
        return self

    def to_dict(self):
        return dict(self._store.get(self._path) or {})

    def set(self, data):
        self._store[self._path] = dict(data)

    def collection(self, name):
        return _FakeFirestoreCollection(self._store, self._path + (name,))


class _FakeFirestoreCollection:
    def __init__(self, store, path):
        self._store = store
        self._path = path

    def document(self, doc_id):
        return _FakeFirestoreDoc(self._store, self._path + (str(doc_id),))

    def stream(self):
        return [_FakeFirestoreDoc(self._store, path)
                for path in sorted(self._store)
                if len(path) == len(self._path) + 1
                and path[:len(self._path)] == self._path]


class _FakeFirestore:
    def __init__(self):
        self.store = {}

    def collection(self, name):
        return _FakeFirestoreCollection(self.store, (name,))


def _fresh_session(tmp_name):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.database import Base
    engine = create_engine(f"sqlite:///{_tmp}/{tmp_name}.db")
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def _seed_firebase_source(db):
    product = models.Product(id=4242, name="FIREBASE Product", price=299.0,
                             active=True, description="x" * 3000)
    plan = models.ProductPlan(id=4243, product_id=4242,
                              duration_label="7 Days", user_price_paise=29900)
    key = models.LicenseKey(id=4244, product_id=4242, plan_id=4243,
                            key_value="FIREBASE-KEY-1", status="sold")
    user = models.BotUser(id=4245, telegram_id=555000111,
                          username="firebase_user", wallet_balance_paise=777)
    order = models.Order(id=4246, telegram_user_id=555000111,
                         product_id=4242, plan_id=4243, license_key_id=4244,
                         amount=299.0, amount_paise=29900, status="delivered")
    payment = models.Payment(id=4247, order_id=4246, amount=299.0,
                             amount_paise=29900, status="success",
                             transaction_id="firebase-txn-1", utr="FBUTR1")
    method = models.PaymentMethod(
        id=4248, name="FIREBASE Gateway", method_type="famgateway",
        api_key_enc=crypto.encrypt("firebase-gateway-api-key"),
        webhook_secret_enc=crypto.encrypt("firebase-gateway-secret"),
        public_base_url="https://firebase.example.com", active=True)
    settings = models.StoreSettings(id=1, shop_name="FIREBASE SHOP",
                                    primary_gateway="famgateway")
    conn = models.BotConnection(
        id=1, bot_token_enc=crypto.encrypt("123456:FIREBASE-BOT-TOKEN"),
        admin_chat_ids="999", bot_username="firebase_bot", connected=True,
        status="connecting")
    vault = models.ConnectionVault(
        id=4249, kind="telegram_bot", desired_state="connected",
        primary_secret_enc=crypto.encrypt("123456:FIREBASE-BOT-TOKEN"),
        metadata_json="{}")
    db.add_all([product, plan, key, user, order, payment, method,
                settings, conn, vault])
    db.commit()


def test_firebase_backup_restore_roundtrip_ids_counts_secrets(monkeypatch):
    from backend import firebase_backup
    firebase_backup.reset_state_for_tests()
    monkeypatch.setattr(firebase_backup, "CHUNK_CHARS", 500)
    fake = _FakeFirestore()
    src = _fresh_session("fb_src")
    _seed_firebase_source(src)
    result = firebase_backup.backup_now(
        db=src, client=fake, reason="test", force=True)
    assert result["ok"], result
    assert result["row_counts"]["products"] == 1
    assert result["row_counts"]["orders"] == 1
    # Chunked under the limit; Firestore holds no plaintext secrets.
    chunk_docs = [data for path, data in fake.store.items()
                  if len(path) == 4 and path[2] == "chunks"]
    assert len(chunk_docs) > 1
    assert all(len(d["data"]) <= 500 for d in chunk_docs)
    blob = json.dumps({str(k): v for k, v in fake.store.items()},
                      default=str)
    for secret in ("firebase-gateway-api-key", "firebase-gateway-secret",
                   "FIREBASE-BOT-TOKEN", "FIREBASE-KEY-1"):
        assert secret not in blob
    src.close()

    # Restore into a fresh DB with blank singleton defaults (redeploy case).
    dst = _fresh_session("fb_dst")
    dst.add_all([models.StoreSettings(id=1, shop_name="KALAM FF PANEL"),
                 models.BotConnection(id=1)])
    dst.commit()
    assert firebase_backup.has_meaningful_data(dst) is False
    restored = firebase_backup.restore_latest(db=dst, client=fake)
    assert restored["ok"] and not restored.get("skipped"), restored
    product = dst.get(models.Product, 4242)
    assert product.name == "FIREBASE Product" and product.price == 299.0
    assert dst.get(models.BotUser, 4245).wallet_balance_paise == 777
    assert dst.get(models.Order, 4246).status == "delivered"
    assert dst.get(models.Payment, 4247).utr == "FBUTR1"
    method = dst.get(models.PaymentMethod, 4248)
    assert crypto.decrypt(method.api_key_enc) == "firebase-gateway-api-key"
    assert dst.get(models.StoreSettings, 1).shop_name == "FIREBASE SHOP"
    conn = dst.get(models.BotConnection, 1)
    assert conn.connected is True and conn.bot_username == "firebase_bot"
    assert crypto.decrypt(conn.bot_token_enc) == "123456:FIREBASE-BOT-TOKEN"
    assert dst.get(models.ConnectionVault, 4249).desired_state == "connected"
    dst.close()


def test_firebase_restore_never_overwrites_meaningful_local_data():
    from backend import firebase_backup
    firebase_backup.reset_state_for_tests()
    fake = _FakeFirestore()
    src = _fresh_session("fb_src2")
    _seed_firebase_source(src)
    assert firebase_backup.backup_now(
        db=src, client=fake, force=True)["ok"]
    src.close()
    local = _fresh_session("fb_local")
    local.add(models.Product(id=99, name="LOCAL Product", price=1.0))
    local.commit()
    assert firebase_backup.has_meaningful_data(local) is True
    result = firebase_backup.restore_latest(db=local, client=fake)
    assert result["ok"] and result.get("skipped"), result
    assert local.get(models.Product, 99).name == "LOCAL Product"
    assert local.get(models.Product, 4242) is None
    # Explicit admin restore: pre-restore generation first, latest pointer
    # unchanged, then local rows replaced by the snapshot.
    latest_before = fake.store[("system_backups", "latest")]["generation_id"]
    explicit = firebase_backup.restore_latest(
        db=local, client=fake, explicit=True)
    assert explicit["ok"], explicit
    assert explicit["pre_restore_generation"]
    assert explicit["pre_restore_generation"] != latest_before
    assert fake.store[("system_backups", "latest")]["generation_id"] == \
        latest_before
    generations = [p for p in fake.store
                   if len(p) == 2 and p[1] != "latest"]
    assert len(generations) >= 2  # original + pre-restore, none deleted
    assert local.get(models.Product, 4242).name == "FIREBASE Product"
    assert local.get(models.Product, 99) is None
    local.close()


def test_firebase_checksum_tamper_rejected_and_empty_never_overwrites():
    from backend import firebase_backup
    firebase_backup.reset_state_for_tests()
    fake = _FakeFirestore()
    src = _fresh_session("fb_src3")
    _seed_firebase_source(src)
    assert firebase_backup.backup_now(
        db=src, client=fake, force=True)["ok"]
    src.close()
    latest_before = fake.store[("system_backups", "latest")]["generation_id"]
    # Empty local DB must never overwrite the meaningful snapshot.
    empty = _fresh_session("fb_empty")
    refused = firebase_backup.backup_now(db=empty, client=fake)
    assert not refused["ok"] and refused.get("skipped"), refused
    assert fake.store[("system_backups", "latest")]["generation_id"] == \
        latest_before
    # Tamper with a chunk: restore must reject and leave local untouched.
    chunk_path = next(p for p in fake.store if len(p) == 4)
    original = fake.store[chunk_path]["data"]
    fake.store[chunk_path]["data"] = (
        ("A" if original[0] != "A" else "B") + original[1:])
    result = firebase_backup.restore_latest(db=empty, client=fake)
    assert not result["ok"], result
    assert empty.query(models.Product).count() == 0
    empty.close()


def test_firebase_backup_debounce_coalesces_and_status_no_secrets(monkeypatch):
    import time as _time
    from backend import config as backend_config
    from backend import firebase_backup
    firebase_backup.reset_state_for_tests()
    fake = _FakeFirestore()
    firebase_backup.set_client_for_tests(fake)
    monkeypatch.setattr(
        backend_config, "FIRESTORE_BACKUP_DEBOUNCE_SECONDS", 0.05)
    try:
        assert firebase_backup.schedule_backup("test-1") is True
        assert firebase_backup.schedule_backup("test-2") is True
        assert firebase_backup.schedule_backup("test-3") is True
        _time.sleep(0.6)
        generations = [p for p in fake.store
                       if len(p) == 2 and p[1] != "latest"]
        assert len(generations) == 1, generations
        status = firebase_backup.status(client=fake)
        assert status["configured"] is True
        assert status["generation_id"]
        assert status["total_rows"] > 0
        blob = json.dumps(status)
        for secret in ("test-secret-key", "test-admin-pass",
                       "preserve-gateway-api-key"):
            assert secret not in blob
        # Admin endpoints: auth required, backup works, restore needs confirm.
        assert client.post("/api/admin/firebase-backup", json={}).status_code == 401
        r = client.post("/api/admin/firebase-backup", json={},
                        headers=auth_headers())
        assert r.status_code == 200, r.text
        r = client.post("/api/admin/firebase-restore",
                        json={"confirm": False}, headers=auth_headers())
        assert r.status_code == 400
        health = client.get("/api/admin/health-diagnostics",
                            headers=auth_headers())
        assert health.status_code == 200
        assert "firebase_backup" in health.json()
        assert "test-secret-key" not in health.text
    finally:
        firebase_backup.set_client_for_tests(None)
        firebase_backup.reset_state_for_tests()


def test_firestore_rules_deny_client_backup_access():
    import pathlib
    rules = (pathlib.Path(__file__).resolve().parent.parent
             / "firestore.rules").read_text(encoding="utf-8")
    assert "match /system_backups/{document=**}" in rules
    assert "allow read, write: if false" in rules
    # Existing own-profile read rule is preserved.
    assert "match /users/{uid}" in rules
    assert "request.auth.uid == uid" in rules
