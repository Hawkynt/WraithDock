"""Security review findings 5 to 8 (docs/security-review.md): bounded reads in the signing
helper, an atomic pairing check, a node's bad expiry, and the client's fallback runtime dir."""

from __future__ import annotations

import multiprocessing
import os
import socket
import tempfile
import threading
from pathlib import Path

import pytest

from test_node import node  # noqa: F401 - the node fixture
from wraithdock.client import ssh
from wraithdock.node import cli as node_cli
from wraithdock.node import state, trust


def test_the_signing_helper_reads_no_more_than_its_limit() -> None:
    ours, theirs = socket.socketpair()
    with ours, theirs:
        sender = threading.Thread(target=lambda: theirs.sendall(b"x" * (node_cli.LIMIT * 4)))
        sender.daemon = True
        sender.start()
        with pytest.raises(ValueError, match="too large"):
            node_cli.read_request(ours, node_cli.LIMIT, timeout=2)


def test_the_signing_helper_gives_up_on_a_silent_peer() -> None:
    ours, theirs = socket.socketpair()
    with ours, theirs:
        theirs.sendall(b'{"op"')
        with pytest.raises(ValueError, match="timed out"):
            node_cli.read_request(ours, node_cli.LIMIT, timeout=0.2)


def test_a_complete_request_is_read_whole() -> None:
    ours, theirs = socket.socketpair()
    with ours, theirs:
        theirs.sendall(b'{"v": 1}')
        theirs.shutdown(socket.SHUT_WR)
        assert node_cli.read_request(ours, node_cli.LIMIT, timeout=2) == b'{"v": 1}'


def _try(root: str, runtime: str, code: str, out: multiprocessing.Queue[bool]) -> None:
    out.put(trust.pam_verify(state.State(Path(root)), Path(runtime), code.encode()))


def test_a_code_submitted_twice_at_once_succeeds_once(
    node: state.State,  # noqa: F811 - the fixture
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "run"
    results: multiprocessing.Queue[bool] = multiprocessing.Queue()
    for _ in range(20):
        w = trust.open_window(node, runtime, reload=False)
        procs = [
            multiprocessing.Process(
                target=_try, args=(str(node.root), str(runtime), w.code, results)
            )  # fmt: skip
            for _ in range(4)
        ]
        for p in procs:
            p.start()
        for p in procs:
            p.join(10)
        assert sorted(results.get(timeout=5) for _ in procs) == [False, False, False, True]
        trust.close_window(node, runtime, reload=False)


def test_a_bad_expiry_from_a_node_means_renew_not_crash() -> None:
    assert ssh.renewal_due("forever")
    assert ssh.renewal_due("2026-13-45T99:00:00")


def test_the_fallback_runtime_dir_must_be_our_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    assert ssh.runtime_dir() == tmp_path / f"wraithdock-{os.getuid()}"
    os.chmod(tmp_path / f"wraithdock-{os.getuid()}", 0o750)  # noqa: S103 - the widened dir under test
    with pytest.raises(PermissionError):
        ssh.runtime_dir()
