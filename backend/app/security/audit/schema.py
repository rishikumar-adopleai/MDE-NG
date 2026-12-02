from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from types import MappingProxyType
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.security.request_context import request_id
from app.security.roles import PERMISSIONS

VERSION = 1
GENESIS = "0" * 64
HEX = r"^[0-9a-f]{64}$"
TOKEN = r"^[A-Za-z][A-Za-z0-9_.:-]{0,119}$"
Role = Literal["staff", "admin", "va", "claimant"]


@dataclass(frozen=True)
class Policy:
    category: str
    outcome: str
    severity: str
    purpose: str
    mandatory: bool = True


REGISTRY = MappingProxyType(
    {
        "authentication.session": Policy("authentication", "success", "info", "identity"),
        "authentication.denied": Policy("authentication", "denied", "warning", "identity", False),
        "administration.account": Policy("administration", "success", "info", "access-control"),
        "administration.relationship": Policy(
            "administration", "success", "info", "access-control"
        ),
        "authorization.denied": Policy(
            "authorization", "denied", "warning", "access-control", False
        ),
        "authorization.workspace": Policy("authorization", "authorized", "info", "access-control"),
        "privacy.response_prepared": Policy("privacy", "prepared", "info", "care-operations"),
        "privacy.export_prepared": Policy("privacy", "prepared", "info", "care-operations"),
        "privacy.denied": Policy("privacy", "denied", "warning", "care-operations", False),
        "document.changed": Policy("document", "success", "info", "evidence"),
        "document.inspected": Policy("document", "prepared", "info", "evidence"),
        "document.denied": Policy("document", "denied", "warning", "evidence", False),
        "workflow.committed": Policy("workflow", "success", "info", "care-operations"),
        "scheduling.committed": Policy("scheduling", "success", "info", "care-operations"),
        "clinical.committed": Policy("clinical", "success", "info", "care-operations"),
        "qa.committed": Policy("quality-assurance", "success", "info", "independent-review"),
        "delivery.local_committed": Policy("delivery", "success", "info", "internal-simulation"),
        "workflow.denied": Policy("workflow", "denied", "warning", "care-operations", False),
        "ai.observed": Policy("ai", "observed", "info", "model-governance", False),
        "ai.denied": Policy("ai", "denied", "warning", "model-governance", False),
        "database.failure": Policy("database", "failure", "error", "system-integrity", False),
        "worker.job": Policy("system-security", "observed", "info", "background-processing"),
        "system.request_rejected": Policy(
            "system-security", "denied", "warning", "transport", False
        ),
        "audit.search": Policy("audit", "prepared", "info", "investigation"),
        "audit.export": Policy("audit", "prepared", "info", "investigation"),
        "audit.alert": Policy("audit", "observed", "warning", "monitoring", False),
    }
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def reference(domain: str, identifier: str) -> str:
    """Stable pseudonym. Predictable source identifiers are not anonymous."""
    return sha256(f"mde-audit-v1\0{domain}\0{identifier}".encode()).hexdigest()


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    event_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    version: Literal[1] = VERSION
    policy_id: Literal["mde-audit"] = "mde-audit"
    policy_version: Literal[1] = VERSION
    event_type: str = Field(pattern=TOKEN)
    category: str = Field(pattern=TOKEN)
    occurred: str = Field(max_length=40)
    persisted: str = Field(max_length=40)
    correlation: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    execution: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    actor_ref: str | None = Field(default=None, pattern=HEX)
    actor_type: Literal["human", "worker", "system", "anonymous"]
    role: Role | None = None
    primary_role: Role | None = None
    executor: Literal["workspace-worker"] | None = None
    organization_ref: str | None = Field(default=None, pattern=HEX)
    esr_ref: str | None = Field(default=None, pattern=HEX)
    resource_ref: str | None = Field(default=None, pattern=HEX)
    operation_ref: str | None = Field(default=None, pattern=HEX)
    revision_ref: str | None = Field(default=None, pattern=HEX)
    scope_digest: str | None = Field(default=None, pattern=HEX)
    operation: str = Field(pattern=TOKEN)
    reason: str = Field(pattern=TOKEN)
    purpose: str = Field(pattern=TOKEN)
    outcome: str = Field(pattern=TOKEN)
    severity: str = Field(pattern=TOKEN)
    previous_revision: int | None = Field(default=None, ge=0, le=2**53 - 1)
    revision: int | None = Field(default=None, ge=0, le=2**53 - 1)
    count: int | None = Field(default=None, ge=0, le=1_000_000)
    previous_state: str | None = Field(default=None, pattern=TOKEN)
    resulting_state: str | None = Field(default=None, pattern=TOKEN)
    permissions_granted: list[str] | None = Field(default=None, max_length=80)
    permissions_revoked: list[str] | None = Field(default=None, max_length=80)

    @field_validator("permissions_granted", "permissions_revoked")
    @classmethod
    def registered_permissions(cls, values: list[str] | None) -> list[str] | None:
        if values is not None and (values != sorted(set(values)) or not set(values) <= PERMISSIONS):
            raise ValueError("Unsupported audit permission delta.")
        return values

    @model_validator(mode="after")
    def registry_and_actor(self):
        policy = REGISTRY.get(self.event_type)
        if policy is None or (self.category, self.outcome, self.severity, self.purpose) != (
            policy.category,
            policy.outcome,
            policy.severity,
            policy.purpose,
        ):
            raise ValueError("Audit event does not match its registered policy.")
        if self.actor_type in {"system", "anonymous"} and (self.actor_ref or self.role):
            raise ValueError("An unverified actor cannot receive human attribution.")
        if self.actor_type == "human" and not self.actor_ref:
            raise ValueError("A human event requires a verified actor.")
        if bool(self.executor) != (self.actor_type == "worker"):
            raise ValueError("Worker execution attribution is inconsistent.")
        if self.operation != "permissions_replaced" and (
            self.permissions_granted is not None or self.permissions_revoked is not None
        ):
            raise ValueError("Permission details are only allowed on permission changes.")
        for value in (self.occurred, self.persisted):
            if datetime.fromisoformat(value).utcoffset() != UTC.utcoffset(None):
                raise ValueError("Audit time must be UTC.")
        return self


def new_event(
    event_type: str,
    operation: str,
    *,
    actor: str | None = None,
    role: Role | None = None,
    worker: bool = False,
    anonymous: bool = False,
    esr: str | None = None,
    organization: str | None = None,
    resource: str | None = None,
    operation_id: str | None = None,
    resource_revision: str | None = None,
    reason: str = "policy_applied",
    execution: str | None = None,
    **fields,
) -> Event:
    policy = REGISTRY[event_type]
    now = utc_now()
    correlation = request_id.get()
    actor_type = (
        "worker" if worker else "human" if actor else "anonymous" if anonymous else "system"
    )
    return Event(
        event_id=uuid4().hex,
        event_type=event_type,
        category=policy.category,
        occurred=now,
        persisted=now,
        correlation=correlation if correlation != "-" else None,
        execution=execution,
        actor_ref=reference("actor", actor) if actor else None,
        actor_type=actor_type,
        executor="workspace-worker" if worker else None,
        role=role,
        esr_ref=reference("esr", esr) if esr else None,
        organization_ref=reference("org", organization) if organization else None,
        resource_ref=reference("resource", resource) if resource else None,
        operation_ref=reference("operation", operation_id) if operation_id else None,
        revision_ref=reference("revision", resource_revision) if resource_revision else None,
        operation=operation,
        reason=reason,
        outcome=policy.outcome,
        severity=policy.severity,
        purpose=policy.purpose,
        **fields,
    )
