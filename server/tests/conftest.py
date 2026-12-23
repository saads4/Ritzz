"""Shared fixtures: a throwaway database and workspace tree per test run."""
import os
import shutil
import tempfile
import uuid

import pytest

# Point the service at scratch storage before anything imports the settings.
_TEMP_DIR = tempfile.mkdtemp(prefix="ritzz-tests-")
os.environ["RITZZ_DATA_DIR"] = _TEMP_DIR
os.environ["RITZZ_DATABASE_URL"] = f"sqlite:///{_TEMP_DIR}/test.db".replace("\\", "/")
os.environ["RITZZ_SECRET_KEY"] = "test-only-signing-key-not-for-real-use-32b"

from fastapi.testclient import TestClient  # noqa: E402

from server.db import init_database  # noqa: E402
from server.main import app  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _database():
    """Create the schema once, and clean the scratch directory afterwards."""
    init_database()
    yield
    shutil.rmtree(_TEMP_DIR, ignore_errors=True)


@pytest.fixture()
def client():
    """A client whose lifespan has run, so the hub has its event loop."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def make_user(client):
    """Register a user and return their details plus an auth header."""

    def _make(name: str):
        # The database outlives a single test, so each address must be unique.
        email = f"{name.lower()}-{uuid.uuid4().hex[:8]}@example.com"
        response = client.post(
            "/api/auth/signup",
            json={"email": email, "name": name, "password": "a-good-password"},
        )
        assert response.status_code == 201, response.text
        token = client.cookies.get("ritzz_session")
        client.cookies.clear()
        return {
            "id": response.json()["id"],
            "email": email,
            "name": name,
            "headers": {"Authorization": f"Bearer {token}"},
            "token": token,
        }

    return _make
