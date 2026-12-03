import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from rah import db, gateway
from rah.client import Client
from test_docker import client


def test_salted_password_hash():
    first = db.password_hash("test password longer than twelve")
    salt = bytes.fromhex(first.split(":")[0])
    assert db.password_hash("test password longer than twelve", salt) == first
    assert db.password_hash("test password longer than twelve") != first
    assert db.password_hash("wrong", salt) != first


def test_offline_gateway_keeps_static_tokens_and_validates_credentials(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("CLIENT_TOKENS", "offline-test-token")
    client = TestClient(gateway.app, headers={"X-Schema-Version": "0"})
    assert client.post("/v0/auth/register", json={"username": "abc", "password": "short"}).status_code == 400
    credentials = {"username": "abc", "password": "a sufficiently long password"}
    assert client.post("/v0/auth/login", json=credentials).status_code == 503
    assert client.get("/v0/auth/me").status_code == 401
    assert client.get("/v0/auth/me", headers={"Authorization": "Bearer offline-test-token"}).json()["auth"] == "static"


@pytest.mark.docker
def test_accounts_revocation_and_session_ownership(client):
    origin = str(client.http.base_url)
    left, right = Client(origin, ""), Client(origin, "")
    try:
        password = "test password " + uuid.uuid4().hex
        for account in (left, right):
            username = "tester-" + uuid.uuid4().hex
            assert account.register(username, password)["username"] == username
            with pytest.raises(httpx.HTTPStatusError) as invalid:
                account.login(username, password + "x")
            assert invalid.value.response.status_code == 401
            account.login(username, password)
            assert account.request("GET", "/v0/auth/me")["username"] == username
        sid = left.provision()
        try:
            with pytest.raises(httpx.HTTPStatusError) as forbidden:
                right.request("GET", f"/v0/sessions/{sid}/trace")
            assert forbidden.value.response.status_code == 404
        finally:
            left.release(sid)
        assert left.logout()["status"] == "revoked"
        with pytest.raises(httpx.HTTPStatusError) as revoked:
            left.connect()
        assert revoked.value.response.status_code == 401
    finally:
        left.close()
        right.close()
