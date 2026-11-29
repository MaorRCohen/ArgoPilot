"""PostgreSQL test databases: one template per xdist worker, one clone per test.

Every name that is created or dropped must match TEST_NAME, so these helpers can never touch the database
named by DATABASE_URL (the real one) or any other database. The admin connection goes to the `postgres`
maintenance database, because a database cannot be cloned or dropped while it is the one connected to.
"""

import re
import secrets

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from tests.pg_guard import assert_safe_to_wipe

TEST_NAME = re.compile(r"registry_(test|tmpl)_[a-z0-9_]+")


def checked(name: str) -> str:
    if not TEST_NAME.fullmatch(name):
        raise RuntimeError(f"Refusing to touch database {name!r}: test databases are named registry_test_* or registry_tmpl_*")
    return name


def worker_name(environ: dict) -> str:
    # pytest-xdist sets PYTEST_XDIST_WORKER in each worker ("gw0", "gw1", ...); a single run has no worker.
    return environ.get("PYTEST_XDIST_WORKER", "main")


def admin_engine(test_url: str) -> Engine:
    # Same host, port and user as the owner's test URL, on the maintenance database. AUTOCOMMIT: CREATE DATABASE
    # cannot run inside a transaction.
    assert_safe_to_wipe(test_url)
    url = make_url(test_url).set(database="postgres")
    return create_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)


def database_url(base_url: str, name: str) -> str:
    return make_url(base_url).set(database=checked(name)).render_as_string(hide_password=False)


def terminate_sessions(conn, name: str) -> None:
    # A template cannot be cloned while another session is open on it; a database cannot be dropped the same way.
    # Only client sessions: background workers (autovacuum) belong to the superuser and cannot be terminated by
    # the owner. PostgreSQL itself signals them when CREATE DATABASE or DROP DATABASE needs them gone.
    conn.execute(
        text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
             "WHERE datname = :name AND pid <> pg_backend_pid() AND backend_type = 'client backend'"),
        {"name": checked(name)},
    )


def create_empty(conn, name: str) -> None:
    conn.execute(text(f'CREATE DATABASE "{checked(name)}"'))


def create_clone(conn, template: str, name: str) -> None:
    terminate_sessions(conn, template)
    conn.execute(text(f'CREATE DATABASE "{checked(name)}" TEMPLATE "{checked(template)}"'))


def drop_database(conn, name: str) -> None:
    terminate_sessions(conn, name)
    conn.execute(text(f'DROP DATABASE IF EXISTS "{checked(name)}"'))


def leftover_names(conn) -> list[str]:
    # Databases from a run that crashed before its teardown.
    names = conn.execute(text("SELECT datname FROM pg_database WHERE datname ~ '^registry_(test|tmpl)_'")).scalars()
    return [name for name in names if TEST_NAME.fullmatch(name)]


def new_clone_name(worker: str) -> str:
    return checked(f"registry_test_{worker}_{secrets.token_hex(4)}")
