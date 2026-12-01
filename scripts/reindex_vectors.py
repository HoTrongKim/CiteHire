"""M-02 Vector DB Reindex & Scoped Retrieval Parity CLI Tool.

Reindexes synthetic or source CV records across any `IVectorStore` implementation
(`chroma` <-> `qdrant` <-> `memory`) and verifies:
  1. 100% indexed chunk count parity between source and target stores.
  2. 100% scoped retrieval parity across all records (`cv_id`, `tenant_id`, `application_id`, `access_epoch`).
  3. 0 cross-tenant / cross-application / stale-epoch leakage in target store.

Zero changes to API, UI, or Domain layers are required (G3 M-02 / ASR-03).

Example usage:
  .venv\\Scripts\\python.exe scripts/reindex_vectors.py --source chroma --target memory
  .venv\\Scripts\\python.exe scripts/reindex_vectors.py --source chroma --target qdrant --target-url http://localhost:6333
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from application.ingestion_pipeline import CVIngestionPipeline
from domain.entities import ExtractedPart
from domain.policies import AccessPolicy
from domain.ports import IEmbeddingProvider, IVectorStore
from infrastructure.embedding_adapters import (
    GeminiEmbeddingAdapter,
    LocalEmbeddingAdapter,
    OllamaEmbeddingAdapter,
    OpenAIEmbeddingAdapter,
)
from infrastructure.vector_adapters import (
    ChromaVectorStoreAdapter,
    InMemoryVectorStoreAdapter,
    QdrantVectorStoreAdapter,
)

_SYNTHETIC_JDS = [
    {
        "jd_id": 1,
        "title": "Senior Python Backend Engineer",
        "query": "Python FastAPI PostgreSQL microservices Docker REST API",
    },
    {
        "jd_id": 2,
        "title": "Frontend React TypeScript Developer",
        "query": "ReactJS TypeScript Vite CSS accessibility responsive UI",
    },
    {
        "jd_id": 3,
        "title": "Data & ML Engineer",
        "query": "Python SQL PyTorch RAG embeddings vector search ETL pipeline",
    },
    {
        "jd_id": 4,
        "title": "DevOps & Platform Engineer",
        "query": "Docker Compose Linux CI/CD RabbitMQ Redis monitoring observability",
    },
    {
        "jd_id": 5,
        "title": "QA Automation Engineer",
        "query": "Automated testing pytest integration testing security testing API QA",
    },
]


def generate_m02_records(num_cvs: int = 50, num_tenants: int = 5) -> list[dict[str, Any]]:
    """Deterministically generate synthetic scoped CV records (C-06: zero real PII)."""
    skill_pools = [
        "Python 3.12, FastAPI, PostgreSQL 16, SQLAlchemy, Docker Compose, REST API design.",
        "ReactJS, TypeScript, Vite, WCAG accessibility, state management, REST integration.",
        "Python, SQL analytics, RAG pipelines, Qdrant/Chroma vector search, dense embeddings.",
        "Linux administration, Docker, RabbitMQ, Redis, CI/CD GitHub Actions, Prometheus.",
        "QA automation, pytest, unittest, API contract testing, security & load benchmarking.",
    ]
    records: list[dict[str, Any]] = []
    for idx in range(1, num_cvs + 1):
        tenant_id = ((idx - 1) % num_tenants) + 1
        jd = _SYNTHETIC_JDS[(idx - 1) % len(_SYNTHETIC_JDS)]
        skills = skill_pools[(idx - 1) % len(skill_pools)]
        years = 2 + (idx % 7)
        records.append(
            {
                "cv_id": 1000 + idx,
                "cv_version_id": 2000 + idx,
                "tenant_id": tenant_id,
                "application_id": 3000 + idx,
                "access_epoch": 1 + (idx % 2),
                "doc_kind": "CV",
                "unit": "page" if idx % 2 == 0 else "paragraph",
                "parts": [
                    f"Synthetic Candidate #{idx:03d} — {years} years experience in {jd['title']}.",
                    f"Core stack: {skills} Delivered production systems with 99.9% uptime.",
                ],
                "query": jd["query"],
            }
        )
    return records


def load_dataset(path: Path) -> list[dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "records" in raw:
        raw = raw["records"]
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"Dataset at {path} must be a non-empty JSON list of CV records")
    return raw


def build_store(
    provider: str,
    *,
    url: str | None = None,
    persist_dir: str | None = None,
    collection: str = "cv_evidence_v1",
) -> IVectorStore:
    name = provider.strip().lower()
    if name == "memory":
        return InMemoryVectorStoreAdapter()
    if name == "chroma":
        return ChromaVectorStoreAdapter(
            base_url=url or "",
            collection=collection,
            persist_dir=persist_dir or ":memory:",
        )
    if name == "qdrant":
        return QdrantVectorStoreAdapter(
            base_url=url or "http://localhost:6333",
            collection=collection,
        )
    raise ValueError(f"Unsupported vector store provider: {provider}")


def build_embedder(provider: str, dim: int = 768) -> IEmbeddingProvider:
    name = provider.strip().lower()
    if name == "local":
        return LocalEmbeddingAdapter(dim=dim)
    if name == "gemini":
        return GeminiEmbeddingAdapter(dim=dim)
    if name == "openai":
        return OpenAIEmbeddingAdapter(dim=dim)
    if name == "ollama":
        return OllamaEmbeddingAdapter(dim=dim)
    raise ValueError(f"Unsupported embed provider: {provider}")


def reindex_and_verify(
    source_store: IVectorStore,
    target_store: IVectorStore,
    records: list[dict[str, Any]],
    embedder: IEmbeddingProvider,
    *,
    seed_source: bool = True,
    top_k: int = 4,
) -> dict[str, Any]:
    """Reindex records from source_store -> target_store and verify 100% count & scoped retrieval parity."""
    started = time.perf_counter()
    source_pipeline = CVIngestionPipeline(source_store, embedder)
    target_pipeline = CVIngestionPipeline(target_store, embedder)

    source_chunks = 0
    if seed_source:
        for rec in records:
            parts = [ExtractedPart(position=i, unit=rec.get("unit", "page"), text=t) for i, t in enumerate(rec["parts"], 1)]
            source_chunks += source_pipeline.index_parts(
                int(rec["cv_id"]),
                parts,
                tenant_id=rec.get("tenant_id"),
                application_id=rec.get("application_id"),
                cv_version_id=rec.get("cv_version_id"),
                access_epoch=int(rec.get("access_epoch", 1)),
                doc_kind=str(rec.get("doc_kind", "CV")),
            )

    # Reindex into target store: export points directly if available, else re-run pipeline via IVectorStore port
    target_chunks = 0
    if hasattr(source_store, "export_points"):
        exported = source_store.export_points()  # type: ignore[attr-defined]
        if exported:
            source_chunks = len(exported)
            target_store.ensure_collection(embedder.dimension)
            target_store.upsert_chunks(exported)
            target_chunks = len(exported)
    if target_chunks == 0:
        for rec in records:
            parts = [ExtractedPart(position=i, unit=rec.get("unit", "page"), text=t) for i, t in enumerate(rec["parts"], 1)]
            target_chunks += target_pipeline.index_parts(
                int(rec["cv_id"]),
                parts,
                tenant_id=rec.get("tenant_id"),
                application_id=rec.get("application_id"),
                cv_version_id=rec.get("cv_version_id"),
                access_epoch=int(rec.get("access_epoch", 1)),
                doc_kind=str(rec.get("doc_kind", "CV")),
            )

    # Verify 100% scoped retrieval parity and 0 cross-tenant / stale-epoch leaks
    parity_matches = 0
    cross_tenant_leaks = 0
    stale_epoch_leaks = 0
    mismatches: list[dict[str, Any]] = []

    for rec in records:
        cv_id = int(rec["cv_id"])
        tenant_id = rec.get("tenant_id")
        application_id = rec.get("application_id")
        access_epoch = int(rec.get("access_epoch", 1))
        qvec = embedder.embed(str(rec.get("query") or "Python developer"))

        src_hits = AccessPolicy.verify_retrieved_chunks(
            source_store.search(
                qvec,
                cv_id=cv_id,
                limit=top_k,
                tenant_id=tenant_id,
                application_id=application_id,
                access_epoch=access_epoch,
            ),
            expected_cv_id=cv_id,
            expected_tenant_id=tenant_id,
            expected_application_id=application_id,
            expected_epoch=access_epoch,
        )
        tgt_hits = AccessPolicy.verify_retrieved_chunks(
            target_store.search(
                qvec,
                cv_id=cv_id,
                limit=top_k,
                tenant_id=tenant_id,
                application_id=application_id,
                access_epoch=access_epoch,
            ),
            expected_cv_id=cv_id,
            expected_tenant_id=tenant_id,
            expected_application_id=application_id,
            expected_epoch=access_epoch,
        )

        src_ids = {h.chunk_id for h in src_hits}
        tgt_ids = {h.chunk_id for h in tgt_hits}
        if src_ids and src_ids == tgt_ids:
            parity_matches += 1
        else:
            mismatches.append(
                {
                    "cv_id": cv_id,
                    "application_id": application_id,
                    "source_ids": sorted(src_ids),
                    "target_ids": sorted(tgt_ids),
                }
            )

        # Negative security checks (S-01 / S-03): wrong tenant and stale epoch must return 0 hits
        wrong_tenant = (tenant_id + 999) if tenant_id is not None else 999
        leaked_tenant = target_store.search(
            qvec,
            cv_id=cv_id,
            limit=top_k,
            tenant_id=wrong_tenant,
            application_id=application_id,
            access_epoch=access_epoch,
        )
        if leaked_tenant:
            cross_tenant_leaks += len(leaked_tenant)

        stale_hits = target_store.search(
            qvec,
            cv_id=cv_id,
            limit=top_k,
            tenant_id=tenant_id,
            application_id=application_id,
            access_epoch=access_epoch + 1,
        )
        if stale_hits:
            stale_epoch_leaks += len(stale_hits)

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    count_parity = source_chunks > 0 and source_chunks == target_chunks
    retrieval_parity_pct = round((parity_matches / len(records)) * 100.0, 2) if records else 0.0
    passed = (
        count_parity
        and parity_matches == len(records)
        and cross_tenant_leaks == 0
        and stale_epoch_leaks == 0
    )

    return {
        "passed": passed,
        "source_provider": source_store.health().get("provider"),
        "target_provider": target_store.health().get("provider"),
        "embedding_version": embedder.embedding_version,
        "records_total": len(records),
        "source_chunks": source_chunks,
        "target_chunks": target_chunks,
        "count_parity": count_parity,
        "scoped_retrieval_matches": parity_matches,
        "scoped_retrieval_parity_pct": retrieval_parity_pct,
        "cross_tenant_leaks": cross_tenant_leaks,
        "stale_epoch_leaks": stale_epoch_leaks,
        "mismatches": mismatches[:10],
        "elapsed_ms": elapsed_ms,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="G3 M-02 Vector Store Reindex & Scoped Parity Verifier")
    parser.add_argument("--source", choices=("chroma", "qdrant", "memory"), default="chroma")
    parser.add_argument("--target", choices=("chroma", "qdrant", "memory"), default="memory")
    parser.add_argument("--collection", default="cv_evidence_v1")
    parser.add_argument("--source-url", default="")
    parser.add_argument("--target-url", default="")
    parser.add_argument("--source-persist-dir", default=":memory:")
    parser.add_argument("--target-persist-dir", default=":memory:")
    parser.add_argument("--dataset", default="", help="Optional JSON dataset path; defaults to 50 synthetic CVs / 5 JDs")
    parser.add_argument("--num-cvs", type=int, default=50)
    parser.add_argument("--embed-provider", choices=("local", "gemini", "openai", "ollama"), default="local")
    parser.add_argument("--dim", type=int, default=768)
    parser.add_argument("--from-existing-source", action="store_true", help="Skip seeding source store before export")
    parser.add_argument("--json-report", default="", help="Optional output file path for JSON report")
    args = parser.parse_args(argv)

    records = load_dataset(Path(args.dataset)) if args.dataset else generate_m02_records(num_cvs=args.num_cvs)
    embedder = build_embedder(args.embed_provider, dim=args.dim)
    source_store = build_store(
        args.source,
        url=args.source_url or None,
        persist_dir=args.source_persist_dir,
        collection=args.collection,
    )
    target_store = build_store(
        args.target,
        url=args.target_url or None,
        persist_dir=args.target_persist_dir,
        collection=args.collection,
    )

    report = reindex_and_verify(
        source_store,
        target_store,
        records,
        embedder,
        seed_source=not args.from_existing_source,
    )
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    print(rendered)
    if args.json_report:
        out_path = Path(args.json_report)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered + "\n", encoding="utf-8")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
