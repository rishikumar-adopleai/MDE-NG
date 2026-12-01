import json
import logging
import os
import re
import subprocess
from copy import deepcopy
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import BACKEND_ROOT, settings
from app.models import WorkspaceSnapshot
from app.security.errors import PublicError
from app.security.request_context import request_id
from app.services.node_runtime import resolve_node_binary

WORKSPACE_ID = "mde-ng-demo-workspace" if settings.app_env == "dev" else "mde-ng-production-workspace"
WORKFLOW_SCRIPT = BACKEND_ROOT.parent / "frontend" / "server" / "workspace.mjs"
LEGACY_SNAPSHOT_ID = "mde-ng-legacy-generated-records"
SAMPLE_SOURCE_MODE = "exam-management-bundle"
logger = logging.getLogger(__name__)
WORKSPACE_MAPS = """
veteransById esrsById contentionsById examinationRequirementsById examinationsById
appointmentsById examinersById facilitiesById dbqsById dbqVersionsById diagnosticOrdersById
diagnosticResultsById evidenceDocumentsById intakeExceptionsById communicationsById
outreachAttemptsById qaReviewsById qaFindingsById correctionRequestsById resultsPackagesById
deliveryEventsById aiInsightsById workItemsById activitiesById
""".split()


def empty_workspace() -> dict:
    now = datetime.now(UTC).isoformat()
    return {
        **{key: {} for key in WORKSPACE_MAPS},
        "workspaceId": WORKSPACE_ID, "schemaVersion": 2, "revision": 0,
        "initializedAt": now, "updatedAt": now,
    }


def run_engine(payload: dict | None = None, *, bootstrap: bool = False) -> dict:
    binary = resolve_node_binary(settings.node_binary, development=settings.app_env == "dev")
    command = [binary, "--disable-warning=ExperimentalWarning", str(WORKFLOW_SCRIPT)]
    if payload is None:
        command.append("--seed")
    elif bootstrap:
        command.append("--bootstrap")
    clean_env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
                 if key in os.environ}
    try:
        result = subprocess.run(
            command, input=json.dumps(payload), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=30, check=True, env=clean_env,
        )
        if not result.stdout:
            logger.error("Workspace engine returned empty stdout. request_id=%s", request_id.get())
            raise PublicError(503, "The local workflow engine returned an empty response.")
        return json.loads(result.stdout)
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr or ""
        if ("bad option: --disable-warning" in stderr or "ERR_UNKNOWN_FILE_EXTENSION" in stderr
                or "ERR_UNSUPPORTED_NODE_MODULES_TYPE_STRIPPING" in stderr):
            logger.error("Workspace engine requires Node.js 24. request_id=%s", request_id.get())
            raise PublicError(503, "The workspace engine requires Node.js 24. Set NODE_BINARY to its executable.") from exc
        logger.error("Workspace engine exited with code %s. request_id=%s", exc.returncode, request_id.get())
        raise PublicError(503, "The local workflow engine is unavailable.") from exc
    except FileNotFoundError as exc:
        resolve_node_binary.cache_clear()
        logger.error("The workspace engine could not find Node.js. request_id=%s", request_id.get())
        raise PublicError(503, "Node.js became unavailable. Retry the request or check the server PATH.") from exc
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.error("Workspace engine failed (%s). request_id=%s", type(exc).__name__, request_id.get())
        raise PublicError(503, "The local workflow engine is unavailable.") from exc


def get_snapshot(db: Session) -> WorkspaceSnapshot | None:
    return db.get(WorkspaceSnapshot, WORKSPACE_ID)


def source_workspace(state: dict) -> dict:
    from app.services.intake_common import is_legacy_example

    esrs = {
        key: esr for key, esr in state["esrsById"].items()
        if esr.get("examManagement") or (
            not re.fullmatch(r"esr-2026-\d{5}", key)
            and esr.get("intakeOrigin") != "example" and not is_legacy_example(state, esr)
        )
    }
    kept = {key: value for key, value in state.items() if key not in WORKSPACE_MAPS}
    kept.update({key: {row_id: row for row_id, row in state[key].items() if row.get("esrId") in esrs}
                 for key in WORKSPACE_MAPS})
    veteran_ids = {row["veteranId"] for row in esrs.values()}
    kept.update(
        esrsById=esrs, workspaceDataSource=SAMPLE_SOURCE_MODE, loadedExamRequestScenarios=[],
        veteransById={key: row for key, row in state["veteransById"].items() if key in veteran_ids},
        dbqVersionsById={key: row for key, row in state["dbqVersionsById"].items() if row.get("dbqId") in kept["dbqsById"]},
        examinersById={key: row for key, row in state["examinersById"].items() if not re.fullmatch(r"exam-00[1-8]", key)},
        facilitiesById={key: row for key, row in state["facilitiesById"].items()
                        if key not in {"fac-cle", "fac-col", "fac-pit", "fac-det", "fac-ind", "fac-chi"}},
    )
    return kept


def get_state(db: Session, *, backfill_requests: bool = False, load_practice: bool = False,
              initialize: bool = True) -> dict:
    snapshot = get_snapshot(db)
    if snapshot:
        state = snapshot.state or empty_workspace()
        state["revision"] = snapshot.revision
        return state
    if settings.app_env == "prod":
        return empty_workspace()

    fixture = empty_workspace()
    fixture["workspaceDataSource"] = SAMPLE_SOURCE_MODE
    if not initialize:
        return fixture
    db.add(WorkspaceSnapshot(id=WORKSPACE_ID, revision=0, state=fixture))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = get_snapshot(db)
        if winner is None:
            raise
        winner_state = winner.state or empty_workspace()
        winner_state["revision"] = winner.revision
        return winner_state
    return fixture


def save_next_state(db: Session, revision: int, next_state: dict) -> None:
    next_state["revision"] = revision + 1
    saved = db.execute(
        update(WorkspaceSnapshot)
        .where(WorkspaceSnapshot.id == WORKSPACE_ID, WorkspaceSnapshot.revision == revision)
        .values(revision=revision + 1, state=next_state)
    )
    if saved.rowcount != 1:
        db.rollback()
        raise PublicError(409, "The workspace changed. Review the latest records and retry.")
