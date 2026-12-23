import importlib.util
import logging
import sqlite3
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import (
    IntegrityError,
    OperationalError,
    ProgrammingError,
    TimeoutError as PoolTimeoutError,
)
from sqlalchemy.pool import NullPool

import db

# The same rows are in seed_registry.sh (SQLite) and setup_db.py (PostgreSQL).
DEMO_FARM = "b7e2c0a0-3c1d-4f0a-9a11-0c5d2e6f1001"  # Demo cooperative
EAST_FARM = "a9c1e4b2-6f70-4d8e-a144-3f8b5c904004"  # East farm
NORTH_BLOCK = "c8f3d1b0-4d2e-5a1b-8b22-1d6e3f702002"  # Demo cooperative, 1000 m2
EAST_BLOCK = "d9a4e2c1-5e3f-4b6a-9c33-2e7f4a803003"  # Demo cooperative, 800 m2
WEST_BLOCK = "e0b5f3d2-6f40-4c7b-8d44-3f8a5b914004"  # East farm
GREENHOUSE = "f1c6a4e3-7051-4d8c-9e55-4a9b6c025005"  # East farm


@pytest.fixture
def conn(backend):
    # A fresh database for this test. conftest's `backend` makes it: a copy of the migrated, seeded template
    # on SQLite, a clone on PostgreSQL. It is removed after the test, so the schema is never created here.
    connection = db.get_connection()
    yield connection
    connection.close()


def new_plot(**changes) -> dict:
    # Values are exact in binary floating point, so they read back the same from SQLite REAL and PostgreSQL.
    plot = {
        "id": "plot-new", "farm_id": DEMO_FARM, "name": "Block C", "area_m2": 500.0,
        "crop_id": "tomato", "planting_date": "2026-06-01", "soil_id": "sand",
        "row_spacing_m": 1.5, "emitter_spacing_m": 0.5, "emitter_id": "dripnet-pc-1.0",
        "lat": 31.5, "lon": 34.5,
    }
    return {**plot, **changes}


class FakeDriverError(Exception):
    def __init__(self, message, sqlstate=None, sqlite_errorname=None):
        super().__init__(message)
        self.sqlstate = sqlstate
        self.sqlite_errorname = sqlite_errorname


def make_error(cls, message, sqlstate=None, sqlite_errorname=None, invalidated=False):
    exc = cls("SELECT 1", {}, FakeDriverError(message, sqlstate, sqlite_errorname))
    exc.connection_invalidated = invalidated
    return exc


def fake_pg_error(sqlstate: str, constraint_name: str):
    orig = SimpleNamespace(sqlstate=sqlstate, diag=SimpleNamespace(constraint_name=constraint_name))
    return SimpleNamespace(orig=orig)


def connection_failing_with(exc):
    def execute(*_args, **_kwargs):
        raise exc

    return SimpleNamespace(execute=execute)


# --- Round trips: what we write is what we read back ---


def test_normalize_row_converts_date_decimal_uuid():
    uid = UUID("12345678-1234-5678-1234-567812345678")
    row = {"d": date(2026, 3, 1), "n": Decimal("31.25"), "u": uid, "s": "x", "i": 3, "f": 1.5, "none": None}
    out = db.normalize_row(row)
    assert out == {"d": "2026-03-01", "n": 31.25, "u": str(uid), "s": "x", "i": 3, "f": 1.5, "none": None}
    assert isinstance(out["n"], float)


def test_farm_round_trip(conn):
    db.insert_farm(conn, "Farm-X", "North")
    assert db.get_row(conn, "farms", "Farm-X") == {"id": "Farm-X", "name": "North"}


def test_plot_round_trip(conn):
    db.insert_plot(conn, new_plot())
    assert db.get_row(conn, "plots", "plot-new") == new_plot()


def test_update_farm_name_round_trip(conn):
    db.update_farm_name(conn, DEMO_FARM, "Renamed cooperative")
    assert db.get_row(conn, "farms", DEMO_FARM)["name"] == "Renamed cooperative"


def test_update_plot_fields_changes_only_the_given_columns(conn):
    db.update_plot_fields(conn, NORTH_BLOCK, {"name": "North 2", "area_m2": 1200.0})
    plot = db.get_row(conn, "plots", NORTH_BLOCK)
    assert plot["name"] == "North 2"
    assert plot["area_m2"] == 1200.0
    assert plot["crop_id"] == "tomato"


def test_delete_farm_round_trip(conn):
    db.insert_farm(conn, "Empty-farm", "Empty")
    db.delete_farm(conn, "Empty-farm")
    assert db.get_row(conn, "farms", "Empty-farm") is None


def test_delete_plot_round_trip(conn):
    db.delete_plot(conn, NORTH_BLOCK)
    assert db.get_row(conn, "plots", NORTH_BLOCK) is None


def test_plot_photo_round_trip(conn):
    db.upsert_plot_photo(conn, NORTH_BLOCK, "photos/north.png", "image/png")
    assert db.get_plot_photo(conn, NORTH_BLOCK) == {"key": "photos/north.png", "content_type": "image/png"}


def test_second_photo_upload_replaces_the_first(conn):
    db.upsert_plot_photo(conn, NORTH_BLOCK, "photos/first.png", "image/png")
    db.upsert_plot_photo(conn, NORTH_BLOCK, "photos/second.jpg", "image/jpeg")
    assert db.get_plot_photo(conn, NORTH_BLOCK) == {"key": "photos/second.jpg", "content_type": "image/jpeg"}
    count = conn.execute(text("SELECT COUNT(*) FROM plot_photos WHERE plot_id = :p"), {"p": NORTH_BLOCK}).scalar_one()
    assert count == 1


def test_get_plot_photo_is_none_when_the_plot_has_no_photo(conn):
    assert db.get_plot_photo(conn, NORTH_BLOCK) is None


def test_deleting_a_plot_deletes_its_photo_row(conn):
    db.upsert_plot_photo(conn, NORTH_BLOCK, "photos/north.png", "image/png")
    db.delete_plot(conn, NORTH_BLOCK)
    assert db.get_plot_photo(conn, NORTH_BLOCK) is None


def test_plot_photos_table_exists_after_setup(conn):
    assert db.has_plot_photos_table(conn) is True


def test_get_row_returns_none_for_an_unknown_id(conn):
    assert db.get_row(conn, "plots", "no-such-plot") is None


def test_get_row_matches_the_id_exactly(conn):
    db.insert_farm(conn, "Farm-A", "Alpha")
    assert db.get_row(conn, "farms", "Farm-A")["name"] == "Alpha"
    assert db.get_row(conn, "farms", "farm-a") is None


def test_deleting_unknown_ids_changes_nothing(conn):
    db.delete_farm(conn, "no-such-farm")
    db.delete_plot(conn, "no-such-plot")
    assert db.count_plots(conn, DEMO_FARM) == 2


# --- Constraints: bad references, duplicates and missing values ---


@pytest.mark.parametrize("field", ["farm_id", "crop_id", "soil_id", "emitter_id"])
def test_insert_plot_with_an_unknown_reference_raises_foreign_key_violation(conn, field):
    with pytest.raises(db.ForeignKeyViolation):
        db.insert_plot(conn, new_plot(**{field: "no-such-id"}))


def test_update_plot_to_an_unknown_crop_raises_foreign_key_violation(conn):
    with pytest.raises(db.ForeignKeyViolation):
        db.update_plot_fields(conn, NORTH_BLOCK, {"crop_id": "no-such-crop"})


def test_delete_farm_with_plots_raises_foreign_key_violation(conn):
    with pytest.raises(db.ForeignKeyViolation):
        db.delete_farm(conn, DEMO_FARM)


def test_plot_name_duplicate_in_the_same_farm_raises_unique_violation(conn):
    with pytest.raises(db.UniqueViolation):
        db.insert_plot(conn, new_plot(name="North block"))


def test_renaming_a_plot_to_a_name_taken_in_its_farm_raises_unique_violation(conn):
    with pytest.raises(db.UniqueViolation):
        db.update_plot_fields(conn, NORTH_BLOCK, {"name": "East block"})


def test_the_same_plot_name_on_another_farm_is_allowed(conn):
    db.insert_plot(conn, new_plot(farm_id=EAST_FARM, name="North block"))
    assert db.get_row(conn, "plots", "plot-new")["farm_id"] == EAST_FARM


def test_duplicate_plot_id_raises_integrity_error_not_unique_violation(conn):
    with pytest.raises(IntegrityError):
        db.insert_plot(conn, new_plot(id=NORTH_BLOCK))


def test_duplicate_farm_id_raises_integrity_error_not_unique_violation(conn):
    with pytest.raises(IntegrityError):
        db.insert_farm(conn, DEMO_FARM, "Another name")


def test_the_database_allows_two_farms_with_the_same_name(conn):
    # No UNIQUE on farms.name in the schema: farm_name_taken() is the only guard.
    db.insert_farm(conn, "copy-farm", "Demo cooperative")
    assert db.get_row(conn, "farms", "copy-farm")["name"] == "Demo cooperative"


def test_insert_farm_without_a_name_raises_integrity_error(conn):
    with pytest.raises(IntegrityError):
        db.insert_farm(conn, "no-name", None)


@pytest.mark.parametrize("field", ["name", "area_m2", "planting_date", "emitter_id", "lat"])
def test_insert_plot_with_a_missing_required_field_raises_integrity_error(conn, field):
    with pytest.raises(IntegrityError):
        db.insert_plot(conn, new_plot(**{field: None}))


# --- Name checks and filters: exact match, mixed-case names and ids ---


def test_farm_name_taken_is_true_for_an_existing_name(conn):
    assert db.farm_name_taken(conn, "Demo cooperative") is True


def test_farm_name_taken_is_case_sensitive(conn):
    # Exact match on both databases. The spec does not say names are case-insensitive: see judgment log.
    assert db.farm_name_taken(conn, "demo COOPERATIVE") is False


def test_farm_name_taken_ignores_the_farm_being_renamed(conn):
    assert db.farm_name_taken(conn, "Demo cooperative", exclude_id=DEMO_FARM) is False


def test_farm_name_taken_sees_another_farm_with_the_same_name(conn):
    db.insert_farm(conn, "copy-farm", "Demo cooperative")
    assert db.farm_name_taken(conn, "Demo cooperative", exclude_id=DEMO_FARM) is True


def test_farm_name_taken_excludes_only_the_exact_id(conn):
    db.insert_farm(conn, "Farm-A", "Alpha")
    assert db.farm_name_taken(conn, "Alpha", exclude_id="farm-a") is True
    assert db.farm_name_taken(conn, "Alpha", exclude_id="Farm-A") is False


def test_plot_name_taken_is_checked_per_farm(conn):
    assert db.plot_name_taken(conn, DEMO_FARM, "East block") is True
    assert db.plot_name_taken(conn, EAST_FARM, "East block") is False


def test_plot_name_taken_is_case_sensitive(conn):
    assert db.plot_name_taken(conn, DEMO_FARM, "north BLOCK") is False


def test_plot_name_taken_ignores_the_plot_being_renamed(conn):
    assert db.plot_name_taken(conn, DEMO_FARM, "North block", exclude_id=NORTH_BLOCK) is False
    assert db.plot_name_taken(conn, DEMO_FARM, "North block", exclude_id=EAST_BLOCK) is True


def test_select_plots_filters_by_farm_id_exactly(conn):
    db.insert_farm(conn, "Farm-Mixed", "Mixed")
    db.insert_plot(conn, new_plot(id="Plot-Mixed", farm_id="Farm-Mixed", name="Only plot"))
    assert [p["id"] for p in db.select_plots(conn, "Farm-Mixed")] == ["Plot-Mixed"]
    assert db.select_plots(conn, "farm-mixed") == []


def test_select_plots_without_a_farm_returns_every_plot_in_id_order(conn):
    # The four seeded ids are lowercase hex, so every collation puts them in this order.
    ids = [p["id"] for p in db.select_plots(conn, None)]
    assert ids == [NORTH_BLOCK, EAST_BLOCK, WEST_BLOCK, GREENHOUSE]


def test_select_plots_is_ordered_by_id(conn):
    # The ids differ in their first letter, so SQLite's byte order and PostgreSQL's locale order agree.
    db.insert_farm(conn, "Order-farm", "Order")
    for plot_id in ("cherry-plot", "Apple-plot", "banana-plot"):  # inserted out of order
        db.insert_plot(conn, new_plot(id=plot_id, farm_id="Order-farm", name=f"Block {plot_id}"))
    ids = [p["id"] for p in db.select_plots(conn, "Order-farm")]
    assert ids == ["Apple-plot", "banana-plot", "cherry-plot"]


def test_list_rows_is_ordered_by_id(conn):
    db.insert_farm(conn, "Farm-B", "Second")
    db.insert_farm(conn, "Farm-A", "First")
    ids = [row["id"] for row in db.list_rows(conn, "farms")]
    assert ids.index("Farm-A") < ids.index("Farm-B")


def test_count_and_sum_of_plot_area_for_a_farm(conn):
    assert db.count_plots(conn, DEMO_FARM) == 2
    assert db.sum_plot_area(conn, DEMO_FARM) == pytest.approx(1800.0)  # 1000 + 800


def test_count_and_sum_are_zero_for_a_farm_without_plots(conn):
    db.insert_farm(conn, "Empty-farm", "Empty")
    assert db.count_plots(conn, "Empty-farm") == 0
    assert db.sum_plot_area(conn, "Empty-farm") == 0


# --- Engine setup (db.make_engine) ---


@pytest.mark.sqlite_only
def test_sqlite_connections_enforce_foreign_keys(conn):
    assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1


@pytest.mark.sqlite_only
def test_sqlite_engine_never_creates_a_missing_file(tmp_path):
    path = tmp_path / "missing.db"
    engine = db.make_engine(f"sqlite:///{path}")
    try:
        with pytest.raises(OperationalError) as info:
            engine.connect()
    finally:
        engine.dispose()
    assert info.value.orig.sqlite_errorname == "SQLITE_CANTOPEN"
    assert not path.exists()


def test_postgresql_url_gets_a_pooled_engine():
    # Only builds the engine: nothing connects, so no server is needed.
    engine = db.make_engine("postgresql+psycopg://registry_app:unused@127.0.0.1:5432/registry")
    try:
        assert not isinstance(engine.pool, NullPool)
    finally:
        engine.dispose()


def test_loading_db_again_does_not_add_a_second_log_handler():
    # db.py adds its handler only if the logger has none. Load a second copy under the same name,
    # without registering it in sys.modules, and check that no handler was added. (pytest adds its own
    # handlers to this logger, so compare the list with what was there before, not with a fixed count.)
    logger = logging.getLogger("db")
    before = list(logger.handlers)
    spec = importlib.util.spec_from_file_location("db", db.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert logger.handlers == before


# --- Error translation (db._translate) ---


def test_translate_postgres_plot_name_constraint_is_unique_violation():
    assert isinstance(db._translate(fake_pg_error("23505", "plots_farm_id_name_key")), db.UniqueViolation)


def test_translate_postgres_other_unique_constraint_is_not_translated():
    assert db._translate(fake_pg_error("23505", "plots_pkey")) is None


def test_translate_postgres_foreign_key_is_foreign_key_violation():
    assert isinstance(db._translate(fake_pg_error("23503", "plots_crop_id_fkey")), db.ForeignKeyViolation)


def test_translate_sqlite_foreign_key_message_is_foreign_key_violation():
    assert isinstance(
        db._translate(SimpleNamespace(orig=Exception("FOREIGN KEY constraint failed"))), db.ForeignKeyViolation
    )


def test_translate_other_errors_are_not_translated():
    assert db._translate(SimpleNamespace(orig=Exception("NOT NULL constraint failed: farms.name"))) is None


# --- Temporary failure or bug? (db.is_temporarily_unavailable) ---

RETRYABLE_ERRORS = {
    "pool_exhausted": PoolTimeoutError("QueuePool limit reached"),
    "connection_invalidated": make_error(OperationalError, "server closed the connection", invalidated=True),
    "sqlite_cantopen": make_error(
        OperationalError, "unable to open database file", sqlite_errorname="SQLITE_CANTOPEN"
    ),
    "sqlite_busy": make_error(OperationalError, "database is locked", sqlite_errorname="SQLITE_BUSY"),
    "sqlite_busy_extended": make_error(
        OperationalError, "database is locked", sqlite_errorname="SQLITE_BUSY_RECOVERY"
    ),
    "sqlite_locked": make_error(OperationalError, "database table is locked", sqlite_errorname="SQLITE_LOCKED"),
    "pg_connection_failure": make_error(OperationalError, "connection refused", sqlstate="08006"),
    "pg_admin_shutdown": make_error(OperationalError, "terminating connection", sqlstate="57P01"),
    "pg_too_many_connections": make_error(OperationalError, "too many clients", sqlstate="53300"),
    "pg_lock_not_available": make_error(OperationalError, "could not obtain lock", sqlstate="55P03"),
    "pg_deadlock": make_error(OperationalError, "deadlock detected", sqlstate="40P01"),
    "connect_failure_without_code": make_error(OperationalError, "connection timeout expired"),
}

NOT_RETRYABLE_ERRORS = {
    "sqlite_no_such_table": make_error(OperationalError, "no such table: farms", sqlite_errorname="SQLITE_ERROR"),
    "pg_undefined_table": make_error(ProgrammingError, 'relation "farms" does not exist', sqlstate="42P01"),
    "pg_syntax_error": make_error(ProgrammingError, 'syntax error at or near "SELEC"', sqlstate="42601"),
    "pg_bad_password": make_error(OperationalError, "password authentication failed", sqlstate="28P01"),
    "pg_unique_violation": make_error(IntegrityError, "duplicate key value", sqlstate="23505"),
    "error_without_code": make_error(ProgrammingError, "something unexpected"),
}


@pytest.mark.parametrize("exc", RETRYABLE_ERRORS.values(), ids=RETRYABLE_ERRORS.keys())
def test_temporary_failures_are_retryable(exc):
    assert db.is_temporarily_unavailable(exc) is True


@pytest.mark.parametrize("exc", NOT_RETRYABLE_ERRORS.values(), ids=NOT_RETRYABLE_ERRORS.keys())
def test_bugs_and_auth_errors_are_not_retryable(exc):
    assert db.is_temporarily_unavailable(exc) is False


# --- Schema missing or a real bug? (db.is_missing_table, db.check_farms_table) ---


def test_missing_table_is_recognised_on_postgresql():
    assert db.is_missing_table(make_error(ProgrammingError, 'relation "farms" does not exist', sqlstate="42P01")) is True


def test_missing_table_is_recognised_on_sqlite():
    assert db.is_missing_table(make_error(OperationalError, "no such table: farms", sqlite_errorname="SQLITE_ERROR")) is True


def test_other_errors_are_not_a_missing_table():
    assert db.is_missing_table(make_error(ProgrammingError, 'syntax error at or near "SELEC"', sqlstate="42601")) is False


def test_check_farms_table_passes_on_a_migrated_database(conn):
    db.check_farms_table(conn)


def test_check_farms_table_reports_a_missing_schema():
    failing = connection_failing_with(make_error(ProgrammingError, 'relation "farms" does not exist', sqlstate="42P01"))
    with pytest.raises(db.SchemaMissing):
        db.check_farms_table(failing)


def test_check_farms_table_lets_other_errors_through():
    failing = connection_failing_with(make_error(ProgrammingError, 'syntax error at or near "SELEC"', sqlstate="42601"))
    with pytest.raises(ProgrammingError):
        db.check_farms_table(failing)


@pytest.mark.sqlite_only
def test_check_farms_table_on_an_empty_sqlite_file_reports_a_missing_schema(tmp_path):
    path = tmp_path / "empty.db"
    sqlite3.connect(path).close()  # a real database file with no tables
    engine = db.make_engine(f"sqlite:///{path}")
    try:
        with engine.connect() as connection, pytest.raises(db.SchemaMissing):
            db.check_farms_table(connection)
    finally:
        engine.dispose()
