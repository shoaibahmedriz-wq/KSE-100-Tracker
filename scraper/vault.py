"""Password-protected storage for market data (prices, technicals).

The repository and website are public, so PSX market data is only ever stored encrypted:
AES-256-GCM with a key derived from the owner's password (PBKDF2-SHA256). The website
decrypts it in the browser after the owner types the password; nobody else can read it.
"""
from __future__ import annotations

import base64
import gzip
import json
import os

ITERATIONS = 310_000


def _key(password: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITERATIONS).derive(password.encode("utf-8"))


_KEYS = {}


def seal(obj, password: str) -> str:
    """JSON-serialisable object -> encrypted JSON text. One salt (and so one derived key) per running process:
    the slow key derivation is done once, here and in the browser, instead of for every live update.
    Each message still gets its own random IV, as AES-GCM requires."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if password not in _KEYS:
        salt = os.urandom(16)
        _KEYS[password] = (salt, _key(password, salt))
    salt, key = _KEYS[password]
    iv = os.urandom(12)
    plain = gzip.compress(json.dumps(obj, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8"), 6)
    ct = AESGCM(key).encrypt(iv, plain, None)
    b64 = lambda b: base64.b64encode(b).decode("ascii")
    return json.dumps({"v": 1, "kdf": "PBKDF2-SHA256", "iter": ITERATIONS, "salt": b64(salt), "iv": b64(iv),
                       "data": b64(ct)})


def open_sealed(text: str, password: str):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    box = json.loads(text)
    d = base64.b64decode
    plain = AESGCM(_key(password, d(box["salt"]))).decrypt(d(box["iv"]), d(box["data"]), None)
    return json.loads(gzip.decompress(plain).decode("utf-8"))
