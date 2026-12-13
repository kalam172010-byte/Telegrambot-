"""Server-side BantiBhaiya supplier client.

Only the request shape supplied by the shop owner is implemented:
form-encoded POST with ``api_key`` in the body and ``x-master-key`` as a
header. Credentials come from encrypted dashboard settings, are never logged,
and TLS certificate/hostname verification is always enabled.

No public response documentation was available when this was built, so
response parsing is deliberately conservative. A key is accepted only from a
recognised JSON key field. Anything ambiguous raises an "unknown" error so
the caller can stop, avoid an automatic retry, and ask the admin to check the
supplier panel (the purchase may already have happened).
"""
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

ENDPOINT = "https://bantibhaiya.to/api/reseller_v1.php"
# Only these supplier endpoints may ever be configured/called.
ALLOWED_ENDPOINTS = (
    "https://adminpanels.to/api/reseller_v1.php",
    "https://bantibhaiya.to/api/reseller_v1.php",
)


def validate_endpoint(endpoint: str) -> str:
    value = (endpoint or "").strip()
    if value not in ALLOWED_ENDPOINTS:
        raise ValueError(
            "Supplier endpoint must be one of: " + ", ".join(ALLOWED_ENDPOINTS))
    return value


def check_endpoint_reachable(endpoint: str, opener=None, timeout: int = 10) -> dict:
    """TLS reachability check for an allowlisted host. Sends NO credentials
    and buys nothing; any HTTP response (even 404) proves TLS+host reach.
    Auth is only verified on the first real order."""
    endpoint = validate_endpoint(endpoint)
    host = urllib.parse.urlparse(endpoint).hostname
    request = urllib.request.Request(
        f"https://{host}/", headers={"User-Agent": USER_AGENT}, method="GET")
    context = ssl.create_default_context()  # cert + hostname verification on
    open_url = opener or urllib.request.urlopen
    try:
        with open_url(request, timeout=timeout, context=context) as response:
            status = getattr(response, "status", 200)
        return {"reachable": True, "host": host, "http_status": status}
    except urllib.error.HTTPError as exc:
        return {"reachable": True, "host": host, "http_status": exc.code}
    except Exception as exc:
        return {"reachable": False, "host": host,
                "error": f"Could not reach supplier host ({type(exc).__name__})"}
USER_AGENT = "TelegramBotManagementSystem/1.0"
TIMEOUT_SECONDS = 20
MAX_RESPONSE_BYTES = 1_000_000


class SupplierError(Exception):
    """Base class with a safe, secret-free admin-facing message."""


class SupplierDefiniteError(SupplierError):
    """Supplier clearly rejected the purchase; no key was bought."""


class SupplierUnknownError(SupplierError):
    """Outcome is unknown/ambiguous; never auto-retry the buy."""


_KEY_FIELDS = {
    "key", "license_key", "licence_key", "activation_key", "product_key",
    "serial_key", "key_value", "licensekey", "activationkey",
}
_KEY_LIST_FIELDS = {
    "keys", "license_keys", "licence_keys", "activation_keys",
    "product_keys", "serial_keys", "key_values",
}
_CONTAINER_FIELDS = {"data", "result", "order", "purchase", "item", "details"}
_REFERENCE_FIELDS = (
    "order_id", "transaction_id", "reference", "reference_id",
    "invoice_id", "purchase_id", "id",
)
_COST_FIELDS = ("cost", "charged", "charge", "price", "amount", "total")
_BALANCE_FIELDS = ("balance", "remaining_balance", "wallet_balance", "new_balance")
_ERROR_WORDS = (
    "insufficient", "balance", "invalid", "unauthorized", "unauthorised",
    "authentication", "auth", "not found", "out of stock", "unavailable",
    "failed", "failure", "error", "denied", "expired",
)


def _clean_secret_text(text, secrets=()):
    cleaned = str(text or "")
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(str(secret), "[redacted]")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:300]


def _valid_key(value):
    if not isinstance(value, str):
        return ""
    key = value.strip()
    if len(key) < 4 or len(key) > 500:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        return ""
    lowered = key.lower()
    if lowered in {"success", "successful", "failed", "failure", "error", "ok", "true", "false"}:
        return ""
    if lowered.startswith(("http://", "https://")):
        return ""
    # A sentence is not treated as a key. Real keys may contain separators,
    # but recognised key fields containing several words are too ambiguous.
    if len(key.split()) > 2:
        return ""
    return key


def _collect_keys(node, found, depth=0):
    if depth > 5:
        return
    if isinstance(node, dict):
        for raw_name, value in node.items():
            name = str(raw_name).strip().lower()
            if name in _KEY_FIELDS:
                key = _valid_key(value)
                if key:
                    found.append(key)
                elif isinstance(value, (dict, list)):
                    _collect_keys(value, found, depth + 1)
            elif name in _KEY_LIST_FIELDS:
                if isinstance(value, list):
                    for item in value:
                        key = _valid_key(item)
                        if key:
                            found.append(key)
                        elif isinstance(item, dict):
                            _collect_keys(item, found, depth + 1)
                else:
                    key = _valid_key(value)
                    if key:
                        found.append(key)
            elif name in _CONTAINER_FIELDS and isinstance(value, (dict, list)):
                _collect_keys(value, found, depth + 1)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, dict):
                _collect_keys(item, found, depth + 1)


def _find_field(node, names, depth=0):
    if depth > 5:
        return None
    if isinstance(node, dict):
        lowered = {str(k).strip().lower(): v for k, v in node.items()}
        for name in names:
            if name in lowered and lowered[name] not in (None, ""):
                return lowered[name]
        for name in _CONTAINER_FIELDS:
            if name in lowered:
                found = _find_field(lowered[name], names, depth + 1)
                if found is not None:
                    return found
    elif isinstance(node, list):
        for item in node:
            found = _find_field(item, names, depth + 1)
            if found is not None:
                return found
    return None


def _number(value):
    try:
        return float(str(value).replace(",", "").replace("₹", "").strip())
    except (TypeError, ValueError):
        return None


def _status_and_message(payload):
    status = _find_field(payload, ("status", "success", "result_status"))
    message = _find_field(payload, ("message", "msg", "error", "error_message", "detail"))
    return status, message


def _is_explicit_failure(status, message):
    if status is False:
        return True
    status_text = str(status or "").strip().lower()
    if status_text in {"false", "error", "failed", "failure", "fail", "denied", "rejected"}:
        return True
    # A message by itself is not proof of failure on a success response, but
    # recognised error wording with no key is handled by the caller.
    return False


def _is_explicit_success(status):
    if status is True:
        return True
    return str(status or "").strip().lower() in {
        "true", "success", "successful", "ok", "completed", "complete", "done",
    }


def parse_buy_response(body: bytes, secrets=()):
    """Parse a supplier response into exactly one key or raise safely."""
    try:
        text = body.decode("utf-8", errors="strict")
    except Exception as exc:
        raise SupplierUnknownError(
            "Supplier returned a non-text response; check the supplier panel before retrying"
        ) from exc
    try:
        payload = json.loads(text)
    except Exception as exc:
        raise SupplierUnknownError(
            "Supplier returned an unrecognised response; check the supplier panel before retrying"
        ) from exc
    if not isinstance(payload, (dict, list)):
        raise SupplierUnknownError(
            "Supplier returned an unrecognised response; check the supplier panel before retrying"
        )

    found = []
    _collect_keys(payload, found)
    unique_keys = list(dict.fromkeys(found))
    status, message = _status_and_message(payload)
    # Redact credentials and any recognised key value if the supplier echoes
    # them in a message; messages may be shown to admin/logged.
    safe_message = _clean_secret_text(message, tuple(secrets) + tuple(unique_keys))
    explicit_failure = _is_explicit_failure(status, message)

    if explicit_failure:
        detail = f": {safe_message}" if safe_message else ""
        raise SupplierDefiniteError(f"Supplier rejected the purchase{detail}")
    if len(unique_keys) > 1:
        raise SupplierUnknownError(
            "Supplier returned multiple possible keys; check the supplier panel before retrying"
        )
    if len(unique_keys) == 1:
        # A recognised key field in a JSON object is enough even if this
        # undocumented API omits a status field, provided it did not also
        # explicitly report failure (handled above).
        reference = _find_field(payload, _REFERENCE_FIELDS)
        cost = _number(_find_field(payload, _COST_FIELDS))
        balance = _number(_find_field(payload, _BALANCE_FIELDS))
        metadata = {
            "status": _clean_secret_text(status, secrets) if status is not None else "",
            "message": safe_message,
            "reference": _clean_secret_text(reference, secrets),
            "cost": cost,
            "balance": balance,
            "response_fields": sorted(str(k) for k in payload.keys())[:30]
            if isinstance(payload, dict) else ["list"],
        }
        return {
            "key": unique_keys[0],
            "reference": metadata["reference"],
            "cost": cost,
            "balance": balance,
            "metadata": metadata,
        }

    # No recognised key. A clear error message is a definite rejection;
    # anything else might mean a purchase happened in an unknown format.
    message_lower = safe_message.lower()
    if safe_message and any(word in message_lower for word in _ERROR_WORDS):
        raise SupplierDefiniteError(f"Supplier rejected the purchase: {safe_message}")
    if _is_explicit_success(status):
        raise SupplierUnknownError(
            "Supplier reported success but no recognised key field was found; "
            "check the supplier panel before retrying"
        )
    raise SupplierUnknownError(
        "Supplier returned an unrecognised response; check the supplier panel before retrying"
    )


def buy_one(api_key: str, master_key: str = "", product_id: str = "",
            duration: str = "", opener=None, timeout: int = TIMEOUT_SECONDS,
            endpoint: str | None = None):
    """Buy exactly one supplier key. Never retries internally.

    API key is required; the master key is optional and its header is sent
    only when present. Endpoint must be on the allowlist.
    """
    if not api_key:
        raise SupplierDefiniteError("Supplier API key is not configured")
    if not str(product_id or "").strip() or not str(duration or "").strip():
        raise SupplierDefiniteError("Supplier product mapping is incomplete")
    try:
        endpoint = validate_endpoint(endpoint or ENDPOINT)
    except ValueError as exc:
        raise SupplierDefiniteError(str(exc)) from exc

    form = urllib.parse.urlencode({
        "api_key": api_key,
        "action": "buy",
        "product_id": str(product_id).strip(),
        "duration": str(duration).strip(),
        "quantity": "1",
    }).encode()
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if master_key:
        headers["x-master-key"] = master_key
    request = urllib.request.Request(
        endpoint,
        data=form,
        headers=headers,
        method="POST",
    )
    # Explicit default context: certificate and hostname verification on.
    context = ssl.create_default_context()
    open_url = opener or urllib.request.urlopen
    try:
        with open_url(request, timeout=timeout, context=context) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(MAX_RESPONSE_BYTES + 1)
        except Exception:
            body = b""
        # A recognised JSON error on a client-error status is definite.
        # Server/rate-limit/timeout statuses are unknown because the buy may
        # have been processed before the response failed.
        if exc.code in (400, 401, 403, 404, 409, 422) and body:
            try:
                return parse_buy_response(body, secrets=(api_key, master_key))
            except SupplierDefiniteError:
                raise
            except SupplierUnknownError:
                pass
        if exc.code in (400, 401, 403, 404, 409, 422):
            raise SupplierDefiniteError(
                f"Supplier rejected the purchase with HTTP {exc.code}"
            ) from exc
        raise SupplierUnknownError(
            f"Supplier purchase outcome is unknown after HTTP {exc.code}; "
            "check the supplier panel before retrying"
        ) from exc
    except Exception as exc:
        # Timeout/DNS/TLS/connection errors: do not claim nothing happened.
        raise SupplierUnknownError(
            "Supplier purchase outcome is unknown after a network error "
            f"({type(exc).__name__}); check the supplier panel before retrying"
        ) from exc

    if len(body) > MAX_RESPONSE_BYTES:
        raise SupplierUnknownError(
            "Supplier returned an oversized response; check the supplier panel before retrying"
        )
    return parse_buy_response(body, secrets=(api_key, master_key))
