import base64
import json
import logging
import os
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from logwarden.db.database import settings
from logwarden.db.dependencies import get_session
from logwarden.git_integrations.models import GitConnection, GitRepository
from logwarden.main import app

pytestmark = pytest.mark.anyio
BASE = "/api/v1/git-connections"
GITHUB = {"name": "Team", "provider_type": "github"}
GITLAB = {"name": "Company", "provider_type": "gitlab", "base_url": "https://git.example.org:8443/gitlab/"}
TOKEN = "test-git-credential"


@pytest.fixture
async def api(client, admin_headers, session, monkeypatch):
    async with session.begin():
        connection = await session.connection()
        await connection.run_sync(GitConnection.__table__.create)
        await connection.run_sync(GitRepository.__table__.create)

    sessions = async_sessionmaker(session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False)

    async def request_session():
        async with sessions() as scoped:
            yield scoped

    async def unexpected_request(self, request):
        pytest.fail("Unexpected Git provider request")

    key = SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"))
    monkeypatch.setattr(settings, "provider_encryption_key", key)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected_request)
    monkeypatch.setitem(app.dependency_overrides, get_session, request_session)
    client.headers.update(admin_headers)
    return client


async def create(api, body=GITHUB):
    response = await api.post(BASE, json=body)
    assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
    assert not response.json()["has_token"]
    return BASE + "/" + response.json()["id"]


async def test_manage_git_connection(api, caplog, user):
    caplog.set_level(logging.INFO, logger="uvicorn.error.logwarden.auth")
    path = await create(api)
    result = (await api.get(path)).json()
    assert result["base_url"] == "https://github.com" and result["is_enabled"]
    assert (await api.post(path + "/test")).json() == {"status": "missing_token", "account": None, "latency_ms": None}

    saved = await api.put(path + "/token", json={"token": TOKEN})
    assert saved.status_code == 200 and saved.json()["has_token"]
    updated = await api.patch(path, json={"name": "  Renamed ", "is_enabled": False})
    assert updated.json()["name"] == "Renamed" and updated.json()["has_token"]
    assert (await api.post(path + "/test")).json()["status"] == "disabled"
    listing = await api.get(BASE)
    detail = await api.get(path)
    assert listing.json() == [detail.json()] == [updated.json()]
    for response in (saved, updated, detail, listing):
        assert response.headers["cache-control"] == "no-store"
        assert TOKEN not in response.text and '"token"' not in response.text and "encrypted_token" not in response.text

    cleared = await api.put(path + "/token", json={"token": None})
    assert not cleared.json()["has_token"]
    deleted = await api.delete(path)
    assert deleted.status_code == 204 and not deleted.content and deleted.headers["cache-control"] == "no-store"
    assert (await api.get(BASE)).json() == []
    assert TOKEN not in caplog.text
    events = [json.loads(row.message) for row in caplog.records if row.name == "uvicorn.error.logwarden.auth"]
    changes = [event for event in events if event["event"].startswith("git.")]
    assert [event["event"] for event in changes] == [
        "git.connection.created", "git.token.updated", "git.connection.updated",
        "git.token.cleared", "git.connection.deleted",
    ]
    assert all(event["git_connection_id"] == result["id"] and event["user_id"] == str(user.id) for event in changes)


async def test_filter_and_page_git_connections(api):
    await create(api)
    await create(api, GITLAB | {"is_enabled": False})
    await create(api, GITHUB | {"name": "Billing"})
    filtered = await api.get(BASE, params={"provider_type": "github", "offset": 1, "limit": 1})
    assert [item["name"] for item in filtered.json()] == ["Team"]
    disabled = await api.get(BASE, params={"is_enabled": False})
    assert [item["base_url"] for item in disabled.json()] == [GITLAB["base_url"].rstrip("/")]
    for params in ({"limit": 101}, {"offset": -1}, {"unknown": "value"}):
        assert (await api.get(BASE, params=params)).status_code == 422


async def test_conflicts_keep_connection_and_repository(api, session):
    path = await create(api)
    other = await create(api, GITLAB)
    assert (await api.post(BASE, json=GITLAB | {"name": " team "})).status_code == 409
    assert (await api.patch(other, json={"name": "TEAM", "is_enabled": False})).status_code == 409
    assert (await api.get(other)).json()["is_enabled"]
    async with session.begin():
        session.add(GitRepository(
            connection_id=UUID(path.rsplit("/", 1)[1]), external_id=77, full_path="team/app", visibility="private",
        ))
    response = await api.delete(path)
    assert response.status_code == 409 and response.headers["cache-control"] == "no-store"
    assert (await api.get(path)).status_code == 200


async def test_unknown_connection(api):
    path = BASE + "/" + str(uuid4())
    for method, url, data in [
        ("GET", path, None), ("PATCH", path, {"name": "new"}), ("DELETE", path, None),
        ("PUT", path + "/token", {"token": TOKEN}), ("POST", path + "/test", None),
        ("GET", path + "/repositories", None), ("GET", path + "/repositories/42", None),
    ]:
        response = await api.request(method, url, json=data)
        assert response.status_code == 404 and response.headers["cache-control"] == "no-store"
        assert TOKEN not in response.text


async def test_invalid_inputs_never_echo_secrets_or_retarget_connection(api):
    path = await create(api, GITLAB)
    for method, url, data in [
        ("POST", BASE, GITHUB | {"token": TOKEN}),
        ("POST", BASE, GITLAB | {"base_url": "https://git.example.org/?token=" + TOKEN}),
        ("PATCH", path, {"provider_type": "github"}), ("PATCH", path, {"base_url": "https://other.invalid"}),
        ("PATCH", path, {"token": TOKEN}), ("PATCH", path, {}), ("PATCH", path, {"is_enabled": None}),
        ("PUT", path + "/token", {}), ("PUT", path + "/token", {"token": " " + TOKEN}),
        ("PUT", path + "/token", {"token": {"value": TOKEN}}), ("PUT", path + "/token", {"token": TOKEN, "id": 1}),
    ]:
        response = await api.request(method, url, json=data)
        assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
        assert TOKEN not in response.text
    assert (await api.get(path)).json()["base_url"] == GITLAB["base_url"].rstrip("/")


@pytest.mark.parametrize(("body", "url", "header", "login"), [
    (GITHUB, "https://api.github.com/user", "authorization", "login"),
    (GITLAB, "https://git.example.org:8443/gitlab/api/v4/user", "private-token", "username"),
])
async def test_probe_uses_current_credentials_and_sanitizes_errors(api, monkeypatch, body, url, header, login):
    path = await create(api, body)
    requests = []

    async def send(self, request):
        assert request.method == "GET" and str(request.url) == url
        requests.append(request.headers[header])
        if len(requests) == 1:
            return httpx.Response(200, json={"id": 7, login: "alice", "email": "unused@example.org"})
        return httpx.Response(401 if len(requests) == 2 else 429, json={"message": TOKEN})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    for token, status in [(TOKEN, "ok"), (TOKEN + "-rotated", "invalid_credentials")]:
        assert (await api.put(path + "/token", json={"token": token})).status_code == 200
        response = await api.post(path + "/test")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert TOKEN not in response.text and "unused@example.org" not in response.text
        check = response.json()
        assert check["status"] == status and check["latency_ms"] >= 0
        assert check["account"] == ({"external_id": 7, "login": "alice"} if status == "ok" else None)
    limited = await api.post(path + "/test")
    assert limited.status_code == 200 and limited.json()["status"] == "rate_limited"
    assert limited.json()["account"] is None and TOKEN not in limited.text
    prefix = "Bearer " if header == "authorization" else ""
    assert requests == [prefix + TOKEN, prefix + TOKEN + "-rotated", prefix + TOKEN + "-rotated"]


async def test_unavailable_token_storage_allows_clear(api, monkeypatch):
    path = await create(api)
    assert (await api.put(path + "/token", json={"token": TOKEN})).status_code == 200
    monkeypatch.setattr(settings, "provider_encryption_key", None)
    for response in (await api.put(path + "/token", json={"token": TOKEN + "-new"}), await api.post(path + "/test")):
        assert response.status_code == 503 and response.headers["cache-control"] == "no-store"
        assert TOKEN not in response.text and "PROVIDER_ENCRYPTION_KEY" not in response.text
    assert (await api.get(path)).json()["has_token"]
    assert not (await api.put(path + "/token", json={"token": None})).json()["has_token"]


async def repository_path(api, body=GITHUB):
    path = await create(api, body)
    assert (await api.put(path + "/token", json={"token": TOKEN})).status_code == 200
    return path + "/repositories"


async def test_search_github_repositories_without_import(api, monkeypatch, session, caplog):
    path = await repository_path(api)
    caplog.set_level(logging.INFO, logger="uvicorn.error.logwarden.auth")

    async def send(self, request):
        assert request.method == "GET" and request.url.path == "/user/repos"
        assert request.headers["authorization"] == "Bearer " + TOKEN
        assert request.url.params["per_page"] == "100" and "search" not in request.url.params
        return httpx.Response(200, json=[
            {"id": 1, "full_name": "team/Docs", "visibility": "public"},
            {"id": 2, "full_name": "team/Pay", "visibility": "private"},
            {"id": 3, "full_name": "team/payments", "visibility": "private", "default_branch": "release/main",
             "description": TOKEN, "clone_url": "https://ignored.invalid"},
            {"id": 4, "full_name": "team/PAYOUT", "visibility": "internal"},
        ])

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    response = await api.get(path, params={"search": "  PAY  ", "page": 2, "per_page": 1})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["status"] == "ok" and data["latency_ms"] >= 0
    assert (data["page"], data["per_page"], data["has_more"]) == (2, 1, True)
    assert data["items"] == [{
        "external_id": 3, "full_path": "team/payments", "default_branch": "release/main", "visibility": "private",
    }]
    assert "git.repositories.listed" in caplog.text and TOKEN not in caplog.text
    async with session.begin():
        assert await session.scalar(select(GitRepository.id)) is None


async def test_search_gitlab_repositories_with_namespace_and_pagination(api, monkeypatch):
    path = await repository_path(api, GITLAB)

    async def send(self, request):
        assert str(request.url.copy_with(query=None)) == "https://git.example.org:8443/gitlab/api/v4/projects"
        assert request.headers["private-token"] == TOKEN
        params = request.url.params
        assert params["membership"] == "true" and params["search_namespaces"] == "true"
        assert params["search"] == "team + platform" and params["page"] == "1" and params["per_page"] == "25"
        return httpx.Response(200, headers={"X-Next-Page": "2"}, json=[
            {"id": 91, "path_with_namespace": "team/platform/api", "visibility": "internal", "default_branch": None},
        ])

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    response = await api.get(path, params={"search": "team + platform"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok" and data["has_more"]
    assert data["items"] == [{
        "external_id": 91, "full_path": "team/platform/api", "default_branch": None, "visibility": "internal",
    }]


@pytest.mark.parametrize(("body", "url", "field"), [
    (GITHUB, "https://api.github.com/repositories/42", "full_name"),
    (GITLAB, "https://git.example.org:8443/gitlab/api/v4/projects/42", "path_with_namespace"),
])
async def test_repository_lookup_by_provider_id(api, monkeypatch, body, url, field):
    path = await repository_path(api, body)

    async def send(self, request):
        assert request.method == "GET" and str(request.url) == url
        return httpx.Response(200, json={"id": 42, field: "team/renamed", "visibility": "private", "owner": TOKEN})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    response = await api.get(path + "/42")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["status"] == "ok" and data["latency_ms"] >= 0 and TOKEN not in response.text
    assert data["repository"] == {
        "external_id": 42, "full_path": "team/renamed", "default_branch": None, "visibility": "private",
    }


async def test_repository_discovery_rejects_bad_input_before_http(api):
    path = await repository_path(api)
    for params in (
        {"page": 0}, {"per_page": 101}, {"page": "abc"}, {"search": "  "}, {"search": "x" * 256},
        {"url": "https://other.invalid"}, {"token": TOKEN},
    ):
        response = await api.get(path, params=params)
        assert response.status_code == 422 and TOKEN not in response.text
    for value in ("0", "-1", "abc", str(2**63)):
        assert (await api.get(path + "/" + value)).status_code == 422


@pytest.mark.parametrize("suffix", ["", "/42"])
async def test_repository_discovery_requires_active_stored_token(api, monkeypatch, suffix):
    connection = await create(api)
    path = connection + "/repositories" + suffix
    assert (await api.get(path)).json()["status"] == "missing_token"
    await api.put(connection + "/token", json={"token": TOKEN})
    monkeypatch.setattr(settings, "provider_encryption_key", None)
    assert (await api.get(path)).status_code == 503
    await api.patch(connection, json={"is_enabled": False})
    response = await api.get(path)
    assert response.json()["status"] == "disabled" and response.json()["latency_ms"] is None


async def test_empty_page_is_distinct_from_provider_failures(api, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error.logwarden.auth")
    path = await repository_path(api)
    responses = iter([
        httpx.Response(200, json=[]), httpx.Response(429, json={"message": TOKEN}),
        httpx.Response(404, json={"message": TOKEN}),
        httpx.Response(200, json={"id": 43, "full_name": "team/app", "visibility": "private"}),
    ])

    async def send(self, request):
        return next(responses)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    for status in ("ok", "rate_limited"):
        response = await api.get(path)
        assert response.status_code == 200 and TOKEN not in response.text
        data = response.json()
        assert data["status"] == status and data["items"] == [] and not data["has_more"]
    for status in ("not_found", "invalid_response"):
        response = await api.get(path + "/42")
        assert response.status_code == 200 and TOKEN not in response.text
        assert response.json()["status"] == status and response.json()["repository"] is None
    assert caplog.text.count("git.repositories.listed") == 1
    assert caplog.text.count("git.repositories.list_failed") == 1
    assert caplog.text.count("git.repository.lookup_failed") == 2
    assert TOKEN not in caplog.text
