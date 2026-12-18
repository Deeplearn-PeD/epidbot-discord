"""Encryption at rest for linked users' EpidBot API keys.

Fernet (AES-128-CBC + HMAC-SHA256) with the key from ``SECRET_KEY``: tokens
are authenticated, so a tampered database cannot yield a different key, and
each encryption uses a fresh IV, so identical keys store differently.
"""

from cryptography.fernet import Fernet, InvalidToken


class KeyCipher:
    def __init__(self, secret_key: str) -> None:
        self._fernet = Fernet(secret_key.encode())

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode()

    def encrypt(self, plaintext: str) -> bytes:
        return self._fernet.encrypt(plaintext.encode())

    def decrypt(self, token: bytes) -> str:
        try:
            return self._fernet.decrypt(bytes(token)).decode()
        except InvalidToken as e:
            raise ValueError(
                "A stored API key cannot be decrypted with SECRET_KEY; "
                "the key was changed since it was stored"
            ) from e


__all__ = ["KeyCipher"]
