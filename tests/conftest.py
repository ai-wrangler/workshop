"""Test setup: a fresh database (DATABASE_URL), the app started once, tables emptied before each test."""
import json
import os

os.environ.setdefault("WORKSHOP_TESTING", "1")
os.environ.setdefault("PUBLIC_URL", "http://localhost")
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATA_DIR", "/tmp/workshop-test-data")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

URL = os.environ.get("DATABASE_URL", "")
if "test" not in URL:
    pytest.exit("Tests empty the database. Point DATABASE_URL at a database whose name contains 'test'.", returncode=2)

PASSWORD = "correct horse battery"


@pytest.fixture(scope="session")
def app_client():
    from app.main import app
    with TestClient(app, base_url="http://localhost") as c:
        yield c


@pytest.fixture(autouse=True)
def clean(app_client):
    from app import db
    with db.tx() as cur:
        tables = [r["tablename"] for r in cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'schema_migrations'").fetchall()]
        cur.execute("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE")
    from app import auth
    auth.set_password(PASSWORD)
    yield


@pytest.fixture
def anon(app_client):
    from app.main import app
    return TestClient(app, base_url="http://localhost", follow_redirects=False)


@pytest.fixture
def client(app_client):
    from app.main import app
    c = TestClient(app, base_url="http://localhost", follow_redirects=False)
    r = c.post("/login", data={"password": PASSWORD, "next": "/items"})
    assert r.status_code == 303, r.text
    return c


@pytest.fixture
def key():
    from app import auth
    return auth.create_key("tests")[1]


def mcp_call(c, method, params, token=None, expect=200):
    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, headers=headers)
    assert r.status_code == expect, r.text
    return r.json()["result"] if expect == 200 else r


def tool(c, token, tool_name, **args):
    res = mcp_call(c, "tools/call", {"name": tool_name, "arguments": args}, token)
    assert not res.get("isError"), res
    return json.loads(res["content"][0]["text"])
