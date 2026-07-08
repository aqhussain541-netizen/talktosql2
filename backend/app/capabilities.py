from sqlalchemy.orm import Session
from app.models import RoleCapability, UserCapabilityOverride, User


def get_capability(db: Session, connection_id: int, group: str, table_name: str) -> RoleCapability:
    """
    Returns the capability row for this connection+group+table, or sensible
    defaults (everything allowed) if the admin hasn't configured this
    role/table combination yet — capabilities are opt-in restrictions, not an
    opt-in allowlist that would silently break unconfigured roles.
    """
    cap = db.query(RoleCapability).filter(
        RoleCapability.connection_id == connection_id,
        RoleCapability.group == group,
        RoleCapability.table_name == table_name,
    ).first()
    if cap:
        return cap
    return RoleCapability(
        connection_id=connection_id, group=group, table_name=table_name,
        can_view_reports=True, can_bulk_list=True, can_export=True,
    )


def get_all_capabilities_for_group(db: Session, connection_id: int, group: str) -> list[RoleCapability]:
    """Returns every table-specific capability row configured for this role, used to
    check a generated query against each table it actually references."""
    return db.query(RoleCapability).filter(
        RoleCapability.connection_id == connection_id,
        RoleCapability.group == group,
    ).all()


def get_effective_capabilities(db: Session, connection_id: int, user: User) -> dict:
    """
    Merges group-level (role) capabilities with any per-user overrides, and
    returns {table_name: {"can_view_reports": bool, "can_bulk_list": bool, "can_export": bool}}.

    Precedence: a user-specific override always wins over the group default,
    but only for the individual fields that were actually set on the override
    (unset/None fields fall back to whatever the role says) — so an admin can
    give one HR employee extra report access without having to redefine their
    entire permission set from scratch.
    """
    merged: dict = {}

    for cap in get_all_capabilities_for_group(db, connection_id, user.group):
        merged[cap.table_name] = {
            "can_view_reports": cap.can_view_reports,
            "can_bulk_list": cap.can_bulk_list,
            "can_export": cap.can_export,
            "max_rows": cap.max_rows,
        }

    overrides = db.query(UserCapabilityOverride).filter(
        UserCapabilityOverride.connection_id == connection_id,
        UserCapabilityOverride.user_id == user.id,
    ).all()

    for o in overrides:
        entry = merged.setdefault(o.table_name, {"can_view_reports": True, "can_bulk_list": True, "can_export": True, "max_rows": None})
        if o.can_view_reports is not None:
            entry["can_view_reports"] = o.can_view_reports
        if o.can_bulk_list is not None:
            entry["can_bulk_list"] = o.can_bulk_list
        if o.can_export is not None:
            entry["can_export"] = o.can_export

    return merged

