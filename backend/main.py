"""FastAPI Backend REST API Composition Root (Containers R02-R04, FR-01..FR-14, C12, C18)."""
from __future__ import annotations

import hashlib
import hmac
import os
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import jwt
from fastapi import Body, Depends, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pwdlib import PasswordHash
from sqlalchemy.orm import Session

from application.auth_service import (
    AuthService,
    BadGatewayError,
    ForbiddenError,
    GatewayTimeoutError,
    ServiceError,
    ServiceUnavailableError,
    audit_safe,
    commit_safe,
)
from application.cv_service import CVService
from application.job_service import JobService
from application.matching_service import MatchingService
from application.review_service import ReviewService
from catalog import reader
from database import Job, User, engine, migrate_legacy_data
from domain.policies import PIIRedactor
from domain.repositories import ChunkRegistrationSpec
from domain.scope_token import sign_scope_token
from infrastructure.file_storage import LocalPrivateFileStorage
from infrastructure.google_oauth import (
    VALID_OAUTH_ROLES,
    GoogleOAuthAdapter,
    create_oauth_state,
    verify_oauth_state,
)
from infrastructure.queue_adapter import inspect_rabbitmq_status
from infrastructure.repositories import SQLAlchemyRepositoryAdapter
from presentation.schemas import (
    AIModelUpdateInput,
    ApplyInput,
    GoogleCallbackInput,
    JobClaimInput,
    JobCompleteInput,
    JobFailInput,
    JobInput,
    JobLeaseInput,
    LoginInput,
    NormalizeCriteriaInput,
    NotifyCandidateInput,
    OrganizationCreateInput,
    OutboxClaimInput,
    OutboxFailInput,
    ProfileInput,
    QuestionInput,
    RegisterChunksInput,
    RegisterInput,
    StatusInput,
    WorkerHeartbeatInput,
)

SECRET = os.environ["JWT_SECRET"]
passwords = PasswordHash.recommended()
bearer = HTTPBearer()
optional_bearer = HTTPBearer(auto_error=False)
app = FastAPI(title="TalentBridge API")

migrate_legacy_data()

RAG = os.getenv("RAG_URL", "http://rag:8000")
FILE_ROOT = Path(os.getenv("FILE_ROOT", "/data/files"))
file_storage = LocalPrivateFileStorage(FILE_ROOT)
google_oauth = GoogleOAuthAdapter()

# Dedicated concurrency bulkhead for RAG analysis calls (A-01 / A-03)
_RAG_MAX_CONCURRENCY = max(1, int(os.getenv("RAG_MAX_CONCURRENCY", "16")))
_rag_bulkhead = threading.BoundedSemaphore(_RAG_MAX_CONCURRENCY)

# Lightweight in-process sliding-window rate limiter state (C02)
_rate_lock = threading.Lock()
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)
_RATE_WINDOW_SECONDS = 60.0


def _reset_rate_limiter() -> None:
    """Clear in-process rate limiter buckets (useful for deterministic testing)."""
    with _rate_lock:
        _rate_buckets.clear()


def _rate_limit_per_min() -> int:
    try:
        return int(os.getenv("RATE_LIMIT_PER_MIN", "600"))
    except ValueError:
        return 600


def _internal_token_value() -> str:
    return os.getenv("INTERNAL_API_TOKEN", "").strip()


def _internal_headers() -> dict[str, str]:
    token = _internal_token_value()
    return {"X-Internal-Token": token} if token else {}


def _rag_timeout_seconds() -> float:
    try:
        return max(1.0, float(os.getenv("RAG_HTTP_TIMEOUT", "15.0")))
    except ValueError:
        return 15.0


def verify_internal_token(x_internal_token: str | None = Header(default=None)) -> None:
    """C18 guard: verify X-Internal-Token when INTERNAL_API_TOKEN is configured."""
    expected = _internal_token_value()
    if not expected:
        return
    if not x_internal_token or not hmac.compare_digest(x_internal_token, expected):
        raise HTTPException(403, "Unauthorized internal service call")


@app.exception_handler(ServiceError)
async def service_error_handler(_request: Request, exc: ServiceError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    path = request.url.path
    limit = _rate_limit_per_min()
    if limit > 0 and path != "/health" and not path.startswith("/internal/"):
        auth_header = request.headers.get("Authorization", "")
        if auth_header:
            key = "auth:" + hashlib.sha256(auth_header.encode("utf-8")).hexdigest()[:16]
        else:
            client_host = request.client.host if request.client else "unknown"
            key = f"ip:{client_host}"
        now = time.monotonic()
        cutoff = now - _RATE_WINDOW_SECONDS
        with _rate_lock:
            bucket = _rate_buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(bucket[0] + _RATE_WINDOW_SECONDS - now) + 1)
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Too many requests"},
                    headers={"Retry-After": str(retry_after)},
                )
            bucket.append(now)
    return await call_next(request)


@app.middleware("http")
async def security_and_trace_middleware(request: Request, call_next):
    req_id = request.headers.get("X-Request-ID") or uuid4().hex[:16]
    request.state.request_id = req_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = req_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


# -----------------------------------------------------------------------------
# Database & Dependency Wiring (Composition Root)
# -----------------------------------------------------------------------------


def db_session():
    with Session(engine) as db:
        yield db


catalog_session = reader(engine, Job)


def _issue_jwt(user_id: int) -> str:
    return jwt.encode(
        {"sub": str(user_id), "exp": datetime.now(timezone.utc) + timedelta(hours=8)},
        SECRET,
        algorithm="HS256",
    )


def _repo(db: Session) -> SQLAlchemyRepositoryAdapter:
    return SQLAlchemyRepositoryAdapter(db)


def _auth_service(repo: SQLAlchemyRepositoryAdapter) -> AuthService:
    return AuthService(
        repo,
        hash_password=passwords.hash,
        verify_password=passwords.verify,
        issue_token=_issue_jwt,
    )


def _invalidate_cv_cache_best_effort(cv_id: int) -> None:
    try:
        httpx.post(f"{RAG}/cache/invalidate/{cv_id}", headers=_internal_headers(), timeout=2.0)
    except httpx.HTTPError:
        pass


def _invalidate_application_cache_best_effort(application_id: int) -> None:
    try:
        httpx.post(
            f"{RAG}/cache/invalidate/application/{application_id}",
            headers=_internal_headers(),
            timeout=2.0,
        )
    except httpx.HTTPError:
        pass


def _call_rag_analysis(payload: dict[str, Any], headers: dict[str, str], timeout_seconds: float) -> dict[str, Any]:
    """Invoke RAG /analysis through the dedicated concurrency bulkhead with bounded timeouts."""
    acquired = _rag_bulkhead.acquire(blocking=True, timeout=1.0)
    if not acquired:
        raise ServiceUnavailableError("Dịch vụ phân tích đang quá tải, vui lòng thử lại sau")
    try:
        timeout = httpx.Timeout(connect=2.0, read=timeout_seconds, write=2.0, pool=2.0)
        response = httpx.post(
            RAG + "/analysis",
            headers=headers,
            json=payload,
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code == 504:
            raise GatewayTimeoutError("Dịch vụ phân tích AI vượt quá thời gian phản hồi") from exc
        if code == 502:
            raise BadGatewayError("Không xác minh được trích dẫn từ phản hồi AI") from exc
        if code == 403:
            raise ForbiddenError("Từ chối phạm vi truy cập AI") from exc
        raise ServiceUnavailableError("Dịch vụ phân tích tạm thời không khả dụng") from exc
    except httpx.HTTPError as exc:
        raise ServiceUnavailableError("Dịch vụ phân tích tạm thời không khả dụng") from exc
    except ValueError as exc:
        raise BadGatewayError("Không xác minh được trích dẫn từ phản hồi AI") from exc
    finally:
        _rag_bulkhead.release()


def current_user(
    token: HTTPAuthorizationCredentials = Depends(bearer),
    db: Session = Depends(db_session),
) -> User:
    repo = _repo(db)
    try:
        payload = jwt.decode(token.credentials, SECRET, algorithms=["HS256"])
        user = repo.get_user(int(payload["sub"]))
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(401, "Invalid session")
    if not user or not user.active:
        raise HTTPException(401, "Account unavailable")
    return user


def optional_current_user(
    token: HTTPAuthorizationCredentials | None = Depends(optional_bearer),
    db: Session = Depends(db_session),
) -> User | None:
    if token is None:
        return None
    repo = _repo(db)
    try:
        payload = jwt.decode(token.credentials, SECRET, algorithms=["HS256"])
        user = repo.get_user(int(payload["sub"]))
    except (jwt.PyJWTError, KeyError, ValueError):
        return None
    if not user or not user.active:
        return None
    return user


def _build_services(db: Session) -> tuple[AuthService, JobService, CVService, ReviewService, MatchingService]:
    repo = _repo(db)
    auth = _auth_service(repo)
    jobs = JobService(repo, auth)
    cvs = CVService(repo, file_storage, auth, invalidate_cv_cache=_invalidate_cv_cache_best_effort)
    reviews = ReviewService(repo, auth, invalidate_application_cache=_invalidate_application_cache_best_effort)
    matching = MatchingService(
        repo,
        reviews,
        rag_analyze_fn=_call_rag_analysis,
        internal_token=_internal_token_value(),
        rag_timeout_seconds=_rag_timeout_seconds(),
    )
    return auth, jobs, cvs, reviews, matching


# -----------------------------------------------------------------------------
# Health & Identity Endpoints
# -----------------------------------------------------------------------------


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/auth/register")
def register(data: RegisterInput, request: Request, db: Session = Depends(db_session)):
    auth = _auth_service(_repo(db))
    return auth.register(
        name=data.name,
        email=data.email,
        password=data.password,
        role=data.role,
        request_id=request.state.request_id,
    )


@app.post("/auth/login")
def login(data: LoginInput, request: Request, db: Session = Depends(db_session)):
    auth = _auth_service(_repo(db))
    return auth.login(
        email=data.email,
        password=data.password,
        request_id=request.state.request_id,
    )


@app.get("/auth/google/config")
def google_oauth_config():
    configured = google_oauth.is_configured()
    return {
        "enabled": configured,
        "client_id": google_oauth.client_id if configured else None,
    }


@app.get("/auth/google/url")
def google_oauth_url(role: str = "candidate"):
    if role not in VALID_OAUTH_ROLES:
        raise HTTPException(400, "Invalid OAuth role")
    if not google_oauth.is_configured():
        raise ServiceUnavailableError("Google OAuth is not configured")
    state = create_oauth_state(SECRET, role=role)
    return {
        "auth_url": google_oauth.build_authorize_url(state),
        "state": state,
    }


@app.post("/auth/google/callback")
def google_oauth_callback(
    data: GoogleCallbackInput,
    request: Request,
    db: Session = Depends(db_session),
):
    try:
        claims = verify_oauth_state(SECRET, data.state)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not google_oauth.is_configured():
        raise ServiceUnavailableError("Google OAuth is not configured")
    try:
        userinfo = google_oauth.exchange_code_for_userinfo(data.code)
    except (RuntimeError, ValueError) as exc:
        raise BadGatewayError(str(exc)) from exc
    auth = _auth_service(_repo(db))
    return auth.login_with_google(
        userinfo,
        role=str(claims.get("role", "candidate")),
        request_id=request.state.request_id,
    )


@app.get("/me")
def me(user: User = Depends(current_user), db: Session = Depends(db_session)):
    auth = _auth_service(_repo(db))
    return auth.get_me(user)


@app.put("/me")
def profile(data: ProfileInput, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    auth = _auth_service(_repo(db))
    return auth.update_profile(
        user,
        name=data.name,
        phone=data.phone,
        profile_summary=data.profile_summary,
        request_id=request.state.request_id,
    )


# -----------------------------------------------------------------------------
# Job Description & Criteria Endpoints (FR-02, FR-06)
# -----------------------------------------------------------------------------


@app.get("/jobs")
def jobs(
    include_drafts: bool = False,
    user: User | None = Depends(optional_current_user),
    db: Session = Depends(catalog_session),
):
    repo = _repo(db)
    svc = JobService(repo, _auth_service(repo))
    return svc.list_jobs(user=user, include_drafts=include_drafts)


@app.post("/jobs/normalize-criteria")
def preview_criteria(
    data: NormalizeCriteriaInput,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, job_svc, _, _, _ = _build_services(db)
    return job_svc.preview_criteria(user, data.description, request_id=request.state.request_id)


@app.post("/jobs")
def create_job(
    data: JobInput,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, job_svc, _, _, _ = _build_services(db)
    explicit = [c.model_dump() for c in data.criteria] if data.criteria else None
    return job_svc.create_job(
        user,
        title=data.title,
        description=data.description,
        explicit_criteria=explicit,
        status=data.status or "open",
        request_id=request.state.request_id,
    )


@app.put("/jobs/{job_id}")
def update_job(
    job_id: int,
    data: JobInput,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, job_svc, _, _, _ = _build_services(db)
    explicit = [c.model_dump() for c in data.criteria] if data.criteria else None
    return job_svc.update_job(
        user,
        job_id,
        title=data.title,
        description=data.description,
        explicit_criteria=explicit,
        status=data.status,
        request_id=request.state.request_id,
    )


@app.delete("/jobs/{job_id}")
def delete_job(
    job_id: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, job_svc, _, _, _ = _build_services(db)
    return job_svc.close_job(user, job_id, request_id=request.state.request_id)


@app.post("/jobs/{job_id}/reopen")
def reopen_job(
    job_id: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, job_svc, _, _, _ = _build_services(db)
    return job_svc.reopen_job(user, job_id, request_id=request.state.request_id)


@app.get("/jobs/{jid}/versions")
def versions(
    jid: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, job_svc, _, _, _ = _build_services(db)
    return job_svc.list_versions(user, jid, request_id=request.state.request_id)


# -----------------------------------------------------------------------------
# CV Upload (extract), Listing, Deletion/Revocation, and Job Status (FR-03/04/10/12)
# -----------------------------------------------------------------------------


@app.post("/cvs", status_code=202)
async def upload_cv(
    request: Request,
    file: UploadFile = File(...),
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, cv_svc, _, _ = _build_services(db)
    content = await file.read(2 * 1024 * 1024 + 1)
    return cv_svc.upload_cv(
        user,
        filename=file.filename or "",
        content=content,
        request_id=request.state.request_id,
    )


@app.get("/cvs")
def list_cvs(
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, cv_svc, _, _ = _build_services(db)
    return cv_svc.list_cvs(user, request_id=request.state.request_id)


@app.post("/cvs/{cv_id}/versions", status_code=202)
async def upload_cv_version(
    cv_id: int,
    request: Request,
    file: UploadFile = File(...),
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, cv_svc, _, _ = _build_services(db)
    content = await file.read(2 * 1024 * 1024 + 1)
    return cv_svc.upload_cv_version(
        user,
        cv_id,
        filename=file.filename or "",
        content=content,
        request_id=request.state.request_id,
    )


@app.get("/cvs/{cv_id}/versions")
def list_cv_versions(
    cv_id: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, cv_svc, _, _ = _build_services(db)
    return cv_svc.list_cv_versions(user, cv_id, request_id=request.state.request_id)


@app.delete("/cvs/{cv_id}")
def delete_cv(
    cv_id: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, cv_svc, _, _ = _build_services(db)
    return cv_svc.delete_cv(user, cv_id, request_id=request.state.request_id)


@app.get("/processing-jobs/{job_id}")
def get_processing_job(
    job_id: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, cv_svc, _, _ = _build_services(db)
    return cv_svc.get_processing_job(user, job_id, request_id=request.state.request_id)


# -----------------------------------------------------------------------------
# Applications, Review State Machine, PII Views & Matching Reports
# -----------------------------------------------------------------------------


@app.post("/applications")
def apply(
    data: ApplyInput,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, review_svc, _ = _build_services(db)
    return review_svc.apply(
        user,
        job_id=data.job_id,
        cv_id=data.cv_id,
        request_id=request.state.request_id,
    )


@app.post("/applications/{application_id}/withdraw")
def withdraw_application(
    application_id: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, review_svc, _ = _build_services(db)
    return review_svc.withdraw_application(user, application_id, request_id=request.state.request_id)


@app.get("/applications")
def applications(user: User = Depends(current_user), db: Session = Depends(db_session)):
    _, _, _, review_svc, _ = _build_services(db)
    return review_svc.list_applications(user)


@app.patch("/applications/{application_id}")
def update_status(
    application_id: int,
    data: StatusInput,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, review_svc, _ = _build_services(db)
    return review_svc.update_status(
        user,
        application_id,
        status=data.status,
        note=data.note,
        request_id=request.state.request_id,
    )


@app.get("/applications/{aid}/history")
def review_history(
    aid: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, review_svc, _ = _build_services(db)
    return review_svc.review_history(user, aid, request_id=request.state.request_id)


@app.post("/applications/{application_id}/notify")
def notify_candidate(
    application_id: int,
    data: NotifyCandidateInput,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, review_svc, _ = _build_services(db)
    return review_svc.notify_candidate(
        user,
        application_id,
        title=data.title,
        message=data.message,
        kind=data.kind,
        request_id=request.state.request_id,
    )


@app.get("/applications/{application_id}/notifications")
def list_application_notifications(
    application_id: int,
    request: Request,
    limit: int = 50,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, review_svc, _ = _build_services(db)
    return review_svc.list_application_notifications(
        user,
        application_id,
        limit=limit,
        request_id=request.state.request_id,
    )


@app.get("/notifications")
def list_notifications(
    limit: int = 50,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, review_svc, _ = _build_services(db)
    return review_svc.list_notifications(user, limit=limit)


@app.post("/notifications/{notification_id}/read")
def mark_notification_read(
    notification_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, review_svc, _ = _build_services(db)
    return review_svc.mark_notification_read(user, notification_id)


@app.post("/notifications/read-all")
def mark_all_notifications_read(
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, review_svc, _ = _build_services(db)
    return review_svc.mark_all_notifications_read(user)


@app.get("/applications/{aid}/candidate")
def view_candidate(
    aid: int,
    request: Request,
    reveal: bool = False,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, review_svc, _ = _build_services(db)
    return review_svc.view_candidate(user, aid, reveal=reveal, request_id=request.state.request_id)


@app.get("/applications/{aid}/file")
def download(
    aid: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, review_svc, _ = _build_services(db)
    file_path, filename = review_svc.resolve_download(user, aid, request_id=request.state.request_id)
    if not file_storage.exists(file_path):
        raise HTTPException(404, "CV file unavailable")
    return FileResponse(file_path, filename=filename)


@app.post("/applications/{application_id}/reports")
def analyze_cv(
    application_id: int,
    data: QuestionInput,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, _, matching_svc = _build_services(db)
    return matching_svc.analyze_application(
        user,
        application_id,
        question=data.question,
        request_id=request.state.request_id,
    )


@app.get("/applications/{application_id}/reports")
def list_reports(
    application_id: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, _, matching_svc = _build_services(db)
    return matching_svc.list_reports(user, application_id, request_id=request.state.request_id)


@app.delete("/reports/{report_id}")
def remove_report(
    report_id: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _, _, _, _, matching_svc = _build_services(db)
    return matching_svc.delete_report(user, report_id, request_id=request.state.request_id)


# -----------------------------------------------------------------------------
# Admin & Operational Monitoring Endpoints (FR-14)
# -----------------------------------------------------------------------------


@app.get("/admin")
def admin(request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    auth = _auth_service(_repo(db))
    return auth.admin_overview(user, request_id=request.state.request_id)


@app.put("/admin/users/{uid}")
def toggle(
    uid: int,
    active: bool,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    auth = _auth_service(_repo(db))
    return auth.toggle_user_active(user, uid, active, request_id=request.state.request_id)


@app.put("/admin/users/{uid}/organization/{org_id}")
def assign_organization(
    uid: int,
    org_id: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    auth = _auth_service(_repo(db))
    return auth.assign_organization(user, uid, org_id, request_id=request.state.request_id)


@app.post("/admin/organizations")
def create_organization(
    data: OrganizationCreateInput,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    auth = _auth_service(_repo(db))
    return auth.create_organization(user, data.name, request_id=request.state.request_id)


@app.put("/admin/ai-model")
def update_ai_model(
    data: AIModelUpdateInput,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    repo = _repo(db)
    auth = _auth_service(repo)
    auth.require_role(user, "admin", request_id=request.state.request_id)
    try:
        response = httpx.put(
            RAG + "/internal/ai-model",
            headers=_internal_headers(),
            json={"model": data.model},
            timeout=5.0,
        )
        if response.status_code == 422:
            detail = "Unsupported AI model"
            try:
                payload = response.json()
                if isinstance(payload, dict) and payload.get("detail"):
                    detail = str(payload["detail"])
            except ValueError:
                pass
            raise HTTPException(422, detail)
        response.raise_for_status()
        result = response.json()
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise ServiceUnavailableError("RAG service unavailable") from exc

    audit_safe(
        repo,
        user.id,
        "update ai model",
        resource_ref=f"model:{data.model}",
        request_id=request.state.request_id,
        fail_closed=True,
    )
    commit_safe(repo, fail_closed_audit=True)
    return result


@app.post("/admin/tasks/{tid}/retry")
def retry(
    tid: int,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    auth = _auth_service(_repo(db))
    return auth.retry_failed_task(user, tid, request_id=request.state.request_id)


@app.get("/admin/services")
def service_status(request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    repo = _repo(db)
    auth = _auth_service(repo)
    auth.require_role(user, "admin", request_id=request.state.request_id)
    try:
        ai = httpx.get(RAG + "/health", timeout=2.0).json()
        if "circuit_breakers" not in ai:
            ai["circuit_breakers"] = {}
    except (httpx.HTTPError, ValueError):
        ai = {"status": "unavailable", "vectors": "unknown", "cache": "unknown", "circuit_breakers": {}}

    cutoff = datetime.now(timezone.utc) - timedelta(seconds=45)
    workers = []
    for w in repo.list_worker_heartbeats():
        last_seen = w.last_seen
        if last_seen.tzinfo is None:
            last_seen = last_seen.replace(tzinfo=timezone.utc)
        workers.append(
            {
                "worker_id": w.worker_id,
                "status": "online" if last_seen >= cutoff else "stale",
                "last_seen": w.last_seen,
            }
        )

    counts = repo.count_processing_jobs_by_status()
    outbox_pending = repo.count_pending_outbox_events()
    rmq_url = os.getenv("RABBITMQ_URL", "").strip()
    if rmq_url:
        rmq_info = inspect_rabbitmq_status(rmq_url, timeout=1.5)
        queue_provider = "rabbitmq"
        queue_status = rmq_info["status"]
        dlq_depth = int(rmq_info.get("dlq_depth", 0))
    else:
        queue_provider = "outbox_polling"
        queue_status = "available"
        dlq_depth = 0
    return {
        "api": "available",
        "database": "available",
        "rag": ai,
        "queue": {
            "provider": queue_provider,
            "status": queue_status,
            "outbox_pending": outbox_pending,
            "dlq_depth": dlq_depth,
        },
        "workers": workers,
        "queued": counts.queued,
        "running": counts.running,
        "failed": counts.failed,
        "done": counts.succeeded + counts.done,
    }


# -----------------------------------------------------------------------------
# C18 Restricted Internal Backend API (for Outbox Relay & Async Worker)
# -----------------------------------------------------------------------------


@app.post("/internal/outbox/claim", dependencies=[Depends(verify_internal_token)], include_in_schema=False)
def internal_outbox_claim(
    body: OutboxClaimInput = Body(default_factory=OutboxClaimInput),
    db: Session = Depends(db_session),
):
    repo = _repo(db)
    events = repo.claim_pending_outbox_events(limit=body.limit)
    result = [
        {
            "id": e.id,
            "job_id": e.job_id,
            "event_type": e.event_type,
            "payload": e.payload,
            "attempts": e.attempts,
        }
        for e in events
    ]
    repo.commit()
    return result


@app.post("/internal/outbox/{event_id}/published", dependencies=[Depends(verify_internal_token)], include_in_schema=False)
def internal_outbox_published(event_id: int, db: Session = Depends(db_session)):
    repo = _repo(db)
    if not repo.mark_outbox_published(event_id):
        raise HTTPException(404, "Outbox event not found")
    repo.commit()
    return {"published": True}


@app.post("/internal/outbox/{event_id}/failed", dependencies=[Depends(verify_internal_token)], include_in_schema=False)
def internal_outbox_failed(
    event_id: int,
    body: OutboxFailInput = Body(default_factory=OutboxFailInput),
    db: Session = Depends(db_session),
):
    repo = _repo(db)
    if not repo.mark_outbox_failed(event_id, retry_delay_seconds=body.retry_delay_seconds):
        raise HTTPException(404, "Outbox event not found")
    repo.commit()
    return {"requeued": True}


@app.post("/internal/jobs/claim", dependencies=[Depends(verify_internal_token)], include_in_schema=False)
def internal_jobs_claim(
    body: JobClaimInput = Body(default_factory=JobClaimInput),
    db: Session = Depends(db_session),
):
    repo = _repo(db)
    job = repo.claim_processing_job(job_id=body.job_id, lease_seconds=body.lease_seconds)
    if job is None:
        repo.commit()
        return {"job": None}

    cv = repo.get_cv(job.cv_id)
    cv_ver = (
        repo.get_cv_version(job.cv_version_id)
        if job.cv_version_id is not None
        else repo.get_latest_cv_version(job.cv_id)
    )
    app_row = repo.get_application(job.application_id) if job.application_id is not None else None
    tenant_id: int | None = None
    if app_row is not None:
        tenant_id = app_row.org_id
        if tenant_id is None:
            job_row = repo.get_job(app_row.job_id)
            if job_row is not None:
                tenant_id = job_row.org_id or repo.get_primary_org_id(job_row.owner_id)

    object_key = cv_ver.object_key if cv_ver is not None else (cv.path if cv is not None else "")
    filename = cv.filename if cv is not None else Path(object_key).name
    suffix = Path(filename or object_key).suffix.lower()
    lease_until_iso = job.lease_until.isoformat() if job.lease_until is not None else None
    repo.commit()

    return {
        "job": {
            "id": job.id,
            "cv_id": job.cv_id,
            "cv_version_id": job.cv_version_id or (cv_ver.id if cv_ver is not None else None),
            "application_id": job.application_id,
            "kind": job.kind,
            "status": job.state,
            "access_epoch": job.access_epoch,
            "attempts": job.attempts,
            "lease_token": job.lease_token,
            "lease_until": lease_until_iso,
            "tenant_id": tenant_id,
            "object_key": object_key,
            "filename": filename,
            "suffix": suffix,
        }
    }


@app.post("/internal/jobs/{job_id}/lease", dependencies=[Depends(verify_internal_token)], include_in_schema=False)
def internal_jobs_renew_lease(
    job_id: int,
    body: JobLeaseInput,
    db: Session = Depends(db_session),
):
    repo = _repo(db)
    if not repo.renew_job_lease(job_id, body.lease_token, lease_seconds=body.lease_seconds):
        raise HTTPException(409, "Stale or invalid job lease")
    repo.commit()
    return {"renewed": True}


@app.post("/internal/jobs/{job_id}/complete", dependencies=[Depends(verify_internal_token)], include_in_schema=False)
def internal_jobs_complete(
    job_id: int,
    body: JobCompleteInput,
    db: Session = Depends(db_session),
):
    if body.status not in ("succeeded", "cancelled", "done"):
        raise HTTPException(422, "Invalid terminal job status")
    repo = _repo(db)
    job = repo.get_processing_job(job_id)
    if not repo.complete_processing_job(job_id, body.lease_token, status=body.status):
        raise HTTPException(409, "Stale or invalid job lease")
    if body.extraction_status and job is not None and job.cv_version_id is not None:
        repo.update_cv_extraction_status(job.cv_version_id, body.extraction_status)
    repo.commit()
    return {"completed": True}


@app.post("/internal/jobs/{job_id}/fail", dependencies=[Depends(verify_internal_token)], include_in_schema=False)
def internal_jobs_fail(
    job_id: int,
    body: JobFailInput,
    db: Session = Depends(db_session),
):
    repo = _repo(db)
    safe_error = PIIRedactor.redact_text(body.error_code)[:120]
    job = repo.fail_or_requeue_processing_job(
        job_id,
        body.lease_token,
        error_code=safe_error,
        max_attempts=body.max_attempts,
        retry_delay_seconds=body.retry_delay_seconds,
    )
    if job is None:
        raise HTTPException(409, "Stale or invalid job lease")
    if body.extraction_status and job.cv_version_id is not None:
        repo.update_cv_extraction_status(job.cv_version_id, body.extraction_status)
    repo.commit()
    return {"status": job.state, "attempts": job.attempts}


@app.get("/internal/cv-versions/{cv_version_id}/file", dependencies=[Depends(verify_internal_token)], include_in_schema=False)
def internal_cv_version_file(cv_version_id: int, db: Session = Depends(db_session)):
    repo = _repo(db)
    cv_ver = repo.get_cv_version(cv_version_id)
    if cv_ver is None or not cv_ver.object_key or not file_storage.exists(cv_ver.object_key):
        raise HTTPException(404, "CV version file not found")
    cv = repo.get_cv(cv_ver.cv_id)
    filename = cv.filename if cv is not None else Path(cv_ver.object_key).name
    return FileResponse(
        cv_ver.object_key,
        filename=filename,
        media_type=cv_ver.mime_type or "application/octet-stream",
    )


@app.get(
    "/internal/applications/{application_id}/scope",
    dependencies=[Depends(verify_internal_token)],
    include_in_schema=False,
)
def internal_application_scope(application_id: int, db: Session = Depends(db_session)):
    repo = _repo(db)
    app_row = repo.get_application(application_id)
    if app_row is None:
        raise HTTPException(404, "Application not found")
    job_row = repo.get_job(app_row.job_id)
    cv = repo.get_cv(app_row.cv_id)
    tenant_id = (
        app_row.org_id
        or (job_row.org_id if job_row is not None else None)
        or (repo.get_primary_org_id(job_row.owner_id) if job_row is not None else None)
    )
    cv_version_id = app_row.cv_version_id
    if cv_version_id is None:
        latest_cv_ver = repo.get_latest_cv_version(app_row.cv_id)
        cv_version_id = latest_cv_ver.id if latest_cv_ver is not None else None
    jd_revision_id = app_row.jd_revision_id or (job_row.active_jd_version_id if job_row is not None else None)
    access_epoch = app_row.access_epoch or 1
    revoked = (app_row.revoked_at is not None) or (app_row.status == "withdrawn") or (cv is None or not cv.active)

    secret = _internal_token_value()
    scope_token = (
        sign_scope_token(
            {
                "tenant_id": tenant_id,
                "application_id": app_row.id,
                "cv_id": app_row.cv_id,
                "cv_version_id": cv_version_id,
                "jd_revision_id": jd_revision_id,
                "access_epoch": access_epoch,
            },
            secret,
            ttl_seconds=60,
        )
        if secret
        else ""
    )
    return {
        "application_id": app_row.id,
        "tenant_id": tenant_id,
        "cv_id": app_row.cv_id,
        "cv_version_id": cv_version_id,
        "jd_revision_id": jd_revision_id,
        "access_epoch": access_epoch,
        "revoked": revoked,
        "status": app_row.status,
        "scope_token": scope_token,
    }


@app.post("/internal/chunks/register", dependencies=[Depends(verify_internal_token)], include_in_schema=False)
def internal_register_chunks(body: RegisterChunksInput, db: Session = Depends(db_session)):
    repo = _repo(db)
    app_row = repo.get_application(body.application_id, for_update=True)
    if app_row is None:
        raise HTTPException(404, "Application not found")
    cv = repo.get_cv(app_row.cv_id)
    if (
        app_row.revoked_at is not None
        or app_row.status == "withdrawn"
        or cv is None
        or not cv.active
        or (app_row.access_epoch or 1) != body.access_epoch
    ):
        raise HTTPException(409, "Application scope revoked or stale access_epoch")

    doc_kind = body.doc_kind.upper()
    cv_version_id = body.cv_version_id or app_row.cv_version_id
    jd_version_id = body.jd_version_id or app_row.jd_revision_id
    specs = [
        ChunkRegistrationSpec(
            ordinal=item.ordinal,
            content_hash=item.content_hash,
            chunk_id=item.chunk_id,
            page_no=item.page_no,
            paragraph_no=item.paragraph_no,
        )
        for item in body.chunks
    ]
    try:
        records = repo.register_evidence_chunks(
            body.application_id,
            doc_kind,
            specs,
            cv_version_id=cv_version_id if doc_kind == "CV" else None,
            jd_version_id=jd_version_id if doc_kind == "JD" else None,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    repo.commit()
    return {"registered": len(records)}


@app.post(
    "/internal/applications/{application_id}/purge-data",
    dependencies=[Depends(verify_internal_token)],
    include_in_schema=False,
)
def internal_purge_application_data(application_id: int, db: Session = Depends(db_session)):
    repo = _repo(db)
    summary = repo.purge_application_rag_data(application_id)
    repo.commit()
    return {
        "deleted": True,
        "citations": summary.citations,
        "criterion_results": summary.criterion_results,
        "reports": summary.reports,
        "evidence_chunks": summary.evidence_chunks,
    }


@app.post(
    "/internal/cv-versions/{cv_version_id}/purge-file",
    dependencies=[Depends(verify_internal_token)],
    include_in_schema=False,
)
def internal_purge_cv_version_file(cv_version_id: int, db: Session = Depends(db_session)):
    repo = _repo(db)
    cv_ver = repo.get_cv_version(cv_version_id)
    if cv_ver is None:
        raise HTTPException(404, "CV version not found")
    active_refs = repo.count_active_references_for_cv_version(cv_version_id)
    deleted_file = False
    if active_refs == 0:
        if cv_ver.object_key:
            file_storage.delete(cv_ver.object_key)
        repo.update_cv_extraction_status(cv_version_id, "deleted")
        deleted_file = True
        repo.commit()
    return {"deleted_file": deleted_file, "active_references": active_refs}


@app.post("/internal/workers/heartbeat", dependencies=[Depends(verify_internal_token)], include_in_schema=False)
def internal_worker_heartbeat(body: WorkerHeartbeatInput, db: Session = Depends(db_session)):
    repo = _repo(db)
    repo.record_worker_heartbeat(body.worker_id, status=body.status)
    repo.commit()
    return {"ok": True}


# -----------------------------------------------------------------------------
# Optional Single-Service SPA Static Hosting (when STATIC_WEB_DIR is configured)
# -----------------------------------------------------------------------------


class _ApiPrefixMiddleware:
    """Pure ASGI middleware stripping a leading `/api` prefix when serving SPA + API together."""

    def __init__(self, app_asgi: Any) -> None:
        self.app = app_asgi

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            path = scope.get("path", "")
            if path == "/api" or path.startswith("/api/"):
                scope = dict(scope)
                scope["path"] = path[4:] or "/"
                raw_path = scope.get("raw_path")
                if isinstance(raw_path, (bytes, bytearray)):
                    raw_bytes = bytes(raw_path)
                    if raw_bytes == b"/api" or raw_bytes.startswith(b"/api/"):
                        scope["raw_path"] = raw_bytes[4:] or b"/"
        await self.app(scope, receive, send)


_static_dir_env = os.getenv("STATIC_WEB_DIR", "").strip()
if _static_dir_env:
    _static_dir = Path(_static_dir_env)
    _static_index = _static_dir / "index.html"
    if _static_index.is_file():
        _static_root = _static_dir.resolve()
        app.add_middleware(_ApiPrefixMiddleware)
        _assets_dir = _static_dir / "assets"
        if _assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="spa-assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str):
            if (
                full_path == "api"
                or full_path.startswith("api/")
                or full_path == "internal"
                or full_path.startswith("internal/")
            ):
                raise HTTPException(404, "Not found")
            if full_path:
                candidate = (_static_dir / full_path).resolve()
                if candidate.is_relative_to(_static_root) and candidate.is_file():
                    return FileResponse(candidate)
            return FileResponse(_static_index)
