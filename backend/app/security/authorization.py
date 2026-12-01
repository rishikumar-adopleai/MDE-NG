"""Server-side authorization for workspace records.

Workspace state is an aggregate for workflow compatibility. This module maps
aggregate entities to their ESR owner, then builds a fresh case-scoped view.
Unknown/unlinked entities are omitted from a principal's response.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import CurrentUser
from app.models import (CaseAccessGrant, CaseOrganization, ClaimantIdentityBinding,
                        ExaminerIdentityBinding,
                        Organization, StaffOrganizationMembership, Stage3Examiner,
                        VAOrganizationScope)
from app.security.errors import PublicError, SecurityRejection
from app.security.privacy import project_fields, redact_text
from app.security.privacy_fields import RECORD_FIELDS, project_record


def _value_esr(value: Any, esr_ids: set[str]) -> str | None:
    if not isinstance(value, Mapping):
        return None
    direct = value.get("esrId") or value.get("originalEsrId") or value.get("sourceEsrId")
    if isinstance(direct, str) and direct in esr_ids:
        return direct
    return None


def _ownership(state: Mapping[str, Any]) -> tuple[dict[str, str], set[str]]:
    esrs = state.get("esrsById") or {}
    esr_ids = set(esrs) if isinstance(esrs, Mapping) else set()
    owners: dict[str, set[str]] = {str(esr): {str(esr)} for esr in esr_ids}
    anchors = set(map(str, esr_ids))
    entities: dict[str, Mapping[str, Any]] = {}
    edges: dict[str, set[str]] = {}
    for key, collection in state.items():
        if not isinstance(collection, Mapping) or key.endswith("View"):
            continue
        for entity_key, value in collection.items():
            if not isinstance(value, Mapping):
                continue
            identifier = str(value.get("id") or value.get("esrId") or entity_key)
            entities[identifier] = value
            links: set[str] = set()
            for field, item in value.items():
                if field == "esrId" or field.endswith("EsrId"):
                    if isinstance(item, str):
                        links.add(item)
                elif field.endswith("Id") and isinstance(item, str):
                    links.add(item)
                elif field.endswith("Ids") and isinstance(item, list):
                    links.update(i for i in item if isinstance(i, str))
            edges[identifier] = links
            direct = _value_esr(value, esr_ids)
            if direct:
                owners.setdefault(identifier, set()).add(direct)
                anchors.add(identifier)
            elif str(entity_key) in esr_ids:
                owners.setdefault(identifier, set()).add(str(entity_key))
                anchors.add(identifier)

    # Propagate an ESR owner through explicit aggregate references only.
    changed = True
    while changed:
        changed = False
        for identifier, links in edges.items():
            if identifier in owners:
                for link in links:
                    if link in entities and link not in anchors:
                        old_size = len(owners.get(link, set()))
                        owners.setdefault(link, set()).update(owners[identifier])
                        changed |= len(owners[link]) != old_size
            linked_owners = set().union(*(owners.get(link, set()) for link in links)) if links else set()
            if linked_owners and identifier not in anchors:
                old_size = len(owners.get(identifier, set()))
                owners.setdefault(identifier, set()).update(linked_owners)
                changed |= len(owners[identifier]) != old_size
    owner = {key: next(iter(value)) for key, value in owners.items() if len(value) == 1}
    return owner, esr_ids


def authorized_esr_ids(db: Session, user: CurrentUser, state: Mapping[str, Any]) -> set[str]:
    esrs = state.get("esrsById") or {}
    if not isinstance(esrs, Mapping):
        return set()
    if user.role == "staff":
        if "case:read" not in user.permissions:
            return set()
        grants = set(db.scalars(
            select(CaseAccessGrant.esr_id)
            .join(CaseOrganization, (CaseOrganization.esr_id == CaseAccessGrant.esr_id)
                  & (CaseOrganization.organization_id == CaseAccessGrant.organization_id))
            .join(StaffOrganizationMembership, (StaffOrganizationMembership.account_id == CaseAccessGrant.account_id)
                  & (StaffOrganizationMembership.organization_id == CaseAccessGrant.organization_id))
            .join(Organization, Organization.organization_id == CaseAccessGrant.organization_id)
            .where(CaseAccessGrant.account_id == user.user_id,
                   CaseAccessGrant.active == 1,
                   StaffOrganizationMembership.active == 1,
                   Organization.active == 1)
        ).all())
        return grants & set(esrs)
    if user.role == "va":
        if "va:monitor" not in user.permissions and "va:review-results" not in user.permissions:
            return set()
        scoped_orgs = set(db.scalars(select(VAOrganizationScope.organization_id)
            .join(Organization, Organization.organization_id == VAOrganizationScope.organization_id).where(
            VAOrganizationScope.account_id == user.user_id,
            VAOrganizationScope.active == 1,
            Organization.active == 1,
        )).all())
        visible: set[str] = set()
        if scoped_orgs:
            visible = set(db.scalars(select(CaseOrganization.esr_id).where(
                CaseOrganization.organization_id.in_(scoped_orgs),
                CaseOrganization.esr_id.in_(set(map(str, esrs))),
            )).all())
        return visible
    if user.role == "claimant":
        if "claimant:read-own-status" not in user.permissions:
            return set()
        binding = db.get(ClaimantIdentityBinding, user.user_id)
        if binding is None or not binding.active:
            return set()
        visible = set()
        for esr_id, record in esrs.items():
            if not isinstance(record, Mapping):
                continue
            # This identifier must be written only through the trusted binding workflow.
            veteran_id = record.get("veteranId") or record.get("veteranRecordId")
            if veteran_id == binding.veteran_record_id:
                visible.add(str(esr_id))
        return visible
    return set()


def project_workspace(db: Session, user: CurrentUser, state: dict[str, Any],
                      *, only_esr: str | None = None) -> dict[str, Any]:
    allowed = authorized_esr_ids(db, user, state)
    if only_esr is not None:
        allowed &= {only_esr}
    esrs = state.get("esrsById") or {}
    if user.role == "claimant":
        appointments = state.get("appointmentsById") or {}
        claimant_cases = []
        for esr_id in allowed:
            case = esrs.get(esr_id) or {}
            appointments_for_case = [
                {
                    "id": appointment.get("id"),
                    "startsAt": appointment.get("startsAt"),
                    "endsAt": appointment.get("endsAt"),
                    "modality": appointment.get("modality"),
                    "status": appointment.get("status"),
                }
                for appointment in appointments.values()
                if isinstance(appointment, Mapping)
                and "claimant:read-own-appointment" in user.permissions
                and appointment.get("esrId") == esr_id
                and appointment.get("status") in {"confirmed-locally", "completed"}
            ]
            claimant_cases.append({
                "id": esr_id,
                "status": case.get("status") or case.get("intakeStatus"),
                "appointments": appointments_for_case,
            })
        return project_fields({"revision": state.get("revision", 0), "claimantView": {"examinations": claimant_cases}})
    if user.role == "va":
        government_cases = []
        for esr_id in allowed:
            case = esrs.get(esr_id) or {}
            government_cases.append({
                "id": esr_id,
                "reference": case.get("reference") or case.get("esrReference"),
                "status": case.get("status") or case.get("intakeStatus"),
                "priority": case.get("priority"),
                "submittedAt": case.get("submittedAt"),
                "reviewStatus": case.get("vaReviewStatus"),
            })
        return project_fields({"revision": state.get("revision", 0), "vaView": {"examinations": government_cases}})
    owner, esr_ids = _ownership(state)
    if not allowed:
        # Preserve only revision metadata; do not leak global counts or queue data.
        return {key: state[key] for key in ("revision",) if key in state}

    from app.services.workspace_store import WORKSPACE_MAPS

    projected: dict[str, Any] = {key: {} for key in WORKSPACE_MAPS}
    projected["revision"] = state.get("revision", 0)
    stage_map_permissions = {
        "documentsById": "document:read", "sourceDocumentsById": "document:read",
        "evidenceById": "document:read", "evidenceDocumentsById": "document:read",
        "intakeExceptionsById": "document:read", "clinicalFactsById": "clinical:read",
        "dbqVersionsById": "clinical:read", "aiInsightsById": "ai:review",
        "triageDossiersByEsrId": "triage:prepare", "resultsPackagesById": "delivery:prepare",
        "deliveryEventsById": "delivery:prepare", "correctionRequestsById": "qa:review",
        "dbqsById": "clinical:read", "diagnosticOrdersById": "clinical:read",
        "diagnosticResultsById": "clinical:read", "qaReviewsById": "qa:review",
        "qaFindingsById": "qa:review", "qaAuditById": "qa:review",
        "communicationsById": "appointment:manage", "outreachAttemptsById": "appointment:manage",
    }
    collections = {*WORKSPACE_MAPS, "clinicalFactsById", "triageDossiersByEsrId",
                   "reworkAnalyticsById"}
    for key in collections:
        value = state.get(key)
        if isinstance(value, Mapping):
            required = stage_map_permissions.get(key)
            if required and required not in user.permissions:
                continue
            scoped = {}
            for entity_key, entity in value.items():
                entity_id = str(entity.get("id") or entity.get("esrId") or entity_key) if isinstance(entity, Mapping) else str(entity_key)
                entity_owner = owner.get(entity_id)
                if str(entity_key) in esr_ids:
                    entity_owner = str(entity_key)
                if entity_owner in allowed:
                    scoped[entity_key] = _remove_disallowed_links(entity, allowed, user.permissions, owner)
            if scoped:
                projected[key] = scoped
        elif isinstance(value, list):
            projected[key] = [_remove_disallowed_links(item, allowed, user.permissions, owner)
                              for item in value if _value_esr(item, esr_ids) in allowed]
    # An original request and its rework can share a Veteran. Keep the
    # display identity linked to each visible ESR without exposing other
    # fields from a Veteran record that has no single case owner.
    veterans = state.get("veteransById") or {}
    for esr_id, visible_esr in projected["esrsById"].items():
        veteran_id = esrs[esr_id].get("veteranId")
        record = veterans.get(veteran_id)
        if not isinstance(record, Mapping):
            continue
        visible_esr["veteranId"] = veteran_id
        projected["veteransById"].setdefault(veteran_id, {
            "id": veteran_id,
            **{field: record[field] for field in ("displayName", "initials") if isinstance(record.get(field), str)},
        })
    if projected.get("aiInsightsById"):
        from app.security.documents.access import evidence_context_version

        projected["aiInsightsById"] = {
            insight_id: insight for insight_id, insight in projected["aiInsightsById"].items()
            if not insight.get("documentReview") or (
                "document:read" in user.permissions and insight.get("esrId") in allowed
                and insight.get("evidenceVersion") == evidence_context_version(state, insight["esrId"])
            )
        }
    if projected.get("evidenceDocumentsById"):
        from app.security.documents.storage import restrict_evidence_projection

        restrict_evidence_projection(db, projected)
    disclosed = {
        key: {item_id: project_record(key, item) for item_id, item in collection.items()
              if isinstance(item, dict)}
        for key, collection in projected.items()
        if key in RECORD_FIELDS and isinstance(collection, dict)
    }
    disclosed["revision"] = projected["revision"]
    # Contact details are a scheduling disclosure, separate from display identity.
    for veteran_id, item in disclosed["veteransById"].items():
        if "appointment:read" not in user.permissions:
            for field in ("city", "stateCode", "postalCode", "homeFacilityId", "travelLimitMiles",
                          "accessibilityNeeds", "examinerPreference", "reserveSchedulingAllowed"):
                item.pop(field, None)
        if "appointment:manage" in user.permissions:
            source = veterans.get(veteran_id) or {}
            for field in ("phone", "email", "city", "stateCode", "postalCode"):
                value = source.get(field)
                if isinstance(value, str) and len(value) <= 254:
                    item[field] = redact_text(value, contacts=False)
    return disclosed


def _remove_disallowed_links(value: Any, allowed: set[str], permissions: frozenset[str],
                             owner: Mapping[str, str]) -> Any:
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            normalized = key.casefold()
            if "esr" in normalized and normalized.endswith("id"):
                if isinstance(item, str) and item not in allowed:
                    continue
            if normalized.endswith("id") and isinstance(item, str) and item in owner and owner[item] not in allowed:
                continue
            if normalized.endswith("ids") and isinstance(item, list):
                item = [entry for entry in item if not isinstance(entry, str)
                        or entry not in owner or owner[entry] in allowed]
            if not ({"document:read"} <= permissions) and any(
                term in normalized for term in ("document", "evidence", "sourcefile", "attachment")
            ):
                continue
            if "clinical:read" not in permissions and any(
                term in normalized for term in ("clinical", "dbq", "diagnostic", "medicalreview", "diagnosis")
            ):
                continue
            if "qa:review" not in permissions and any(
                term in normalized for term in ("qa", "finding", "reviewresult")
            ):
                continue
            if "ai:review" not in permissions and (
                normalized.startswith(("aiinsight", "aiaudit", "aisummary", "aireview"))
                or "prompt" in normalized
            ):
                continue
            if key in {"linkedEsrId", "sourceEsrId", "originalEsrId", "relatedEsrId"}:
                if isinstance(item, str) and item not in allowed:
                    continue
            cleaned[key] = _remove_disallowed_links(item, allowed, permissions, owner)
        return cleaned
    if isinstance(value, list):
        return [_remove_disallowed_links(item, allowed, permissions, owner) for item in value]
    return value


def require_case_access(db: Session, user: CurrentUser, esr_id: str, state: Mapping[str, Any]) -> None:
    if esr_id not in authorized_esr_ids(db, user, state):
        # Same response for unknown and inaccessible ESRs.
        raise SecurityRejection(404, "case_access_denied", "Case not found.")


def require_permission(user: CurrentUser, permission: str) -> None:
    if permission not in user.permissions:
        raise PublicError(403, "This operation is not permitted.")


def revalidate_staff_access(db: Session, user: CurrentUser, state: Mapping[str, Any],
                            targets: set[str]) -> None:
    if staff_workspace_snapshot(user.user_id) != user.permissions:
        raise SecurityRejection(403, "staff_authority_changed", "Your workspace permissions changed. Sign in again.")
    if targets and not targets.issubset(authorized_esr_ids(db, user, state)):
        raise SecurityRejection(404, "case_access_denied", "Case not found.")


def staff_workspace_snapshot(account_id: str) -> frozenset[str] | None:
    from app.core.config import settings
    from app.security.roles import workspace_modes, workspace_permissions
    from app.services.accounts import authorization_snapshot

    snapshot = authorization_snapshot(account_id)
    if snapshot is None:
        return None
    role, permissions = snapshot
    if role == "staff":
        return permissions
    if settings.app_env == "dev" and "staff" in workspace_modes(role, permissions):
        return workspace_permissions("staff", permissions)
    return None


def validate_engine_case_changes(before: Mapping[str, Any], after: Mapping[str, Any],
                                 targets: set[str]) -> None:
    owners, esrs = _ownership(before)
    for collection, records in before.items():
        updated = after.get(collection)
        if not collection.endswith(("ById", "ByEsrId")) or not isinstance(records, Mapping):
            continue
        updated = updated if isinstance(updated, Mapping) else {}
        for key, record in records.items():
            direct = _value_esr(record, esrs)
            owner = direct or owners.get(key)
            if owner and owner not in targets and record != updated.get(key):
                raise SecurityRejection(409, "workflow_scope_violation", "The operation would change a case outside its scope.")


def resolve_entity_esr(state: Mapping[str, Any], target_id: str) -> str | None:
    owner, _ = _ownership(state)
    return owner.get(target_id)


def resolve_argument_esrs(state: Mapping[str, Any], args: Any) -> set[str]:
    owner, esr_ids = _ownership(state)
    found: set[str] = set()

    def visit(value: Any) -> None:
        if isinstance(value, str):
            if value in esr_ids:
                found.add(value)
            elif value.split("::", 1)[0] in owner:
                found.add(owner[value.split("::", 1)[0]])
        elif isinstance(value, Mapping):
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(args)
    return found


def require_clinical_assignment(
    db: Session, user: CurrentUser, state: Mapping[str, Any], target_id: str
) -> None:
    binding = db.get(ExaminerIdentityBinding, user.user_id)
    if user.role != "staff" or binding is None or not binding.active:
        raise PublicError(403, "Verified examiner assignment is required.")
    target = None
    exam = None
    for key in ("dbqsById", "diagnosticOrdersById", "examinationsById"):
        target = (state.get(key) or {}).get(target_id)
        if target:
            if key == "examinationsById":
                exam = target
            else:
                exam_id = target.get("examinationId")
                if key == "dbqsById" and not exam_id:
                    exam_id = target.get("examId")
                exam = (state.get("examinationsById") or {}).get(exam_id or "")
            break
    if (not isinstance(exam, Mapping) or exam.get("examinerId") != binding.examiner_id
            or target.get("esrId") != exam.get("esrId")):
        raise PublicError(404, "Examination not found.")
    esr_id = str(exam.get("esrId") or "")
    require_case_access(db, user, esr_id, state)
    roster = db.get(Stage3Examiner, binding.examiner_id)
    if roster is None or roster.status != "active" or roster.license_status.casefold() != "active":
        raise PublicError(403, "Active examiner roster credentials are required.")


def verified_examiner_id(db: Session, user_id: str) -> str | None:
    binding = db.get(ExaminerIdentityBinding, user_id)
    return binding.examiner_id if binding and binding.active else None
