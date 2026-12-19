import multiprocessing
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from tests.e2e.runtime import run_stack


@dataclass(frozen=True)
class Stack:
    url: str
    workspace: Path
    credentials: dict[str, str] = field(repr=False)


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    url = os.getenv("LOGWARDEN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LOGWARDEN_TEST_DATABASE_URL to run the monitoring E2E tests")

    workspace = tmp_path_factory.mktemp("monitoring")
    schema = "test_e2e_" + uuid4().hex
    scoped = make_url(url).update_query_dict({"options": f"-csearch_path={schema},pg_catalog"})
    credentials = {"username": "operator", "password": secrets.token_urlsafe(24)}
    context = multiprocessing.get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    stop = context.Event()
    process = context.Process(
        target=run_stack,
        args=(scoped.render_as_string(hide_password=False), workspace, credentials, writer, stop),
    )
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        try:
            process.start()
            writer.close()
            try:
                if not reader.poll(60):
                    pytest.fail("Timed out starting the monitoring test stack")
                yield Stack(reader.recv(), workspace, credentials)
            finally:
                stop.set()
                process.join(timeout=20)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
                assert process.exitcode == 0, f"Monitoring test stack exited with {process.exitcode}"
        finally:
            with engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
    finally:
        reader.close()
        writer.close()
        engine.dispose()
