"""Permanent connection preservation for Telegram bot + FamGateway + Kalam Pay + built-in FamPay.

Defense in depth so a website update/redeploy never disconnects a saved
connection:

1. A DB vault (connection_vault) snapshots the desired state + encrypted
   secrets whenever Kalam explicitly connects/saves. Startup and pre-use
   restore repair missing/blank/inactive live rows from the vault.
2. Explicit Disconnect/Delete/Disable writes a tombstone; restore and env
   recovery never resurrect a tombstoned connection.
3. Optional Render env recovery values restore a connection only when the
   DB/vault are blank (e.g. a fresh database after a redeploy).
4. Secrets encrypted under an old SECRET_KEY (OLD_SECRET_KEYS) are decrypted
   and re-encrypted under the current key during restore.

Secret values are never logged or returned by status helpers.
"""
import ipaddress
import json
import os
from urllib.parse import urlparse

from . import config, crypto, models

BOT_KIND = "telegram_bot"
FAM_KIND = "famgateway"
KALAM_KIND = "kalam_pay"
BUILTIN_KIND = "builtin_fampay"
PRIMARY_KIND = "gateway_primary"
_BOT_TOMBSTONES = {"disconnected", "deleted", "inactive"}
_FAM_TOMBSTONES = {"disconnected", "deleted", "inactive"}
_KALAM_TOMBSTONES = {"disconnected", "deleted", "inactive"}
_BUILTIN_TOMBSTONES = {"disconnected", "deleted", "inactive"}
GATEWAY_TYPES = ("famgateway", "kalam_pay", "builtin_fampay")


# ---------------------------------------------------------------- env ----
def _env(*names, config_attr=None):
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    if config_attr:
        return str(getattr(config, config_attr, "") or "").strip()
    return ""


def env_bot_token():
    return _env("TELEGRAM_BOT_TOKEN", "BOT_TOKEN", config_attr="ENV_BOT_TOKEN")


def env_admin_chat_ids():
    return _env("ADMIN_CHAT_IDS", config_attr="ENV_ADMIN_CHAT_IDS")


def env_famgateway_api_key():
    return _env("FAMGATEWAY_API_KEY", config_attr="ENV_FAMGATEWAY_API_KEY")


def env_famgateway_public_base_url():
    return _env("FAMGATEWAY_PUBLIC_BASE_URL", "RENDER_EXTERNAL_URL",
                config_attr="ENV_FAMGATEWAY_PUBLIC_BASE_URL").rstrip("/")


def env_kalam_pay_base_url():
    return _env("KALAM_PAY_BASE_URL",
                config_attr="ENV_KALAM_PAY_BASE_URL").rstrip("/")


def env_kalam_pay_api_key():
    return _env("KALAM_PAY_API_KEY", config_attr="ENV_KALAM_PAY_API_KEY")


def env_kalam_pay_webhook_secret():
    return _env("KALAM_PAY_WEBHOOK_SECRET",
                config_attr="ENV_KALAM_PAY_WEBHOOK_SECRET")


def env_kalam_pay_public_base_url():
    return _env("KALAM_PAY_PUBLIC_BASE_URL", "RENDER_EXTERNAL_URL",
                config_attr="ENV_KALAM_PAY_PUBLIC_BASE_URL").rstrip("/")


def env_builtin(name, config_attr):
    return _env(name, config_attr=config_attr)


def env_primary_gateway():
    value = _env("PRIMARY_GATEWAY", config_attr="ENV_PRIMARY_GATEWAY").lower()
    return value if value in GATEWAY_TYPES else ""


def _valid_public_base_url(value):
    value = (value or "").strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname:
        return ""
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return ""
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith(".local"):
        return ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and not ip.is_global:
        return ""
    return value


# ------------------------------------------------------------- helpers ----
def _vault(db, kind):
    return db.query(models.ConnectionVault).filter_by(kind=kind).first()


def _get_or_create_vault(db, kind):
    row = _vault(db, kind)
    if row is None:
        row = models.ConnectionVault(kind=kind, desired_state="none",
                                     primary_secret_enc="",
                                     secondary_secret_enc="",
                                     metadata_json="{}")
        db.add(row)
        db.flush()
    return row


def _meta(row):
    try:
        data = json.loads(row.metadata_json or "{}") if row else {}
    except Exception:
        data = {}
    return data if isinstance(data, dict) else {}


def _plain(enc):
    """Decrypt (current or OLD_SECRET_KEYS); '' when blank/undecryptable."""
    if not enc:
        return ""
    try:
        return crypto.decrypt(enc)
    except Exception:
        return ""


def _reencrypt_if_old(obj, field):
    """If obj.field decrypts only via OLD_SECRET_KEYS, re-encrypt current."""
    enc = getattr(obj, field, "") or ""
    if not enc:
        return False
    try:
        plain, used_old = crypto.decrypt_with_info(enc)
    except Exception:
        return False
    if used_old and plain:
        setattr(obj, field, crypto.encrypt(plain))
        return True
    return False


def _set_enc_if_changed(row, field, plain):
    if plain and _plain(getattr(row, field, "")) != plain:
        setattr(row, field, crypto.encrypt(plain))
        return True
    return False


# ------------------------------------------------------------ snapshot ----
def snapshot_bot(db, conn, desired_state=None):
    """Snapshot the live bot connection. Caller commits."""
    if conn is None:
        return None
    token = _plain(conn.bot_token_enc)
    if desired_state is None:
        desired_state = "connected" if (conn.connected and token) else "disconnected"
    row = _get_or_create_vault(db, BOT_KIND)
    row.desired_state = desired_state
    if desired_state == "connected":
        _set_enc_if_changed(row, "primary_secret_enc", token)
        _set_enc_if_changed(row, "secondary_secret_enc", _plain(conn.api_key_enc))
    else:
        # Tombstone: clear vault secrets so nothing can resurrect the bot.
        row.primary_secret_enc = ""
        row.secondary_secret_enc = ""
    row.metadata_json = json.dumps({
        "admin_chat_ids": conn.admin_chat_ids or "",
        "bot_username": conn.bot_username or "",
        "bot_id": conn.bot_id,
    })
    return row


def snapshot_famgateway(db, method, desired_state=None):
    """Snapshot a FamGateway payment method. Caller commits."""
    if method is None:
        return None
    if desired_state is None:
        desired_state = "active" if method.active else "inactive"
    row = _get_or_create_vault(db, FAM_KIND)
    row.desired_state = desired_state
    if desired_state == "active":
        _set_enc_if_changed(row, "primary_secret_enc", _plain(method.api_key_enc))
        _set_enc_if_changed(row, "secondary_secret_enc",
                            _plain(method.webhook_secret_enc))
    else:
        row.primary_secret_enc = ""
        row.secondary_secret_enc = ""
    row.metadata_json = json.dumps({
        "name": method.name or "FamGateway",
        "method_type": "famgateway",
        "gateway_name": method.gateway_name or "FamGateway",
        "public_base_url": method.public_base_url or "",
        "active": bool(method.active),
    })
    return row


def tombstone_bot(db, conn=None):
    return snapshot_bot(db, conn or _live_bot(db), desired_state="disconnected")


def tombstone_famgateway(db, method=None):
    if method is None:
        row = _get_or_create_vault(db, FAM_KIND)
        row.desired_state = "deleted"
        row.primary_secret_enc = ""
        row.secondary_secret_enc = ""
        return row
    return snapshot_famgateway(db, method, desired_state="deleted")


def snapshot_kalam_pay(db, method, desired_state=None):
    """Snapshot Kalam's own gateway form. Caller commits."""
    if method is None:
        return None
    if desired_state is None:
        desired_state = "active" if method.active else "inactive"
    row = _get_or_create_vault(db, KALAM_KIND)
    row.desired_state = desired_state
    if desired_state == "active":
        _set_enc_if_changed(row, "primary_secret_enc", _plain(method.api_key_enc))
        _set_enc_if_changed(row, "secondary_secret_enc",
                            _plain(method.webhook_secret_enc))
    else:
        row.primary_secret_enc = ""
        row.secondary_secret_enc = ""
    row.metadata_json = json.dumps({
        "name": method.name or "Kalam Pay Gateway",
        "method_type": "kalam_pay",
        "gateway_name": method.gateway_name or "Kalam Pay Gateway",
        "gateway_base_url": getattr(method, "gateway_base_url", "") or "",
        "public_base_url": method.public_base_url or "",
        "active": bool(method.active),
    })
    return row


def tombstone_kalam_pay(db, method=None):
    if method is None:
        row = _get_or_create_vault(db, KALAM_KIND)
        row.desired_state = "deleted"
        row.primary_secret_enc = ""
        row.secondary_secret_enc = ""
        return row
    return snapshot_kalam_pay(db, method, desired_state="deleted")



BUILTIN_FIELDS = ("upi_id", "payee_name", "gmail_address", "imap_host",
                  "imap_port", "imap_folder", "sender_filter",
                  "subject_filter", "payment_expiry_minutes",
                  "min_amount_paise", "max_amount_paise",
                  "unique_paise_enabled", "auto_check_interval_seconds", "public_base_url")


def snapshot_builtin_fampay(db, method, desired_state=None):
    if method is None:
        return None
    if desired_state is None:
        desired_state = "active" if method.active else "inactive"
    row = _get_or_create_vault(db, BUILTIN_KIND)
    row.desired_state = desired_state
    if desired_state == "active":
        _set_enc_if_changed(row, "primary_secret_enc",
                            _plain(getattr(method, "gmail_app_password_enc", "")))
        row.secondary_secret_enc = ""
    else:
        row.primary_secret_enc = ""
        row.secondary_secret_enc = ""
    meta = {f: getattr(method, f, None) for f in BUILTIN_FIELDS}
    meta.update({"name": method.name or "Built-in FamPay Gateway",
                 "method_type": "builtin_fampay",
                 "gateway_name": "Built-in FamPay Gateway",
                 "active": bool(method.active)})
    row.metadata_json = json.dumps(meta)
    return row


def tombstone_builtin_fampay(db, method=None):
    if method is None:
        row = _get_or_create_vault(db, BUILTIN_KIND)
        row.desired_state = "deleted"
        row.primary_secret_enc = ""
        row.secondary_secret_enc = ""
        return row
    return snapshot_builtin_fampay(db, method, desired_state="deleted")


def snapshot_primary_gateway(db, primary):
    """Remember Kalam's explicit primary-gateway choice. Caller commits."""
    primary = (primary or "").strip().lower()
    if primary not in GATEWAY_TYPES:
        return None
    row = _get_or_create_vault(db, PRIMARY_KIND)
    row.desired_state = primary
    row.primary_secret_enc = ""
    row.secondary_secret_enc = ""
    row.metadata_json = json.dumps({"primary_gateway": primary})
    return row


# -------------------------------------------------------------- restore ----
def _live_bot(db):
    return db.get(models.BotConnection, 1)


def _latest_fam_method(db, active_only=False):
    q = db.query(models.PaymentMethod).filter_by(method_type="famgateway")
    if active_only:
        q = q.filter_by(active=True)
    return q.order_by(models.PaymentMethod.id.desc()).first()


def _fam_healthy(method):
    return bool(method and method.active and _plain(method.api_key_enc)
                and _valid_public_base_url(method.public_base_url or ""))


def restore_bot(db):
    """Repair the live bot row from vault/env. Returns True if changed.

    Never overwrites a different healthy saved connection, and never
    resurrects an explicitly disconnected bot.
    """
    changed = False
    conn = _live_bot(db)
    vault = _vault(db, BOT_KIND)
    live_token = _plain(conn.bot_token_enc) if conn else ""

    # A healthy live connection is the truth: capture it into the vault
    # (covers connections saved before preservation existed).
    if conn is not None and conn.connected and live_token:
        changed |= _reencrypt_if_old(conn, "bot_token_enc")
        changed |= _reencrypt_if_old(conn, "api_key_enc")
        before = (vault.desired_state if vault else None,
                  _plain(vault.primary_secret_enc) if vault else "",
                  _meta(vault) if vault else {})
        snapshot_bot(db, conn, desired_state="connected")
        vault = _vault(db, BOT_KIND)
        after = (vault.desired_state, _plain(vault.primary_secret_enc), _meta(vault))
        return changed or before != after

    if vault is not None and vault.desired_state in _BOT_TOMBSTONES:
        return changed  # explicit disconnect wins over vault + env

    # Legacy/update repair: a saved token with connected=False and no
    # explicit-disconnect tombstone means an update flipped the flag.
    # Reactivate the same saved connection; never ask Kalam to reconnect.
    if conn is not None and live_token and not conn.connected:
        conn.connected = True
        if conn.status in ("", "disconnected", "error", None):
            conn.status = "connecting"
            conn.last_error = ""
        changed |= _reencrypt_if_old(conn, "bot_token_enc")
        changed |= _reencrypt_if_old(conn, "api_key_enc")
        snapshot_bot(db, conn, desired_state="connected")
        return True

    # Vault restore.
    vault_token = _plain(vault.primary_secret_enc) if vault else ""
    if vault is not None and vault.desired_state == "connected" and vault_token:
        meta = _meta(vault)
        if conn is None:
            conn = models.BotConnection(id=1)
            db.add(conn)
            db.flush()
        if live_token != vault_token:
            conn.bot_token_enc = crypto.encrypt(vault_token)
        api_key = _plain(vault.secondary_secret_enc)
        if api_key and _plain(conn.api_key_enc) != api_key:
            conn.api_key_enc = crypto.encrypt(api_key)
        if meta.get("admin_chat_ids") and not (conn.admin_chat_ids or "").strip():
            conn.admin_chat_ids = str(meta["admin_chat_ids"])
        if meta.get("bot_username"):
            conn.bot_username = str(meta["bot_username"])
        if meta.get("bot_id") is not None:
            conn.bot_id = meta["bot_id"]
        conn.connected = True
        if conn.status in ("", "disconnected", "error", None):
            conn.status = "connecting"
            conn.last_error = ""
        # Do not reset update_offset/runner: polling claim logic handles it.
        changed |= _reencrypt_if_old(vault, "primary_secret_enc")
        changed |= _reencrypt_if_old(vault, "secondary_secret_enc")
        return True

    # Env recovery: only when DB/vault have no saved bot token.
    token = env_bot_token()
    if token and not live_token:
        if conn is None:
            conn = models.BotConnection(id=1)
            db.add(conn)
            db.flush()
        conn.bot_token_enc = crypto.encrypt(token)
        if env_admin_chat_ids() and not (conn.admin_chat_ids or "").strip():
            conn.admin_chat_ids = env_admin_chat_ids()
        conn.connected = True
        conn.status = "connecting"
        conn.last_error = ""
        snapshot_bot(db, conn, desired_state="connected")
        return True
    return changed


def restore_famgateway(db):
    """Repair the live FamGateway form from vault/env. True if changed."""
    changed = False
    method = _latest_fam_method(db)
    active_method = _latest_fam_method(db, active_only=True)
    vault = _vault(db, FAM_KIND)

    healthy = active_method if _fam_healthy(active_method) else None
    if healthy is not None:
        changed |= _reencrypt_if_old(healthy, "api_key_enc")
        changed |= _reencrypt_if_old(healthy, "webhook_secret_enc")
        before = (vault.desired_state if vault else None,
                  _plain(vault.primary_secret_enc) if vault else "",
                  _meta(vault) if vault else {})
        snapshot_famgateway(db, healthy, desired_state="active")
        vault = _vault(db, FAM_KIND)
        after = (vault.desired_state, _plain(vault.primary_secret_enc), _meta(vault))
        return changed or before != after

    if vault is not None and vault.desired_state in _FAM_TOMBSTONES:
        return changed  # explicit delete/disable wins over vault + env

    # Legacy/update repair: saved FamGateway key+URL but inactive, with no
    # explicit delete/disable tombstone, is reactivated automatically.
    if (method is not None and not method.active
            and _plain(method.api_key_enc)
            and _valid_public_base_url(method.public_base_url or "")):
        method.active = True
        changed |= _reencrypt_if_old(method, "api_key_enc")
        changed |= _reencrypt_if_old(method, "webhook_secret_enc")
        snapshot_famgateway(db, method, desired_state="active")
        return True

    vault_key = _plain(vault.primary_secret_enc) if vault else ""
    if vault is not None and vault.desired_state == "active" and vault_key:
        meta = _meta(vault)
        if method is None:
            method = models.PaymentMethod(name=meta.get("name") or "FamGateway",
                                         method_type="famgateway")
            db.add(method)
            db.flush()
        method.name = meta.get("name") or method.name or "FamGateway"
        method.method_type = "famgateway"
        method.gateway_name = meta.get("gateway_name") or "FamGateway"
        if _plain(method.api_key_enc) != vault_key:
            method.api_key_enc = crypto.encrypt(vault_key)
        webhook_secret = _plain(vault.secondary_secret_enc)
        if webhook_secret and _plain(method.webhook_secret_enc) != webhook_secret:
            method.webhook_secret_enc = crypto.encrypt(webhook_secret)
        url = _valid_public_base_url(meta.get("public_base_url") or "")
        if url and not _valid_public_base_url(method.public_base_url or ""):
            method.public_base_url = url
        method.active = True
        changed |= _reencrypt_if_old(vault, "primary_secret_enc")
        changed |= _reencrypt_if_old(vault, "secondary_secret_enc")
        return True

    # Env recovery: only when no healthy saved FamGateway form exists.
    api_key = env_famgateway_api_key()
    url = _valid_public_base_url(env_famgateway_public_base_url())
    if api_key and url:
        if method is None:
            method = models.PaymentMethod(name="FamGateway",
                                         method_type="famgateway")
            db.add(method)
            db.flush()
        # Do not overwrite a different saved key: env fills blanks only.
        if not _plain(method.api_key_enc):
            method.api_key_enc = crypto.encrypt(api_key)
        if not _valid_public_base_url(method.public_base_url or ""):
            method.public_base_url = url
        method.gateway_name = method.gateway_name or "FamGateway"
        method.active = True
        snapshot_famgateway(db, method, desired_state="active")
        return True
    return changed


def _latest_kalam_method(db, active_only=False):
    q = db.query(models.PaymentMethod).filter_by(method_type="kalam_pay")
    if active_only:
        q = q.filter_by(active=True)
    return q.order_by(models.PaymentMethod.id.desc()).first()


def _kalam_healthy(method):
    return bool(method and method.active and _plain(method.api_key_enc)
                and _valid_public_base_url(
                    getattr(method, "gateway_base_url", "") or "")
                and _valid_public_base_url(method.public_base_url or ""))


def restore_kalam_pay(db):
    """Repair Kalam Pay form from vault/env; explicit delete/disable wins."""
    changed = False
    method = _latest_kalam_method(db)
    active_method = _latest_kalam_method(db, active_only=True)
    vault = _vault(db, KALAM_KIND)
    healthy = active_method if _kalam_healthy(active_method) else None
    if healthy is not None:
        changed |= _reencrypt_if_old(healthy, "api_key_enc")
        changed |= _reencrypt_if_old(healthy, "webhook_secret_enc")
        before = (vault.desired_state if vault else None,
                  _plain(vault.primary_secret_enc) if vault else "",
                  _meta(vault) if vault else {})
        snapshot_kalam_pay(db, healthy, desired_state="active")
        vault = _vault(db, KALAM_KIND)
        after = (vault.desired_state, _plain(vault.primary_secret_enc), _meta(vault))
        return changed or before != after
    if vault is not None and vault.desired_state in _KALAM_TOMBSTONES:
        return changed
    if (method is not None and not method.active
            and _plain(method.api_key_enc)
            and _valid_public_base_url(getattr(method, "gateway_base_url", "") or "")
            and _valid_public_base_url(method.public_base_url or "")):
        method.active = True
        changed |= _reencrypt_if_old(method, "api_key_enc")
        changed |= _reencrypt_if_old(method, "webhook_secret_enc")
        snapshot_kalam_pay(db, method, desired_state="active")
        return True
    vault_key = _plain(vault.primary_secret_enc) if vault else ""
    if vault is not None and vault.desired_state == "active" and vault_key:
        meta = _meta(vault)
        if method is None:
            method = models.PaymentMethod(
                name=meta.get("name") or "Kalam Pay Gateway",
                method_type="kalam_pay")
            db.add(method)
            db.flush()
        method.name = meta.get("name") or method.name or "Kalam Pay Gateway"
        method.method_type = "kalam_pay"
        method.gateway_name = meta.get("gateway_name") or "Kalam Pay Gateway"
        if _plain(method.api_key_enc) != vault_key:
            method.api_key_enc = crypto.encrypt(vault_key)
        webhook_secret = _plain(vault.secondary_secret_enc)
        if webhook_secret and _plain(method.webhook_secret_enc) != webhook_secret:
            method.webhook_secret_enc = crypto.encrypt(webhook_secret)
        gateway_url = _valid_public_base_url(meta.get("gateway_base_url") or "")
        if gateway_url and not _valid_public_base_url(
                getattr(method, "gateway_base_url", "") or ""):
            method.gateway_base_url = gateway_url
        url = _valid_public_base_url(meta.get("public_base_url") or "")
        if url and not _valid_public_base_url(method.public_base_url or ""):
            method.public_base_url = url
        method.active = True
        changed |= _reencrypt_if_old(vault, "primary_secret_enc")
        changed |= _reencrypt_if_old(vault, "secondary_secret_enc")
        return True
    api_key = env_kalam_pay_api_key()
    gateway_url = _valid_public_base_url(env_kalam_pay_base_url())
    url = _valid_public_base_url(env_kalam_pay_public_base_url())
    if api_key and gateway_url and url:
        if method is None:
            method = models.PaymentMethod(name="Kalam Pay Gateway",
                                         method_type="kalam_pay")
            db.add(method)
            db.flush()
        if not _plain(method.api_key_enc):
            method.api_key_enc = crypto.encrypt(api_key)
        if env_kalam_pay_webhook_secret() and not _plain(method.webhook_secret_enc):
            method.webhook_secret_enc = crypto.encrypt(
                env_kalam_pay_webhook_secret())
        if not _valid_public_base_url(getattr(method, "gateway_base_url", "") or ""):
            method.gateway_base_url = gateway_url
        if not _valid_public_base_url(method.public_base_url or ""):
            method.public_base_url = url
        method.gateway_name = method.gateway_name or "Kalam Pay Gateway"
        method.active = True
        snapshot_kalam_pay(db, method, desired_state="active")
        return True
    return changed



def _latest_builtin_method(db, active_only=False):
    q = db.query(models.PaymentMethod).filter_by(method_type="builtin_fampay")
    if active_only:
        q = q.filter_by(active=True)
    return q.order_by(models.PaymentMethod.id.desc()).first()


def _builtin_healthy(method):
    return bool(method and method.active and (method.upi_id or "").strip()
                and (getattr(method, "gmail_address", "") or "").strip()
                and _plain(getattr(method, "gmail_app_password_enc", "")))


def restore_builtin_fampay(db):
    """Repair built-in gateway from vault/env; explicit delete/disable wins."""
    changed = False
    method = _latest_builtin_method(db)
    active_method = _latest_builtin_method(db, active_only=True)
    vault = _vault(db, BUILTIN_KIND)
    healthy = active_method if _builtin_healthy(active_method) else None
    if healthy is not None:
        changed |= _reencrypt_if_old(healthy, "gmail_app_password_enc")
        before = (vault.desired_state if vault else None,
                  _plain(vault.primary_secret_enc) if vault else "",
                  _meta(vault) if vault else {})
        snapshot_builtin_fampay(db, healthy, desired_state="active")
        vault = _vault(db, BUILTIN_KIND)
        after = (vault.desired_state, _plain(vault.primary_secret_enc), _meta(vault))
        return changed or before != after
    if vault is not None and vault.desired_state in _BUILTIN_TOMBSTONES:
        return changed
    if method is not None and not method.active and _builtin_healthy(
            type("M", (), {**method.__dict__, "active": True})()):
        method.active = True
        snapshot_builtin_fampay(db, method, desired_state="active")
        return True
    vault_pw = _plain(vault.primary_secret_enc) if vault else ""
    if vault is not None and vault.desired_state == "active" and vault_pw:
        meta = _meta(vault)
        if method is None:
            method = models.PaymentMethod(
                name=meta.get("name") or "Built-in FamPay Gateway",
                method_type="builtin_fampay")
            db.add(method); db.flush()
        method.name = meta.get("name") or method.name or "Built-in FamPay Gateway"
        method.method_type = "builtin_fampay"
        method.gateway_name = "Built-in FamPay Gateway"
        for f in BUILTIN_FIELDS:
            if meta.get(f) not in (None, "") and not getattr(method, f, None):
                setattr(method, f, meta[f])
            elif meta.get(f) not in (None, "") and f in ("upi_id", "gmail_address"):
                # Vault is the preserved truth for identity fields if live blanked.
                if not (getattr(method, f, "") or "").strip():
                    setattr(method, f, meta[f])
        if _plain(method.gmail_app_password_enc) != vault_pw:
            method.gmail_app_password_enc = crypto.encrypt(vault_pw)
        method.active = True
        changed |= _reencrypt_if_old(vault, "primary_secret_enc")
        return True
    # Env recovery only when DB/vault blank.
    upi = env_builtin("BUILTIN_FAMPAY_UPI_ID", "ENV_BUILTIN_FAMPAY_UPI_ID")
    gmail = env_builtin("BUILTIN_FAMPAY_GMAIL", "ENV_BUILTIN_FAMPAY_GMAIL")
    pw = env_builtin("BUILTIN_FAMPAY_APP_PASSWORD", "ENV_BUILTIN_FAMPAY_APP_PASSWORD")
    if upi and gmail and pw and not _builtin_healthy(method):
        if method is None:
            method = models.PaymentMethod(name="Built-in FamPay Gateway",
                                         method_type="builtin_fampay")
            db.add(method); db.flush()
        if not (method.upi_id or "").strip():
            method.upi_id = upi
        if not (method.gmail_address or "").strip():
            method.gmail_address = gmail.strip().lower()
        if not _plain(method.gmail_app_password_enc):
            method.gmail_app_password_enc = crypto.encrypt("".join(pw.split()))
        payee = env_builtin("BUILTIN_FAMPAY_PAYEE_NAME", "ENV_BUILTIN_FAMPAY_PAYEE_NAME")
        if payee and not (method.payee_name or "").strip():
            method.payee_name = payee
        host = env_builtin("BUILTIN_FAMPAY_IMAP_HOST", "ENV_BUILTIN_FAMPAY_IMAP_HOST")
        if host:
            method.imap_host = host.strip().lower()
        port = env_builtin("BUILTIN_FAMPAY_IMAP_PORT", "ENV_BUILTIN_FAMPAY_IMAP_PORT")
        if port.isdigit():
            method.imap_port = int(port)
        method.gateway_name = "Built-in FamPay Gateway"
        method.active = True
        snapshot_builtin_fampay(db, method, desired_state="active")
        return True
    return changed


def restore_primary_gateway(db):
    """Apply vault/env primary choice; default stays FamGateway."""
    settings = db.get(models.StoreSettings, 1)
    vault = _vault(db, PRIMARY_KIND)
    desired = vault.desired_state if vault else ""
    if desired not in GATEWAY_TYPES:
        desired = env_primary_gateway()
    if desired not in GATEWAY_TYPES:
        return False
    if settings is None:
        settings = models.StoreSettings(id=1, primary_gateway=desired)
        db.add(settings)
        db.flush()
        return True
    if (settings.primary_gateway or "") != desired:
        settings.primary_gateway = desired
        return True
    return False


def restore_connections(db, commit=True):
    """Startup/pre-use preservation pass. Safe to run repeatedly."""
    changed = False
    try:
        changed = restore_bot(db) or changed
    except Exception:
        db.rollback()
        raise
    try:
        changed = restore_famgateway(db) or changed
    except Exception:
        db.rollback()
        raise
    try:
        changed = restore_kalam_pay(db) or changed
        changed = restore_builtin_fampay(db) or changed
        changed = restore_primary_gateway(db) or changed
    except Exception:
        db.rollback()
        raise
    if commit and (changed or db.dirty or db.new):
        db.commit()
    return changed


def preservation_status(db):
    """Non-secret status for health/dashboard. Booleans/labels only."""
    conn = _live_bot(db)
    bot_vault = _vault(db, BOT_KIND)
    fam_vault = _vault(db, FAM_KIND)
    kalam_vault = _vault(db, KALAM_KIND)
    builtin_vault = _vault(db, BUILTIN_KIND)
    primary_vault = _vault(db, PRIMARY_KIND)
    method = _latest_fam_method(db, active_only=True) or _latest_fam_method(db)
    kalam_method = (_latest_kalam_method(db, active_only=True)
                    or _latest_kalam_method(db))
    builtin_method = (_latest_builtin_method(db, active_only=True)
                      or _latest_builtin_method(db))
    settings = db.get(models.StoreSettings, 1)
    primary = (settings.primary_gateway if settings else "") or "famgateway"
    if primary not in GATEWAY_TYPES:
        primary = "famgateway"
    url = (config.DATABASE_URL or "").lower()
    db_type = "postgres" if url.startswith(("postgres://", "postgresql://")) else (
        "sqlite" if url.startswith("sqlite") else "other")
    on_render = bool(os.environ.get("RENDER") or os.environ.get("RENDER_EXTERNAL_URL")
                     or os.environ.get("RENDER_SERVICE_ID"))
    return {
        "database_type": db_type,
        "database_persistent": db_type == "postgres",
        "sqlite_production_warning": bool(db_type == "sqlite" and on_render),
        "bot_desired_state": bot_vault.desired_state if bot_vault else "none",
        "bot_connected": bool(conn and conn.connected and _plain(conn.bot_token_enc)),
        "bot_vault_present": bool(bot_vault and bot_vault.primary_secret_enc),
        "bot_env_recovery_present": bool(env_bot_token()),
        "famgateway_desired_state": fam_vault.desired_state if fam_vault else "none",
        "famgateway_configured": _fam_healthy(method),
        "famgateway_active": bool(method and method.active),
        "famgateway_vault_present": bool(fam_vault and fam_vault.primary_secret_enc),
        "famgateway_env_recovery_present": bool(
            env_famgateway_api_key()
            and _valid_public_base_url(env_famgateway_public_base_url())),
        "kalam_pay_desired_state": kalam_vault.desired_state if kalam_vault else "none",
        "kalam_pay_configured": _kalam_healthy(kalam_method),
        "kalam_pay_active": bool(kalam_method and kalam_method.active),
        "kalam_pay_vault_present": bool(kalam_vault and kalam_vault.primary_secret_enc),
        "kalam_pay_env_recovery_present": bool(
            env_kalam_pay_api_key()
            and _valid_public_base_url(env_kalam_pay_base_url())
            and _valid_public_base_url(env_kalam_pay_public_base_url())),
        "builtin_fampay_desired_state": builtin_vault.desired_state if builtin_vault else "none",
        "builtin_fampay_configured": _builtin_healthy(builtin_method),
        "builtin_fampay_active": bool(builtin_method and builtin_method.active),
        "builtin_fampay_vault_present": bool(builtin_vault and builtin_vault.primary_secret_enc),
        "builtin_fampay_env_recovery_present": bool(
            env_builtin("BUILTIN_FAMPAY_UPI_ID", "ENV_BUILTIN_FAMPAY_UPI_ID")
            and env_builtin("BUILTIN_FAMPAY_GMAIL", "ENV_BUILTIN_FAMPAY_GMAIL")
            and env_builtin("BUILTIN_FAMPAY_APP_PASSWORD", "ENV_BUILTIN_FAMPAY_APP_PASSWORD")),
        "primary_gateway": primary,
        "primary_gateway_vault_present": bool(
            primary_vault and primary_vault.desired_state in GATEWAY_TYPES),
        "old_secret_keys_configured": bool(crypto.old_secret_keys()),
    }
