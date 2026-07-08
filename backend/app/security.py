from cryptography.fernet import Fernet
from app.config import settings

_fernet = Fernet(settings.ENCRYPTION_KEY.encode())


def encrypt(value: str) -> str:
    """Encrypt a secret (password, API key) before storing it in the app DB."""
    if not value:
        return ""
    return _fernet.encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    """Decrypt a secret that was stored with encrypt()."""
    if not token:
        return ""
    return _fernet.decrypt(token.encode()).decode()


def mask(value: str, keep_last: int = 4) -> str:
    """For displaying in the UI — never show the real secret back to the browser."""
    if not value or len(value) <= keep_last:
        return "••••••••"
    return "•" * 12 + value[-keep_last:]
