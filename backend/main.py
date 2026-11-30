"""FastAPI Backend REST API (Container R02–R04, FR-01..FR-14)."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import jwt
from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from application.criteria_service import normalize_jd_criteria
from catalog import reader
from database import (
    Application,
    Audit,
    CV,
    JDCriterion,
    Job,
    JobScope,
    Membership,
    Organization,
    Report,
    ReviewEvent,
    Revision,
    Task,
    User,
    WorkerHeartbeat,
    allowed_jobs,
    engine,
    migrate_legacy_data,
)
from domain.entities import ActorContext
from domain.policies import AccessDeniedError, AccessPolicy, PIIRedactor
from infrastructure.file_storage import LocalPrivateFileStorage
from presentation.schemas import (
    ApplyInput,
    JobInput,
    LoginInput,
    NormalizeCriteriaInput,
    ProfileInput,
    QuestionInput,
    RegisterInput,
    StatusInput,
)

SECRET = os.environ["JWT_SECRET"]
passwords = PasswordHash.recommended()
bearer = HTTPBearer()
app = FastAPI(title="TalentBridge API")

migrate_legacy_data()

RAG = os.getenv("RAG_URL", "http://rag:8000")
FILE_ROOT = Path(os.getenv("FILE_ROOT", "/data/files"))
file_storage = LocalPrivateFileStorage(FILE_ROOT)

ALLOWED_STATUSES = ("submitted", "reviewing", "in_review", "shortlisted", "interview", "accepted", "hired", "rejected")


def _internal_headers() -> dict[str, str]:
    token = os.getenv("INTERNAL_API_TOKEN", "").strip()
    return {"X-Internal-Token": token} if token else {}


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


def db_session():
    with Session(engine) as db:
        yield db


def current_user(
    request: Request,
    token: HTTPAuthorizationCredentials = Depends(bearer),
    db: Session = Depends(db_session),
):
    try:
        payload = jwt.decode(token.credentials, SECRET, algorithms=["HS256"])
        user = db.get(User, int(payload["sub"]))
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(401, "Invalid session")
    if not user or not user.active:
        raise HTTPException(401, "Account unavailable")
    return user


def _actor(db: Session, user: User) -> ActorContext:
    membership = db.get(Membership, user.id)
    return ActorContext(
        user_id=user.id,
        role=user.role,
        active=user.active,
        org_id=membership.org_id if membership else None,
    )


def audit(
    db: Session,
    user: User | None,
    action: str,
    *,
    outcome: str = "allowed",
    resource_ref: str | None = None,
    request_id: str | None = None,
    org_id: int | None = None,
):
    resolved_org = org_id
    if resolved_org is None and user is not None:
        m = db.get(Membership, user.id)
        resolved_org = m.org_id if m else None
    safe_action = PIIRedactor.redact_text(action)[:255]
    db.add(
        Audit(
            actor_id=user.id if user else None,
            org_id=resolved_org,
            action=safe_action,
            outcome=outcome,
            resource_ref=resource_ref,
            request_id=request_id or uuid4().hex[:16],
        )
    )


def require(user: User, *roles: str, db: Session | None = None, request_id: str | None = None):
    try:
        AccessPolicy.require_role(ActorContext(user.id, user.role, user.active), *roles)
    except AccessDeniedError:
        if db is not None:
            audit(db, user, f"denied role access (requires {','.join(roles)})", outcome="denied", request_id=request_id)
            db.commit()
        raise HTTPException(403, "Access denied")


def _save_revision_with_criteria(db: Session, job: Job, explicit_criteria: list[dict] | None = None) -> Revision:
    try:
        specs = normalize_jd_criteria(job.description, explicit_criteria)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    rev = Revision(job_id=job.id, title=job.title, description=job.description)
    db.add(rev)
    db.flush()
    for spec in specs:
        db.add(
            JDCriterion(
                revision_id=rev.id,
                kind=spec.kind,
                requirement=spec.requirement,
                required=spec.required,
                ordinal=spec.ordinal,
            )
        )
    return rev


def _criteria_for_revision(db: Session, revision_id: int | None) -> list[dict]:
    if not revision_id:
        return []
    rows = db.scalars(
        select(JDCriterion).where(JDCriterion.revision_id == revision_id).order_by(JDCriterion.ordinal)
    ).all()
    return [
        {"id": c.id, "ordinal": c.ordinal, "kind": c.kind, "requirement": c.requirement, "required": c.required}
        for c in rows
    ]


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/auth/register")
def register(data: RegisterInput, request: Request, db: Session = Depends(db_session)):
    if data.role not in ("candidate", "recruiter") or len(data.password) < 8 or not data.name.strip():
        raise HTTPException(400, "Invalid role, name or password (minimum 8 characters)")
    email = data.email.lower()
    if len(data.name) > 255 or len(data.password) > 1024:
        raise HTTPException(400, "Invalid account details")
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "Email already registered")
    user = User(name=data.name.strip(), email=email, password_hash=passwords.hash(data.password), role=data.role)
    db.add(user)
    db.flush()
    if user.role == "recruiter":
        org = Organization(name=user.name)
        db.add(org)
        db.flush()
        db.add(Membership(user_id=user.id, org_id=org.id))
    audit(db, user, f"register {user.role}", outcome="success", request_id=request.state.request_id)
    db.commit()
    return {"message": "Account created"}


@app.post("/auth/login")
def login(data: LoginInput, request: Request, db: Session = Depends(db_session)):
    user = db.scalar(select(User).where(User.email == data.email.lower()))
    if not user or not user.active or not passwords.verify(data.password, user.password_hash):
        audit(db, user, "login failed", outcome="denied", request_id=request.state.request_id)
        db.commit()
        raise HTTPException(401, "Invalid credentials")
    token = jwt.encode(
        {"sub": str(user.id), "exp": datetime.now(timezone.utc) + timedelta(hours=8)},
        SECRET,
        algorithm="HS256",
    )
    audit(db, user, "login", outcome="success", request_id=request.state.request_id)
    db.commit()
    return {"id": user.id, "token": token, "name": user.name, "role": user.role}


catalog_session = reader(engine, Job)


@app.get("/jobs")
def jobs(db: Session = Depends(catalog_session)):
    result = []
    for j in db.scalars(select(Job).where(Job.active == True)).all():
        latest_rev = db.scalar(select(Revision.id).where(Revision.job_id == j.id).order_by(Revision.id.desc()).limit(1))
        result.append(
            {
                "id": j.id,
                "title": j.title,
                "description": j.description,
                "owner_id": j.owner_id,
                "active_revision": latest_rev,
                "criteria": _criteria_for_revision(db, latest_rev),
            }
        )
    return result


@app.post("/jobs/normalize-criteria")
def preview_criteria(data: NormalizeCriteriaInput, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "recruiter", db=db)
    try:
        specs = normalize_jd_criteria(data.description)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "criteria": [
            {"ordinal": s.ordinal, "kind": s.kind, "requirement": s.requirement, "required": s.required}
            for s in specs
        ]
    }


@app.post("/jobs")
def create_job(data: JobInput, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "recruiter", db=db, request_id=request.state.request_id)
    if not data.title.strip() or not data.description.strip():
        raise HTTPException(400, "Title and description are required")
    job = Job(owner_id=user.id, title=data.title.strip(), description=data.description.strip())
    db.add(job)
    db.flush()
    explicit = [c.model_dump() for c in data.criteria] if data.criteria else None
    rev = _save_revision_with_criteria(db, job, explicit)
    membership = db.get(Membership, user.id)
    if membership:
        db.add(JobScope(job_id=job.id, org_id=membership.org_id))
    audit(db, user, "create job", resource_ref=f"job:{job.id}", request_id=request.state.request_id)
    db.commit()
    return {"id": job.id, "revision_id": rev.id}


@app.put("/jobs/{job_id}")
def update_job(job_id: int, data: JobInput, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "recruiter", db=db, request_id=request.state.request_id)
    job = db.get(Job, job_id)
    if not job or not job.active or not db.scalar(select(Job.id).where(Job.id == job.id, allowed_jobs(db, user))):
        audit(db, user, f"denied update job {job_id}", outcome="denied", resource_ref=f"job:{job_id}", request_id=request.state.request_id)
        db.commit()
        raise HTTPException(404, "Job not found")
    if not data.title.strip() or not data.description.strip():
        raise HTTPException(400, "Title and description are required")
    job.title, job.description = data.title.strip(), data.description.strip()
    explicit = [c.model_dump() for c in data.criteria] if data.criteria else None
    rev = _save_revision_with_criteria(db, job, explicit)
    audit(db, user, "update job", resource_ref=f"job:{job.id}", request_id=request.state.request_id)
    db.commit()
    return {"message": "Updated", "revision_id": rev.id}


@app.delete("/jobs/{job_id}")
def delete_job(job_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "recruiter", db=db, request_id=request.state.request_id)
    job = db.get(Job, job_id)
    if not job or not db.scalar(select(Job.id).where(Job.id == job.id, allowed_jobs(db, user))):
        audit(db, user, f"denied close job {job_id}", outcome="denied", resource_ref=f"job:{job_id}", request_id=request.state.request_id)
        db.commit()
        raise HTTPException(404, "Job not found")
    job.active = False
    audit(db, user, "close job", resource_ref=f"job:{job.id}", request_id=request.state.request_id)
    db.commit()
    return {"message": "Closed"}


@app.post("/cvs")
async def upload_cv(request: Request, file: UploadFile = File(...), user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "candidate", db=db, request_id=request.state.request_id)
    content = await file.read(2 * 1024 * 1024 + 1)
    try:
        stored_path, sha256, mime_type, size_bytes = file_storage.validate_and_store(file.filename or "", content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    try:
        cv = CV(
            owner_id=user.id,
            filename=Path(file.filename or "cv").name,
            path=stored_path,
            text="",
            sha256=sha256,
            mime_type=mime_type,
            size_bytes=size_bytes,
        )
        db.add(cv)
        db.flush()
        task = Task(cv_id=cv.id, kind="index")
        db.add(task)
        db.flush()
        audit(db, user, "upload CV", resource_ref=f"cv:{cv.id}", request_id=request.state.request_id)
        db.commit()
    except Exception:
        file_storage.delete(stored_path)
        raise HTTPException(400, "Could not save CV")
    return {"id": cv.id, "filename": cv.filename, "job_id": task.id, "sha256": sha256[:12]}


@app.get("/cvs")
def list_cvs(user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "candidate", db=db)
    rows = db.scalars(select(CV).where(CV.owner_id == user.id, CV.active == True)).all()
    return [
        {
            "id": c.id,
            "filename": c.filename,
            "size_bytes": c.size_bytes,
            "index_status": db.scalar(select(Task.state).where(Task.cv_id == c.id).order_by(Task.id.desc()).limit(1)),
        }
        for c in rows
    ]


@app.delete("/cvs/{cv_id}")
def delete_cv(cv_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    """FR-12 / S-03: Revocation-first in DB transaction, followed by async purge of file, vectors, and cache."""
    cv = db.get(CV, cv_id)
    if not cv or not cv.active or (user.role != "admin" and cv.owner_id != user.id):
        audit(db, user, f"denied delete CV {cv_id}", outcome="denied", resource_ref=f"cv:{cv_id}", request_id=request.state.request_id)
        db.commit()
        raise HTTPException(404, "CV not found")
    cv.active = False
    cv.text = ""
    now = datetime.now(timezone.utc)
    apps = db.scalars(select(Application).where(Application.cv_id == cv.id)).all()
    for a in apps:
        a.access_epoch = (a.access_epoch or 1) + 1
        a.revoked_at = now
        if a.status != "withdrawn":
            a.status = "withdrawn"
    db.query(Report).filter(
        Report.application_id.in_(select(Application.id).where(Application.cv_id == cv.id))
    ).delete(synchronize_session=False)
    db.add(Task(cv_id=cv.id, kind="purge"))
    audit(db, user, "delete CV and revoke access", resource_ref=f"cv:{cv.id}", request_id=request.state.request_id)
    db.commit()
    try:
        httpx.post(f"{RAG}/cache/invalidate/{cv.id}", headers=_internal_headers(), timeout=2)
    except httpx.HTTPError:
        pass
    return {"message": "Deleted"}


@app.post("/applications")
def apply(data: ApplyInput, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "candidate", db=db, request_id=request.state.request_id)
    job, cv = db.get(Job, data.job_id), db.get(CV, data.cv_id)
    if not job or not job.active or not cv or not cv.active or cv.owner_id != user.id:
        raise HTTPException(404, "Job or CV not found")
    if db.scalar(select(Application).where(Application.job_id == job.id, Application.candidate_id == user.id)):
        raise HTTPException(409, "Already applied")
    latest_rev = db.scalar(select(Revision.id).where(Revision.job_id == job.id).order_by(Revision.id.desc()).limit(1))
    application = Application(
        job_id=job.id,
        cv_id=cv.id,
        candidate_id=user.id,
        jd_revision_id=latest_rev,
        access_epoch=1,
    )
    db.add(application)
    db.flush()
    db.add(ReviewEvent(application_id=application.id, actor_id=user.id, status="submitted", note="Ứng viên nộp hồ sơ"))
    audit(db, user, "apply to job", resource_ref=f"app:{application.id}", request_id=request.state.request_id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Already applied")
    return {"id": application.id, "jd_revision_id": latest_rev}


@app.post("/applications/{application_id}/withdraw")
def withdraw_application(application_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    """FR-12 / S-03: Candidate withdraws a specific application, immediately revoking HR access & cache."""
    require(user, "candidate", db=db, request_id=request.state.request_id)
    application = db.get(Application, application_id)
    if not application or application.candidate_id != user.id:
        audit(db, user, f"denied withdraw app {application_id}", outcome="denied", resource_ref=f"app:{application_id}", request_id=request.state.request_id)
        db.commit()
        raise HTTPException(404, "Application not found")
    application.status = "withdrawn"
    application.revoked_at = datetime.now(timezone.utc)
    application.access_epoch = (application.access_epoch or 1) + 1
    db.query(Report).filter(Report.application_id == application.id).delete(synchronize_session=False)
    db.add(ReviewEvent(application_id=application.id, actor_id=user.id, status="withdrawn", note="Ứng viên rút hồ sơ & thu hồi quyền truy cập"))
    audit(db, user, "withdraw application", resource_ref=f"app:{application.id}", request_id=request.state.request_id)
    db.commit()
    try:
        httpx.post(f"{RAG}/cache/invalidate/{application.cv_id}", headers=_internal_headers(), timeout=2)
    except httpx.HTTPError:
        pass
    return {"message": "Withdrawn", "access_epoch": application.access_epoch}


@app.get("/applications")
def applications(user: User = Depends(current_user), db: Session = Depends(db_session)):
    stmt = select(Application, Job, CV).join(Job, Application.job_id == Job.id).join(CV, Application.cv_id == CV.id)
    if user.role == "candidate":
        stmt = stmt.where(Application.candidate_id == user.id)
    elif user.role == "recruiter":
        stmt = stmt.where(allowed_jobs(db, user), Application.revoked_at.is_(None))
    else:
        raise HTTPException(403, "Access denied")
    return [
        {
            "id": a.id,
            "job_id": a.job_id,
            "job": j.title,
            "cv": c.filename if c.active else "Deleted",
            "cv_active": c.active,
            "status": a.status,
            "revoked": a.revoked_at is not None,
            "jd_revision_id": a.jd_revision_id,
        }
        for a, j, c in db.execute(stmt)
    ]


@app.patch("/applications/{application_id}")
def update_status(application_id: int, data: StatusInput, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "recruiter", db=db, request_id=request.state.request_id)
    application = db.get(Application, application_id)
    job = db.get(Job, application.job_id) if application else None
    if not job or application.revoked_at is not None or not db.scalar(select(Job.id).where(Job.id == job.id, allowed_jobs(db, user))):
        audit(db, user, f"denied status update app {application_id}", outcome="denied", resource_ref=f"app:{application_id}", request_id=request.state.request_id)
        db.commit()
        raise HTTPException(404, "Application not found")
    if data.status not in ALLOWED_STATUSES:
        raise HTTPException(400, "Invalid status")
    safe_note = PIIRedactor.redact_text(data.note.strip())
    db.add(ReviewEvent(application_id=application_id, actor_id=user.id, status=data.status, note=safe_note))
    application.status = data.status
    audit(db, user, f"update application {application_id} to {data.status}", resource_ref=f"app:{application_id}", request_id=request.state.request_id)
    db.commit()
    return {"message": "Updated"}


def authorized_application(db: Session, user: User, application_id: int, lock: bool = False, request_id: str | None = None):
    require(user, "recruiter", db=db, request_id=request_id)
    stmt = (
        select(Application, CV, Job)
        .join(CV, Application.cv_id == CV.id)
        .join(Job, Application.job_id == Job.id)
        .where(
            Application.id == application_id,
            Application.revoked_at.is_(None),
            CV.active == True,
            allowed_jobs(db, user),
            Job.active == True,
        )
    )
    if lock:
        stmt = stmt.with_for_update()
    row = db.execute(stmt).first()
    if not row or not db.get(User, user.id).active:
        audit(
            db,
            user,
            f"denied access to application {application_id}",
            outcome="denied",
            resource_ref=f"app:{application_id}",
            request_id=request_id,
        )
        db.commit()
        raise HTTPException(404, "Application unavailable")
    return row


@app.post("/applications/{application_id}/reports")
def analyze_cv(application_id: int, data: QuestionInput, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    application, cv, job = authorized_application(db, user, application_id, request_id=request.state.request_id)
    if db.scalar(select(Task.state).where(Task.cv_id == cv.id, Task.kind == "index").order_by(Task.id.desc()).limit(1)) != "done":
        raise HTTPException(409, "CV chưa được lập chỉ mục")

    jd = job.description
    revision = db.scalar(select(Revision.id).where(Revision.job_id == job.id).order_by(Revision.id.desc()).limit(1))
    criteria_rows = _criteria_for_revision(db, revision)
    criteria_texts = [c["requirement"] for c in criteria_rows]
    epoch_before = application.access_epoch or 1
    membership = db.get(Membership, user.id)
    tenant_id = membership.org_id if membership else None

    cached = db.scalar(
        select(Report).where(
            Report.application_id == application_id,
            Report.jd == jd,
            Report.question == data.question,
        )
    )
    if cached and cached.result.get("jd_revision") == revision and cached.result.get("access_epoch", epoch_before) == epoch_before:
        audit(db, user, f"reuse analysis for application {application_id}", resource_ref=f"app:{application_id}", request_id=request.state.request_id)
        db.commit()
        return cached.result

    try:
        response = httpx.post(
            RAG + "/analysis",
            headers=_internal_headers(),
            json={
                "cv": cv.id,
                "jd": jd,
                "question": data.question,
                "criteria": criteria_texts,
                "tenant_id": tenant_id,
                "application_id": application_id,
                "jd_revision_id": revision,
                "access_epoch": epoch_before,
            },
            timeout=25,
        )
        response.raise_for_status()
        result = response.json()
        result["cv_id"] = cv.id
        result["jd_revision"] = revision
        result["access_epoch"] = epoch_before
    except httpx.HTTPStatusError as exc:
        audit(
            db,
            user,
            f"analysis service returned {exc.response.status_code} for application {application_id}",
            outcome="failure",
            resource_ref=f"app:{application_id}",
            request_id=request.state.request_id,
        )
        db.commit()
        if exc.response.status_code == 502:
            raise HTTPException(502, "Không xác minh được trích dẫn từ phản hồi AI")
        raise HTTPException(503, "Dịch vụ phân tích tạm thời không khả dụng")
    except httpx.HTTPError:
        audit(
            db,
            user,
            f"analysis service failed for application {application_id}",
            outcome="failure",
            resource_ref=f"app:{application_id}",
            request_id=request.state.request_id,
        )
        db.commit()
        raise HTTPException(503, "Dịch vụ phân tích tạm thời không khả dụng")

    # Final epoch & scope re-authorization before persisting/returning (RT-05, RT-06, S-03)
    db.expire_all()
    app_after, cv, job = authorized_application(db, user, application_id, lock=True, request_id=request.state.request_id)
    if (app_after.access_epoch or 1) != epoch_before or app_after.revoked_at is not None:
        raise HTTPException(409, "Quyền truy cập hồ sơ đã thay đổi")
    current_revision = db.scalar(select(Revision.id).where(Revision.job_id == job.id).order_by(Revision.id.desc()).limit(1))
    if job.description != jd or revision != current_revision:
        raise HTTPException(409, "JD đã thay đổi")

    db.add(Report(application_id=application_id, jd=jd, question=data.question, result=result))
    audit(db, user, "analyze application " + str(application_id), resource_ref=f"app:{application_id}", request_id=request.state.request_id)
    db.commit()
    return result


@app.get("/applications/{application_id}/reports")
def list_reports(application_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    _, _, job = authorized_application(db, user, application_id, request_id=request.state.request_id)
    return [
        {"id": r.id, "question": r.question, "result": r.result}
        for r in db.scalars(select(Report).where(Report.application_id == application_id, Report.jd == job.description))
    ]


@app.delete("/reports/{report_id}")
def remove_report(report_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(404)
    authorized_application(db, user, report.application_id, request_id=request.state.request_id)
    db.delete(report)
    audit(db, user, "delete report", resource_ref=f"report:{report_id}", request_id=request.state.request_id)
    db.commit()
    return {"deleted": True}


@app.get("/admin")
def admin(request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "admin", db=db, request_id=request.state.request_id)
    org_map = {m.user_id: m.org_id for m in db.scalars(select(Membership))}
    return {
        "organizations": [{"id": org.id, "name": org.name} for org in db.scalars(select(Organization))],
        "users": [
            {
                "id": u.id,
                "name": u.name,
                "email_masked": PIIRedactor.mask_email(u.email),
                "role": u.role,
                "active": u.active,
                "org_id": org_map.get(u.id),
            }
            for u in db.scalars(select(User))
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
            for a in db.scalars(select(Audit).order_by(Audit.id.desc()).limit(100))
        ],
        "tasks": [
            {"id": t.id, "cv_id": t.cv_id, "kind": t.kind, "state": t.state, "attempts": t.attempts, "error": t.error}
            for t in db.scalars(select(Task).order_by(Task.id.desc()).limit(100))
        ],
    }


@app.put("/admin/users/{uid}")
def toggle(uid: int, active: bool, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "admin", db=db, request_id=request.state.request_id)
    target = db.get(User, uid)
    if not target or target.role == "admin":
        raise HTTPException(400)
    target.active = active
    audit(db, user, f"set active={active} user {uid}", resource_ref=f"user:{uid}", request_id=request.state.request_id)
    db.commit()
    return {"active": active}


@app.post("/admin/tasks/{tid}/retry")
def retry(tid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "admin", db=db, request_id=request.state.request_id)
    task = db.get(Task, tid)
    if not task or task.state != "failed":
        raise HTTPException(409)
    task.state, task.attempts, task.next_run, task.error = "queued", 0, 0, ""
    audit(db, user, f"retry task {tid}", resource_ref=f"task:{tid}", request_id=request.state.request_id)
    db.commit()
    return {"state": task.state}


@app.get("/jobs/{jid}/versions")
def versions(jid: int, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "recruiter", db=db)
    job = db.get(Job, jid)
    if not job or not db.scalar(select(Job.id).where(Job.id == job.id, allowed_jobs(db, user))):
        raise HTTPException(404)
    return [
        {
            "version": r.id,
            "title": r.title,
            "description": r.description,
            "criteria": _criteria_for_revision(db, r.id),
        }
        for r in db.scalars(select(Revision).where(Revision.job_id == jid).order_by(Revision.id.desc()))
    ]


@app.get("/applications/{aid}/history")
def review_history(aid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    application = db.get(Application, aid)
    if not application:
        raise HTTPException(404)
    if user.role == "candidate":
        if application.candidate_id != user.id:
            audit(db, user, f"denied history app {aid}", outcome="denied", resource_ref=f"app:{aid}", request_id=request.state.request_id)
            db.commit()
            raise HTTPException(404)
    else:
        authorized_application(db, user, aid, request_id=request.state.request_id)
    return [
        {"status": r.status, "note": r.note, "time": r.created_at}
        for r in db.scalars(select(ReviewEvent).where(ReviewEvent.application_id == aid).order_by(ReviewEvent.id))
    ]


@app.get("/applications/{aid}/file")
def download(aid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    _, cv, _ = authorized_application(db, user, aid, request_id=request.state.request_id)
    audit(db, user, f"download CV {cv.id}", resource_ref=f"cv:{cv.id}", request_id=request.state.request_id)
    db.commit()
    return FileResponse(cv.path, filename=cv.filename)


@app.put("/me")
def profile(data: ProfileInput, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    if not data.name.strip() or len(data.name) > 255:
        raise HTTPException(400)
    user.name = data.name.strip()
    if data.phone is not None:
        user.phone = data.phone.strip() or None
    if data.profile_summary is not None:
        user.profile_summary = data.profile_summary.strip() or None
    audit(db, user, "update profile", resource_ref=f"user:{user.id}", request_id=request.state.request_id)
    db.commit()
    return {
        "name": user.name,
        "phone_masked": PIIRedactor.mask_phone(user.phone),
        "profile_summary": user.profile_summary,
    }


@app.put("/admin/users/{uid}/organization/{org_id}")
def assign_organization(uid: int, org_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "admin", db=db, request_id=request.state.request_id)
    target = db.get(User, uid)
    if not target or target.role != "recruiter" or not db.get(Organization, org_id):
        raise HTTPException(400)
    db.merge(Membership(user_id=uid, org_id=org_id))
    audit(db, user, f"assign user {uid} to org {org_id}", resource_ref=f"user:{uid}", request_id=request.state.request_id)
    db.commit()
    return {"organization_id": org_id}


@app.get("/applications/{aid}/candidate")
def view_candidate(
    aid: int,
    request: Request,
    reveal: bool = False,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    application, _, _ = authorized_application(db, user, aid, request_id=request.state.request_id)
    person = db.get(User, application.candidate_id)
    audit(
        db,
        user,
        f"view profile ({'full' if reveal else 'masked'}) for application {aid}",
        resource_ref=f"app:{aid}",
        request_id=request.state.request_id,
    )
    db.commit()
    return {
        "name": person.name,
        "email": person.email if reveal else PIIRedactor.mask_email(person.email),
        "phone": person.phone if reveal else PIIRedactor.mask_phone(person.phone),
        "profile_summary": person.profile_summary,
        "masked": not reveal,
    }


@app.get("/me")
def me(user: User = Depends(current_user)):
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
        "phone_masked": PIIRedactor.mask_phone(user.phone),
        "profile_summary": user.profile_summary,
    }


@app.get("/admin/services")
def service_status(request: Request, user: User = Depends(current_user), db: Session = Depends(db_session)):
    require(user, "admin", db=db, request_id=request.state.request_id)
    try:
        ai = httpx.get(RAG + "/health", timeout=2).json()
    except (httpx.HTTPError, ValueError):
        ai = {"status": "unavailable", "vectors": "unknown", "cache": "unknown"}
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=45)
    workers = [
        {"worker_id": w.worker_id, "status": "online" if w.last_seen.replace(tzinfo=timezone.utc) >= cutoff else "stale", "last_seen": w.last_seen}
        for w in db.scalars(select(WorkerHeartbeat))
    ]
    return {
        "api": "available",
        "database": "available",
        "rag": ai,
        "workers": workers,
        "queued": db.query(Task).filter_by(state="queued").count(),
        "failed": db.query(Task).filter_by(state="failed").count(),
        "done": db.query(Task).filter_by(state="done").count(),
    }
