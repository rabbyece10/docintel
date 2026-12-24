"""Shared fixtures. Every test gets its own database and storage folder."""

import os
import random
import sys
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ["ENVIRONMENT"] = "test"

from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db, jobs
from app.config import Settings, get_settings
from app.main import create_app
from app.models import Base
from app.pipeline import Pipeline
from evaluation.invoices import Invoice, make_invoice
from evaluation.templates import classic, draw


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Run database tests on SQLite, and on PostgreSQL too when a server is configured."""
    if "database_url" in metafunc.fixturenames:
        backends = ["sqlite"]
        if os.environ.get("TEST_POSTGRES_URL"):
            backends.append(pytest.param("postgresql", marks=pytest.mark.postgres))
        metafunc.parametrize("database_url", backends, indirect=True)


@pytest.fixture
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "postgresql":
        return os.environ["TEST_POSTGRES_URL"]
    return f"sqlite:///{(tmp_path / 'test.db').as_posix()}"


@pytest.fixture
def settings(database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    values = {
        "DATABASE_URL": database_url,
        "STORAGE_DIR": str(tmp_path / "files"),
        "EXTRACTION_MODE": "rules",
        "LLM_PROVIDER": "none",
        "QUEUE_BACKEND": "local",
        "RETRY_SECONDS": "0",
        "MAX_UPLOAD_MB": "5",
        "API_KEYS": "",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    _clear_caches()
    db.migrate()
    yield get_settings()
    if not get_settings().is_sqlite:  # The PostgreSQL database is shared, so empty it again.
        tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
        with db.get_engine().begin() as connection:
            connection.execute(text(f"TRUNCATE {tables} CASCADE"))
    db.get_engine().dispose()
    _clear_caches()


def _clear_caches() -> None:
    for cached in (
        get_settings,
        db.get_engine,
        db.get_session_factory,
        jobs.get_pipeline,
        jobs.get_queue,
    ):
        cached.cache_clear()


class InlineQueue:
    """Runs a job during the request, so tests do not have to wait."""

    def __init__(self, pipeline: Pipeline) -> None:
        self.pipeline = pipeline
        self.paused = False

    def submit(self, document_id: uuid.UUID) -> None:
        if not self.paused:
            self.pipeline.run(document_id)

    def close(self) -> None:
        pass


@pytest.fixture
def queue(settings: Settings) -> InlineQueue:
    return InlineQueue(Pipeline(db.get_session_factory(), settings))


@pytest.fixture
def client(settings: Settings, queue: InlineQueue) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[jobs.get_queue] = lambda: queue
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def rng() -> random.Random:
    return random.Random(42)


@pytest.fixture
def make_pdf(tmp_path: Path) -> Callable[..., Path]:
    def build(*invoices: Invoice, name: str = "invoice.pdf", template: Callable = classic, **options) -> Path:
        path = tmp_path / name
        draw(path, list(invoices), template, **options)
        return path

    return build


@pytest.fixture
def invoice(rng: random.Random) -> Invoice:
    return make_invoice(rng, items=3)


@pytest.fixture
def upload(client: TestClient) -> Callable[..., list[dict]]:
    def send(*paths: Path) -> list[dict]:
        files = [("files", (p.name, p.read_bytes())) for p in paths]
        response = client.post("/api/v1/documents", files=files)
        assert response.status_code == 202, response.text
        return response.json()

    return send
