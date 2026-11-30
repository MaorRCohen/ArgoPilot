"""PostgreSQL: a test clone is made from the template even while another session is open on the template."""

import os

import pytest
from sqlalchemy import create_engine, text

from config import get_settings
from tests import pg_clones


@pytest.mark.postgres_only
def test_a_clone_is_made_while_another_session_is_open_on_the_template(pg_template):
    owner = get_settings().test_database_url.get_secret_value()
    holder = create_engine(pg_clones.database_url(owner, pg_template))
    held = holder.connect()  # an open session on the template, like a stray connection
    held.execute(text("SELECT 1"))
    clone = pg_clones.new_clone_name(pg_clones.worker_name(os.environ))
    checker = create_engine(pg_clones.database_url(owner, clone))
    try:
        with pg_clones.admin_engine(owner).connect() as conn:
            pg_clones.create_clone(conn, pg_template, clone)
        with checker.connect() as check:
            assert check.execute(text("SELECT COUNT(*) FROM farms")).scalar_one() == 2
            assert check.execute(text("SELECT COUNT(*) FROM plots")).scalar_one() == 4
    finally:
        held.invalidate()  # the clone step ended this session; nothing more is sent on it
        holder.dispose()
        checker.dispose()
        with pg_clones.admin_engine(owner).connect() as conn:
            pg_clones.drop_database(conn, clone)
