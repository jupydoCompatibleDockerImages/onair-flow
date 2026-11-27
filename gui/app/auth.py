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
from collections import defaultdict, deque
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from fastapi_users import BaseUserManager, FastAPIUsers, InvalidPasswordException, UUIDIDMixin, schemas
from fastapi_users.authentication import AuthenticationBackend, CookieTransport, JWTStrategy
from fastapi_users_db_sqlalchemy import SQLAlchemyBaseUserTableUUID, SQLAlchemyUserDatabase
from pydantic import field_validator
from sqlalchemy import Boolean, Float, String, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

STATE = Path(os.environ.get("ONAIR_DATA", "/data")).resolve() / ".onair"
STATE.mkdir(parents=True, exist_ok=True)
SESSION_HOURS = int(os.environ.get("ONAIR_SESSION_HOURS", "12"))
COOKIE_SECURE = os.environ.get("ONAIR_COOKIE_SECURE", "false").lower() == "true"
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


engine = create_async_engine(f"sqlite+aiosqlite:///{STATE / 'users.db'}")
session_maker = async_sessionmaker(engine, expire_on_commit=False)


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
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


class UserCreate(schemas.BaseUserCreate):
    username: str
    full_name: str = ""
    note: str = ""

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
        return await super().create(user_create, safe, request)


async def get_user_manager(user_db=Depends(get_user_db)):
    yield UserManager(user_db)


backend = AuthenticationBackend(
    name="cookie",
    transport=CookieTransport(cookie_name="onair_session", cookie_max_age=SESSION_HOURS * 3600,
                              cookie_secure=COOKIE_SECURE, cookie_httponly=True, cookie_samesite="lax"),
    get_strategy=lambda: JWTStrategy(secret=SECRET, lifetime_seconds=SESSION_HOURS * 3600),
)
fastapi_users = FastAPIUsers[User, uuid.UUID](get_user_manager, [backend])
current_user = fastapi_users.current_user(active=True)
current_admin = fastapi_users.current_user(active=True, superuser=True)


class LoginLimiter:
    """At most `limit` failed logins per (ip, account) in `window` seconds."""

    def __init__(self, limit: int = 8, window: int = 900):
        self.limit, self.window = limit, window
        self.fails: dict[tuple, deque] = defaultdict(deque)

    def _key(self, request: Request, account: str):
        return (request.client.host if request.client else "?", account.lower())

    def check(self, request: Request, account: str):
        q = self.fails[self._key(request, account)]
        while q and q[0] < time.time() - self.window:
            q.popleft()
        if len(q) >= self.limit:
            raise HTTPException(429, "too many failed attempts, try again in 15 minutes")

    def failed(self, request: Request, account: str):
        self.fails[self._key(request, account)].append(time.time())


limiter = LoginLimiter()
