"""Server-side FamGateway client.

The API key is sent only in the X-Api-Key header. It is never placed in a
URL, returned to the frontend, or included in error messages/logs.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://famgateway.in"
CREATE_ORDER_URL = f"{BASE_URL}/api/create-order"
VERIFY_ORDER_URL = f"{BASE_URL}/api/verify-order.php"


class FamGatewayError(Exception):
    """Safe, secret-free error suitable for activity logs/admin display."""


def _request_json(method: str, url: str, api_key: str, payload=None, timeout: int = 20):
    if not api_key:
        raise FamGatewayError("FamGateway API key is not configured")
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"X-Api-Key": api_key, "Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        # Do not echo the provider body: it is unnecessary for the customer and
        # could contain account details. Status is enough for admin review.
        raise FamGatewayError(f"FamGateway request failed with HTTP {exc.code}") from exc
    except Exception as exc:
        raise FamGatewayError(f"FamGateway request could not be completed ({type(exc).__name__})") from exc
    try:
        result = json.loads(body)
    except Exception as exc:
        raise FamGatewayError("FamGateway returned an invalid JSON response") from exc
    if not isinstance(result, dict):
        raise FamGatewayError("FamGateway returned an unexpected response")
    return result


def create_order(api_key: str, amount: float, customer_name: str = "",
                 webhook_url: str = "", redirect_url: str = "") -> dict:
    """Create a FamGateway checkout session and return its ``data`` object."""
    payload = {"amount": round(float(amount), 2)}
    if customer_name:
        payload["customer_name"] = customer_name[:200]
    if webhook_url:
        payload["webhook_url"] = webhook_url
    if redirect_url:
        payload["redirect_url"] = redirect_url
    result = _request_json("POST", CREATE_ORDER_URL, api_key, payload)
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    if str(result.get("status", "")).lower() != "success" or not data.get("order_id"):
        raise FamGatewayError("FamGateway did not create a payment order")
    return data


def verify_order(api_key: str, provider_order_id: str) -> dict:
    """Server-to-server status check. Only the provider order ID is in the URL."""
    query = urllib.parse.urlencode({"order_id": provider_order_id})
    return _request_json("GET", f"{VERIFY_ORDER_URL}?{query}", api_key)
