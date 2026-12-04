"""Exercise the new revision and diagnostic script on an isolated database."""

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import make_url, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from src.core.config.database import PostgresSettings
from src.tests.integration.factories import make_region, make_user


async def test_audit_migration_preserves_old_rows_and_dry_run(pg_url, monkeypatch):
    url = make_url(pg_url)
    maintenance = create_async_engine(
        url, isolation_level="AUTOCOMMIT", poolclass=NullPool
    )
    async with maintenance.connect() as connection:
        await connection.execute(text("CREATE DATABASE financial_history_test"))
    await maintenance.dispose()

    audit_url = url.set(database="financial_history_test")
    monkeypatch.setattr(PostgresSettings, "url", property(lambda self: str(audit_url)))
    config = Config("alembic.ini")
    await asyncio.to_thread(command.upgrade, config, "a7d3e1f09c42")
    engine = create_async_engine(audit_url, poolclass=NullPool)

    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            region = await make_region(session)
            user = await make_user(
                session, region.id, tg_id=523849724, balance=Decimal("1006")
            )
            another = await make_user(
                session, region.id, tg_id=54321, balance=Decimal("75")
            )
            await session.execute(
                text(
                    "INSERT INTO balance_transactions(user_id, kind, amount, balance_after) "
                    "VALUES (:uid, 'PRE_PUBLICATION_PURCHASE', -999, 1006), "
                    "(:other, 'ADMIN_CREDIT', 20, 75)"
                ),
                {"uid": user.id, "other": another.id},
            )
            await session.commit()

        await asyncio.to_thread(command.upgrade, config, "head")
        statements = Path("scripts/financial_audit.sql").read_text()
        statements = statements.replace(":'tg_id'", "'523849724'")
        async with engine.connect() as connection:
            rows = (
                await connection.execute(
                    text(
                        "SELECT balance_before, admin_id, description FROM balance_transactions ORDER BY id"
                    )
                )
            ).all()
            assert rows == [(Decimal("2005"), None, None), (Decimal("55"), None, None)]
            await connection.rollback()

            # Execute the entire psql script with the test parameter substituted.
            # Send through asyncpg's simple query protocol to retain the read-only BEGIN.
            raw = await connection.get_raw_connection()
            await raw.driver_connection.execute(statements)
            dry_run = next(
                sql
                for sql in statements.split(";")
                if "candidate_opening_balance" in sql
            )
            results = (await connection.execute(text(dry_run))).mappings().all()
            assert results[0]["candidate_opening_balance"] == Decimal("2005")
            assert results[0]["closing_gap"] == Decimal("0")
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM balance_transactions")
                )
                == 2
            )
            assert await connection.scalar(
                text("SELECT balance FROM users WHERE tg_id = 523849724")
            ) == Decimal("1006")
            with pytest.raises(IntegrityError):
                await connection.execute(
                    text(
                        "INSERT INTO balance_transactions(user_id, kind, amount, balance_after) "
                        "VALUES (:uid, 'ADMIN_CREDIT', 1, 1007)"
                    ),
                    {"uid": user.id},
                )
    finally:
        await engine.dispose()
