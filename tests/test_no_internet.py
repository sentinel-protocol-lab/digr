"""No test can reach another computer. See conftest.py::no_internet.

The places tried here are reserved for examples and belong to nobody, so even
with the guard broken these tests would reach no one.
"""

import os
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

NOBODY = "192.0.2.1"
NO_SUCH_NAME = "github.invalid"


@pytest.mark.parametrize(
    "reach_out",
    [
        lambda: socket.create_connection((NOBODY, 443), timeout=0.2),
        lambda: socket.socket().connect((NOBODY, 443)),
        lambda: socket.socket().connect_ex((NOBODY, 443)),
        lambda: socket.getaddrinfo(NO_SUCH_NAME, 443),
        lambda: socket.gethostbyname(NO_SUCH_NAME),
        lambda: socket.gethostbyname_ex(NO_SUCH_NAME),
        lambda: socket.gethostbyaddr(NOBODY),
        lambda: socket.getnameinfo((NOBODY, 443), 0),
        lambda: socket.socket(type=socket.SOCK_DGRAM).sendto(b"x", (NOBODY, 9)),
        lambda: socket.socket(type=socket.SOCK_DGRAM).sendto(b"x", 0, (NOBODY, 9)),
        lambda: urllib.request.urlopen(f"https://{NO_SUCH_NAME}/", timeout=0.2),
    ],
    ids=["connection", "connect", "connect_ex", "lookup", "old lookup", "old lookup in full",
         "name of a number", "name of an address", "sendto", "sendto with flags", "web page"],
)
def test_reaching_another_computer_is_refused_and_noted(reach_out, no_internet):
    socket.setdefaulttimeout(0.2)
    try:
        with pytest.raises(OSError, match="tried to reach another computer"):
            reach_out()
    finally:
        socket.setdefaulttimeout(None)

    assert len(no_internet) == 1
    no_internet.clear()  # expected here, so it must not fail this test


def test_a_proxy_on_this_computer_cannot_carry_a_request_out(monkeypatch, no_internet):
    with socket.create_server(("127.0.0.1", 0)) as proxy:
        for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.getsockname()[1]}")
        with pytest.raises(OSError, match="tried to reach another computer"):
            # As Digr does it: urlopen keeps the proxies of its first use.
            urllib.request.build_opener().open(f"http://{NO_SUCH_NAME}/", timeout=0.2)

    assert no_internet == [(NO_SUCH_NAME, 80)]
    no_internet.clear()


def test_connections_inside_this_computer_still_work(no_internet):
    with socket.create_server(("127.0.0.1", 0)) as server:
        with socket.create_connection(("localhost", server.getsockname()[1]), timeout=5):
            pass

    assert no_internet == []


def test_a_test_that_hides_the_refusal_still_fails(tmp_path):
    """Run as a test run of its own, so its failure can be looked at."""
    (tmp_path / "test_sneaky.py").write_text(
        "import socket\n"
        "def test_sneaky():\n"
        "    try:\n"
        f"        socket.create_connection(('{NOBODY}', 443), timeout=0.2)\n"
        "    except OSError:\n"
        "        pass\n"
    )
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.conftest", "-p", "no:cacheprovider",
         "--rootdir", str(tmp_path), str(tmp_path / "test_sneaky.py")],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60,
    )

    assert run.returncode == 1, run.stdout + run.stderr
    assert "This test tried to reach another computer" in run.stdout


def test_the_update_check_is_switched_off_in_tests():
    assert os.environ["DIGR_UPDATE_CHECK"] == "0"
