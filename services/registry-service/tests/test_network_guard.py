import socket

import pytest


def test_a_connection_outside_this_machine_is_refused():
    # The guard in conftest.py: a test that reaches the internet fails instead of going out.
    with pytest.raises(OSError, match="network is blocked"):
        socket.create_connection(("203.0.113.1", 443), timeout=1)
