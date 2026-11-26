import os
import base64
import hashlib
from cryptography.fernet import Fernet, InvalidToken


def _get_fernet() -> Fernet:
    raw_key = os.environ.get("MASTER_ENCRYPTION_KEY", "")
    if not raw_key:
        raise RuntimeError("MASTER_ENCRYPTION_KEY is not set")
    digest = hashlib.sha256(raw_key.encode("utf-8")).digest()
    fernet_key = base64.urlsafe_b64encode(digest)
    return Fernet(fernet_key)


def encrypt_secret(plain_text: str) -> str:
    if not plain_text:
        return ""
    return _get_fernet().encrypt(plain_text.encode("utf-8")).decode("utf-8")


def decrypt_secret(cipher_text: str) -> str:
    if not cipher_text:
        return ""
    try:
        return _get_fernet().decrypt(cipher_text.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        return ""


def mask_secret(plain_text: str) -> str:
    """Mask sensitive secrets for safe UI display without leaking plaintext."""
    if not plain_text:
        return ""
    s = plain_text.strip()
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}{'*' * min(12, len(s) - 8)}{s[-4:]}"
