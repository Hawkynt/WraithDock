"""install.sh on a client PC, and the fish completions the packages ship."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import pytest

from wraithdock.common import completion

ROOT = Path(__file__).resolve().parents[1]
ARCH = "hosts: mymachines resolve [!UNAVAIL=return] files myhostname dns\n"


def mdns_hosts(tmp_path: Path, text: str) -> str:
    """The script's own function, run by bash on a copy: the script is sourced, not executed."""
    conf = tmp_path / "nsswitch.conf"
    conf.write_text(f"passwd: files systemd\n{text}shadow: files\n")
    done = subprocess.run(
        ["bash", "-c", 'source "$1"; mdns_hosts "$2"', "-", str(ROOT / "install.sh"), str(conf)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return done.stdout


def test_mdns_goes_ahead_of_resolve_once(tmp_path: Path) -> None:
    out = mdns_hosts(tmp_path, ARCH)
    assert (
        "hosts: mymachines mdns_minimal [NOTFOUND=return] resolve [!UNAVAIL=return] "
        "files myhostname dns\n"
    ) in out
    assert out.startswith("passwd: files systemd\n") and out.endswith("shadow: files\n")
    assert mdns_hosts(tmp_path, out.splitlines(keepends=True)[1]).count("mdns") == 1


def test_mdns_goes_ahead_of_dns_or_at_the_end(tmp_path: Path) -> None:
    assert "hosts: files mdns_minimal [NOTFOUND=return] dns\n" in mdns_hosts(
        tmp_path, "hosts: files dns\n"
    )
    assert "hosts: files mdns_minimal [NOTFOUND=return]\n" in mdns_hosts(tmp_path, "hosts: files\n")


def test_the_script_is_valid_bash_and_refuses_root() -> None:
    script = ROOT / "install.sh"
    assert script.stat().st_mode & 0o111, "install.sh is executable"
    assert subprocess.run(["bash", "-n", str(script)], check=False).returncode == 0
    text = script.read_text()
    assert text.startswith("#!/usr/bin/env bash\n") and "set -euo pipefail" in text
    assert "EUID -eq 0" in text  # makepkg refuses root; the script asks for sudo itself
    assert 'PATH="/usr/bin:$PATH"' in text  # never a pyenv/conda/venv python ahead of the system
    assert "wraithdock widget" in text  # the status widget on a tileWin desktop (DESK-20)


def test_fish_completions_come_from_the_parser() -> None:
    p = argparse.ArgumentParser(prog="tool")
    p.add_argument("--verbose", "-v", action="store_true", help="say more")
    sub = p.add_subparsers(dest="command")
    add = sub.add_parser("add", help="add a node by its 'name' or address")
    add.add_argument("--node", help="the node it belongs to")
    sub.add_parser("secret")  # no help: hidden, as the hidden verbs are
    text = completion.fish(p)
    assert "complete -c tool -l verbose -s v -d 'say more'" in text
    assert (
        "complete -c tool -f -n __fish_use_subcommand -a add -d 'add a node by its \\'name\\' or "
        "address'"
    ) in text
    assert "complete -c tool -n '__fish_seen_subcommand_from add' -l node -r" in text
    assert "secret" not in text


@pytest.mark.parametrize("name", ["wraithdock", "wraithdock-stick", "wraithdock-node"])
def test_every_command_gets_a_completion_file(tmp_path: Path, name: str) -> None:
    assert completion.main([str(tmp_path), name]) == 0
    text = (tmp_path / f"{name}.fish").read_text()
    assert f"complete -c {name} -f -n __fish_use_subcommand -a " in text
    if name == "wraithdock":
        assert "-a add " in text and "-a ssh " in text
