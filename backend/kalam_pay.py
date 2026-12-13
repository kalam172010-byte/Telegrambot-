"""Server-side Kalam Pay Gateway client (Kalam's own gateway).

Contract from ~/workspace/kalam-pay-gateway/backend/app.py:
- POST {base}/api/create-order, X-Api-Key header only, JSON amount /
  customer_name / webhook_url / redirect_url / note / reference /
  idempotency_key. Flat response: order_id, amount, payable_amount,
  status, payment_url, qr_code_url, upi_intent, expires_at.
- GET {base}/api/orders/{order_id} with X-Api-Key for status.
- Webhook POST JSON event/status/order_id/amount/payable_amount/utr/
  reference with X-KalamPay-Signature: sha256=<HMAC-SHA256 webhook secret>.
Secrets are never placed in URLs, returned, or logged.
"""
import json
import urllib.error
import urllib.parse
import urllib.request


class KalamPayError(Exception):
    """Safe, secret-free error suitable for logs/admin display."""


def _request_json(method, base_url, path, api_key, payload=None, timeout=20,
                  allow_404=False):
    api_key = (api_key or "").strip()
    if not api_key:
        raise KalamPayError("Kalam Pay API key is not configured")
    base = (base_url or "").strip().rstrip("/")
    if not base.startswith("https://"):
        raise KalamPayError("Kalam Pay gateway URL must start with https://")
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"X-Api-Key": api_key, "Accept": "application/json",
               "User-Agent": "KALAM-FF-PANEL/1.0"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers,
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        if allow_404 and exc.code == 404:
            return {"_http_status": 404}
        detail = ""
        try:
            parsed = json.loads(exc.read().decode(errors="replace"))
            if isinstance(parsed, dict):
                detail = str(parsed.get("detail") or parsed.get("message")
                             or parsed.get("error") or "").strip()
        except Exception:
            detail = ""
        detail = detail.replace(api_key, "[hidden]")[:180]
        hint = ""
        if exc.code == 401:
            hint = " Check the Kalam Pay API key in the dashboard."
        elif exc.code == 403:
            hint = " Kalam Pay account is disabled or restricted."
        elif exc.code == 422:
            hint = " Check Kalam Pay UPI ID and auto-verification setup."
        message = f"Kalam Pay request failed with HTTP {exc.code}"
        if detail:
            message += f": {detail}"
        raise KalamPayError(message + hint) from exc
    except Exception as exc:
        raise KalamPayError(
            f"Kalam Pay request could not be completed ({type(exc).__name__})"
        ) from exc
    try:
        result = json.loads(body)
    except Exception as exc:
        raise KalamPayError("Kalam Pay returned an invalid JSON response") from exc
    if not isinstance(result, dict):
        raise KalamPayError("Kalam Pay returned an unexpected response")
    return result


def create_order(base_url, api_key, amount, customer_name="",
                 webhook_url="", redirect_url="", reference="",
                 idempotency_key=""):
    payload = {"amount": round(float(amount), 2)}
    if customer_name:
        payload["customer_name"] = customer_name[:120]
    if webhook_url:
        payload["webhook_url"] = webhook_url
    if redirect_url:
        payload["redirect_url"] = redirect_url
    if reference:
        payload["reference"] = reference[:120]
    if idempotency_key:
        payload["idempotency_key"] = idempotency_key[:200]
    result = _request_json("POST", base_url, "/api/create-order", api_key, payload)
    if not result.get("order_id"):
        raise KalamPayError("Kalam Pay did not create a payment order")
    return result


def get_order(base_url, api_key, provider_order_id):
    quoted = urllib.parse.quote(str(provider_order_id), safe="")
    return _request_json("GET", base_url, f"/api/orders/{quoted}", api_key)


def test_connection(base_url, api_key):
    """Safe non-payment check: a missing order (404) proves the gateway is
    reachable and the API key was accepted (auth runs before lookup)."""
    result = _request_json(
        "GET", base_url, "/api/orders/ord_connection_test", api_key,
        allow_404=True)
    return result.get("_http_status") == 404
