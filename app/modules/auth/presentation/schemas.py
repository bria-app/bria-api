"""Auth module — presentation request schemas."""
from __future__ import annotations

from pydantic import BaseModel, Field

from app.modules.auth.application.codes import CodePurpose


class RegisterRequest(BaseModel):
    email: str
    password: str
    full_name: str
    company_name: str
    tax_id: str
    business_type: str = ""


class LoginRequest(BaseModel):
    """`email` accepts an email or a username (backward compatible); `identifier` is an alias."""

    email: str | None = None
    identifier: str | None = None
    password: str


class RefreshTokenRequest(BaseModel):
    refresh_token: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class AuthOptionsResponse(BaseModel):
    email_codes: bool


class CodeRequest(BaseModel):
    email: str = Field(max_length=254)
    purpose: CodePurpose


class CodeCheckRequest(BaseModel):
    email: str = Field(max_length=254)
    code: str = Field(max_length=20)


class ResetTokenResponse(BaseModel):
    reset_token: str


class ResetPasswordRequest(BaseModel):
    reset_token: str
    new_password: str
