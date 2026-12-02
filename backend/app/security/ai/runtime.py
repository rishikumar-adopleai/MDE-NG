import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from uuid import uuid4

from app.core.config import settings
from app.security.ai.policy import (
    COMMON_PERMISSIONS,
    OPERATIONS,
    POLICY_VERSION,
    OperationPolicy,
)
from app.security.errors import SecurityRejection
from app.security.policy import opaque_id
from app.security.request_context import request_id

_log = logging.getLogger("mde_ng.request_security")
_slots_lock = Lock()
_active: set[tuple[str, str]] = set()


class AIPolicyDenied(ValueError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class ExecutionContext:
    execution_id: str
    correlation_id: str
    actor: str
    role: str
    organization: str | None
    esr_id: str
    operation: str
    permissions: frozenset[str]
    evidence_version: str
    lease: str | None
    started: float
    deadline: float
    policy: OperationPolicy


@dataclass
class Execution:
    context: ExecutionContext
    authorized: Callable[[], bool]
    calls: int = 0
    accepted: bool = False
    held: bool = False
    denial: str | None = None

    def check(self) -> None:
        if not external_enabled():
            self.deny("ai_disabled")
        if self.denial:
            raise AIPolicyDenied(self.denial)
        if monotonic() >= self.context.deadline:
            self.deny("ai_deadline")
        if self.context.role != "staff" or not self.authorized():
            self.deny("ai_authority_changed")

    def deny(self, reason: str) -> None:
        self.denial = reason
        event("ai_policy_denied", reason, self.context)
        raise AIPolicyDenied(reason)

    def start_call(self, schema: str, publisher: str) -> float:
        self.check()
        if schema not in self.context.policy.schemas:
            self.deny("ai_operation_mismatch")
        if self.calls >= min(self.context.policy.max_calls, settings.ai_max_model_calls):
            self.deny("ai_call_limit")
        if not self.held:
            key = self.context.actor, self.context.esr_id
            with _slots_lock:
                available = len(_active) < settings.ai_max_concurrent and all(
                    actor != key[0] and esr != key[1] for actor, esr in _active
                )
                if available:
                    _active.add(key)
                    self.held = True
            if not available:
                self.deny("ai_concurrency_limit")
            event("ai_execution_started", "authorized", self.context)
        self.calls += 1
        event("ai_model_call", publisher, self.context)
        return self.context.deadline


_execution: ContextVar[Execution | None] = ContextVar("mde_ai_execution", default=None)


def external_enabled() -> bool:
    return (
        settings.app_env == "dev"
        and settings.external_llm_enabled
        and settings.ai_external_models_enabled
    )


def external_provider_configured() -> bool:
    return external_enabled() and bool(settings.privacy_model_origins)


def event(name: str, reason: str, context: ExecutionContext | None = None) -> None:
    from datetime import UTC, datetime

    context = context or (_execution.get().context if _execution.get() else None)
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "event": name,
        "reason": reason,
        "policy_version": POLICY_VERSION,
    }
    if context:
        record.update(
            execution_id=context.execution_id,
            request_id=context.correlation_id,
            actor_id=opaque_id("actor", context.actor),
            esr=opaque_id("esr", context.esr_id),
            role=context.role,
            operation=context.operation,
            duration_ms=round((monotonic() - context.started) * 1000),
        )
    _log.log(
        logging.WARNING if name == "ai_policy_denied" else logging.INFO, json.dumps(record)
    )
    from app.security.audit.storage import observe

    denied = name == "ai_policy_denied"
    observe(
        "ai.denied" if denied else "ai.observed", name, reason=reason,
        actor=context.actor if context else None, role=context.role if context else None,
        worker=bool(context and context.lease), esr=context.esr_id if context else None,
        organization=context.organization if context else None,
        execution=context.execution_id if context else None,
        resource=context.operation if context else None,
    )


@contextmanager
def execution_scope(
    operation: str,
    *,
    actor: str,
    role: str,
    esr_id: str,
    organization: str | None,
    evidence_version: str,
    authorized: Callable[[], bool],
    permission: str | None = None,
    lease: str | None = None,
) -> Iterator[Execution]:
    policy = OPERATIONS.get(operation)
    if policy is None or (policy.permission is None and permission is None):
        raise AIPolicyDenied("ai_unknown_operation")
    required = COMMON_PERMISSIONS | {policy.permission or permission}
    now = monotonic()
    context = ExecutionContext(
        uuid4().hex,
        request_id.get(),
        actor,
        role,
        organization,
        esr_id,
        operation,
        frozenset(required),
        evidence_version,
        lease,
        now,
        now + min(settings.ai_execution_timeout_seconds, policy.max_seconds),
        policy,
    )
    execution = Execution(context, authorized)
    token = _execution.set(execution)
    try:
        yield execution
    finally:
        if execution.held:
            with _slots_lock:
                _active.remove((actor, esr_id))
            event(
                "ai_execution_ended",
                execution.denial
                or ("advisory_validated" if execution.accepted else "no_model_result"),
                context,
            )
        _execution.reset(token)


def active_execution(schema: str | None = None) -> Execution:
    execution = _execution.get()
    if execution is None:
        raise AIPolicyDenied("ai_missing_execution")
    if schema is not None and schema not in execution.context.policy.schemas:
        execution.deny("ai_operation_mismatch")
    return execution


def publication_allowed(execution: Execution | None = None) -> bool:
    execution = execution or _execution.get()
    if not execution or not execution.accepted:
        return True
    try:
        execution.check()
    except AIPolicyDenied:
        return False
    return True


def require_publication(execution: Execution) -> None:
    if not publication_allowed(execution):
        raise SecurityRejection(
            409, "ai_publication_denied", "The AI result is no longer eligible for publication."
        )
