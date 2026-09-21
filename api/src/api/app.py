"""
Token-issuance API: idempotently issues (see _issue) short-lived,
self-verifying JWTs bound to the requesting IP and country. Verification
happens in the Squid helpers (see ../lib). See README for the
X-Forwarded-For handling in _client_ip() and why this endpoint is public.
"""
import asyncio
import base64
import contextlib
import os
import time
from dataclasses import dataclass

import msgspec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from litestar import Litestar, Request, get
from litestar.exceptions import HTTPException
from litestar.logging import LoggingConfig
from litestar.response import Response
from sqlalchemy import delete, event, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import ConnectionPoolEntry

from lib import jwt_eddsa
from sqlalchemy.types import TEXT, INTEGER


@dataclass(frozen=True, slots=True)
class Settings:
    jwt_private_key: Ed25519PrivateKey
    ip_hash_key: bytes
    token_ttl_seconds: int
    db_path: str
    valid_countries: set[str]
    trust_x_forwarded_for: bool


def load_settings() -> Settings:
    jwt_private_key_b64 = os.environ.get("JWT_PRIVATE_KEY")
    if not jwt_private_key_b64:
        raise ValueError("JWT_PRIVATE_KEY is required")

    ip_hash_key_b64 = os.environ.get("IP_HASH_KEY")
    if not ip_hash_key_b64:
        raise ValueError("IP_HASH_KEY is required")

    valid_countries = os.environ.get("VALID_COUNTRIES")
    if not valid_countries:
        raise ValueError("VALID_COUNTRIES is required")
    valid_countries = {
        c.strip() for c in valid_countries.split(",") if c.strip()
    }

    db_path = os.environ.get("DB_PATH")
    if not db_path:
        raise ValueError("DB_PATH is required")

    token_ttl_seconds = int(os.environ.get("TOKEN_TTL_SECONDS", "600"))
    trust_x_forwarded_for = os.environ.get("TRUST_X_FORWARDED_FOR") == "1"

    return Settings(
        jwt_private_key=jwt_eddsa.load_private_key(jwt_private_key_b64),
        ip_hash_key=base64.b64decode(ip_hash_key_b64),
        token_ttl_seconds=token_ttl_seconds,
        db_path=db_path,
        valid_countries=valid_countries,
        trust_x_forwarded_for=trust_x_forwarded_for,
    )


settings = load_settings()


class Base(DeclarativeBase):
    pass


class Issuance(Base):
    """One live row per (ip_hash, country) - a still-valid request returns
    the same token instead of issuing a new one (see README, Issuance
    policy)."""

    __tablename__ = "issuance"

    ip_hash: Mapped[str] = mapped_column(TEXT, primary_key=True)
    country: Mapped[str] = mapped_column(TEXT, primary_key=True)
    token: Mapped[str] = mapped_column(TEXT)
    exp: Mapped[int] = mapped_column(INTEGER)


engine = create_async_engine(f"sqlite+aiosqlite:///{settings.db_path}")
Session = async_sessionmaker(engine, expire_on_commit=False)


@event.listens_for(engine.sync_engine, "connect")
def _set_sqlite_pragmas(
    dbapi_connection: DBAPIConnection,
    connection_record: ConnectionPoolEntry,
) -> None:
    # journal_mode is set once at setup time; these need reasserting per
    # connection instead (see README, SQLite WAL mode).
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA busy_timeout=2000")
    cursor.close()


class TokenResponse(msgspec.Struct):
    token: str
    expires_in: int


def _client_ip(request: Request) -> str | None:
    if settings.trust_x_forwarded_for:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            # LAST entry = the trusted hop; anything left of it is
            # client-controlled (see README).
            return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else None


async def _valid_existing(
    session: AsyncSession, ip_hash: str, country: str, now: int
) -> tuple[str, int] | None:
    result = await session.execute(
        select(Issuance.token, Issuance.exp)
        .where(
            Issuance.ip_hash == ip_hash,
            Issuance.country == country,
            Issuance.exp > now,
        )
    )
    row = result.first()
    if row is not None:
        return row.token, row.exp
    return None


async def _issue(session: AsyncSession, ip_hash: str, country: str, now: int) -> tuple[str, int]:
    """Returns the live (token, exp) for (ip_hash, country) - existing if
    still valid, else freshly signed via one atomic upsert (see README)."""
    existing = await _valid_existing(session, ip_hash, country, now)
    if existing is not None:
        return existing

    exp = now + settings.token_ttl_seconds
    claims = jwt_eddsa.TokenClaims(
        sub=ip_hash,
        country=country,
        iat=now,
        exp=exp,
    )
    token = jwt_eddsa.encode(claims, settings.jwt_private_key)

    stmt = (
        sqlite_insert(Issuance)
        .values(
            ip_hash=ip_hash,
            country=country,
            token=token,
            exp=exp,
        )
    )
    stmt = (
        stmt
        .on_conflict_do_update(
            index_elements=[Issuance.ip_hash, Issuance.country],
            set_={"token": stmt.excluded.token, "exp": stmt.excluded.exp},
            where=Issuance.exp <= now,
        )
        .returning(Issuance.token, Issuance.exp)
    )
    result = await session.execute(stmt)
    row = result.first()
    await session.commit()

    if row is not None:
        return row.token, row.exp

    # Lost a race: another request already refreshed this row. Re-read it.
    refreshed = await _valid_existing(session, ip_hash, country, now)
    if refreshed is None:
        raise HTTPException(status_code=503, detail="Try again")
    return refreshed


async def _purge_expired() -> None:
    while True:
        await asyncio.sleep(settings.token_ttl_seconds)
        async with Session() as session:
            await session.execute(delete(Issuance).where(Issuance.exp <= int(time.time())))
            await session.commit()


@contextlib.asynccontextmanager
async def _lifespan(app: Litestar):
    task = asyncio.create_task(_purge_expired())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@get("/tokens/{country:str}")
async def issue_token(country: str, request: Request) -> Response[TokenResponse]:
    if country not in settings.valid_countries:
        raise HTTPException(
            status_code=404,
            detail="Invalid country",
        )

    client_ip = _client_ip(request)
    if not client_ip:
        raise HTTPException(
            status_code=400,
            detail="Could not determine client IP",
        )

    now = int(time.time())
    ip_hash = jwt_eddsa.hash_ip(client_ip, settings.ip_hash_key)

    async with Session() as session:
        token, exp = await _issue(session, ip_hash, country, now)

    return Response(
        TokenResponse(token=token, expires_in=max(exp - now, 0)),
        headers={"Cache-Control": "no-store"},
    )


app = Litestar(
    route_handlers=[issue_token],
    lifespan=[_lifespan],
    logging_config=LoggingConfig(log_exceptions="always"),
)
