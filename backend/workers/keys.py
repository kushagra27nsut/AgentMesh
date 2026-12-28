"""Ed25519 key helpers used by demo seeding and standalone worker setups.

Private keys in this project are synthetic test/demo keys. Production agents
generate and hold their own keys; the server only ever sees public keys.
"""

from __future__ import annotations

import base64
import binascii
import hashlib

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def generate_private_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def public_key_b64(private_key: Ed25519PrivateKey) -> str:
    """Standard padded base64 of the raw 32-byte Ed25519 public key."""
    raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(raw).decode("ascii")


def fingerprint_public_key(public_key: str) -> str:
    """SHA-256 hex of the raw public key bytes (same definition as the server)."""
    raw = base64.b64decode(public_key.encode("ascii"), validate=True)
    return hashlib.sha256(raw).hexdigest()


def encode_private_key_b64(private_key: Ed25519PrivateKey) -> str:
    """Encode a raw Ed25519 private key as base64 for the local demo manifest."""
    raw = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return base64.b64encode(raw).decode("ascii")


def load_private_key_b64(encoded: str) -> Ed25519PrivateKey:
    """Load a raw Ed25519 private key from the base64 demo manifest format."""
    try:
        raw = base64.b64decode(encoded.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise ValueError("private_key_b64 must be valid base64") from exc
    if len(raw) != 32:
        raise ValueError("private_key_b64 must decode to exactly 32 raw bytes")
    return Ed25519PrivateKey.from_private_bytes(raw)
