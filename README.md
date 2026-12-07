# CiteHire / TalentBridge — AI Recruitment & CV–JD Matching System (Group G3)

Hệ thống tuyển dụng thông minh tích hợp phân tích CV–JD dựa trên **Evidence-based RAG có trích dẫn xác minh (Verified Citations)**, được thiết kế và hiện thực hóa đầy đủ theo tài liệu **G3 Architectural Drivers**, **G3 Software Architecture (ADD 3.0, Module Views, C&C Views, RT-01..RT-11)** và **G3 Database Design v2.1 (17 bảng, 4 schema)**.

> **Nguyên tắc đạo đức & phạm vi (BG-02, C-06, C-08):** Hệ thống hỗ trợ HR đối chiếu tiêu chí có trích dẫn nguyên văn và gắn cờ thông tin thiếu bằng chứng; **không tự động tuyển dụng hoặc từ chối ứng viên** (quyết định cuối thuộc về con người). Mọi bộ dữ liệu kiểm thử đều là dữ liệu tổng hợp (synthetic), không chứa dữ liệu cá nhân thật.

---

## 1. Kiến trúc tĩnh & phân tầng (Layered Architecture + Ports & Adapters — C-02)

Các ranh giới phụ thuộc được kiểm soát tự động bằng kiểm thử tĩnh AST tại [tests/test_architecture_layers.py](tests/test_architecture_layers.py):

- **`frontend/` (Presentation Layer — R01)**: React 19 + Vite SPA (Candidate / Recruiter / Admin Portal) chạy qua Nginx non-root (Docker Compose) hoặc trực tiếp qua `STATIC_WEB_DIR` trên `api` (`Dockerfile.railway-app`), hỗ trợ:
  - Đăng nhập & đăng ký bằng **Google OAuth 2.0** (`/login/callback`, HMAC-signed `state`, liên kết tài khoản theo email đã xác minh, hiển thị `avatar_url`).
  - Phân quyền tổ chức đa nhà tuyển dụng (multi-recruiter org scope), trạng thái JD (`draft` / `open` / `closed`), trình soạn thảo & chuẩn hóa tiêu chí JD (FR-02, FR-06).
  - Tải lên nhiều CV PDF/DOCX đồng thời, **cập nhật nhiều phiên bản CV** (`POST /api/cvs/{id}/versions`, `GET /api/cvs/{id}/versions`, xem lịch sử `v1`, `v2`, ... — FR-03, FR-10, P-02) mà vẫn giữ nguyên `cv_version_id` đã chốt trên các hồ sơ đã nộp.
  - Hiển thị nguồn trích dẫn minh bạch (`chunk_id`, vị trí trang/đoạn, `JD v...`, `CV v...`, `Epoch #...`, `model_version`, `prompt_version`, `embedding_version` — FR-08, FR-09).
  - Cảnh báo chế độ suy giảm (Degraded-Mode Banner) khi AI/Vector DB gián đoạn trong khi các nghiệp vụ tuyển dụng cốt lõi vẫn hoạt động bình thường (A-01, A-03).
  - Bảng điều khiển quản trị hiển thị trạng thái dịch vụ, **Circuit Breakers** (`llm`, `vector`, `embed`), **Durable Queue / Outbox**, **chuyển đổi LLM model trực tiếp** (`PUT /api/admin/ai-model`), và **tạo tổ chức mới** (`POST /api/admin/organizations`) (FR-14, RT-11).
- **`backend/domain/` (Domain & Ports Layer — thuần Python stdlib, 0 phụ thuộc SDK hạ tầng)**:
  - `entities.py`: `ActorContext`, `AccessScope`, `ExtractedPart`, `EvidenceChunk`, `CriterionSpec`, `Finding`, `AnalysisRequest`, `AnalysisResult`.
  - `policies.py`: `AccessPolicy` (deny-by-default RBAC/tenant/application/epoch + post-retrieval verification), `PIIRedactor` (ẩn email, SĐT, CCCD 12 số, secret/API key), `PromptInjectionGuard` (40+ mẫu phòng thủ EN+VI).
  - `scope_token.py`: **C12 Signed Scope Token** (HMAC-SHA256 ký phạm vi `tenant_id`, `application_id`, `cv_id`, `cv_version_id`, `jd_revision_id`, `access_epoch`, `exp`).
  - `ports.py` & `repositories.py`: Các cổng giao diện `ILLMProvider` (M-01), `IEmbeddingProvider`, `IVectorStore` (M-02), `IDocumentExtractor` (M-03), `ICacheStore` (P-03), `IFileStorage`, `IRepositoryUnitOfWork`.
- **`backend/application/` (Application Layer — chỉ phụ thuộc `domain.*` & stdlib)**:
  - `auth_service.py`, `job_service.py`, `cv_service.py`, `review_service.py`, `matching_service.py`, `criteria_service.py`: Xử lý nghiệp vụ tuyển dụng, chốt phiên bản JD/CV bất biến (`pinned revision`), máy trạng thái xét duyệt thủ công (`FR-11`), thu hồi quyền truy cập & tăng `access_epoch` (`S-03`), kiểm tra lại phạm vi trước khi lưu báo cáo (`RT-05`).
  - `ingestion_pipeline.py`: Ẩn PII → chunking overlap → batch embedding → bulk upsert xác định bằng `uuid5` (idempotent — A-02).
  - `rag_orchestrator.py`: **Defensive AI Request Path (Figure 3)**: Input Gate → Scoped Cache → Execution Governor → Scoped Retrieval → Quarantined Reader → No-Tool LLM Adapter → Output Guard / Citation Validator.
- **`backend/infrastructure/` (Infrastructure Adapters Layer)**:
  - `repositories.py`: `SQLAlchemyRepositoryAdapter` tương thích PostgreSQL 16 & SQLite.
  - `llm_adapters.py`: `GeminiLLMAdapter`, `OpenAILLMAdapter` (hỗ trợ xKiro gateway `cohere/command-a`, allowlist `LLM_AVAILABLE_MODELS` & runtime `set_model()`), `OllamaLLMAdapter` (chuyển đổi qua `LLM_PROVIDER` — M-01).
  - `google_oauth.py`: `GoogleOAuthAdapter` + HMAC-SHA256 `create_oauth_state`/`verify_oauth_state` cho Google OAuth 2.0.
  - `embedding_adapters.py`: `LocalEmbeddingAdapter` (768-dim đa ngôn ngữ offline), `GeminiEmbeddingAdapter`, `OpenAIEmbeddingAdapter`, `OllamaEmbeddingAdapter` với `embed_batch()`.
  - `vector_adapters.py`: `QdrantVectorStoreAdapter` (kèm payload indexes `tenant_id`/`application_id`/`cv`/`access_epoch`), `ChromaVectorStoreAdapter` (`VECTOR_STORE_PROVIDER=chroma` — M-02), `InMemoryVectorStoreAdapter`.
  - `extractors.py` & `ocr_extractor.py`: `PDFDocumentExtractor`, `DocxDocumentExtractor`, `DocumentExtractorRegistry` và plugin mở rộng `OCRDocumentExtractor` (tắt mặc định trong MVP theo C-05; khi bật `ENABLE_OCR=true` và thiếu Tesseract hỗ trợ fallback sang `VISION_LLM_MODEL` — M-03).
  - `queue_adapter.py`: `RabbitMQQueueAdapter` (`cv.jobs` durable queue, DLX/DLQ `cv.jobs.dlq`, publisher confirms, `prefetch_count=1`, manual ACK sau khi hoàn tất bền vững — C07/C08) và `inspect_rabbitmq_status()` cho Admin Dashboard.
  - `cache_adapter.py`: `RedisCacheAdapter` (cache theo tenant/application/epoch/version/model/prompt, tự bypass khi Redis lỗi — P-03) & `InMemoryCacheAdapter`.
  - `resilience.py`: 3 Circuit Breaker độc lập (`llm_breaker`, `vector_breaker`, `embed_breaker`) với bảo vệ single-probe ở trạng thái Half-Open và ngân sách timeout <= 5 giây khi sự cố (A-01, A-03, RT-09).
  - `file_storage.py`: Lưu trữ CV riêng tư (SHA-256, kiểm tra magic-bytes PDF, giới hạn 2 MB, chống ZIP bomb DOCX).

---

## 2. Kiến trúc Runtime & Cô lập Đặc quyền (C&C View — C01..C18)

| Thành phần | Dịch vụ Compose | Quyền truy cập DB / Mạng | Vai trò chính |
| --- | --- | --- | --- |
| **R01 Web UI** | `web` | `web_net` (không thấy DB/AI) | React SPA qua Nginx |
| **R02–R04 Backend API** | `api` | `web_net`, `db_net`, `ai_net` | Auth/RBAC, Rate Limit (`429`), RAG Bulkhead (`503`), DAL, 13 endpoint nội bộ **C18** (`/internal/*`) |
| **R05 Business DB** | `db`, `replica1`, `replica2` | `db_net` (`internal: true`) | PostgreSQL 16 Primary + 2 Streaming Replicas; DDL chuẩn 17 bảng / 4 schema + RLS tại [infra/g3_schema.sql](infra/g3_schema.sql) |
| **R07 Queue + Relay** | `rabbitmq`, `outbox-relay` | `ai_net` (**0 `DATABASE_URL`**, **0 `db_net`**) | Transactional Outbox Relay (C18) đẩy message chỉ chứa ID lên RabbitMQ bền vững |
| **R08 Async Worker** | `worker` (`replicas: 2`) | `ai_net` (**0 `DATABASE_URL`**, **0 `db_net`**) | Xử lý `extract`, `index`, `purge_scope`, `purge_file` qua API nội bộ **C18** + lease fencing + healthcheck |
| **R10 Vector DB** | `qdrant` (hoặc ChromaDB) | `ai_net` | Lưu trữ & truy vấn vector có lọc phạm vi bắt buộc (`C13`) |
| **R11 Isolated AI/RAG** | `rag` | `ai_net` (**0 `DATABASE_URL`**, **0 `db_net`**) | Xác thực `X-Internal-Token` + `X-Scope-Token` (C12), RAG phòng thủ, không có kết nối SQL |
| **R13 Scoped Cache** | `redis` | `ai_net` | Cache kết quả Q&A hợp lệ theo phạm vi & epoch (phi nguồn chân lý) |

### Thiết kế Cơ sở Dữ liệu G3 v2.1 (`infra/g3_schema.sql`)
- **4 schema, 17 bảng**:
  - `identity`: `users`, `organizations`, `memberships` (PK kép `(org_id, user_id)`).
  - `recruitment`: `jobs`, `jd_versions`, `jd_criteria`, `cvs`, `cv_versions`, `applications` (có `access_epoch`, `revoked_at`), `application_history`.
  - `rag`: `evidence_chunks`, `analysis_reports`, `criterion_results`, `citations`.
  - `ops`: `processing_jobs` (lease token/fencing), `outbox_events` (partial index `WHERE published_at IS NULL`), `audit_events` (append-only, không PII).
- Bao gồm mẫu vai trò không phải chủ sở hữu (`citehire_app` `NOBYPASSRLS`) và các chính sách **Row-Level Security (RLS)** cách ly đa doanh nghiệp.

---

## 3. Khởi chạy hệ thống bằng Docker Compose (C-07)

Yêu cầu: **Docker Desktop** (Windows/Linux/macOS).

```powershell
# 1. Tạo tệp cấu hình môi trường từ mẫu (KHÔNG commit .env lên Git)
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

Mở `.env` và thiết lập:
- `JWT_SECRET` (chuỗi bí mật ngẫu nhiên >= 32 ký tự)
- `INTERNAL_API_TOKEN` (token chia sẻ nội bộ giữa `api`, `worker`, `outbox-relay` và `rag`)
- `GEMINI_API_KEY` (hoặc đặt `LLM_PROVIDER=openai` / `LLM_PROVIDER=ollama`, `VECTOR_STORE_PROVIDER=qdrant` / `chroma`)

```powershell
# 2. Khởi chạy toàn bộ ngăn xếp dịch vụ
docker compose up -d --build
docker compose ps

# 3. Tạo tài khoản Quản trị viên (Admin)
docker compose exec api python create_admin.py

# 4. (Tùy chọn) Nạp dữ liệu demo tổng hợp
docker compose exec api python seed_demo.py
```

Cổng truy cập cục bộ (`127.0.0.1`):
- Giao diện web: `http://localhost:5173`
- API & OpenAPI Docs: `http://localhost:8000/docs`

Dừng hệ thống (giữ nguyên dữ liệu volume):
```powershell
docker compose down
```

---

## 4. CI/CD, Kiểm soát AI Drift & Kiểm thử 12 Kịch bản QA (G3 §10 & Appendix 7 Fig. 10)

### Thiết lập môi trường Python cục bộ
```powershell
# Tạo .venv (Python 3.12) và cài thư viện backend + pytest
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -r backend\requirements.txt pytest httpx
```

### 4.1. AI Drift Control & Quét rò rỉ bí mật (`ai_manifest.json` + `.github/workflows/ci.yml`)
Kiểm tra nhất quán giữa `ai_manifest.json`, các hằng số trong mã nguồn (`PROMPT_VERSION`, `EMBED_DIMENSION`, `VECTOR_COLLECTION`, `ALLOWED_MIMES`, `MAX_FILE_BYTES`), `.env.example`, đồng thời quét secret/API key trên toàn kho mã:
```powershell
.\.venv\Scripts\python.exe scripts\check_drift.py
```

### 4.2. Kiểm thử tĩnh kiến trúc & toàn bộ bộ kiểm thử QA (M-01..03, P-03, S-01..03, A-01..03)
```powershell
# Chạy kiểm thử tĩnh phân tầng & cô lập C18 (6/6 kiểm tra AST + compose.yaml)
.\.venv\Scripts\python.exe -m pytest -v tests/test_architecture_layers.py

# Chạy toàn bộ bộ kiểm thử (workflow + kiến trúc + 12 kịch bản QA)
.\.venv\Scripts\python.exe -m pytest -v tests/
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# Kiểm thử build Frontend React
npm --prefix frontend run build
```

### 4.3. Sinh bộ dữ liệu tổng hợp (50 CV PDF/DOCX, 5 JD, 30 CV Prompt Injection, 50 cặp gán nhãn — C-06)
```powershell
.\.venv\Scripts\python.exe scripts\generate_synthetic_dataset.py --output-dir tests/fixtures/synthetic_dataset
```

### 4.4. Đánh giá Chất lượng Bằng chứng AI (G3 §10.3) & Bộ đo Hiệu năng (P-01, P-02, P-03) & M-02 Reindex
Tất cả script đo đạc đều tách bạch rõ **Design Targets** (mục tiêu thiết kế G3) và **Measured Results** (kết quả đo thực tế kèm thông số phần cứng/phần mềm), hỗ trợ chế độ `--mode local` (CI/smoke in-process) và `--mode live --api-url http://localhost:8000` (trên Docker Compose):

```powershell
# Đánh giá chất lượng AI trên 50 cặp CV-JD gán nhãn (mục tiêu: >=90% hỗ trợ bằng chứng, 100% trích dẫn hợp lệ)
.\.venv\Scripts\python.exe scripts\eval_ai_quality.py --mode local

# P-01: Đối chiếu CV-JD đồng thời (5 concurrent, 100 trials; mục tiêu P95 <= 15s, lỗi <= 1%)
.\.venv\Scripts\python.exe scripts\bench_p01_matching.py --mode local

# P-02: Nạp & lập chỉ mục 50 CV PDF/DOCX đồng thời (2 workers; mục tiêu ack P95 <= 3s, >=95% <= 10 phút)
.\.venv\Scripts\python.exe scripts\bench_p02_ingestion.py --mode local

# P-03: Cache Q&A ấm đồng thời (10 concurrent, 100 hits; mục tiêu P95 <= 3s, 0/100 rò rỉ chéo doanh nghiệp)
.\.venv\Scripts\python.exe scripts\bench_p03_cache.py --mode local

# M-02: Tái lập chỉ mục & đối chiếu 100% phạm vi giữa ChromaDB <-> Qdrant / InMemory
.\.venv\Scripts\python.exe scripts\reindex_vectors.py --source chroma --target memory
```

> **Lưu ý kiểm chứng Live:** Kết quả `--mode local` xác nhận tính đúng đắn của kiến trúc, bộ lọc phạm vi, kiểm chứng trích dẫn và kiểm soát đồng thời trong CI; để thu thập số liệu nghiệm thu thực tế trên môi trường triển khai mục tiêu (Docker Compose + LLM thật/Ollama + Qdrant/PostgreSQL/RabbitMQ/Redis), chạy lại các script trên với `--mode live --api-url http://localhost:8000`.

---

## 5. Triển khai trực tuyến trên Railway (`content-adventure`, nhánh `develop`)

- **Public URL:** `https://api-production-2837c2c3.up.railway.app`
- **Kiến trúc 3 dịch vụ (Railway Free Tier):**
  1. `Postgres`: Railway PostgreSQL 16.
  2. `rag`: Dịch vụ AI/RAG cô lập + Async Worker + ChromaDB + InMemory cache (**ZERO `DATABASE_URL`**), dùng xKiro (`cohere/command-a`, `cohere/command-a-vision`) và `EMBED_PROVIDER=local` (`768-dim`).
  3. `api`: Backend FastAPI + Web SPA (`Dockerfile.railway-app`, `STATIC_WEB_DIR=/app/static_web`, Volume `/data/files`), tự động seed dữ liệu demo (`admin@demo.talentbridge.vn`, `hr.vietcloud@demo.talentbridge.vn`, `hr.novapay@demo.talentbridge.vn`, `khoi.le@demo.talentbridge.vn`, `ha.pham@demo.talentbridge.vn`).
- **Google OAuth 2.0 Authorized Redirect URI (Google Cloud Console):**  
  `https://api-production-2837c2c3.up.railway.app/login/callback`
- **Kiểm thử QA & Live E2E:**
  - Bộ test cục bộ: **45 passed, 0 failed, 1 skipped** (`test_vector_store.py`), **6/6** `test_architecture_layers.py`, `check_drift.py` **PASS**, Vite build **PASS**.
  - Live E2E trên Railway: `/`, `/login/callback`, `/api/health`, `/api/auth/google/config`, `/api/auth/google/url`, `/api/admin/services`, `PUT /api/admin/ai-model`, `POST /api/admin/organizations`, `POST /api/applications/1/reports` (xKiro `cohere/command-a` với 5/5 trích dẫn xác minh), `POST/GET /api/cvs/2/versions` (giữ nguyên `cv_version_id` đã chốt) đều **PASS**.
