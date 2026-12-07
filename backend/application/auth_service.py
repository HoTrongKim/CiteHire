"""Authentication, Identity, Profile, and Admin Operations Application Service (FR-01, FR-13, FR-14).

INVARIANT (C-02): Depends ONLY on Python stdlib and `domain.*` modules — zero framework/ORM imports.
"""
from __future__ import annotations

from typing import Any, Callable

from domain.entities import ActorContext
from domain.policies import AccessDeniedError, AccessPolicy, PIIRedactor
from domain.ports import GoogleUserInfo
from domain.repositories import IRepositoryUnitOfWork


class ServiceError(Exception):
    """Framework-agnostic application error mapped to HTTP status codes in Presentation."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class ValidationError(ServiceError):
    def __init__(self, detail: str = "Invalid request") -> None:
        super().__init__(400, detail)


class UnauthorizedError(ServiceError):
    def __init__(self, detail: str = "Invalid credentials") -> None:
        super().__init__(401, detail)


class ForbiddenError(ServiceError):
    def __init__(self, detail: str = "Access denied") -> None:
        super().__init__(403, detail)


class NotFoundError(ServiceError):
    def __init__(self, detail: str = "Resource not found") -> None:
        super().__init__(404, detail)


class ConflictError(ServiceError):
    def __init__(self, detail: str = "Conflict") -> None:
        super().__init__(409, detail)


class UnprocessableEntityError(ServiceError):
    def __init__(self, detail: str = "Unprocessable entity") -> None:
        super().__init__(422, detail)


class BadGatewayError(ServiceError):
    def __init__(self, detail: str = "Upstream response invalid") -> None:
        super().__init__(502, detail)


class ServiceUnavailableError(ServiceError):
    def __init__(self, detail: str = "Service temporarily unavailable") -> None:
        super().__init__(503, detail)


class GatewayTimeoutError(ServiceError):
    def __init__(self, detail: str = "Upstream service timeout") -> None:
        super().__init__(504, detail)


def audit_safe(
    repo: IRepositoryUnitOfWork,
    actor_id: int | None,
    action: str,
    *,
    org_id: int | None = None,
    outcome: str = "allowed",
    resource_ref: str | None = None,
    request_id: str | None = None,
    fail_closed: bool = False,
) -> Any:
    """Record a PII-redacted audit entry with optional fail-closed semantics (FR-13, RT-11)."""
    safe_action = PIIRedactor.redact_text(action)[:255]
    safe_resource = PIIRedactor.redact_text(resource_ref)[:120] if resource_ref else None
    try:
        return repo.record_audit(
            actor_id,
            safe_action,
            org_id=org_id,
            outcome=outcome,
            resource_ref=safe_resource,
            request_id=request_id,
        )
    except Exception as exc:
        if fail_closed:
            try:
                repo.rollback()
            except Exception:
                pass
            raise ServiceUnavailableError("Audit persistence unavailable") from exc
        raise


def commit_safe(repo: IRepositoryUnitOfWork, *, fail_closed_audit: bool = False) -> None:
    """Commit the current Unit-of-Work atomically, failing safely with 503 if audit commit fails."""
    try:
        repo.commit()
    except ServiceError:
        raise
    except Exception as exc:
        try:
            repo.rollback()
        except Exception:
            pass
        if fail_closed_audit:
            raise ServiceUnavailableError("Audit persistence unavailable") from exc
        raise


class AuthService:
    """Orchestrates account registration, login, RBAC checks, profiles, and admin user ops."""

    def __init__(
        self,
        repo: IRepositoryUnitOfWork,
        *,
        hash_password: Callable[[str], str] | None = None,
        verify_password: Callable[[str, str], bool] | None = None,
        issue_token: Callable[[int], str] | None = None,
    ) -> None:
        self._repo = repo
        self._hash_password = hash_password
        self._verify_password = verify_password
        self._issue_token = issue_token

    def actor_context(self, user: Any) -> ActorContext:
        org_id = self._repo.get_primary_org_id(user.id)
        return ActorContext(
            user_id=user.id,
            role=user.role,
            active=bool(user.active),
            org_id=org_id,
        )

    def require_role(self, user: Any, *roles: str, request_id: str | None = None) -> ActorContext:
        actor = self.actor_context(user)
        try:
            AccessPolicy.require_role(actor, *roles)
        except AccessDeniedError as exc:
            audit_safe(
                self._repo,
                user.id if user else None,
                f"denied role access (requires {','.join(roles)})",
                org_id=actor.org_id,
                outcome="denied",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            raise ForbiddenError("Access denied") from exc
        return actor

    def register(
        self,
        name: str,
        email: str,
        password: str,
        role: str,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        clean_email = (email or "").strip().lower()
        if role not in ("candidate", "recruiter") or len(password or "") < 8 or not clean_name:
            raise ValidationError("Invalid role, name or password (minimum 8 characters)")
        if len(clean_name) > 255 or len(password) > 1024:
            raise ValidationError("Invalid account details")
        if self._repo.get_user_by_email(clean_email) is not None:
            raise ConflictError("Email already registered")
        if self._hash_password is None:
            raise ServiceUnavailableError("Password hasher not configured")

        user = self._repo.create_user(
            email=clean_email,
            name=clean_name,
            password_hash=self._hash_password(password),
            role=role,
        )
        org_id: int | None = None
        if user.role == "recruiter":
            org = self._repo.create_organization(user.name)
            org_id = org.id
            self._repo.add_or_update_membership(org.id, user.id, role="recruiter", status="active")

        audit_safe(
            self._repo,
            user.id,
            f"register {user.role}",
            org_id=org_id,
            outcome="success",
            resource_ref=f"user:{user.id}",
            request_id=request_id,
        )
        self._repo.commit()
        return {"message": "Account created"}

    def login(
        self,
        email: str,
        password: str,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if self._verify_password is None or self._issue_token is None:
            raise ServiceUnavailableError("Authentication provider not configured")
        user = self._repo.get_user_by_email((email or "").strip().lower())
        if (
            not user
            or not user.active
            or not user.password_hash
            or str(user.password_hash).startswith("!")
            or not self._verify_password(password, user.password_hash)
        ):
            audit_safe(
                self._repo,
                user.id if user else None,
                "login failed",
                outcome="denied",
                request_id=request_id,
            )
            self._repo.commit()
            raise UnauthorizedError("Invalid credentials")

        token = self._issue_token(user.id)
        org_id = self._repo.get_primary_org_id(user.id)
        audit_safe(
            self._repo,
            user.id,
            "login",
            org_id=org_id,
            outcome="success",
            resource_ref=f"user:{user.id}",
            request_id=request_id,
        )
        self._repo.commit()
        return {
            "id": user.id,
            "token": token,
            "name": user.name,
            "role": user.role,
            "org_id": org_id,
            "avatar_url": getattr(user, "avatar_url", None),
            "auth_provider": getattr(user, "auth_provider", "local") or "local",
        }

    def login_with_google(
        self,
        userinfo: GoogleUserInfo,
        *,
        role: str = "candidate",
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if self._issue_token is None:
            raise ServiceUnavailableError("Authentication provider not configured")
        if role not in ("candidate", "recruiter"):
            raise ValidationError("Invalid role")

        clean_sub = (userinfo.sub or "").strip() if userinfo else ""
        clean_email = (userinfo.email or "").strip().lower() if userinfo else ""
        if not clean_sub or not clean_email:
            raise ValidationError("Google profile missing required sub or email")
        if not userinfo.email_verified:
            raise UnauthorizedError("Google email is not verified")

        clean_name = ((userinfo.name or "").strip() or clean_email.split("@", 1)[0])[:255]
        clean_avatar = userinfo.avatar_url.strip() if userinfo.avatar_url and userinfo.avatar_url.strip() else None

        user = self._repo.get_user_by_google_sub(clean_sub)
        if user is None:
            existing = self._repo.get_user_by_email(clean_email)
            if existing is not None:
                if not existing.active:
                    audit_safe(
                        self._repo,
                        existing.id,
                        "login google failed",
                        outcome="denied",
                        request_id=request_id,
                    )
                    self._repo.commit()
                    raise UnauthorizedError("Invalid credentials")
                user = self._repo.link_google_account(
                    existing.id,
                    clean_sub,
                    avatar_url=clean_avatar,
                )
            else:
                user = self._repo.create_user(
                    email=clean_email,
                    name=clean_name,
                    password_hash="!google-oauth",
                    role=role,
                    auth_provider="google",
                    google_sub=clean_sub,
                    avatar_url=clean_avatar,
                )
                if user.role == "recruiter":
                    org = self._repo.create_organization(user.name)
                    self._repo.add_or_update_membership(org.id, user.id, role="recruiter", status="active")

        if user is None or not user.active:
            audit_safe(
                self._repo,
                user.id if user else None,
                "login google failed",
                outcome="denied",
                request_id=request_id,
            )
            self._repo.commit()
            raise UnauthorizedError("Invalid credentials")

        token = self._issue_token(user.id)
        org_id = self._repo.get_primary_org_id(user.id)
        audit_safe(
            self._repo,
            user.id,
            "login google",
            org_id=org_id,
            outcome="success",
            resource_ref=f"user:{user.id}",
            request_id=request_id,
        )
        self._repo.commit()
        return {
            "id": user.id,
            "token": token,
            "name": user.name,
            "role": user.role,
            "org_id": org_id,
            "avatar_url": getattr(user, "avatar_url", None),
            "auth_provider": getattr(user, "auth_provider", "google") or "google",
        }

    def get_me(self, user: Any) -> dict[str, Any]:
        org_id = self._repo.get_primary_org_id(user.id)
        return {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role,
            "org_id": org_id,
            "avatar_url": getattr(user, "avatar_url", None),
            "auth_provider": getattr(user, "auth_provider", "local") or "local",
            "phone_masked": PIIRedactor.mask_phone(user.phone),
            "profile_summary": user.profile_summary,
        }

    def update_profile(
        self,
        user: Any,
        *,
        name: str,
        phone: str | None = None,
        profile_summary: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name or len(clean_name) > 255:
            raise ValidationError("Invalid profile name")
        updated = self._repo.update_user_profile(
            user.id,
            name=clean_name,
            phone=phone,
            profile_summary=profile_summary,
        )
        if updated is None:
            raise NotFoundError("Account unavailable")
        audit_safe(
            self._repo,
            user.id,
            "update profile",
            resource_ref=f"user:{user.id}",
            request_id=request_id,
        )
        self._repo.commit()
        return {
            "name": updated.name,
            "phone_masked": PIIRedactor.mask_phone(updated.phone),
            "profile_summary": updated.profile_summary,
        }

    def admin_overview(self, user: Any, *, request_id: str | None = None) -> dict[str, Any]:
        self.require_role(user, "admin", request_id=request_id)
        orgs = self._repo.list_organizations()
        users = self._repo.list_users()
        audits = self._repo.list_audit_events(limit=100)
        tasks = self._repo.list_processing_jobs(limit=100)
        return {
            "organizations": [{"id": org.id, "name": org.name} for org in orgs],
            "users": [
                {
                    "id": u.id,
                    "name": u.name,
                    "email_masked": PIIRedactor.mask_email(u.email),
                    "role": u.role,
                    "active": u.active,
                    "org_id": self._repo.get_primary_org_id(u.id),
                }
                for u in users
            ],
            "audit": [
                {
                    "id": a.id,
                    "action": a.action,
                    "actor": a.actor_id,
                    "org_id": a.org_id,
                    "outcome": a.outcome,
                    "resource": a.resource_ref,
                    "request_id": a.request_id,
                    "time": a.created_at,
                }
                for a in audits
            ],
            "tasks": [
                {
                    "id": t.id,
                    "cv_id": t.cv_id,
                    "cv_version_id": t.cv_version_id,
                    "application_id": t.application_id,
                    "kind": t.kind,
                    "state": t.state,
                    "status": t.state,
                    "attempts": t.attempts,
                    "error": t.error,
                }
                for t in tasks
            ],
        }

    def toggle_user_active(
        self,
        admin_user: Any,
        target_uid: int,
        active: bool,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.require_role(admin_user, "admin", request_id=request_id)
        target = self._repo.get_user(target_uid)
        if not target or target.role == "admin":
            raise ValidationError("Cannot modify target user")
        self._repo.set_user_active(target_uid, active)
        audit_safe(
            self._repo,
            admin_user.id,
            f"set active={active} user {target_uid}",
            resource_ref=f"user:{target_uid}",
            request_id=request_id,
            fail_closed=True,
        )
        commit_safe(self._repo, fail_closed_audit=True)
        return {"active": active}

    def assign_organization(
        self,
        admin_user: Any,
        target_uid: int,
        org_id: int,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.require_role(admin_user, "admin", request_id=request_id)
        target = self._repo.get_user(target_uid)
        org = self._repo.get_organization(org_id)
        if not target or target.role != "recruiter" or org is None:
            raise ValidationError("Invalid recruiter or organization")
        self._repo.add_or_update_membership(org_id, target_uid, role="recruiter", status="active")
        audit_safe(
            self._repo,
            admin_user.id,
            f"assign user {target_uid} to org {org_id}",
            org_id=org_id,
            resource_ref=f"user:{target_uid}",
            request_id=request_id,
            fail_closed=True,
        )
        commit_safe(self._repo, fail_closed_audit=True)
        return {"organization_id": org_id}

    def create_organization(
        self,
        admin_user: Any,
        name: str,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.require_role(admin_user, "admin", request_id=request_id)
        clean_name = (name or "").strip()
        if not clean_name or len(clean_name) > 255:
            raise ValidationError("Invalid organization name (1-255 characters)")
        org = self._repo.create_organization(clean_name)
        audit_safe(
            self._repo,
            admin_user.id,
            f"create organization {org.name}",
            org_id=org.id,
            outcome="success",
            resource_ref=f"org:{org.id}",
            request_id=request_id,
            fail_closed=True,
        )
        commit_safe(self._repo, fail_closed_audit=True)
        return {
            "id": org.id,
            "name": org.name,
            "status": getattr(org, "status", "active"),
        }

    def retry_failed_task(
        self,
        admin_user: Any,
        task_id: int,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.require_role(admin_user, "admin", request_id=request_id)
        job = self._repo.retry_failed_job(task_id)
        if job is None:
            raise ConflictError("Task is not in failed state")
        audit_safe(
            self._repo,
            admin_user.id,
            f"retry task {task_id}",
            resource_ref=f"task:{task_id}",
            request_id=request_id,
        )
        self._repo.commit()
        return {"state": job.state, "status": job.state}
