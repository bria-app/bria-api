"""Auth module — HTTP router wired to authentication use cases.

Register, login, refresh-token, me (GET), me/password, and one-time codes by email (sign in without
a password, or choose a new one). Logout, me PATCH and email verification stay as placeholders.
"""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends

from app.modules.auth.application.attempts import AttemptLimiter
from app.modules.auth.application.codes import (
    CheckPasswordCode,
    LoginWithCode,
    RequestCode,
    ResetPassword,
    SendLimiter,
)
from app.modules.auth.application.dtos import TokenDTO
from app.modules.auth.application.use_cases.authentication import (
    ChangePassword,
    GetCurrentUserProfile,
    Login,
    RefreshToken,
    RegisterAccount,
)
from app.modules.auth.infrastructure import emails
from app.modules.auth.infrastructure.persistence.repositories import SqlCodeStore
from app.modules.auth.presentation.dependencies import (
    get_client_ip,
    get_code_sends,
    get_code_store,
    get_company_repository,
    get_password_attempts,
    get_user_repository,
)
from app.modules.auth.presentation.schemas import (
    AuthOptionsResponse,
    ChangePasswordRequest,
    CodeCheckRequest,
    CodeRequest,
    LoginRequest,
    RefreshTokenRequest,
    RegisterRequest,
    ResetPasswordRequest,
    ResetTokenResponse,
)
from app.modules.companies.application.dtos import UserDTO
from app.modules.companies.domain.credentials import ensure_new_password, normalize_email
from app.modules.companies.domain.repositories import CompanyRepository, UserRepository
from app.shared.domain.errors import ValidationError
from app.shared.infrastructure.email import brevo
from app.shared.presentation.deps import AuthenticatedUser, get_current_user
from app.shared.presentation.schemas import MessageResponse, PlaceholderResponse

router = APIRouter()


@router.post("/register", response_model=TokenDTO, status_code=201)
def register(
    request: RegisterRequest,
    companies: CompanyRepository = Depends(get_company_repository),
    users: UserRepository = Depends(get_user_repository),
) -> TokenDTO:
    return RegisterAccount(companies, users).execute(
        email=request.email,
        password=request.password,
        full_name=request.full_name,
        company_name=request.company_name,
        tax_id=request.tax_id,
        business_type=request.business_type,
    )


@router.post("/login", response_model=TokenDTO)
def login(
    request: LoginRequest,
    users: UserRepository = Depends(get_user_repository),
    attempts: AttemptLimiter = Depends(get_password_attempts),
    ip: str = Depends(get_client_ip),
) -> TokenDTO:
    identifier = normalize_email(request.identifier or request.email or "")
    with attempts.attempt(identifier, ip):
        return Login(users).execute(identifier=identifier, password=request.password)


@router.post("/refresh-token", response_model=TokenDTO)
def refresh_token(
    request: RefreshTokenRequest,
    users: UserRepository = Depends(get_user_repository),
) -> TokenDTO:
    return RefreshToken(users).execute(refresh_token=request.refresh_token)


@router.get("/me", response_model=UserDTO)
def get_me(
    current_user: AuthenticatedUser = Depends(get_current_user),
    users: UserRepository = Depends(get_user_repository),
) -> UserDTO:
    return GetCurrentUserProfile(users).execute(current_user.user_id)


@router.patch("/me/password", response_model=MessageResponse)
def update_password(
    request: ChangePasswordRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    users: UserRepository = Depends(get_user_repository),
    attempts: AttemptLimiter = Depends(get_password_attempts),
    ip: str = Depends(get_client_ip),
) -> MessageResponse:
    ensure_new_password(request.new_password, "new_password")  # not a guess: it must not count
    with attempts.attempt(f"user:{current_user.user_id}", ip):
        ChangePassword(users).execute(
            current_user.user_id,
            current_password=request.current_password,
            new_password=request.new_password,
        )
    return MessageResponse(message="Password updated successfully")


# --- One-time codes by email ---------------------------------------------------
WRONG_CODE = "un código incorrecto"


@router.get("/options", response_model=AuthOptionsResponse)
def options() -> AuthOptionsResponse:
    """What the sign-in screen may offer."""
    return AuthOptionsResponse(email_codes=brevo.is_configured())


@router.post("/codes", response_model=MessageResponse, status_code=202)
def request_code(
    request: CodeRequest,
    background: BackgroundTasks,
    users: UserRepository = Depends(get_user_repository),
    codes: SqlCodeStore = Depends(get_code_store),
    sends: SendLimiter = Depends(get_code_sends),
    ip: str = Depends(get_client_ip),
) -> MessageResponse:
    if not brevo.is_configured():
        raise ValidationError(message="Los códigos por correo todavía no están activados.")
    sends.take(normalize_email(request.email), ip)
    email = RequestCode(users, codes).execute(email=request.email, purpose=request.purpose)
    if email is not None:  # after the answer: the time it takes must not reveal the account
        background.add_task(emails.send_code, email)
    return MessageResponse(message="Si ese correo tiene una cuenta, el código ya está en camino.")


@router.post("/codes/login", response_model=TokenDTO)
def login_with_code(
    request: CodeCheckRequest,
    users: UserRepository = Depends(get_user_repository),
    codes: SqlCodeStore = Depends(get_code_store),
    attempts: AttemptLimiter = Depends(get_password_attempts),
    ip: str = Depends(get_client_ip),
) -> TokenDTO:
    with attempts.attempt(f"code:{normalize_email(request.email)}", ip, WRONG_CODE):
        return LoginWithCode(users, codes).execute(email=request.email, code=request.code)


@router.post("/codes/password", response_model=ResetTokenResponse)
def check_password_code(
    request: CodeCheckRequest,
    users: UserRepository = Depends(get_user_repository),
    codes: SqlCodeStore = Depends(get_code_store),
    attempts: AttemptLimiter = Depends(get_password_attempts),
    ip: str = Depends(get_client_ip),
) -> ResetTokenResponse:
    with attempts.attempt(f"code:{normalize_email(request.email)}", ip, WRONG_CODE):
        return ResetTokenResponse(reset_token=CheckPasswordCode(users, codes).execute(email=request.email, code=request.code))


@router.post("/reset-password", response_model=TokenDTO)
def reset_password(
    request: ResetPasswordRequest,
    background: BackgroundTasks,
    users: UserRepository = Depends(get_user_repository),
) -> TokenDTO:
    user, tokens = ResetPassword(users).execute(reset_token=request.reset_token, new_password=request.new_password)
    if user.email is not None:
        background.add_task(emails.send_password_changed, user.email.value, user.full_name)
    return tokens


# --- Not implemented yet (explicit placeholders) -----------------------------
@router.post("/logout", response_model=MessageResponse)
def logout() -> MessageResponse:
    # TODO: token revocation / blacklist (requires a token store).
    return MessageResponse(message="Logout is stateless; discard the token client-side")


@router.patch("/me", response_model=PlaceholderResponse)
def update_me() -> PlaceholderResponse:
    # TODO: update own profile (full_name, etc.).
    return PlaceholderResponse(message="Endpoint scaffold ready", module="auth", action="update_me")


@router.post("/verify-email", response_model=PlaceholderResponse)
def verify_email() -> PlaceholderResponse:
    # TODO: requires email verification flow.
    return PlaceholderResponse(message="Endpoint scaffold ready", module="auth", action="verify_email")


@router.post("/resend-verification", response_model=PlaceholderResponse)
def resend_verification() -> PlaceholderResponse:
    # TODO: requires EmailPort.
    return PlaceholderResponse(message="Endpoint scaffold ready", module="auth", action="resend_verification")
