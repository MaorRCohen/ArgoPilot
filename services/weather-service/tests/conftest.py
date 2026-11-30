import socket

import pytest
import time_machine

from tests.fakes import NOW

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


@pytest.fixture(autouse=True)
def clock():
    # Frozen: time moves only when a test says so, with clock.shift(seconds).
    with time_machine.travel(NOW, tick=False) as traveller:
        yield traveller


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
def harness(waits, monkeypatch):
    """harness(**settings): a ForecastService on a fake provider.

    Retry waits never really wait, and they are 0 seconds long, so a failed fetch takes no fake time.
    """
    import provider
    from tests.harness import Harness

    monkeypatch.setattr(provider, "jitter", lambda upper: 0)
    made = []

    def make(**settings) -> Harness:
        made.append(Harness(**settings))
        return made[-1]

    yield make
    for item in made:
        item.close()


@pytest.fixture
def api(waits, monkeypatch):
    """api(**settings): the real app, started, on a fake provider. Retry waits are 0 s and never wait."""
    import provider
    from tests.api import Api

    monkeypatch.setattr(provider, "jitter", lambda upper: 0)
    made = []

    def make(raise_server_exceptions: bool = True, **settings) -> Api:
        made.append(Api(raise_server_exceptions, **settings))
        return made[-1]

    yield make
    for item in made:
        item.close()


@pytest.fixture
def waits(monkeypatch, clock) -> list[float]:
    """Retry waits do not really wait: each one is recorded and moves the fake clock."""
    import provider

    recorded: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        recorded.append(seconds)
        clock.shift(seconds)

    monkeypatch.setattr(provider, "sleep", fake_sleep)
    return recorded
