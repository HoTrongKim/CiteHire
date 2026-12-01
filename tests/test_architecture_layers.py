"""Static Architecture Guardrails (C-02, ASR-01, ASR-03, C18, Module View Fig. 8-9).

Uses Python AST inspection and `compose.yaml` parsing to enforce architectural
layer boundaries and least-privilege network/credential isolation.
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
DOMAIN_DIR = BACKEND_DIR / "domain"
APPLICATION_DIR = BACKEND_DIR / "application"
COMPOSE_PATH = REPO_ROOT / "compose.yaml"

DOMAIN_FORBIDDEN_IMPORTS = {
    "sqlalchemy",
    "fastapi",
    "starlette",
    "httpx",
    "redis",
    "pika",
    "qdrant_client",
    "chromadb",
    "openai",
    "pypdf",
    "docx",
    "psycopg",
    "database",
    "main",
    "rag",
    "worker",
    "processing",
    "infrastructure",
    "application",
    "presentation",
}

APPLICATION_FORBIDDEN_IMPORTS = {
    "sqlalchemy",
    "fastapi",
    "starlette",
    "httpx",
    "redis",
    "pika",
    "qdrant_client",
    "chromadb",
    "openai",
    "pypdf",
    "docx",
    "psycopg",
    "database",
    "main",
    "rag",
    "worker",
    "processing",
    "infrastructure",
    "presentation",
}

NO_SQL_IMPORTS = {
    "database",
    "processing",
    "sqlalchemy",
    "psycopg",
}


def _collect_imports(py_file: Path) -> set[str]:
    """Extract all top-level imported root module names from a Python source file."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module.split(".")[0])
    return imported


def _service_has_env_key(service_cfg: dict, key: str) -> bool:
    env = service_cfg.get("environment") or {}
    if isinstance(env, dict):
        return key in env
    if isinstance(env, list):
        return any(str(item).split("=", 1)[0].strip() == key for item in env)
    return False


def _service_networks(service_cfg: dict) -> set[str]:
    nets = service_cfg.get("networks") or []
    if isinstance(nets, dict):
        return set(nets.keys())
    if isinstance(nets, list):
        return {str(n) for n in nets}
    return set()


class StaticArchitectureLayersTest(unittest.TestCase):
    def test_domain_layer_never_imports_infrastructure_or_frameworks(self) -> None:
        domain_files = sorted(DOMAIN_DIR.glob("*.py"))
        self.assertTrue(domain_files, "Expected Python files in backend/domain/")
        violations: list[str] = []
        for py_file in domain_files:
            imported = _collect_imports(py_file)
            bad = sorted(imported & DOMAIN_FORBIDDEN_IMPORTS)
            if bad:
                violations.append(f"{py_file.name}: imports {bad}")
        self.assertEqual(violations, [], f"Domain layer dependency violations (C-02): {violations}")

    def test_application_layer_depends_only_on_domain_and_stdlib(self) -> None:
        app_files = sorted(APPLICATION_DIR.glob("*.py"))
        self.assertTrue(app_files, "Expected Python files in backend/application/")
        violations: list[str] = []
        for py_file in app_files:
            imported = _collect_imports(py_file)
            bad = sorted(imported & APPLICATION_FORBIDDEN_IMPORTS)
            if bad:
                violations.append(f"{py_file.name}: imports {bad}")
        self.assertEqual(violations, [], f"Application layer dependency violations (C-02): {violations}")

    def test_rag_service_has_zero_sql_or_database_imports(self) -> None:
        rag_file = BACKEND_DIR / "rag.py"
        self.assertTrue(rag_file.exists(), "Expected backend/rag.py")
        imported = _collect_imports(rag_file)
        bad = sorted(imported & NO_SQL_IMPORTS)
        self.assertEqual(bad, [], f"RAG service must have zero SQL access (R11, S-01): imports {bad}")

    def test_worker_service_has_zero_direct_database_imports_c18(self) -> None:
        """Enforces C18: Worker communicates job state via Backend internal API, never direct SQL."""
        worker_file = BACKEND_DIR / "worker.py"
        self.assertTrue(worker_file.exists(), "Expected backend/worker.py")
        imported = _collect_imports(worker_file)
        bad = sorted(imported & NO_SQL_IMPORTS)
        self.assertEqual(
            bad,
            [],
            f"Worker must use Backend internal API (C18), not direct SQL/database imports: {bad}",
        )

    def test_compose_rag_service_isolated_from_database(self) -> None:
        compose = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
        rag_cfg = compose["services"]["rag"]
        self.assertFalse(
            _service_has_env_key(rag_cfg, "DATABASE_URL"),
            "compose.yaml `rag` service must NOT receive DATABASE_URL (S-01, R11)",
        )
        self.assertNotIn(
            "db_net",
            _service_networks(rag_cfg),
            "compose.yaml `rag` service must NOT attach to internal `db_net`",
        )

    def test_compose_worker_service_isolated_from_database_c18(self) -> None:
        """Enforces C18 network & credential boundary in compose.yaml for worker."""
        compose = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
        worker_cfg = compose["services"]["worker"]
        self.assertFalse(
            _service_has_env_key(worker_cfg, "DATABASE_URL"),
            "compose.yaml `worker` service must NOT receive DATABASE_URL (C18)",
        )
        self.assertNotIn(
            "db_net",
            _service_networks(worker_cfg),
            "compose.yaml `worker` service must NOT attach to internal `db_net` (C18)",
        )


if __name__ == "__main__":
    unittest.main()
