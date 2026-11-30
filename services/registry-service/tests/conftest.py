import os
import shutil
import socket
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import boto3
import pytest
import time_machine
from fastapi.testclient import TestClient
from moto import mock_aws
from moto.core import DEFAULT_ACCOUNT_ID

import config
from config import SettingsError, load_settings

# Read the real settings BEFORE the override below: the guard compares TEST_DATABASE_URL with the real
# DATABASE_URL. Nothing is connected here. Without any DATABASE_URL there is nothing to collide with.
try:
    REAL_SETTINGS = load_settings()
except SettingsError as exc:
    if "DATABASE_URL: missing" not in str(exc):
        raise
    REAL_SETTINGS = None

# Must run before `import db` / `import main`: db.py builds its engine at import. A real env var beats .env,
# so tests can never reach the real registry.db or a real Postgres through a developer's .env.
os.environ["DATABASE_URL"] = f"sqlite:///{Path(tempfile.mkdtemp(prefix='registry-test-')) / 'registry.db'}"

import db  # noqa: E402
from main import app  # noqa: E402
from setup_db import run_setup  # noqa: E402
from tests import pg_clones  # noqa: E402
from tests.pg_guard import UnsafeTestDatabase, assert_safe_to_wipe, check_test_database  # noqa: E402

# Postgres mode when TEST_DATABASE_URL is set (real environment or .env; an empty value means unset).
APP_DATABASE_URL = REAL_SETTINGS.database_url.get_secret_value() if REAL_SETTINGS is not None else None
TEST_DATABASE_URL = (
    REAL_SETTINGS.test_database_url.get_secret_value()
    if REAL_SETTINGS is not None and REAL_SETTINGS.test_database_url is not None
    else None
)
# The app's own role (registry_app) on the test database. Every test clone is reached through this URL.
TEST_APP_DATABASE_URL = (
    REAL_SETTINGS.test_app_database_url.get_secret_value()
    if REAL_SETTINGS is not None and REAL_SETTINGS.test_app_database_url is not None
    else None
)

SERVICE_DIR = Path(__file__).parent.parent
SEED_SCRIPT = SERVICE_DIR / "seed_registry.sh"

# Every test runs at this moment. It is 22:00 UTC on Nov 3: already Nov 4 in Tokyo, still Nov 3 in London.
NOW = datetime(2026, 11, 3, 22, 0, tzinfo=UTC)

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def pytest_configure(config):
    config.addinivalue_line("markers", "postgres_only: needs TEST_DATABASE_URL (a local Postgres test database)")
    if TEST_DATABASE_URL:
        try:
            check_test_database(TEST_DATABASE_URL, APP_DATABASE_URL)
        except UnsafeTestDatabase as exc:
            pytest.exit(f"Refusing to run the tests: {exc} No database was touched.", returncode=2)
        if TEST_APP_DATABASE_URL is None:
            pytest.exit(
                "Refusing to run the tests: TEST_APP_DATABASE_URL is required with TEST_DATABASE_URL "
                "(the app's own role, registry_app). No database was touched.",
                returncode=2,
            )
        try:
            check_test_database(TEST_APP_DATABASE_URL, APP_DATABASE_URL, label="TEST_APP_DATABASE_URL")
        except UnsafeTestDatabase as exc:
            pytest.exit(f"Refusing to run the tests: {exc} No database was touched.", returncode=2)


def pytest_sessionstart(session):
    # Databases left by a run that crashed. Only the controller (or a run without xdist) clears them: a worker
    # doing it would drop the template another worker is building.
    if TEST_DATABASE_URL and "PYTEST_XDIST_WORKER" not in os.environ:
        with pg_clones.admin_engine(TEST_DATABASE_URL).connect() as conn:
            for name in pg_clones.leftover_names(conn):
                pg_clones.drop_database(conn, name)


def pytest_collection_modifyitems(config, items):
    for item in items:
        if TEST_DATABASE_URL and "sqlite_only" in item.keywords:
            item.add_marker(pytest.mark.skip(reason="SQLite-only test, running in Postgres mode"))
        if not TEST_DATABASE_URL and "postgres_only" in item.keywords:
            item.add_marker(pytest.mark.skip(reason="needs TEST_DATABASE_URL"))


@pytest.fixture(autouse=True)
def no_network_and_no_aws(monkeypatch, tmp_path):
    # Fake AWS credentials and empty AWS config files: no test can reach the real bucket through ~/.aws.
    empty = tmp_path / "empty-aws-config"
    empty.write_text("")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(empty))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(empty))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")

    # A test that opens a connection or looks up a name outside this machine fails. Unix sockets stay allowed.
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def refuse_remote(sock, address):
        if sock.family == socket.AF_UNIX:
            return
        host = address[0] if isinstance(address, tuple) else address
        if host not in LOOPBACK_HOSTS:
            raise OSError(f"network is blocked in tests: {host!r}")

    def connect(sock, address):
        refuse_remote(sock, address)
        return real_connect(sock, address)

    def connect_ex(sock, address):
        refuse_remote(sock, address)
        return real_connect_ex(sock, address)

    def getaddrinfo(host, *args, **kwargs):
        if host not in LOOPBACK_HOSTS:
            raise OSError(f"network is blocked in tests: {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture(scope="session")
def template_db(tmp_path_factory) -> Path:
    # Build the seeded DB once. The seed script runs in a temp dir, never in the service dir,
    # so its "rm -f registry.db" can never touch the real database.
    work_dir = tmp_path_factory.mktemp("seed")
    shutil.copy(SEED_SCRIPT, work_dir / "seed_registry.sh")
    shutil.copytree(SERVICE_DIR / "migrations", work_dir / "migrations")  # the seed script applies them
    subprocess.run(["bash", "seed_registry.sh"], cwd=work_dir, check=True)
    return work_dir / "registry.db"


@pytest.fixture(scope="session")
def pg_template() -> str:
    # PostgreSQL: one template per xdist worker, built by setup_db.run_setup (the same migrations, grants and
    # seed rows as the real setup). Every test clones it; the template itself is never used by a test.
    template = f"registry_tmpl_{pg_clones.worker_name(os.environ)}"
    with pg_clones.admin_engine(TEST_DATABASE_URL).connect() as conn:
        pg_clones.drop_database(conn, template)  # left over from an earlier run of this worker
        pg_clones.create_empty(conn, template)
    run_setup(pg_clones.database_url(TEST_DATABASE_URL, template))
    yield template
    with pg_clones.admin_engine(TEST_DATABASE_URL).connect() as conn:
        pg_clones.drop_database(conn, template)


@pytest.fixture(autouse=True)
def frozen_clock():
    with time_machine.travel(NOW, tick=True):
        yield


@pytest.fixture
def db_path(template_db, tmp_path, monkeypatch) -> Path:
    # A fresh copy per test, and the real get_db() runs against it (mode=rw, timeout=5, foreign_keys).
    path = tmp_path / "registry.db"
    shutil.copy(template_db, path)
    monkeypatch.setattr(db, "engine", db.make_engine(f"sqlite:///{path}"))
    return path


@pytest.fixture
def backend(request, monkeypatch):
    # SQLite mode: a fresh temp DB copy (db_path). PostgreSQL mode: a clone of this worker's template, used
    # through registry_app. The clone is dropped after the test, whatever happened in it.
    if not TEST_DATABASE_URL:
        request.getfixturevalue("db_path")
        yield
        return
    template = request.getfixturevalue("pg_template")
    assert_safe_to_wipe(TEST_APP_DATABASE_URL)
    clone = pg_clones.new_clone_name(pg_clones.worker_name(os.environ))
    with pg_clones.admin_engine(TEST_DATABASE_URL).connect() as conn:
        pg_clones.create_clone(conn, template, clone)
    engine = db.make_engine(pg_clones.database_url(TEST_APP_DATABASE_URL, clone))
    monkeypatch.setattr(db, "engine", engine)
    yield
    engine.dispose()
    with pg_clones.admin_engine(TEST_DATABASE_URL).connect() as conn:
        pg_clones.drop_database(conn, clone)


@pytest.fixture
def owner_engine(backend):
    # The owner (registry_owner) on the database this test uses. The app role may not change tables (DROP TABLE
    # needs ownership), so a test that does must go through this engine. SQLite: the one engine there is.
    if not TEST_DATABASE_URL:
        yield db.engine
        return
    engine = db.make_engine(pg_clones.database_url(TEST_DATABASE_URL, db.engine.url.database))
    yield engine
    engine.dispose()


@pytest.fixture
def client(backend) -> TestClient:
    return TestClient(app)


@pytest.fixture
def client_no_reraise(db_path) -> TestClient:
    # Unhandled exceptions come back as a 500 response instead of being re-raised into the test.
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def assert_problem():
    # Checks an error response: status, problem+json content type, and the code field.
    def check(response, status: int, code: str) -> None:
        assert response.status_code == status
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["code"] == code

    return check


MOTO_BUCKET = "registry-photos-test"


@pytest.fixture
def moto_s3(monkeypatch):
    # moto's in-memory S3 for the whole test. The app's real get_s3() is used (no override). The owner is moto's
    # default account id, so ExpectedBucketOwner is sent with a valid value. The network guard above stays on.
    monkeypatch.setenv("AWS_S3_BUCKET", MOTO_BUCKET)
    monkeypatch.setenv("AWS_S3_BUCKET_OWNER", DEFAULT_ACCOUNT_ID)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setattr(config, "_settings", None)  # the next get_settings() reads these values
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=MOTO_BUCKET)
        yield
