"""
End-to-end encryption for LAN Messenger.

* Each device has its own X25519 key pair, created on first run and kept on the device.
* Two devices derive a shared 256-bit key (X25519 + HKDF-SHA256). Only those two
  devices can compute it; nothing secret ever travels over the Wi-Fi.
* Every message / photo is sealed with AES-256-GCM and a fresh random nonce, so it can't
  be read or changed in transit (any change makes decryption fail).
* A "safety code" made from both public keys lets the users check, once, that they are
  really talking to each other and not to someone in the middle.
"""

import base64
import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

NONCE_LEN = 12


def b64e(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def b64d(s: str) -> bytes:
    return base64.b64decode(s.encode("ascii"), validate=True)


class Identity:
    """This device's long-term key pair."""

    def __init__(self, private_b64: str | None = None):
        if private_b64:
            self._priv = X25519PrivateKey.from_private_bytes(b64d(private_b64))
        else:
            self._priv = X25519PrivateKey.generate()
        self.public_raw = self._priv.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.public_b64 = b64e(self.public_raw)
        self._cache: dict[str, AESGCM] = {}

    def private_b64(self) -> str:
        return b64e(self._priv.private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()))

    def cipher_for(self, their_pub_b64: str) -> AESGCM:
        """AES-256-GCM cipher keyed with the secret shared with that device."""
        c = self._cache.get(their_pub_b64)
        if c is None:
            their_raw = b64d(their_pub_b64)
            if len(their_raw) != 32:
                raise ValueError("bad public key")
            secret = self._priv.exchange(X25519PublicKey.from_public_bytes(their_raw))
            if secret == bytes(32):
                raise ValueError("bad public key")
            a, b = sorted([self.public_raw, their_raw])
            key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"lan-messenger v2",
                       info=b"msg-key" + a + b).derive(secret)
            c = self._cache[their_pub_b64] = AESGCM(key)
        return c


def seal(cipher: AESGCM, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_LEN)
    return nonce + cipher.encrypt(nonce, plaintext, aad)


def open_sealed(cipher: AESGCM, blob: bytes, aad: bytes) -> bytes | None:
    if len(blob) < NONCE_LEN + 16:
        return None
    try:
        return cipher.decrypt(blob[:NONCE_LEN], blob[NONCE_LEN:], aad)
    except InvalidTag:
        return None


def safety_code(pub_a_b64: str, pub_b_b64: str) -> str:
    """Same 12-digit code on both devices, e.g. '4821 0937 5512'."""
    a, b = sorted([b64d(pub_a_b64), b64d(pub_b_b64)])
    n = int.from_bytes(hashlib.sha256(b"lan-messenger safety" + a + b).digest()[:8], "big")
    d = f"{n % 10**12:012d}"
    return f"{d[0:4]} {d[4:8]} {d[8:12]}"
