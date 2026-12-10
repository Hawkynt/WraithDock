"""The enrollment lines in /etc/pam.d/sshd, run through libpam itself (PRD-04 TRUST-03).

sshd authenticates in one process and calls pam_setcred from another, so setcred walks the stack
without the path pam_authenticate took; anything but PAM_SUCCESS there is fatal to the session,
for every user. pam_start_confdir lets an unprivileged test load the lines from a scratch
directory, with /usr/bin/true or /usr/bin/false standing in for the code check.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import shutil
from pathlib import Path

import pytest

from wraithdock.node import trust

SUCCESS, ESTABLISH_CRED = 0, 2


def libpam() -> ctypes.CDLL:
    name = ctypes.util.find_library("pam")
    lib = ctypes.CDLL(name) if name else None
    if lib is None or not hasattr(lib, "pam_start_confdir"):
        pytest.skip("libpam with pam_start_confdir (Linux-PAM 1.4) is not available")
    lib.pam_strerror.restype = ctypes.c_char_p
    return lib


class Message(ctypes.Structure):
    _fields_ = [("msg_style", ctypes.c_int), ("msg", ctypes.c_char_p)]


class Response(ctypes.Structure):
    _fields_ = [("resp", ctypes.c_void_p), ("resp_retcode", ctypes.c_int)]


CONVERSE = ctypes.CFUNCTYPE(
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(ctypes.POINTER(Message)),
    ctypes.POINTER(ctypes.POINTER(Response)),
    ctypes.c_void_p,
)


class Conversation(ctypes.Structure):
    _fields_ = [("conv", CONVERSE), ("appdata_ptr", ctypes.c_void_p)]


def run(lib: ctypes.CDLL, confdir: Path, user: str, authenticate: bool) -> tuple[str, str]:
    libc = ctypes.CDLL(None)
    libc.calloc.restype = libc.strdup.restype = ctypes.c_void_p
    libc.calloc.argtypes = [ctypes.c_size_t, ctypes.c_size_t]
    libc.strdup.argtypes = [ctypes.c_char_p]

    def answer(count: int, _m: object, out: object, _d: object) -> int:
        replies = libc.calloc(count, ctypes.sizeof(Response))
        for i in range(count):
            reply = Response.from_address(replies + i * ctypes.sizeof(Response))
            reply.resp = libc.strdup(b"CODE")
        out[0] = ctypes.cast(replies, ctypes.POINTER(Response))  # type: ignore[index]
        return SUCCESS

    conversation = Conversation(CONVERSE(answer), None)
    handle = ctypes.c_void_p()
    assert (
        lib.pam_start_confdir(
            b"wd",
            user.encode(),
            ctypes.byref(conversation),
            str(confdir).encode(),
            ctypes.byref(handle),
        )  # fmt: skip
        == SUCCESS
    )
    auth = lib.pam_authenticate(handle, 0) if authenticate else SUCCESS
    cred = lib.pam_setcred(handle, ESTABLISH_CRED)
    words = lib.pam_strerror(handle, auth).decode(), lib.pam_strerror(handle, cred).decode()
    lib.pam_end(handle, SUCCESS)
    return words


def stack(tmp_path: Path, lines: str, check: str) -> Path:
    for module in ("pam_succeed_if.so", "pam_exec.so", "pam_permit.so"):
        if not any(Path(d, "security", module).exists() for d in ("/usr/lib", "/lib",
                   "/usr/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu")):  # fmt: skip
            pytest.skip(f"{module} is not installed")
    confdir = tmp_path / check
    confdir.mkdir()
    program = shutil.which(check) or f"/usr/bin/{check}"
    body = lines.replace("/usr/bin/wraithdock-node pam-verify", program)
    (confdir / "wd").write_text(body + "auth required pam_permit.so\n")
    return confdir


@pytest.mark.parametrize("user", [trust.ENROLL_USER, "dev"])
@pytest.mark.parametrize("authenticate", [True, False], ids=["same process", "fresh setcred"])
def test_setcred_succeeds_for_every_user(tmp_path: Path, user: str, authenticate: bool) -> None:
    lib = libpam()
    auth, cred = run(lib, stack(tmp_path, trust.PAM_LINES, "true"), user, authenticate)
    assert (auth, cred) == ("Success", "Success")


def test_the_old_lines_fail_setcred_the_way_sshd_saw(tmp_path: Path) -> None:
    """The oracle: the lines this replaced make a fresh setcred PAM_IGNORE."""
    lib = libpam()
    for number, old in enumerate(trust.OLD_PAM_LINES):
        (tmp_path / str(number)).mkdir()
        confdir = stack(tmp_path / str(number), old, "true")
        _, cred = run(lib, confdir, "dev", authenticate=False)
        if cred == "Success":  # e.g. Ubuntu's Linux-PAM: the old lines pass, nothing to show
            pytest.skip("this libpam does not reproduce the failure sshd saw on Arch")
        assert cred == "The return value should be ignored by PAM dispatch"


def test_a_wrong_code_is_still_refused(tmp_path: Path) -> None:
    lib = libpam()
    auth, _ = run(lib, stack(tmp_path, trust.PAM_LINES, "false"), trust.ENROLL_USER, True)
    assert auth != "Success"
