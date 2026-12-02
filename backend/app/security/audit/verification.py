import re

from app.security.audit.schema import GENESIS, HEX, REGISTRY, Event
from app.security.audit.storage import canonical, event_digest


class IntegrityError(ValueError):
    """An audit stream does not match its declared history."""


def verify_stream(
    execute,
    stream: str,
    *,
    after: int = 0,
    predecessor: str = GENESIS,
    through: int | None = None,
    expected_head: tuple[int, str] | None = None,
) -> dict:
    if stream not in {"account", "workspace"}:
        raise IntegrityError("Unknown stream.")
    if after < 0 or (after == 0 and predecessor != GENESIS) or not re.fullmatch(HEX, predecessor):
        raise IntegrityError("Invalid starting reference.")
    if through is not None and through <= after:
        raise IntegrityError("Invalid sequence range.")
    declared = execute(
        "SELECT sequence,digest FROM audit_chain_head WHERE id='ledger'",
        {},
    ).fetchone()
    if declared is None or after > declared[0]:
        raise IntegrityError("Chain head is missing or invalid.")
    target = declared[0] if through is None else through
    if target > declared[0]:
        raise IntegrityError("Requested sequence is outside the chain.")
    sequence = after
    rows = execute(
        "SELECT sequence,event_id,event_type,recorded,esr_ref,organization_ref,payload,"
        "predecessor,digest FROM audit_chain_entries WHERE sequence > :after "
        "AND sequence <= :target ORDER BY sequence",
        {"after": after, "target": target},
    )
    for row in rows:
        number, identifier, kind, recorded, esr, org, raw, previous, digest = row
        try:
            entry = Event.model_validate_json(raw)
        except ValueError:
            raise IntegrityError("Invalid event envelope.") from None
        policy = REGISTRY.get(entry.event_type)
        payload = entry.model_dump()
        if (
            number != sequence + 1
            or predecessor != previous
            or (
                entry.event_id,
                entry.event_type,
                entry.persisted,
                entry.esr_ref,
                entry.organization_ref,
            )
            != (identifier, kind, recorded, esr, org)
            or policy is None
            or (entry.category, entry.outcome, entry.purpose, entry.severity)
            != (policy.category, policy.outcome, policy.purpose, policy.severity)
            or canonical(payload) != raw
            or event_digest(stream, number, predecessor, payload) != digest
        ):
            raise IntegrityError("Audit chain or event index mismatch.")
        sequence, predecessor = number, digest
    if target != sequence or (through is None and tuple(declared) != (sequence, predecessor)):
        raise IntegrityError("Audit chain has missing records or an inconsistent head.")
    if (
        through is None
        and execute(
            "SELECT 1 FROM audit_chain_entries WHERE sequence > :target LIMIT 1",
            {"target": target},
        ).fetchone()
    ):
        raise IntegrityError("Unexpected records follow the declared head.")
    if expected_head is not None and expected_head != (sequence, predecessor):
        raise IntegrityError("Independent checkpoint does not match.")
    return {
        "stream": stream,
        "verified": sequence - after,
        "sequence": sequence,
        "digest": predecessor,
        "checkpointCompared": expected_head is not None,
    }
