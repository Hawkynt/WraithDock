"""The connection state machine (PRD-05 CLI-07, 09..12): pure and table-driven.

Presence (mDNS) and reachability (an authenticated SSH probe) are separate inputs: a node is
online only after a probe succeeds, whatever mDNS says. Sessions track the node's generation and
end, never relaunch, when it changes. Time and randomness are parameters, so tests use fakes.
"""

from __future__ import annotations

import random
from collections.abc import Mapping

STATES = (
    "unknown",
    "probing",
    "online",
    "offline",
    "auth-failed",
    "host-key-mismatch",
    "clock-skew",
    "locked",  # waiting in its initramfs for the disk passphrase (IMG-32)
    "disconnected",
)
EVENTS = (
    "seen",
    "probe",
    "ok",
    "unreachable",
    "auth",
    "host-key",
    "skew",
    "locked",
    "disconnect",
    "reconnect",
    "network",
)

_PROBE_RESULTS = {
    "ok": "online",
    "unreachable": "offline",
    "auth": "auth-failed",
    "host-key": "host-key-mismatch",
    "skew": "clock-skew",
    "locked": "locked",
}

TABLE: dict[tuple[str, str], str] = {}
for _s in STATES:
    if _s != "disconnected":
        TABLE[(_s, "disconnect")] = "disconnected"
    if _s not in ("probing", "disconnected", "host-key-mismatch"):
        TABLE[(_s, "probe")] = "probing"
        TABLE[(_s, "seen")] = _s if _s != "unknown" else "unknown"
        TABLE[(_s, "network")] = _s
for _r, _t in _PROBE_RESULTS.items():
    TABLE[("probing", _r)] = _t
TABLE[("disconnected", "reconnect")] = "unknown"
TABLE[("host-key-mismatch", "reconnect")] = "host-key-mismatch"  # only an explicit re-bind helps
TABLE[("probing", "disconnect")] = "disconnected"


class IllegalTransition(ValueError):
    pass


def step(state: str, event: str) -> str:
    try:
        return TABLE[(state, event)]
    except KeyError:
        raise IllegalTransition(f"{event!r} is not allowed in {state!r}") from None


def wants_probe(state: str) -> bool:
    """Manual disconnect and a host key mismatch stop all automatic probing (CLI-12, TRUST-19)."""
    return state not in ("disconnected", "host-key-mismatch", "probing")


def backoff(attempt: int, rng: random.Random, base: float = 1.0, cap: float = 60.0) -> float:
    """Full-jitter exponential backoff, 1 s up to 60 s (CLI-07)."""
    return rng.uniform(0, min(cap, base * 2**attempt))


def ended_sessions(old: Mapping[str, object], new: Mapping[str, object]) -> list[str]:
    """Displays whose instance changed, or all of them after a reboot (CLI-11)."""
    if not old:
        return []
    old_displays = old.get("displays") if isinstance(old.get("displays"), dict) else {}
    new_displays = new.get("displays") if isinstance(new.get("displays"), dict) else {}
    assert isinstance(old_displays, dict) and isinstance(new_displays, dict)  # noqa: S101 - narrowing
    if old.get("boot") != new.get("boot"):
        return sorted(old_displays)
    return sorted(d for d, inst in old_displays.items() if new_displays.get(d) != inst)
