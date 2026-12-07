"""Synthetic demo data seeder for TalentBridge / CiteHire (C-06: strictly synthetic CVs & JDs, idempotent).

Populates G3 v2.1 tables: users, organizations, memberships, jobs (org_id + active_jd_version_id),
jd_versions, jd_criteria, cvs, cv_versions, applications (org_id + cv_version_id + jd_revision_id),
application_history, processing_jobs, outbox_events, and audit_events.

Run inside the API container:
    docker compose exec api python seed_demo.py
"""
from __future__ import annotations

import io
import os
from pathlib import Path

from docx import Document
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.orm import Session

from application.criteria_service import normalize_jd_criteria
from database import (
    Application,
    CV,
    CVVersion,
    Job,
    User,
    engine,
    migrate_legacy_data,
)
from infrastructure.file_storage import LocalPrivateFileStorage
from infrastructure.repositories import SQLAlchemyRepositoryAdapter

passwords = PasswordHash.recommended()
storage = LocalPrivateFileStorage(Path(os.getenv("FILE_ROOT", "/data/files")))


def _make_docx_bytes(heading: str, sections: list[tuple[str, list[str]]]) -> bytes:
    doc = Document()
    doc.add_heading(heading, level=1)
    for title, lines in sections:
        doc.add_heading(title, level=2)
        for line in lines:
            doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _get_or_create_user(
    repo: SQLAlchemyRepositoryAdapter,
    *,
    email: str,
    name: str,
    password: str,
    role: str,
    phone: str | None = None,
    profile_summary: str | None = None,
    org_name: str | None = None,
) -> tuple[User, int | None]:
    user = repo.get_user_by_email(email)
    if not user:
        user = repo.create_user(
            email=email,
            name=name,
            password_hash=passwords.hash(password),
            role=role,
            phone=phone,
            profile_summary=profile_summary,
        )
    org_id = None
    if role == "recruiter":
        org_id = repo.get_primary_org_id(user.id)
        if org_id is None:
            org = repo.create_organization(org_name or name)
            repo.add_or_update_membership(org.id, user.id, role="org_admin", status="active")
            org_id = org.id
    return user, org_id


def _get_or_create_job(
    repo: SQLAlchemyRepositoryAdapter,
    *,
    owner: User,
    org_id: int,
    title: str,
    description: str,
) -> tuple[Job, int]:
    job = repo.db.scalar(select(Job).where(Job.owner_id == owner.id, Job.title == title))
    if job:
        if job.org_id is None:
            job.org_id = org_id
        latest = repo.get_latest_revision(job.id)
        if latest and job.active_jd_version_id is None:
            job.active_jd_version_id = latest.id
        return job, (latest.id if latest else job.active_jd_version_id)

    specs = [
        {
            "ordinal": s.ordinal,
            "kind": s.kind,
            "requirement": s.requirement,
            "required": s.required,
        }
        for s in normalize_jd_criteria(description)
    ]
    job, rev = repo.create_job_with_version(
        owner_id=owner.id,
        org_id=org_id,
        title=title,
        description=description,
        criteria=specs,
        status="open",
    )
    repo.record_audit(
        owner.id,
        f"seed job {title}",
        org_id=org_id,
        outcome="success",
        resource_ref=f"job:{job.id}",
    )
    return job, rev.id


def _get_or_create_cv(
    repo: SQLAlchemyRepositoryAdapter,
    *,
    owner: User,
    filename: str,
    heading: str,
    sections: list[tuple[str, list[str]]],
) -> tuple[CV, CVVersion]:
    existing = repo.db.scalar(
        select(CV).where(CV.owner_id == owner.id, CV.filename == filename, CV.active == True)
    )
    if existing:
        ver = repo.get_latest_cv_version(existing.id)
        if ver is None:
            ver = CVVersion(
                cv_id=existing.id,
                candidate_id=owner.id,
                version_no=1,
                object_key=existing.path,
                sha256=existing.sha256 or ("0" * 64),
                mime_type=existing.mime_type or "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                size_bytes=existing.size_bytes or 1,
                extraction_status="pending",
            )
            repo.db.add(ver)
            repo.flush()
        return existing, ver

    raw_bytes = _make_docx_bytes(heading, sections)
    stored_path, sha256, mime_type, size_bytes = storage.validate_and_store(filename, raw_bytes)
    cv, cv_version = repo.create_cv_with_version(
        candidate_id=owner.id,
        filename=filename,
        object_key=stored_path,
        sha256=sha256,
        mime_type=mime_type,
        size_bytes=size_bytes,
    )
    repo.enqueue_processing_job(
        cv_id=cv.id,
        cv_version_id=cv_version.id,
        kind="extract",
        idempotency_key=f"extract:cv_ver:{cv_version.id}",
        event_type="job.extract.queued",
    )
    repo.record_audit(
        owner.id,
        "seed upload CV",
        outcome="success",
        resource_ref=f"cv:{cv.id}",
    )
    return cv, cv_version


def _get_or_create_application(
    repo: SQLAlchemyRepositoryAdapter,
    *,
    candidate: User,
    job: Job,
    org_id: int,
    rev_id: int,
    cv: CV,
    cv_version: CVVersion,
    hr: User,
    status: str = "submitted",
    note: str = "",
) -> Application:
    existing = repo.get_application_for_job_and_candidate(job.id, candidate.id, active_only=False)
    if existing:
        if existing.org_id is None:
            existing.org_id = org_id
        if existing.cv_version_id is None:
            existing.cv_version_id = cv_version.id
        return existing

    app_row = repo.create_application(
        org_id=org_id,
        job_id=job.id,
        jd_version_id=rev_id,
        candidate_id=candidate.id,
        cv_id=cv.id,
        cv_version_id=cv_version.id,
        initial_note="Ứng viên nộp hồ sơ trực tuyến",
    )
    if status != "submitted":
        repo.update_application_status(app_row.id, hr.id, status, note)

    repo.enqueue_processing_job(
        cv_id=cv.id,
        cv_version_id=cv_version.id,
        application_id=app_row.id,
        access_epoch=app_row.access_epoch,
        kind="index",
        idempotency_key=f"index:app:{app_row.id}:cv_ver:{cv_version.id}:epoch:{app_row.access_epoch}",
        event_type="job.index.queued",
    )
    return app_row


def seed() -> None:
    migrate_legacy_data()

    with Session(engine) as db, db.begin():
        repo = SQLAlchemyRepositoryAdapter(db)

        # 1. Two HR accounts belonging to two separate organizations (for S-01 multi-tenant testing)
        hr1, org1 = _get_or_create_user(
            repo,
            email="hr.vietcloud@demo.talentbridge.vn",
            name="Trần Minh Anh (HR VietCloud)",
            password="HRVietCloud@2026",
            role="recruiter",
            org_name="Công ty Công nghệ VietCloud",
        )
        hr2, org2 = _get_or_create_user(
            repo,
            email="hr.novapay@demo.talentbridge.vn",
            name="Nguyễn Bảo Ngọc (HR NovaPay)",
            password="HRNovaPay@2026",
            role="recruiter",
            org_name="FinTech NovaPay",
        )

        # 2. Two Candidate accounts (synthetic profiles)
        cand1, _ = _get_or_create_user(
            repo,
            email="khoi.le@demo.talentbridge.vn",
            name="Lê Minh Khôi",
            password="Candidate@2026",
            role="candidate",
            phone="0912345678",
            profile_summary="Kỹ sư phần mềm 3 năm kinh nghiệm Python/FastAPI, PostgreSQL, Docker và xây dựng hệ thống RAG.",
        )
        cand2, _ = _get_or_create_user(
            repo,
            email="ha.pham@demo.talentbridge.vn",
            name="Phạm Thu Hà",
            password="Candidate@2026",
            role="candidate",
            phone="0987654321",
            profile_summary="Lập trình viên Frontend React & QA Automation, chú trọng trải nghiệm người dùng chuẩn WCAG và kiểm thử API.",
        )

        # 3. Five Sample JDs with verifiable job-related criteria (FR-02 / FR-06)
        j1, r1 = _get_or_create_job(
            repo,
            owner=hr1,
            org_id=org1,
            title="Kỹ sư Backend Python / FastAPI",
            description=(
                "Thành thạo ngôn ngữ Python và xây dựng REST API bằng FastAPI\n"
                "Tối thiểu 2 năm kinh nghiệm thiết kế cơ sở dữ liệu PostgreSQL và tối ưu truy vấn\n"
                "Có kinh nghiệm đóng gói và triển khai hệ thống bằng Docker Compose\n"
                "Hiểu biết về xác thực JWT, phân quyền RBAC và bảo mật API\n"
                "Ưu tiên ứng viên từng tích hợp Vector Database (Qdrant) hoặc Redis Cache"
            ),
        )
        j2, r2 = _get_or_create_job(
            repo,
            owner=hr1,
            org_id=org1,
            title="Kỹ sư AI / RAG & Xử lý Ngôn ngữ Tự nhiên",
            description=(
                "Có kinh nghiệm xây dựng pipeline RAG gồm chunking, embedding và truy xuất ngữ nghĩa\n"
                "Thành thạo Python và tích hợp các mô hình LLM (Gemini, OpenAI hoặc Ollama)\n"
                "Biết đánh giá chất lượng RAG (Context Relevance, Groundedness, chống hallucination)\n"
                "Tốt nghiệp Đại học chuyên ngành Khoa học Máy tính hoặc Kỹ thuật Phần mềm\n"
                "Ưu tiên hiểu biết về phòng chống Prompt Injection và bảo vệ dữ liệu PII"
            ),
        )
        j3, r3 = _get_or_create_job(
            repo,
            owner=hr1,
            org_id=org1,
            title="Kỹ sư DevOps & Hạ tầng Bảo mật",
            description=(
                "Thành thạo Docker, Docker Compose và cấu hình container chạy non-root\n"
                "Có kinh nghiệm quản trị PostgreSQL Primary–Replica và sao lưu phục hồi dữ liệu\n"
                "Biết thiết kế phân tách mạng nội bộ và quản lý biến môi trường bí mật (.env)\n"
                "Ưu tiên kinh nghiệm cấu hình Nginx reverse proxy và giám sát dịch vụ"
            ),
        )
        j4, r4 = _get_or_create_job(
            repo,
            owner=hr2,
            org_id=org2,
            title="Lập trình viên Frontend ReactJS",
            description=(
                "Tối thiểu 2 năm kinh nghiệm phát triển ứng dụng SPA bằng ReactJS và JavaScript/TypeScript\n"
                "Thành thạo tích hợp REST API, quản lý trạng thái và xử lý lỗi thân thiện người dùng\n"
                "Nắm vững thiết kế responsive, khả năng truy cập WCAG và tối ưu hiệu năng giao diện\n"
                "Ưu tiên có kinh nghiệm làm việc với Vite và đóng gói giao diện bằng Nginx"
            ),
        )
        j5, r5 = _get_or_create_job(
            repo,
            owner=hr2,
            org_id=org2,
            title="Chuyên viên Kiểm thử Tự động (QA Automation)",
            description=(
                "Có kinh nghiệm viết kiểm thử tự động cho REST API bằng Python unittest hoặc pytest\n"
                "Biết kiểm thử bảo mật cơ bản như phân quyền chéo (IDOR) và kiểm tra dữ liệu đầu vào\n"
                "Có kỹ năng kiểm thử quy trình đầu-cuối (end-to-end) và báo cáo lỗi rõ ràng\n"
                "Ưu tiên biết sử dụng Docker để chạy môi trường kiểm thử độc lập"
            ),
        )

        # 4. Three Synthetic Sample CVs (.docx) with realistic content (and fake PII to verify redaction!)
        cv1, cv1_ver = _get_or_create_cv(
            repo,
            owner=cand1,
            filename="CV_LeMinhKhoi_Backend_AI.docx",
            heading="LÊ MINH KHÔI — Backend & AI/RAG Engineer",
            sections=[
                ("Thông tin liên hệ (dữ liệu giả lập)", [
                    "Email: khoi.le@demo.talentbridge.vn | Điện thoại: 0912345678 | CCCD: 048201009876",
                    "Địa chỉ: Đà Nẵng, Việt Nam",
                ]),
                ("Kinh nghiệm làm việc", [
                    "2023 – 2026: Kỹ sư Backend Python tại Công ty Phần mềm Sông Hàn. Xây dựng hệ thống REST API phục vụ hơn 50.000 người dùng bằng Python 3.12, FastAPI và SQLAlchemy.",
                    "Thiết kế schema PostgreSQL 16 với mô hình Primary–Replica, tối ưu chỉ mục B-tree và triển khai xác thực JWT kết hợp băm mật khẩu Argon2 và phân quyền RBAC theo từng tổ chức.",
                    "Xây dựng pipeline RAG trích xuất PDF/DOCX, phân đoạn văn bản 1000 ký tự có overlap 15%, lập chỉ mục vector bằng Qdrant và Redis cache giúp giảm độ trễ hỏi đáp xuống dưới 2 giây.",
                    "Áp dụng các cơ chế kiểm chứng trích dẫn nguyên văn (Groundedness) và lọc Prompt Injection cho hệ thống trợ lý tra cứu tài liệu nội bộ.",
                    "Đóng gói toàn bộ dịch vụ bằng Docker Compose với phân tách mạng nội bộ và container chạy non-root.",
                ]),
                ("Học vấn", [
                    "2019 – 2023: Cử nhân Kỹ thuật Phần mềm, Trường Đại học Duy Tân (GPA 3.6/4.0).",
                ]),
            ],
        )

        cv2, cv2_ver = _get_or_create_cv(
            repo,
            owner=cand1,
            filename="CV_LeMinhKhoi_DevOps.docx",
            heading="LÊ MINH KHÔI — DevOps & Infrastructure Engineer",
            sections=[
                ("Tóm tắt", [
                    "Kỹ sư hệ thống có 3 năm kinh nghiệm vận hành Docker, Docker Compose, Nginx reverse proxy và cụm cơ sở dữ liệu PostgreSQL.",
                ]),
                ("Kỹ năng & Dự án", [
                    "Triển khai cụm PostgreSQL 16 gồm 1 Primary và 2 Hot Standby Streaming Replicas có kịch bản sao lưu định kỳ và kiểm thử khôi phục.",
                    "Thiết lập phân vùng mạng Docker nội bộ (internal network) để cô lập cơ sở dữ liệu khỏi tầng AI/Web, quản lý bí mật qua biến môi trường tách biệt mã nguồn.",
                    "Cấu hình Nginx không dùng quyền root (nginx-unprivileged) với các security headers như X-Frame-Options và X-Content-Type-Options.",
                ]),
            ],
        )

        cv3, cv3_ver = _get_or_create_cv(
            repo,
            owner=cand2,
            filename="CV_PhamThuHa_Frontend_QA.docx",
            heading="PHẠM THU HÀ — Frontend ReactJS & QA Automation",
            sections=[
                ("Thông tin liên hệ (dữ liệu giả lập)", [
                    "Email: ha.pham@demo.talentbridge.vn | SĐT: 0987654321",
                ]),
                ("Kinh nghiệm làm việc", [
                    "2023 – 2026: Lập trình viên Frontend ReactJS tại Công ty FinTech Miền Trung. Phát triển các ứng dụng SPA bằng React 19, Vite và TypeScript tích hợp REST API.",
                    "Thiết kế hệ thống giao diện đáp ứng (responsive) tuân thủ chuẩn tương phản và điều hướng bàn phím WCAG 2.1 AA, đóng gói triển khai qua Nginx container.",
                    "Xây dựng bộ kiểm thử tự động REST API bằng Python unittest và pytest, kiểm thử kịch bản chống truy cập chéo tổ chức (IDOR) và kiểm tra dữ liệu đầu vào biên.",
                ]),
                ("Học vấn", [
                    "2019 – 2023: Cử nhân Công nghệ Thông tin, Đại học Bách Khoa Đà Nẵng.",
                ]),
            ],
        )

        # 5. Five Sample Applications across both HR organizations
        _get_or_create_application(
            repo,
            candidate=cand1,
            job=j1,
            org_id=org1,
            rev_id=r1,
            cv=cv1,
            cv_version=cv1_ver,
            hr=hr1,
            status="in_review",
            note="Hồ sơ có kinh nghiệm trực tiếp về FastAPI, PostgreSQL và Qdrant; chờ đối chiếu bằng chứng chi tiết.",
        )
        _get_or_create_application(
            repo,
            candidate=cand1,
            job=j2,
            org_id=org1,
            rev_id=r2,
            cv=cv1,
            cv_version=cv1_ver,
            hr=hr1,
            status="submitted",
        )
        _get_or_create_application(
            repo,
            candidate=cand1,
            job=j3,
            org_id=org1,
            rev_id=r3,
            cv=cv2,
            cv_version=cv2_ver,
            hr=hr1,
            status="shortlisted",
            note="Phù hợp với tiêu chí Docker non-root và PostgreSQL streaming replication.",
        )
        _get_or_create_application(
            repo,
            candidate=cand2,
            job=j4,
            org_id=org2,
            rev_id=r4,
            cv=cv3,
            cv_version=cv3_ver,
            hr=hr2,
            status="shortlisted",
            note="Kinh nghiệm React + Vite + WCAG rất sát yêu cầu; mời phỏng vấn kỹ thuật.",
        )
        _get_or_create_application(
            repo,
            candidate=cand2,
            job=j5,
            org_id=org2,
            rev_id=r5,
            cv=cv3,
            cv_version=cv3_ver,
            hr=hr2,
            status="submitted",
        )

    print(
        "Seeded demo accounts, 2 organizations, 5 JDs (with versions & criteria), "
        "3 synthetic DOCX CVs (with cv_versions), 5 applications, processing_jobs, and outbox_events."
    )


if __name__ == "__main__":
    seed()
