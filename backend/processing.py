from sqlalchemy import ForeignKey, JSON, Text
from sqlalchemy.orm import Mapped, mapped_column

def tables(Base):
    class Task(Base):
        __tablename__ = "processing_tasks"
        id: Mapped[int] = mapped_column(primary_key=True)
        cv_id: Mapped[int] = mapped_column(ForeignKey("cvs.id"), index=True)
        kind: Mapped[str]
        state: Mapped[str] = mapped_column(default="queued")
        attempts: Mapped[int] = mapped_column(default=0)
        next_run: Mapped[float] = mapped_column(default=0.0)
        error: Mapped[str] = mapped_column(Text, default="")
    class Report(Base):
        __tablename__ = "reports"
        id: Mapped[int] = mapped_column(primary_key=True)
        application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
        jd: Mapped[str] = mapped_column(Text)
        question: Mapped[str] = mapped_column(Text)
        result: Mapped[dict] = mapped_column(JSON)
    return Task, Report

