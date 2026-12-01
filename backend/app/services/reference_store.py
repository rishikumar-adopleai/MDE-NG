from functools import lru_cache
from pathlib import PurePosixPath

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.core.database import SessionLocal
from app.models import ReferenceFile
from app.security.errors import PublicError

EXAM_ROOT = PurePosixPath("ExamManagement-4.7rc3.iepd")
EXCHANGE_ROOT = EXAM_ROOT / "XMLsamples/4.7"
EXCHANGE_SCHEMA = EXAM_ROOT / "XMLschemas/exchange/ExamManagement-4.7.xsd"
FORM_ROOT = PurePosixPath("dbq-cmt-iepd-11.0-Beta4")
FORM_INDEX = FORM_ROOT / "IEPD_Metadata.json"


@lru_cache(maxsize=1)
def reference_paths() -> tuple[PurePosixPath, ...]:
    try:
        with SessionLocal() as db:
            paths = db.scalars(select(ReferenceFile.path)).all()
    except SQLAlchemyError as exc:
        raise PublicError(503, "The workspace reference library is unavailable.") from exc
    if not paths:
        raise PublicError(503, "The workspace reference library is unavailable.")
    return tuple(sorted(PurePosixPath(path) for path in paths))


def reference_bytes(path: PurePosixPath) -> bytes:
    try:
        with SessionLocal() as db:
            content = db.scalar(
                select(ReferenceFile.content).where(ReferenceFile.path == str(path))
            )
    except SQLAlchemyError as exc:
        raise PublicError(503, "The workspace reference library is unavailable.") from exc
    if content is None:
        raise PublicError(
            503, "The requested file is unavailable in the workspace reference library."
        )
    return content
