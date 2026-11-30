"""Pydantic DTO contracts for REST API endpoints (C02)."""
from __future__ import annotations

from pydantic import BaseModel, EmailStr, Field


class RegisterInput(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=1024)
    role: str = "candidate"


class LoginInput(BaseModel):
    email: EmailStr
    password: str


class CriterionInput(BaseModel):
    kind: str = "skill"
    requirement: str = Field(..., min_length=1, max_length=500)
    required: bool = True


class JobInput(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    description: str = Field(..., min_length=1, max_length=12000)
    criteria: list[CriterionInput] | None = None


class NormalizeCriteriaInput(BaseModel):
    description: str = Field(..., min_length=1, max_length=12000)


class ApplyInput(BaseModel):
    job_id: int
    cv_id: int


class StatusInput(BaseModel):
    status: str
    note: str = Field(default="", max_length=1000)


class QuestionInput(BaseModel):
    question: str = Field(default="Đối chiếu các tiêu chí công việc với CV.", max_length=1000)


class ProfileInput(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    phone: str | None = Field(default=None, max_length=40)
    profile_summary: str | None = Field(default=None, max_length=2000)
