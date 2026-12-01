import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from app.api.workspace import COMMAND_ROLES, Command, run_workflow_action
from app.core.database import Base
from app.models import WorkspaceSnapshot
from app.security.errors import PublicError, SecurityRejection
from app.security.workflow.bindings import (
    record_attestation,
    sign_context,
    stamp_draft,
    verify_attestation,
)
from app.security.workflow.commands import SCHEMAS, parse_arguments, resolve_command_scope
from app.security.workflow.mutations import validate_node_changes
from app.security.workflow.process import run_local_engine
from app.services.scheduling import _interval, _overlaps
from app.services.workspace_store import WORKSPACE_ID, empty_workspace, save_next_state
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def fixture():
    state = empty_workspace()
    state["esrsById"] = {
        "case-a": {
            "id": "case-a",
            "veteranId": "veteran",
            "intakeStatus": "ready-for-triage",
            "evidenceDocumentIds": [],
            "contentionIds": ["contention-a"],
            "priority": "routine",
        },
        "case-b": {
            "id": "case-b",
            "veteranId": "other",
            "intakeStatus": "ready-for-triage",
            "evidenceDocumentIds": [],
            "contentionIds": [],
            "priority": "routine",
        },
    }
    state["contentionsById"]["contention-a"] = {
        "id": "contention-a",
        "esrId": "case-a",
        "title": "Synthetic examination",
        "status": "approved-for-exam",
        "examinationRequirementIds": ["requirement-a"],
        "evidenceDocumentIds": ["evidence-a"],
    }
    for label in "ab":
        key = f"requirement-{label}"
        state["examinationRequirementsById"][key] = {
            "id": key,
            "esrId": f"case-{label}",
            "status": "scheduled",
            "title": "Synthetic",
            "contentionIds": ["contention-a"] if label == "a" else [],
            "dbqIds": ["dbq-a"] if label == "a" else [],
        }
    state["appointmentsById"]["appointment-a"] = {
        "id": "appointment-a",
        "esrId": "case-a",
        "status": "completed",
        "examinerId": "examiner",
        "examinerName": "Synthetic Examiner",
        "examinationId": "exam-a",
    }
    state["examinationsById"]["exam-a"] = {
        "id": "exam-a",
        "esrId": "case-a",
        "status": "in-progress",
        "examinerId": "examiner",
        "appointmentIds": ["appointment-a"],
        "diagnosticOrderIds": [],
        "requiredDbqIds": ["dbq-a"],
        "contentionIds": ["contention-a"],
        "requirementIds": ["requirement-a"],
    }
    values = {"history": "Test history", "findings": "Test findings", "rationale": "Test rationale"}
    state["dbqsById"]["dbq-a"] = {
        "id": "dbq-a",
        "esrId": "case-a",
        "examinationId": "exam-a",
        "status": "in-progress",
        "contentionIds": ["contention-a"],
        "formType": "Test DBQ",
        "formVersion": "v1",
        "version": 1,
        "currentVersionId": "version-a",
        "versionIds": ["version-a"],
        "values": values,
    }
    state["dbqVersionsById"]["version-a"] = {
        "id": "version-a",
        "dbqId": "dbq-a",
        "version": 1,
        "versionNumber": 1,
        "formVersion": "v1",
        "values": dict(values),
    }
    return state


class WorkflowIntegrityTests(unittest.TestCase):
    def test_all_registered_commands_have_schemas_and_strict_envelopes(self):
        self.assertEqual(COMMAND_ROLES.keys(), SCHEMAS.keys())
        with self.assertRaises(ValidationError):
            Command.model_validate(
                {"action": "validateIntake", "args": ["case-a"], "revision": True}
            )
        with self.assertRaises(ValidationError):
            Command.model_validate(
                {"action": "validateIntake", "args": ["case-a"], "revision": 0, "role": "admin"}
            )
        for action, values in [
            ("validateIntake", ["case-a", "unrelated-value"]),
            ("rescheduleAppointment", ["appointment-a"]),
            ("saveDBQDraft", ["dbq-a", {"history": {"actorId": "forged"}}]),
            ("sendContentionRap", ["package", ["contention-a"], "true"]),
            (
                "completeClinicalReview",
                [
                    "dbq-a",
                    {
                        "versionId": "version-a",
                        "draftRevision": 1,
                        "confirmed": True,
                        "staffActorId": "forged",
                    },
                ],
            ),
            ("approveTriagePlan", ["contention-a", {"scopeChangeAuthorized": "true"}]),
            (
                "holdAppointment",
                [
                    "requirement-a",
                    "examiner",
                    {"facilityId": "facility", "startsAt": "x", "endsAt": "y", "status": "booked"},
                ],
            ),
        ]:
            with self.subTest(action=action), self.assertRaises(SecurityRejection) as exc:
                parse_arguments(action, values)
            self.assertEqual(exc.exception.status_code, 422)

    def test_scope_comes_from_typed_references_not_notes(self):
        state = fixture()
        self.assertEqual(
            resolve_command_scope(state, "recordIntakeReceipt", ["case-a", "case-b"]), {"case-a"}
        )
        for action, args in [
            ("validateIntake", ["appointment-a"]),
            ("holdAppointment", [["requirement-a", "requirement-b"], "examiner", {}]),
            (
                "holdCoordinatedAppointments",
                [[{"requirementId": "requirement-a"}, {"requirementId": "requirement-b"}]],
            ),
            ("recordOutreach", ["case-b", "appointment-a", "phone", "answered", "note"]),
        ]:
            with self.subTest(action=action), self.assertRaises(PublicError):
                resolve_command_scope(state, action, args)

    def test_runner_rejects_unscoped_creations_and_nested_locked_edits(self):
        before = fixture()
        before["dbqsById"]["dbq-a"]["signedVersionId"] = "version-a"

        def check(change):
            after = deepcopy(before)
            after.update(revision=before["revision"] + 1, updatedAt="synthetic")
            change(after)
            with self.assertRaises(SecurityRejection):
                validate_node_changes(
                    before, after, "saveDBQDraft", {"case-a"}, args=["dbq-a", {}], value={}
                )

        check(
            lambda state: state["activitiesById"].update(forged={"id": "forged", "esrId": "case-b"})
        )
        check(
            lambda state: state["dbqVersionsById"]["version-a"]["values"].update(history="amended")
        )
        check(lambda state: state["dbqVersionsById"].pop("version-a"))
        check(
            lambda state: state["dbqsById"]["dbq-a"].update(localAttestation={"actorId": "someone"})
        )
        check(lambda state: state.update(roleAssignmentsById={"actor": {"role": "admin"}}))

    def test_real_runner_signs_only_the_current_revision_and_pins_evidence(self):
        before = fixture()
        modified = {**before["dbqsById"]["dbq-a"]["values"], "history": "Revised test history"}
        result = run_workflow_action(
            before, "saveDBQDraft", ["dbq-a", modified], "clinician", {"case-a"}
        )
        state = result["state"]
        stamp_draft(before, state, "dbq-a", "clinician", "human-entry")
        manifest = {"evidence-a": "digest-a"}
        with self.assertRaises(PublicError):
            sign_context(
                state,
                "dbq-a",
                {"versionId": "version-a", "draftRevision": 1, "confirmed": True},
                manifest,
            )
        intent = {"versionId": "version-a", "draftRevision": 2, "confirmed": True}
        version, context = sign_context(state, "dbq-a", intent, manifest)
        signed = run_workflow_action(
            state, "completeClinicalReview", ["dbq-a", intent], "clinician", {"case-a"}
        )["state"]
        record_attestation(signed, "dbq-a", version, context, "clinician", signed["updatedAt"])
        dbq = signed["dbqsById"]["dbq-a"]
        verify_attestation(signed, dbq, manifest)
        self.assertEqual(
            signed["dbqVersionsById"]["version-a"]["clinicalAttestation"]["actorId"], "clinician"
        )
        with self.assertRaises(SecurityRejection):
            verify_attestation(signed, dbq, {"evidence-a": "digest-b"})
        with self.assertRaises(PublicError):
            run_workflow_action(
                signed, "saveDBQDraft", ["dbq-a", modified], "clinician", {"case-a"}
            )

    def test_booking_intervals_compare_in_utc_and_require_offsets(self):
        first = _interval("2026-12-10T10:00:00-05:00", "2026-12-10T10:45:00-05:00")
        self.assertTrue(_overlaps(first, _interval("2026-12-10T15:15:00Z", "2026-12-10T16:00:00Z")))
        self.assertFalse(
            _overlaps(first, _interval("2026-12-10T15:45:00Z", "2026-12-10T16:00:00Z"))
        )
        for start, end in [
            ("2026-12-10T10:00:00", "2026-12-10T11:00:00"),
            ("bad", "bad"),
            ("2026-12-10T12:00:00Z", "2026-12-10T10:00:00Z"),
        ]:
            with self.assertRaises(PublicError):
                _interval(start, end)

    def test_concurrent_revisions_commit_exactly_one_workspace_change(self):
        with TemporaryDirectory() as folder:
            engine = create_engine(f"sqlite:///{folder}/workflow.sqlite3")
            self.addCleanup(engine.dispose)
            Base.metadata.create_all(engine)
            with Session(engine) as db:
                db.add(WorkspaceSnapshot(id=WORKSPACE_ID, revision=0, state=empty_workspace()))
                db.commit()
            barrier = Barrier(2)

            def write(actor):
                with Session(engine) as db:
                    candidate = empty_workspace()
                    candidate["testWriter"] = actor
                    barrier.wait(timeout=5)
                    try:
                        save_next_state(db, 0, candidate)
                        db.commit()
                        return actor
                    except PublicError as exc:
                        self.assertEqual(exc.status_code, 409)
                        return None

            with ThreadPoolExecutor(max_workers=2) as threads:
                winners = [actor for actor in threads.map(write, ["staff-a", "staff-b"]) if actor]
            self.assertEqual(len(winners), 1)
            with Session(engine) as db:
                persisted = db.get(WorkspaceSnapshot, WORKSPACE_ID)
                self.assertEqual(
                    (persisted.revision, persisted.state["testWriter"]), (1, winners[0])
                )

    def test_local_runner_has_bounded_input_and_output(self):
        with patch("app.security.workflow.process.MAX_STATE_BYTES", 32):
            command = [sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read())"]
            self.assertEqual(run_local_engine(command, b"synthetic", {}), b"synthetic")
            with self.assertRaises(ValueError):
                run_local_engine(command, b"x" * 33, {})
            with self.assertRaises(ValueError):
                run_local_engine([sys.executable, "-c", "print('x' * 10000)"], b"", {})
