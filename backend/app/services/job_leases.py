"""Conditional outbox claims and publication fences for the workspace transaction."""

import re
import secrets
import time

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.models import OutboxJob

LEASE_SECONDS = 180
_LEASE = re.compile(r"run:(\d{10}):[0-9a-f]{9}")


def lease_active(lease: str) -> bool:
    parsed = _LEASE.fullmatch(lease)
    return bool(parsed and int(parsed[1]) > int(time.time()))


def claim_next(db: Session, tasks: tuple[str, ...]) -> tuple[str, str, str, dict] | None:
    now = int(time.time())
    # Include old deadline-only statuses and new fenced tokens at the same expiry.
    statement = (
        select(OutboxJob.id, OutboxJob.task_name, OutboxJob.status, OutboxJob.payload)
        .where(
            OutboxJob.task_name.in_(tasks),
            or_(
                OutboxJob.status == "queued",
                and_(OutboxJob.status.like("run:%"), OutboxJob.status <= f"run:{now:010d}:~"),
            ),
        )
        .order_by(OutboxJob.created_at, OutboxJob.id)
        .limit(1)
    )
    if db.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    candidate = db.execute(statement).first()
    if candidate is None:
        return None
    job_id, task_name, prior, payload = candidate
    lease = f"run:{now + LEASE_SECONDS:010d}:{secrets.token_hex(5)[:9]}"
    changed = db.execute(
        update(OutboxJob)
        .where(OutboxJob.id == job_id, OutboxJob.status == prior)
        .values(status=lease)
    )
    if changed.rowcount != 1:
        return None
    return job_id, task_name, lease, payload


def lock_job(db: Session, job_id: str, lease: str) -> OutboxJob | None:
    """Serialize a final write with reclaim, before touching related records."""
    if not lease_active(lease):
        return None
    changed = db.execute(
        update(OutboxJob)
        .where(OutboxJob.id == job_id, OutboxJob.status == lease)
        .values(status=OutboxJob.status)
    )
    if changed.rowcount != 1 or not lease_active(lease):
        return None
    return db.get(OutboxJob, job_id, populate_existing=True)
