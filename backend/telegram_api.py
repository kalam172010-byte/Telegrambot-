"""Minimal Telegram Bot API client (stdlib urllib, no extra dependency)."""
import json
import uuid
import urllib.error
import urllib.request


class TelegramError(Exception):
    pass


def _safe(token, value):
    """Error text must never echo the bot token (it is in the request URL,
    so transport errors can otherwise leak it into logs/last_error)."""
    text = str(value)
    if token:
        text = text.replace(str(token), "[redacted]")
    return text


def call(token: str, method: str, http_timeout: int = 65, **params):
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=http_timeout) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        raise TelegramError(_safe(token, f"Telegram {method} failed: {body[:300]}")) from e
    except Exception as e:
        raise TelegramError(_safe(token, f"Telegram {method} failed: {e}")) from e
    if not data.get("ok"):
        raise TelegramError(_safe(token, f"Telegram {method} failed: {data}"))
    return data.get("result")


def get_me(token: str):
    return call(token, "getMe", http_timeout=15)


def delete_webhook(token: str):
    """Switch Telegram from webhook delivery to this worker's long polling."""
    return call(token, "deleteWebhook", http_timeout=15, drop_pending_updates=False)


def get_updates(token: str, offset: int = 0):
    # Telegram's timeout is the long-poll wait; the HTTP timeout must be longer.
    params = {
        "offset": offset,
        "limit": 100,
        "timeout": 50,
        "allowed_updates": ["message", "callback_query"],
    }
    return call(token, "getUpdates", http_timeout=60, **params)


def _button_style(button, index):
    """Telegram coloured inline buttons: primary=blue, success=green,
    danger=red. Colour every button so the menu does not look plain."""
    text = str(button.get("text", "")).lower()
    data = str(button.get("callback_data", "")).lower()
    haystack = f"{text} {data}"
    if any(word in haystack for word in (
            "cancel", "delete", "remove", "reject", "ban", "danger", "🗑", "❌")):
        return "danger"
    if any(word in haystack for word in (
            "shop", "store", "buy", "pay", "paid", "add balance", "deposit",
            "confirm", "approve", "lucky", "reseller", "upgrade", "✅", "💰",
            "🛍", "⭐", "🍀")):
        return "success"
    if any(word in haystack for word in (
            "menu", "back", "profile", "history", "language", "support",
            "update", "how to", "referral", "admin", "🏠", "⬅", "👤", "📜",
            "🌐", "💬", "🔄", "❓", "👥", "🛠")):
        return "primary"
    # Product/plan/device/custom buttons: alternate blue/green for colour.
    return "primary" if index % 2 == 0 else "success"


def coloured_buttons(buttons):
    if not buttons:
        return buttons
    coloured = []
    index = 0
    for row in buttons:
        new_row = []
        for button in row:
            item = dict(button)
            item.setdefault("style", _button_style(item, index))
            new_row.append(item)
            index += 1
        coloured.append(new_row)
    return coloured


def _without_styles(buttons):
    return [[{k: v for k, v in button.items() if k != "style"}
             for button in row] for row in buttons or []]


def _call_with_coloured_buttons(token, method, params, buttons):
    if buttons:
        params = dict(params)
        params["reply_markup"] = {"inline_keyboard": coloured_buttons(buttons)}
    try:
        return call(token, method, http_timeout=20, **params)
    except TelegramError as exc:
        # Very old Telegram clients/API edge cases must not lose the message:
        # retry once without colour if Telegram rejects the style field.
        if buttons and ("style" in str(exc).lower() or "button" in str(exc).lower()):
            params["reply_markup"] = {"inline_keyboard": _without_styles(buttons)}
            return call(token, method, http_timeout=20, **params)
        raise


def send_message(token: str, chat_id, text: str, buttons=None):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    return _call_with_coloured_buttons(token, "sendMessage", params, buttons)


def edit_message_text(token: str, chat_id, message_id, text: str, buttons=None):
    params = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": "HTML",
    }
    return _call_with_coloured_buttons(token, "editMessageText", params, buttons)


def send_photo(token: str, chat_id, photo_url: str, caption: str = "", buttons=None):
    params = {
        "chat_id": chat_id,
        "photo": photo_url,
        "caption": caption,
        "parse_mode": "HTML",
    }
    return _call_with_coloured_buttons(token, "sendPhoto", params, buttons)


def send_photo_bytes(token: str, chat_id, photo_bytes: bytes,
                     caption: str = "", buttons=None,
                     filename: str = "payment-qr.png"):
    """Upload a generated QR PNG directly to Telegram (multipart)."""
    boundary = f"----Muse{uuid.uuid4().hex}"
    fields = {
        "chat_id": str(chat_id),
        "caption": caption,
        "parse_mode": "HTML",
    }
    if buttons:
        fields["reply_markup"] = json.dumps(
            {"inline_keyboard": coloured_buttons(buttons)})
    body = b""
    for name, value in fields.items():
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n"
        ).encode()
    body += (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="photo"; filename="{filename}"\r\n'
        "Content-Type: image/png\r\n\r\n"
    ).encode() + photo_bytes + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendPhoto",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body_text = e.read().decode(errors="replace")
        raise TelegramError(_safe(token, f"Telegram sendPhoto failed: {body_text[:300]}")) from e
    except Exception as e:
        raise TelegramError(_safe(token, f"Telegram sendPhoto failed: {e}")) from e
    if not data.get("ok"):
        raise TelegramError(_safe(token, f"Telegram sendPhoto failed: {data}"))
    return data.get("result")
