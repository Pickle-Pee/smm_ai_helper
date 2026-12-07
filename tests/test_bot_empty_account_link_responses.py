import asyncio

import httpx
import pytest

from bot import backend


@pytest.mark.parametrize("method,path", [
    ("POST", "/internal/identity/account-link-prove"),
    ("DELETE", "/internal/identity/linked-web-brand-selection"),
])
def test_private_account_actions_accept_declared_no_content(monkeypatch, method, path):
    original_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(204))
    monkeypatch.setattr(backend.httpx, "AsyncClient", lambda **kwargs: original_client(transport=transport, **kwargs))
    assert asyncio.run(backend.request(method, path, 123)) is None
