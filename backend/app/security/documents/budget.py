"""Share one bounded deadline across synchronous document intake operations."""

from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

from app.security.documents.policy import reject

_deadline: ContextVar[float | None] = ContextVar("document_deadline", default=None)


def remaining_seconds(cap: float) -> float:
    deadline = _deadline.get()
    remaining = cap if deadline is None else min(cap, deadline - monotonic())
    if remaining <= 0:
        reject("document_batch_timeout", "Document inspection exceeded its time limit.", 503)
    return remaining


@contextmanager
def document_budget(*, intake: bool = False):
    if _deadline.get() is not None:
        yield
        return
    token = _deadline.set(monotonic() + (100 if intake else 60))
    try:
        yield
    finally:
        _deadline.reset(token)
