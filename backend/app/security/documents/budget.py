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


def compute_ocr_timeout_seconds(ocr_pages: int) -> float:
    """Scale OCR timeout dynamically from page count (15s base + 3.5s/page, bounded to 300s)."""
    return min(300.0, max(15.0, 15.0 + max(0, int(ocr_pages)) * 3.5))


@contextmanager
def document_budget(*, intake: bool = False, max_seconds: float | None = None):
    if _deadline.get() is not None:
        yield
        return
    limit = float(max_seconds) if max_seconds is not None else (100.0 if intake else 60.0)
    token = _deadline.set(monotonic() + limit)
    try:
        yield
    finally:
        _deadline.reset(token)
