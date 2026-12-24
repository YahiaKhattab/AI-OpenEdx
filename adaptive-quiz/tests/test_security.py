"""Only Open edX can use the quiz API. The click tracker works as before."""
import asyncio
import importlib

import pytest
from fastapi.testclient import TestClient

from app import config
from app.config import BACKEND_SECRET
from app.db import sqlite
from app.main import app
from app.security import PUBLIC_PAGES, SECRET_HEADER, TRACKER_API

LMS = "http://local.openedx.io"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(sqlite, "DB_PATH", tmp_path / "analytics.db")
    asyncio.run(sqlite.init_sqlite())
    return TestClient(app)  # without "with", so nothing connects to MongoDB


def test_every_quiz_route_needs_the_secret(client):
    """Also covers routes that are added later."""
    checked = 0
    for path, operations in app.openapi()["paths"].items():
        for method in operations:
            if path.startswith(TRACKER_API):
                continue
            for headers in ({}, {SECRET_HEADER: "wrong"}, {SECRET_HEADER: ""}):
                assert client.request(method, path.replace("{", "").replace("}", ""), headers=headers).status_code == 401
            checked += 1
    assert checked > 30


@pytest.mark.parametrize("path", [
    "/", "/index.html", "/data/analytics.db", "/redoc", "//api/quiz/courses", "/api/analytics", "/api/quiz/courses?x=/tracker.js",
])
def test_nothing_else_is_served(client, path):
    assert client.get(path).status_code == 401


def test_open_edx_gets_in_with_the_secret(client):
    assert client.get("/api/events/health", headers={SECRET_HEADER: BACKEND_SECRET}).status_code == 200


@pytest.mark.parametrize("path", sorted(PUBLIC_PAGES))
def test_the_public_pages_open_without_it(client, path):
    assert client.get(path).status_code == 200


def test_the_tracker_and_its_dashboard_work_without_it(client):
    event = {"username": "sara", "session_id": "s1", "timestamp": "2099-01-01T00:00:00.000Z", "button": "#start", "action": "clicked"}
    allowed = client.options("/api/analytics/events", headers={
        "Origin": LMS, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
    assert allowed.headers["access-control-allow-origin"] == LMS
    assert client.post("/api/analytics/events", json={"events": [event]}).json() == {"inserted": 1}
    assert client.get("/api/analytics/summary").json()["unique_users"] == 1
    assert client.get("/api/analytics/events").json()["events"][0]["username"] == "sara"


def test_the_backend_does_not_start_without_a_secret(monkeypatch):
    monkeypatch.setattr("dotenv.load_dotenv", lambda *_, **__: None)
    monkeypatch.setenv("BACKEND_SECRET", "short")
    with pytest.raises(ValueError, match="BACKEND_SECRET"):
        importlib.reload(config)
    monkeypatch.setenv("BACKEND_SECRET", BACKEND_SECRET)
    importlib.reload(config)
