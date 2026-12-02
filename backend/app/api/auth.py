from sqlite3 import IntegrityError
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.core.config import settings
from app.core.database import get_db
from app.core.security import CurrentUser, cookie_security, get_current_user, validate_origin
from app.security.authentication_events import auth_event
from app.security.audit.capture import capture
from app.security.errors import PublicError, SecurityRejection
from app.security.password_policy import PASSWORD_INPUT_LIMIT, PasswordPolicyError
from app.security.policy import CSRF_COOKIE, csrf_nonce, csrf_token, opaque_id
from app.models import (CaseAccessGrant, CaseOrganization, ClaimantIdentityBinding, ExaminerIdentityBinding,
                        Organization, StaffOrganizationMembership, VAOrganizationScope,
                        Stage3Examiner)
from app.security.roles import PERMISSIONS, workspace_modes
from app.services.accounts import account_role, authorization_snapshot
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.services.accounts import (
    SESSION_COOKIE,
    AccountRole,
    account_identifier,
    authenticate,
    change_password,
    create_account,
    create_session,
    record_session_activity,
    revoke_all_sessions,
    revoke_session,
    update_account,
    grant_account_permissions,
)
from app.services.workspace_store import get_state


def require_local_auth(request: Request) -> None:
    if settings.app_env != "dev":
        raise PublicError(404, "Account sign-in is unavailable through this service.")
    validate_origin(request)
    cookie_security(request)


router = APIRouter(
    prefix="/auth", tags=["Authentication"], dependencies=[Depends(require_local_auth)]
)
AuthenticatedUser = Annotated[CurrentUser, Depends(get_current_user)]


class AuthInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(AuthInput):
    email: str = Field(min_length=3, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=PASSWORD_INPUT_LIMIT)


class PasswordChange(AuthInput):
    currentPassword: SecretStr = Field(min_length=1, max_length=PASSWORD_INPUT_LIMIT)
    newPassword: SecretStr = Field(min_length=1, max_length=PASSWORD_INPUT_LIMIT)


class AccountChange(AuthInput):
    active: bool | None = Field(default=None, strict=True)
    role: AccountRole | None = None


class OrganizationInput(AuthInput):
    organizationId: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._:-]+$")
    name: str = Field(min_length=1, max_length=200)


class StaffCaseGrant(AuthInput):
    accountId: UUID
    organizationId: str = Field(min_length=1, max_length=80)


class OrganizationBinding(AuthInput):
    organizationId: str = Field(min_length=1, max_length=80)


class ClaimantBinding(AuthInput):
    veteranRecordId: str = Field(min_length=1, max_length=100)


class ExaminerBinding(AuthInput):
    examinerId: str = Field(min_length=1, max_length=64)


def _require_admin(user: CurrentUser, permission: str) -> None:
    if user.role != "admin" or permission not in user.permissions:
        raise PublicError(403, "This administrative operation is not permitted.")


def _cookie_attributes(request: Request) -> dict:
    return {
        "path": "/",
        "httponly": True,
        "secure": request.scope.get("scheme") == "https",
        "samesite": "strict",
    }


def _clear_cookies(request: Request, response: Response) -> None:
    for cookie in (SESSION_COOKIE, CSRF_COOKIE):
        response.delete_cookie(cookie, **_cookie_attributes(request))


def _session_token(request: Request) -> str:
    return request.cookies.get(SESSION_COOKIE, "")


def _set_session(
    request: Request,
    response: Response,
    account_id: str,
    *,
    expected_epoch: int = 0,
    login: bool = False,
) -> dict[str, bool]:
    token = create_session(account_id, _session_token(request), expected_epoch=expected_epoch, login=login)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_lifetime_seconds,
        **_cookie_attributes(request),
    )
    nonce, _ = csrf_nonce(request, rotate=True)
    response.set_cookie(CSRF_COOKIE, nonce, **_cookie_attributes(request))
    return {"ok": True}


@router.get("/csrf")
def issue_csrf_token(request: Request, response: Response) -> dict[str, str]:
    nonce, needs_cookie = csrf_nonce(request)
    if needs_cookie:
        response.set_cookie(CSRF_COOKIE, nonce, **_cookie_attributes(request))
    token = _session_token(request)
    if token and getattr(request.state, "verified_user", None) is None:
        response.delete_cookie(SESSION_COOKIE, **_cookie_attributes(request))
        token = ""
    return {"csrfToken": csrf_token(nonce, token, cookie_security(request))}


@router.post("/signup", status_code=201)
def signup(body: Credentials, request: Request, response: Response) -> dict[str, bool]:
    if settings.auth_registration_mode != "self-register":
        raise SecurityRejection(
            403, "registration_disabled", "Account registration is unavailable."
        )
    try:
        account_id = create_account(body.email, body.password.get_secret_value())
    except IntegrityError:
        raise PublicError(409, "Could not create this account. Try signing in.") from None
    except PasswordPolicyError as exc:
        raise PublicError(422, str(exc)) from None
    except ValueError:
        raise PublicError(422, "Enter a valid email address.") from None
    return _set_session(request, response, account_id)


@router.post("/login")
def login(body: Credentials, request: Request, response: Response) -> dict[str, bool]:
    account_key = opaque_id("login", account_identifier(body.email))
    request.app.state.request_limiter.check(
        "login_account", account_key, settings.login_account_rate_per_minute
    )
    identity = authenticate(body.email, body.password.get_secret_value())
    if identity is None:
        raise PublicError(401, "Email or password is incorrect.")
    result = _set_session(request, response, identity.id, expected_epoch=identity.epoch, login=True)
    auth_event("authentication_succeeded", "password_verified", identity.id)
    return result


@router.post("/activity")
def activity(request: Request, user: AuthenticatedUser) -> dict[str, bool]:
    record_session_activity(_session_token(request), user.user_id)
    return {"ok": True}


@router.post("/logout")
def logout(request: Request, response: Response, user: AuthenticatedUser) -> dict[str, bool]:
    revoke_session(_session_token(request), user.user_id)
    _clear_cookies(request, response)
    return {"ok": True}


@router.post("/logout-all")
def logout_all(request: Request, response: Response, user: AuthenticatedUser) -> dict[str, bool]:
    revoke_all_sessions(_session_token(request))
    _clear_cookies(request, response)
    return {"ok": True}


@router.post("/password")
def password(
    body: PasswordChange, request: Request, response: Response, user: AuthenticatedUser
) -> dict[str, bool]:
    request.app.state.request_limiter.check(
        "password_change",
        opaque_id("actor", user.user_id),
        settings.login_account_rate_per_minute,
    )
    try:
        change_password(
            _session_token(request),
            body.currentPassword.get_secret_value(),
            body.newPassword.get_secret_value(),
        )
    except PasswordPolicyError as exc:
        raise PublicError(422, str(exc)) from None
    _clear_cookies(request, response)
    return {"ok": True}


@router.patch("/accounts/{account_id}")
def account_lifecycle(
    account_id: UUID, body: AccountChange, request: Request, user: AuthenticatedUser
) -> dict[str, bool]:
    _require_admin(user, "account:manage")
    if body.active is None and body.role is None:
        raise PublicError(422, "Choose an account status or role.")
    update_account(_session_token(request), str(account_id), active=body.active, role=body.role)
    return {"ok": True}


class PermissionChange(AuthInput):
    permissions: set[str] = Field(max_length=80)


@router.put("/accounts/{account_id}/permissions")
def account_permissions_update(
    account_id: UUID, body: PermissionChange, request: Request, user: AuthenticatedUser
) -> dict[str, bool]:
    _require_admin(user, "permission:manage")
    grant_account_permissions(_session_token(request), str(account_id), body.permissions)
    return {"ok": True}


@router.get("/me")
def current_identity(user: AuthenticatedUser, db: Session = Depends(get_db)) -> dict:
    if user.workspace_modes and user.role != "admin":
        capture(db, user, "authorization.workspace", "select_workspace")
        db.commit()
    return {"id": user.user_id, "displayName": user.display_name,
            "role": user.role, "permissions": sorted(user.permissions),
            "workspaceModes": user.workspace_modes}


def _eligible_scope_target(account_id: str, role: str, actor: CurrentUser) -> bool:
    if account_role(account_id) == role:
        return True
    if actor.user_id == account_id:
        return False
    snapshot = authorization_snapshot(account_id)
    return bool(snapshot and role in workspace_modes(*snapshot))


@router.get("/workspace-overview")
def development_workspace_overview(user: AuthenticatedUser, db: Session = Depends(get_db)) -> dict:
    _require_admin(user, "workspace:overview")
    state = get_state(db, initialize=False)
    synthetic_cases = {
        esr_id for esr_id, case in (state.get("esrsById") or {}).items()
        if case.get("isSimulated") is True
    }
    stage_counts = dict.fromkeys(
        ("Intake", "Medical Triage", "Scheduling", "Clinical Evaluation",
         "Internal QA", "VA Delivery & Review"), 0,
    )
    for item in (state.get("workItemsById") or {}).values():
        stage = item.get("stage")
        if (stage in stage_counts and item.get("esrId") in synthetic_cases
                and item.get("status") not in {"completed", "cancelled"}):
            stage_counts[stage] += 1
    return {"caseCount": len(synthetic_cases), "stageCounts": stage_counts}


@router.post("/organizations", status_code=201)
def create_organization(body: OrganizationInput, user: AuthenticatedUser,
                        db: Session = Depends(get_db)) -> dict[str, bool]:
    _require_admin(user, "assignment:manage")
    if db.get(Organization, body.organizationId):
        raise PublicError(409, "Organization identifier already exists.")
    db.add(Organization(organization_id=body.organizationId, name=body.name.strip()))
    capture(db, user, "administration.relationship", "organization_created",
            organization=body.organizationId)
    db.commit()
    auth_event("organization_scope_created", "administrator_created_organization_scope", user.user_id)
    return {"ok": True}


@router.put("/cases/{esr_id}/grant")
def grant_staff_case(esr_id: str, body: StaffCaseGrant, user: AuthenticatedUser,
                     db: Session = Depends(get_db)) -> dict[str, bool]:
    _require_admin(user, "assignment:manage")
    target_id = str(body.accountId)
    if not _eligible_scope_target(target_id, "staff", user):
        raise PublicError(404, "Staff account not found.")
    organization = db.get(Organization, body.organizationId)
    if organization is None or not organization.active:
        raise PublicError(404, "Organization scope not found.")
    state = get_state(db, initialize=False)
    if esr_id not in (state.get("esrsById") or {}):
        raise PublicError(404, "Case not found.")
    case_org = db.get(CaseOrganization, esr_id)
    if case_org and case_org.organization_id != body.organizationId:
        raise PublicError(409, "Case already belongs to another organization scope.")
    if case_org is None:
        db.add(CaseOrganization(esr_id=esr_id, organization_id=body.organizationId,
                                 assigned_by=user.user_id))
        db.flush()
    membership = db.scalar(select(StaffOrganizationMembership).where(
        StaffOrganizationMembership.account_id == target_id,
        StaffOrganizationMembership.organization_id == body.organizationId,
        StaffOrganizationMembership.active == 1,
    ))
    if membership is None:
        db.add(StaffOrganizationMembership(account_id=target_id,
                                           organization_id=body.organizationId))
        capture(db, user, "administration.relationship", "organization_membership_created",
                organization=body.organizationId, resource=target_id)
    grant = db.scalar(select(CaseAccessGrant).where(
        CaseAccessGrant.account_id == target_id,
        CaseAccessGrant.esr_id == esr_id,
        CaseAccessGrant.active == 1,
    ))
    if grant is None:
        db.add(CaseAccessGrant(account_id=target_id, esr_id=esr_id,
                               organization_id=body.organizationId, granted_by=user.user_id))
        capture(db, user, "administration.relationship", "case_granted",
                esr=esr_id, resource=target_id, resulting_state="active")
    db.commit()
    auth_event("case_access_granted", "administrator_granted_case_access", user.user_id)
    return {"ok": True}


@router.delete("/cases/{esr_id}/grant/{account_id}")
def revoke_staff_case(esr_id: str, account_id: UUID, user: AuthenticatedUser,
                      db: Session = Depends(get_db)) -> dict[str, bool]:
    _require_admin(user, "assignment:manage")
    grant = db.scalar(select(CaseAccessGrant).where(
        CaseAccessGrant.account_id == str(account_id),
        CaseAccessGrant.esr_id == esr_id,
        CaseAccessGrant.active == 1,
    ))
    if grant is None:
        raise PublicError(404, "Case assignment not found.")
    grant.active = False
    capture(db, user, "administration.relationship", "case_revoked",
            esr=esr_id, resource=str(account_id), resulting_state="inactive")
    db.commit()
    auth_event("case_access_revoked", "administrator_revoked_case_access", user.user_id)
    return {"ok": True}


@router.put("/accounts/{account_id}/va-scope")
def grant_va_scope(account_id: UUID, body: OrganizationBinding, user: AuthenticatedUser,
                   db: Session = Depends(get_db)) -> dict[str, bool]:
    _require_admin(user, "assignment:manage")
    if not _eligible_scope_target(str(account_id), "va", user):
        raise PublicError(404, "VA account not found.")
    if db.get(Organization, body.organizationId) is None:
        raise PublicError(404, "Organization scope not found.")
    existing = db.scalar(select(VAOrganizationScope).where(
        VAOrganizationScope.account_id == str(account_id),
        VAOrganizationScope.organization_id == body.organizationId,
    ))
    if existing:
        existing.active = True
    else:
        db.add(VAOrganizationScope(account_id=str(account_id),
                                   organization_id=body.organizationId,
                                   granted_by=user.user_id))
    capture(db, user, "administration.relationship", "va_scope_granted",
            organization=body.organizationId, resource=str(account_id))
    db.commit()
    auth_event("va_scope_granted", "administrator_granted_va_organization_scope", user.user_id)
    return {"ok": True}


@router.delete("/accounts/{account_id}/va-scope/{organization_id}")
def revoke_va_scope(account_id: UUID, organization_id: str, user: AuthenticatedUser,
                    db: Session = Depends(get_db)) -> dict[str, bool]:
    _require_admin(user, "assignment:manage")
    scope = db.scalar(select(VAOrganizationScope).where(
        VAOrganizationScope.account_id == str(account_id),
        VAOrganizationScope.organization_id == organization_id,
        VAOrganizationScope.active == 1,
    ))
    if scope is None:
        raise PublicError(404, "VA organization scope not found.")
    scope.active = False
    capture(db, user, "administration.relationship", "va_scope_revoked",
            organization=organization_id, resource=str(account_id), resulting_state="inactive")
    db.commit()
    auth_event("va_scope_revoked", "administrator_revoked_va_organization_scope", user.user_id)
    return {"ok": True}


@router.put("/accounts/{account_id}/claimant-binding")
def bind_claimant(account_id: UUID, body: ClaimantBinding, user: AuthenticatedUser,
                  db: Session = Depends(get_db)) -> dict[str, bool]:
    _require_admin(user, "assignment:manage")
    if not _eligible_scope_target(str(account_id), "claimant", user):
        raise PublicError(404, "Claimant account not found.")
    state = get_state(db, initialize=False)
    if body.veteranRecordId not in (state.get("veteransById") or {}):
        raise PublicError(404, "Verified Veteran record not found.")
    duplicate = db.scalar(select(ClaimantIdentityBinding).where(
        ClaimantIdentityBinding.veteran_record_id == body.veteranRecordId,
        ClaimantIdentityBinding.account_id != str(account_id),
        ClaimantIdentityBinding.active == 1,
    ))
    if duplicate:
        raise PublicError(409, "Veteran record is already linked to another account.")
    current = db.get(ClaimantIdentityBinding, str(account_id))
    if current:
        current.active = False
    if current:
        current.veteran_record_id = body.veteranRecordId
        current.verified_by = user.user_id
        current.active = True
    else:
        db.add(ClaimantIdentityBinding(account_id=str(account_id),
                                       veteran_record_id=body.veteranRecordId,
                                       verified_by=user.user_id))
    capture(db, user, "administration.relationship", "claimant_bound", resource=str(account_id))
    db.commit()
    auth_event("claimant_identity_bound", "administrator_verified_claimant_binding", user.user_id)
    return {"ok": True}


@router.delete("/accounts/{account_id}/claimant-binding")
def unbind_claimant(account_id: UUID, user: AuthenticatedUser,
                    db: Session = Depends(get_db)) -> dict[str, bool]:
    _require_admin(user, "assignment:manage")
    binding = db.get(ClaimantIdentityBinding, str(account_id))
    if binding is None or not binding.active:
        raise PublicError(404, "Claimant identity binding not found.")
    binding.active = False
    capture(db, user, "administration.relationship", "claimant_unbound", resource=str(account_id))
    db.commit()
    auth_event("claimant_identity_unbound", "administrator_revoked_claimant_binding", user.user_id)
    return {"ok": True}


@router.put("/accounts/{account_id}/examiner-binding")
def bind_examiner(account_id: UUID, body: ExaminerBinding, user: AuthenticatedUser,
                  db: Session = Depends(get_db)) -> dict[str, bool]:
    _require_admin(user, "assignment:manage")
    if not _eligible_scope_target(str(account_id), "staff", user):
        raise PublicError(404, "Staff account not found.")
    if db.get(Stage3Examiner, body.examinerId) is None:
        raise PublicError(404, "Examiner roster identity not found.")
    duplicate = db.scalar(select(ExaminerIdentityBinding).where(
        ExaminerIdentityBinding.examiner_id == body.examinerId,
        ExaminerIdentityBinding.account_id != str(account_id),
        ExaminerIdentityBinding.active == 1,
    ))
    if duplicate:
        raise PublicError(409, "Examiner identity is already linked to another account.")
    current = db.get(ExaminerIdentityBinding, str(account_id))
    if current:
        current.active = False
    if current:
        current.examiner_id = body.examinerId
        current.verified_by = user.user_id
        current.active = True
    else:
        db.add(ExaminerIdentityBinding(account_id=str(account_id), examiner_id=body.examinerId,
                                       verified_by=user.user_id))
    capture(db, user, "administration.relationship", "examiner_bound", resource=str(account_id))
    db.commit()
    auth_event("examiner_identity_bound", "administrator_verified_examiner_binding", user.user_id)
    return {"ok": True}


@router.delete("/accounts/{account_id}/examiner-binding")
def unbind_examiner(account_id: UUID, user: AuthenticatedUser,
                    db: Session = Depends(get_db)) -> dict[str, bool]:
    _require_admin(user, "assignment:manage")
    binding = db.get(ExaminerIdentityBinding, str(account_id))
    if binding is None or not binding.active:
        raise PublicError(404, "Examiner identity binding not found.")
    binding.active = False
    capture(db, user, "administration.relationship", "examiner_unbound", resource=str(account_id))
    db.commit()
    auth_event("examiner_identity_unbound", "administrator_revoked_examiner_binding", user.user_id)
    return {"ok": True}
