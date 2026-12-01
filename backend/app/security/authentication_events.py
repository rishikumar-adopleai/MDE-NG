import json
import logging
from datetime import UTC, datetime

from app.security.policy import opaque_id
from app.security.request_context import request_id

logger = logging.getLogger("mde_ng.request_security")


def configure_security_logging() -> None:
    if not logger.hasHandlers():
        output = logging.StreamHandler()
        output.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(output)
    if logger.level == logging.NOTSET:
        logger.setLevel(logging.INFO)


def auth_event(
    event: str, reason: str, actor_id: str | None = None, *, outcome: str = "success"
) -> None:
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "event": event,
        "reason": reason,
        "outcome": outcome,
        "severity": "warning" if outcome == "failure" else "info",
    }
    correlation = request_id.get()
    if correlation != "-":
        record["request_id"] = correlation
    if actor_id:
        record["actor_id"] = opaque_id("actor", actor_id)
    logger.log(logging.WARNING if outcome == "failure" else logging.INFO, "%s", json.dumps(record))
