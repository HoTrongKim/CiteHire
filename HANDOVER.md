# Tài liệu Bàn giao Dự án CiteHire / TalentBridge (Nhóm G3)

**Ngày bàn giao:** 2026-12-01  
**Repository:** `https://github.com/HoTrongKim/CiteHire.git`  
**Nhánh triển khai hiện tại:** `develop`  
**Trạng thái hạ tầng Cloud:** Đã triển khai trực tuyến trên **Railway** (project `content-adventure`, gói Free 3 dịch vụ: `Postgres`, `rag`, `api` kèm Web SPA tích hợp). Public URL: `https://api-production-2837c2c3.up.railway.app`.

---

## 1. Tóm tắt những gì đã hoàn thành

Toàn bộ kiến trúc hệ thống đã được nâng cấp và kiểm chứng để khớp với bộ tài liệu đặc tả nhóm G3 (`G3_Architectural_Drivers.pdf`, `G3_ADD`, `G3_C&C_Diagrams.docx` v2.1, `G3_Database_Design_Diagrams.docx` v2.1, `G3_Software_Architecture.docx` v3.0):

1. **Database Design v2.1 & Repository DAL (`db-dal`)**
   - `infra/g3_schema.sql`: DDL PostgreSQL 16 chuẩn gồm **4 schema (`identity`, `recruitment`, `rag`, `ops`)**, **17 bảng**, khóa ngoại tổ hợp chống rò rỉ chéo tenant, partial index (`outbox_events`, `evidence_chunks`), role `citehire_app` (`NOBYPASSRLS`) và chính sách RLS mẫu.
   - `backend/database.py`, `backend/processing.py`: Mở rộng ORM tương thích cả PostgreSQL 16 và SQLite (cho unit test), bổ sung `CVVersion`, `EvidenceChunkRecord`, `CriterionResultRecord`, `CitationRecord`, `OutboxEvent`, composite PK `(org_id, user_id)` trên `Membership`, `jobs.status` (`draft|open|closed`), `active_jd_version_id`, `ProcessingJob` với lease fencing (`lease_token`, `lease_until`, `idempotency_key`, `access_epoch`).
   - `backend/domain/repositories.py` & `backend/infrastructure/repositories.py`: Tách `IRepositoryUnitOfWork` (thuần Python ABC) và `SQLAlchemyRepositoryAdapter`.

2. **Backend Application Services, Bảo mật & Internal API `C18` (`backend-api`)**
   - Tách logic từ `backend/main.py` sang `backend/application/{auth_service,job_service,cv_service,matching_service,review_service}.py`.
   - Sửa lỗi **pin phiên bản JD/CV** (`application.jd_revision_id`, `cv_version_id`) để đánh giá & lịch sử báo cáo không bị nhảy sang JD mới khi HR sửa JD.
   - Tách luồng `POST /cvs` (`202 Accepted` → job `extract` riêng tư) và `POST /applications` (pin version → job `index` gắn `tenant_id`, `application_id`, `access_epoch`).
   - Thu hồi tức thì (`POST /applications/{id}/withdraw`, `DELETE /cvs/{id}`): tăng `access_epoch`, ghi `revoked_at`, enqueue `purge_scope` / `purge_file`, xóa cache & báo cáo.
   - Máy trạng thái xét duyệt thủ công (`FR-11`, `409 Conflict` khi chuyển trạng thái không hợp lệ), rate limiter (`429`), bulkhead (`503`) cho endpoint AI, và audit fail-safe (`FR-13`, `RT-11`).
   - Bổ sung đủ **13 endpoint nội bộ `C18`** (`/internal/*`, bảo vệ bằng `X-Internal-Token`) cho worker & outbox relay.

3. **Cô lập AI/RAG, Signed Scope `C12`, Resilience & Adapters (`ai-rag`)**
   - `backend/domain/scope_token.py`: Ký & xác thực HMAC-SHA256 `X-Scope-Token` (`C12`) giữa Backend/Worker và RAG.
   - `backend/infrastructure/vector_adapters.py` & `backend/application/rag_orchestrator.py`: Lọc bắt buộc theo `tenant_id` + `application_id` + `access_epoch` + `cv_id` ở cả tầng Qdrant/Chroma/InMemory lẫn post-retrieval `AccessPolicy.verify_retrieved_chunks()`.
   - `backend/infrastructure/resilience.py`: Tách 3 Circuit Breaker độc lập (`llm_breaker`, `vector_breaker`, `embed_breaker`) với single-probe Half-Open và ngân sách lỗi nhanh **≤ 5 giây** (`A-01`, `A-03`).
   - `ChromaVectorStoreAdapter` + `scripts/reindex_vectors.py` (`M-02`), mở rộng `PromptInjectionGuard` > 40 mẫu Anh/Việt (`S-02`), hỗ trợ `embed_batch()` và bulk upsert (`P-02`).

4. **RabbitMQ, Outbox Relay & Worker không SQL (`async-worker`)**
   - `compose.yaml` & `backend/Dockerfile`: Thêm `rabbitmq:3.13-management-alpine` (`cv.jobs` + DLQ `cv.jobs.dlq`) và `outbox-relay` (`target: relay`).
   - `backend/worker.py` & `backend/outbox_relay.py`: **0 import SQL/DB**, giao tiếp hoàn toàn qua `/internal/*` (`C18`), hỗ trợ 4 loại job (`extract`, `index`, `purge_scope`, `purge_file`), lease renewal, fencing `409`, manual ACK sau commit.
   - `backend/infrastructure/ocr_extractor.py`: Plugin `OCRDocumentExtractor` (`M-03`, mặc định tắt `ENABLE_OCR=false` theo `C-05`).

5. **Frontend React (`frontend-ui`)**
   - `frontend/src.jsx`, `frontend/Review.jsx`, `frontend/style.css`, `frontend/icons.jsx`: Sửa lọc job HR theo `org_id`, hiển thị job `draft`/`closed` cho recruiter (`include_drafts=true`), trình soạn thảo/chuẩn hóa tiêu chí JD (`CriteriaEditor`), upload nhiều CV + tự động poll tiến độ 4s, banner degraded mode khi AI `503`/`504`, metadata nguồn trích dẫn (`chunk_id`, version, epoch), và Admin Dashboard hiển thị circuit breakers + queue/outbox.
   - `frontend/nginx.conf` & `frontend/Dockerfile`: Cấu hình template Nginx động (`API_UPSTREAM`, `NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1`), chạy tốt cả trên Docker Compose lẫn PaaS.

6. **Bộ dữ liệu tổng hợp, 12 Kịch bản QA & CI/CD (`qa-cicd`)**
   - `scripts/generate_synthetic_dataset.py` (50 CV PDF/DOCX, 5 JD, 30 CV prompt-injection, 50 cặp gán nhãn).
   - `ai_manifest.json`, `scripts/check_drift.py`, `.github/workflows/ci.yml`.
   - `tests/test_architecture_layers.py` + `tests/test_workflow.py` + 10 bộ test QA trong `tests/qa/`.
   - `scripts/eval_ai_quality.py`, `scripts/bench_p01_matching.py`, `scripts/bench_p02_ingestion.py`, `scripts/bench_p03_cache.py`.

7. **Tính năng bổ sung & Tích hợp Triển khai Production (`develop`)**
   - **Google OAuth 2.0 (`google-auth`, `core-backend`, `frontend-ui`)**: `backend/infrastructure/google_oauth.py` (`GoogleOAuthAdapter`, HMAC-SHA256 signed `state` có TTL), các endpoint `GET /api/auth/google/config`, `GET /api/auth/google/url?role=candidate|recruiter`, `POST /api/auth/google/callback`, tự động liên kết tài khoản cùng email đã xác minh hoặc tạo mới Candidate/Recruiter (kèm Organization & Membership), bổ sung `auth_provider`, `google_sub`, `avatar_url`, trang `/login/callback` và nút "Tiếp tục với Google" trên UI.
   - **xKiro Multi-Model Gateway & Admin Switcher (`ai-config`, `core-backend`, `frontend-ui`)**: `OpenAILLMAdapter` hỗ trợ `OPENAI_BASE_URL=https://api.xkiro.com/v1` (`cohere/command-a`, `cohere/command-a-plus`, `cohere/command-a-vision`, `sensenova/sensenova-6.8-flash-lite`, `cohere/command-a-reasoning`), `EMBED_PROVIDER=local` (768-dim), endpoint chuyển model trực tiếp không cần restart (`PUT /api/admin/ai-model` → `PUT /internal/ai-model`) và dropdown chọn model trong Admin Console.
   - **Vision OCR Fallback (`ai-config`)**: `OCRDocumentExtractor` giữ mặc định `ENABLE_OCR=false` (`C-05`), khi bật `ENABLE_OCR=true` và thiếu Tesseract sẽ tự fallback sang `VISION_LLM_MODEL` (`cohere/command-a-vision`) cho ảnh `.png/.jpg/.jpeg`.
   - **CV Multi-Version (`google-auth`, `core-backend`, `frontend-ui`)**: `POST /api/cvs/{cv_id}/versions` và `GET /api/cvs/{cv_id}/versions` cho phép ứng viên tải lên phiên bản CV mới (`v2`, `v3`, ...) và xem lịch sử phiên bản mà **không** làm thay đổi `cv_version_id` đã chốt trên các hồ sơ ứng tuyển trước đó.
   - **Admin Organizations & RabbitMQ DLQ Inspection**: `POST /api/admin/organizations` tạo tổ chức trực tiếp từ Admin Console; `inspect_rabbitmq_status()` trong `backend/infrastructure/queue_adapter.py` kiểm tra `queue_depth` / `dlq_depth` thực tế qua `pika` (fallback về `outbox_polling` khi không cấu hình `RABBITMQ_URL`).
   - **Single-Service SPA Hosting (`STATIC_WEB_DIR` + `Dockerfile.railway-app`)**: `_ApiPrefixMiddleware` (strip `/api`), mount `/assets`, catch-all SPA fallback trong `backend/main.py` cùng `Dockerfile.railway-app` và `.dockerignore` giúp đóng gói Frontend + Backend API gọn trong 1 dịch vụ trên Railway Free Tier.

---

## 2. Kết quả kiểm thử đã chạy gần nhất trên nhánh này

### 2.1. Kiểm thử cục bộ (Local QA Gates)
- `.venv\Scripts\python.exe -m pytest -v tests/`: **45 passed, 0 failed, 1 skipped** (`test_vector_store.py` skip khi chưa đặt `TEST_VECTOR_URL`; gồm 7 test mới trong `tests/test_google_oauth.py` và 6 test mới trong `tests/test_new_features.py`).
- `.venv\Scripts\python.exe -m pytest -v tests/test_architecture_layers.py`: **6 passed, 0 failed** (kiểm tra ranh giới AST domain/application & cô lập C18).
- `.venv\Scripts\python.exe scripts/check_drift.py`: **PASS** (0 drift giữa `ai_manifest.json`, mã nguồn và `.env.example`; 0 secret bị lộ).
- `node frontend/node_modules/vite/bin/vite.js build frontend`: **PASS** (exit 0, 25 modules, 0 lỗi).
- `docker compose --env-file .env.example config --quiet`: **PASS** (exit 0).

### 2.2. Triển khai & Kiểm thử E2E trực tiếp trên Railway (`content-adventure`, nhánh `develop`)
- **Kiến trúc 3 dịch vụ (Railway Free Tier):**
  1. `Postgres`: PostgreSQL 16 quản lý bởi Railway.
  2. `rag`: Dịch vụ AI/RAG cô lập + Async Worker + ChromaDB + InMemory cache (**ZERO `DATABASE_URL`**), kết nối nội bộ tại `redis.railway.internal:8000`, dùng xKiro `cohere/command-a` + `EMBED_PROVIDER=local` (`768-dim`), `ENABLE_OCR=false`.
  3. `api`: FastAPI REST API + React SPA (`Dockerfile.railway-app`, `STATIC_WEB_DIR=/app/static_web`, Volume `/data/files`), tự động chạy `create_admin.py` và `seed_demo.py` khi khởi động, kết nối `Postgres` và `RAG_URL=http://redis.railway.internal:8000`.
- **Public URL:** `https://api-production-2837c2c3.up.railway.app`
- **Tài khoản demo/admin đã seed (email không chứa mật khẩu/secret):**
  - Admin: `admin@demo.talentbridge.vn`
  - Recruiter (VietCloud): `hr.vietcloud@demo.talentbridge.vn`
  - Recruiter (NovaPay): `hr.novapay@demo.talentbridge.vn`
  - Candidate: `khoi.le@demo.talentbridge.vn`, `ha.pham@demo.talentbridge.vn`
- **Kết quả Live E2E Smoke Verification (`https://api-production-2837c2c3.up.railway.app`):**
  - `GET /`, `GET /login/callback`, `GET /api/health`: **200 OK** (trả HTML SPA `#root` và `{"status":"ok"}`).
  - `GET /api/auth/google/config` & `GET /api/auth/google/url?role=candidate`: **200 OK** (`enabled: true`, URL Google OAuth trỏ đúng về `https://api-production-2837c2c3.up.railway.app/login/callback`).
  - Admin `GET /api/admin/services`: **200 OK** (`rag.status == "available"`, `llm_model == "cohere/command-a"`, đủ 5 model, `vision_model == "cohere/command-a-vision"`, 1 worker `online`, `done: 8`).
  - Admin `PUT /api/admin/ai-model`: **200 / 422 / 200** (chuyển sang `cohere/command-a-plus`, từ chối model ngoài allowlist với `422`, khôi phục `cohere/command-a`).
  - Admin `POST /api/admin/organizations`: **200 OK** (tạo tổ chức mới thành công).
  - Recruiter `POST /api/applications/1/reports`: **200 OK** (`model_version: "openai:cohere/command-a"`, 5/5 tiêu chí có trích dẫn xác minh nguyên văn từ xKiro).
  - Candidate `POST /api/cvs/2/versions` & `GET /api/cvs/2/versions`: **202 / 200 OK** (tạo phiên bản `v2`, tổng 2 phiên bản, giữ nguyên `cv_version_id=1` đã chốt trên application #1).

> **Hành động bắt buộc trên Google Cloud Console (Authorized Redirect URI):**  
> Để nút đăng nhập Google hoạt động cho người dùng cuối trên bản deploy Railway, hãy thêm chính xác URI sau vào mục **Authorized redirect URIs** của OAuth 2.0 Client trong Google Cloud Console:  
> `https://api-production-2837c2c3.up.railway.app/login/callback`

---

## 3. Các việc cần người tiếp nhận làm tiếp

### Bước 1: Tạo Pull Request & Merge `develop` vào `main`
- Trên GitHub, mở PR từ nhánh `develop` vào `main`:  
  `https://github.com/HoTrongKim/CiteHire/pull/new/develop`

### Bước 2: Chạy nghiệm thu thực tế trên Docker Compose (`--mode live`)
Trong phiên bàn giao trước, **Docker Desktop daemon trên máy đang tắt** nên chưa chạy được live multi-container test. Người tiếp nhận cần thực hiện trên máy có Docker + API key thật (hoặc Ollama):

```powershell
# 1. Tạo .env từ .env.example và điền JWT_SECRET, INTERNAL_API_TOKEN, GEMINI_API_KEY (hoặc OPENAI_API_KEY / OLLAMA_URL)
Copy-Item .env.example .env

# 2. Dựng toàn bộ 11 container (PostgreSQL Primary + 2 Replicas, Qdrant, Redis, RabbitMQ, RAG, API, Outbox Relay, 2 Workers, Web)
docker compose up -d --build
docker compose ps

# 3. Tạo Admin & nạp dữ liệu demo tổng hợp
docker compose exec api python create_admin.py
docker compose exec api python seed_demo.py
```

Sau khi stack live khỏe (`http://localhost:5173` và `http://localhost:8000/docs`), chạy lại bộ kiểm thử live để lấy số liệu đo thật đưa vào báo cáo đồ án:

```powershell
# Test tích hợp Qdrant thật (bật port 6333 tạm hoặc chạy trong network docker)
$env:TEST_VECTOR_URL="http://localhost:6333"; .\.venv\Scripts\python.exe -m pytest -v tests/test_vector_store.py

# Đo hiệu năng & chất lượng AI thực tế (--mode live)
.\.venv\Scripts\python.exe scripts\generate_synthetic_dataset.py --output-dir tests/fixtures/synthetic_dataset
.\.venv\Scripts\python.exe scripts\eval_ai_quality.py --mode live --api-url http://localhost:8000
.\.venv\Scripts\python.exe scripts\bench_p01_matching.py --mode live --api-url http://localhost:8000
.\.venv\Scripts\python.exe scripts\bench_p02_ingestion.py --mode live --api-url http://localhost:8000
.\.venv\Scripts\python.exe scripts\bench_p03_cache.py --mode live --api-url http://localhost:8000
```

> **Lưu ý báo cáo đồ án (`G3 §10.3`):** Kết quả `--mode local` chỉ dùng để xác minh logic/kiến trúc trong CI. Số liệu P50/P95 và tỷ lệ đánh giá của reviewer trên báo cáo phải ghi từ lần chạy `--mode live` kèm thông số máy, phiên bản LLM/Embedding thực tế.

### Bước 3: (Tùy chọn Production) Áp dụng DDL chuẩn `infra/g3_schema.sql` & RLS
- Hiện `backend/database.py` dùng `Base.metadata.create_all(engine)` + `migrate_legacy_data()` để giữ tương thích mượt giữa SQLite test và PostgreSQL demo.
- Nếu triển khai môi trường production nghiêm ngặt hơn: tạo database mới từ `infra/g3_schema.sql`, cấu hình role `citehire_app` (`NOBYPASSRLS`), và truyền `SET LOCAL app.current_tenant_id` qua middleware/session để kích hoạt lớp bảo vệ RLS thứ hai trong PostgreSQL.

### Bước 4: (Nếu cần deploy online để bảo vệ đồ án)
- **Không dùng Render Free Tier** cho toàn cụm `compose.yaml` vì gói Free không có Background Worker, không có Persistent Disk (mất CV & dữ liệu Qdrant khi sleep), PostgreSQL Free hết hạn sau 30 ngày, và không hỗ trợ RabbitMQ/Qdrant nội bộ.
- **Lựa chọn khuyến nghị**:
  1. **Demo nhanh tại buổi bảo vệ (0đ)**: Chạy `docker compose up -d --build` trên máy cá nhân + mở HTTPS tunnel bằng `cloudflared tunnel --url http://localhost:5173`.
  2. **VPS miễn phí (Oracle Cloud Always Free / AWS / GCP)**: Chạy nguyên bản `docker compose up -d --build`.
  3. **Railway (Paid / Trial credit)**: Dự án đã được chỉnh sẵn để tương thích Railway (`backend/database.py` tự chuẩn hóa `postgres://` → `postgresql+psycopg://`, `backend/Dockerfile` có stage `runtime`, `frontend/nginx.conf` dùng `NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1` và `${PORT}`). Nếu deploy lại lên Railway cần chú ý bind `--host 0.0.0.0` cho `api`/`rag`, gắn Volume cho `api` (`/data/files`), `qdrant` (`/qdrant/storage`), `rabbitmq` (`/var/lib/rabbitmq`), và thêm `GEMINI_API_KEY` (hoặc `OPENAI_API_KEY`).

---

## 4. Bất biến kiến trúc CẤM PHÁ VỠ khi phát triển tiếp

1. **`backend/domain/`** chỉ được dùng Python stdlib — **không** import `sqlalchemy`, `fastapi`, `httpx`, `redis`, `pika`, `qdrant`, `chromadb`, `openai`, `pypdf`, `docx`. (`tests/test_architecture_layers.py` sẽ fail ngay nếu vi phạm).
2. **`backend/application/`** chỉ import `domain.*` và Python stdlib.
3. **`rag` (`backend/rag.py`)** không được có `DATABASE_URL`, không gắn `db_net`, không import `database.py` hay `sqlalchemy`.
4. **`worker` (`backend/worker.py`) & `outbox-relay` (`backend/outbox_relay.py`)** không truy cập DB trực tiếp — mọi cập nhật job/chunk/purge đều đi qua Internal API `C18` (`/internal/*`) kèm `X-Internal-Token`.
5. **Mỗi khi sửa `PROMPT_VERSION`, `EMBED_DIMENSION`, `VECTOR_COLLECTION`, hoặc `.env.example`**, phải cập nhật đồng bộ `ai_manifest.json` và chạy `scripts/check_drift.py` trước khi push (GitHub Actions `.github/workflows/ci.yml` sẽ kiểm tra bước này).

---

## 5. Tham chiếu nhanh các file quan trọng

- Kiến trúc & Triển khai tổng thể: `README.md`, `compose.yaml`, `ai_manifest.json`, `.github/workflows/ci.yml`
- DDL & Database: `infra/g3_schema.sql`, `backend/database.py`, `backend/processing.py`, `backend/domain/repositories.py`, `backend/infrastructure/repositories.py`
- Security & Ports: `backend/domain/policies.py`, `backend/domain/scope_token.py`, `backend/domain/ports.py`
- API & Services: `backend/main.py`, `backend/presentation/schemas.py`, `backend/application/*.py`
- AI/RAG & Resilience: `backend/rag.py`, `backend/application/rag_orchestrator.py`, `backend/application/ingestion_pipeline.py`, `backend/infrastructure/{llm_adapters,embedding_adapters,vector_adapters,cache_adapter,resilience}.py`
- Async Queue & Worker: `backend/worker.py`, `backend/outbox_relay.py`, `backend/infrastructure/{queue_adapter,ocr_extractor}.py`
- Frontend: `frontend/{src.jsx,Review.jsx,icons.jsx,style.css,Dockerfile,nginx.conf}`
- Kiểm thử & Đánh giá: `tests/test_architecture_layers.py`, `tests/test_workflow.py`, `tests/qa/*.py`, `scripts/*.py`
