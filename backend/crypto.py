"""Encrypt secrets at rest with a key derived from SECRET_KEY (stdlib only).

Construction: random nonce + HMAC-SHA256 keystream (counter mode), encrypt-then-MAC.
Stored format: base64(nonce | tag | ciphertext). Secrets are never returned to
the frontend; only masked previews are.
"""
import base64
import hashlib
import hmac
import os

from . import config


def _keys_for(secret_key: str):
    master = hashlib.sha256((secret_key or "").encode()).digest()
    enc = hmac.new(master, b"enc", hashlib.sha256).digest()
    mac = hmac.new(master, b"mac", hashlib.sha256).digest()
    return enc, mac


def _keys():
    return _keys_for(config.SECRET_KEY)


def old_secret_keys() -> list[str]:
    raw = os.environ.get("OLD_SECRET_KEYS", "") or getattr(config, "OLD_SECRET_KEYS", "")
    values = []
    for part in str(raw).replace(chr(92) + "n", chr(10)).splitlines():
        for item in part.split(","):
            item = item.strip()
            if item and item != config.SECRET_KEY and item not in values:
                values.append(item)
    return values


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    stream = b""
    counter = 0
    while len(stream) < length:
        stream += hmac.new(
            enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    return stream


def encrypt_bytes(data: bytes) -> str:
    """Encrypt raw bytes; returns base64(nonce | tag | ciphertext)."""
    enc_key, mac_key = _keys()
    nonce = os.urandom(16)
    cipher = bytes(a ^ b for a, b in zip(data, _keystream(enc_key, nonce, len(data))))
    tag = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    return base64.b64encode(nonce + tag + cipher).decode()


def encrypt(plaintext: str) -> str:
    if not plaintext:
        return ""
    return encrypt_bytes(plaintext.encode())


def _decrypt_bytes_with_key(stored: str, secret_key: str) -> bytes:
    enc_key, mac_key = _keys_for(secret_key)
    raw = base64.b64decode(stored.encode(), validate=True)
    if len(raw) < 48:
        raise ValueError("Secret decryption failed")
    nonce, tag, cipher = raw[:16], raw[16:48], raw[48:]
    expected = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Secret decryption failed: SECRET_KEY may have changed")
    return bytes(a ^ b for a, b in zip(cipher, _keystream(enc_key, nonce, len(cipher))))


def decrypt_bytes_with_info(stored: str) -> tuple[bytes, bool]:
    """Return (plaintext bytes, used_old_key). Never logs secret values."""
    if not stored:
        return b"", False
    try:
        return _decrypt_bytes_with_key(stored, config.SECRET_KEY), False
    except Exception:
        pass
    for old_key in old_secret_keys():
        try:
            return _decrypt_bytes_with_key(stored, old_key), True
        except Exception:
            continue
    raise ValueError(
        "Secret decryption failed: SECRET_KEY may have changed; "
        "set OLD_SECRET_KEYS to the previous value to recover")


def decrypt_bytes(stored: str) -> bytes:
    return decrypt_bytes_with_info(stored)[0]


def _decrypt_with_key(stored: str, secret_key: str) -> str:
    return _decrypt_bytes_with_key(stored, secret_key).decode()


def decrypt_with_info(stored: str) -> tuple[str, bool]:
    """Return (plaintext, used_old_key). Never logs secret values."""
    if not stored:
        return "", False
    try:
        return _decrypt_with_key(stored, config.SECRET_KEY), False
    except Exception:
        pass
    for old_key in old_secret_keys():
        try:
            return _decrypt_with_key(stored, old_key), True
        except Exception:
            continue
    raise ValueError(
        "Secret decryption failed: SECRET_KEY may have changed; "
        "set OLD_SECRET_KEYS to the previous value to recover")


def decrypt(stored: str) -> str:
    return decrypt_with_info(stored)[0]


def decrypt_or_empty(stored: str) -> str:
    try:
        return decrypt(stored)
    except Exception:
        return ""

def mask(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 8:
        return "••••"
    return f"{secret[:4]}••••{secret[-4:]}"
