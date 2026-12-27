import asyncio
import gc
import os
import sys
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from logwarden.audit.models import AuditEvent
from logwarden.auth.models import AuthSession, LoginWindow
from logwarden.users.models import User


@pytest.fixture
def anyio_backend():
    # Psycopg needs a selector event loop on Windows.
    if sys.platform == "win32":
        return "asyncio", {"loop_factory": asyncio.SelectorEventLoop}
    return "asyncio"


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    url = os.getenv("LOGWARDEN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LOGWARDEN_TEST_DATABASE_URL to run the PostgreSQL user tests")

    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            # Closing the connection rolls back the private schema and all its data.
            schema = "test_users_" + uuid4().hex
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            await conn.execute(text(f"SET LOCAL search_path TO {schema}, pg_catalog"))
            await conn.run_sync(User.__table__.create)
            await conn.run_sync(AuthSession.__table__.create)
            await conn.run_sync(LoginWindow.__table__.create)
            await conn.run_sync(AuditEvent.__table__.create)
            async with AsyncSession(
                bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False,
            ) as session:
                yield session
    finally:
        await engine.dispose()


@pytest.fixture
def desktop_root():
    import tkinter as tk

    gc.collect()
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable: {exc}")
    root.withdraw()
    yield root
    gc.collect()
