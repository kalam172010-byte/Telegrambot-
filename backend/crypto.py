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


def _keys():
    master = hashlib.sha256(config.SECRET_KEY.encode()).digest()
    enc = hmac.new(master, b"enc", hashlib.sha256).digest()
    mac = hmac.new(master, b"mac", hashlib.sha256).digest()
    return enc, mac


def encrypt(plaintext: str) -> str:
    if not plaintext:
        return ""
    enc_key, mac_key = _keys()
    nonce = os.urandom(16)
    data = plaintext.encode()
    stream = b""
    counter = 0
    while len(stream) < len(data):
        stream += hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    cipher = bytes(a ^ b for a, b in zip(data, stream))
    tag = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    return base64.b64encode(nonce + tag + cipher).decode()


def decrypt(stored: str) -> str:
    if not stored:
        return ""
    enc_key, mac_key = _keys()
    raw = base64.b64decode(stored.encode())
    nonce, tag, cipher = raw[:16], raw[16:48], raw[48:]
    expected = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Secret decryption failed: SECRET_KEY may have changed")
    stream = b""
    counter = 0
    while len(stream) < len(cipher):
        stream += hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(a ^ b for a, b in zip(cipher, stream)).decode()


def mask(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 8:
        return "••••"
    return f"{secret[:4]}••••{secret[-4:]}"
