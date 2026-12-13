"""Firebase Firestore permanent database snapshot / restore.

Kalam chose Firebase as the permanent data store. The live Render service
has no persistent PostgreSQL/disk, so its SQLite file is wiped on every
redeploy and products/API keys/settings/bot connection disappear.

Design (safe, no risky rewrite):
- The existing SQL app logic and transactions stay exactly as they are.
- The WHOLE database (every table: products, plans, keys, users, wallets,
  orders, payments, deposits, payment links, settings, bot connection,
  gateways, connection vault, supplier, broadcasts, logs, ...) is
  serialized deterministically, gzipped, then encrypted with a key derived
  from SECRET_KEY (secrets inside are already encrypted at rest; the
  snapshot adds a second encryption layer, so Firestore never holds a
  plaintext token/API key/password).
- The encrypted payload is chunked under Firestore's 1 MiB document limit
  into ``system_backups/{generation}/chunks/{index}`` with a metadata doc
  (schema version, created_at, row counts, SHA-256 checksum, generation
  id) and a ``system_backups/latest`` pointer written LAST, so a crashed
  backup never replaces the last good snapshot. Old generations are kept;
  nothing is deleted automatically (see DATA_PRESERVATION.md).
- Restore runs on startup BEFORE connection preservation/bot polling/
  payment loops, and only into an empty/fresh local database. If the
  local database already has meaningful data it is NEVER overwritten
  automatically. An explicit admin restore (with confirmation) first
  takes a pre-restore snapshot generation, then replaces local rows.
- Auto-backup after successful mutating API requests (debounced and
  coalesced), periodically when data changed (covers bot/payment
  background changes), and via an admin "Backup to Firebase now" button.
- If Firebase is not configured or unreachable the app still runs;
  backup/restore failures are logged safely (never snapshot/secret
  values) and never block payments or the bot, and a failed restore
  never wipes local data.

Requires FIREBASE_SERVICE_ACCOUNT_JSON in the hosting environment only
(never chat/GitHub) and a stable, non-default SECRET_KEY. See
FIREBASE_DATABASE.md.
"""
import base64
import datetime as dt
import decimal
import gzip
import hashlib
import json
import logging
import threading
import time
import uuid

from sqlalchemy import Boolean, Date, DateTime, Float, Integer, text

from . import config, crypto, firebase_auth, models
from .database import Base

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
# Encrypted payload is base64 text; keep every chunk doc well under
# Firestore's 1 MiB per-document limit (field name + overhead included).
CHUNK_CHARS = 700_000
DEFAULT_SECRET_KEY = "dev-secret-change-me-in-production"

_lock = threading.RLock()
_state = {
    "last_backup_at": None,
    "last_restore_at": None,
    "last_generation": "",
    "last_row_counts": {},
    "last_total_rows": 0,
    "last_checksum": "",
    "last_error": "",
    "last_reason": "",
    "remote_checked_at": 0.0,
    "remote_latest": None,
}
_client_override = None
_timer = None
_dirty_reason = ""
_last_periodic_check = 0.0


class FirebaseBackupError(Exception):
    pass


# --------------------------------------------------------------------------
# Configuration / client
# --------------------------------------------------------------------------
def set_client_for_tests(client):
    """Inject a fake Firestore client (tests only)."""
    global _client_override
    with _lock:
        _client_override = client
        _state["remote_checked_at"] = 0.0
        _state["remote_latest"] = None


def reset_state_for_tests():
    global _timer, _dirty_reason, _last_periodic_check
    with _lock:
        if _timer is not None:
            _timer.cancel()
            _timer = None
        _dirty_reason = ""
        _last_periodic_check = 0.0
        _state.update({
            "last_backup_at": None, "last_restore_at": None,
            "last_generation": "", "last_row_counts": {},
            "last_total_rows": 0, "last_checksum": "", "last_error": "",
            "last_reason": "", "remote_checked_at": 0.0,
            "remote_latest": None,
        })


def backup_enabled() -> bool:
    return bool(getattr(config, "FIRESTORE_BACKUP_ENABLED", True))


def credentials_configured() -> bool:
    return bool(_client_override is not None
                or firebase_auth.credentials_configured())


def configured() -> bool:
    return bool(backup_enabled() and firebase_auth.project_id()
                and credentials_configured())


def secret_key_ok() -> bool:
    return config.SECRET_KEY not in ("", DEFAULT_SECRET_KEY)


def _collection_name() -> str:
    return getattr(config, "FIREBASE_BACKUP_COLLECTION", "") or "system_backups"


def _client(client=None):
    if client is not None:
        return client
    if _client_override is not None:
        return _client_override
    return firebase_auth.firestore_client()


def _safe_error(exc) -> str:
    # Never leak snapshot/secret values into status or logs.
    message = str(exc or "").strip()
    for marker in ("private_key", "FIREBASE_SERVICE_ACCOUNT_JSON="):
        if marker in message:
            message = message.split(marker)[0]
    return message[:300] or exc.__class__.__name__


def _set_error(message):
    with _lock:
        _state["last_error"] = str(message or "")[:300]


# --------------------------------------------------------------------------
# Serialization (deterministic; preserves IDs and relationships)
# --------------------------------------------------------------------------
def _encode_value(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dt.datetime):
        return {"__type__": "datetime", "value": value.isoformat()}
    if isinstance(value, dt.date):
        return {"__type__": "date", "value": value.isoformat()}
    if isinstance(value, (bytes, bytearray)):
        return {"__type__": "bytes",
                "value": base64.b64encode(bytes(value)).decode()}
    if isinstance(value, decimal.Decimal):
        return {"__type__": "decimal", "value": str(value)}
    return str(value)


def _decode_value(column, value):
    if isinstance(value, dict) and "__type__" in value:
        kind, raw = value.get("__type__"), value.get("value")
        if kind == "datetime":
            parsed = dt.datetime.fromisoformat(str(raw))
            return parsed
        if kind == "date":
            return dt.date.fromisoformat(str(raw))
        if kind == "bytes":
            return base64.b64decode(str(raw).encode())
        if kind == "decimal":
            return decimal.Decimal(str(raw))
        return raw
    if value is None:
        return None
    col_type = column.type
    try:
        if isinstance(col_type, Boolean):
            return bool(value)
        if isinstance(col_type, Integer):
            return int(value)
        if isinstance(col_type, Float):
            return float(value)
        if isinstance(col_type, DateTime) and isinstance(value, str):
            return dt.datetime.fromisoformat(value)
        if isinstance(col_type, Date) and isinstance(value, str):
            return dt.date.fromisoformat(value)
    except Exception:
        return value
    return value


def _tables():
    # FK-safe order for inserts; reversed for explicit-restore clearing.
    return list(Base.metadata.sorted_tables)


def serialize_database(db) -> dict:
    """Deterministic snapshot payload of every table/row."""
    from . import models as _models  # noqa: F401  (register all tables)

    tables = {}
    row_counts = {}
    conn = db.connection()
    for table in _tables():
        pk_cols = [c.name for c in table.primary_key.columns]
        order = ", ".join(f'"{name}"' for name in pk_cols) or "1"
        rows = conn.execute(
            text(f'SELECT * FROM "{table.name}" ORDER BY {order}')).mappings()
        encoded_rows = []
        for row in rows:
            encoded_rows.append({
                column.name: _encode_value(row.get(column.name))
                for column in table.columns
            })
        tables[table.name] = encoded_rows
        row_counts[table.name] = len(encoded_rows)
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "tables": tables,
        "row_counts": row_counts,
        "total_rows": sum(row_counts.values()),
    }


def _canonical_bytes(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def payload_checksum(payload: dict) -> str:
    return hashlib.sha256(_canonical_bytes(payload)).hexdigest()


def build_encrypted_snapshot(db):
    """Return (metadata, encrypted_base64). Checksum covers the payload."""
    payload = serialize_database(db)
    checksum = payload_checksum(payload)
    payload["checksum"] = checksum
    compressed = gzip.compress(_canonical_bytes(payload), mtime=0)
    encrypted = crypto.encrypt_bytes(compressed)
    metadata = {
        "schema_version": SCHEMA_VERSION,
        "created_at": payload["created_at"],
        "row_counts": payload["row_counts"],
        "total_rows": payload["total_rows"],
        "checksum": checksum,
        "meaningful": has_meaningful_data(db),
        "encrypted_chars": len(encrypted),
        "chunk_count": max(1, (len(encrypted) + CHUNK_CHARS - 1) // CHUNK_CHARS),
        "status": "complete",
    }
    return metadata, encrypted


def decode_encrypted_snapshot(encrypted: str, expected_checksum: str = "") -> dict:
    compressed = crypto.decrypt_bytes(encrypted)
    payload = json.loads(gzip.decompress(compressed).decode("utf-8"))
    if not isinstance(payload, dict) or "tables" not in payload:
        raise FirebaseBackupError("Firebase backup payload is invalid")
    checksum = payload.get("checksum") or ""
    check = dict(payload)
    check.pop("checksum", None)
    # The checksum was computed over the payload before the checksum field
    # itself was added; recompute the same way.
    actual = payload_checksum(check)
    if checksum and checksum != actual:
        raise FirebaseBackupError(
            "Firebase backup checksum mismatch; snapshot rejected, "
            "local data untouched")
    if expected_checksum and expected_checksum != actual:
        raise FirebaseBackupError(
            "Firebase backup checksum mismatch; snapshot rejected, "
            "local data untouched")
    counts = {name: len(rows) for name, rows in payload["tables"].items()}
    if payload.get("row_counts") not in (None, counts):
        raise FirebaseBackupError(
            "Firebase backup row-count mismatch; snapshot rejected, "
            "local data untouched")
    payload["checksum"] = actual
    return payload


# --------------------------------------------------------------------------
# Meaningful-data detection (never overwrite real local data automatically)
# --------------------------------------------------------------------------
_CORE_TABLES = (
    "products", "product_plans", "license_keys", "bot_users", "orders",
    "payments", "deposits", "payment_links", "wallet_ledger", "broadcasts",
    "broadcast_deliveries", "processed_gateway_emails", "connection_vault",
)


def has_meaningful_data(db) -> bool:
    """True when the local DB holds real saved data/settings/connections.

    Fresh installs only have blank singleton rows (bot connection, store
    settings, supplier settings, admin account); those are not meaningful
    and may be replaced by a Firebase restore on startup.
    """
    conn = db.connection()
    existing = set()
    try:
        from sqlalchemy import inspect as sa_inspect
        existing = set(sa_inspect(conn).get_table_names())
    except Exception:
        existing = {t.name for t in _tables()}
    for name in _CORE_TABLES:
        if name in existing:
            count = conn.execute(
                text(f'SELECT COUNT(*) FROM "{name}"')).scalar() or 0
            if count:
                return True
    # Payment methods: a row with any saved credential/identity is real.
    if "payment_methods" in existing:
        rows = conn.execute(text(
            "SELECT name, upi_id, api_key_enc, webhook_secret_enc, "
            "gateway_base_url, gmail_address, gmail_app_password_enc "
            "FROM payment_methods")).fetchall()
        for row in rows:
            if any(str(v or "").strip() for v in row[1:]):
                return True
    # Singleton rows with non-default saved values.
    checks = (
        ("bot_connection",
         "bot_token_enc, api_key_enc, admin_chat_ids, bot_username"),
        ("supplier_settings", "api_key_enc, master_key_enc"),
        ("admin_account", "password_hash, firebase_uid"),
    )
    for table_name, columns in checks:
        if table_name in existing:
            for row in conn.execute(
                    text(f"SELECT {columns} FROM {table_name}")).fetchall():
                if any(str(v or "").strip() for v in row):
                    return True
    if "store_settings" in existing:
        row = conn.execute(text(
            "SELECT shop_name, tagline, support_username, dashboard_url, "
            "private_admin_channel_id, public_feedback_channel_id, "
            "binance_pay_id, paytm_upi_id, custom_buttons "
            "FROM store_settings LIMIT 1")).fetchone()
        if row:
            shop = str(row[0] or "").strip()
            if shop and shop != (config.SHOP_NAME or "KALAM FF PANEL"):
                return True
            if any(str(v or "").strip() for v in row[1:8]):
                return True
            if str(row[8] or "").strip() not in ("", "[]"):
                return True
    return False


# --------------------------------------------------------------------------
# Firestore write/read
# --------------------------------------------------------------------------
def _chunks(encrypted: str):
    return [encrypted[i:i + CHUNK_CHARS]
            for i in range(0, len(encrypted), CHUNK_CHARS)] or [""]


def _write_snapshot(client, metadata, encrypted, make_latest=True):
    generation = dt.datetime.now(dt.timezone.utc).strftime(
        "%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:12]
    meta = dict(metadata)
    meta["generation_id"] = generation
    collection = client.collection(_collection_name())
    generation_doc = collection.document(generation)
    chunks = _chunks(encrypted)
    meta["chunk_count"] = len(chunks)
    # Chunks first, generation metadata next, latest pointer LAST: a crash
    # mid-backup leaves the previous good snapshot as latest.
    chunks_ref = generation_doc.collection("chunks")
    for index, chunk in enumerate(chunks):
        chunks_ref.document(f"{index:06d}").set(
            {"index": index, "data": chunk})
    generation_doc.set(meta)
    if make_latest:
        collection.document("latest").set(meta)
    return meta


def _latest_metadata(client):
    snap = client.collection(_collection_name()).document("latest").get()
    if not getattr(snap, "exists", False):
        return None
    data = snap.to_dict() or {}
    return data if data.get("generation_id") else None


def _fetch_latest(client):
    meta = _latest_metadata(client)
    if not meta:
        return None, None
    generation_doc = client.collection(
        _collection_name()).document(meta["generation_id"])
    chunk_docs = list(generation_doc.collection("chunks").stream())
    parts = []
    for doc in chunk_docs:
        data = doc.to_dict() or {}
        parts.append((int(data.get("index", 0)), str(data.get("data") or "")))
    parts.sort(key=lambda item: item[0])
    if len(parts) != int(meta.get("chunk_count") or len(parts)):
        raise FirebaseBackupError(
            "Firebase backup is incomplete (missing chunks); "
            "local data untouched")
    encrypted = "".join(part for _index, part in parts)
    payload = decode_encrypted_snapshot(encrypted, meta.get("checksum") or "")
    return meta, payload


# --------------------------------------------------------------------------
# Backup
# --------------------------------------------------------------------------
def backup_now(db=None, reason="manual", client=None, force=False,
               make_latest=True, allow_empty=False):
    """Snapshot the whole DB to Firestore. Never raises to callers that
    pass through schedule/maintenance; admin endpoint reports the result.
    Returns a non-secret status dict."""
    own_session = db is None
    if own_session:
        from .database import SessionLocal
        db = SessionLocal()
    try:
        if not backup_enabled():
            return {"ok": False, "skipped": True,
                    "error": "Firestore backup is disabled "
                             "(FIRESTORE_BACKUP_ENABLED=false)"}
        firestore = _client(client)
        if firestore is None or (client is None
                                 and not credentials_configured()):
            message = ("Firebase backup not configured: add "
                       "FIREBASE_SERVICE_ACCOUNT_JSON in Render Environment "
                       "settings (see FIREBASE_DATABASE.md)")
            _set_error(message)
            return {"ok": False, "skipped": True, "error": message}
        if not secret_key_ok():
            message = ("SECRET_KEY is missing/default: set a permanent "
                       "SECRET_KEY in Render Environment settings before "
                       "Firebase backup, and never change it afterwards")
            _set_error(message)
            return {"ok": False, "skipped": True, "error": message}
        metadata, encrypted = build_encrypted_snapshot(db)
        if not force and metadata["checksum"] == _state["last_checksum"] \
                and _state["last_generation"]:
            return {"ok": True, "skipped": True, "unchanged": True,
                    "generation_id": _state["last_generation"],
                    "total_rows": metadata["total_rows"],
                    "row_counts": metadata["row_counts"]}
        if make_latest and not allow_empty and not metadata["meaningful"]:
            # Protect the permanent snapshot: a fresh/empty local DB (the
            # exact redeploy data-loss case) must never overwrite a
            # meaningful Firebase snapshot with emptiness.
            try:
                latest = _latest_metadata(firestore)
            except Exception:
                latest = None
            if latest and (latest.get("meaningful")
                           or int(latest.get("total_rows") or 0) > 0):
                message = ("Local database is empty; refusing to overwrite "
                           "the permanent Firebase snapshot. Restore from "
                           "Firebase instead.")
                _set_error(message)
                return {"ok": False, "skipped": True, "error": message}
        meta = _write_snapshot(firestore, metadata, encrypted,
                               make_latest=make_latest)
        with _lock:
            _state.update({
                "last_backup_at": meta["created_at"],
                "last_generation": meta["generation_id"],
                "last_row_counts": meta["row_counts"],
                "last_total_rows": meta["total_rows"],
                "last_checksum": meta["checksum"],
                "last_error": "",
                "last_reason": reason,
                "remote_checked_at": time.time(),
                "remote_latest": meta if make_latest else _state["remote_latest"],
            })
        log.info("Firebase database backup complete: generation=%s rows=%s",
                 meta["generation_id"], meta["total_rows"])
        return {"ok": True, "generation_id": meta["generation_id"],
                "created_at": meta["created_at"],
                "total_rows": meta["total_rows"],
                "row_counts": meta["row_counts"]}
    except Exception as exc:
        message = _safe_error(exc)
        _set_error(message)
        log.warning("Firebase database backup failed: %s", message)
        return {"ok": False, "error": message}
    finally:
        if own_session:
            db.close()


def schedule_backup(reason="change"):
    """Debounced/coalesced auto-backup after a mutation. No-op when
    Firebase backup is not configured, so it can never block a request."""
    global _timer, _dirty_reason
    if not configured() or not secret_key_ok():
        return False
    with _lock:
        _dirty_reason = reason
        if _timer is not None:
            _timer.cancel()
        delay = getattr(config, "FIRESTORE_BACKUP_DEBOUNCE_SECONDS", 5.0)

        def _run():
            global _timer
            with _lock:
                _timer = None
                run_reason = _dirty_reason
            backup_now(reason=run_reason or "change")

        _timer = threading.Timer(delay, _run)
        _timer.daemon = True
        _timer.start()
    return True


def maybe_periodic_backup(db=None):
    """Interval backup when data changed (bot/payment background writes)."""
    global _last_periodic_check
    if not configured() or not secret_key_ok():
        return {"ok": False, "skipped": True}
    now_ts = time.time()
    interval = getattr(config, "FIRESTORE_BACKUP_INTERVAL_SECONDS", 300)
    if now_ts - _last_periodic_check < interval:
        return {"ok": True, "skipped": True, "unchanged": True}
    _last_periodic_check = now_ts
    return backup_now(db=db, reason="periodic")


# --------------------------------------------------------------------------
# Restore
# --------------------------------------------------------------------------
def apply_snapshot(db, payload, replace=False):
    """Insert snapshot rows preserving IDs/relationships.

    replace=False (startup): only for an empty/fresh DB; existing blank
    singleton rows are updated in place by primary key, nothing else is
    removed. replace=True (explicit admin restore only, after a
    pre-restore snapshot): clear rows in reverse FK order, then insert.
    Runs in one transaction; failure rolls back, local data untouched.
    """
    tables_data = payload.get("tables") or {}
    conn = db.connection()
    dialect = conn.dialect.name
    with conn.begin_nested():
        if replace:
            for table in reversed(_tables()):
                conn.execute(table.delete())
        for table in _tables():
            rows = tables_data.get(table.name) or []
            columns = {c.name: c for c in table.columns}
            pk_names = [c.name for c in table.primary_key.columns]
            for raw_row in rows:
                values = {}
                for name, value in (raw_row or {}).items():
                    column = columns.get(name)
                    if column is not None:
                        values[name] = _decode_value(column, value)
                if not values:
                    continue
                if replace or not pk_names:
                    conn.execute(table.insert().values(**values))
                    continue
                # Upsert by primary key (blank singleton defaults yield to
                # the restored row; IDs/relationships preserved).
                where = None
                for pk in pk_names:
                    condition = table.c[pk] == values.get(pk)
                    where = condition if where is None else (where & condition)
                existing = conn.execute(
                    table.select().where(where)).fetchone()
                if existing is None:
                    conn.execute(table.insert().values(**values))
                else:
                    update_values = {k: v for k, v in values.items()
                                     if k not in pk_names}
                    if update_values:
                        conn.execute(table.update().where(where)
                                     .values(**update_values))
        if dialect == "postgresql":
            # Explicit-ID inserts do not advance sequences; fix them so
            # the next product/order/user insert cannot collide.
            for table in _tables():
                for pk in table.primary_key.columns:
                    if isinstance(pk.type, Integer):
                        conn.execute(text(
                            "SELECT setval(pg_get_serial_sequence(:t, :c), "
                            f"COALESCE((SELECT MAX(\"{pk.name}\") FROM "
                            f"\"{table.name}\"), 1), true)"),
                            {"t": table.name, "c": pk.name})
    db.commit()


def restore_latest(db=None, client=None, explicit=False):
    """Restore the latest Firebase snapshot.

    Automatic (explicit=False): only into an empty/fresh local DB; never
    overwrites meaningful local data. Explicit admin restore: takes a
    pre-restore snapshot generation first, then replaces local rows.
    Never raises; returns a non-secret status dict."""
    own_session = db is None
    if own_session:
        from .database import SessionLocal
        db = SessionLocal()
    try:
        if not backup_enabled():
            return {"ok": False, "skipped": True,
                    "error": "Firestore backup is disabled "
                             "(FIRESTORE_BACKUP_ENABLED=false)"}
        firestore = _client(client)
        if firestore is None or (client is None
                                 and not credentials_configured()):
            return {"ok": False, "skipped": True,
                    "error": "Firebase backup not configured: add "
                             "FIREBASE_SERVICE_ACCOUNT_JSON in Render "
                             "Environment settings (see FIREBASE_DATABASE.md)"}
        if not explicit and has_meaningful_data(db):
            return {"ok": True, "skipped": True,
                    "reason": "local database already has data; "
                              "automatic restore never overwrites it"}
        meta, payload = _fetch_latest(firestore)
        if meta is None:
            return {"ok": True, "skipped": True,
                    "reason": "no Firebase snapshot yet"}
        pre_restore_generation = ""
        if explicit:
            pre = backup_now(db=db, reason="pre-restore", client=firestore,
                             force=True, make_latest=False, allow_empty=True)
            if not pre.get("ok"):
                return {"ok": False,
                        "error": "Pre-restore Firebase snapshot failed, so "
                                 "restore was stopped and local data is "
                                 "untouched: " + str(pre.get("error") or "")}
            pre_restore_generation = pre.get("generation_id") or ""
        apply_snapshot(db, payload, replace=explicit)
        with _lock:
            _state.update({
                "last_restore_at": dt.datetime.now(
                    dt.timezone.utc).isoformat(),
                "last_generation": meta.get("generation_id") or "",
                "last_row_counts": meta.get("row_counts") or {},
                "last_total_rows": int(meta.get("total_rows") or 0),
                "last_checksum": meta.get("checksum") or "",
                "last_error": "",
                "remote_checked_at": time.time(),
                "remote_latest": meta,
            })
        log.info("Firebase database restore complete: generation=%s rows=%s",
                 meta.get("generation_id"), meta.get("total_rows"))
        return {"ok": True, "generation_id": meta.get("generation_id"),
                "total_rows": meta.get("total_rows"),
                "row_counts": meta.get("row_counts") or {},
                "pre_restore_generation": pre_restore_generation}
    except Exception as exc:
        try:
            db.rollback()
        except Exception:
            pass
        message = _safe_error(exc)
        _set_error(message)
        log.warning("Firebase database restore failed; local data "
                    "untouched: %s", message)
        return {"ok": False, "error": message}
    finally:
        if own_session:
            db.close()


def restore_on_startup():
    """Startup hook: restore into a fresh DB before preservation/polling."""
    if not configured():
        return {"ok": False, "skipped": True}
    result = restore_latest(explicit=False)
    if result.get("ok") and not result.get("skipped"):
        log.info("Restored permanent Firebase database snapshot on startup")
    return result


# --------------------------------------------------------------------------
# Status (non-secret, for System Health)
# --------------------------------------------------------------------------
def status(include_remote=True, client=None):
    remote = None
    if include_remote and configured():
        with _lock:
            fresh = time.time() - _state["remote_checked_at"] < 60
            cached = _state["remote_latest"]
        if fresh and cached is not None:
            remote = cached
        else:
            try:
                firestore = _client(client)
                remote = _latest_metadata(firestore) if firestore else None
                with _lock:
                    _state["remote_checked_at"] = time.time()
                    _state["remote_latest"] = remote
            except Exception as exc:
                _set_error(_safe_error(exc))
                remote = cached
    with _lock:
        state = dict(_state)
    generation = state["last_generation"] or (
        (remote or {}).get("generation_id") or "")
    row_counts = state["last_row_counts"] or (
        (remote or {}).get("row_counts") or {})
    total_rows = state["last_total_rows"] or int(
        (remote or {}).get("total_rows") or 0)
    last_backup_at = state["last_backup_at"] or (remote or {}).get("created_at")
    if not backup_enabled():
        setup = "Firestore backup is disabled (FIRESTORE_BACKUP_ENABLED=false)."
    elif not credentials_configured():
        setup = ("Add FIREBASE_SERVICE_ACCOUNT_JSON in Render Environment "
                 "settings (Firebase Console > Project settings > Service "
                 "accounts > Generate new private key). See "
                 "FIREBASE_DATABASE.md.")
    elif not secret_key_ok():
        setup = ("Set a permanent SECRET_KEY in Render Environment settings "
                 "and never change it afterwards.")
    elif not generation:
        setup = ("Firebase backup is configured. Enter data once, then tap "
                 "Backup to Firebase now in System Health.")
    else:
        setup = ""
    return {
        "enabled": backup_enabled(),
        "configured": configured(),
        "credentials_configured": credentials_configured(),
        "project_id": firebase_auth.project_id(),
        "collection": _collection_name(),
        "secret_key_ok": secret_key_ok(),
        "last_backup_at": last_backup_at,
        "last_restore_at": state["last_restore_at"],
        "generation_id": generation,
        "row_counts": row_counts,
        "total_rows": total_rows,
        "last_error": state["last_error"],
        "setup_needed": setup,
    }
