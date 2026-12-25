"""Shared fixtures. Integration tests use the real Supabase project from .env and clean up their own users."""
import logging
import os

import pytest

# Tests must not depend on the time of day: only the dataset's is_open flag closes a restaurant (as deployed).
os.environ["ENFORCE_HOURS"] = "0"
from fastapi.testclient import TestClient

logging.disable(logging.CRITICAL)

from app.core.db import db  # noqa: E402
from app.core.security import now  # noqa: E402
from app.main import app  # noqa: E402

MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


@pytest.fixture(scope="session")
def client():
    started = now().isoformat()
    with TestClient(app, base_url="https://testserver") as c:
        yield c
    # Every eval user created during the run is removed again (cascades to carts, orders, tokens).
    ids = [u["id"] for u in db.table("users").select("id").eq("is_eval", True).gte("created_at", started).execute().data]
    if ids:
        db.table("users").delete().in_("id", ids).execute()


@pytest.fixture
def user(client):
    """Factory: a fresh eval user. Returns (headers, token)."""
    def make(**profile):
        body = {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500, **profile}
        token = client.post("/api/eval/token", json=body).json()["token"]
        return {"Authorization": f"Bearer {token}"}, token
    return make


@pytest.fixture
def mcp_call(client):
    """Calls one MCP tool over /mcp like a real client. Returns the JSON-RPC result."""
    def call(token, name, args=None):
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}}
        return client.post("/mcp", headers=headers, json=body).json()["result"]
    return call
