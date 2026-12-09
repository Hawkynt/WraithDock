"""Server and platform workloads on a booted stick (PRD-08 AC-10..12, PROF-19..20).

One stick with Web server, Virtual machines and Windows apps; nginx and php-fpm are started at
boot, everything else ships disabled. AC-10's GUI `.exe` as a remote window is the relay's own
path (tests/test_relay_lab.py) and is not repeated here; its console half runs under Wine.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest

from harness.qemu import Builder, Machine
from wraithdock.stick import model

pytestmark = pytest.mark.end_to_end

CONFIG = model.StickConfig(
    hostname="wd-servers",
    users=(model.User("dev"),),
    workloads=("core", "web", "databases", "vms", "windows"),
    add_packages=("mingw-w64-gcc",),
    start_services=("nginx", "php-fpm"),
)
HELLO = b'#include <stdio.h>\nint main(void) { puts("EXE-OK"); return 0; }\n'
INFO = b'<?php echo "PHP-OK " . PHP_VERSION;\n'


@pytest.fixture(scope="module")
def node(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Machine]:
    with Builder(tmp_path_factory.mktemp("servers")) as builder:
        builder.create(model.dumps(CONFIG), size="24G")
        machine = Machine(builder, "stick.img", ram_mib=4096, cpus=2)
        try:
            machine.unlock_and_login("wd-servers")
            yield machine
        finally:
            machine.kill()


def test_web_server_serves_php_on_localhost_only(node: Machine) -> None:
    """AC-11 and PROF-19."""
    node.put("/home/dev/info.php", INFO)
    node.sudo("install -m 644 /home/dev/info.php /usr/share/nginx/html/info.php")
    assert node.run("curl -s http://localhost/info.php").startswith("PHP-OK ")
    for service in ("httpd", "mariadb", "postgresql", "valkey", "libvirtd"):
        assert node.run(f"systemctl is-enabled {service}") == "disabled", service
    # nothing but sshd (the node's own transport) listens beyond loopback
    listeners = node.run("ss -Htln | awk '{print $4}'").split()
    opened = [a for a in listeners if not a.startswith(("127.", "[::1]")) and not a.endswith(":22")]
    assert opened == [], listeners
    node.sudo("systemctl stop nginx")
    assert node.run("ss -Htln 'sport = :80' | wc -l") == "0"


def test_a_windows_console_program_runs_under_wine(node: Machine) -> None:
    """AC-10, console half."""
    node.put("/home/dev/hello.c", HELLO)
    node.run("x86_64-w64-mingw32-gcc -o ~/hello.exe ~/hello.c", 300)
    out = node.run("WINEDEBUG=-all DISPLAY= wine ~/hello.exe 2>/dev/null | tr -d '\\r'", 600)
    assert "EXE-OK" in out, out


def test_the_node_boots_a_vm_or_reports_missing_virtualisation(node: Machine) -> None:
    """AC-12: with VT-x a VM boots under KVM; without it, status says so and the node runs."""
    kvm = node.run("grep -cwE 'vmx|svm' /proc/cpuinfo")
    status = node.sudo("wraithdock-node status")
    if kvm == "0":
        assert "missing     VT-x/AMD-V" in status, status
        accel = "tcg"
    else:
        assert "VT-x/AMD-V" not in status, status
        accel = "kvm"
    # the ESP is root's alone (umask 0077); the VM runs as the user with a copy of the kernel
    node.sudo("install -m 644 -o dev /boot/vmlinuz-linux /home/dev/vm-kernel")
    boot = node.run(
        f"timeout 240 qemu-system-x86_64 -accel {accel} -m 256 -nographic -no-reboot "
        "-kernel /home/dev/vm-kernel -append 'console=ttyS0 panic=-1' > /home/dev/vm.log 2>&1;"
        " grep --color=never -m1 -E '^\\[ *[0-9]+\\.[0-9]+\\] ' /home/dev/vm.log"
        " || head -20 /home/dev/vm.log",
        300,
    )
    # any line of the guest kernel's log shows it ran under the accelerator; without a root
    # file system it then panics, which -no-reboot turns into the end of the VM
    assert re.match(r"\[ *\d+\.\d+\] ", boot), boot


def test_a_workload_added_on_the_running_node_installs_and_is_recorded(node: Machine) -> None:
    """AC-7 (PROF-15): the same manifests as the wizard, applied later."""
    node.sudo("true")  # sudo's timestamp, so the next sudo reads no password from the pipe
    out = node.run("yes | sudo wraithdock-node workloads add go 2>&1; echo exit=$?", 900)
    assert out.endswith("exit=0"), out
    assert node.run("go version").startswith("go version go")
    manifest = node.sudo("cat /var/lib/wraithdock/manifest.json")
    assert '"go"' in manifest
    assert "go" in node.run("journalctl -t wraithdock-update -o cat | tail -3")
