"""Minimal Telegram Bot API client (stdlib urllib, no extra dependency)."""
import json
import urllib.error
import urllib.request


class TelegramError(Exception):
    pass


def call(token: str, method: str, timeout: int = 65, **params):
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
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
    return call(token, "getMe", timeout=15)


def send_message(token: str, chat_id, text: str, buttons=None):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    return call(token, "sendMessage", timeout=20, **params)
