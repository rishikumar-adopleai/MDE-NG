"""Focused Layer 3 role, case-scope and response-projection regression tests."""

from __future__ import annotations

import unittest
import sqlite3
import tempfile
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.security import CurrentUser
from app.models import (
    Base,
    CaseAccessGrant,
    CaseOrganization,
    ClaimantIdentityBinding,
    Organization,
    StaffOrganizationMembership,
    VAOrganizationScope,
)
from app.security.authorization import authorized_esr_ids, project_workspace, validate_engine_case_changes
from app.security.errors import SecurityRejection
from app.security.roles import ACTION_PERMISSION, PRIMARY_ROLES, WORKFLOW_PERMISSION
from app.services.accounts import account_permissions, initialize_accounts, preview_account_migration


def sample_state() -> dict:
    return {
        "revision": 7,
        "esrsById": {
            "esr-a": {"id": "esr-a", "veteranId": "veteran-a", "contentionIds": ["contention-a"],
                      "evidenceDocumentIds": ["document-a"], "intakeStatus": "processing",
                      "clinicalSummary": "CASE A SECRET"},
            "esr-b": {"id": "esr-b", "veteranId": "veteran-b", "contentionIds": ["contention-b"],
                      "evidenceDocumentIds": ["document-b"], "intakeStatus": "completed"},
        },
        "veteransById": {
            "veteran-a": {"id": "veteran-a", "displayName": "Synthetic Person A"},
            "veteran-b": {"id": "veteran-b", "displayName": "Synthetic Person B"},
        },
        "contentionsById": {
            "contention-a": {"id": "contention-a", "esrId": "esr-a", "title": "Condition A"},
            "contention-b": {"id": "contention-b", "esrId": "esr-b", "title": "Condition B"},
        },
        "evidenceDocumentsById": {
            "document-a": {"id": "document-a", "esrId": "esr-a", "text": "EVIDENCE A SECRET"},
            "document-b": {"id": "document-b", "esrId": "esr-b", "text": "EVIDENCE B SECRET"},
        },
        "dbqsById": {"dbq-a": {"id": "dbq-a", "esrId": "esr-a", "draftMedicalReview": "CLINICAL SECRET"}},
        "qaReviewsById": {"qa-a": {"id": "qa-a", "esrId": "esr-a", "review": "QA SECRET"}},
        "appointmentsById": {
            "appt-a": {"id": "appt-a", "esrId": "esr-a", "startsAt": "2030-01-01T10:00:00Z",
                       "status": "confirmed-locally", "clinicalNotes": "INTERNAL SECRET"},
        },
        "workItemsById": {
            "work-a": {"id": "work-a", "esrId": "esr-a", "stage": "Intake"},
            "work-b": {"id": "work-b", "esrId": "esr-b", "stage": "Intake"},
        },
        "sharedLinksById": {"link-a": {"id": "link-a", "esrId": "esr-a", "linkedEsrId": "esr-b"}},
        "globalSettings": {"unsafe": "not intended for portal responses"},
    }


class Layer3AuthorizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                                    poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.session.add(Organization(organization_id="org-a", name="Org A"))
        self.session.add(Organization(organization_id="org-b", name="Org B"))
        self.session.add_all([
            CaseOrganization(esr_id="esr-a", organization_id="org-a", assigned_by="admin"),
            CaseOrganization(esr_id="esr-b", organization_id="org-b", assigned_by="admin"),
            StaffOrganizationMembership(account_id="staff-a", organization_id="org-a"),
            StaffOrganizationMembership(account_id="staff-b", organization_id="org-b"),
            CaseAccessGrant(account_id="staff-a", esr_id="esr-a", organization_id="org-a", granted_by="admin"),
            CaseAccessGrant(account_id="staff-b", esr_id="esr-b", organization_id="org-b", granted_by="admin"),
            VAOrganizationScope(account_id="va-a", organization_id="org-a", granted_by="admin"),
            ClaimantIdentityBinding(account_id="claimant-a", veteran_record_id="veteran-a", verified_by="admin"),
        ])
        self.session.commit()

    def tearDown(self) -> None:
        self.session.close()
        self.engine.dispose()

    def test_primary_roles_are_four_as_explicitly_approved(self) -> None:
        self.assertEqual(PRIMARY_ROLES, {"va", "staff", "claimant", "admin"})

    def test_legacy_account_migration_preserves_ids_and_maps_only_legacy_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "accounts.sqlite3"
            with sqlite3.connect(path) as conn:
                conn.executescript("""
                    CREATE TABLE accounts (id TEXT PRIMARY KEY, role TEXT NOT NULL, auth_epoch INTEGER NOT NULL);
                    CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL);
                    INSERT INTO accounts VALUES ('legacy-intake', 'intake', 4);
                    INSERT INTO accounts VALUES ('legacy-clinician', 'clinician', 8);
                    INSERT INTO accounts VALUES ('legacy-admin', 'admin', 3);
                    INSERT INTO sessions VALUES ('session-hash', 'legacy-intake');
                    PRAGMA user_version = 1;
                """)
            with patch("app.core.config.settings.auth_database_path", path):
                preview = preview_account_migration()
                self.assertEqual(preview["accounts"], 3)
                self.assertEqual(preview["intake_to_staff"], 1)
                initialize_accounts(migrate_legacy=True)
                with sqlite3.connect(path) as conn:
                    rows = dict(conn.execute("SELECT id, role FROM accounts"))
                    sessions = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
                    epochs = dict(conn.execute("SELECT id, auth_epoch FROM accounts"))
                self.assertEqual(rows, {"legacy-intake": "staff", "legacy-clinician": "staff", "legacy-admin": "admin"})
                self.assertEqual(sessions, 0)
                self.assertEqual(epochs["legacy-intake"], 5)
                self.assertIn("clinical:attest", account_permissions("legacy-clinician"))
                self.assertNotIn("clinical:attest", account_permissions("legacy-admin"))

    def test_staff_permission_does_not_replace_per_case_grant(self) -> None:
        state = sample_state()
        staff_a = CurrentUser(user_id="staff-a", display_name="", role="staff",
                              permissions=frozenset({"case:read", "document:read"}))
        staff_b = CurrentUser(user_id="staff-b", display_name="", role="staff",
                              permissions=frozenset({"case:read", "document:read"}))
        self.assertEqual(authorized_esr_ids(self.session, staff_a, state), {"esr-a"})
        self.assertEqual(authorized_esr_ids(self.session, staff_b, state), {"esr-b"})

    def test_staff_projection_is_case_and_permission_scoped(self) -> None:
        staff = CurrentUser(user_id="staff-a", display_name="", role="staff",
                            permissions=frozenset({"case:read", "document:read"}))
        projection = project_workspace(self.session, staff, sample_state())
        self.assertEqual(set(projection["esrsById"]), {"esr-a"})
        self.assertEqual(set(projection["evidenceDocumentsById"]), {"document-a"})
        self.assertEqual(projection["dbqsById"], {})
        self.assertEqual(projection["qaReviewsById"], {})
        self.assertNotIn("document-b", str(projection))
        self.assertNotIn("CASE A SECRET", str(projection))
        self.assertNotIn("esr-b", str(projection))

    def test_unassigned_staff_gets_no_case_records_or_aggregate_counts(self) -> None:
        user = CurrentUser(user_id="unassigned", display_name="", role="staff",
                           permissions=frozenset({"case:read", "clinical:read"}))
        self.assertEqual(project_workspace(self.session, user, sample_state()), {"revision": 7})

    def test_admin_has_no_implicit_case_access(self) -> None:
        user = CurrentUser(user_id="admin", display_name="", role="admin",
                           permissions=frozenset({"assignment:manage", "permission:manage"}))
        self.assertEqual(authorized_esr_ids(self.session, user, sample_state()), set())

    def test_va_gets_only_scoped_oversight_projection(self) -> None:
        user = CurrentUser(user_id="va-a", display_name="", role="va",
                           permissions=frozenset({"va:monitor"}))
        projection = project_workspace(self.session, user, sample_state())
        self.assertEqual([row["id"] for row in projection["vaView"]["examinations"]], ["esr-a"])
        self.assertNotIn("dbqsById", projection)
        self.assertNotIn("veteransById", projection)
        self.assertNotIn("EVIDENCE A SECRET", str(projection))

    def test_claimant_gets_own_status_and_confirmed_appointment_only(self) -> None:
        user = CurrentUser(user_id="claimant-a", display_name="", role="claimant",
                           permissions=frozenset({"claimant:read-own-status", "claimant:read-own-appointment"}))
        projection = project_workspace(self.session, user, sample_state())
        cases = projection["claimantView"]["examinations"]
        self.assertEqual([row["id"] for row in cases], ["esr-a"])
        self.assertEqual(cases[0]["appointments"][0]["status"], "confirmed-locally")
        self.assertNotIn("dbqsById", projection)
        self.assertNotIn("clinicalNotes", str(projection))
        self.assertNotIn("veteran-a", str(projection))

    def test_active_command_registry_has_explicit_permission_policy(self) -> None:
        from app.api.workspace import COMMAND_ROLES
        missing = {
            action for action, workflow_role in COMMAND_ROLES.items()
            if action not in ACTION_PERMISSION and workflow_role not in WORKFLOW_PERMISSION
        }
        self.assertEqual(missing, set())

    def test_engine_cannot_change_an_existing_case_outside_command_scope(self) -> None:
        before = sample_state()
        after = deepcopy(before)
        after["contentionsById"]["contention-a"]["title"] = "Authorized update"
        validate_engine_case_changes(before, after, {"esr-a"})
        after["contentionsById"]["contention-b"]["title"] = "Unrelated update"
        with self.assertRaises(SecurityRejection):
            validate_engine_case_changes(before, after, {"esr-a"})


if __name__ == "__main__":
    unittest.main()
