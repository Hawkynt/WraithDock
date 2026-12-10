"""OpenGL on the node's Xpra display (PRD-11 CMP-02): llvmpipe everywhere, VirtualGL on a GPU.

The software baseline runs in every lab: `glxinfo` must name llvmpipe and `glxgears` must keep
drawing until it is stopped. VirtualGL needs a GPU, which only a lab on a host with one has (the
lab containers are privileged, so they see the host's /dev/dri); elsewhere that test reports the
missing hardware. `vglrun -d` takes the card node (`/dev/dri/cardN`) or `eglN`: VirtualGL 3.1
matches the EGL device's DRM device file, so a render node is refused as "Invalid EGL device".
Each test writes what it measured to TEST_RESULTS_DIR.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.lab import Lab, docker

pytestmark = pytest.mark.os_integration


def renderer(text: str) -> str:
    for line in text.splitlines():
        if "OpenGL renderer string" in line:
            return line.split(":", 1)[1].strip()
    return ""


def test_llvmpipe_renders_on_the_xpra_display(lab: Lab, results: Path) -> None:
    info = lab.user(lab.node, "sh", "-c", "DISPLAY=:100 LIBGL_ALWAYS_SOFTWARE=1 glxinfo -B",
                    check=False)  # fmt: skip
    gears = lab.user(lab.node, "sh", "-c",
                     "DISPLAY=:100 LIBGL_ALWAYS_SOFTWARE=1 timeout 6 glxgears; echo rc=$?",
                     check=False)  # fmt: skip
    found = {"renderer": renderer(info), "glxgears": gears.splitlines()[-3:]}
    (results / "gl-llvmpipe.json").write_text(json.dumps(found, indent=2), encoding="utf-8")
    assert "llvmpipe" in found["renderer"], info
    assert gears.endswith("rc=124"), gears  # still drawing when timeout stopped it


def test_virtualgl_renders_on_the_gpu(lab: Lab, results: Path) -> None:
    devices = docker("exec", lab.node, "sh", "-c", "ls /dev/dri/card* 2>/dev/null",
                     check=False).split()  # fmt: skip
    if not devices:
        pytest.skip("this lab host has no GPU (CMP-02 needs a GPU host)")
    found = {}
    for device in devices:
        gid = docker("exec", lab.node, "stat", "-c", "%g", device)
        docker("exec", lab.node, "sh", "-c",
               f"getent group {gid} >/dev/null || groupadd -g {gid} hostrender{gid};"
               f" usermod -aG $(getent group {gid} | cut -d: -f1) dev")  # fmt: skip
        info = lab.user(lab.node, "sh", "-c", f"DISPLAY=:100 vglrun -d {device} glxinfo -B",
                        check=False)  # fmt: skip
        found[device] = renderer(info) or info[-500:]
    (results / "gl-virtualgl.json").write_text(json.dumps(found, indent=2), encoding="utf-8")
    assert any(r and "llvmpipe" not in r for r in found.values()), found
