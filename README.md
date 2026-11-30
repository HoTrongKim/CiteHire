# TalentBridge — AI Recruitment & CV–JD Matching System (Group G3)

Hệ thống tuyển dụng thông minh tích hợp phân tích CV–JD dựa trên **RAG có trích dẫn (Evidence-based RAG)**, thiết kế theo **Kiến trúc Phân tầng (Layered Architecture) + Ports & Adapters** từ tài liệu **ADD (Attribute-Driven Design)** của nhóm G3.

## Kiến trúc tĩnh (Static Structure cho ADD)

Áp dụng **Module Structures (Table 1.1)** theo **Layered Architecture + Ports & Adapters (Dependency Inversion)**:

- `frontend/` (**Presentation Layer**): React 19 SPA (Candidate / HR / Admin Portal) phục vụ qua Nginx non-root với security headers.
- `backend/domain/` (**Domain & Ports Layer — không phụ thuộc SDK hạ tầng**):
  - `entities.py`: Các thực thể miền và hợp đồng dữ liệu (`ActorContext`, `AccessScope`, `EvidenceChunk`, `CriterionSpec`, `AnalysisRequest`, `AnalysisResult`).
  - `policies.py`: `AccessPolicy` (RBAC + multi-tenant + epoch), `PIIRedactor` (ẩn email, SĐT, CCCD, secret), `PromptInjectionGuard`.
  - `ports.py`: Giao diện `ILLMProvider` (M-01), `IEmbeddingProvider`, `IVectorStore` (M-02), `IDocumentExtractor` (M-03), `ICacheStore` (P-03), `IFileStorage`.
- `backend/application/` (**Application Layer**):
  - `criteria_service.py`: Chuẩn hóa tiêu chí JD (FR-06) & chặn tiêu chí phân biệt đối xử.
  - `ingestion_pipeline.py`: Pipeline trích xuất -> ẩn PII -> chunking có overlap -> embedding -> upsert xác định (idempotent).
  - `rag_orchestrator.py`: Luồng AI phòng thủ (**Input Gate → Scoped Cache → Execution Governor → Scoped Retrieval → Quarantined Reader → No-Tool LLM → Output Guard / Citation Validator**).
- `backend/infrastructure/` (**Infrastructure Adapters Layer**):
  - `llm_adapters.py`: `GeminiLLMAdapter`, `OpenAILLMAdapter`, `OllamaLLMAdapter` (đổi provider qua biến môi trường `LLM_PROVIDER`).
  - `vector_adapters.py`: `QdrantVectorStoreAdapter`, `InMemoryVectorStoreAdapter`.
  - `extractors.py`: `PDFDocumentExtractor`, `DocxDocumentExtractor`, `DocumentExtractorRegistry` (hỗ trợ gắn plugin OCR).
  - `cache_adapter.py`: `RedisCacheAdapter` (cache theo tenant/application/epoch/version/model/prompt, tự bypass khi Redis lỗi).
  - `resilience.py`: `CircuitBreaker` (Closed → Open → Half-Open) và giới hạn timeout.
  - `file_storage.py`: Lưu trữ CV riêng tư (SHA-256, kiểm tra magic-bytes PDF & chống ZIP bomb DOCX).
- `backend/presentation/` + `main.py` / `rag.py` / `worker.py`: Entrypoint API, dịch vụ AI cô lập (không có quyền SQL), và worker xử lý bất đồng bộ.

## Khởi chạy bằng Docker (1 lệnh duy nhất)

Cài **Docker Desktop** trên Windows, mở PowerShell tại thư mục dự án:

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

Mở `.env` và điền:
- `JWT_SECRET` (chuỗi bí mật ngẫu nhiên dài ≥ 32 ký tự)
- `INTERNAL_API_TOKEN` (token nội bộ giữa Backend/Worker và dịch vụ RAG)
- `GEMINI_API_KEY` (hoặc chọn `LLM_PROVIDER=openai` / `LLM_PROVIDER=ollama`)

Chạy toàn bộ hệ thống (PostgreSQL Primary + 2 Hot Standby Replicas, Qdrant, Redis, RAG Service, FastAPI Backend, 2 Workers, React/Nginx Web):

```powershell
docker compose up -d --build
docker compose ps
```

Tạo tài khoản quản trị viên (Admin):

```powershell
docker compose exec api python create_admin.py
```

Truy cập:
- Giao diện người dùng: http://localhost:5173
- Tài liệu OpenAPI (Swagger): http://localhost:8000/docs

Dừng hệ thống (giữ nguyên dữ liệu):

```powershell
docker compose down
```

## Kiểm thử tự động

```powershell
python -m unittest discover -s tests -v
npm --prefix frontend run build
```
