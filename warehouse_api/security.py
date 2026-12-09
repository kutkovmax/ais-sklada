from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import hashlib
import hmac
import logging
import secrets
from typing import Any

from fastapi import Depends, Request
from fastapi.security import OAuth2PasswordBearer
import jwt

from .config import Settings
from .db import Database
from .errors import ApiError

audit_logger = logging.getLogger('warehouse_api.audit')

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32

oauth2_scheme = OAuth2PasswordBearer(tokenUrl='/api/v1/auth/token', auto_error=False)


class Role(StrEnum):
    SHOP_EMPLOYEE = 'SHOP_EMPLOYEE'
    WAREHOUSE_HEAD = 'WAREHOUSE_HEAD'
    STOREKEEPER = 'STOREKEEPER'
    ANALYST = 'ANALYST'


@dataclass(frozen=True)
class AuthenticatedUser:
    id: int
    username: str
    full_name: str
    role: Role
    shop_id: int | None
    shop_code: str | None
    shop_name: str | None
    is_active: bool


def hash_password(password: str) -> str:
    if not password:
        raise ValueError('Password must not be empty')
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode('utf-8'),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return f'scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${dk.hex()}'


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, n_str, r_str, p_str, salt_hex, dk_hex = stored_hash.split('$')
        if scheme != 'scrypt':
            return False
        n, r, p = int(n_str), int(r_str), int(p_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
    except (ValueError, TypeError):
        return False

    derived = hashlib.scrypt(
        password.encode('utf-8'),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=len(expected),
    )
    return hmac.compare_digest(derived, expected)


def create_access_token(user: AuthenticatedUser, settings: Settings) -> tuple[str, int]:
    now = datetime.now(timezone.utc)
    expires_delta = timedelta(minutes=settings.jwt_expire_minutes)
    exp = now + expires_delta
    payload: dict[str, Any] = {
        'sub': str(user.id),
        'username': user.username,
        'role': user.role.value,
        'shop_id': user.shop_id,
        'iat': int(now.timestamp()),
        'exp': int(exp.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, int(expires_delta.total_seconds())


def decode_access_token(token: str, settings: Settings) -> dict[str, Any]:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except jwt.ExpiredSignatureError as exc:
        raise ApiError(
            status_code=401,
            code='TOKEN_EXPIRED',
            message='Срок действия токена истёк. Выполните повторный вход.',
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise ApiError(
            status_code=401,
            code='INVALID_TOKEN',
            message='Недействительный токен аутентификации.',
        ) from exc


def get_db(request: Request) -> Database:
    return request.app.state.db


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def _row_to_user(row: dict[str, Any]) -> AuthenticatedUser:
    return AuthenticatedUser(
        id=row['id'],
        username=row['username'],
        full_name=row['full_name'],
        role=Role(row['role']),
        shop_id=row['shop_id'],
        shop_code=row['shop_code'],
        shop_name=row['shop_name'],
        is_active=row['is_active'],
    )


def fetch_user_by_username(db: Database, username: str) -> tuple[AuthenticatedUser, str] | None:
    with db.connection() as conn:
        row = conn.execute(
            '''
            SELECT u.id, u.username, u.password_hash, u.full_name, u.role,
                   u.shop_id, s.code AS shop_code, s.name AS shop_name, u.is_active
            FROM app_users u
            LEFT JOIN shops s ON s.id = u.shop_id
            WHERE u.username = %s
            ''',
            (username,),
        ).fetchone()
    if row is None:
        return None
    return _row_to_user(row), row['password_hash']


def fetch_user_by_id(db: Database, user_id: int) -> AuthenticatedUser | None:
    with db.connection() as conn:
        row = conn.execute(
            '''
            SELECT u.id, u.username, u.full_name, u.role,
                   u.shop_id, s.code AS shop_code, s.name AS shop_name, u.is_active
            FROM app_users u
            LEFT JOIN shops s ON s.id = u.shop_id
            WHERE u.id = %s
            ''',
            (user_id,),
        ).fetchone()
    if row is None:
        return None
    return _row_to_user(row)


def get_current_user(
    token: str | None = Depends(oauth2_scheme),
    db: Database = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedUser:
    if not token:
        raise ApiError(
            status_code=401,
            code='AUTHENTICATION_REQUIRED',
            message='Требуется аутентификация (Bearer token).',
        )
    payload = decode_access_token(token, settings)
    try:
        user_id = int(payload['sub'])
    except (KeyError, ValueError, TypeError) as exc:
        raise ApiError(
            status_code=401,
            code='INVALID_TOKEN',
            message='Недействительный токен аутентификации.',
        ) from exc

    user = fetch_user_by_id(db, user_id)
    if user is None or not user.is_active:
        raise ApiError(
            status_code=401,
            code='USER_INACTIVE_OR_MISSING',
            message='Учётная запись не найдена или деактивирована.',
        )
    return user


def require_roles(*allowed_roles: Role):
    allowed = frozenset(allowed_roles)

    def _dependency(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
        if user.role not in allowed:
            raise ApiError(
                status_code=403,
                code='FORBIDDEN',
                message='Недостаточно прав для выполнения данного действия.',
                details={'required_roles': sorted(r.value for r in allowed), 'actual_role': user.role.value},
            )
        return user

    return _dependency


def log_app_action(
    user: AuthenticatedUser,
    action: str,
    *,
    db_actor: str | None = None,
    entity: str | None = None,
    entity_id: int | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    audit_logger.info(
        'app_audit action=%s app_user_id=%s username=%s role=%s shop_id=%s db_actor=%s entity=%s entity_id=%s extra=%s',
        action,
        user.id,
        user.username,
        user.role.value,
        user.shop_id,
        db_actor,
        entity,
        entity_id,
        extra or {},
    )
