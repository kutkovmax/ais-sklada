from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.security import OAuth2PasswordRequestForm

from ..config import Settings
from ..db import Database
from ..errors import ApiError
from ..schemas import LoginRequest, TokenResponse, UserProfile
from ..security import (
    AuthenticatedUser,
    create_access_token,
    fetch_user_by_username,
    get_current_user,
    get_db,
    get_settings,
    log_app_action,
    verify_password,
)

router = APIRouter(prefix='/api/v1/auth', tags=['Аутентификация'])


def _to_profile(user: AuthenticatedUser) -> UserProfile:
    return UserProfile(
        id=user.id,
        username=user.username,
        full_name=user.full_name,
        role=user.role,
        shop_id=user.shop_id,
        shop_code=user.shop_code,
        shop_name=user.shop_name,
        is_active=user.is_active,
    )


def _authenticate(username: str, password: str, db: Database, settings: Settings) -> TokenResponse:
    found = fetch_user_by_username(db, username.strip())
    if found is None:
        raise ApiError(
            status_code=401,
            code='INVALID_CREDENTIALS',
            message='Неверное имя пользователя или пароль.',
        )
    user, password_hash = found
    if not verify_password(password, password_hash):
        raise ApiError(
            status_code=401,
            code='INVALID_CREDENTIALS',
            message='Неверное имя пользователя или пароль.',
        )
    if not user.is_active:
        raise ApiError(
            status_code=403,
            code='USER_INACTIVE',
            message='Учётная запись деактивирована.',
        )
    token, expires_in = create_access_token(user, settings)
    log_app_action(user, 'auth.login')
    return TokenResponse(
        access_token=token,
        token_type='bearer',
        expires_in=expires_in,
        user=_to_profile(user),
    )


@router.post('/login', response_model=TokenResponse, summary='Вход по JSON (логин и пароль)')
def login_json(
    payload: LoginRequest,
    db: Database = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TokenResponse:
    return _authenticate(payload.username, payload.password, db, settings)


@router.post('/token', response_model=TokenResponse, summary='OAuth2 выдача токена (для Swagger UI)')
def login_oauth2(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Database = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TokenResponse:
    return _authenticate(form_data.username, form_data.password, db, settings)


@router.get('/me', response_model=UserProfile, summary='Профиль текущего пользователя')
def read_me(user: AuthenticatedUser = Depends(get_current_user)) -> UserProfile:
    return _to_profile(user)
