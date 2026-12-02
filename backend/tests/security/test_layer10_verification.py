import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from app.core.config import Settings
from app.models import ClaimantIdentityBinding, VAOrganizationScope, WorkspaceSnapshot
from app.services.accounts import create_account
from app.services.intake_store import add_case
from app.services.workspace_store import WORKSPACE_ID, empty_workspace
from scripts.security_verify import isolated_environment
from sqlalchemy import text
from sqlalchemy.orm import Session

from security import test_layer9_audit as audit_fixture
from security import test_request_security as security_fixture


class VerificationControlsTests(unittest.TestCase):
    def test_scoped_portal_reads_record_actual_case_counts(self):
        fixture = audit_fixture.AuditTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        visible, _ = fixture.seed()
        va = create_account("va@verification.invalid", security_fixture.PASSWORD, role="va")
        claimant = create_account(
            "claimant@verification.invalid", security_fixture.PASSWORD, role="claimant",
        )
        with Session(fixture.fixture.engine) as db:
            snapshot = db.get(WorkspaceSnapshot, WORKSPACE_ID)
            db.add(VAOrganizationScope(
                account_id=va, organization_id="fixture-org", granted_by=fixture.actor,
            ))
            db.add(ClaimantIdentityBinding(
                account_id=claimant,
                veteran_record_id=snapshot.state["esrsById"][visible]["veteranId"],
                verified_by=fixture.actor,
            ))
            db.commit()
        for role, actor in (("va", va), ("claimant", claimant)):
            client = fixture.fixture.new_client(fixture.fixture.app)
            fixture.fixture.sign_in(client, actor)
            response = client.get("/api/workspace")
            self.assertEqual(response.status_code, 200)
            exams = response.json()[f"{role}View"]["examinations"]
            self.assertEqual([row["id"] for row in exams], [visible])
        entries = fixture.workspace_events()
        self.assertEqual([(row["role"], row["operation"], row["count"]) for row in entries],
                         [("va", "workspace_projection", 1),
                          ("claimant", "workspace_projection", 1)])

    def test_test_runner_uses_new_paths_and_excludes_inherited_credentials(self):
        with (
            TemporaryDirectory(prefix="mde-security-") as folder,
            patch.dict(
                "os.environ",
                {"AZURE_OPENAI_API_KEY": "fixture", "AWS_SESSION_TOKEN": "fixture"},
            ),
        ):
            work = Path(folder)
            environment = isolated_environment(work)
            self.assertEqual(environment["AUTH_DATABASE_PATH"], str(work / "account.sqlite3"))
            self.assertEqual(environment["INTAKE_PROVIDER"], "local")
            self.assertEqual(environment["AZURE_OPENAI_API_KEY"], "")
            self.assertNotIn("AWS_SESSION_TOKEN", environment)
            (work / "existing.sqlite3").touch()
            with self.assertRaises(ValueError):
                isolated_environment(work)

    def test_settings_representation_omits_the_signing_secret(self):
        synthetic = "fixture-signing-secret-never-for-logs"
        settings = Settings(_env_file=None, jwt_secret=synthetic)
        self.assertNotIn(synthetic, repr(settings))
        self.assertNotIn(synthetic, str(settings))
        self.assertEqual(settings.jwt_secret, synthetic)

    def test_preserved_command_records_disclosure_on_success_and_replay(self):
        fixture = audit_fixture.AuditTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.grant({"appointment:manage", "case:read"})
        state = empty_workspace()
        case_id = add_case(
            state,
            "Synthetic Case",
            ["Synthetic condition"],
            fixture.actor,
            audit_fixture.TIME,
        )["id"]
        with Session(fixture.fixture.engine) as db:
            fixture.fixture.assign_fixture(db, fixture.actor, case_id)
            db.add(WorkspaceSnapshot(id=WORKSPACE_ID, revision=0, state=state))
            db.commit()
        headers = {**fixture.fixture.csrf_headers(), "Idempotency-Key": str(uuid4())}
        request = {"action": "setSchedulingDistanceLimit", "args": [45], "revision": 0}
        for _ in range(2):
            response = fixture.client.post("/api/workspace/commands", headers=headers, json=request)
            self.assertEqual(response.status_code, 200)
            self.assertIn(case_id, response.json()["state"]["esrsById"])
        with Session(fixture.fixture.engine) as db:
            events = [
                json.loads(value)
                for value in db.scalars(
                    text(
                        "SELECT payload FROM audit_chain_entries ORDER BY sequence",
                    )
                )
            ]
        self.assertEqual(
            [event["operation"] for event in events],
            [
                "setSchedulingDistanceLimit",
                "workflow_response_projection",
                "workflow_replay_projection",
            ],
        )
        self.assertTrue(all(event["count"] == 1 and event["scope_digest"] for event in events[1:]))
        self.assertEqual(events[1]["scope_digest"], events[2]["scope_digest"])
