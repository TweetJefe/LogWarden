import httpx
import pytest

from tests.agents.provider import completion


@pytest.fixture
def transport(monkeypatch):
    requests = []
    replies = []

    async def send(self, request):
        requests.append(request)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return httpx.Response(reply, json={"error": {"message": "private provider data"}},
                                  headers={"Retry-After": "0.001"})
        return completion(request, reply)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return requests, replies
