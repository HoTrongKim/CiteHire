"""CI/CD AI Drift Control & Repository Secret Scanner (G3 Appendix 7, Figure 10).

Validates:
1. `ai_manifest.json` consistency with backend code constants (`PROMPT_VERSION`,
   `EMBED_DIMENSION`, `VECTOR_COLLECTION`, `ALLOWED_MIMES`, `MAX_FILE_BYTES`) and `.env.example`.
2. Repository secret scan across tracked/source files to block exposed API keys,
   private keys, hardcoded JWT secrets, or non-placeholder database credentials.

Exit codes:
  0 - No drift and no secret leaks detected.
  1 - Drift violation or secret leak detected.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = REPO_ROOT / "ai_manifest.json"
ORCHESTRATOR_PATH = REPO_ROOT / "backend" / "application" / "rag_orchestrator.py"
RAG_PATH = REPO_ROOT / "backend" / "rag.py"
EMBED_ADAPTER_PATH = REPO_ROOT / "backend" / "infrastructure" / "embedding_adapters.py"
FILE_STORAGE_PATH = REPO_ROOT / "backend" / "infrastructure" / "file_storage.py"
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"

# Directories and patterns excluded from secret scanning
EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
    "files",
    "fixtures",
}
EXCLUDED_FILES = {
    "package-lock.json",
    "check_drift.py",
}
EXCLUDED_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".pdf",
    ".docx",
    ".pyc",
    ".pyo",
    ".db",
    ".sqlite3",
    ".woff",
    ".woff2",
    ".ttf",
    ".zip",
}

PLACEHOLDER_MARKERS = (
    "change-me",
    "replace-with",
    "example",
    "placeholder",
    "your-",
    "your_",
    "dummy",
    "fake",
    "test-only",
    "test-password",
    "integration-test",
    "recruitment:recruitment@",
    "${postgres_",
    "${jwt_",
    "${internal_",
    "${gemini_",
    "${openai_",
    "${google_",
    "${llm_",
    "${xkiro_",
    "redacted",
    "xxxx",
)

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Google/Gemini API key", re.compile(r"\bAIza[0-9A-Za-z\-_]{30,}\b")),
    ("Google OAuth Client Secret", re.compile(r"\bGOCSPX-[0-9A-Za-z\-_]+\b")),
    ("OpenAI/Provider API key", re.compile(r"\bsk-(?:proj-)?[0-9A-Za-z\-_]{20,}\b")),
    ("AWS Access Key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub Personal Access Token", re.compile(r"\bgh[pousr]_[0-9A-Za-z]{30,}\b")),
    ("Private Key Material", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----")),
    (
        "Hardcoded API Key Assignment",
        re.compile(
            r"""(?:GEMINI_API_KEY|OPENAI_API_KEY|ANTHROPIC_API_KEY|LLM_API_KEY|XKIRO_API_KEY)\s*=\s*["']?([A-Za-z0-9\-_]{16,})["']?"""
        ),
    ),
    (
        "Hardcoded Secret Assignment",
        re.compile(
            r"""(?:JWT_SECRET|INTERNAL_API_TOKEN|GOOGLE_CLIENT_SECRET)\s*=\s*["']?([A-Za-z0-9\-_+=/.]{16,})["']?"""
        ),
    ),
    (
        "Hardcoded Database Credential URI",
        re.compile(r"""postgres(?:ql)?(?:\+psycopg)?://[^:\s/]+:([^@\s${}]{8,})@"""),
    ),
]


def _extract_module_constants(path: Path) -> dict[str, Any]:
    """Parse top-level literal assignments from a Python file using AST."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    constants: dict[str, Any] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    try:
                        constants[target.id] = ast.literal_eval(node.value)
                    except (ValueError, TypeError):
                        pass
    return constants


def _extract_env_default(path: Path, env_key: str) -> str | None:
    """Find os.getenv('<env_key>', '<default>') literal default in a Python file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            is_getenv = (isinstance(func, ast.Attribute) and func.attr == "getenv") or (
                isinstance(func, ast.Name) and func.id == "getenv"
            )
            if is_getenv and len(node.args) >= 2:
                try:
                    key = ast.literal_eval(node.args[0])
                    default = ast.literal_eval(node.args[1])
                    if key == env_key and isinstance(default, str):
                        return default
                except (ValueError, TypeError):
                    pass
    return None


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip().strip('"').strip("'")
    return values


def check_ai_drift(repo_root: Path = REPO_ROOT) -> list[str]:
    """Check ai_manifest.json against code constants and .env.example."""
    errors: list[str] = []
    manifest_path = repo_root / "ai_manifest.json"
    if not manifest_path.exists():
        return [f"Missing manifest: {manifest_path}"]

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    required_keys = [
        "llm_provider",
        "model_version",
        "prompt_version",
        "embedding_version",
        "embedding_dimension",
        "vector_collection",
        "guardrail_version",
        "allowed_mime_types",
    ]
    for key in required_keys:
        if key not in manifest:
            errors.append(f"ai_manifest.json missing required key: {key}")

    # 1. Verify PROMPT_VERSION in rag_orchestrator.py
    orch_path = repo_root / "backend" / "application" / "rag_orchestrator.py"
    if orch_path.exists():
        orch_consts = _extract_module_constants(orch_path)
        code_prompt_ver = orch_consts.get("PROMPT_VERSION")
        if code_prompt_ver != manifest.get("prompt_version"):
            errors.append(
                f"Prompt version drift: manifest={manifest.get('prompt_version')!r} "
                f"vs rag_orchestrator.PROMPT_VERSION={code_prompt_ver!r}"
            )
    else:
        errors.append(f"Missing orchestrator file: {orch_path}")

    # 2. Verify EMBED_DIMENSION & VECTOR_COLLECTION defaults in rag.py and embedding_adapters.py
    rag_path = repo_root / "backend" / "rag.py"
    if rag_path.exists():
        rag_dim = _extract_env_default(rag_path, "EMBED_DIMENSION")
        if rag_dim is not None and int(rag_dim) != int(manifest.get("embedding_dimension", -1)):
            errors.append(
                f"Embedding dimension drift in rag.py: manifest={manifest.get('embedding_dimension')} vs code={rag_dim}"
            )
        rag_coll = _extract_env_default(rag_path, "VECTOR_COLLECTION")
        if rag_coll is not None and rag_coll != manifest.get("vector_collection"):
            errors.append(
                f"Vector collection drift in rag.py: manifest={manifest.get('vector_collection')!r} vs code={rag_coll!r}"
            )

    embed_path = repo_root / "backend" / "infrastructure" / "embedding_adapters.py"
    if embed_path.exists():
        embed_dim = _extract_env_default(embed_path, "EMBED_DIMENSION")
        if embed_dim is not None and int(embed_dim) != int(manifest.get("embedding_dimension", -1)):
            errors.append(
                f"Embedding dimension drift in embedding_adapters.py: "
                f"manifest={manifest.get('embedding_dimension')} vs code={embed_dim}"
            )

    # 3. Verify ALLOWED_MIMES and MAX_FILE_BYTES in file_storage.py
    storage_path = repo_root / "backend" / "infrastructure" / "file_storage.py"
    if storage_path.exists():
        storage_consts = _extract_module_constants(storage_path)
        allowed_mimes = storage_consts.get("ALLOWED_MIMES")
        if isinstance(allowed_mimes, dict):
            code_mimes = sorted(allowed_mimes.values())
            manifest_mimes = sorted(manifest.get("allowed_mime_types", []))
            if code_mimes != manifest_mimes:
                errors.append(
                    f"Allowed MIME types drift: manifest={manifest_mimes} vs file_storage.ALLOWED_MIMES={code_mimes}"
                )
        max_bytes = storage_consts.get("MAX_FILE_BYTES")
        if max_bytes is not None and manifest.get("max_file_bytes") is not None:
            if int(max_bytes) != int(manifest["max_file_bytes"]):
                errors.append(
                    f"MAX_FILE_BYTES drift: manifest={manifest['max_file_bytes']} vs file_storage={max_bytes}"
                )

    # 4. Verify .env.example defaults match ai_manifest.json
    env_example = repo_root / ".env.example"
    if env_example.exists():
        env_vals = _parse_env_file(env_example)
        if env_vals.get("LLM_PROVIDER") and env_vals["LLM_PROVIDER"] != manifest.get("llm_provider"):
            errors.append(
                f".env.example LLM_PROVIDER drift: manifest={manifest.get('llm_provider')!r} "
                f"vs .env.example={env_vals['LLM_PROVIDER']!r}"
            )
        if env_vals.get("EMBED_PROVIDER") and manifest.get("embedding_provider"):
            if env_vals["EMBED_PROVIDER"] != manifest["embedding_provider"]:
                errors.append(
                    f".env.example EMBED_PROVIDER drift: manifest={manifest['embedding_provider']!r} "
                    f"vs .env.example={env_vals['EMBED_PROVIDER']!r}"
                )
        if env_vals.get("VECTOR_COLLECTION") and env_vals["VECTOR_COLLECTION"] != manifest.get("vector_collection"):
            errors.append(
                f".env.example VECTOR_COLLECTION drift: manifest={manifest.get('vector_collection')!r} "
                f"vs .env.example={env_vals['VECTOR_COLLECTION']!r}"
            )
        if env_vals.get("GEMINI_MODEL") and manifest.get("llm_provider") == "gemini":
            expected_model = f"gemini:{env_vals['GEMINI_MODEL']}"
            if manifest.get("model_version") != expected_model:
                errors.append(
                    f".env.example GEMINI_MODEL drift: manifest={manifest.get('model_version')!r} "
                    f"vs .env.example={expected_model!r}"
                )
        openai_model = env_vals.get("OPENAI_MODEL") or env_vals.get("LLM_MODEL")
        if openai_model and manifest.get("llm_provider") == "openai":
            expected_model = f"openai:{openai_model}"
            if manifest.get("model_version") != expected_model:
                errors.append(
                    f".env.example OPENAI_MODEL drift: manifest={manifest.get('model_version')!r} "
                    f"vs .env.example={expected_model!r}"
                )
        if env_vals.get("VISION_LLM_MODEL") and manifest.get("vision_model"):
            if env_vals["VISION_LLM_MODEL"] != manifest["vision_model"]:
                errors.append(
                    f".env.example VISION_LLM_MODEL drift: manifest={manifest['vision_model']!r} "
                    f"vs .env.example={env_vals['VISION_LLM_MODEL']!r}"
                )
        if env_vals.get("LLM_AVAILABLE_MODELS") and manifest.get("available_models") is not None:
            env_models = [m.strip() for m in env_vals["LLM_AVAILABLE_MODELS"].split(",") if m.strip()]
            if env_models != list(manifest["available_models"]):
                errors.append(
                    f".env.example LLM_AVAILABLE_MODELS drift: manifest={manifest['available_models']!r} "
                    f"vs .env.example={env_models!r}"
                )
        if (
            env_vals.get("EMBED_MODEL")
            and manifest.get("embedding_model")
            and manifest.get("embedding_provider") == "gemini"
        ):
            if env_vals["EMBED_MODEL"] != manifest["embedding_model"]:
                errors.append(
                    f".env.example EMBED_MODEL drift: manifest={manifest['embedding_model']!r} "
                    f"vs .env.example={env_vals['EMBED_MODEL']!r}"
                )
    else:
        errors.append(f"Missing .env.example at {env_example}")

    # 5. Verify embedding_version matches embedding_provider and embedding_dimension
    emb_prov = str(manifest.get("embedding_provider", ""))
    emb_ver = str(manifest.get("embedding_version", ""))
    emb_dim = str(manifest.get("embedding_dimension", ""))
    if emb_prov and not emb_ver.startswith(f"{emb_prov}:"):
        errors.append(
            f"Manifest internal inconsistency: embedding_version={emb_ver!r} does not start with {emb_prov!r}:"
        )
    if emb_dim and not emb_ver.endswith(f":{emb_dim}"):
        errors.append(
            f"Manifest internal inconsistency: embedding_version={emb_ver!r} does not end with :{emb_dim}"
        )

    return errors


def _is_placeholder(line: str) -> bool:
    lowered = line.lower()
    return any(marker in lowered for marker in PLACEHOLDER_MARKERS)


def _iter_scan_files(repo_root: Path) -> list[Path]:
    """Return tracked files via git ls-files when available, else walk repo_root."""
    try:
        proc = subprocess.run(
            ["git", "ls-files"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
        candidates = [repo_root / p.strip() for p in proc.stdout.splitlines() if p.strip()]
    except Exception:
        candidates = list(repo_root.rglob("*"))

    files: list[Path] = []
    for path in candidates:
        if not path.is_file():
            continue
        rel = path.relative_to(repo_root)
        parts = set(rel.parts)
        if parts & EXCLUDED_DIRS:
            continue
        if rel.parts and rel.parts[0] == "tests":
            continue
        if path.name in EXCLUDED_FILES or path.suffix.lower() in EXCLUDED_SUFFIXES:
            continue
        files.append(path)
    return sorted(set(files))


def scan_secrets(repo_root: Path = REPO_ROOT) -> list[dict[str, Any]]:
    """Scan repository source files for accidentally committed secrets."""
    findings: list[dict[str, Any]] = []
    for path in _iter_scan_files(repo_root):
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = str(path.relative_to(repo_root)).replace("\\", "/")
        for lineno, line in enumerate(content.splitlines(), 1):
            if _is_placeholder(line):
                continue
            for label, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    findings.append(
                        {
                            "file": rel,
                            "line": lineno,
                            "rule": label,
                        }
                    )
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="G3 AI Drift Control & Secret Scanner")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Repository root directory")
    parser.add_argument("--json", action="store_true", help="Output report in JSON format")
    args = parser.parse_args(argv)

    drift_errors = check_ai_drift(args.repo_root)
    secret_findings = scan_secrets(args.repo_root)
    passed = not drift_errors and not secret_findings

    report = {
        "status": "pass" if passed else "fail",
        "drift_errors": drift_errors,
        "secret_findings": secret_findings,
    }

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("=== G3 CI/CD AI Drift Control & Secret Scan ===")
        if drift_errors:
            print(f"[FAIL] AI Manifest Drift ({len(drift_errors)} issue(s)):")
            for err in drift_errors:
                print(f"  - {err}")
        else:
            print("[PASS] AI Manifest matches code constants and .env.example.")

        if secret_findings:
            print(f"[FAIL] Secret Scan ({len(secret_findings)} finding(s)):")
            for item in secret_findings:
                print(f"  - {item['file']}:{item['line']} ({item['rule']})")
        else:
            print("[PASS] Secret Scan clean (0 exposed credentials detected).")

    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
