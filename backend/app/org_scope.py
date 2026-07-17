"""
Multi-tenancy enforcement helpers. Only two tables carry organization_id
directly (User, Connection) — every other table is scoped by connection_id
and/or user_id, so authorizing a connection or user lookup through the
helpers here is enough to make everything hanging off it org-safe too. See
the "Design principles" section of the multi-org retrofit plan.
"""
from fastapi import HTTPException, status
from sqlalchemy.orm import Query, Session

from app.models import Connection, User


def get_owned_connection(connection_id: int, current_user: User, db: Session) -> Connection:
    """
    Fetch a connection the caller is allowed to touch. Raises 404 (not 403)
    both when the connection doesn't exist AND when it belongs to a
    different organization — never confirm to a caller that an ID belonging
    to another org exists, same IDOR posture used elsewhere in this codebase
    (see tests/test_idor.py).
    """
    connection = db.query(Connection).get(connection_id)
    if not connection:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Connection not found")
    if current_user.role != "super_admin" and connection.organization_id != current_user.organization_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Connection not found")
    return connection


def get_owned_user(user_id: int, current_user: User, db: Session) -> User:
    """Same pattern as get_owned_connection, for endpoints that manage another user's account."""
    user = db.query(User).get(user_id)
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    if current_user.role != "super_admin" and user.organization_id != current_user.organization_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    return user


def org_scoped(query: Query, model, current_user: User, requested_org_id: int | None = None) -> Query:
    """
    Filter a User/Connection query to the caller's organization. super_admin
    gets everything, optionally narrowed to `requested_org_id` (e.g. an
    org-switcher UI) if provided.
    """
    if current_user.role == "super_admin":
        if requested_org_id is not None:
            return query.filter(model.organization_id == requested_org_id)
        return query
    return query.filter(model.organization_id == current_user.organization_id)


def stamp_organization_id(payload_org_id: int | None, current_user: User) -> int:
    """
    Decide which organization_id a newly-created User/Connection should get.
    org_admin and member can never target another org, regardless of what a
    request body claims — only super_admin may set a different org
    explicitly (e.g. creating the first org_admin for a brand-new company).
    """
    if current_user.role == "super_admin" and payload_org_id is not None:
        return payload_org_id
    return current_user.organization_id
