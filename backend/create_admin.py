"""Admin account bootstrapper (supports both interactive CLI and optional env bootstrap)."""
from __future__ import annotations

import os
from getpass import getpass

from sqlalchemy import select
from sqlalchemy.orm import Session

from database import User, engine
from main import passwords


def create_admin(email: str, password: str) -> bool:
    email = email.strip().lower()
    if len(password) < 12 or "@" not in email:
        raise SystemExit("Invalid email or password (minimum 12 characters)")
    with Session(engine) as db, db.begin():
        if db.scalar(select(User).where(User.email == email)):
            return False
        db.add(User(name="Administrator", email=email, role="admin", password_hash=passwords.hash(password)))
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
