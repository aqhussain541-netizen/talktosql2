import datetime
import hashlib
import secrets
import bcrypt
from jose import jwt, JWTError
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials, APIKeyHeader
from sqlalchemy.orm import Session

from app.config import settings
from app.models import get_db, User, ApiKey, Organization

# auto_error=False on both: neither scheme raises by itself if its credential is
# missing, so get_current_user can accept EITHER a bearer JWT OR an API key and
# only raise 401 if BOTH are absent/invalid.
bearer_scheme = HTTPBearer(auto_error=False)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

API_KEY_PREFIX = "sk_live_"


def hash_password(password: str) -> str:
    # bcrypt has a 72-byte input limit; truncate defensively rather than error.
    return bcrypt.hashpw(password.encode("utf-8")[:72], bcrypt.gensalt()).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return bcrypt.checkpw(plain_password.encode("utf-8")[:72], hashed_password.encode("utf-8"))


def create_access_token(user_id: int, group: str, role: str = "member", organization_id: int | None = None) -> str:
    expire = datetime.datetime.utcnow() + datetime.timedelta(minutes=settings.JWT_EXPIRE_MINUTES)
    payload = {"sub": str(user_id), "group": group, "role": role, "org": organization_id, "exp": expire}
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    except JWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token")


def generate_api_key() -> str:
    return API_KEY_PREFIX + secrets.token_urlsafe(32)


def hash_api_key(raw_key: str) -> str:
    # A raw API key is high-entropy (32 random bytes) and never reused across
    # users, unlike a password — a fast hash (no bcrypt/salt) is fine here and
    # lets lookup-by-hash use a plain indexed equality query.
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _user_from_api_key(raw_key: str, db: Session) -> User:
    key_hash = hash_api_key(raw_key)
    row = db.query(ApiKey).filter(ApiKey.key_hash == key_hash, ApiKey.revoked == False).first()  # noqa: E712
    if not row:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or revoked API key")
    row.last_used_at = datetime.datetime.utcnow()
    db.commit()
    user = db.query(User).get(row.user_id)
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User no longer exists")
    return user


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    api_key: str | None = Depends(api_key_header),
    db: Session = Depends(get_db),
) -> User:
    """
    Use as a route dependency: current_user: User = Depends(get_current_user)

    Accepts EITHER a JWT bearer token (interactive browser session, expires per
    JWT_EXPIRE_MINUTES) OR an `X-API-Key` header (long-lived, for enterprise
    server-to-server integrations — see app/models.py:ApiKey). Bearer token
    wins if a request somehow sends both.
    """
    if credentials:
        payload = decode_access_token(credentials.credentials)
        user = db.query(User).get(int(payload["sub"]))
        if not user:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User no longer exists")
    elif api_key:
        user = _user_from_api_key(api_key, db)
    else:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")

    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This account has been disabled")

    # A suspended organization blocks all of its members immediately, same as a
    # disabled user account. super_admin (platform owner) is never blocked by an
    # org suspension; users with no organization_id are unaffected.
    if user.organization_id is not None and user.role != "super_admin":
        org = db.query(Organization).get(user.organization_id)
        if org is not None and org.is_active is False:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This organization has been suspended")

    return user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    """
    Deprecated alias, kept only so any not-yet-migrated route dependency
    still works during the multi-org rollout — new code should use
    require_org_admin/require_super_admin instead, which are role-based and
    therefore org-scoping-aware (this one is not, and only ever checked the
    literal string "admin", inconsistently with several inline
    group-in-{"admin","superadmin"} checks elsewhere in main.py).
    """
    return require_org_admin(current_user)


def require_org_admin(current_user: User = Depends(get_current_user)) -> User:
    """Use on routes an org_admin (or super_admin) may call — scoped to their own organization by the caller."""
    if current_user.role not in {"org_admin", "super_admin"}:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin access required")
    return current_user


def require_super_admin(current_user: User = Depends(get_current_user)) -> User:
    """Use on routes only the platform owner should be able to call (organization management, cross-org data)."""
    if current_user.role != "super_admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Super admin access required")
    return current_user
