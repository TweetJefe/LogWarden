import asyncio
import base64
import logging
import os
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from logwarden.auth.dependencies import get_password_service
from logwarden.db.database import settings
from logwarden.db.dependencies import get_session
from logwarden.git_integrations.models import GitConnection, GitRepository
from logwarden.main import app
from logwarden.users.dependencies import get_user_repository, get_user_service
from logwarden.users.enums import UserRole
from logwarden.users.schemas import UserCreate

pytestmark = pytest.mark.anyio
BASE = "/api/v1/git-connections"
IMPORTED = "/imported-repositories"
TOKEN = "import-test-credential"
PROJECT = {"id": 42, "visibility": "private", "full_name": "team/api", "default_branch": "main"}


@pytest.fixture
async def api(client, auth_sessions, credentials, monkeypatch):
    async def independent_session():
        async with auth_sessions() as session:
            yield session

    async def unexpected_request(self, request):
        pytest.fail("Unexpected Git provider request")

    monkeypatch.setitem(app.dependency_overrides, get_session, independent_session)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected_request)
    key = SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"))
    monkeypatch.setattr(settings, "provider_encryption_key", key)
    async with auth_sessions.begin() as session:
        db = await session.connection()
        await db.run_sync(GitConnection.__table__.create)
        await db.run_sync(GitRepository.__table__.create)
    async with auth_sessions() as session:
        service = get_user_service(get_user_repository(session), get_password_service())
        await service.create_user(UserCreate(**credentials), role=UserRole.ADMIN)
    login = await client.post("/api/v1/auth/login", json=credentials)
    client.headers["Authorization"] = "Bearer " + login.json()["access_token"]
    return client


async def connect(api, kind="github"):
    response = await api.post(BASE, json={"name": kind, "provider_type": kind})
    assert response.status_code == 201
    path = BASE + "/" + response.json()["id"]
    assert (await api.put(path + "/token", json={"token": TOKEN})).status_code == 200
    return path


async def import_one(api, path, external_id=42):
    response = await api.post(path + IMPORTED, json={"external_id": external_id})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert TOKEN not in response.text
    return response.json()


async def test_reimport_refreshes_metadata_and_preserves_identity(api, monkeypatch, caplog):
    path = await connect(api)
    caplog.set_level(logging.INFO, logger="uvicorn.error.logwarden.auth")
    renamed = PROJECT | {"full_name": "org/backend", "default_branch": None, "visibility": "public"}
    responses = iter([PROJECT, PROJECT, renamed])

    async def send(self, request):
        assert request.method == "GET" and str(request.url) == "https://api.github.com/repositories/42"
        assert request.headers["authorization"] == "Bearer " + TOKEN
        data = next(responses) | {"description": TOKEN, "clone_url": "https://ignored.invalid"}
        return httpx.Response(200, json=data)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    first = await import_one(api, path)
    assert first["status"] == "ok" and first["latency_ms"] >= 0
    saved = first["repository"]
    assert UUID(saved["id"]).version == 7 and saved["connection_id"] == path.rsplit("/", 1)[1]
    assert saved["full_path"] == "team/api" and saved["external_id"] == 42
    assert "clone_url" not in saved and "description" not in saved
    assert (await import_one(api, path))["repository"] == saved
    updated = (await import_one(api, path))["repository"]
    assert updated["id"] == saved["id"] and updated["created_at"] == saved["created_at"]
    assert updated["full_path"] == "org/backend" and updated["visibility"] == "public"
    assert updated["default_branch"] is None
    assert (await api.delete(path)).status_code == 409
    assert (await api.put(path + "/token", json={"token": None})).status_code == 200
    listing = await api.get(path + IMPORTED)
    assert listing.json()["items"] == [updated] and listing.headers["cache-control"] == "no-store"
    assert "git.repository.imported" in caplog.text and TOKEN not in caplog.text


async def test_import_scoped_to_connection_with_local_search_and_paging(api, monkeypatch):
    github = await connect(api)
    gitlab = await connect(api, "gitlab")

    async def send(self, request):
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=PROJECT)
        assert request.headers["private-token"] == TOKEN
        key = int(request.url.path.rsplit("/", 1)[1])
        assert str(request.url) == f"https://gitlab.com/api/v4/projects/{key}"
        return httpx.Response(200, json={
            "id": key, "path_with_namespace": "group/nested/" + {42: "a_b", 43: "axb"}[key], "visibility": "internal",
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    first = (await import_one(api, github))["repository"]
    second = (await import_one(api, gitlab))["repository"]
    third = (await import_one(api, gitlab, 43))["repository"]
    assert first["id"] != second["id"]
    assert (await api.patch(gitlab, json={"is_enabled": False})).status_code == 200
    for page, item in enumerate((second, third), start=1):
        params = {"search": "NESTED", "page": page, "per_page": 1}
        result = await api.get(gitlab + IMPORTED, params=params)
        assert result.json() == {"items": [item], "page": page, "per_page": 1, "has_more": page == 1}
    filtered = await api.get(gitlab + IMPORTED, params={"search": "_"})
    assert filtered.json()["items"] == [second]
    assert (await api.get(github + IMPORTED)).json()["items"] == [first]


async def test_import_rejects_untrusted_metadata_and_invalid_ids(api, monkeypatch):
    path = await connect(api)
    for payload in [
        {}, {"external_id": True}, {"external_id": 0}, {"external_id": 2**63}, {"external_id": "42"},
        {"external_id": 42, "full_path": "team/forged"}, {"external_id": 42, "token": TOKEN},
    ]:
        response = await api.post(path + IMPORTED, json=payload)
        assert response.status_code == 422 and TOKEN not in response.text
    unknown = f"{BASE}/{uuid4()}{IMPORTED}"
    assert (await api.get(unknown)).status_code == 404
    assert (await api.post(unknown, json={"external_id": 42})).status_code == 404
    assert (await api.get(path + IMPORTED, params={"per_page": 101})).status_code == 422
    monkeypatch.setattr(settings, "provider_encryption_key", None)
    assert (await api.post(path + IMPORTED, json={"external_id": 42})).status_code == 503
    await api.put(path + "/token", json={"token": None})
    assert (await import_one(api, path))["status"] == "missing_token"
    await api.patch(path, json={"is_enabled": False})
    assert (await import_one(api, path))["status"] == "disabled"
    assert (await api.get(path + IMPORTED)).json()["items"] == []


async def test_failed_import_never_replaces_saved_metadata(api, monkeypatch, caplog):
    path = await connect(api)
    caplog.set_level(logging.INFO, logger="uvicorn.error.logwarden.auth")
    responses = iter([
        httpx.Response(200, json=PROJECT), httpx.Response(429, json={"message": TOKEN}),
        httpx.Response(404), httpx.Response(200, json=PROJECT | {"id": 43}),
    ])

    async def send(self, request):
        return next(responses)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    saved = (await import_one(api, path))["repository"]
    for status in ("rate_limited", "not_found", "invalid_response"):
        result = await import_one(api, path)
        assert result["status"] == status and result["repository"] is None
    assert (await api.get(path + IMPORTED)).json()["items"] == [saved]
    assert caplog.text.count("git.repository.import_failed") == 3 and TOKEN not in caplog.text


async def test_concurrent_imports_share_one_local_id(api, monkeypatch):
    path = await connect(api)
    barrier = asyncio.Barrier(2)

    async def send(self, request):
        await barrier.wait()
        return httpx.Response(200, json=PROJECT)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    async with asyncio.timeout(10):
        first, second = await asyncio.gather(import_one(api, path), import_one(api, path))
    assert first["repository"] == second["repository"]
    assert (await api.get(path + IMPORTED)).json()["items"] == [first["repository"]]


async def test_rotation_during_lookup_blocks_stale_import(api, monkeypatch):
    path = await connect(api)

    async def send(self, request):
        rotated = await api.put(path + "/token", json={"token": TOKEN + "-new"})
        assert rotated.status_code == 200
        return httpx.Response(200, json=PROJECT)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    async with asyncio.timeout(10):
        response = await api.post(path + IMPORTED, json={"external_id": 42})
    assert response.status_code == 409 and TOKEN not in response.text
    assert (await api.get(path + IMPORTED)).json()["items"] == []


async def test_late_response_cannot_undo_a_concurrent_rename(api, monkeypatch):
    path = await connect(api)
    requests = 0

    async def send(self, request):
        nonlocal requests
        requests += 1
        if requests == 1:
            newer = await import_one(api, path)
            assert newer["repository"]["full_path"] == "team/renamed"
            return httpx.Response(200, json=PROJECT)
        return httpx.Response(200, json=PROJECT | {"full_name": "team/renamed"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    async with asyncio.timeout(10):
        response = await api.post(path + IMPORTED, json={"external_id": 42})
    listing = (await api.get(path + IMPORTED)).json()
    assert [row["full_path"] for row in listing["items"]] == ["team/renamed"]
    assert response.status_code == 409
