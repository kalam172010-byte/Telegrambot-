"""Minimal Telegram Bot API client (stdlib urllib, no extra dependency)."""
import json
import urllib.error
import urllib.request


class TelegramError(Exception):
    pass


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
        raise TelegramError(f"Telegram {method} failed: {body[:300]}") from e
    except Exception as e:
        raise TelegramError(f"Telegram {method} failed: {e}") from e
    if not data.get("ok"):
        raise TelegramError(f"Telegram {method} failed: {data}")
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


def send_message(token: str, chat_id, text: str, buttons=None):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    return call(token, "sendMessage", http_timeout=20, **params)
