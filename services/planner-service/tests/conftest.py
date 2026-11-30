import socket

import pytest
import time_machine

from tests.fakes import NOW

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


@pytest.fixture(autouse=True)
def clock():
    # Frozen: generated_at is the same in every test run.
    with time_machine.travel(NOW, tick=False):
        yield


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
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


@pytest.fixture
def api():
    """api(**settings): the real app, started, on fake upstreams."""
    from tests.api import Api

    made = []

    def make(raise_server_exceptions: bool = True, **settings) -> Api:
        made.append(Api(raise_server_exceptions, **settings))
        return made[-1]

    yield make
    for item in made:
        item.close()
