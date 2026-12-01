"""Admin account bootstrapper (supports both interactive CLI and optional env bootstrap)."""
from __future__ import annotations

import os
from getpass import getpass

from pwdlib import PasswordHash
from sqlalchemy.orm import Session

from database import engine, migrate_legacy_data
from infrastructure.repositories import SQLAlchemyRepositoryAdapter

passwords = PasswordHash.recommended()


def create_admin(email: str, password: str) -> bool:
    email = email.strip().lower()
    if len(password) < 12 or "@" not in email:
        raise SystemExit("Invalid email or password (minimum 12 characters)")
    migrate_legacy_data()
    with Session(engine) as db, db.begin():
        repo = SQLAlchemyRepositoryAdapter(db)
        if repo.get_user_by_email(email):
            return False
        user = repo.create_user(
            email=email,
            name="Administrator",
            password_hash=passwords.hash(password),
            role="admin",
        )
        repo.record_audit(
            user.id,
            "bootstrap admin account",
            outcome="success",
            resource_ref=f"user:{user.id}",
        )
    return True


if __name__ == "__main__":
    env_email = os.getenv("ADMIN_EMAIL", "").strip()
    env_password = os.getenv("ADMIN_PASSWORD", "")
    if env_email and env_password:
        created = create_admin(env_email, env_password)
        print("Admin created." if created else "Admin already exists.")
    else:
        email = input("Admin email: ").strip().lower()
        password = getpass("New password (12+ characters): ")
        if not create_admin(email, password):
            raise SystemExit("Email already registered")
        print("Admin created.")
