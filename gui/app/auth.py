"""
Authentication (FastAPI-Users): email + password, argon2 hashes, JWT in an httpOnly cookie.

Sign-up works like JupyterHub's NativeAuthenticator: a new account is created *inactive* and
cannot log in until an administrator approves it. The first administrator is created from the
command line (`./onair create-admin`).
"""
from __future__ import annotations

import os
import re
import secrets
import time
import uuid
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from fastapi_users import BaseUserManager, FastAPIUsers, InvalidPasswordException, UUIDIDMixin, schemas
from fastapi_users.authentication import AuthenticationBackend, CookieTransport, JWTStrategy
from fastapi_users_db_sqlalchemy import SQLAlchemyBaseUserTableUUID, SQLAlchemyUserDatabase
from pydantic import Field, field_validator
from sqlalchemy import Boolean, Float, Integer, String, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

STATE = Path(os.environ.get("ONAIR_DATA", "/data")).resolve() / ".onair"
STATE.mkdir(parents=True, exist_ok=True)
SESSION_HOURS = int(os.environ.get("ONAIR_SESSION_HOURS", "12"))
COOKIE_SECURE = os.environ.get("ONAIR_COOKIE_SECURE", "false").lower() == "true"
# every account must use a second factor (authenticator app) to sign in
REQUIRE_2FA = os.environ.get("ONAIR_REQUIRE_2FA", "true").lower() == "true"
USERNAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,31}$")


def _secret() -> str:
    f = STATE / "secret.key"
    if not f.exists():
        f.write_text(secrets.token_urlsafe(48))
        f.chmod(0o600)
    return f.read_text().strip()


SECRET = _secret()


class Base(DeclarativeBase):
    pass


class User(SQLAlchemyBaseUserTableUUID, Base):
    __tablename__ = "users"
    # new accounts wait for an administrator
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    username: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(128), default="")
    note: Mapped[str] = mapped_column(String(500), default="")
    created: Mapped[float] = mapped_column(Float, default=time.time)
    # service plan: free users run one analysis at a time; premium users run max_jobs and go first
    plan: Mapped[str] = mapped_column(String(16), default="free")
    max_jobs: Mapped[int] = mapped_column(Integer, default=1)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    quota_gb: Mapped[int] = mapped_column(Integer, default=50)
    terms_version: Mapped[str] = mapped_column(String(32), default="")
    terms_accepted_at: Mapped[float] = mapped_column(Float, default=0)
    # two-factor authentication (TOTP): secret, enrolled or not, last used time step, hashed recovery codes
    totp_secret: Mapped[str] = mapped_column(String(64), default="")
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_last: Mapped[int] = mapped_column(Integer, default=0)
    recovery_codes: Mapped[str] = mapped_column(String(2000), default="")


engine = create_async_engine(f"sqlite+aiosqlite:///{STATE / 'users.db'}")
session_maker = async_sessionmaker(engine, expire_on_commit=False)


NEW_COLUMNS = {"plan": "VARCHAR(16) DEFAULT 'free'", "max_jobs": "INTEGER DEFAULT 1", "priority": "INTEGER DEFAULT 0", "quota_gb": "INTEGER DEFAULT 50",
               "terms_version": "VARCHAR(32) DEFAULT ''", "terms_accepted_at": "FLOAT DEFAULT 0",
               "totp_secret": "VARCHAR(64) DEFAULT ''", "totp_enabled": "BOOLEAN DEFAULT 0", "totp_last": "INTEGER DEFAULT 0",
               "recovery_codes": "VARCHAR(2000) DEFAULT ''"}


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # lightweight migration for databases created by older versions
        have = {r[1] for r in (await conn.execute(text("PRAGMA table_info(users)"))).fetchall()}
        for col, ddl in NEW_COLUMNS.items():
            if col not in have:
                await conn.execute(text(f"ALTER TABLE users ADD COLUMN {col} {ddl}"))
    (STATE / "users.db").chmod(0o600)


async def get_session():
    async with session_maker() as s:
        yield s


async def get_user_db(session: AsyncSession = Depends(get_session)):
    yield SQLAlchemyUserDatabase(session, User)


class UserRead(schemas.BaseUser[uuid.UUID]):
    username: str
    full_name: str = ""
    note: str = ""
    created: float = 0
    plan: str = "free"
    max_jobs: int = 1
    priority: int = 0
    quota_gb: int = 50
    terms_version: str = ""
    terms_accepted_at: float = 0
    totp_enabled: bool = False


import json as _json

SETTINGS_FILE = STATE / "service.json"
DEFAULT_SETTINGS = {"free_max_jobs": 1, "premium_max_jobs": 3, "premium_priority": 10,
                    "free_quota_gb": 50, "premium_quota_gb": 500,
                    "max_running_jobs": 4, "terms_version": "draft"}


def service_settings() -> dict:
    try:
        return {**DEFAULT_SETTINGS, **_json.loads(SETTINGS_FILE.read_text())}
    except (FileNotFoundError, ValueError):
        return dict(DEFAULT_SETTINGS)


def save_service_settings(new: dict) -> dict:
    s = {**service_settings(), **{k: v for k, v in new.items() if k in DEFAULT_SETTINGS}}
    SETTINGS_FILE.write_text(_json.dumps(s, indent=1))
    return s


class UserCreate(schemas.BaseUserCreate):
    username: str
    full_name: str = ""
    note: str = ""
    accept_terms: bool = Field(False, exclude=True)   # checked at sign-up, not stored as such

    @field_validator("username")
    @classmethod
    def _username(cls, v: str) -> str:
        v = v.strip().lower()
        if not USERNAME_RE.match(v):
            raise ValueError("username: 3-32 characters, lowercase letters, digits or _, starting with a letter")
        return v


class UserUpdate(schemas.BaseUserUpdate):
    full_name: str | None = None
    note: str | None = None


class UserManager(UUIDIDMixin, BaseUserManager[User, uuid.UUID]):
    reset_password_token_secret = SECRET
    verification_token_secret = SECRET

    async def validate_password(self, password: str, user) -> None:
        if len(password) < 10:
            raise InvalidPasswordException("the password must be at least 10 characters long")
        if password.lower() in {getattr(user, "email", "").lower(), getattr(user, "username", "").lower()}:
            raise InvalidPasswordException("the password cannot be your email or username")

    async def create(self, user_create, safe: bool = False, request=None):
        exists = await self.user_db.session.execute(select(User).where(User.username == user_create.username))
        if exists.scalar_one_or_none():
            raise HTTPException(400, "REGISTER_USERNAME_ALREADY_EXISTS")
        if safe and not user_create.accept_terms:
            raise HTTPException(400, "REGISTER_TERMS_NOT_ACCEPTED")
        user = await super().create(user_create, safe, request)
        defaults = service_settings()
        user.max_jobs = defaults["free_max_jobs"]
        user.quota_gb = defaults["free_quota_gb"]
        if user_create.accept_terms:
            user.terms_version, user.terms_accepted_at = defaults["terms_version"], time.time()
        await self.user_db.session.commit()
        return user


async def get_user_manager(user_db=Depends(get_user_db)):
    yield UserManager(user_db)


backend = AuthenticationBackend(
    name="cookie",
    transport=CookieTransport(cookie_name="onair_session", cookie_max_age=SESSION_HOURS * 3600,
                              cookie_secure=COOKIE_SECURE, cookie_httponly=True, cookie_samesite="lax"),
    get_strategy=lambda: JWTStrategy(secret=SECRET, lifetime_seconds=SESSION_HOURS * 3600),
)
fastapi_users = FastAPIUsers[User, uuid.UUID](get_user_manager, [backend])
_active_user = fastapi_users.current_user(active=True)


async def current_user(user: User = Depends(_active_user)) -> User:
    """Signed-in user; with 2FA required, a session opened before the second factor was set up is not accepted
    (the user signs in again and sets it up)."""
    if REQUIRE_2FA and not user.totp_enabled:
        raise HTTPException(401, "2FA_SETUP_REQUIRED")
    return user


async def current_admin(user: User = Depends(current_user)) -> User:
    if not user.is_superuser:
        raise HTTPException(403, "administrators only")
    return user
