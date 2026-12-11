"""Every language workload on one stick, building and running its smoke project (PRD-08 AC-1).

The stick has Python, Perl, .NET, C/C++, Rust, Java/Kotlin, Node/TypeScript, Office, Editors,
AI agents and Containers. tests/workloads goes onto it over the serial console. Every project
must print SMOKE-OK, and after a reboot the Compose stack must find the token it wrote into its
named volume. Downloads at run time (rustup's toolchain, NuGet's SDK packs, the busybox image,
the agent CLIs) come over QEMU's user network, as they would on a real node.
"""

from __future__ import annotations

import io
import tarfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from harness.qemu import Builder, Machine
from wraithdock.stick import model

pytestmark = pytest.mark.end_to_end

LANGUAGES = (
    "python",
    "perl",
    "dotnet",
    "cpp",
    "rust",
    "java",
    "node",
    "office",
    "editors",
    "containers",
)
AGENTS = "ai-agents"  # probed by tests/workloads/agents; its terms are accepted here (PROF-21)
VSCODE = "visual-studio-code-bin"  # Microsoft's build in "editors", accepted the same way
CONFIG = model.StickConfig(
    hostname="wd-workloads",
    users=(model.User("dev"),),
    workloads=("core", *LANGUAGES, AGENTS),
    accepted_licences=(AGENTS, VSCODE),
)
PROJECTS = Path(__file__).parent / "workloads"
IGNORED = {"build", "out", "obj", "bin", "target", ".venv"}


def bundle() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        tar.add(PROJECTS, "workloads", filter=lambda i: None if Path(i.name).name in IGNORED else i)
    return out.getvalue()


@pytest.fixture(scope="module")
def stick(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Builder]:
    with Builder(tmp_path_factory.mktemp("workloads")) as builder:
        builder.create(model.dumps(CONFIG), size="40G")
        yield builder


def test_every_language_builds_and_runs_and_the_compose_volume_survives_a_reboot(
    stick: Builder,
) -> None:
    first = Machine(stick, "stick.img", ram_mib=6144, cpus=4)
    try:
        first.unlock_and_login("wd-workloads")
        first.put("/home/dev/workloads.tgz", bundle())
        first.run("tar -xzf ~/workloads.tgz -C ~")
        report = first.run("bash ~/workloads/run.sh; echo exit=$?", 3600)
        assert report.endswith("exit=0"), report
        first.poweroff()
    finally:
        first.kill()
    second = Machine(stick, "stick.img", ram_mib=6144, cpus=4)
    try:
        second.unlock_and_login("wd-workloads")
        assert "SMOKE-OK compose" in second.run("bash ~/workloads/run.sh compose", 600)
        second.poweroff()
    finally:
        second.kill()
