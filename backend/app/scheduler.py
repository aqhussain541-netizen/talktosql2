"""
Scheduled Reports core — pure logic + fire-time execution, NO FastAPI.

Operational model: an external cron (or the optional in-process loop) hits
POST /internal/run-scheduled periodically; that endpoint calls run_due_reports()
here. Everything runs in UTC (datetime.datetime.utcnow()).

SECURITY — fire under the OWNER, never elevated or stale (see _run_one_report):
the in-process chat_query call bypasses the get_current_user dependency, so this
module re-establishes every check that dependency + the endpoint preamble would
otherwise enforce, AT FIRE TIME rather than create time:
  - owner exists AND owner.is_active (else skipped_disabled_owner)
  - owner's org is_active (else skipped_disabled_owner)
  - connection still owned by the owner (get_owned_connection) AND still
    group-accessible (user_can_access_connection) — else skipped_no_access
Only then is chat_query re-invoked as the owner, reusing the ENTIRE authorize+
execute pipeline (blocked tables/columns, capabilities, row-level filters, cost
estimator, SELECT-only, per-org LLM). Nothing here widens the query surface.

DOUBLE-FIRE GUARD: run_due_reports claims each due report with a portable
compare-and-set UPDATE (advance next_run_at WHERE it's still due) and only
proceeds if exactly one row was updated — so two overlapping ticks or two
workers can never both fire the same report. The claim is committed BEFORE
delivery so a slow/failed delivery can't be re-claimed.

ROBUSTNESS: any exception from a single report (including HTTPException from
chat_query) is caught, recorded on the row + a ScheduledReportRun, and never
propagated — one bad report must not abort the whole tick (mirrors the
_sweep_llm_call_logs / whatsapp "never crash" posture).
"""
import datetime
import logging

from sqlalchemy.orm import Session

from app.models import ScheduledReport, ScheduledReportRun, ChatSession, User, Organization

logger = logging.getLogger("textsql")

# Dedicated, owner-owned chat session these reports run inside — never borrows
# another user's session (same reuse-or-create pattern the whatsapp webhook uses).
SCHEDULED_SESSION_TITLE = "Scheduled Reports"


def _compute_next_run_at(frequency: str, hour: int, minute: int,
                         day_of_week: int | None, after: datetime.datetime) -> datetime.datetime:
    """Return the next UTC fire time strictly after `after`. Pure — unit-tested.

    day_of_week uses Python's weekday() convention (0=Monday .. 6=Sunday) and is
    required for weekly. For daily it's ignored."""
    base = after.replace(second=0, microsecond=0)
    if frequency == "daily":
        candidate = base.replace(hour=hour, minute=minute)
        if candidate <= after:
            candidate += datetime.timedelta(days=1)
        return candidate
    if frequency == "weekly":
        if day_of_week is None:
            raise ValueError("day_of_week is required for a weekly schedule")
        days_ahead = (day_of_week - after.weekday()) % 7
        candidate = base.replace(hour=hour, minute=minute) + datetime.timedelta(days=days_ahead)
        if candidate <= after:
            candidate += datetime.timedelta(days=7)
        return candidate
    raise ValueError(f"Unknown frequency: {frequency!r}")


def run_due_reports(db: Session, now: datetime.datetime) -> dict:
    """Claim and fire every report due at `now` (UTC). Returns a summary dict
    {claimed, delivered, skipped, failed}. Never raises for a single bad report."""
    summary = {"claimed": 0, "delivered": 0, "skipped": 0, "failed": 0}

    candidate_ids = [
        rid
        for (rid,) in db.query(ScheduledReport.id).filter(
            ScheduledReport.is_active.is_(True),
            ScheduledReport.next_run_at.isnot(None),
            ScheduledReport.next_run_at <= now,
        ).all()
    ]

    for rid in candidate_ids:
        report = db.query(ScheduledReport).get(rid)
        if not report:
            continue

        # Portable compare-and-set claim: advance next_run_at ONLY if it's still
        # due. rowcount==1 means we won the claim; anyone else (another tick /
        # worker) that raced us sees rowcount==0 and skips. Committed BEFORE
        # delivery so a slow/failed delivery can't be re-claimed. Uses the ORM
        # update (not raw SQL) so both sides go through SQLAlchemy's own datetime
        # bind processing — consistent on SQLite AND MySQL.
        # _compute_next_run_at is INSIDE the try so a malformed row (e.g. a
        # direct-DB-write weekly report with day_of_week=NULL) can never abort
        # the whole tick — it's logged and skipped like any other bad report.
        try:
            new_next = _compute_next_run_at(
                report.frequency, report.hour, report.minute, report.day_of_week, now
            )
            claimed = db.query(ScheduledReport).filter(
                ScheduledReport.id == rid,
                ScheduledReport.next_run_at <= now,
            ).update(
                {ScheduledReport.next_run_at: new_next, ScheduledReport.last_run_at: now},
                synchronize_session=False,
            )
            db.commit()
        except Exception as e:
            logger.warning("Scheduled report %s claim failed (non-fatal): %s", rid, e)
            try:
                db.rollback()
            except Exception:
                pass
            continue

        if claimed != 1:
            continue  # lost the race — someone else already claimed this report

        summary["claimed"] += 1

        try:
            status = _run_one_report(db, report, now)
        except Exception as e:
            # Defense in depth — _run_one_report already catches everything, but
            # a bug there must still never abort the tick.
            logger.exception("Scheduled report %s crashed the runner (non-fatal): %s", rid, e)
            try:
                db.rollback()
            except Exception:
                pass
            try:
                status = _finish(db, report, now, "error", str(e), 0)
            except Exception:
                try:
                    db.rollback()
                except Exception:
                    pass
                status = "error"

        if status == "ok":
            summary["delivered"] += 1
        elif status and status.startswith("skipped"):
            summary["skipped"] += 1
        else:
            summary["failed"] += 1

    return summary


def _run_one_report(db: Session, report: ScheduledReport, now: datetime.datetime) -> str:
    """Fire a single already-claimed report under its OWNER's identity. Returns a
    status string; records the outcome on the row + a ScheduledReportRun. Never
    re-raises (the caller relies on this)."""
    # Imported lazily to avoid a circular import (main imports this module).
    from app.main import chat_query, ChatQueryIn, user_can_access_connection
    from app.org_scope import get_owned_connection
    from fastapi import HTTPException

    # 1. Owner + org must both be active at FIRE time — this replaces the
    # is_active checks that get_current_user normally does but the in-process
    # call bypasses. A disabled owner / suspended org => never run the query.
    owner = db.query(User).get(report.user_id)
    if not owner or owner.is_active is False:
        return _finish(db, report, now, "skipped_disabled_owner", "Owner missing or disabled", 0)
    if owner.organization_id:
        org = db.query(Organization).get(owner.organization_id)
        if org and org.is_active is False:
            return _finish(db, report, now, "skipped_disabled_owner", "Organization suspended", 0)

    # 2. Connection re-check at FIRE time (not create time): owned by the owner
    # AND still group-accessible. Either failing => skip without executing.
    try:
        get_owned_connection(report.connection_id, owner, db)
    except HTTPException:
        return _finish(db, report, now, "skipped_no_access", "Connection not owned/available", 0)
    if not user_can_access_connection(db, report.connection_id, owner):
        return _finish(db, report, now, "skipped_no_access", "Owner lost access to connection", 0)

    # 3. Reuse-or-create a dedicated owner-owned session (never borrow another
    # user's) and re-invoke the FULL chat pipeline as the owner.
    session = db.query(ChatSession).filter(
        ChatSession.user_id == owner.id,
        ChatSession.connection_id == report.connection_id,
        ChatSession.title == SCHEDULED_SESSION_TITLE,
    ).first()
    if not session:
        session = ChatSession(user_id=owner.id, connection_id=report.connection_id, title=SCHEDULED_SESSION_TITLE)
        db.add(session)
        db.commit()
        db.refresh(session)

    payload = ChatQueryIn(
        connection_id=report.connection_id,
        question=report.question,
        session_id=session.id,
        channel="scheduled",
    )

    try:
        response = chat_query(payload=payload, current_user=owner, db=db)
    except HTTPException as exc:
        # 400 blocked / 403 access / 429 rate-limited / 502 LLM — translate into
        # a recorded status, never let it escape the tick. 429 retries next slot.
        status_code = getattr(exc, "status_code", 0)
        detail = getattr(exc, "detail", str(exc))
        return _finish(db, report, now, "query_failed", f"{status_code}: {detail}", 0)
    except Exception as e:
        return _finish(db, report, now, "query_failed", f"chat_query failed: {e}", 0)

    if response.get("needs_clarification"):
        return _finish(db, report, now, "query_failed", "Question needs clarification", 0)

    columns = response.get("columns") or []
    rows = response.get("rows") or []
    summary_text = response.get("summary")
    row_count = response.get("row_count", len(rows))

    # 4. Deliver per channel. channel="both" delivers to each INDEPENDENTLY — one
    # channel's outage must not suppress the other. Any channel failure =>
    # delivery_failed, never re-raised.
    errors = []
    if report.channel in ("email", "both"):
        try:
            _deliver_email(report, owner, columns, rows, summary_text)
        except Exception as e:
            errors.append(f"email: {e}")
    if report.channel in ("whatsapp", "both"):
        try:
            _deliver_whatsapp(db, report, columns, rows, summary_text)
        except Exception as e:
            errors.append(f"whatsapp: {e}")

    if errors:
        return _finish(db, report, now, "delivery_failed", "; ".join(errors), row_count)
    return _finish(db, report, now, "ok", None, row_count)


def _deliver_email(report: ScheduledReport, owner: User, columns, rows, summary_text) -> None:
    from html import escape as _html_escape
    from app.email_sender import send_email
    from app.report_formatting import to_csv, to_html_table

    to_addr = report.recipient_email or owner.email
    csv_text = to_csv(columns, rows)
    summary_html = f"<p>{_html_escape(str(summary_text))}</p>" if summary_text else ""
    html_body = (
        f"<p><strong>{_html_escape(report.title)}</strong></p>"
        f"<p>{len(rows)} row(s).</p>"
        f"{summary_html}"
        f"{to_html_table(columns, rows)}"
        "<p style=\"color:#888;font-size:12px;\">Sent by QueryFloor Scheduled Reports.</p>"
    )
    send_email(
        to=to_addr,
        subject=f"Scheduled report: {report.title}",
        html_body=html_body,
        csv_attachment=csv_text,
        csv_filename="report.csv",
    )


def _deliver_whatsapp(db: Session, report: ScheduledReport, columns, rows, summary_text) -> None:
    from app.whatsapp_sender import send_whatsapp
    from app.report_formatting import to_whatsapp_summary

    body = f"{report.title}\n" + to_whatsapp_summary(columns, rows, summary_text)
    # Send from THIS report's own organization's dedicated WhatsApp number when
    # one is configured (same number _resolve_whatsapp_connection expects
    # inbound replies on) rather than always the platform-wide default — see
    # send_whatsapp's docstring for why that matters once per-org routing is
    # in use (a reply to the wrong number gets fail-safe rejected, not
    # misrouted, but it does silently never reach this org).
    from_number = None
    if report.organization_id:
        org = db.query(Organization).get(report.organization_id)
        from_number = org.whatsapp_number if org else None
    send_whatsapp(report.recipient_whatsapp, body, from_number=from_number)


def _finish(db: Session, report: ScheduledReport, now: datetime.datetime,
            status: str, error: str | None, row_count: int) -> str:
    """Record the outcome of a fire on the report row + an audit ScheduledReportRun,
    then commit. Returns the status string."""
    report.last_status = status
    report.last_error = error
    report.last_run_at = now
    db.add(report)
    db.add(ScheduledReportRun(
        scheduled_report_id=report.id,
        organization_id=report.organization_id,
        fired_at=now,
        status=status,
        row_count=row_count or 0,
        channel=report.channel,
        error=error,
    ))
    db.commit()
    return status
